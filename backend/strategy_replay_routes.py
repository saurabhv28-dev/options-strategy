"""Local API and job lifecycle for the recorded strategy replay workspace."""
from datetime import date, datetime, time, timezone
import logging
import threading
from typing import Literal
from uuid import uuid4

import sqlalchemy as sa
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, model_validator

from backend.diagonal_engine import KEY as DIAGONAL
from backend.feed_storage import feed_instruments
from backend.kite_routes import ORIGINS
from backend.market_data import iso
from backend.strategy_engine import STRATEGIES
from backend.strategy_replay_engine import replay
from backend.strategy_replay_feed import Archive, INDEX, ReplayDataError, preflight
from backend.strategy_replay_storage import replay_jobs

logger = logging.getLogger(__name__)
ACTIVE = ('CHECKING', 'RUNNING')
MAX_HISTORY = 30


class ReplaySettings(BaseModel):
    session: date
    expiry: date
    strategies: list[str] = Field(min_length=1, max_length=6)
    entries: list[time] = Field(default_factory=lambda: [time(9, 35), time(11), time(13, 18, 10), time(14, 8, 41)],
                                max_length=8)
    entry_mode: Literal['MATCHED', 'NATIVE'] = 'MATCHED'
    lots: int = Field(1, ge=1, le=20)
    max_loss: float = Field(5000, gt=0, le=1000000)
    weekly_expiry: date | None = None
    hedge_expiry: date | None = None

    @model_validator(mode='after')
    def validate_case(self):
        allowed = set(STRATEGIES) | {DIAGONAL}
        if set(self.strategies) - allowed:
            raise ValueError('Unknown replay strategy')
        self.strategies = list(dict.fromkeys(self.strategies))
        if self.expiry < self.session:
            raise ValueError('The expiry must be on or after the selected session')
        if any(entry.tzinfo or entry.microsecond for entry in self.entries):
            raise ValueError('Entry times must be expressed in IST at whole-second precision')
        self.entries = sorted(set(self.entries))
        if self.entry_mode == 'MATCHED':
            if not self.entries:
                raise ValueError('Choose at least one matched entry time')
            if DIAGONAL in self.strategies and not (
                self.weekly_expiry and self.hedge_expiry and self.session < self.weekly_expiry < self.hedge_expiry
            ):
                raise ValueError('Choose a later weekly expiry and a later hedge expiry for Double Diagonal')
        else:
            self.entries = []
            if 'PROGRESSIVE_BOUNDARY_STRADDLE' not in self.strategies:
                raise ValueError('Native entry requires PBS, the current automatic entry-gate strategy')
        return self


class ReplayJobs:
    def __init__(self, bind, calendar, feeds=None):
        self.bind, self.calendar = bind, calendar
        self.feeds = feeds
        self.lock = threading.RLock()
        self.active_id, self.worker, self.cancel_event, self.progress = None, None, None, None

    def recover(self):
        with self.bind.begin() as con:
            con.execute(replay_jobs.update().where(replay_jobs.c.status.in_(ACTIVE))
                        .values(status='INTERRUPTED', error='The application restarted during this job.'))

    def shutdown(self):
        with self.lock:
            worker = self.worker
            if self.cancel_event:
                self.cancel_event.set()
        if worker:
            worker.join(timeout=5)

    def sessions(self):
        i = feed_instruments.c
        def read(bind, date_filter):
            with bind.connect() as con:
                days = sa.select(i.session_date).where(i.name == INDEX, date_filter).distinct().order_by(i.session_date.desc()).limit(60)
                return con.execute(sa.select(i.session_date, i.expiry).where(
                    i.session_date.in_(days), i.name == INDEX, i.kind.in_(('CE', 'PE')), i.expiry.is_not(None))
                    .group_by(i.session_date, i.expiry).order_by(i.session_date.desc(), i.expiry)).all()
        if self.feeds:
            rows = read(self.bind, i.session_date < self.feeds.cutover)
            try:
                rows = read(self.feeds.archive.db, i.session_date >= self.feeds.cutover) + rows
            except sa.exc.SQLAlchemyError:
                logger.warning('Replay archive unavailable during session list')
        else:
            rows = read(self.bind, sa.true())
        sessions = {}
        for day, expiry in rows:
            sessions.setdefault(iso(day), []).append(iso(expiry))
        return [dict(date=day, expiries=expiries) for day, expiries in list(sessions.items())[:60]]

    def history(self):
        t = replay_jobs.c
        with self.bind.connect() as con:
            rows = con.execute(sa.select(t.id, t.created_at, t.status, t.settings, t.error)
                               .order_by(t.created_at.desc(), t.id).limit(MAX_HISTORY)).mappings()
            return [dict(row, created_at=iso(row['created_at'])) for row in rows]

    def read(self, job_id):
        with self.bind.connect() as con:
            row = con.execute(sa.select(replay_jobs).where(replay_jobs.c.id == job_id)).mappings().first()
        if row is None:
            raise HTTPException(404, 'Replay job not found')
        with self.lock:
            return dict(row, created_at=iso(row['created_at']), progress=self.progress if job_id == self.active_id else None)

    def write(self, job_id, **changes):
        with self.bind.begin() as con:
            con.execute(replay_jobs.update().where(replay_jobs.c.id == job_id).values(**changes))

    def require_available(self):
        if self.worker and self.worker.is_alive():
            raise HTTPException(409, 'Another strategy replay or coverage check is running')

    def submit_preflight(self, settings):
        with self.lock:
            self.require_available()
            job_id = str(uuid4())
            with self.bind.begin() as con:
                con.execute(replay_jobs.insert().values(id=job_id, settings=settings, status='CHECKING',
                                                       created_at=datetime.now(timezone.utc)))
            self.launch(job_id, settings)
            return dict(id=job_id, status='CHECKING')

    def submit_run(self, job_id):
        with self.lock:
            self.require_available()
            job = self.read(job_id)
            if job['status'] != 'READY':
                raise HTTPException(409, 'Complete an eligible data quality check before running')
            self.write(job_id, status='RUNNING', error=None)
            self.launch(job_id, job['settings'], job['coverage']['snapshot'])
            return dict(id=job_id, status='RUNNING')

    def launch(self, job_id, settings, snapshot=None):
        self.active_id, self.cancel_event, self.progress = job_id, threading.Event(), None
        self.worker = threading.Thread(target=self.perform, args=(job_id, settings, snapshot, self.cancel_event),
                                       name='strategy-replay', daemon=True)
        self.worker.start()

    def perform(self, job_id, settings, snapshot, cancel):
        def progress(at):
            with self.lock:
                self.progress = iso(at)
        try:
            source = self.feeds.bind_for(settings['session']) if self.feeds else self.bind
            archive = Archive(source, settings, self.calendar, snapshot, context_bind=self.bind)
            if snapshot is None:
                coverage = preflight(archive, cancel, progress)
                status = 'BLOCKED' if coverage['readiness'] == 'BLOCKED' else 'READY'
                output = dict(coverage=coverage)
            else:
                output = dict(result=replay(archive, cancel, progress))
                status = 'COMPLETED'
            if cancel.is_set():
                self.write(job_id, status='CANCELLED')
            else:
                self.write(job_id, status=status, **output)
        except ReplayDataError as exc:
            self.write(job_id, status='BLOCKED', error=str(exc))
        except Exception as exc:
            logger.exception('Strategy replay job %s failed', job_id)
            message = f'{type(exc).__name__}: {exc}'
            self.write(job_id, status='FAILED', error=message[:200])
        finally:
            with self.lock:
                self.active_id, self.cancel_event, self.progress = None, None, None

    def cancel(self, job_id):
        with self.lock:
            if job_id != self.active_id or self.cancel_event is None:
                raise HTTPException(409, 'This job is no longer running')
            self.cancel_event.set()
        return {'status': 'CANCELLING'}


def mount_strategy_replay(app, manager):
    def local_action(request):
        # Research jobs can run after a Kite session expires. Require an explicit local browser action.
        if request.headers.get('origin') not in ORIGINS or request.headers.get('x-research-action') != '1':
            raise HTTPException(403, 'Same-origin user action required')

    @app.get('/api/v1/strategy-replay/sessions')
    def sessions():
        return dict(sessions=manager.sessions())

    @app.get('/api/v1/strategy-replay/jobs')
    def history():
        return dict(jobs=manager.history())

    @app.post('/api/v1/strategy-replay/jobs', status_code=202)
    def submit(settings: ReplaySettings, request: Request):
        local_action(request)
        return manager.submit_preflight(settings.model_dump(mode='json'))

    @app.get('/api/v1/strategy-replay/jobs/{job_id}')
    def read(job_id: str):
        return manager.read(job_id)

    @app.post('/api/v1/strategy-replay/jobs/{job_id}/run', status_code=202)
    def run(job_id: str, request: Request):
        local_action(request)
        return manager.submit_run(job_id)

    @app.post('/api/v1/strategy-replay/jobs/{job_id}/cancel', status_code=202)
    def cancel(job_id: str, request: Request):
        local_action(request)
        return manager.cancel(job_id)

    @app.get('/api/v1/strategy-replay/jobs/{job_id}/export')
    def export(job_id: str):
        job = manager.read(job_id)
        if job['status'] != 'COMPLETED':
            raise HTTPException(409, 'Only completed replays can be exported')
        return JSONResponse(job, headers={'Content-Disposition': f'attachment; filename="strategy-replay-{job["id"]}.json"'})
