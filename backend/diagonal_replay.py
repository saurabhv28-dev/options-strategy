"""Double diagonal replay over the recorded 1-minute feed bars (M7 feed recorder).

This is the only reliable history for the strategy: the validated EOD history has ATM straddles only, so OTM monthly
hedges cannot be priced from it. The replay takes the four legs you choose, enters at the first minute all four have a
price (buys at the ask, sells at the bid when recorded, otherwise the bar close), marks them every minute at the mid
(or close), and applies the strategy's own rules:
  * a weekly short is bought back at short_stop_mult x its sell price,
  * the weekly shorts are booked when weekly_target_pct of their credit is captured,
  * the whole position closes at max_loss (net, after estimated charges),
  * at 3:15 PM on the weekly expiry the shorts close; on the hedge expiry everything closes.
It never re-enters (that is always your decision live) and it says NOT_ENOUGH_DATA rather than guess when the legs
are missing, too few sessions are recorded or the replay does not reach the weekly expiry.
"""
from datetime import datetime, time, timezone

from backend import diagonal_engine as E
from backend.market_calendar import IST

MIN_SESSIONS = 3
LEGS = (('buy_ce', 'BUY', 'CE', 'hedge_expiry'), ('sell_ce', 'SELL', 'CE', 'weekly_expiry'),
        ('sell_pe', 'SELL', 'PE', 'weekly_expiry'), ('buy_pe', 'BUY', 'PE', 'hedge_expiry'))


def _sgn(side):
    return 1 if side == 'BUY' else -1


def _mid(b):
    if b.get('bid') and b.get('ask') and b['ask'] >= b['bid'] > 0:
        return (b['bid'] + b['ask']) / 2
    return b.get('close')


def _fill(b, side):
    px = b.get('ask') if side == 'BUY' else b.get('bid')
    return px if px and px > 0 else b.get('close')


def _local(minute):
    return datetime.fromisoformat(minute.replace('Z', '+00:00')).astimezone(IST)


def run(bars_by_session, sel, lots, lot_size, charges=None, max_loss=None, weekly_target_pct=None, short_stop_mult=None):
    """bars_by_session: {session: [bar dict as FeedRecorder.query returns]}; sel: strikes and both expiries.
    charges(rows) -> rupees for a list of dict(action, price, quantity) (entry + exit estimate). Pure function."""
    R = E.RULES
    target = (weekly_target_pct or R['weekly_target_pct']) / 100
    stop = short_stop_mult or R['short_stop_mult']
    sessions = sorted(bars_by_session)
    want = {(sel[e], k, float(sel[key])): key for key, _, k, e in LEGS}
    reasons = []
    if len(sessions) < MIN_SESSIONS:
        reasons.append('Only %d recorded session(s); at least %d are needed' % (len(sessions), MIN_SESSIONS))
    # minute -> {leg_key: bar}, spot by minute
    series, spot = {}, {}
    for s in sessions:
        for b in bars_by_session[s]:
            if b['kind'] == 'INDEX':
                spot[b['minute']] = b['close']
                continue
            key = want.get((b.get('expiry'), b['kind'], b.get('strike')))
            if key:
                series.setdefault(b['minute'], {})[key] = b
    seen = {k for m in series.values() for k in m}
    missing = [k for k, *_ in LEGS if k not in seen]
    if missing:
        reasons.append('No recorded bars for: %s (the recorder keeps ATM ± 15 strikes of the recorded expiries)' % ', '.join(missing))
    minutes = sorted(series)
    entry_at = next((m for m in minutes if len(series[m]) == 4), None)
    if entry_at is None and not missing:
        reasons.append('The four legs never had a price in the same minute')
    if entry_at is None:
        return dict(status='NOT_ENOUGH_DATA', reasons=reasons, sessions=sessions)
    qty = {k: lots[k] * lot_size for k, *_ in LEGS}
    side = {k: s for k, s, *_ in LEGS}
    legs = {}
    for k, s, kind, ekey in LEGS:
        b = series[entry_at][k]
        legs[k] = dict(side=s, kind=kind, strike=float(sel[k]), expiry=sel[ekey], qty=qty[k], entry=_fill(b, s), last=_mid(b), open=True, exit=None, closed_by=None)
    cost = (charges([dict(action=l['side'], price=l['entry'], quantity=l['qty']) for l in legs.values()]) if charges else 0.0) or 0.0
    credit = sum(l['entry'] * l['qty'] for l in legs.values() if l['side'] == 'SELL')
    hedge_cost = sum(l['entry'] * l['qty'] for l in legs.values() if l['side'] == 'BUY')
    events, path, worst, best = [], [], None, None
    last_bar = {k: series[entry_at][k] for k in legs}

    def pnl():
        return sum(_sgn(l['side']) * ((l['exit'] if not l['open'] else l['last']) - l['entry']) * l['qty'] for l in legs.values())

    def close(keys, at, why):
        for k in keys:
            l = legs[k]
            if l['open']:
                l['open'], l['exit'], l['closed_by'] = False, _fill(last_bar[k], 'SELL' if l['side'] == 'BUY' else 'BUY') or l['last'], why
        events.append(dict(minute=at, rule=why, legs=list(keys), net_rupees=round(pnl() - cost, 2)))

    shorts = [k for k in legs if legs[k]['side'] == 'SELL']
    for m in minutes[minutes.index(entry_at):]:
        for k, b in series[m].items():
            last_bar[k] = b
            px = _mid(b)
            if px is not None:
                legs[k]['last'] = px
        loc = _local(m)
        today = str(loc.date())
        net = pnl() - cost
        worst = net if worst is None else min(worst, net)
        best = net if best is None else max(best, net)
        path.append(dict(minute=m, spot=spot.get(m), net_rupees=round(net, 2)))
        if max_loss and net <= -max_loss:
            close([k for k in legs if legs[k]['open']], m, 'STOP_LOSS')
            break
        for k in shorts:
            if legs[k]['open'] and legs[k]['last'] >= stop * legs[k]['entry']:
                close([k], m, 'DD:SHORT_STOP')
        open_shorts = [k for k in shorts if legs[k]['open']]
        if open_shorts:
            cap = E.weekly_capture([dict(entry=legs[k]['entry'], price=legs[k]['last'], qty=legs[k]['qty']) for k in open_shorts])
            if cap is not None and cap >= target:
                close(open_shorts, m, 'DD:WEEKLY_TARGET')
        if loc.time() >= R['expiry_close']:
            if today == sel['hedge_expiry']:
                close([k for k in legs if legs[k]['open']], m, 'DD:EXPIRY_DAY')
                break
            if today == sel['weekly_expiry'] and any(legs[k]['open'] for k in shorts):
                close([k for k in shorts if legs[k]['open']], m, 'DD:EXPIRY_CLOSE')
    last = minutes[-1]
    reached = any(e['rule'] in ('DD:EXPIRY_CLOSE', 'DD:WEEKLY_TARGET', 'DD:SHORT_STOP', 'STOP_LOSS', 'DD:EXPIRY_DAY') for e in events) or \
        str(_local(last).date()) >= sel['weekly_expiry']
    if not reached:
        reasons.append('The recorded data ends before the weekly cycle finished (weekly expiry %s, data to %s)' % (sel['weekly_expiry'], str(_local(last).date())))
    final = pnl() - cost
    weekly = sum(_sgn(legs[k]['side']) * ((legs[k]['exit'] if not legs[k]['open'] else legs[k]['last']) - legs[k]['entry']) * legs[k]['qty'] for k in shorts)
    step = max(1, len(path) // 400)
    return dict(status='OK' if not reasons else 'NOT_ENOUGH_DATA', partial=bool(reasons), reasons=reasons, sessions=sessions,
                entered_at=entry_at, ended_at=last, credit_rupees=round(credit, 2), hedge_cost_rupees=round(hedge_cost, 2),
                charges_rupees=round(cost, 2), net_rupees=round(final, 2), weekly_rupees=round(weekly, 2), hedge_rupees=round(final + cost - weekly, 2),
                worst_rupees=round(worst or 0, 2), best_rupees=round(best or 0, 2), events=events,
                legs=[dict(leg=k, side=l['side'], kind=l['kind'], strike=l['strike'], expiry=l['expiry'], qty=l['qty'], entry=l['entry'],
                           exit=l['exit'], last=round(l['last'], 2) if l['last'] is not None else None, status='OPEN' if l['open'] else 'CLOSED', closed_by=l['closed_by'])
                      for k, l in legs.items()],
                path=path[::step])
