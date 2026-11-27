"""Exit, profit-booking and leg-cut rules (plan v2, 24 Nov 2026). Pure functions: no I/O, no clock, no database.

The execution service feeds these with live marks every few seconds (the fast lane) and with indicator, regime and
pattern context once a minute. Every number lives in SETTINGS so tuning never needs a code change.

* Scores are additive. Each signal adds its own points; a missing signal adds nothing and never blocks the others.
* Profit targets are a share of today's achievable time decay (to the 15:15 square-off), so days to expiry is built in.
* Hard exits (square-off, max loss, the fixed leg stop) are not decided here; the service always applies them.
"""
import math
from datetime import time as dtime

SETTINGS = dict(
    fast_seconds=2,                 # fast-lane period
    no_risk_after=dtime(14, 45),    # nothing that adds risk after this (entries, re-entries, rolls, wings)
    square_off=dtime(15, 15),       # every open position is closed from here
    flat_by=dtime(15, 20),          # loud alert if anything is still open
    session_minutes=375,            # 09:15 to 15:30
    # exit score
    score_down_seconds=180,         # a lower score is applied only after it has held this long
    half_book_score=40,
    danger_score=80,
    floor_buffer_min=500.0,         # trailing floor starts once net profit clears max(this, 2 x exit charges)
    dlc_floor_buffer_min=1500.0,    # DLC: higher buffer so the trail doesn't lock in before the leg engine can work
    floor_buffer_mult=2.0,
    dlc_giveback_min=0.40,          # DLC: giveback never tightens below this, so normal straddle swings don't trip the floor
    spike_pct=8.0, spike_seconds=180,   # short premium jump that exits a plain straddle / condor
    # leg engine (DYNAMIC_LEG_CUTTING)
    leg_stop_pct=40.0, leg_stop_pct_0dte=60.0,
    leg_cut_score=50, leg_cut_reads=2,
    leg_jump_pct=25.0, leg_jump_seconds=180,
    reentry_score=60, reentry_closes=2, max_reentries=2, reentry_max_loss_frac=0.7,
    # loss confirmation (soft exits)
    hold_reask_seconds=300, hold_reask_worse=0.25,
)


# ------------------------------------------------------------------ time and decay
def minute_of_day(local):
    return local.hour * 60 + local.minute + local.second / 60.0


def minutes_to(local, t):
    return max(0.0, (t.hour * 60 + t.minute) - minute_of_day(local))


def norm_cdf(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def bs_price(kind, S, K, T, iv):
    """Black-Scholes, zero rates. T in years of trading time."""
    if T <= 0 or iv <= 0:
        return max(0.0, S - K) if kind == 'CE' else max(0.0, K - S)
    sd = iv * math.sqrt(T)
    d1 = (math.log(S / K) + 0.5 * sd * sd) / sd
    d2 = d1 - sd
    if kind == 'CE':
        return S * norm_cdf(d1) - K * norm_cdf(d2)
    return K * norm_cdf(-d2) - S * norm_cdf(-d1)


def implied_vol(kind, price, S, K, T):
    intrinsic = max(0.0, S - K) if kind == 'CE' else max(0.0, K - S)
    if price is None or T <= 0 or price <= intrinsic + 0.05:
        return None
    lo, hi = 0.01, 3.0
    if bs_price(kind, S, K, T, hi) < price:
        return None
    for _ in range(60):
        mid = (lo + hi) / 2
        if bs_price(kind, S, K, T, mid) > price:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


def trading_minutes(local, trading_dte, until):
    """Trading minutes to expiry from `local`, and from the `until` clock time today."""
    day = SETTINGS['session_minutes'] * (trading_dte or 0)
    end = dtime(15, 30)
    return day + minutes_to(local, end), day + max(0.0, (end.hour * 60 + end.minute) - (until.hour * 60 + until.minute))


def leg_decay(kind, ltp, spot, strike, trading_dte, local):
    """Per-unit premium that time alone removes between now and the square-off, spot and IV unchanged.
    Black-Scholes with the leg's own implied volatility; the square-root-of-time rule when IV cannot be solved."""
    if ltp is None or ltp <= 0 or trading_dte is None:
        return None, None
    t_now, t_end = trading_minutes(local, trading_dte, SETTINGS['square_off'])
    if t_now <= t_end:
        return 0.0, 'AFTER_SQUARE_OFF'
    year = SETTINGS['session_minutes'] * 252
    if spot and strike:
        iv = implied_vol(kind, ltp, spot, strike, t_now / year)
        if iv:
            return max(0.0, ltp - bs_price(kind, spot, strike, t_end / year, iv)), 'BLACK_SCHOLES_IV'
    return ltp * (1 - math.sqrt(t_end / t_now)), 'SQRT_TIME'


def achievable_rupees(legs, spot, trading_dte, local):
    """Position-level achievable decay in rupees: short legs earn it, long wings pay it. None if any leg is unpriced."""
    total, basis = 0.0, set()
    for l in legs:
        d, b = leg_decay(l['option_type'], l.get('ltp'), spot, l['strike'], trading_dte, local)
        if d is None:
            return None, None
        basis.add(b)
        total += d * l['quantity'] * (1 if l['side'] == 'SELL' else -1)
    return total, '+'.join(sorted(basis))


# ------------------------------------------------------------------ exit score
def _add(items, key, label, points):
    items.append(dict(key=key, label=label, points=points))


def exit_score(ctx):
    """ctx keys (any may be missing): regime{direction, conviction, volatility_trend}, vix, vix_entry, prem_change_10m,
    adx, adx_prev, percent_b, rsi, macd_hist, cushion_used, toward_vwap, patterns[names], pcr, pcr_entry, dte, local.
    Returns (score 0-100, items, missing count, signals counted)."""
    items, have, missing = [], 0, 0
    r = ctx.get('regime') or {}
    d, c = r.get('direction'), r.get('conviction')
    if d in ('BULLISH', 'BEARISH', 'SIDEWAYS'):
        have += 1
        if d == 'SIDEWAYS':
            _add(items, 'regime', 'Regime sideways, %s conviction' % (c or '?').lower(), 0 if c == 'HIGH' else 5)
        else:
            _add(items, 'regime', 'Regime %s, %s conviction' % (d.lower(), (c or '?').lower()), dict(LOW=5, MODERATE=10, HIGH=20).get(c, 10))
        if r.get('volatility_trend') == 'EXPANDING':
            _add(items, 'vol_trend', 'Regime volatility expanding', 10)
    else:
        missing += 1
    if ctx.get('vix') and ctx.get('vix_entry'):
        have += 1
        rise = 100 * (ctx['vix'] / ctx['vix_entry'] - 1)
        if rise >= 3:
            _add(items, 'vix', 'VIX +%.1f%% since entry' % rise, min(15, 5 * int(rise // 3)))
    else:
        missing += 1
    p = ctx.get('prem_change_10m')
    if p is not None:
        have += 1
        if p > 6:
            _add(items, 'premium', 'Short premium +%.1f%% in 10 min' % p, 20)
        elif p > 3:
            _add(items, 'premium', 'Short premium +%.1f%% in 10 min' % p, 10)
    else:
        missing += 1
    a = ctx.get('adx')
    if a is not None:
        have += 1
        if a > 25 and ctx.get('adx_prev') is not None and a > ctx['adx_prev']:
            _add(items, 'adx', 'ADX %.0f and rising' % a, 15)
        elif a >= 20:
            _add(items, 'adx', 'ADX %.0f' % a, 5)
    else:
        missing += 1
    pb = ctx.get('percent_b')
    if pb is not None:
        have += 1
        if pb < 0 or pb > 1:
            _add(items, 'bollinger', 'Price outside the Bollinger bands', 10)
    else:
        missing += 1
    rs, h = ctx.get('rsi'), ctx.get('macd_hist')
    if rs is not None and h is not None:
        have += 1
        if (rs > 70 and h > 0) or (rs < 30 and h < 0):
            _add(items, 'momentum', 'RSI %.0f with MACD agreeing' % rs, 10)
    else:
        missing += 1
    cu = ctx.get('cushion_used')
    if cu is not None:
        have += 1
        pts = 20 if cu > 0.75 else 10 if cu >= 0.5 else 0
        if pts:
            pts += 5 if ctx.get('toward_vwap') else 0
            _add(items, 'cushion', '%.0f%% of the cushion to breakeven used' % (100 * cu), pts)
    else:
        missing += 1
    pats = set(ctx.get('patterns') or ())
    if pats & {'GRADUAL_DRIFT', 'WHIPSAW', 'VOL_EXPANSION'}:
        _add(items, 'patterns', 'Pattern: ' + ', '.join(sorted(pats & {'GRADUAL_DRIFT', 'WHIPSAW', 'VOL_EXPANSION'})).lower().replace('_', ' '), 15)
    elif 'THETA_DECAY_TRAP' in pats:
        _add(items, 'patterns', 'Pattern: theta decay trap', 10)
    if ctx.get('pcr') is not None and ctx.get('pcr_entry') is not None:
        have += 1
        if abs(ctx['pcr'] - ctx['pcr_entry']) > 0.2:
            _add(items, 'pcr', 'PCR moved %.2f since entry' % (ctx['pcr'] - ctx['pcr_entry']), 5)
    else:
        missing += 1
    local = ctx.get('local')
    if ctx.get('dte') == 0 and local is not None and minute_of_day(local) >= 14 * 60 + 30:
        _add(items, 'expiry_pm', 'Expiry-day afternoon', 10)
    if missing > have:
        _add(items, 'thin_data', 'More than half the inputs missing', 10)
    return min(100, sum(i['points'] for i in items)), items, missing, have


def curves(strategy, score):
    """(target share of achievable decay, give-back share of peak profit) for a score 0-100."""
    s = max(0.0, min(1.0, (score or 0) / 100.0))
    if strategy == 'IRON_CONDOR':
        k = 0.0 if s <= 0.5 else (s - 0.5) / 0.5
        return 0.80 - 0.30 * k, 0.50 - 0.25 * k
    return 0.70 - 0.40 * s, 0.35 - 0.25 * s


def settle_score(state, raw, now_ts):
    """Up at once, down only after the lower reading has held for score_down_seconds. Mutates and returns state."""
    eff = state.get('score_eff')
    if eff is None or raw >= eff:
        state['score_eff'], state['lower_since'] = raw, None
    else:
        since = state.get('lower_since') or now_ts
        state['lower_since'] = since
        if now_ts - since >= SETTINGS['score_down_seconds']:
            state['score_eff'], state['lower_since'] = raw, None
    state['score_raw'] = raw
    return state


def trail(state, net, giveback, buffer):
    """Raise the peak and the floor (never lowered). Returns True when net profit has fallen through the floor."""
    if net is None:
        return False
    state['peak'] = max(state.get('peak') or 0.0, net)
    if state['peak'] < buffer:
        return False
    f = state['peak'] * (1 - giveback)
    state['floor'] = max(state.get('floor') or 0.0, f)
    return net <= state['floor']


def cushion_used(spot, shorts, credit_points):
    """Share of the cushion from the short strike to the breakeven already used. shorts: {CE: strike, PE: strike}."""
    if spot is None or not credit_points or credit_points <= 0 or not shorts:
        return None, None
    used, side = 0.0, None
    if 'CE' in shorts and spot > shorts['CE']:
        used, side = (spot - shorts['CE']) / credit_points, 'CE'
    if 'PE' in shorts and spot < shorts['PE']:
        u = (shorts['PE'] - spot) / credit_points
        if u > used:
            used, side = u, 'PE'
    return used, side


def breakeven_crossed(spot, shorts, credit_points):
    used, side = cushion_used(spot, shorts, credit_points)
    return (used is not None and used >= 1.0), side


# ------------------------------------------------------------------ one-minute tape indicators
def tape_signals(candles):
    """Completed one-minute candles of the index -> RSI 14, MACD histogram (and the previous one), EMA 9 slope, day high/low."""
    from backend.indicators import rsi, macd, ema_series
    closes = [c['close'] for c in candles]
    out = dict(candles=len(candles))
    out['rsi'] = rsi(closes) if len(closes) > 15 else None
    m, mp = (macd(closes), macd(closes[:-1])) if len(closes) > 36 else (None, None)
    out['macd_hist'] = m['histogram'] if m else None
    out['macd_hist_prev'] = mp['histogram'] if mp else None
    e = ema_series(closes, 9) if len(closes) >= 10 else []
    out['ema9_slope'] = e[-1] - e[-2] if len(e) >= 2 else None
    out['last_close'] = closes[-1] if closes else None
    out['prev_close'] = closes[-2] if len(closes) >= 2 else None
    if len(candles) >= 2:
        out['day_high_before'] = max(c['high'] for c in candles[:-1])
        out['day_low_before'] = min(c['low'] for c in candles[:-1])
        recent = candles[-6:-1]
        out['recent_high'] = max(c['high'] for c in recent) if recent else None
        out['recent_low'] = min(c['low'] for c in recent) if recent else None
        out['last_high'], out['last_low'] = candles[-1]['high'], candles[-1]['low']
    return out


def leg_threat(kind, strike, entry, ltp, spot, vwap, prev_close, tape, regime, patterns, losing_leg=None):
    """Threat to one short leg (kind CE hurts on a rise, PE on a fall). Returns (score, items)."""
    toward = 1 if kind == 'CE' else -1
    items = []
    if spot is not None and strike:
        past = toward * (spot - strike) / strike * 100
        if past >= 0.35:
            _add(items, 'past_strike', 'Spot %.2f%% past the strike' % past, 30)
        elif past >= 0.20:
            _add(items, 'past_strike', 'Spot %.2f%% past the strike' % past, 20)
        elif past >= 0.10:
            _add(items, 'past_strike', 'Spot %.2f%% past the strike' % past, 10)
    if ltp is not None and entry:
        up = 100 * (ltp / entry - 1)
        if up >= 20:
            _add(items, 'premium', 'Leg premium +%.0f%%' % up, 20)
        elif up >= 10:
            _add(items, 'premium', 'Leg premium +%.0f%%' % up, 10)
    t = tape or {}
    lc = t.get('last_close')
    if lc is not None:
        if kind == 'CE' and t.get('day_high_before') is not None and lc > t['day_high_before']:
            _add(items, 'breakout', '1-min close above the day high', 15)
        if kind == 'PE' and t.get('day_low_before') is not None and lc < t['day_low_before']:
            _add(items, 'breakout', '1-min close below the day low', 15)
    if vwap and spot is not None and toward * (spot - vwap) > 0 and (prev_close is None or abs(spot - vwap) > abs(prev_close - vwap)):
        _add(items, 'vwap', 'Spot on the leg side of VWAP and moving away', 10)
    h, hp = t.get('macd_hist'), t.get('macd_hist_prev')
    if h is not None and hp is not None and toward * h > 0 and abs(h) > abs(hp):
        _add(items, 'macd', '1-min MACD toward the leg and growing', 10)
    r, slope = t.get('rsi'), t.get('ema9_slope')
    if r is not None and slope is not None and ((kind == 'CE' and r > 60 and slope > 0) or (kind == 'PE' and r < 40 and slope < 0)):
        _add(items, 'rsi', '1-min RSI %.0f with EMA 9 sloping toward the leg' % r, 10)
    rg = regime or {}
    if rg.get('direction') == ('BULLISH' if kind == 'CE' else 'BEARISH') and rg.get('conviction') in ('MODERATE', 'HIGH'):
        _add(items, 'regime', 'Regime trending toward the leg', 10)
    pats = set(patterns or ())
    if 'GRADUAL_DRIFT' in pats and losing_leg == kind:
        _add(items, 'drift', 'Gradual drift against this leg', 15)
    if (rg.get('direction') == 'SIDEWAYS' and rg.get('conviction') == 'HIGH') or 'WHIPSAW' in pats:
        _add(items, 'chop', 'Chop guard (sideways or whipsaw)', -15)
    return max(0, sum(i['points'] for i in items)), items


def leg_reversal(kind, strike, cut_spot, extreme, spot, vwap, ltp, ltp_high, tape, regime):
    """Evidence that the move which cut this leg has turned. Returns (score, items)."""
    toward = 1 if kind == 'CE' else -1
    items = []
    if None not in (cut_spot, extreme, spot) and toward * (extreme - cut_spot) > 0:
        back = toward * (extreme - spot) / (toward * (extreme - cut_spot))
        if back >= 0.5:
            _add(items, 'retrace', 'Spot gave back %.0f%% of the move' % (100 * back), 20)
    if spot is not None and strike and toward * (spot - strike) < 0:
        _add(items, 'safe_side', 'Spot back on the safe side of the strike', 10)
    if vwap and spot is not None and toward * (spot - vwap) < 0:
        _add(items, 'vwap', 'Spot back across VWAP', 15)
    if ltp is not None and ltp_high and ltp <= ltp_high * 0.85:
        _add(items, 'premium', 'Leg premium %.0f%% off its high' % (100 * (1 - ltp / ltp_high)), 15)
    t = tape or {}
    h, r = t.get('macd_hist'), t.get('rsi')
    if h is not None and r is not None and toward * h < 0 and ((kind == 'CE' and r < 50) or (kind == 'PE' and r > 50)):
        _add(items, 'momentum', '1-min MACD flipped and RSI back through 50', 15)
    if t.get('last_high') is not None and t.get('recent_high') is not None:
        if kind == 'CE' and t['last_high'] < t['recent_high'] and (t.get('prev_close') is None or t['last_close'] < t['prev_close']):
            _add(items, 'structure', 'Lower high on 1-min candles', 10)
        if kind == 'PE' and t['last_low'] > t['recent_low'] and (t.get('prev_close') is None or t['last_close'] > t['prev_close']):
            _add(items, 'structure', 'Higher low on 1-min candles', 10)
    rg = regime or {}
    if rg.get('direction') in ('BULLISH', 'BEARISH', 'SIDEWAYS') and rg['direction'] != ('BULLISH' if kind == 'CE' else 'BEARISH'):
        _add(items, 'regime', 'Regime no longer trending toward the leg', 10)
    return sum(i['points'] for i in items), items
