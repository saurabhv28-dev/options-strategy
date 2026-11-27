"""M9 performance review: an end-of-day, hindsight check of every rule and decision. Pure functions only.

The review never changes a parameter. It compares what each rule said or did with what the market did afterwards,
writes findings with stable keys, and a finding that keeps coming back (3 of the last 5 reviewed sessions) is marked
ready to implement with the parameter it points at. Small samples are labelled as such; one day is never evidence.

Inputs are plain data gathered by review_service: regime assessments with their outcomes, the day's M3 premium rows,
the strategy runs with their legs, events and minute marks, and a price lookup over the recorded 1-minute feed.
"""
import bisect
import math
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from backend.exit_engine import SETTINGS as EXIT
from backend.market_calendar import IST
from backend.regime_engine import HORIZONS, RULES
from backend.straddle_engine import detect_patterns

ENGINE_VERSION = 'm9-review-1.0'
UTC = timezone.utc

REVIEW = dict(
    window_sessions=20,          # rolling window for regime, entry fit and exit-score checks
    recur_window=5,              # a finding is counted over the last 5 reviewed sessions...
    recur_ready=3,               # ...and is ready to implement once it shows up in 3 of them
    forward_minutes=30,          # what happened in the 30 minutes after a pattern alarm / score reading
    alarm_rise_pct=3.0,          # a loss-pattern alarm was right if the fixed straddle then rose at least 3%
    alarm_quiet_pct=1.0,         # ...and a false alarm if it never rose 1% and ended lower
    spike_pct=8.0,               # a premium spike: the fixed straddle up 8% within 30 minutes
    spike_lookback=15,           # a spike counts as caught if a HIGH/CRITICAL pattern fired in the 15 minutes before it
    min_alarms=3,
    min_regime_scored=30,
    min_item_calls=15,
    item_wrong_rate=0.42,
    min_conviction_n=10,
    min_score_samples=30,
    money_threshold=500,         # rupees: below this a decision's hindsight effect is noise
    reversal_share=0.10,         # a cut 'reversed' when the leg ended 10% below the buy-back price
)

H_SHORT = {'INTRADAY_2_4H': 'INTRADAY', 'NEXT_SESSION': 'NEXT', 'MULTI_SESSION_3_5': 'MULTI'}
H_LABEL = {'INTRADAY_2_4H': 'intraday (2–4 h)', 'NEXT_SESSION': 'next-session', 'MULTI_SESSION_3_5': '3–5 session'}


# ------------------------------------------------------------ helpers
def stamp(v):
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.replace(tzinfo=UTC) if v.tzinfo is None else v.astimezone(UTC)
    s = str(v).replace('Z', '+00:00')
    d = datetime.fromisoformat(s)
    return d.replace(tzinfo=UTC) if d.tzinfo is None else d.astimezone(UTC)


def rate(k, n):
    return round(k / n, 4) if n else None


def wilson(k, n, z=1.96):
    if not n:
        return None
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return [round(max(0.0, c - h), 4), round(min(1.0, c + h), 4)]


def mean(xs):
    xs = [x for x in xs if x is not None]
    return round(sum(xs) / len(xs), 2) if xs else None


def rs(v):
    return '—' if v is None else ('−' if v < 0 else '') + '₹{:,.0f}'.format(abs(v))


def pct(v, d=0):
    return '—' if v is None else ('{:.%df}%%' % d).format(100 * v)


def g(v):
    return '{:g}'.format(v) if isinstance(v, float) else str(v)


def finding(key, area, severity, title, detail, recommendation, evidence=None, change=None, sample=None):
    """One review finding. `key` is stable across sessions so repeats can be counted; `change` names the parameter."""
    return dict(key=key, area=area, severity=severity, title=title, detail=detail, recommendation=recommendation,
                evidence=evidence or {}, change=change, sample=sample)


# ------------------------------------------------------------ 1. regime engine
def _scored(pairs):
    return [p for p in pairs if p.get('o') and p['o'].get('status') == 'RESOLVED' and p['o'].get('direction_hit') is not None]


def _item_votes(a, key):
    it = next((i for i in a.get('evidence') or [] if i.get('key') == key), None)
    return (it or {}).get('direction', {}).get('votes') if it else None


def regime_section(today, window):
    """today / window: [dict(a=assessment record, o=outcome record or None)] for LIVE assessments."""
    out, found = {}, []
    for h in HORIZONS:
        hs = H_SHORT[h]
        t = [p for p in today if p['a'].get('horizon') == h]
        w = [p for p in window if p['a'].get('horizon') == h]
        ts, ws = _scored(t), _scored(w)
        called_t = [p for p in t if p['a'].get('direction') != 'INSUFFICIENT_EVIDENCE']
        misses = [p for p in ts if p['a'].get('conviction') == 'HIGH' and not p['o']['direction_hit']]
        realized = defaultdict(int)
        for p in ws:
            realized[p['o'].get('realized_direction')] += 1
        naive_cls, naive_n = max(realized.items(), key=lambda kv: kv[1]) if realized else (None, 0)
        hits_w = sum(1 for p in ws if p['o']['direction_hit'])
        by_conv = {}
        for c in ('LOW', 'MODERATE', 'HIGH'):
            cs = [p for p in ws if p['a'].get('conviction') == c]
            by_conv[c] = dict(n=len(cs), hits=sum(1 for p in cs if p['o']['direction_hit']), accuracy=rate(sum(1 for p in cs if p['o']['direction_hit']), len(cs)))
        vol = [p for p in w if p.get('o') and p['o'].get('vol_trend_hit') is not None]
        vol_hits = sum(1 for p in vol if p['o']['vol_trend_hit'])
        # each evidence item: when it voted clearly up or down, how often was the sign right?
        items = {}
        weights = RULES['weights'][h]
        for key, (wd, _) in weights.items():
            if not wd:
                continue
            n = k = 0
            for p in ws:
                v = _item_votes(p['a'], key)
                r = p['o'].get('realized_return')
                if not v or r is None or r == 0:
                    continue
                best = max(('BULLISH', 'BEARISH'), key=lambda c: v.get(c, 0))
                other = 'BEARISH' if best == 'BULLISH' else 'BULLISH'
                if v.get(best, 0) >= 0.5 and v.get(best, 0) - v.get(other, 0) >= 0.25:
                    n += 1
                    k += (r > 0) == (best == 'BULLISH')
            items[key] = dict(weight=wd, calls=n, sign_right=k, accuracy=rate(k, n))
        out[h] = dict(label=H_LABEL[h],
                      today=dict(assessments=len(t), called=len(called_t), insufficient=len(t) - len(called_t), scored=len(ts),
                                 hits=sum(1 for p in ts if p['o']['direction_hit']), pending=len([p for p in called_t if not p.get('o')]),
                                 high_conviction_misses=[dict(at=p['a'].get('assessed_at'), called=p['a'].get('direction'),
                                                              realized=p['o'].get('realized_direction'), scores=p['a'].get('scores')) for p in misses]),
                      window=dict(scored=len(ws), hits=hits_w, accuracy=rate(hits_w, len(ws)), ci95=wilson(hits_w, len(ws)),
                                  naive_class=naive_cls, naive_accuracy=rate(naive_n, len(ws)), by_conviction=by_conv,
                                  vol_trend=dict(n=len(vol), hits=vol_hits, accuracy=rate(vol_hits, len(vol))), items=items),
                      small_sample=len(ws) < REVIEW['min_regime_scored'])
        # findings
        if len(misses) >= 2:
            pushers = defaultdict(float)
            for p in misses:
                called = p['a'].get('direction')
                for i in p['a'].get('evidence') or []:
                    c = (i.get('direction') or {}).get('contribution') or {}
                    if c.get(called):
                        pushers[i.get('label') or i.get('key')] += c[called]
            top = [k for k, _ in sorted(pushers.items(), key=lambda kv: -kv[1])[:3]]
            found.append(finding('REGIME_%s_HIGH_CONVICTION_MISSES' % hs, 'REGIME', 'WATCH',
                                 '%d high-conviction %s calls were wrong today' % (len(misses), H_LABEL[h]),
                                 'High conviction means the top score led the next by 25 or more, yet the market went the other way. '
                                 'The evidence that pushed these calls most: %s.' % (', '.join(top) or 'not recorded'),
                                 'If this repeats, raise the HIGH conviction margin (25) or reduce the weight of the items named above.',
                                 dict(misses=len(misses), top_items=top),
                                 dict(where='backend/regime_engine.py RULES', param='conviction_margin', current=list(RULES['conviction_margin']),
                                      proposed=[RULES['conviction_margin'][0], RULES['conviction_margin'][1] + 5]), sample=len(misses)))
        if len(ws) >= REVIEW['min_regime_scored'] and naive_cls and rate(hits_w, len(ws)) < rate(naive_n, len(ws)) - 0.05:
            found.append(finding('REGIME_%s_BELOW_NAIVE' % hs, 'REGIME', 'ACTION',
                                 'The %s direction call is worse than always saying %s' % (H_LABEL[h], naive_cls.lower()),
                                 'Over the last %d sessions: %s right (%d of %d), while simply calling %s every time would have been right %s.' %
                                 (REVIEW['window_sessions'], pct(rate(hits_w, len(ws))), hits_w, len(ws), naive_cls.lower(), pct(rate(naive_n, len(ws)))),
                                 'The direction scores add noise at this horizon. Check the evidence items flagged below; until then, trade this horizon as %s.' % naive_cls.lower(),
                                 dict(accuracy=rate(hits_w, len(ws)), naive=rate(naive_n, len(ws)), n=len(ws)), sample=len(ws)))
        lo, hi = by_conv['LOW'], by_conv['HIGH']
        if lo['n'] >= REVIEW['min_conviction_n'] and hi['n'] >= REVIEW['min_conviction_n'] and hi['accuracy'] <= lo['accuracy']:
            found.append(finding('REGIME_%s_CONVICTION_FLAT' % hs, 'REGIME', 'WATCH',
                                 'High conviction is not more accurate than low (%s)' % H_LABEL[h],
                                 'HIGH: %s of %d right. LOW: %s of %d right. The conviction label does not tell good calls from weak ones.' %
                                 (pct(hi['accuracy']), hi['n'], pct(lo['accuracy']), lo['n']),
                                 'Stop using conviction to size or filter at this horizon, or widen the HIGH margin.',
                                 dict(high=hi, low=lo),
                                 dict(where='backend/regime_engine.py RULES', param='conviction_margin', current=list(RULES['conviction_margin']),
                                      proposed=[RULES['conviction_margin'][0], RULES['conviction_margin'][1] + 5]), sample=hi['n'] + lo['n']))
        for key, s in items.items():
            if s['calls'] >= REVIEW['min_item_calls'] and s['accuracy'] is not None and s['accuracy'] <= REVIEW['item_wrong_rate']:
                found.append(finding('REGIME_ITEM_%s_%s' % (key.upper(), hs), 'REGIME', 'ACTION',
                                     '"%s" points the wrong way more often than not (%s)' % (key.replace('_', ' '), H_LABEL[h]),
                                     'When this evidence voted clearly up or down, the sign was right %s of %d times. It carries weight %s.' %
                                     (pct(s['accuracy']), s['calls'], s['weight']),
                                     'Halve its direction weight, or flip its reading if the pattern holds over more sessions.',
                                     s, dict(where='backend/regime_engine.py RULES.weights', param='%s.%s' % (h, key), current=s['weight'],
                                             proposed=round(s['weight'] / 2, 3)), sample=s['calls']))
        if len(vol) >= 20 and rate(vol_hits, len(vol)) < 0.40:
            found.append(finding('REGIME_%s_VOL_TREND_WEAK' % hs, 'REGIME', 'WATCH',
                                 'Volatility trend calls are mostly wrong (%s)' % H_LABEL[h],
                                 'Expanding / stable / contracting was right %s of %d times. Exit scores use this trend.' % (pct(rate(vol_hits, len(vol))), len(vol)),
                                 'Lower the points the exit score gives to an expanding trend until this improves.',
                                 dict(n=len(vol), hits=vol_hits), dict(where='backend/exit_engine.py exit_score', param='vol_trend points', current='+10', proposed='+5'),
                                 sample=len(vol)))
    return out, found


# ------------------------------------------------------------ 2. straddle loss patterns (replayed with hindsight)
def _valid(rows):
    return [r for r in rows if r.get('status') == 'VALID' and r.get('straddle_points')]


def pattern_section(rolling, fixed, anchor, dte, regime_at, end_minute):
    """Replays detect_patterns minute by minute exactly as the live desk saw it (rows up to that minute only), then
    checks each new alarm against what the fixed-strike straddle did in the next 30 minutes."""
    fv = [r for r in _valid(fixed) if stamp(r['minute']) <= end_minute]
    rv = _valid(rolling)
    if len(fv) < 10:
        return dict(status='NOT_ENOUGH_DATA', minutes=len(fv)), []
    times = [stamp(r['minute']) for r in fv]
    vals = [float(r['straddle_points']) for r in fv]
    rtimes = [stamp(r['minute']) for r in rolling]
    ftimes = [stamp(r['minute']) for r in fixed]
    fw = timedelta(minutes=REVIEW['forward_minutes'])
    active = defaultdict(set)         # pattern -> minutes active
    hot = set()                       # minutes with any HIGH/CRITICAL pattern
    alarms, prev = [], set()
    for t in times:
        ri = bisect.bisect_right(rtimes, t)
        fi = bisect.bisect_right(ftimes, t)
        pats = detect_patterns(rolling[:ri], fixed[:fi], anchor, dte, regime_at(t))
        now = set()
        for p in pats:
            now.add(p['pattern'])
            active[p['pattern']].add(t)
            if p['urgency'] in ('HIGH', 'CRITICAL'):
                hot.add(t)
            if p['pattern'] not in prev:
                alarms.append(dict(pattern=p['pattern'], urgency=p['urgency'], at=t))
        prev = now

    def forward(t):
        i = times.index(t)
        v = vals[i]
        nxt = [(times[j], vals[j]) for j in range(i + 1, len(times)) if times[j] <= t + fw]
        if not nxt:
            return None
        peak = max(x for _, x in nxt)
        return dict(start=v, peak=peak, end=nxt[-1][1], rise_pct=round(100 * (peak / v - 1), 2), end_pct=round(100 * (nxt[-1][1] / v - 1), 2))

    stats = defaultdict(lambda: dict(alarms=0, right=0, false=0, mixed=0, unscored=0, examples=[]))
    for a in alarms:
        s = stats[a['pattern']]
        s['alarms'] += 1
        f = forward(a['at'])
        if f is None:
            s['unscored'] += 1
            continue
        verdict = 'right' if f['rise_pct'] >= REVIEW['alarm_rise_pct'] else 'false' if f['rise_pct'] < REVIEW['alarm_quiet_pct'] and f['end_pct'] <= 0 else 'mixed'
        s[verdict] += 1
        if len(s['examples']) < 6:
            s['examples'].append(dict(at=a['at'].isoformat(), urgency=a['urgency'], verdict=verdict, rise_pct=f['rise_pct'], end_pct=f['end_pct']))
    for s in stats.values():
        judged = s['right'] + s['false']
        s['precision'] = rate(s['right'], judged)
    # spikes: did any pattern warn before the premium jumped?
    spikes, i = [], 0
    look = timedelta(minutes=REVIEW['spike_lookback'])
    while i < len(times):
        f = forward(times[i])
        if f and f['rise_pct'] >= REVIEW['spike_pct']:
            t = times[i]
            caught = any(t - look <= h <= t + timedelta(minutes=5) for h in hot)
            spikes.append(dict(at=t.isoformat(), rise_pct=f['rise_pct'], caught=caught))
            while i < len(times) and times[i] <= t + fw:
                i += 1
            continue
        i += 1
    first = next((k for k, t in enumerate(times) if t >= times[0] + timedelta(minutes=5)), 0)
    bench = dict(start_at=times[first].isoformat(), start_points=vals[first], end_at=times[-1].isoformat(), end_points=vals[-1],
                 seller_points=round(vals[first] - vals[-1], 2), worst_points=round(max(vals[first:]) - vals[first], 2), anchor_strike=anchor)
    section = dict(status='OK', minutes=len(fv), patterns={k: dict(v) for k, v in stats.items()}, spikes=spikes,
                   active_minutes={k: len(v) for k, v in active.items()}, benchmark=bench)
    found = []
    for name, s in stats.items():
        judged = s['right'] + s['false']
        if s['alarms'] >= REVIEW['min_alarms'] and judged >= 2 and s['precision'] is not None and s['precision'] < 0.34:
            found.append(finding('PATTERN_%s_FALSE_ALARMS' % name, 'PATTERNS', 'WATCH',
                                 '%s raised %d alarms, most of them false' % (name.replace('_', ' ').title(), s['alarms']),
                                 'Right %d, false %d, mixed %d. A false alarm means the straddle never rose %.0f%% in the next %d minutes and ended lower.' %
                                 (s['right'], s['false'], s['mixed'], REVIEW['alarm_quiet_pct'], REVIEW['forward_minutes']),
                                 'Make this pattern stricter so it stops pushing exits and leg cuts on noise.',
                                 dict(s, examples=s['examples']), dict(where='backend/straddle_engine.py detect_patterns', param=name + ' trigger',
                                                                         current='as is', proposed='stricter threshold'), sample=s['alarms']))
    missed = [s for s in spikes if not s['caught']]
    if missed:
        found.append(finding('PATTERN_MISSED_SPIKES', 'PATTERNS', 'WATCH',
                             '%d premium spike%s came with no warning' % (len(missed), '' if len(missed) == 1 else 's'),
                             'The fixed straddle rose %.0f%% or more within %d minutes (largest %.1f%%) and no HIGH or CRITICAL pattern fired in the %d minutes before.' %
                             (REVIEW['spike_pct'], REVIEW['forward_minutes'], max(s['rise_pct'] for s in missed), REVIEW['spike_lookback']),
                             'Loosen the sudden-move trigger or let the exit score react to a fast premium rise sooner.',
                             dict(spikes=missed), dict(where='backend/exit_engine.py SETTINGS', param='spike_pct', current=EXIT['spike_pct'],
                                                       proposed=max(4, EXIT['spike_pct'] - 2)), sample=len(spikes)))
    return section, found


# ------------------------------------------------------------ 3. strategy runs and every exit / leg decision
CATEGORY_CHANGE = {
    'TARGET': ('Profit target', 'curves() target share (straddle 0.70→0.30, condor 0.80→0.50)', 'start', '+0.05'),
    'TRAIL': ('Trailing floor', 'curves() give-back (straddle 0.35→0.10, condor 0.50→0.25)', 'give-back', '+0.05'),
    'DANGER': ('Danger exit', 'danger_score', EXIT['danger_score'], EXIT['danger_score'] + 5),
    'TRIGGER': ('Instant trigger', 'spike_pct', EXIT['spike_pct'], EXIT['spike_pct'] + 2),
    'HALF_BOOK': ('Half booking', 'half_book_score', EXIT['half_book_score'], EXIT['half_book_score'] + 5),
    'LEG_THREAT': ('Leg cut on threat score', 'leg_cut_score', EXIT['leg_cut_score'], EXIT['leg_cut_score'] + 5),
    'LEG_JUMP': ('Leg cut on a premium jump', 'leg_jump_pct', EXIT['leg_jump_pct'], EXIT['leg_jump_pct'] + 5),
    'LEG_SUDDEN': ('Leg cut on a sudden move', 'leg_cut_reads', EXIT['leg_cut_reads'], EXIT['leg_cut_reads'] + 1),
    'LEG_STOP': ('Fixed leg stop', 'leg_stop_pct', EXIT['leg_stop_pct'], EXIT['leg_stop_pct'] + 5),
    'LEG_CUT': ('Leg cut (confirmed)', 'leg_cut_score', EXIT['leg_cut_score'], EXIT['leg_cut_score'] + 5),
}


def category(closed_by):
    """(category, confirmed) for a leg's closing source; None for the end-of-day square-off, expiry or unknown."""
    s = str(closed_by or '')
    confirmed = s.endswith('_CONFIRMED')
    if s.startswith('EXIT:'):
        return s[5:].replace('_CONFIRMED', ''), confirmed
    if s.startswith('LEG:'):
        return s[4:], confirmed
    if s == 'AUTO:LEG_CUT':
        return 'LEG_CUT', True
    if s.startswith('AUTO:'):
        return 'PATTERN:' + s[5:], False
    if s == 'STOP_LOSS':
        return 'MAX_LOSS', False
    if s.startswith('DD:'):                      # double diagonal rules: short stop, weekly target, overnight, expiry
        return 'DIAGONAL_' + s[3:], False
    if s.startswith('MANUAL'):
        return 'MANUAL', False
    return None, False


def leg_value(l, price):
    """Rupee P&L of one leg if it were closed at `price`."""
    sign = 1 if l['side'] == 'SELL' else -1
    return sign * (l['entry_price'] - price) * l['quantity']


def run_section(run, events, marks, price_at, path, end_minute):
    """Hindsight on one run. price_at(token, t) -> last price at or before t; path(token, a, b) -> [(t, price)]."""
    legs = run['legs']
    entry = [l for l in legs if l['opened_by'] == 'ENTRY']
    entry_charges = sum(l.get('entry_charges') or 0 for l in entry)
    hold_gross = 0.0
    hold_ok = bool(entry)
    for l in entry:
        p = price_at(l['instrument_token'], end_minute)
        if p is None:
            hold_ok = False
            break
        hold_gross += leg_value(l, p)
    hold_net = round(hold_gross - 2 * entry_charges, 2) if hold_ok else None
    decisions = []
    for l in legs:
        cat, confirmed = category(l.get('closed_by'))
        if not cat or l['status'] != 'CLOSED' or l.get('exit_price') is None or not l.get('exit_at'):
            continue
        out_at = stamp(l['exit_at'])
        if out_at >= end_minute:
            continue
        p_end = price_at(l['instrument_token'], end_minute)
        after = path(l['instrument_token'], out_at, end_minute)
        d = dict(category=cat, confirmed=confirmed, leg=l['tradingsymbol'], side=l['side'], option_type=l['option_type'], strike=l['strike'],
                 lots=l['lots'], at=l['exit_at'], exit_price=l['exit_price'], end_price=p_end, opened_by=l['opened_by'])
        if p_end is not None:
            # positive = closing early was better than holding the leg to 3:10
            sign = 1 if l['side'] == 'SELL' else -1
            d['effect_rupees'] = round(sign * (p_end - l['exit_price']) * l['quantity'], 2)
            worst = max((x for _, x in after), default=None) if l['side'] == 'SELL' else min((x for _, x in after), default=None)
            d['worst_avoided_rupees'] = round(max(0.0, sign * (worst - l['exit_price']) * l['quantity']), 2) if worst is not None else None
            d['reversed'] = bool(l['side'] == 'SELL' and p_end < l['exit_price'] * (1 - REVIEW['reversal_share']))
        decisions.append(d)
    reentries = []
    for l in legs:
        if l['opened_by'] != 'LEG:REENTRY':
            continue
        if l['status'] == 'CLOSED' and l.get('exit_price') is not None:
            res = leg_value(l, l['exit_price'])
        else:
            p = price_at(l['instrument_token'], end_minute)
            res = leg_value(l, p) if p is not None else None
        cut_again = str(l.get('closed_by') or '').startswith('LEG:')
        reentries.append(dict(leg=l['tradingsymbol'], at=l['entry_at'], result_rupees=round(res, 2) if res is not None else None, cut_again=cut_again))
    final_net = run.get('net_pnl')
    holds = []
    for e in events:
        if e['kind'] == 'NOTE' and e.get('hold'):
            holds.append(dict(at=e['at'], code=e.get('code'), net_at_hold=e.get('net_rupees'), final_net=final_net,
                              effect_rupees=round(final_net - e['net_rupees'], 2) if final_net is not None and e.get('net_rupees') is not None else None))
    asked = [e for e in events if e['kind'] == 'ACTION' and e.get('confirm_loss')]
    gross_marks = [m.get('pnl_rupees') for m in marks if m.get('pnl_rupees') is not None]
    peak = max(gross_marks) if gross_marks else None
    return dict(id=run['id'], strategy=run['strategy'], index=run['index_symbol'], mode=run['mode'], status=run['status'], opened_at=run['opened_at'],
                closed_at=run['closed_at'], adjust_mode=run['config'].get('adjust_mode'), fit_score=(run.get('entry_score') or {}).get('score'),
                realized_gross=run.get('realized_pnl'), realized_net=final_net, charges=run.get('charges_rupees'),
                hold_to_close_net=hold_net, exits_vs_hold=round(final_net - hold_net, 2) if final_net is not None and hold_net is not None else None,
                peak_gross=peak, gave_back=round(peak - run['realized_pnl'], 2) if peak is not None and run.get('realized_pnl') is not None and peak > 0 else None,
                decisions=decisions, reentries=reentries, holds=holds, loss_prompts=len(asked), marks=len(marks))


def runs_findings(sections):
    found = []
    by_cat = defaultdict(list)
    for s in sections:
        for d in s['decisions']:
            if d.get('effect_rupees') is not None:
                by_cat[d['category']].append(d)
    for cat, ds in by_cat.items():
        if cat not in CATEGORY_CHANGE:
            continue
        name, param, cur, new = CATEGORY_CHANGE[cat]
        total = round(sum(d['effect_rupees'] for d in ds), 2)
        hurt = [d for d in ds if d['effect_rupees'] < 0]
        if total <= -REVIEW['money_threshold'] and len(hurt) * 2 >= len(ds):
            rev = sum(1 for d in ds if d.get('reversed'))
            hard = cat in ('LEG_STOP',)
            found.append(finding('EXIT_%s_TOO_EARLY' % cat, 'LEGS' if cat.startswith('LEG') else 'EXITS', 'WATCH',
                                 '%s closed too early today: holding would have made %s more' % (name, rs(-total)),
                                 '%d of %d closes were worse than holding to 3:10%s. Worst risk avoided after these closes: %s.' %
                                 (len(hurt), len(ds), ' (%d reversed by more than %d%%)' % (rev, 100 * REVIEW['reversal_share']) if rev else '',
                                  rs(max((d.get('worst_avoided_rupees') or 0) for d in ds))),
                                 ('This is a hard risk rule: change it only if this repeats over many sessions and the worst-case risk stays acceptable. '
                                  if hard else '') + 'Loosen %s from %s to %s.' % (param, g(cur), g(new)),
                                 dict(total_rupees=total, closes=len(ds), hurt=len(hurt), reversed=rev),
                                 dict(where='backend/exit_engine.py SETTINGS' if not cat in ('TARGET', 'TRAIL') else 'backend/exit_engine.py curves()',
                                      param=param, current=cur, proposed=new), sample=len(ds)))
    re = [r for s in sections for r in s['reentries']]
    bad = [r for r in re if r['cut_again'] and (r['result_rupees'] or 0) < 0]
    if bad:
        found.append(finding('LEG_REENTRY_CUT_AGAIN', 'LEGS', 'WATCH', '%d leg%s taken back and then cut again at a loss' % (len(bad), '' if len(bad) == 1 else 's'),
                             'Re-entry lost %s in total. The reversal signal fired before the move was really over.' % rs(sum(r['result_rupees'] for r in bad)),
                             'Ask for a stronger reversal before taking a leg back: raise reentry_score from %d to %d.' % (EXIT['reentry_score'], EXIT['reentry_score'] + 5),
                             dict(reentries=len(re), cut_again=len(bad)), dict(where='backend/exit_engine.py SETTINGS', param='reentry_score',
                                                                              current=EXIT['reentry_score'], proposed=EXIT['reentry_score'] + 5), sample=len(re)))
    holds = [h for s in sections for h in s['holds'] if h.get('effect_rupees') is not None]
    cost = [h for h in holds if h['effect_rupees'] < -REVIEW['money_threshold']]
    if cost:
        found.append(finding('HOLD_COST_MONEY', 'EXITS', 'WATCH', 'Choosing Hold on the loss popup cost %s' % rs(-sum(h['effect_rupees'] for h in cost)),
                             '%d of %d Hold choices ended worse than closing when asked.' % (len(cost), len(holds)),
                             'When the popup names a strong reason (danger score, breakeven crossed), confirming has been the better choice. '
                             'If this repeats, consider a shorter re-ask time.',
                             dict(holds=len(holds), costly=len(cost)), dict(where='backend/exit_engine.py SETTINGS', param='hold_reask_seconds',
                                                                           current=EXIT['hold_reask_seconds'], proposed=max(120, EXIT['hold_reask_seconds'] - 120)),
                             sample=len(holds)))
    for s in sections:
        if s['gave_back'] is not None and s['peak_gross'] and s['peak_gross'] >= 2 * EXIT['floor_buffer_min'] and s['realized_gross'] is not None \
                and s['realized_gross'] < 0.5 * s['peak_gross']:
            found.append(finding('EXIT_GAVE_BACK_PROFIT', 'EXITS', 'WATCH', 'A position gave back most of its profit',
                                 '%s peaked at %s gross and closed at %s.' % (s['strategy'].replace('_', ' ').title(), rs(s['peak_gross']), rs(s['realized_gross'])),
                                 'Tighten the give-back curve so the trailing floor locks in more of the peak.',
                                 dict(peak=s['peak_gross'], realized=s['realized_gross']),
                                 dict(where='backend/exit_engine.py curves()', param='give-back', current='straddle 0.35→0.10', proposed='−0.05'), sample=1))
            break
    worse = [s for s in sections if s['exits_vs_hold'] is not None and s['exits_vs_hold'] <= -2 * REVIEW['money_threshold'] and s['decisions']]
    if worse:
        found.append(finding('EXITS_COST_VS_HOLD', 'EXITS', 'INFO', 'Exits and adjustments cost %s versus simply holding to 3:10' % rs(-sum(s['exits_vs_hold'] for s in worse)),
                             'With hindsight, %d run%s would have done better with no exit or leg action at all. One day of this is normal: the rules pay '
                             'for protection on the days the market runs.' % (len(worse), '' if len(worse) == 1 else 's'),
                             'Look at the decision table; act only on the categories that repeat.', dict(runs=len(worse)), sample=len(worse)))
    return found


# ------------------------------------------------------------ 4. exit-score calibration (minute logs)
def score_samples(marks):
    """[(score, items, forward change of net P&L over the next 30 minutes)] from one run's minute marks."""
    rows = [(stamp(m['minute']), m['exit']) for m in marks if (m.get('exit') or {}).get('score') is not None and m['exit'].get('net') is not None]
    out, times = [], [t for t, _ in rows]
    fw = timedelta(minutes=REVIEW['forward_minutes'])
    for i, (t, x) in enumerate(rows):
        j = bisect.bisect_right(times, t + fw) - 1
        if j <= i or times[j] < t + fw - timedelta(minutes=5):
            continue
        out.append((x['score'], x.get('items') or {}, rows[j][1]['net'] - x['net']))
    return out


def calibration_section(samples):
    buckets = [('0–39', 0, 40), ('40–79', 40, 80), ('80–100', 80, 101)]
    out = dict(samples=len(samples), buckets=[], items={})
    for name, a, b in buckets:
        xs = [f for s, _, f in samples if a <= s < b]
        out['buckets'].append(dict(range=name, n=len(xs), mean_forward_rupees=mean(xs)))
    keys = {k for _, it, _ in samples for k in it}
    for k in sorted(keys):
        on = [f for _, it, f in samples if it.get(k)]
        off = [f for _, it, f in samples if not it.get(k)]
        out['items'][k] = dict(on=len(on), off=len(off), mean_on=mean(on), mean_off=mean(off))
    found = []
    low = [f for s, _, f in samples if s < EXIT['half_book_score']]
    high = [f for s, _, f in samples if s >= EXIT['half_book_score']]
    n = REVIEW['min_score_samples']
    if len(low) >= n and len(high) >= n and mean(high) >= mean(low):
        found.append(finding('EXIT_SCORE_NOT_PREDICTIVE', 'EXITS', 'ACTION', 'A high risk score has not been followed by worse P&L',
                             'Over the review window, 30 minutes after a score of %d or more the position moved %s on average; after a lower score, %s. '
                             'The score is not separating danger from noise.' % (EXIT['half_book_score'], rs(mean(high)), rs(mean(low))),
                             'Review the score items below and lower the points of the ones with no edge.',
                             dict(high_n=len(high), low_n=len(low), high_mean=mean(high), low_mean=mean(low)), sample=len(samples)))
    for k, s in out['items'].items():
        if s['on'] >= n and s['off'] >= n and s['mean_on'] is not None and s['mean_off'] is not None and s['mean_on'] >= s['mean_off'] + 50:
            found.append(finding('EXIT_ITEM_%s_NO_EDGE' % k.upper(), 'EXITS', 'WATCH', 'The "%s" score item has not signalled danger' % k.replace('_', ' '),
                                 'When it added points, the next 30 minutes averaged %s; without it, %s.' % (rs(s['mean_on']), rs(s['mean_off'])),
                                 'Lower the points this item adds in exit_score().',
                                 s, dict(where='backend/exit_engine.py exit_score', param=k + ' points', current='as is', proposed='halve'), sample=s['on']))
    return out, found


# ------------------------------------------------------------ 5. entry fit vs result
def entry_section(window_runs):
    rows = [(r['fit_score'], r['realized_net']) for r in window_runs if r.get('fit_score') is not None and r.get('realized_net') is not None]
    hi = [n for f, n in rows if f >= 60]
    lo = [n for f, n in rows if f < 60]
    out = dict(runs=len(rows), high_fit=dict(n=len(hi), mean_net=mean(hi), wins=sum(1 for x in hi if x > 0)),
               low_fit=dict(n=len(lo), mean_net=mean(lo), wins=sum(1 for x in lo if x > 0)))
    found = []
    if len(hi) >= 5 and len(lo) >= 5 and mean(hi) <= mean(lo):
        found.append(finding('ENTRY_FIT_NOT_PREDICTIVE', 'ENTRY', 'WATCH', 'Strategy fit score has not picked the better trades',
                             'Runs entered with a fit of 60+ averaged %s net; under 60, %s (%d and %d runs).' % (rs(mean(hi)), rs(mean(lo)), len(hi), len(lo)),
                             'Review the fit factors in strategy_engine; trust the regime and volatility factors less until this improves.',
                             out, sample=len(rows)))
    return out, found


# ------------------------------------------------------------ 6. data quality
def data_section(q):
    found = []
    if q.get('premium_minutes', 0) and q.get('premium_valid_share') is not None and q['premium_valid_share'] < 0.9:
        found.append(finding('DATA_PREMIUM_GAPS', 'DATA', 'WATCH', 'Only %s of minute premiums were valid' % pct(q['premium_valid_share']),
                             'Invalid minutes blind the pattern engine and the exit score. Common causes: stale option quotes, feed reconnects.',
                             'Check the feed status log for reconnects around the gaps.', q))
    if q.get('feed_bars', 0) == 0 and q.get('runs', 0):
        found.append(finding('DATA_FEED_NOT_RECORDED', 'DATA', 'WATCH', 'No 1-minute feed was recorded today',
                             'Without it the review cannot price legs after they were closed, so hold-to-3:10 checks fall back to snapshots.',
                             'Keep FEED_RECORD_ENABLED=true on the server.', q))
    if q.get('regime_assessments') and q.get('regime_insufficient_share', 0) > 0.3:
        found.append(finding('DATA_REGIME_INSUFFICIENT', 'DATA', 'WATCH', '%s of regime assessments had insufficient evidence' % pct(q['regime_insufficient_share']),
                             'The exit score then runs without regime points and leans cautious.', 'Check the regime inputs (history, PCR window, VIX).', q))
    if q.get('decision_minutes') == 0 and q.get('runs', 0):
        found.append(finding('DATA_NO_DECISION_LOG', 'DATA', 'INFO', 'No exit decisions were logged for today\'s runs',
                             'The exit-score check needs the minute decision log, which starts with this version.', 'Nothing to do; it fills from now on.', q))
    return q, found


# ------------------------------------------------------------ recurrence
def recurrence(found, today, history, decisions):
    """history: {key: [session dates (str) of earlier reports with that key]}, limited by the service to the last reports.
    decisions: {key: dict(status, at, session_date)}. Adds `seen`, `sessions`, `status` to every finding."""
    for f in found:
        dates = sorted(set(history.get(f['key'], [])) | {today})
        f['sessions'] = dates
        f['seen'] = len(dates)
        d = decisions.get(f['key'])
        if d and d['status'] == 'DISMISSED':
            f['status'] = 'DISMISSED'
        elif d and d['status'] == 'IMPLEMENTED':
            f['status'] = 'BACK_AFTER_CHANGE'
        elif f['seen'] >= REVIEW['recur_ready'] and f['severity'] != 'INFO':
            f['status'] = 'READY'
        elif f['seen'] >= 2:
            f['status'] = 'REPEATING'
        else:
            f['status'] = 'NEW'
    order = dict(READY=0, BACK_AFTER_CHANGE=1, REPEATING=2, NEW=3, DISMISSED=4)
    sev = dict(ACTION=0, WATCH=1, INFO=2)
    found.sort(key=lambda f: (order[f['status']], sev[f['severity']], f['key']))
    return found


# ------------------------------------------------------------ markdown
def markdown(report):
    s = report['summary']
    L = ['# Performance review · %s' % report['session_date'], '',
         'Generated %s (%s). Engine %s. Every check uses hindsight: it compares what a rule said or did with what the market did next. '
         'Nothing here changes a parameter on its own.' % (stamp(report['created_at']).astimezone(IST).strftime('%d %b %Y %H:%M IST'), report['trigger'].lower(), report['engine_version']), '',
         '## Summary', '',
         '- Net P&L today: %s across %d run%s (Paper %s, Real %s)' % (rs(s['net_rupees']), s['runs'], '' if s['runs'] == 1 else 's', rs(s['paper_net']), rs(s['live_net'])),
         '- Plain ATM straddle held 9:20 → 3:10: %s points' % ('—' if s.get('benchmark_points') is None else '%+.1f' % s['benchmark_points']),
         '- Regime calls scored today: %s' % s['regime_today'],
         '- Pattern alarms right / false: %s' % s['pattern_alarms'],
         '- Findings: %d (%d ready to implement, %d repeating)' % (s['findings'], s['ready'], s['repeating']), '']
    rec = [f for f in report['findings'] if f['status'] in ('READY', 'BACK_AFTER_CHANGE')]
    if rec:
        L += ['## Ready to implement', '']
        for f in rec:
            c = f.get('change') or {}
            L += ['### %s' % f['title'], '', f['detail'], '', '**Recommendation:** ' + f['recommendation'], '',
                  'Seen in %d of the last %d reviewed sessions (%s).' % (f['seen'], REVIEW['recur_window'], ', '.join(f['sessions'])), '']
            if c:
                L += ['Change: `%s` in %s: %s → %s' % (c.get('param'), c.get('where'), g(c.get('current')), g(c.get('proposed'))), '']
    L += ['## All findings', '']
    for f in report['findings']:
        L += ['- **[%s · %s · %s]** %s. %s %s' % (f['area'], f['severity'], f['status'].replace('_', ' ').lower(), f['title'], f['detail'], f['recommendation'])]
    L += ['', '## Decisions with hindsight', '', '| Run | Rule | Leg | Closed at | Price | 3:10 price | Effect vs holding |', '|---|---|---|---|---|---|---|']
    for r in report['record']['runs']:
        for d in r['decisions']:
            L.append('| %s | %s | %s | %s | %s | %s | %s |' % (r['strategy'].replace('_', ' ').title(), d['category'], d['leg'], stamp(d['at']).astimezone(IST).strftime('%H:%M'), d['exit_price'],
                                                         d.get('end_price', '—'), rs(d.get('effect_rupees'))))
    L += ['', '## Regime engine', '']
    for h, x in report['record']['regime'].items():
        w = x['window']
        L.append('- %s: today %d/%d right (%d pending); last %d sessions %s of %d (naive %s %s)%s' % (
            x['label'], x['today']['hits'], x['today']['scored'], x['today']['pending'], REVIEW['window_sessions'], pct(w['accuracy']), w['scored'],
            (w['naive_class'] or '—').lower(), pct(w['naive_accuracy']), ' · small sample' if x['small_sample'] else ''))
    L += ['', 'Positive effect means the rule did better than holding to 3:10. Prices are the recorded 1-minute closes.', '']
    return '\n'.join(L)
