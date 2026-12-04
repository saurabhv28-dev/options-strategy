"""M8 Strategy Lab: market-fit scores, leg construction and adjustment suggestions (pure functions, no I/O).

A fit score is a weighted rule score (0-100) of how well the current market suits a strategy. It is NOT a
probability of profit and has not been calibrated. Factors without inputs are listed as missing and their
weight is removed, never guessed; below half the total weight the score is withheld.
"""
ENGINE_VERSION = 'm8-strategy-1.0'

STRATEGIES = {
    'PLAIN_STRADDLE': dict(name='Plain Straddle', structure='Sell ATM call and ATM put at the same strike.',
                           risk='UNLIMITED', adjustable=False,
                           description='Collects the most premium. Profits when the index stays near the strike and time decays the options.'),
    'IRON_CONDOR': dict(name='Iron Condor', structure='Sell an OTM call and put, buy further OTM wings.',
                        risk='DEFINED', adjustable=False,
                        description='Less premium, but the wings cap the loss. Suits range-bound markets with some directional risk.'),
    'DYNAMIC_LEG_CUTTING': dict(name='Dynamic Leg Cutting', structure='Sell an ATM call and put at the same strike.',
                                risk='CAPPED_BY_STOP', adjustable=True,
                                description='Closes both legs on the position loss stop or at the 15:15 IST square-off.'),
    'PROGRESSIVE_BOUNDARY_STRADDLE': dict(name='Progressive Boundary Straddle', structure='Sell ATM straddle; boundaries tighten as profit grows.',
                                          risk='BOUNDED_BY_BREACH', adjustable=False,
                                          description='Sells ATM CE + PE, sets price boundaries at ±30% of premium. Milestones tighten the range; a breach exits both legs.'),
    'DOUBLE_DIAGONAL': dict(name='Double Diagonal', structure='Buy monthly OTM hedges; sell weekly OTM shorts, every week.',
                            risk='DEFINED_BY_HEDGES', adjustable=True,
                            description='Weekly premium income on top of monthly protection. Held overnight; weekly shorts are booked and sold again each week.'),
}
SCORABLE = ('PLAIN_STRADDLE', 'IRON_CONDOR', 'DYNAMIC_LEG_CUTTING', 'PROGRESSIVE_BOUNDARY_STRADDLE', 'DOUBLE_DIAGONAL')
WEIGHTS = dict(vix=15, regime=25, premium=15, theta_stall=15, structure=15, history=15)
FACTOR_LABEL = dict(vix='India VIX level', regime='Regime alignment', premium='Premium richness',
                    theta_stall='Theta stall risk', structure='Risk / structure', history='Paper track record')
MIN_WEIGHT_SHARE = 0.5
MIN_HISTORY_RUNS = 5
DEFAULTS = {'NIFTY': dict(short_offset=150, wing_width=150), 'BANKNIFTY': dict(short_offset=400, wing_width=400)}
AUTO_URGENCY = ('HIGH', 'CRITICAL')


def _clamp(x, lo=0.0, hi=10.0):
    return max(lo, min(hi, x))


def factor_vix(key, vix):
    if vix is None:
        return None, 'India VIX unavailable'
    _VIX = {
        'PLAIN_STRADDLE':                dict(low=4, normal=8, elevated=5, high=2),
        'IRON_CONDOR':                   dict(low=3, normal=8, elevated=7, high=5),
        'DYNAMIC_LEG_CUTTING':           dict(low=4, normal=9, elevated=7, high=4),
        'PROGRESSIVE_BOUNDARY_STRADDLE': dict(low=5, normal=8, elevated=4, high=2),
        'DOUBLE_DIAGONAL':               dict(low=4, normal=8, elevated=6, high=3),
    }
    t = _VIX[key]
    if vix < 11:
        s, note = t['low'], 'VIX %.2f is low: thin premium for sellers' % vix
    elif vix <= 18:
        s, note = t['normal'], 'VIX %.2f is in the normal selling range' % vix
    elif vix <= 24:
        s, note = t['elevated'], 'VIX %.2f is elevated: rich premium but larger swings' % vix
    else:
        s, note = t['high'], 'VIX %.2f is high: naked short premium is dangerous' % vix
    return s, note


def factor_regime(key, intraday, patterns=()):
    if not intraday or intraday.get('direction') in (None, 'INSUFFICIENT_EVIDENCE'):
        return None, 'Intraday regime has insufficient evidence'
    d, c, trend = intraday['direction'], intraday.get('conviction'), intraday.get('volatility_trend')
    _SIDEWAYS = dict(PLAIN_STRADDLE=9, IRON_CONDOR=9, DYNAMIC_LEG_CUTTING=9, PROGRESSIVE_BOUNDARY_STRADDLE=9, DOUBLE_DIAGONAL=8)
    _DIRECTIONAL = {
        'LOW':      dict(PLAIN_STRADDLE=6, IRON_CONDOR=7, DYNAMIC_LEG_CUTTING=8, PROGRESSIVE_BOUNDARY_STRADDLE=6, DOUBLE_DIAGONAL=7),
        'MODERATE': dict(PLAIN_STRADDLE=4, IRON_CONDOR=6, DYNAMIC_LEG_CUTTING=8, PROGRESSIVE_BOUNDARY_STRADDLE=5, DOUBLE_DIAGONAL=5),
        'HIGH':     dict(PLAIN_STRADDLE=2, IRON_CONDOR=4, DYNAMIC_LEG_CUTTING=6, PROGRESSIVE_BOUNDARY_STRADDLE=3, DOUBLE_DIAGONAL=3),
    }
    _VOL_EXPAND = dict(PLAIN_STRADDLE=2, IRON_CONDOR=1, DYNAMIC_LEG_CUTTING=1, PROGRESSIVE_BOUNDARY_STRADDLE=2, DOUBLE_DIAGONAL=1)
    _PATTERN_HIT = dict(PLAIN_STRADDLE=2, IRON_CONDOR=1, DYNAMIC_LEG_CUTTING=1, PROGRESSIVE_BOUNDARY_STRADDLE=2, DOUBLE_DIAGONAL=1)

    if d == 'SIDEWAYS':
        s = _SIDEWAYS[key]
        note = 'Intraday regime is sideways'
    else:
        row = _DIRECTIONAL.get(c, _DIRECTIONAL['MODERATE'])
        s = row[key]
        note = 'Intraday regime is %s (%s conviction)' % (d.lower(), (c or 'unknown').lower())
    if trend == 'EXPANDING':
        s -= _VOL_EXPAND[key]
        note += '; volatility expanding'
    active = {p['pattern'] for p in patterns or ()}
    if active & {'SUDDEN_MOVE', 'VOL_EXPANSION', 'GAMMA_SQUEEZE'}:
        s -= _PATTERN_HIT[key]
        note += '; M5 sees ' + ', '.join(sorted(p.replace('_', ' ').lower() for p in active))
    return _clamp(s), note


def factor_premium(key, rank):
    if rank is None:
        return None, 'No validated history to rank the current premium'
    pct, window = rank['percentile_rank'], rank.get('window', '1Y')
    s = 9 if pct >= 75 else 7 if pct >= 50 else 5 if pct >= 25 else 3
    if key == 'IRON_CONDOR':
        s = min(9, s + 1) if pct < 50 else s
    if key == 'DOUBLE_DIAGONAL':
        s = min(9, s + 1) if pct >= 50 else max(1, s - 1)
    return s, 'ATM straddle at the %.0fth percentile of %s history for this DTE' % (pct, window)


def factor_structure(key, dte):
    if dte is None:
        return None, 'Trading days to expiry unverified'
    if key == 'PLAIN_STRADDLE':
        s = 3 if dte <= 1 else 5 if dte <= 5 else 4
        note = 'Unlimited risk on both sides'
    elif key == 'IRON_CONDOR':
        s = 7 if dte <= 1 else 9
        note = 'Loss capped by the wings'
    elif key == 'DYNAMIC_LEG_CUTTING':
        s = 6 if dte <= 1 else 8
        note = 'Unlimited legs, but managed by patterns and a max-loss stop'
    elif key == 'PROGRESSIVE_BOUNDARY_STRADDLE':
        s = 5 if dte <= 1 else 7 if dte <= 5 else 6
        note = 'Unlimited legs, but breach exits both legs together'
    elif key == 'DOUBLE_DIAGONAL':
        s = 4 if dte <= 1 else 8 if dte >= 3 else 6
        note = 'Defined risk (hedges cap loss); held overnight'
    else:
        s = 5
        note = 'Unknown structure'
    if dte <= 1:
        note += '; %d DTE gamma risk' % dte
    return s, note


def factor_history(key, stats):
    if not stats or stats.get('closed', 0) < MIN_HISTORY_RUNS:
        n = stats.get('closed', 0) if stats else 0
        return None, 'Only %d closed paper run%s (needs %d)' % (n, '' if n == 1 else 's', MIN_HISTORY_RUNS)
    rate = stats['wins'] / stats['closed']
    return _clamp(10 * rate), '%.0f%% of %d closed paper runs were profitable' % (100 * rate, stats['closed'])


def factor_theta_stall(key, stall):
    """stall: theta_stall() result dict with verdict (CLEAR/CAUTION/STALL) and count."""
    if stall is None or stall.get('status') != 'OK':
        return None, 'Theta stall data unavailable'
    verdict = stall.get('verdict', 'WAIT')
    count = stall.get('count', 0)
    if verdict == 'WAIT':
        return None, 'Theta stall not yet assessable'
    _CLEAR = dict(PLAIN_STRADDLE=8, IRON_CONDOR=7, DYNAMIC_LEG_CUTTING=8, PROGRESSIVE_BOUNDARY_STRADDLE=8, DOUBLE_DIAGONAL=7)
    _CAUTION = dict(PLAIN_STRADDLE=5, IRON_CONDOR=6, DYNAMIC_LEG_CUTTING=7, PROGRESSIVE_BOUNDARY_STRADDLE=4, DOUBLE_DIAGONAL=7)
    _STALL = dict(PLAIN_STRADDLE=2, IRON_CONDOR=4, DYNAMIC_LEG_CUTTING=5, PROGRESSIVE_BOUNDARY_STRADDLE=2, DOUBLE_DIAGONAL=8)
    if verdict == 'CLEAR':
        s = _CLEAR[key]
        note = 'Theta decay is normal (%d/3 stall signals)' % count
    elif verdict == 'CAUTION':
        s = _CAUTION[key]
        note = 'Theta stall caution (%d/3 signals firing)' % count
    else:
        s = _STALL[key]
        note = 'Theta stall detected (%d/3 signals firing) — premium not decaying' % count
    return s, note


def score_strategy(key, ctx):
    """ctx: vix, intraday (M4 assessment), patterns (M5), premium_rank, dte, stats {key: {closed, wins}}, theta_stall."""
    computed = dict(vix=factor_vix(key, ctx.get('vix')), regime=factor_regime(key, ctx.get('intraday'), ctx.get('patterns')),
                    premium=factor_premium(key, ctx.get('premium_rank')), theta_stall=factor_theta_stall(key, ctx.get('theta_stall')),
                    structure=factor_structure(key, ctx.get('dte')),
                    history=factor_history(key, (ctx.get('stats') or {}).get(key)))
    factors, used, total = [], 0, 0.0
    for name, (s, note) in computed.items():
        factors.append(dict(key=name, label=FACTOR_LABEL[name], weight=WEIGHTS[name], score=s, note=note,
                            status='AVAILABLE' if s is not None else 'MISSING'))
        if s is not None:
            used += WEIGHTS[name]
            total += WEIGHTS[name] * s / 10
    share = used / sum(WEIGHTS.values())
    score = round(100 * total / used) if used and share >= MIN_WEIGHT_SHARE else None
    label = None if score is None else 'STRONG FIT' if score >= 75 else 'FAIR FIT' if score >= 55 else 'WEAK FIT'
    return dict(key=key, **STRATEGIES[key], score=score, label=label, weight_used=used, weight_share=round(share, 3),
                status='SCORED' if score is not None else 'INSUFFICIENT_EVIDENCE', factors=factors,
                missing=[f['key'] for f in factors if f['status'] == 'MISSING'],
                note='Fit score: weighted rules, not a probability of profit.')


def snap(strikes, target):
    return min(strikes, key=lambda s: (abs(s - target), s)) if strikes else None


def leg_plan(key, atm, strikes, params):
    """[(action, option_type, strike)] for a new position."""
    if key in ('PLAIN_STRADDLE', 'DYNAMIC_LEG_CUTTING', 'PROGRESSIVE_BOUNDARY_STRADDLE'):
        return [('SELL', 'CE', atm), ('SELL', 'PE', atm)]
    off, wing = params['short_offset'], params['wing_width']
    sc, sp = snap(strikes, atm + off), snap(strikes, atm - off)
    return [('SELL', 'CE', sc), ('SELL', 'PE', sp), ('BUY', 'CE', snap(strikes, sc + wing)), ('BUY', 'PE', snap(strikes, sp - wing))]


def condor_check(sel, listed):
    """Your own four iron-condor strikes. Returns (plan, None) or (None, error code)."""
    try:
        sc, bc, sp, bp = (float(sel[k]) for k in ('sell_ce', 'buy_ce', 'sell_pe', 'buy_pe'))
    except (KeyError, TypeError, ValueError):
        return None, 'CONDOR_STRIKES_INCOMPLETE'
    if any(x not in listed for x in (sc, bc, sp, bp)):
        return None, 'STRIKE_NOT_LISTED'
    if not bc > sc:
        return None, 'CONDOR_CALL_WING_NOT_ABOVE_SHORT'
    if not bp < sp:
        return None, 'CONDOR_PUT_WING_NOT_BELOW_SHORT'
    if not sc >= sp:
        return None, 'CONDOR_SHORT_CALL_BELOW_SHORT_PUT'
    return [('SELL', 'CE', sc), ('SELL', 'PE', sp), ('BUY', 'CE', bc), ('BUY', 'PE', bp)], None


def fill_price(action, quote):
    """Paper fill: sells at the bid, buys at the ask; the LTP only when depth is missing."""
    if not quote or quote.get('ltp') is None:
        return None, None
    side = quote.get('bid') if action == 'SELL' else quote.get('ask')
    return (side, 'BID' if action == 'SELL' else 'ASK') if side else (quote['ltp'], 'LTP')


def preview(key, legs, lot_size, lots, max_loss=None):
    """legs: [dict(action, option_type, strike, price)]; points per unit, rupees for the whole quantity."""
    qty = lot_size * lots
    if any(l.get('price') is None for l in legs):
        return dict(status='QUOTES_INCOMPLETE', quantity=qty, lots=lots, lot_size=lot_size)
    credit = sum(l['price'] if l['action'] == 'SELL' else -l['price'] for l in legs)
    out = dict(status='OK', quantity=qty, lots=lots, lot_size=lot_size, credit_points=round(credit, 2), credit_rupees=round(credit * qty, 2))
    sells = {l['option_type']: l['strike'] for l in legs if l['action'] == 'SELL'}
    buys = {l['option_type']: l['strike'] for l in legs if l['action'] == 'BUY'}
    out['breakevens'] = [round(sells['PE'] - credit, 2), round(sells['CE'] + credit, 2)] if {'CE', 'PE'} <= sells.keys() else []
    if key == 'IRON_CONDOR' and {'CE', 'PE'} <= buys.keys():
        width = max(buys['CE'] - sells['CE'], sells['PE'] - buys['PE'])
        out['max_loss_rupees'] = round((width - credit) * qty, 2)
        out['max_loss_side_rupees'] = dict(CE=round((buys['CE'] - sells['CE'] - credit) * qty, 2), PE=round((sells['PE'] - buys['PE'] - credit) * qty, 2))
        out['max_loss_basis'] = 'Widest wing minus net credit'
    elif key == 'DYNAMIC_LEG_CUTTING' and max_loss:
        out['max_loss_rupees'] = float(max_loss)
        out['max_loss_basis'] = 'Whole-position net loss trigger before slippage'
    else:
        out['max_loss_rupees'] = None
        out['max_loss_basis'] = 'Unlimited'
    return out


def leg_pnl(leg, ltp):
    """Points per unit and rupees for one leg; closed legs use their exit price."""
    mark = leg['exit_price'] if leg['status'] == 'CLOSED' else ltp
    if mark is None:
        return None, None
    pts = (leg['entry_price'] - mark) if leg['side'] == 'SELL' else (mark - leg['entry_price'])
    return round(pts, 2), round(pts * leg['quantity'], 2)


def suggestions(patterns, legs, atm, spot, strikes, params, lots):
    """Concrete adjustment items for an open straddle-type run. Items close a leg or open a new one."""
    open_short = {l['option_type']: l for l in legs if l['status'] == 'OPEN' and l['side'] == 'SELL'}
    open_long = [l for l in legs if l['status'] == 'OPEN' and l['side'] == 'BUY']
    wing = params['wing_width']
    out = []

    def close(l):
        return dict(close_leg_id=l['id'], action='BUY' if l['side'] == 'SELL' else 'SELL', option_type=l['option_type'], strike=l['strike'], lots=l['lots'])

    def new(action, kind, strike):
        return dict(action=action, option_type=kind, strike=strike, lots=lots)

    for p in patterns:
        name, sig, items, title = p['pattern'], p.get('signals') or {}, [], None
        if name == 'GRADUAL_DRIFT' and sig.get('losing_leg') in open_short and atm is not None:
            l = open_short[sig['losing_leg']]
            if l['strike'] != atm:
                title, items = 'Roll losing %s leg to the new ATM' % l['option_type'], [close(l), new('SELL', l['option_type'], atm)]
        elif name == 'SUDDEN_MOVE' and atm is not None:
            kind = 'PE' if sig.get('move_direction') == 'BEARISH' else 'CE'
            strike = snap(strikes, atm - wing if kind == 'PE' else atm + wing)
            title, items = 'Buy a protective %s %s' % (strike, kind), [new('BUY', kind, strike)]
        elif name in ('VOL_EXPANSION',) and not open_long and {'CE', 'PE'} <= open_short.keys():
            title = 'Add wings (iron butterfly)'
            items = [new('BUY', 'CE', snap(strikes, open_short['CE']['strike'] + wing)), new('BUY', 'PE', snap(strikes, open_short['PE']['strike'] - wing))]
        elif name == 'THETA_DECAY_TRAP' and spot is not None:
            itm = next((l for l in open_short.values() if (l['option_type'] == 'CE' and spot > l['strike']) or (l['option_type'] == 'PE' and spot < l['strike'])), None)
            if itm:
                title, items = 'Close the in-the-money %s leg' % itm['option_type'], [close(itm)]
        elif name == 'WHIPSAW' and {'CE', 'PE'} <= open_short.keys() and atm is not None:
            off = params['short_offset']
            title = 'Widen to a strangle'
            items = [close(open_short['CE']), close(open_short['PE']), new('SELL', 'CE', snap(strikes, atm + off)), new('SELL', 'PE', snap(strikes, atm - off))]
        elif name == 'GAMMA_SQUEEZE':
            title, items = 'Close the whole position', [close(l) for l in legs if l['status'] == 'OPEN']
        if items:
            out.append(dict(source=name, kind='PATTERN', urgency=p['urgency'], confidence=p.get('confidence'), title=title,
                            reason=p['adjustment']['description'], risk=p['adjustment']['risk'], items=items))
    if not open_long and {'CE', 'PE'} <= open_short.keys():
        out.append(dict(source='ADD_WINGS', kind='ALTERNATIVE', urgency=None, title='Add wings (iron butterfly)',
                        reason='Buy OTM protection on both sides to cap the maximum loss. Keeps the position open.', risk='Costs premium; lowers the maximum profit.',
                        items=[new('BUY', 'CE', snap(strikes, open_short['CE']['strike'] + wing)), new('BUY', 'PE', snap(strikes, open_short['PE']['strike'] - wing))]))
    opened = [l for l in legs if l['status'] == 'OPEN']
    if opened:
        out.append(dict(source='CLOSE_ALL', kind='ALTERNATIVE', urgency=None, title='Close the entire position',
                        reason='Exit every open leg at market and book the current P&L.', risk='Locks in the current result.', items=[close(l) for l in opened]))
    return out


def auto_candidates(patterns, enabled, cooldowns, now_ts, cooldown_seconds=1800):
    """Enabled HIGH/CRITICAL patterns outside their cooldown, in ranked order."""
    return [p for p in patterns if p['pattern'] in enabled and p['urgency'] in AUTO_URGENCY
            and now_ts - cooldowns.get(p['pattern'], -1e18) >= cooldown_seconds]


def auto_pick(patterns, enabled, cooldowns, now_ts, cooldown_seconds=1800):
    """First enabled HIGH/CRITICAL pattern outside its cooldown, or None."""
    found = auto_candidates(patterns, enabled, cooldowns, now_ts, cooldown_seconds)
    return found[0] if found else None
