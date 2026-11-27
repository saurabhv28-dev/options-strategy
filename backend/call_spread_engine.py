"""Call-income spread engine: same-day NIFTY weekly OTM call spread (pure functions, no I/O).

Sells a weekly OTM call and buys a further-OTM call for protection. The position is
opened around 9:20 AM, hard-stopped on a loss, and closed at 3:15 PM regardless.
Entry is skipped on event days (from the NSE calendar), strong bullish regimes,
and gap-up mornings (spot > previous close + gap_pct).
"""
from datetime import time as dtime

ENGINE_VERSION = 'ci-spread-1.0'
KEY = 'CALL_INCOME_SPREAD'
INFO = dict(
    name='Call Income Spread',
    structure='Sell a weekly OTM NIFTY call, buy a further-OTM call. Same-day, paper only.',
    risk='DEFINED',
    adjustable=False,
    holding='INTRADAY',
    description='Collects credit from selling a call spread. The bought call caps the loss. '
                'Profits sweep into an ETF at close.',
)

RULES = dict(
    sell_offset_pct=0.5,        # sell call this % above spot
    wing_width=100,             # buy call this many points above the sold call
    hard_stop_mult=2.0,         # exit when spread cost reaches 2x the credit received
    close_time=dtime(15, 15),   # hard close, never left to settlement
    entry_start=dtime(9, 20),
    entry_end=dtime(14, 45),
    gap_up_pct=0.8,             # skip the day when spot gaps up more than this % over prev close
    min_credit=2.0,             # minimum credit (points) to open: below this the risk/reward is too thin
    max_lots=2,
)

SKIP_REGIMES = ('STRONG_BULLISH',)   # from the regime engine: skip when intraday direction is strongly bullish


def should_skip(regime, gap_pct, is_event_day):
    """Returns (skip: bool, reason: str | None)."""
    if is_event_day:
        return True, 'EVENT_DAY'
    if regime and regime.get('direction') == 'BULLISH' and regime.get('conviction') == 'HIGH':
        return True, 'STRONG_BULLISH_REGIME'
    if gap_pct is not None and gap_pct > RULES['gap_up_pct']:
        return True, 'GAP_UP_%.1f_PCT' % gap_pct
    return False, None


def pick_strikes(spot, strikes, params=None):
    """Returns (sell_strike, buy_strike) or (None, None) when no suitable strikes exist."""
    p = params or RULES
    target_sell = spot * (1 + p['sell_offset_pct'] / 100)
    wing = p['wing_width']
    sorted_s = sorted(strikes)
    sell = None
    for s in sorted_s:
        if s >= target_sell:
            sell = s
            break
    if sell is None:
        return None, None
    buy = None
    for s in sorted_s:
        if s >= sell + wing:
            buy = s
            break
    if buy is None:
        return None, None
    return sell, buy


def leg_plan(sell_strike, buy_strike):
    """Returns [(action, option_type, strike)] for opening the spread."""
    return [
        ('SELL', 'CE', sell_strike),
        ('BUY', 'CE', buy_strike),
    ]


def spread_credit(sell_price, buy_price):
    """Net credit in points per unit."""
    if sell_price is None or buy_price is None:
        return None
    return round(sell_price - buy_price, 2)


def max_loss_points(sell_strike, buy_strike, credit):
    """Maximum loss per unit in points."""
    if credit is None:
        return None
    width = buy_strike - sell_strike
    return round(width - credit, 2)


def should_stop(current_spread_cost, entry_credit, params=None):
    """Hard stop: exit when buying back the spread costs more than mult * entry credit."""
    p = params or RULES
    if entry_credit is None or current_spread_cost is None or entry_credit <= 0:
        return False
    return current_spread_cost >= p['hard_stop_mult'] * entry_credit


def preview(sell_strike, buy_strike, sell_price, buy_price, lot_size, lots):
    """Full preview dict for the UI."""
    qty = lot_size * lots
    credit = spread_credit(sell_price, buy_price)
    if credit is None:
        return dict(status='QUOTES_INCOMPLETE', quantity=qty, lots=lots, lot_size=lot_size)
    ml = max_loss_points(sell_strike, buy_strike, credit)
    return dict(
        status='OK',
        quantity=qty,
        lots=lots,
        lot_size=lot_size,
        sell_strike=sell_strike,
        buy_strike=buy_strike,
        credit_points=credit,
        credit_rupees=round(credit * qty, 2),
        max_loss_points=ml,
        max_loss_rupees=round(ml * qty, 2) if ml is not None else None,
        width=buy_strike - sell_strike,
        breakeven=round(sell_strike + credit, 2),
    )


def spread_pnl(sell_entry, buy_entry, sell_ltp, buy_ltp, quantity):
    """Current P&L of the spread in rupees."""
    if any(v is None for v in (sell_entry, buy_entry, sell_ltp, buy_ltp)):
        return None, None
    pts = (sell_entry - sell_ltp) + (buy_ltp - buy_entry)
    return round(pts, 2), round(pts * quantity, 2)


def fit_score(vix, regime, gap_pct, premium_rank, is_event_day):
    """Simple 0-100 fit score for the call spread. Returns (score, factors)."""
    factors = []
    total_w, total_s = 0, 0.0

    # VIX factor (weight 25)
    if vix is not None:
        if 12 <= vix <= 20:
            s = 8
            note = 'VIX %.1f is in the ideal range for call selling' % vix
        elif vix < 12:
            s = 5
            note = 'VIX %.1f is low: thin premiums' % vix
        elif vix <= 25:
            s = 6
            note = 'VIX %.1f is elevated: decent premium but watch for spikes' % vix
        else:
            s = 3
            note = 'VIX %.1f is high: risky for short calls' % vix
        factors.append(dict(key='vix', label='India VIX', weight=25, score=s, note=note, status='AVAILABLE'))
        total_w += 25; total_s += 25 * s / 10
    else:
        factors.append(dict(key='vix', label='India VIX', weight=25, score=None, note='VIX unavailable', status='MISSING'))

    # Regime factor (weight 30)
    if regime and regime.get('direction') not in (None, 'INSUFFICIENT_EVIDENCE'):
        d = regime['direction']
        c = regime.get('conviction', 'MODERATE')
        if d == 'SIDEWAYS':
            s = 9
        elif d == 'BEARISH':
            s = 8
        elif d == 'BULLISH' and c == 'HIGH':
            s = 2
        elif d == 'BULLISH':
            s = 5
        else:
            s = 6
        note = 'Regime is %s (%s)' % (d.lower(), c.lower())
        factors.append(dict(key='regime', label='Intraday regime', weight=30, score=s, note=note, status='AVAILABLE'))
        total_w += 30; total_s += 30 * s / 10
    else:
        factors.append(dict(key='regime', label='Intraday regime', weight=30, score=None, note='Regime unavailable', status='MISSING'))

    # Gap factor (weight 20)
    if gap_pct is not None:
        if gap_pct <= 0:
            s = 9
            note = 'Gap down or flat open: good for call sellers'
        elif gap_pct <= RULES['gap_up_pct']:
            s = 6
            note = 'Modest gap up %.1f%%' % gap_pct
        else:
            s = 1
            note = 'Gap up %.1f%% exceeds threshold' % gap_pct
        factors.append(dict(key='gap', label='Opening gap', weight=20, score=s, note=note, status='AVAILABLE'))
        total_w += 20; total_s += 20 * s / 10
    else:
        factors.append(dict(key='gap', label='Opening gap', weight=20, score=None, note='Previous close unavailable', status='MISSING'))

    # Event day (weight 15)
    s = 2 if is_event_day else 9
    note = 'Event day: RBI, budget or expiry event' if is_event_day else 'No scheduled event'
    factors.append(dict(key='event', label='Event calendar', weight=15, score=s, note=note, status='AVAILABLE'))
    total_w += 15; total_s += 15 * s / 10

    # Premium richness (weight 10)
    if premium_rank is not None:
        pct = premium_rank.get('percentile_rank', 50)
        s = 9 if pct >= 70 else 7 if pct >= 40 else 4
        note = 'Call premium at %.0fth percentile' % pct
        factors.append(dict(key='premium', label='Premium richness', weight=10, score=s, note=note, status='AVAILABLE'))
        total_w += 10; total_s += 10 * s / 10
    else:
        factors.append(dict(key='premium', label='Premium richness', weight=10, score=None, note='No history to rank', status='MISSING'))

    score = round(100 * total_s / total_w) if total_w >= 50 else None
    label = None if score is None else 'STRONG FIT' if score >= 75 else 'FAIR FIT' if score >= 55 else 'WEAK FIT'
    return score, label, factors
