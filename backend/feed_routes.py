"""Read-only backtest API for WebSocket ticks, minute bars and execution records."""
import csv
import io
from datetime import date
from typing import Literal
from fastapi import HTTPException, Query
from fastapi.responses import Response

COLUMNS = ['minute', 'tradingsymbol', 'name', 'kind', 'expiry', 'strike', 'lot_size', 'open', 'high', 'low', 'close', 'bid', 'ask',
           'volume', 'volume_delta', 'oi', 'ticks', 'instrument_token']


def mount_feed(app, recorder, execution):
    def need_db():
        if recorder.db is None:
            raise HTTPException(503, 'Feed storage unavailable')

    @app.get('/api/v1/feed/status')
    def feed_status() -> dict:
        return dict(recorder.status(), sessions=recorder.sessions(10) if recorder.db is not None else [])

    @app.get('/api/v1/feed/sessions')
    def feed_sessions(limit: int = Query(60, ge=1, le=1000)) -> dict:
        need_db()
        return dict(sessions=recorder.sessions(limit))

    @app.get('/api/v1/feed/ticks')
    def tick_history(session: date, instrument_token: int | None = Query(None, ge=1),
                     after_id: int = Query(0, ge=0, le=2**63 - 1),
                     limit: int = Query(10_000, ge=1, le=50_000)) -> dict:
        need_db()
        rows, has_more = recorder.query_ticks(session, instrument_token, after_id, limit)
        return dict(session=str(session), count=len(rows), rows=rows,
                    next_after_id=rows[-1]['id'] if has_more else None)

    @app.get('/api/v1/feed/bars')
    def feed_bars(session: date, index: Literal['NIFTY', 'BANKNIFTY'] | None = None, expiry: date | None = None,
                  option_type: Literal['CE', 'PE'] | None = None, strike: float | None = None,
                  format: Literal['json', 'csv'] = 'json', limit: int = Query(200000, ge=1, le=500000)):
        need_db()
        rows = recorder.query(session, index, expiry, option_type, strike, limit)
        if format == 'json':
            return dict(session=str(session), interval='1m', time_basis='UTC bar start', count=len(rows), rows=rows)
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=COLUMNS, lineterminator='\n')
        w.writeheader()
        w.writerows(rows)
        name = 'feed_%s%s.csv' % (session, '_' + index if index else '')
        return Response(buf.getvalue(), media_type='text/csv', headers={'Content-Disposition': 'attachment; filename="%s"' % name})

    @app.get('/api/v1/execution/export')
    def execution_export(start: date, end: date, book: Literal['PAPER', 'LIVE'] | None = None) -> dict:
        if execution.db is None:
            raise HTTPException(503, 'Execution storage unavailable')
        if end < start or (end - start).days > 366:
            raise HTTPException(422, 'end must be on or after start and within 366 days')
        runs = execution.export(start, end, book)
        return dict(start=str(start), end=str(end), book=book or 'ALL', count=len(runs), runs=runs,
                    note='Runs keep mode PAPER or LIVE. Paper fills record their quote basis (BID/ASK/LTP); real fills record Kite average prices (KITE).')
