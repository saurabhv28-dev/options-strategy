"""Double diagonal (monthly hedge + weekly premium selling). Pure functions: no I/O, no clock, no database.

Structure: BUY a monthly OTM call and put (the hedges), SELL weekly OTM call and put closer to the money. The hedges are
held across several weekly cycles; each week's shorts are booked, defended or rolled on their own and sold again.

Nothing here assumes the trade is profitable because weekly options decay faster. Every preview and every open
position is priced with each leg's own implied volatility (Black-Scholes on trading time, zero rates) and shown:
  * what the hedges lose in time value while the weekly premium decays (the real weekly carry),
  * the P&L at weekly expiry across a range of index moves, with and without a fall in implied volatility,
  * how much of the shorts' loss the hedges give back in large moves (hedge coverage),
  * an overnight gap scenario, because this position is held overnight,
  * the expected result under the market's own implied distribution, net of charges and bid-ask costs.
Under the implied distribution a fairly priced short option has no edge; any edge has to come from implied
volatility being above what the index then realises, or from a richer weekly than monthly volatility.
"""
import math
from datetime import time as dtime

from backend.exit_engine import bs_price, implied_vol, minutes_to

ENGINE_VERSION = 'dd-1.0'
KEY = 'DOUBLE_DIAGONAL'
INFO = dict(name='Double Diagonal', structure='Buy monthly OTM call and put (hedges); sell weekly OTM call and put closer to the money, every week.',
            risk='DEFINED_BY_HEDGES', adjustable=True, holding='MULTI_WEEK',
            description='Weekly premium income on top of monthly protection. Held overnight within set limits; the weekly shorts are booked, '
                        'defended and sold again each week while the monthly hedges stay.')
SESSION_MINUTES = 375
YEAR_MINUTES = SESSION_MINUTES * 252

RULES = dict(
    # entry and re-entry
    min_hedge_gap_days=3,          # hedge expiry at least this many trading days after the weekly (warning below it)
    max_cycles=8,                  # weekly cycles on one set of hedges
    reentry_loss_guard=0.5,        # no new weekly once the run has lost this share of its max loss
    no_new_shorts_after=dtime(14, 45),
    # weekly management
    weekly_target_pct=60.0,        # book the weekly shorts when this share of their credit is captured...
    weekly_target_risk_pct=40.0,   # ...or this share when the position is under pressure
    short_stop_mult=2.0,           # HARD: a weekly short is bought back when its premium reaches 2x its sell price
    test_buffer_pct=0.4,           # a short strike is 'tested' when the index is within 0.4% of it (or past it)
    expiry_close=dtime(15, 15),    # HARD: legs expiring today are closed at 3:15 PM, never left to settlement
    pre_close_check=dtime(14, 50), # overnight check starts here; a breach closes the weekly shorts at 3:15 PM (HARD)
    hedge_exit_dte=2,              # suggest ending the cycle when the hedges have this few trading days left
    hedge_decay_left=0.30,         # ...or when they are worth less than 30% of what they cost
    iv_drop_warn=0.20,             # warn when the hedges' implied volatility fell 20% (relative) since entry
    # stress and gap
    gap_pct={'NIFTY': 2.0, 'BANKNIFTY': 2.5},
    gap_vol_down=4.0, gap_vol_up=2.0,     # vol points added to every leg after a gap down / up
    stress_moves=(-8, -5, -3, -2, -1, 1, 2, 3, 5, 8),
    vol_crush=0.80,                # implied volatility x0.8 for the 'volatility falls' case
    # judgement thresholds
    coverage_adequate=0.60, coverage_partial=0.30,
    wide_spread_pct=5.0,           # bid-ask wider than 5% of the mid is flagged
    min_hedge_price=2.0,           # a hedge cheaper than this barely protects (and is often illiquid)
)

FIT_WEIGHTS = dict(vix=15, regime=20, term=20, coverage=25, carry=20)
FIT_LABELS = dict(vix='India VIX level', regime='Regime (next session / 3-5 sessions)', term='Weekly vs monthly volatility',
                  coverage='Hedge coverage', carry='Weekly premium vs hedge decay')


# ------------------------------------------------------------------ time and pricing
def minutes_left(local, dte):
    """Trading minutes to expiry: whole sessions after today plus what is left of today's session."""
    today = min(SESSION_MINUTES, minutes_to(local, dtime(15, 30)))
    return (dte or 0) * SESSION_MINUTES + today


def intrinsic(kind, S, K):
    return max(0.0, S - K) if kind == 'CE' else max(0.0, K - S)


def leg_value(l, S, minutes, iv):
    if minutes <= 0 or not iv:
        return intrinsic(l['kind'], S, l['strike'])
    return bs_price(l['kind'], S, l['strike'], minutes / YEAR_MINUTES, iv)


def sign(l):
    return 1 if l['side'] == 'BUY' else -1


def enrich(legs, spot, local):
    """Adds minutes to expiry and implied volatility (with its source) to each leg dict.
    legs: [dict(side, kind, strike, expiry, dte, qty, price, role)]"""
    out = [dict(l, minutes=minutes_left(local, l.get('dte'))) for l in legs]
    for l in out:
        l['iv'] = implied_vol(l['kind'], l['price'], spot, l['strike'], l['minutes'] / YEAR_MINUTES) if l.get('price') and l['minutes'] > 0 else None
        l['iv_source'] = 'IMPLIED' if l['iv'] else None
    known = sorted(l['iv'] for l in out if l['iv'])
    fallback = known[len(known) // 2] if known else 0.15
    for l in out:
        if not l['iv']:
            same = [x['iv'] for x in out if x['iv'] and x['expiry'] == l['expiry']]
            l['iv'], l['iv_source'] = (same[0] if same else fallback), 'BORROWED'
    return out


def change_at(legs, S, *, minutes_ahead=0.0, settle=(), vol_add=0.0, vol_mult=1.0):
    """Rupee P&L change of the open legs from their current marks if the index is at S after `minutes_ahead` trading
    minutes (expiries in `settle` are valued at intrinsic) with every implied volatility shifted."""
    total = 0.0
    for l in legs:
        m = 0.0 if l['expiry'] in settle else max(0.0, l['minutes'] - minutes_ahead)
        iv = max(0.01, l['iv'] * vol_mult + vol_add / 100.0)
        total += sign(l) * (leg_value(l, S, m, iv) - l['price']) * l['qty']
    return total


def weekly_horizon(legs):
    """(weekly expiry, its minutes) of the nearest-expiring SHORT leg; None when no short is open."""
    shorts = [l for l in legs if l['side'] == 'SELL']
    if not shorts:
        return None, None
    w = min(shorts, key=lambda l: l['minutes'])
    return w['expiry'], w['minutes']


# ------------------------------------------------------------------ analytics
def greeks(legs, S):
    d = (change_at(legs, S + 1) - change_at(legs, S - 1)) / 2
    theta = change_at(legs, S, minutes_ahead=SESSION_MINUTES)
    vega = change_at(legs, S, vol_add=1.0)
    return dict(delta_rupees_per_point=round(d, 2), theta_rupees_per_day=round(theta, 2), vega_rupees_per_vol_point=round(vega, 2))


def stress_now(legs, S, moves=None):
    """Instant index moves, at today's implied volatility and with the shock a fall (vol up) or rally (vol down) brings."""
    rows = []
    for mv in moves or RULES['stress_moves']:
        s = S * (1 + mv / 100)
        shock = RULES['gap_vol_down'] if mv < 0 else -RULES['gap_vol_up'] / 2
        rows.append(dict(move_pct=mv, spot=round(s, 1), pnl_rupees=round(change_at(legs, s), 2), pnl_vol_shock_rupees=round(change_at(legs, s, vol_add=shock), 2)))
    return rows


def gap_risk(legs, S, index, local):
    """Overnight gap: the rest of today passes, the index opens `gap_pct` away, and implied volatility jumps."""
    g = RULES['gap_pct'].get(index, 2.0)
    rest = min(SESSION_MINUTES, minutes_to(local, dtime(15, 30)))
    down = change_at(legs, S * (1 - g / 100), minutes_ahead=rest, vol_add=RULES['gap_vol_down'])
    up = change_at(legs, S * (1 + g / 100), minutes_ahead=rest, vol_add=RULES['gap_vol_up'])
    return dict(gap_pct=g, down_rupees=round(down, 2), up_rupees=round(up, 2), worst_rupees=round(min(down, up), 2),
                basis='Index opens %.1f%% away; implied volatility +%g (down) / +%g (up) vol points' % (g, RULES['gap_vol_down'], RULES['gap_vol_up']))


def expiry_curve(legs, S, step=0.5, span=10.0):
    """P&L change at the weekly expiry close: weekly legs at intrinsic, hedges at Black-Scholes with their remaining time,
    at today's implied volatility and at 80% of it. Returns (curve rows, weekly expiry)."""
    w, wm = weekly_horizon(legs)
    if w is None:
        return [], None
    rows, k = [], -span
    while k <= span + 1e-9:
        s = S * (1 + k / 100)
        rows.append(dict(move_pct=round(k, 2), spot=round(s, 1), pnl_rupees=round(change_at(legs, s, minutes_ahead=wm, settle={w}), 2),
                         pnl_iv_down_rupees=round(change_at(legs, s, minutes_ahead=wm, settle={w}, vol_mult=RULES['vol_crush']), 2)))
        k += step
    return rows, w


def coverage(legs, S):
    """How much of the weekly shorts' loss the hedges recover at weekly expiry in large moves, and whether the loss
    stops growing beyond the hedge strikes (it should, with at least as many hedge lots as short lots)."""
    w, wm = weekly_horizon(legs)
    if w is None:
        return dict(verdict='NO_SHORTS', rows=[])
    shorts = [l for l in legs if l['side'] == 'SELL']
    rows, ratios = [], []
    for mv in (-8, -5, -3, 3, 5, 8):
        s = S * (1 + mv / 100)
        naked = change_at(shorts, s, minutes_ahead=wm, settle={w})
        hedged = change_at(legs, s, minutes_ahead=wm, settle={w}, vol_mult=RULES['vol_crush'])   # cautious: hedges after a vol fall
        ratio = None if naked >= 0 else max(0.0, min(1.5, 1 - hedged / naked)) if hedged < 0 else 1.0
        rows.append(dict(move_pct=mv, shorts_alone_rupees=round(naked, 2), hedged_rupees=round(hedged, 2), recovered=None if ratio is None else round(ratio, 3)))
        if abs(mv) >= 5 and ratio is not None:
            ratios.append(ratio)
    far = [change_at(legs, S * (1 + mv / 100), minutes_ahead=wm, settle={w}, vol_mult=RULES['vol_crush']) for mv in (-15, -8, 8, 15)]
    bounded = far[0] >= far[1] - abs(far[1]) * 0.15 - 1 and far[3] >= far[2] - abs(far[2]) * 0.15 - 1
    worst = min(min(far), min(r['hedged_rupees'] for r in rows))
    low = min(ratios) if ratios else None
    verdict = ('ADEQUATE' if low >= RULES['coverage_adequate'] and bounded else 'PARTIAL' if low >= RULES['coverage_partial'] else 'WEAK') if low is not None else 'UNKNOWN'
    return dict(verdict=verdict, min_recovered=None if low is None else round(low, 3), loss_bounded=bounded, worst_at_weekly_expiry_rupees=round(worst, 2), rows=rows,
                note='At weekly expiry, hedges valued after a 20% fall in implied volatility. "Recovered" = share of the shorts-alone loss the hedges give back.')


def _ev(legs, S, sigma, w, wm, n=161):
    """Expected P&L change at weekly expiry under a lognormal index with volatility `sigma` (hedges keep today's IV)."""
    t = wm / YEAR_MINUTES
    if sigma <= 0 or t <= 0:
        return None
    zs = [-4 + 8 * i / (n - 1) for i in range(n)]
    ws = [math.exp(-z * z / 2) for z in zs]
    tot = sum(ws)
    return sum(wi * change_at(legs, S * math.exp(sigma * math.sqrt(t) * z - sigma * sigma * t / 2), minutes_ahead=wm, settle={w}) for z, wi in zip(zs, ws)) / tot


def economics(legs, S, costs_rupees=0.0):
    """Weekly carry, honestly: what the hedges lose while the shorts decay, outcomes at one standard deviation, and the
    expected result under the implied distribution (and if the index moves 20% less than implied), after costs."""
    hedges = [l for l in legs if l['side'] == 'BUY']
    shorts = [l for l in legs if l['side'] == 'SELL']
    w, wm = weekly_horizon(legs)
    hedge_value = sum(l['price'] * l['qty'] for l in hedges)
    credit = sum(l['price'] * l['qty'] for l in shorts)
    out = dict(hedge_value_rupees=round(hedge_value, 2), weekly_credit_rupees=round(credit, 2), weekly_expiry=w, costs_rupees=round(costs_rupees, 2))
    if w is None:
        return out
    hedge_decay = sum((leg_value(l, S, max(0.0, l['minutes'] - wm), l['iv']) - l['price']) * l['qty'] for l in hedges)
    short_decay = sum((l['price'] - intrinsic(l['kind'], S, l['strike'])) * l['qty'] for l in shorts)
    flat = change_at(legs, S, minutes_ahead=wm, settle={w})
    s_iv = sum(l['iv'] * l['qty'] for l in shorts) / max(1, sum(l['qty'] for l in shorts))
    sd = S * s_iv * math.sqrt(wm / YEAR_MINUTES)
    up = change_at(legs, S + sd, minutes_ahead=wm, settle={w})
    dn = change_at(legs, S - sd, minutes_ahead=wm, settle={w})
    ev = _ev(legs, S, s_iv, w, wm)
    ev_calm = _ev(legs, S, 0.8 * s_iv, w, wm)
    out.update(hedge_decay_to_weekly_rupees=round(hedge_decay, 2), short_decay_if_unchanged_rupees=round(short_decay, 2),
               carry_ratio=round(short_decay / -hedge_decay, 2) if hedge_decay < 0 else None,
               pnl_if_unchanged_rupees=round(flat - costs_rupees, 2), one_sd_points=round(sd, 1),
               pnl_one_sd_up_rupees=round(up - costs_rupees, 2), pnl_one_sd_down_rupees=round(dn - costs_rupees, 2),
               expected_at_implied_rupees=None if ev is None else round(ev - costs_rupees, 2),
               expected_if_calmer_rupees=None if ev_calm is None else round(ev_calm - costs_rupees, 2),
               note='Expected values integrate the weekly-expiry P&L over a lognormal index move using the shorts\' implied volatility '
                    '(and 80% of it for "calmer"). Under the market\'s own volatility a fairly priced short has no edge: '
                    'income has to come from the index moving less than implied.')
    return out


def liquidity(rows):
    """rows: [dict(leg label, bid, ask, price, qty)] -> per-leg spread %, flags and the round-trip half-spread cost."""
    out, cost = [], 0.0
    for r in rows:
        bid, ask = r.get('bid'), r.get('ask')
        if bid and ask and ask >= bid:
            mid = (bid + ask) / 2
            pct = 100 * (ask - bid) / mid if mid else None
            cost += (ask - bid) * r['qty']                     # half spread in, half spread out
        else:
            pct = None
        flags = []
        if pct is None:
            flags.append('NO_DEPTH')
        elif pct > RULES['wide_spread_pct']:
            flags.append('WIDE_SPREAD')
        if r.get('side') == 'BUY' and r.get('price') is not None and r['price'] < RULES['min_hedge_price']:
            flags.append('HEDGE_TOO_CHEAP')
        out.append(dict(leg=r['leg'], spread_pct=None if pct is None else round(pct, 2), oi=r.get('oi'), flags=flags))
    return out, round(cost, 2)


def term_structure(legs):
    s = [l['iv'] for l in legs if l['side'] == 'SELL' and l['iv_source'] == 'IMPLIED']
    h = [l['iv'] for l in legs if l['side'] == 'BUY' and l['iv_source'] == 'IMPLIED']
    if not s or not h:
        return dict(ratio=None, weekly_iv=None, hedge_iv=None)
    ws, hs = sum(s) / len(s), sum(h) / len(h)
    return dict(ratio=round(ws / hs, 3), weekly_iv=round(100 * ws, 2), hedge_iv=round(100 * hs, 2))


# ------------------------------------------------------------------ validation
def validate(sel, ctx):
    """sel: hedge_expiry, weekly_expiry, buy_ce, sell_ce, sell_pe, buy_pe and lots per leg (buy_ce_lots ...).
    ctx: listed {expiry: dict(dte, family)}, strikes {expiry: set}, today (str), max_lots.
    Returns (errors, warnings): errors block the trade, warnings are shown."""
    errors, warnings = [], []
    he, we = sel.get('hedge_expiry'), sel.get('weekly_expiry')
    listed = ctx['listed']
    if he not in listed or we not in listed:
        return ['EXPIRY_NOT_LISTED'], warnings
    if we <= ctx['today']:
        errors.append('WEEKLY_EXPIRES_TODAY')
    if we > he:
        errors.append('WEEKLY_AFTER_HEDGE_EXPIRY')
    try:
        bc, sc, sp, bp = (float(sel[k]) for k in ('buy_ce', 'sell_ce', 'sell_pe', 'buy_pe'))
        lots = {k: int(sel.get(k + '_lots') or 0) for k in ('buy_ce', 'sell_ce', 'sell_pe', 'buy_pe')}
    except (KeyError, TypeError, ValueError):
        return ['DIAGONAL_STRIKES_INCOMPLETE'], warnings
    if any(v < 1 or v > ctx.get('max_lots', 50) for v in lots.values()):
        errors.append('LOTS_OUT_OF_RANGE')
    if bc not in ctx['strikes'].get(he, ()) or bp not in ctx['strikes'].get(he, ()) or sc not in ctx['strikes'].get(we, ()) or sp not in ctx['strikes'].get(we, ()):
        errors.append('STRIKE_NOT_LISTED')
    if bc < sc:
        errors.append('CALL_HEDGE_BELOW_SHORT_CALL')
    if bp > sp:
        errors.append('PUT_HEDGE_ABOVE_SHORT_PUT')
    if sc < sp:
        errors.append('SHORT_CALL_BELOW_SHORT_PUT')
    if lots['buy_ce'] < lots['sell_ce']:
        errors.append('CALL_SHORTS_EXCEED_HEDGE')
    if lots['buy_pe'] < lots['sell_pe']:
        errors.append('PUT_SHORTS_EXCEED_HEDGE')
    gap = (listed[he].get('dte') or 0) - (listed[we].get('dte') or 0) if listed[he].get('dte') is not None and listed[we].get('dte') is not None else None
    if gap is not None and gap < RULES['min_hedge_gap_days'] and we < he:
        warnings.append('HEDGE_GAP_SHORT')
    if we == he:
        warnings.append('SAME_EXPIRY_IS_A_CONDOR')
    if listed[we].get('dte') == 1:
        warnings.append('WEEKLY_ONE_DAY_LEFT')
    if listed[he].get('family') not in (None, 'monthly'):
        warnings.append('HEDGE_NOT_MONTHLY')
    spot = ctx.get('spot')
    if spot:
        if sc <= spot:
            warnings.append('SHORT_CALL_IN_THE_MONEY')
        if sp >= spot:
            warnings.append('SHORT_PUT_IN_THE_MONEY')
    return errors, warnings


def default_strikes(spot, weekly_strikes, hedge_strikes, index):
    """A sensible starting point: weekly shorts about 1% away, monthly hedges about 3% away (snapped to listed strikes)."""
    snap = lambda xs, t: min(xs, key=lambda s: (abs(s - t), s)) if xs else None
    near, far = (0.01, 0.03) if index == 'NIFTY' else (0.012, 0.035)
    sc, sp = snap(weekly_strikes, spot * (1 + near)), snap(weekly_strikes, spot * (1 - near))
    bc, bp = snap(hedge_strikes, spot * (1 + far)), snap(hedge_strikes, spot * (1 - far))
    if bc is not None and sc is not None and bc < sc:
        bc = snap([s for s in hedge_strikes if s >= sc], sc) or bc
    if bp is not None and sp is not None and bp > sp:
        bp = snap([s for s in hedge_strikes if s <= sp], sp) or bp
    return dict(buy_ce=bc, sell_ce=sc, sell_pe=sp, buy_pe=bp)


# ------------------------------------------------------------------ fit score (weighted rules, not a probability)
def fit_score(ctx):
    """ctx: vix, regime (next-session / multi-session assessments), term (term_structure), coverage verdict, carry_ratio."""
    f = {}
    vix = ctx.get('vix')
    if vix is None:
        f['vix'] = (None, 'India VIX unavailable')
    elif vix < 11:
        f['vix'] = (4, 'VIX %.2f is low: thin weekly premium (hedges are cheap)' % vix)
    elif vix <= 18:
        f['vix'] = (8, 'VIX %.2f is in the normal range' % vix)
    elif vix <= 24:
        f['vix'] = (6, 'VIX %.2f is elevated: rich weekly premium, dearer hedges, bigger gaps' % vix)
    else:
        f['vix'] = (3, 'VIX %.2f is high: gap risk dominates' % vix)
    regs = [r for r in (ctx.get('regimes') or []) if r and r.get('direction') not in (None, 'INSUFFICIENT_EVIDENCE')]
    if not regs:
        f['regime'] = (None, 'Next-session and 3-5 session regimes have insufficient evidence')
    else:
        s = []
        for r in regs:
            if r['direction'] == 'SIDEWAYS':
                s.append(9)
            else:
                s.append(dict(LOW=7, MODERATE=5, HIGH=3).get(r.get('conviction'), 5))
            if r.get('volatility_trend') == 'EXPANDING':
                s[-1] -= 1      # long-vega hedges help, but bigger moves test the shorts
        f['regime'] = (max(0, min(10, round(sum(s) / len(s), 1))), ', '.join('%s %s' % (r.get('horizon_label', ''), (r['direction'] or '').lower()) for r in regs).strip(', '))
    t = (ctx.get('term') or {}).get('ratio')
    if t is None:
        f['term'] = (None, 'Implied volatility of the legs not available')
    else:
        f['term'] = (9 if t >= 1.10 else 7 if t >= 1.0 else 5 if t >= 0.9 else 3, 'Weekly IV is %.0f%% of the hedges\' IV' % (100 * t))
    cv = ctx.get('coverage')
    f['coverage'] = ((dict(ADEQUATE=9, PARTIAL=5, WEAK=2).get(cv), 'Hedges recover %s of large-move losses' % cv.lower()) if cv in ('ADEQUATE', 'PARTIAL', 'WEAK')
                     else (None, 'Hedge coverage not computed'))
    cr = ctx.get('carry_ratio')
    f['carry'] = ((9 if cr >= 3 else 7 if cr >= 2 else 5 if cr >= 1.3 else 2), 'Weekly decay is %.1fx what the hedges lose by weekly expiry' % cr) if cr is not None else (None, 'Carry not computed')
    factors, used, total = [], 0, 0.0
    for k, (s, note) in f.items():
        factors.append(dict(key=k, label=FIT_LABELS[k], weight=FIT_WEIGHTS[k], score=s, note=note, status='AVAILABLE' if s is not None else 'MISSING'))
        if s is not None:
            used += FIT_WEIGHTS[k]
            total += FIT_WEIGHTS[k] * s / 10
    share = used / sum(FIT_WEIGHTS.values())
    score = round(100 * total / used) if used and share >= 0.5 else None
    return dict(score=score, label=None if score is None else 'STRONG FIT' if score >= 75 else 'FAIR FIT' if score >= 55 else 'WEAK FIT',
                factors=factors, note='Fit score: weighted rules, not a probability of profit.')


# ------------------------------------------------------------------ open-position rules
def tested_side(spot, shorts, buffer_pct=None):
    """'CE' / 'PE' when the index is within buffer_pct of (or beyond) that short strike."""
    b = (RULES['test_buffer_pct'] if buffer_pct is None else buffer_pct) / 100
    out = []
    for l in shorts:
        if l['kind'] == 'CE' and spot >= l['strike'] * (1 - b):
            out.append('CE')
        if l['kind'] == 'PE' and spot <= l['strike'] * (1 + b):
            out.append('PE')
    return out


def weekly_capture(shorts):
    """Share of the open weekly credit already captured (premium decayed), from entry and current prices."""
    credit = sum(l['entry'] * l['qty'] for l in shorts)
    now = sum(l['price'] * l['qty'] for l in shorts)
    return (1 - now / credit) if credit > 0 else None
