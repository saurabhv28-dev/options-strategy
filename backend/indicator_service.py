"""Underlying-index technical indicators, refreshed once a minute off the collector thread.

Primary source: Kite historical 5-minute candles of the cash index (multi-session warm-up) and 1-minute candles
of the nearest index future for VWAP (the cash index carries no volume). If the historical API is unavailable,
today's M2 one-minute index snapshots are resampled to 5-minute candles and VWAP is reported unavailable.
"""
import threading
import time
from datetime import timedelta
from backend.indicators import summarize, resample, vwap, rsi, macd, adx, bollinger
from backend.market_calendar import IST
from backend.market_data import iso, stamp

INDICES = ('NIFTY', 'BANKNIFTY')


def candles_from_kite(raw):
    return [dict(time=stamp(r['date']), open=float(r['open']), high=float(r['high']), low=float(r['low']), close=float(r['close']),
                 volume=float(r.get('volume') or 0)) for r in raw or []]


class IndicatorService:
    def __init__(self, market, regime, interval=60):
        self.market, self.regime, self.interval = market, regime, interval
        self.lock = threading.RLock()
        self.cache = {}
        self.next_due = 0
        self.worker = None

    def attach(self):
        self.market.extensions['indicators'] = self
        return self

    def desired_tokens(self):
        return set()

    def cycle(self):
        if time.monotonic() < self.next_due or (self.worker and self.worker.is_alive()) or not self.market.authenticated:
            return
        self.next_due = time.monotonic() + self.interval
        self.worker = threading.Thread(target=self.refresh_all, name='indicators', daemon=True)
        self.worker.start()

    def refresh_all(self):
        for index in INDICES:
            try:
                self.refresh(index)
            except Exception as exc:  # A failed refresh keeps the previous panel and records why.
                with self.lock:
                    self.cache.setdefault(index, {})['error'] = 'REFRESH_' + type(exc).__name__.upper()

    def refresh(self, index):
        m = self.market
        with m.lock:
            now = m.clock()
            token, fut = m.spots.get(index), m.futures.get(index)
            q = m.quotes.get(token)
            last = q['ltp'] if q and m.quote_status(q) in ('LIVE', 'DELAYED') else None
        vix = m.vix()
        local = now.astimezone(IST)
        errors, candles, source, vwap_value = [], [], None, None
        if token:
            try:
                candles = candles_from_kite(m.adapter.historical(token, (local - timedelta(days=7)).replace(tzinfo=None), local.replace(tzinfo=None), '5minute'))
                source = 'KITE_HISTORICAL_5MINUTE'
            except Exception as exc:
                errors.append('INDEX_HISTORY_' + type(exc).__name__.upper())
        if not candles and self.regime is not None:
            candles = resample(self.regime.spot_path(index, local.date()), 5)
            source = 'M2_MINUTE_SNAPSHOTS_TODAY' if candles else None
        if fut:
            try:
                start = local.replace(hour=9, minute=15, second=0, microsecond=0, tzinfo=None)
                vwap_value = vwap(candles_from_kite(m.adapter.historical(fut['instrument_token'], start, local.replace(tzinfo=None), 'minute')))
            except Exception as exc:
                errors.append('FUTURE_HISTORY_' + type(exc).__name__.upper())
        else:
            errors.append('INDEX_FUTURE_NOT_LISTED')
        pcr = None
        if self.regime is not None:
            oi = self.regime.live_window_oi(index) or {}
            pcr = oi.get('pcr') if oi.get('status') == 'OK' else None
        closes = [c['close'] for c in candles]
        m5, a5, b5 = macd(closes), adx(candles), bollinger(closes)
        raw = dict(rsi=rsi(closes), macd_hist=m5['histogram'] if m5 else None, adx=a5['adx'] if a5 else None,
                   plus_di=a5['plus_di'] if a5 else None, minus_di=a5['minus_di'] if a5 else None,
                   percent_b=b5['percent_b'] if b5 else None, vwap=vwap_value, pcr=pcr, last_candle=iso(candles[-1]['time']) if candles else None)
        items = summarize(candles, last, vwap_value, vix['value'] if vix['data_status'] in ('LIVE', 'DELAYED', 'MARKET_CLOSED') else None, pcr)
        with self.lock:
            self.cache[index] = dict(status='OK' if candles else 'NO_CANDLES', computed_at=iso(now), candle_source=source, candles=len(candles),
                                     candle_interval='5minute', last_candle=iso(candles[-1]['time']) if candles else None,
                                     future=fut['tradingsymbol'] if fut else None, errors=errors, error=None, items=items, raw=raw)

    def raw(self, index):
        """Numeric 5-minute values for the exit engine (rsi, macd_hist, adx, percent_b, vwap, pcr); {} before the first refresh."""
        with self.lock:
            return dict((self.cache.get(index) or {}).get('raw') or {})

    def panel(self, index):
        with self.lock:
            p = self.cache.get(index)
        if p is None:
            return dict(status='NOT_COMPUTED', reason='Waiting for the first refresh after Kite login', items=[])
        p = {k: v for k, v in p.items() if k != 'raw'}
        return dict(p, method='5-minute candles of the cash index; VWAP from the nearest index future (1-minute). Labels describe position, not forecasts.')
