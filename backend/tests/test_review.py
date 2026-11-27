"""M9 performance review: hindsight checks, repeating findings and the daily report. All quotes are TEST_FIXTURE / SIMULATED."""
from datetime import datetime, timedelta, timezone

import sqlalchemy as sa

from backend.execution_storage import marks
from backend.regime_engine import RULES
from backend.review_engine import REVIEW, pattern_section, recurrence, regime_section, run_section, category
from backend.tests.test_exit_rules import SPOTS, detail, place, set_price, step
from backend.tests.test_foundation import db  # noqa: F401  (fixture)
from backend.tests.test_premiums import tick_all
from backend.tests.test_strategy import lab, EXPIRY  # noqa: F401  (fixture)

UTC = timezone.utc


# ------------------------------------------------------------ pure checks
def _pair(h, direction, conviction, realized, ret, votes=None, hit=None):
    ev = [dict(key=k, label=k, direction=dict(weight=w, votes=v, contribution={direction: 0.5})) for k, (w, v) in (votes or {}).items()]
    return dict(a=dict(horizon=h, direction=direction, conviction=conviction, evidence=ev, assessed_at='2026-11-23T05:00:00Z', scores={}),
                o=dict(status='RESOLVED', direction_hit=(direction == realized) if hit is None else hit, realized_direction=realized, realized_return=ret,
                       vol_trend_hit=None))


def test_regime_review_finds_a_wrong_way_item_a_worse_than_naive_call_and_todays_high_conviction_misses():
    h = 'NEXT_SESSION'
    key = next(k for k, (wd, _) in RULES['weights'][h].items() if wd)
    up = dict(BULLISH=0.8, SIDEWAYS=0.2, BEARISH=0.0)
    # 30 sessions: the engine keeps calling BULLISH, the market is mostly SIDEWAYS and the item's sign is mostly wrong
    window = [_pair(h, 'BULLISH', 'HIGH' if i % 2 else 'LOW', 'SIDEWAYS' if i < 24 else 'BULLISH', -0.001 if i < 24 else 0.004, {key: (1.0, up)})
              for i in range(30)]
    today = window[:3]
    sec, found = regime_section(today, window)
    keys = {f['key'] for f in found}
    assert 'REGIME_NEXT_BELOW_NAIVE' in keys
    assert 'REGIME_ITEM_%s_NEXT' % key.upper() in keys
    item = next(f for f in found if f['key'] == 'REGIME_ITEM_%s_NEXT' % key.upper())
    assert item['change']['proposed'] == RULES['weights'][h][key][0] / 2
    assert sec[h]['window']['naive_class'] == 'SIDEWAYS' and sec[h]['window']['scored'] == 30
    misses = [_pair(h, 'BULLISH', 'HIGH', 'BEARISH', -0.01) for _ in range(2)]
    _, found = regime_section(misses, misses)
    assert any(f['key'] == 'REGIME_NEXT_HIGH_CONVICTION_MISSES' for f in found)


def test_pattern_replay_flags_a_premium_spike_that_no_pattern_warned_about():
    t0 = datetime(2026, 11, 23, 4, 0, tzinfo=UTC)
    rows = []
    for i in range(60):
        v = 200 - 0.2 * i if i < 30 else 194 + 1.2 * (i - 30)        # quiet decay, then the premium climbs ~18%
        rows.append(dict(minute=(t0 + timedelta(minutes=i)).isoformat(), status='VALID', spot=25600.0, strike=25600.0, straddle_points=v, trading_dte=3))
    sec, found = pattern_section(rows, rows, 25600.0, 3, lambda t: None, t0 + timedelta(hours=5))
    assert sec['status'] == 'OK' and sec['spikes'] and not sec['spikes'][0]['caught']
    assert any(f['key'] == 'PATTERN_MISSED_SPIKES' for f in found)
    assert sec['benchmark']['worst_points'] > 0


def test_a_finding_is_ready_after_three_of_five_sessions_and_a_decision_overrides_it():
    f = lambda: [dict(key='EXIT_LEG_STOP_TOO_EARLY', severity='WATCH'), dict(key='X_INFO', severity='INFO')]
    hist = {'EXIT_LEG_STOP_TOO_EARLY': ['2026-11-18', '2026-11-20'], 'X_INFO': ['2026-11-18', '2026-11-20']}
    out = {x['key']: x for x in recurrence(f(), '2026-11-23', hist, {})}
    assert out['EXIT_LEG_STOP_TOO_EARLY']['status'] == 'READY' and out['EXIT_LEG_STOP_TOO_EARLY']['seen'] == 3
    assert out['X_INFO']['status'] == 'REPEATING'                           # information never becomes a change request
    out = {x['key']: x for x in recurrence(f(), '2026-11-23', {}, {})}
    assert out['EXIT_LEG_STOP_TOO_EARLY']['status'] == 'NEW'
    out = {x['key']: x for x in recurrence(f(), '2026-11-23', hist, {'EXIT_LEG_STOP_TOO_EARLY': dict(status='IMPLEMENTED')})}
    assert out['EXIT_LEG_STOP_TOO_EARLY']['status'] == 'BACK_AFTER_CHANGE'
    assert category('EXIT:TARGET_CONFIRMED') == ('TARGET', True) and category('LEG:LEG_STOP') == ('LEG_STOP', False) and category('SQUARE_OFF') == (None, False)


def test_run_hindsight_compares_each_close_with_holding_to_3_10():
    end = datetime(2026, 11, 23, 9, 40, tzinfo=UTC)
    out_at = datetime(2026, 11, 23, 5, 0, tzinfo=UTC)
    legs = [dict(id='a', instrument_token=1, tradingsymbol='CE', option_type='CE', strike=25600, side='SELL', lots=2, quantity=130, entry_price=100.0,
                 entry_at=out_at.isoformat(), exit_price=140.0, exit_at=out_at.isoformat(), status='CLOSED', opened_by='ENTRY', closed_by='LEG:LEG_STOP', entry_charges=20),
            dict(id='b', instrument_token=2, tradingsymbol='PE', option_type='PE', strike=25600, side='SELL', lots=2, quantity=130, entry_price=100.0,
                 entry_at=out_at.isoformat(), exit_price=60.0, exit_at=end.isoformat(), status='CLOSED', opened_by='ENTRY', closed_by='SQUARE_OFF', entry_charges=20)]
    run = dict(id='r', strategy='DYNAMIC_LEG_CUTTING', index_symbol='NIFTY', mode='PAPER', status='CLOSED', opened_at=out_at.isoformat(), closed_at=end.isoformat(),
               config=dict(adjust_mode='AUTO'), realized_pnl=-200.0, net_pnl=-300.0, charges_rupees=100.0, legs=legs)
    px = {1: 90.0, 2: 60.0}
    s = run_section(run, [dict(kind='NOTE', hold=True, net_rupees=-100.0, at=out_at.isoformat())], [dict(pnl_rupees=900.0)],
                    lambda tok, t: px[tok], lambda tok, a, b: [(b, 160.0)] if tok == 1 else [], end)
    d = s['decisions'][0]
    assert d['category'] == 'LEG_STOP' and d['effect_rupees'] == (90 - 140) * 130 and d['reversed'] and d['worst_avoided_rupees'] == (160 - 140) * 130
    assert s['hold_to_close_net'] == round((100 - 90) * 130 + (100 - 60) * 130 - 80, 2)
    assert s['holds'][0]['effect_rupees'] == -200.0 and s['gave_back'] == 1100.0


# ------------------------------------------------------------ the daily report, end to end
def _minute(m, app, ex, seconds=60, spots=None):
    step(m, ex, seconds, spots)
    app.state.premiums.cycle()
    ex.cycle()
    app.state.feed.cycle()


def test_end_of_day_review_runs_on_its_own_and_reports_a_reversed_leg_stop(lab):
    m, app, ex, c = lab
    rv = app.state.review
    run = place(c, 'DYNAMIC_LEG_CUTTING', adjust_mode='AUTO', max_loss=100000)
    ce = next(l for l in run['legs'] if l['option_type'] == 'CE')
    _minute(m, app, ex)
    step(m, ex, 3)
    set_price(m, ce['instrument_token'], round(ce['entry_price'] * 1.45, 2), spot=25611.7 + 60)
    ex.cycle()
    assert next(l for l in detail(c, run)['legs'] if l['id'] == ce['id'])['closed_by'] == 'LEG:LEG_STOP'
    for _ in range(12):                      # the market settles back: the stopped call is worth far less again
        _minute(m, app, ex)
    with app.state.execution.db.connect() as con:
        logged = [r.record for r in con.execute(sa.select(marks.c.record).where(marks.c.run_id == run['id']))]
    assert any((r.get('exit') or {}).get('score') is not None for r in logged)          # the minute decision log
    m.clock.now = datetime(2026, 11, 23, 9, 40, 5, tzinfo=UTC)                           # 15:10 IST square-off
    tick_all(m, SPOTS)
    ex.cycle()
    m.clock.now += timedelta(minutes=2)
    tick_all(m, SPOTS)
    app.state.feed.cycle()
    assert detail(c, run)['status'] == 'CLOSED'
    # nothing before the review time; at 16:20 IST it runs on its own
    rv.tick(datetime(2026, 11, 23, 10, 0, tzinfo=UTC))
    assert c.get('/api/v1/review/reports').json()['reports'] == []
    m.clock.now = datetime(2026, 11, 23, 10, 50, tzinfo=UTC)
    rv.tick()
    assert rv.error_code is None, rv.error_code
    reports = c.get('/api/v1/review/reports').json()['reports']
    assert len(reports) == 1 and reports[0]['trigger'] == 'AUTO' and reports[0]['status'] == 'OK'
    rep = c.get('/api/v1/review/reports/2026-11-23').json()
    r = rep['record']['runs'][0]
    stop = next(d for d in r['decisions'] if d['category'] == 'LEG_STOP')
    assert stop['end_price'] is not None and stop['effect_rupees'] < 0 and stop['reversed']
    assert r['hold_to_close_net'] is not None and r['exits_vs_hold'] is not None
    assert rep['record']['patterns']['NIFTY']['status'] == 'OK' and rep['record']['patterns']['NIFTY']['expiry'] == EXPIRY and rep['record']['data']['premium_valid_share'] > 0.9   # replayed from stored minutes
    keys = {f['key']: f for f in rep['findings']}
    assert 'EXIT_LEG_STOP_TOO_EARLY' in keys and keys['EXIT_LEG_STOP_TOO_EARLY']['status'] == 'NEW'
    assert keys['EXIT_LEG_STOP_TOO_EARLY']['change']['param'] == 'leg_stop_pct'
    assert rep['record']['parameters']['exit']['leg_stop_pct'] == 40 and rep['summary']['runs'] == 1
    md = c.get('/api/v1/review/reports/2026-11-23/markdown')
    assert md.status_code == 200 and '# Performance review · 2026-11-23' in md.text and 'LEG_STOP' in md.text
    # a manual re-run replaces the report; a decision is kept and shown
    again = c.post('/api/v1/review/run?session=2026-11-23').json()
    assert again['trigger'] == 'MANUAL' and len(c.get('/api/v1/review/reports').json()['reports']) == 1
    r = c.post('/api/v1/review/decisions', json=dict(key='EXIT_LEG_STOP_TOO_EARLY', status='DISMISSED', note='hard rule stays', session_date='2026-11-23'))
    assert r.json()['decision']['status'] == 'DISMISSED'
    rec = c.get('/api/v1/review/recurring').json()
    item = next(x for x in rec['items'] if x['key'] == 'EXIT_LEG_STOP_TOO_EARLY')
    assert item['seen'] == 1 and item['decision']['status'] == 'DISMISSED' and not item['ready']
    assert c.get('/api/v1/review/reports/2026-11-20').status_code == 404
    assert c.post('/api/v1/review/run?session=2026-11-22').status_code == 422          # a Sunday
    assert c.get('/api/v1/review/status').json()['auto_at'] == '16:15'
