"""Double diagonal API (monthly hedges + weekly premium selling). Paper only: entry and weekly re-entry refuse Real mode."""
from datetime import date, timedelta
from typing import Literal

from fastapi import Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from backend import diagonal_replay
from backend.execution_service import ExecutionError
from backend.market_calendar import IST

Index = Literal['NIFTY', 'BANKNIFTY']
Manage = Literal['MANUAL', 'AUTO']
DATE = r'^\d{4}-\d{2}-\d{2}$'


class Selection(BaseModel):
    weekly_expiry: str | None = Field(None, pattern=DATE)
    hedge_expiry: str | None = Field(None, pattern=DATE)
    buy_ce: float | None = Field(None, gt=0)
    sell_ce: float | None = Field(None, gt=0)
    sell_pe: float | None = Field(None, gt=0)
    buy_pe: float | None = Field(None, gt=0)
    lots: int | None = Field(None, ge=1, le=50)
    buy_ce_lots: int | None = Field(None, ge=1, le=50)
    sell_ce_lots: int | None = Field(None, ge=1, le=50)
    sell_pe_lots: int | None = Field(None, ge=1, le=50)
    buy_pe_lots: int | None = Field(None, ge=1, le=50)


class DDExecuteBody(Selection):
    index: Index = 'NIFTY'
    max_loss: float = Field(gt=0, le=10_000_000)
    overnight_limit: float | None = Field(None, gt=0, le=10_000_000)
    manage: Manage = 'MANUAL'
    weekly_target_pct: float | None = Field(None, ge=20, le=95)
    short_stop_mult: float | None = Field(None, ge=1.3, le=5)


class RollBody(BaseModel):
    weekly_expiry: str = Field(pattern=DATE)
    sell_ce: float | None = Field(None, gt=0)
    sell_pe: float | None = Field(None, gt=0)
    lots: int | None = Field(None, ge=1, le=50)
    override: bool = False
    dry_run: bool = False


class DDSettingsBody(BaseModel):
    manage: Manage | None = None
    max_loss: float | None = Field(None, gt=0, le=10_000_000)
    overnight_limit: float | None = Field(None, gt=0, le=10_000_000)
    weekly_target_pct: float | None = Field(None, ge=20, le=95)


SEL_KEYS = list(Selection.model_fields)


def mount_diagonal(app, execution, recorder=None):
    def guard(request):
        g = getattr(app.state, 'guard', None)
        if g:
            g(request)

    def fail(exc):
        return JSONResponse(status_code=exc.status, content={'schema_version': '1.0', 'error': {'code': exc.code, 'message': exc.code, 'detail': exc.detail}})

    def detail(run_id):
        run = execution.run(run_id)
        return dict(run=execution.view(run), diagonal=execution.dd_view(run), suggestions=execution.suggestions_for(run, None), events=execution.events_for(run_id))

    @app.get('/api/v1/diagonal/setup')
    def dd_setup(index: Index = 'NIFTY', weekly_expiry: str | None = Query(None, pattern=DATE), hedge_expiry: str | None = Query(None, pattern=DATE),
                 buy_ce: float | None = Query(None, gt=0), sell_ce: float | None = Query(None, gt=0), sell_pe: float | None = Query(None, gt=0),
                 buy_pe: float | None = Query(None, gt=0), lots: int | None = Query(None, ge=1, le=50),
                 buy_ce_lots: int | None = Query(None, ge=1, le=50), sell_ce_lots: int | None = Query(None, ge=1, le=50),
                 sell_pe_lots: int | None = Query(None, ge=1, le=50), buy_pe_lots: int | None = Query(None, ge=1, le=50)):
        sel = {k: v for k, v in dict(weekly_expiry=weekly_expiry, hedge_expiry=hedge_expiry, buy_ce=buy_ce, sell_ce=sell_ce, sell_pe=sell_pe, buy_pe=buy_pe, lots=lots,
                                     buy_ce_lots=buy_ce_lots, sell_ce_lots=sell_ce_lots, sell_pe_lots=sell_pe_lots, buy_pe_lots=buy_pe_lots).items() if v is not None}
        return dict(execution.dd_preview(index, sel), mode=execution.mode, paper_only=True)

    @app.post('/api/v1/diagonal/execute')
    def dd_execute(body: DDExecuteBody, request: Request):
        guard(request)
        sel = {k: getattr(body, k) for k in SEL_KEYS if getattr(body, k) is not None}
        cfg = dict(max_loss=body.max_loss, overnight_limit=body.overnight_limit, manage=body.manage, weekly_target_pct=body.weekly_target_pct, short_stop_mult=body.short_stop_mult)
        try:
            run = execution.dd_execute(body.index, sel, cfg)
            return detail(run['id'])
        except ExecutionError as exc:
            return fail(exc)

    @app.get('/api/v1/diagonal/runs/{run_id}')
    def dd_run(run_id: str):
        try:
            return detail(run_id)
        except ExecutionError as exc:
            return fail(exc)

    @app.post('/api/v1/diagonal/runs/{run_id}/roll')
    def dd_roll(run_id: str, body: RollBody, request: Request):
        guard(request)
        try:
            out = execution.dd_roll(run_id, body.weekly_expiry, body.sell_ce, body.sell_pe, body.lots, body.override, body.dry_run)
            return out if body.dry_run else detail(run_id)
        except ExecutionError as exc:
            return fail(exc)

    @app.put('/api/v1/diagonal/runs/{run_id}/settings')
    def dd_settings(run_id: str, body: DDSettingsBody, request: Request):
        guard(request)
        try:
            execution.dd_settings(run_id, body.manage, body.max_loss, body.overnight_limit, body.weekly_target_pct)
            return detail(run_id)
        except ExecutionError as exc:
            return fail(exc)

    @app.get('/api/v1/diagonal/replay')
    def dd_replay(index: Index = 'NIFTY', weekly_expiry: str = Query(pattern=DATE), hedge_expiry: str = Query(pattern=DATE),
                  buy_ce: float = Query(gt=0), sell_ce: float = Query(gt=0), sell_pe: float = Query(gt=0), buy_pe: float = Query(gt=0),
                  lots: int = Query(1, ge=1, le=50), max_loss: float | None = Query(None, gt=0), weekly_target_pct: float | None = Query(None, ge=20, le=95),
                  start: str | None = Query(None, pattern=DATE)):
        base = dict(index=index, source='FEED_RECORDER_1M_BARS', note='Only the recorded 1-minute feed is used; EOD history has ATM straddles only, so OTM monthly hedges cannot be priced from it.')
        if recorder is None or recorder.db is None:
            return dict(base, status='NOT_ENOUGH_DATA', reasons=['The feed recorder is not running'])
        sessions = sorted(s['session_date'] for s in recorder.sessions(limit=120))
        first = start or None
        sessions = [s for s in sessions if (first is None or s >= first) and s <= hedge_expiry]
        bars = {}
        for s in sessions:
            rows = [b for b in recorder.query(date.fromisoformat(s), index=index) if b['kind'] == 'INDEX' or b['expiry'] in (weekly_expiry, hedge_expiry)]
            if rows:
                bars[s] = rows
        lot = next((b['lot_size'] for rows in bars.values() for b in rows if b.get('lot_size') and b['kind'] in ('CE', 'PE')), None)
        if not bars or not lot:
            return dict(base, status='NOT_ENOUGH_DATA', sessions=sessions, reasons=['No recorded option bars for these expiries'])
        sel = dict(weekly_expiry=weekly_expiry, hedge_expiry=hedge_expiry, buy_ce=buy_ce, sell_ce=sell_ce, sell_pe=sell_pe, buy_pe=buy_pe)
        n = {k: lots for k in ('buy_ce', 'sell_ce', 'sell_pe', 'buy_pe')}

        def charges(rows):
            c = execution.charges_estimate(index, rows, lot)
            return c['round_trip_rupees']
        return dict(base, **diagonal_replay.run(bars, sel, n, lot, charges=charges, max_loss=max_loss, weekly_target_pct=weekly_target_pct), lot_size=lot, lots=lots)
