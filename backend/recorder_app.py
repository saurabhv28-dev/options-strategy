"""Standalone, loopback-controlled Kite recorder. Run with python -m backend.recorder_app."""
from contextlib import asynccontextmanager
from datetime import date, datetime, time, timedelta
import hmac
import logging
import os
from pathlib import Path
import secrets
from threading import Event, Lock, Thread

import sqlalchemy as sa
from fastapi import FastAPI, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from backend.kite_adapter import KiteAdapter, Settings
from backend.market_calendar import Calendar, IST
from backend.market_data import MarketService, iso, stamp
from backend.recorder_credentials import publish_session, read_session, write_private
from backend.recorder_spool import DurableRecorder

log = logging.getLogger('uvicorn.error')
BROWSER_ORIGINS = {'http://localhost:5173', 'http://127.0.0.1:5173'}
TRADING_HOURS_CHANGE = date(2026, 12, 7)
CLOSE_GRACE = timedelta(minutes=2)


def schedule(calendar, local):
    session = calendar.sessions.get(str(local.date()))
    if not session or not session['open'] or (session.get('special') and not session.get('verified_hours')):
        return None
    start = time.fromisoformat(session['start'])
    end = time.fromisoformat(session['end'])
    if not session.get('special'):
        start = min(start, time(9))
        # Non-expiring index contracts can trade until 15:45.
        if local.date() >= TRADING_HOURS_CHANGE and end == time(15,30):
            end = time(15,45)
    return datetime.combine(local.date(), start, IST), datetime.combine(local.date(), end, IST)


class RecorderService:
    def __init__(self, market, recorder, own_session, desk_session):
        self.market, self.recorder = market, recorder
        self.own_session, self.desk_session = own_session, desk_session
        self.halt = Event()
        self.lock = Lock()
        self.token_exchange_lock = Lock()
        self.manual_day = None
        self.credential_used = None
        self.rejected = None
        self.capture_enabled = False
        self.last_health = None

    def start(self):
        self.recorder.start()
        self.market.start()
        self.watchdog = Thread(target=self.run, name='recorder-schedule', daemon=True)
        self.watchdog.start()

    def stop(self):
        self.halt.set()
        self.watchdog.join(timeout=3)
        self.market.stop()
        self.recorder.stop()

    def request_start(self):
        local = self.market.clock().astimezone(IST)
        hours = schedule(self.market.calendar, local)
        if not hours or local >= hours[1]:
            raise HTTPException(409, 'There is no remaining recording window today')
        with self.lock:
            self.manual_day = local.date()
        return self.status()

    def redeem(self, request_token):
        if not self.market.settings.configured:
            raise HTTPException(503, 'Kite recorder is not configured')
        if not request_token or len(request_token) > 512:
            raise HTTPException(422, 'A fresh Kite request token is required')
        with self.token_exchange_lock:
            adapter = KiteAdapter(self.market.settings)
            try:
                adapter.exchange(request_token)
            except Exception:
                raise HTTPException(401, 'Kite rejected the request token') from None
            try:
                publish_session(self.own_session, adapter, self.market.clock())
            except OSError:
                raise HTTPException(503, 'Recorder could not store the Kite session') from None

    def credential(self, now):
        key = self.market.settings.key
        sessions = [entry for path in (self.own_session, self.desk_session)
                    if path and (entry := read_session(path, key, now))]
        return max(sessions, key=lambda s: stamp(s['issued_at']), default=None)

    def window_open(self, local):
        hours = schedule(self.market.calendar, local)
        with self.lock:
            manual = self.manual_day == local.date()
        return bool(hours and (manual or local >= hours[0]) and local < hours[1] + CLOSE_GRACE)

    def step(self):
        now = self.market.clock()
        local = now.astimezone(IST)
        if not self.window_open(local):
            if self.capture_enabled:
                with self.market.lock:
                    self.recorder.capture_allowed = False
                    self.market.disconnect()
                self.recorder.drain()
            self.capture_enabled = False
            return
        with self.market.lock:
            self.recorder.capture_allowed = True
        self.capture_enabled = True
        credential = self.credential(now)
        with self.market.lock:
            if self.market.session_status == 'AUTH_EXPIRED':
                self.rejected = self.credential_used
            if not credential or credential['issued_at'] == self.rejected:
                if self.market.authenticated:
                    self.market.disconnect(expired=True)
                return
            if self.market.authenticated and credential['issued_at'] == self.credential_used:
                return
            self.market.disconnect()
            self.market.adapter.use_access_token(credential['token'])
            self.credential_used = credential['issued_at']
            self.market.authenticated = True
            self.market.login_day = local.date()
            self.market.session_status = 'AUTHENTICATED'
            self.market.error_code = None
            self.market.last_refresh_attempt = None
            self.market.next_master_retry = 0
            self.market.next_recovery = 0
            self.market.recovery_attempts = 0
            self.market.restart_pending = False
            self.market.last_tick_at = None
            self.market.quotes.clear()

    def run(self):
        while not self.halt.is_set():
            try:
                self.step()
                health = self.status()['state']
                if health != self.last_health:
                    log.info('Tick recorder state: %s', health)
                    self.last_health = health
            except Exception as exc:
                log.error('Tick recorder scheduler: %s', type(exc).__name__)
            self.halt.wait(1)

    def status(self):
        now = self.market.clock()
        local = now.astimezone(IST)
        hours = schedule(self.market.calendar, local)
        active = self.window_open(local)
        health = self.recorder.status()
        archive = health['tick_archive']
        spool = stamp(archive['last_spooled_at'])
        oldest = stamp(archive['oldest_uncommitted_at'])
        queue_age = max(0, (now-oldest).total_seconds()) if oldest else None
        with self.market.lock:
            link = self.market.stream_status
            authenticated = self.market.authenticated
            last = stamp(self.market.last_tick_at)
            connected = stamp(self.market.last_connect) or stamp(self.market.stream_started_at)
            spot = self.market.spots.get('NIFTY')
            spot_quote = self.market.quotes.get(spot) or {}
            spot_at = stamp(spot_quote.get('received_at'))
            spot_exchange = stamp(spot_quote.get('exchange_ts'))
            subscriptions = len(self.market.subscribed)
        open_market = bool(hours and self.market.calendar.state(now)[0])
        # The archive can record the non-expiring index contracts beyond the desk's legacy 15:30 calendar.
        open_market |= bool(hours and hours[1].time() == time(15,45) and time(15,30) <= local.time() < time(15,45))
        reference = spot_exchange or spot_at or connected
        spot_lag = (now-reference).total_seconds() if reference else None
        if not self.market.settings.configured or not archive['enabled']:
            state = 'DISABLED'
        elif not archive['workers_alive'] or archive['capture_error'] or archive['dropped_ticks']:
            state = 'CAPTURE_ISSUE'
        elif archive['error_code'] or (queue_age is not None and queue_age > self.recorder.batch_seconds + 30):
            state = 'DATABASE_BEHIND'
        elif not active:
            state = 'DRAINING' if archive['pending_ticks'] else 'SCHEDULED' if hours and local < hours[0] else 'CLOSED'
        elif not authenticated:
            state = 'KITE_SIGN_IN_NEEDED'
        elif link != 'CONNECTED':
            state = 'FEED_DISCONNECTED' if link == 'DISCONNECTED' and last else 'CONNECTING'
        elif open_market and spot_lag is not None and spot_lag > 15:
            state = 'FEED_STALE'
        elif spool and spool.astimezone(IST).date() == local.date():
            state = 'RECORDING'
        else:
            state = 'AWAITING_TICKS'
        return dict(state=state, now=iso(now), session_start=iso(hours[0]) if hours else None,
                    session_end=iso(hours[1]) if hours else None, last_received_at=iso(last),
                    last_nifty_tick_at=iso(spot_at), last_nifty_exchange_at=iso(spot_exchange),
                    subscriptions=subscriptions, stream=link, queue_age_seconds=queue_age,
                    minute_bars={k:health[k] for k in ('bars_written', 'session_bars', 'dropped_bars', 'last_flush_at', 'error_code')},
                    **archive)


def create_recorder_app(service, control_key):
    @asynccontextmanager
    async def lifespan(_):
        service.start()
        try:
            yield
        finally:
            service.stop()

    app = FastAPI(title='Options Desk Tick Recorder', lifespan=lifespan)

    @app.middleware('http')
    async def loopback_only(request, call_next):
        if request.url.hostname not in {'127.0.0.1','localhost','recorder','testserver'}:
            from fastapi.responses import JSONResponse
            return JSONResponse({'detail': 'Loopback only'}, status_code=403)
        result = await call_next(request)
        result.headers['Cache-Control'] = 'no-store'
        return result

    def authorized(request, browser=False):
        expected = 'Bearer ' + control_key
        if hmac.compare_digest(request.headers.get('authorization','').encode(), expected.encode()):
            return
        if browser and request.headers.get('origin') in BROWSER_ORIGINS and request.headers.get('x-research-action') == '1':
            return
        raise HTTPException(403, 'Recorder control authorization required')

    @app.get('/api/v1/recorder/status')
    def status():
        return service.status()

    @app.post('/api/v1/recorder/start')
    def start(request: Request):
        authorized(request, browser=True)
        return service.request_start()

    @app.post('/api/v1/recorder/token')
    async def token(request: Request):
        authorized(request)
        try:
            token = (await request.json())['request_token']
            if not isinstance(token, str):
                raise ValueError
        except (ValueError, TypeError, KeyError):
            raise HTTPException(422, 'A fresh Kite request token is required') from None
        await run_in_threadpool(service.redeem, token)
        return {'status': 'TOKEN_STORED'}

    return app


def main():
    import uvicorn
    state = Path(os.environ.get('RECORDER_STATE_PATH', '/var/lib/options-recorder'))
    keyfile = state / 'control.key'
    if not keyfile.exists():
        write_private(keyfile, secrets.token_urlsafe(36))
    db = sa.create_engine(os.environ['DATABASE_URL'], pool_size=2, max_overflow=0, pool_pre_ping=True,
                          connect_args={'connect_timeout': 4, 'options': '-c statement_timeout=15000'})
    market = MarketService(settings=Settings(), include_selected_options=False)
    recorder = DurableRecorder(market, db, state / 'spool.sqlite',
                               batch_seconds=max(1, int(os.environ.get('RECORDER_BATCH_SECONDS','120')))).attach()
    recorder.capture_allowed = False
    service = RecorderService(market, recorder, state / 'kite.json', os.environ.get('RECORDER_DESK_SESSION_FILE'))
    uvicorn.run(create_recorder_app(service, keyfile.read_text().strip()), host='0.0.0.0', port=8766, access_log=False)


if __name__ == '__main__':
    main()
