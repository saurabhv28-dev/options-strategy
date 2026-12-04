"""Cash (equity) segment: portfolio holdings, funds, day positions and CNC/MIS order placement.

Lives alongside the options execution path without touching it. All calls need a live Kite session."""
from typing import Literal
from fastapi import HTTPException, Query, Request
from pydantic import BaseModel, Field
from backend.live_broker import classify, inr
from backend.market_data import iso
from datetime import datetime, timezone
import logging
import threading
import time

log = logging.getLogger(__name__)

EQUITY_CACHE_TTL = 3600

OrderType = Literal['LIMIT', 'MARKET', 'SL', 'SL-M']
Product = Literal['CNC', 'MIS']
Side = Literal['BUY', 'SELL']
Exchange = Literal['NSE', 'BSE']


class PlaceOrderBody(BaseModel):
    tradingsymbol: str
    side: Side
    quantity: int = Field(ge=1, le=100000)
    order_type: OrderType = 'LIMIT'
    product: Product = 'CNC'
    price: float | None = Field(None, ge=0)
    trigger_price: float | None = Field(None, ge=0)
    exchange: Exchange = 'NSE'


class ModifyOrderBody(BaseModel):
    quantity: int | None = Field(None, ge=1, le=100000)
    price: float | None = Field(None, ge=0)
    trigger_price: float | None = Field(None, ge=0)
    order_type: OrderType | None = None


def _require_auth(market):
    if not market.authenticated:
        raise HTTPException(401, 'Log in with Kite first.')


def _safe(fn, fallback=None):
    try:
        return fn()
    except Exception as exc:
        e = classify(exc)
        if e.code == 'KITE_SESSION_EXPIRED':
            raise HTTPException(401, 'Kite session expired; log in again.')
        log.warning('cash: %s — %s', e.code, e.message)
        return fallback


def mount_cash(app, market):
    adapter = market.adapter
    _eq_lock = threading.Lock()
    _eq_cache = {'instruments': [], 'at': 0.0}

    def _equity_instruments():
        now = time.monotonic()
        with _eq_lock:
            if _eq_cache['instruments'] and now - _eq_cache['at'] < EQUITY_CACHE_TTL:
                return _eq_cache['instruments']
        try:
            raw = adapter.client.instruments('NSE')
        except Exception:
            with _eq_lock:
                return _eq_cache['instruments']
        rows = []
        for r in raw:
            if r.get('instrument_type') not in ('EQ', '', None):
                continue
            sym = r.get('tradingsymbol', '')
            name = r.get('name', '')
            if not sym:
                continue
            rows.append(dict(tradingsymbol=sym, name=name, exchange='NSE',
                             instrument_token=r.get('instrument_token'),
                             lot_size=int(r.get('lot_size') or 1),
                             tick_size=float(r.get('tick_size') or 0.05)))
        with _eq_lock:
            _eq_cache['instruments'] = rows
            _eq_cache['at'] = now
        log.info('cash: loaded %d equity instruments', len(rows))
        return rows

    @app.get('/api/v1/cash/instruments')
    def search_instruments(q: str = Query('', min_length=1, max_length=50), limit: int = Query(15, ge=1, le=50)):
        _require_auth(market)
        instruments = _equity_instruments()
        if not instruments:
            raise HTTPException(503, 'Instrument list not loaded yet. Try again in a moment.')
        query = q.upper().strip()
        exact, prefix, contains = [], [], []
        for inst in instruments:
            sym = inst['tradingsymbol'].upper()
            name = (inst.get('name') or '').upper()
            if sym == query:
                exact.append(inst)
            elif sym.startswith(query) or name.startswith(query):
                prefix.append(inst)
            elif query in sym or query in name:
                contains.append(inst)
        prefix.sort(key=lambda x: x['tradingsymbol'])
        contains.sort(key=lambda x: x['tradingsymbol'])
        results = (exact + prefix + contains)[:limit]
        return dict(status='OK', results=results, count=len(results))

    @app.get('/api/v1/cash/holdings')
    def holdings(request: Request):
        _require_auth(market)
        try:
            raw = adapter.holdings()
        except Exception as exc:
            e = classify(exc)
            raise HTTPException(502, f'{e.code}: {e.message}')
        rows = []
        total_invested = 0.0
        total_current = 0.0
        total_pnl = 0.0
        total_day_change = 0.0
        for h in raw:
            qty = int(h.get('quantity') or 0)
            if qty == 0:
                continue
            avg = float(h.get('average_price') or 0)
            ltp = float(h.get('last_price') or 0)
            close = float(h.get('close_price') or 0)
            invested = avg * qty
            current = ltp * qty
            pnl = current - invested
            day_change = (ltp - close) * qty if close else 0
            pnl_pct = (pnl / invested * 100) if invested else 0
            day_pct = ((ltp - close) / close * 100) if close else 0
            total_invested += invested
            total_current += current
            total_pnl += pnl
            total_day_change += day_change
            rows.append(dict(
                tradingsymbol=h.get('tradingsymbol', ''),
                exchange=h.get('exchange', 'NSE'),
                isin=h.get('isin', ''),
                quantity=qty,
                t1_quantity=int(h.get('t1_quantity') or 0),
                average_price=round(avg, 2),
                last_price=round(ltp, 2),
                close_price=round(close, 2),
                invested_value=round(invested, 2),
                current_value=round(current, 2),
                pnl=round(pnl, 2),
                pnl_pct=round(pnl_pct, 2),
                day_change=round(day_change, 2),
                day_change_pct=round(day_pct, 2),
                product=h.get('product', 'CNC'),
                collateral_quantity=int(h.get('collateral_quantity') or 0),
                collateral_type=h.get('collateral_type'),
            ))
        rows.sort(key=lambda r: abs(r['current_value']), reverse=True)
        return dict(
            status='OK',
            holdings=rows,
            count=len(rows),
            total_invested=round(total_invested, 2),
            total_current=round(total_current, 2),
            total_pnl=round(total_pnl, 2),
            total_pnl_pct=round(total_pnl / total_invested * 100, 2) if total_invested else 0,
            total_day_change=round(total_day_change, 2),
            as_of=datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'),
        )

    @app.get('/api/v1/cash/funds')
    def funds(request: Request):
        _require_auth(market)
        try:
            m = adapter.margins('equity')
        except Exception as exc:
            e = classify(exc)
            raise HTTPException(502, f'{e.code}: {e.message}')
        avail = m.get('available') or {}
        used = m.get('utilised') or {}
        return dict(
            status='OK',
            net=float(m.get('net') or 0),
            cash=float(avail.get('cash') or 0),
            live_balance=float(avail.get('live_balance') or 0),
            collateral=float(avail.get('collateral') or 0),
            opening_balance=float(avail.get('opening_balance') or 0),
            used_debits=float(used.get('debits') or 0),
            used_exposure=float(used.get('exposure') or 0),
            used_span=float(used.get('span') or 0),
            used_holding_sales=float(used.get('holding_sales') or 0),
            used_turnover=float(used.get('turnover') or 0),
            as_of=datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'),
        )

    @app.get('/api/v1/cash/positions')
    def positions(request: Request):
        _require_auth(market)
        try:
            raw = adapter.positions()
        except Exception as exc:
            e = classify(exc)
            raise HTTPException(502, f'{e.code}: {e.message}')
        rows = []
        for bucket in ('day', 'net'):
            for p in (raw.get(bucket) or []):
                if p.get('exchange') not in ('NSE', 'BSE'):
                    continue
                qty = int(p.get('quantity') or 0)
                rows.append(dict(
                    tradingsymbol=p.get('tradingsymbol', ''),
                    exchange=p.get('exchange', 'NSE'),
                    product=p.get('product', ''),
                    quantity=qty,
                    buy_quantity=int(p.get('buy_quantity') or 0),
                    sell_quantity=int(p.get('sell_quantity') or 0),
                    average_price=float(p.get('average_price') or 0),
                    last_price=float(p.get('last_price') or 0),
                    pnl=float(p.get('pnl') or 0),
                    m2m=float(p.get('m2m') or 0),
                    buy_value=float(p.get('buy_value') or 0),
                    sell_value=float(p.get('sell_value') or 0),
                    bucket=bucket,
                ))
        return dict(status='OK', positions=rows)

    @app.get('/api/v1/cash/orders')
    def orders(request: Request):
        _require_auth(market)
        try:
            raw = adapter.orders()
        except Exception as exc:
            e = classify(exc)
            raise HTTPException(502, f'{e.code}: {e.message}')
        rows = []
        for o in (raw or []):
            if o.get('exchange') not in ('NSE', 'BSE'):
                continue
            rows.append(dict(
                order_id=o.get('order_id', ''),
                tradingsymbol=o.get('tradingsymbol', ''),
                exchange=o.get('exchange', 'NSE'),
                side=o.get('transaction_type', ''),
                order_type=o.get('order_type', ''),
                product=o.get('product', ''),
                quantity=int(o.get('quantity') or 0),
                filled_quantity=int(o.get('filled_quantity') or 0),
                pending_quantity=int(o.get('pending_quantity') or 0),
                price=float(o.get('price') or 0),
                trigger_price=float(o.get('trigger_price') or 0),
                average_price=float(o.get('average_price') or 0),
                status=o.get('status', ''),
                status_message=o.get('status_message'),
                placed_at=o.get('order_timestamp') or o.get('exchange_timestamp') or '',
                tag=o.get('tag', ''),
            ))
        rows.sort(key=lambda r: r['placed_at'], reverse=True)
        return dict(status='OK', orders=rows)

    @app.post('/api/v1/cash/order')
    def place_order(body: PlaceOrderBody, request: Request):
        _require_auth(market)
        if body.order_type == 'LIMIT' and not body.price:
            raise HTTPException(422, 'Price required for LIMIT orders.')
        if body.order_type in ('SL', 'SL-M') and not body.trigger_price:
            raise HTTPException(422, 'Trigger price required for SL orders.')
        try:
            order_id = adapter.place_equity(
                tradingsymbol=body.tradingsymbol,
                side=body.side,
                quantity=body.quantity,
                order_type=body.order_type,
                product=body.product,
                price=body.price,
                trigger_price=body.trigger_price,
                exchange=body.exchange,
            )
        except Exception as exc:
            e = classify(exc)
            raise HTTPException(502, f'{e.code}: {e.message}')
        return dict(status='OK', order_id=str(order_id))

    @app.put('/api/v1/cash/order/{order_id}')
    def modify_order(order_id: str, body: ModifyOrderBody, request: Request):
        _require_auth(market)
        kwargs = {}
        if body.quantity is not None:
            kwargs['quantity'] = body.quantity
        if body.price is not None:
            kwargs['price'] = body.price
        if body.trigger_price is not None:
            kwargs['trigger_price'] = body.trigger_price
        if body.order_type is not None:
            kwargs['order_type'] = body.order_type
        if not kwargs:
            raise HTTPException(422, 'Nothing to modify.')
        try:
            adapter.modify_equity(order_id, **kwargs)
        except Exception as exc:
            e = classify(exc)
            raise HTTPException(502, f'{e.code}: {e.message}')
        return dict(status='OK', order_id=order_id)

    @app.delete('/api/v1/cash/order/{order_id}')
    def cancel_order(order_id: str, request: Request):
        _require_auth(market)
        try:
            adapter.cancel(order_id)
        except Exception as exc:
            e = classify(exc)
            raise HTTPException(502, f'{e.code}: {e.message}')
        return dict(status='OK', order_id=order_id)
