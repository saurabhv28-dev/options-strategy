"""Technical indicators on the underlying index (pure functions, no I/O).

Candles are dicts with time, open, high, low, close and optional volume, oldest first. Every indicator
returns None when it does not have enough candles; nothing is extrapolated. Signal labels describe
where the value sits; they are descriptions, not forecasts.
"""
import math

RULES = dict(rsi=14, ema=20, macd=(12, 26, 9), bollinger=(20, 2.0), adx=14,
             rsi_bands=(30, 70), adx_trend=(20, 25), bollinger_near=0.15)


def ema_series(values, n):
    if len(values) < n:
        return []
    k = 2 / (n + 1)
    out = [sum(values[:n]) / n]
    for v in values[n:]:
        out.append(v * k + out[-1] * (1 - k))
    return out


def rsi(closes, n=RULES['rsi']):
    if len(closes) < n + 1:
        return None
    deltas = [b - a for a, b in zip(closes, closes[1:])]
    gain = sum(max(d, 0) for d in deltas[:n]) / n
    loss = sum(max(-d, 0) for d in deltas[:n]) / n
    for d in deltas[n:]:            # Wilder smoothing
        gain = (gain * (n - 1) + max(d, 0)) / n
        loss = (loss * (n - 1) + max(-d, 0)) / n
    if loss == 0:
        return 100.0 if gain > 0 else 50.0
    return 100 - 100 / (1 + gain / loss)


def macd(closes, fast=RULES['macd'][0], slow=RULES['macd'][1], signal=RULES['macd'][2]):
    if len(closes) < slow + signal - 1:
        return None
    f, s = ema_series(closes, fast), ema_series(closes, slow)
    line = [a - b for a, b in zip(f[slow - fast:], s)]
    sig = ema_series(line, signal)
    return dict(macd=line[-1], signal=sig[-1], histogram=line[-1] - sig[-1])


def bollinger(closes, n=RULES['bollinger'][0], k=RULES['bollinger'][1]):
    if len(closes) < n:
        return None
    window = closes[-n:]
    mid = sum(window) / n
    sd = math.sqrt(sum((c - mid) ** 2 for c in window) / n)
    upper, lower = mid + k * sd, mid - k * sd
    pct_b = (closes[-1] - lower) / (upper - lower) if upper > lower else 0.5
    return dict(middle=mid, upper=upper, lower=lower, percent_b=pct_b)


def adx(candles, n=RULES['adx']):
    if len(candles) < 2 * n + 1:
        return None
    trs, pdm, ndm = [], [], []
    for a, b in zip(candles, candles[1:]):
        up, down = b['high'] - a['high'], a['low'] - b['low']
        pdm.append(up if up > down and up > 0 else 0.0)
        ndm.append(down if down > up and down > 0 else 0.0)
        trs.append(max(b['high'] - b['low'], abs(b['high'] - a['close']), abs(b['low'] - a['close'])))

    def wilder(xs):
        acc = [sum(xs[:n])]
        for x in xs[n:]:
            acc.append(acc[-1] - acc[-1] / n + x)
        return acc
    tr, p, m = wilder(trs), wilder(pdm), wilder(ndm)
    dx, pdi, ndi = [], None, None
    for t, a, b in zip(tr, p, m):
        pdi, ndi = (100 * a / t, 100 * b / t) if t else (0.0, 0.0)
        dx.append(100 * abs(pdi - ndi) / (pdi + ndi) if pdi + ndi else 0.0)
    value = sum(dx[:n]) / n
    for d in dx[n:]:
        value = (value * (n - 1) + d) / n
    return dict(adx=value, plus_di=pdi, minus_di=ndi)


def vwap(candles):
    """Session VWAP from candles that carry traded volume (index futures; the cash index has none)."""
    vol = sum(c.get('volume') or 0 for c in candles)
    if not candles or vol <= 0:
        return None
    return sum((c['high'] + c['low'] + c['close']) / 3 * (c.get('volume') or 0) for c in candles) / vol


def resample(minute_path, minutes=5):
    """Minute (time, price) points into OHLC candles on fixed clock buckets. Empty buckets stay empty."""
    buckets = {}
    for t, price in minute_path:
        if price is None:
            continue
        key = t.replace(minute=t.minute - t.minute % minutes, second=0, microsecond=0)
        c = buckets.get(key)
        if c is None:
            buckets[key] = dict(time=key, open=price, high=price, low=price, close=price, volume=0)
        else:
            c['high'], c['low'], c['close'] = max(c['high'], price), min(c['low'], price), price
    return [buckets[k] for k in sorted(buckets)]


def _item(key, label, value, signal, tone, detail=None):
    return dict(key=key, label=label, value=value, signal=signal, tone=tone, detail=detail, status='AVAILABLE' if value is not None else 'UNAVAILABLE')


def summarize(candles, last_price=None, vwap_value=None, vix=None, pcr=None):
    """Indicator panel for the UI. Tones: bullish / bearish / neutral describe position, not a forecast."""
    closes = [c['close'] for c in candles]
    price = last_price if last_price is not None else (closes[-1] if closes else None)
    items = []
    r = rsi(closes)
    lo, hi = RULES['rsi_bands']
    items.append(_item('rsi', 'RSI (14)', r, None if r is None else 'OVERSOLD' if r < lo else 'OVERBOUGHT' if r > hi else 'NEUTRAL',
                       None if r is None else 'bearish' if r < 45 else 'bullish' if r > 55 else 'neutral'))
    items.append(_item('vwap', 'VWAP (futures)', vwap_value, None if vwap_value is None or price is None else 'ABOVE' if price > vwap_value else 'BELOW',
                       None if vwap_value is None or price is None else 'bullish' if price > vwap_value else 'bearish',
                       'Index future volume-weighted average price for the session'))
    e = ema_series(closes, RULES['ema'])
    e = e[-1] if e else None
    items.append(_item('ema20', 'EMA 20', e, None if e is None or price is None else 'ABOVE' if price > e else 'BELOW',
                       None if e is None or price is None else 'bullish' if price > e else 'bearish'))
    b = bollinger(closes)
    if b:
        pb, near = b['percent_b'], RULES['bollinger_near']
        sig = 'NEAR LOWER' if pb < near else 'NEAR UPPER' if pb > 1 - near else 'INSIDE'
        items.append(_item('bollinger', 'Bollinger %B', pb, sig, 'bearish' if pb < near else 'bullish' if pb > 1 - near else 'neutral',
                           'Band %.0f–%.0f' % (b['lower'], b['upper'])))
    else:
        items.append(_item('bollinger', 'Bollinger %B', None, None, None))
    m = macd(closes)
    items.append(_item('macd', 'MACD', m['macd'] if m else None, None if not m else 'BULLISH' if m['histogram'] > 0 else 'BEARISH',
                       None if not m else 'bullish' if m['histogram'] > 0 else 'bearish',
                       None if not m else 'Signal %.1f · histogram %.1f' % (m['signal'], m['histogram'])))
    a = adx(candles)
    weak, strong = RULES['adx_trend']
    items.append(_item('adx', 'ADX (14)', a['adx'] if a else None,
                       None if not a else 'WEAK TREND' if a['adx'] < weak else 'STRONG TREND' if a['adx'] >= strong else 'MODERATE', 'neutral' if a else None,
                       None if not a else '+DI %.1f · −DI %.1f' % (a['plus_di'], a['minus_di'])))
    items.append(_item('vix', 'India VIX', vix, None if vix is None else 'LOW' if vix < 12 else 'HIGH' if vix > 20 else 'NORMAL', 'neutral' if vix is not None else None))
    items.append(_item('pcr', 'PCR (OI, window)', pcr, None if pcr is None else 'PUT HEAVY' if pcr > 1.2 else 'CALL HEAVY' if pcr < 0.8 else 'BALANCED',
                       None if pcr is None else 'bullish' if pcr > 1.2 else 'bearish' if pcr < 0.8 else 'neutral',
                       'Put OI / call OI over the subscribed strike window'))
    return items
