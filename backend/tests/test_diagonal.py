"""Double diagonal (monthly hedges + weekly premium selling): setup checks, Paper-only entry, the hard rules, weekly
settlement while the hedges carry on, controlled re-entry and the replay. All quotes are TEST_FIXTURE / SIMULATED."""
from datetime import datetime, timedelta, timezone
import pytest
from backend import diagonal_engine as E
from backend import diagonal_replay
from backend.market_calendar import IST
from backend.tests.test_foundation import db  # noqa: F401  (fixture)
from backend.tests.test_strategy import lab  # noqa: F401  (fixture)
from backend.tests.test_premiums import tick_all
from backend.tests.test_exit_rules import SPOTS, set_price, step

UTC = timezone.utc
WEEKLY, HEDGE = '2026-12-01', '2026-12-29'
PICK = dict(weekly_expiry=WEEKLY, hedge_expiry=HEDGE, buy_ce=25900, sell_ce=25750, sell_pe=25450, buy_pe=25400)


def setup(c, **kw):
    q = dict(PICK, **kw)
    return c.get('/api/v1/diagonal/setup', params={k: v for k, v in q.items() if v is not None}).json()


def enter(c, **kw):
    body = dict(PICK, index='NIFTY', lots=1, max_loss=50000)
    body.update(kw)
    r = c.post('/api/v1/diagonal/execute', json=body)
    assert r.status_code == 200, r.text
    return r.json()


def dd(c, run_id):
    return c.get('/api/v1/diagonal/runs/' + run_id).json()


def leg(d, side, kind, status='OPEN'):
    return [l for l in d['run']['legs'] if l['side'] == side and l['option_type'] == kind and l['status'] == status]


# ------------------------------------------------------------ pure engine
def test_validation_catches_broken_structures():
    ctx = dict(listed={WEEKLY: dict(dte=6, family='weekly'), HEDGE: dict(dte=25, family='monthly'), '2026-11-23': dict(dte=0, family='monthly')},
               strikes={WEEKLY: {25400.0 + 50 * i for i in range(11)}, HEDGE: {25400.0 + 50 * i for i in range(11)}}, today='2026-11-23', spot=25611.7, max_lots=50)
    base = dict(PICK, buy_ce_lots=1, sell_ce_lots=1, sell_pe_lots=1, buy_pe_lots=1)
    assert E.validate(base, ctx)[0] == []
    errs, _ = E.validate(dict(base, buy_ce=25700), ctx)
    assert 'CALL_HEDGE_BELOW_SHORT_CALL' in errs
    errs, _ = E.validate(dict(base, sell_ce_lots=2), ctx)
    assert 'CALL_SHORTS_EXCEED_HEDGE' in errs                      # never a naked short
    errs, _ = E.validate(dict(base, weekly_expiry=HEDGE, hedge_expiry=WEEKLY), ctx)
    assert 'WEEKLY_AFTER_HEDGE_EXPIRY' in errs
    errs, _ = E.validate(dict(base, weekly_expiry='2026-11-23'), ctx)
    assert 'WEEKLY_EXPIRES_TODAY' in errs
    _, warns = E.validate(dict(base, weekly_expiry=HEDGE), ctx)
    assert 'SAME_EXPIRY_IS_A_CONDOR' in warns


def test_economics_do_not_assume_decay_is_profit():
    legs = [dict(side='BUY', kind='CE', strike=25900, expiry=HEDGE, dte=25, qty=65, price=120.0, entry=120.0),
            dict(side='SELL', kind='CE', strike=25750, expiry=WEEKLY, dte=6, qty=65, price=60.0, entry=60.0),
            dict(side='SELL', kind='PE', strike=25450, expiry=WEEKLY, dte=6, qty=65, price=55.0, entry=55.0),
            dict(side='BUY', kind='PE', strike=25400, expiry=HEDGE, dte=25, qty=65, price=110.0, entry=110.0)]
    local = datetime(2026, 11, 23, 10, 30, tzinfo=IST)
    legs = E.enrich(legs, 25611.7, local)
    eco = E.economics(legs, 25611.7, costs_rupees=400)
    # the weekly credit decays faster, but the hedges lose time value too and a move costs money: the expected
    # result at the market's own implied vol is not simply the credit
    assert eco['hedge_decay_to_weekly_rupees'] < 0                  # the hedges lose value over the week too
    assert eco['expected_at_implied_rupees'] < eco['pnl_if_unchanged_rupees']
    cov = E.coverage(legs, 25611.7)
    assert cov['verdict'] in ('ADEQUATE', 'PARTIAL', 'WEAK')
    gap = E.gap_risk(legs, 25611.7, 'NIFTY', local)
    assert gap['worst_rupees'] < 0


# ------------------------------------------------------------ setup and entry
def test_setup_preview_shows_costs_margin_and_risk(lab):
    m, app, ex, c = lab
    p = setup(c)
    assert p['status'] == 'OK', p.get('errors')
    assert p['paper_only'] and p['mode'] == 'PAPER' and p['weekly_expiry'] == WEEKLY and p['hedge_expiry'] == HEDGE
    assert [(l['action'], l['option_type'], l['expiry']) for l in p['legs']] == [('BUY', 'CE', HEDGE), ('SELL', 'CE', WEEKLY), ('SELL', 'PE', WEEKLY), ('BUY', 'PE', HEDGE)]
    assert p['hedge_cost_rupees'] > 0 and p['weekly_credit_rupees'] > 0
    assert p['charges']['round_trip_rupees'] > 0 and p['margin']['status'] in ('OK', 'INSUFFICIENT_FUNDS')
    for k in ('greeks', 'stress', 'gap', 'curve', 'coverage', 'economics', 'term', 'fit', 'liquidity'):
        assert p[k] is not None, k
    assert p['can_execute'] and not p['errors']
    bad = setup(c, buy_ce=25700)
    assert 'CALL_HEDGE_BELOW_SHORT_CALL' in bad['errors'] and not bad['can_execute']
    d = c.get('/api/v1/diagonal/setup').json()                       # defaults: next weekly + first monthly 3+ days later
    assert d['weekly_expiry'] == WEEKLY and d['hedge_expiry'] == HEDGE and d['status'] == 'OK'


def test_paper_entry_holds_two_expiries_and_live_is_refused(lab):
    m, app, ex, c = lab
    d = enter(c)
    run = d['run']
    assert run['strategy'] == 'DOUBLE_DIAGONAL' and run['mode'] == 'PAPER' and run['status'] == 'OPEN'
    assert sorted({l['expiry'] for l in run['legs']}) == [WEEKLY, HEDGE]
    assert d['diagonal']['cycle'] == 1 and len(d['diagonal']['hedges']) == 2 and len(d['diagonal']['cycles']) == 1
    full = c.get('/api/v1/execution/runs/' + run['id']).json()
    assert full['diagonal']['hedge_expiry'] == HEDGE
    r = c.post('/api/v1/diagonal/execute', json=dict(PICK, index='NIFTY', lots=1))
    assert r.status_code == 422                                      # max loss is required
    ex.mode = 'LIVE'
    r = c.post('/api/v1/diagonal/execute', json=dict(PICK, index='NIFTY', lots=1, max_loss=50000))
    assert r.status_code == 422 and r.json()['error']['code'] == 'PAPER_ONLY_STRATEGY'
    ex.mode = 'PAPER'


def test_overnight_limit_blocks_an_entry_that_a_gap_would_break(lab):
    m, app, ex, c = lab
    r = c.post('/api/v1/diagonal/execute', json=dict(PICK, index='NIFTY', lots=1, max_loss=50000, overnight_limit=10))
    assert r.status_code == 409 and r.json()['error']['code'] == 'OVERNIGHT_RISK_ABOVE_LIMIT'


def test_shorts_cannot_outgrow_or_leave_the_hedges(lab):
    m, app, ex, c = lab
    run = enter(c)['run']
    r = c.post(f"/api/v1/execution/runs/{run['id']}/apply", json=dict(items=[dict(action='SELL', option_type='CE', strike=25800, lots=1, expiry=WEEKLY)]))
    assert r.status_code in (409, 422) and r.json()['error']['code'] == 'SHORTS_EXCEED_HEDGE'
    r = c.post(f"/api/v1/execution/runs/{run['id']}/apply", json=dict(items=[dict(action='BUY', option_type='CE', strike=25900, lots=1, expiry=WEEKLY)]))
    assert r.status_code == 200                                      # adding protection is fine


# ------------------------------------------------------------ hard rules
def test_short_stop_buys_back_only_that_short(lab):
    m, app, ex, c = lab
    d = enter(c)
    sc = leg(d, 'SELL', 'CE')[0]
    m.clock.now += timedelta(seconds=3)
    tick_all(m, SPOTS)
    set_price(m, sc['instrument_token'], sc['entry_price'] * 2.2)
    ex.cycle()
    d = dd(c, d['run']['id'])
    assert d['run']['status'] == 'OPEN'
    assert leg(d, 'SELL', 'CE', 'CLOSED')[0]['closed_by'] == 'DD:SHORT_STOP'
    assert len(leg(d, 'SELL', 'PE')) == 1 and len(leg(d, 'BUY', 'CE')) == 1


def test_max_loss_closes_everything(lab):
    m, app, ex, c = lab
    d = enter(c, max_loss=50, overnight_limit=50000)
    step(m, ex, seconds=3, spots={'NIFTY': 25611.7 + 400, 'BANKNIFTY': 63425.9})
    ex.cycle()
    d = dd(c, d['run']['id'])
    assert d['run']['status'] == 'CLOSED' and all(l['closed_by'] == 'STOP_LOSS' for l in d['run']['legs'])


def test_held_overnight_not_squared_off_at_3_10(lab):
    m, app, ex, c = lab
    d = enter(c)
    m.clock.now = datetime(2026, 11, 23, 9, 40, 5, tzinfo=UTC)       # 15:10 IST, not an expiry of this run
    tick_all(m, SPOTS)
    ex.cycle()
    d = dd(c, d['run']['id'])
    assert d['run']['status'] == 'OPEN' and all(l['status'] == 'OPEN' for l in d['run']['legs'])


def test_weekly_expiry_day_closes_the_shorts_and_keeps_the_hedges(lab):
    m, app, ex, c = lab
    d = enter(c)
    m.clock.now = datetime(2026, 12, 1, 9, 40, 5, tzinfo=UTC)        # weekly expiry, 15:10 IST
    tick_all(m, SPOTS)
    ex.cycle()
    ex.cycle()
    d = dd(c, d['run']['id'])
    assert d['run']['status'] == 'OPEN'
    assert {l['closed_by'] for l in d['run']['legs'] if l['side'] == 'SELL'} <= {'DD:EXPIRY_CLOSE', 'DD:EXPIRY_DAY', 'EXPIRY_CLOSE'}
    assert not [l for l in d['run']['legs'] if l['side'] == 'SELL' and l['status'] == 'OPEN']
    assert len([l for l in d['run']['legs'] if l['side'] == 'BUY' and l['status'] == 'OPEN']) == 2
    assert any(s['source'] in ('DD_REENTER', 'DD_REENTRY_BLOCKED') for s in d['suggestions'])


def test_overnight_breach_closes_the_shorts_at_3_10(lab):
    m, app, ex, c = lab
    d = enter(c)
    run_id = d['run']['id']
    ex.dd_settings(run_id, overnight_limit=1)                        # any gap loss now breaches the limit
    m.clock.now = datetime(2026, 11, 23, 9, 25, 5, tzinfo=UTC)       # 14:55 IST: the pre-close check
    tick_all(m, SPOTS)
    ex.cycle()
    d = dd(c, run_id)
    assert d['diagonal']['risk']['overnight_breach']
    m.clock.now = datetime(2026, 11, 23, 9, 40, 5, tzinfo=UTC)       # 15:10 IST
    tick_all(m, SPOTS)
    ex.cycle()
    d = dd(c, run_id)
    assert {l['closed_by'] for l in d['run']['legs'] if l['side'] == 'SELL'} == {'DD:OVERNIGHT'}
    assert len([l for l in d['run']['legs'] if l['side'] == 'BUY' and l['status'] == 'OPEN']) == 2


# ------------------------------------------------------------ re-entry
def test_weekly_roll_needs_the_checks_and_counts_a_cycle(lab):
    m, app, ex, c = lab
    d = enter(c)
    run_id = d['run']['id']
    body = dict(weekly_expiry=WEEKLY, sell_ce=25800, lots=1)
    r = c.post(f'/api/v1/diagonal/runs/{run_id}/roll', json=body)
    assert r.json()['error']['code'] == 'WEEKLY_SHORT_ALREADY_OPEN'
    sc = leg(d, 'SELL', 'CE')[0]
    r = c.post(f"/api/v1/execution/runs/{run_id}/legs/close", json=dict(leg_ids=[sc['id']]))
    assert r.status_code == 200
    dry = c.post(f'/api/v1/diagonal/runs/{run_id}/roll', json=dict(body, dry_run=True)).json()
    assert dry['status'] == 'OK' and dry['gap']['worst_rupees'] <= 0
    d = c.post(f'/api/v1/diagonal/runs/{run_id}/roll', json=body).json()
    assert d['diagonal']['cycle'] == 2 and leg(d, 'SELL', 'CE')[0]['strike'] == 25800
    # no new shorts after 2:45 PM
    m.clock.now = datetime(2026, 11, 23, 9, 16, tzinfo=UTC)
    tick_all(m, SPOTS)
    sc = leg(d, 'SELL', 'CE')[0]
    c.post(f"/api/v1/execution/runs/{run_id}/legs/close", json=dict(leg_ids=[sc['id']]))
    r = c.post(f'/api/v1/diagonal/runs/{run_id}/roll', json=body)
    assert r.json()['error']['code'] == 'REENTRY_NOT_ALLOWED'


def test_settings_and_day_pnl_base(lab):
    m, app, ex, c = lab
    d = enter(c)
    run_id = d['run']['id']
    r = c.put(f'/api/v1/diagonal/runs/{run_id}/settings', json=dict(manage='AUTO', weekly_target_pct=50))
    assert r.status_code == 200 and r.json()['diagonal']['manage'] == 'AUTO' and r.json()['diagonal']['weekly_target_pct'] == 50
    run = ex.run(run_id)
    assert ex.day_base(run, m.clock().astimezone(IST).date()) == 0      # opened today: the whole P&L is today's


def test_dashboard_totals_add_up(lab):
    m, app, ex, c = lab
    d = enter(c)
    step(m, ex, seconds=60)
    ex.cycle()
    d = dd(c, d['run']['id'])
    t = d['diagonal']['totals']
    assert t['hedge_cost_rupees'] > 0 and t['weekly_premium_sold_rupees'] > 0
    assert t['realized_rupees'] + t['unrealized_rupees'] == pytest.approx(t['hedge_pnl_rupees'] + t['weekly_pnl_rupees'], abs=0.05)
    assert d['diagonal']['risk']['coverage']['verdict'] in ('ADEQUATE', 'PARTIAL', 'WEAK', 'NO_SHORTS')


# ------------------------------------------------------------ replay
def _bars(session, minute, prices, spot=25611.7):
    out = [dict(minute=minute, kind='INDEX', close=spot, expiry=None, strike=None)]
    for (expiry, kind, strike), px in prices.items():
        out.append(dict(minute=minute, kind=kind, expiry=expiry, strike=float(strike), close=px, bid=px - 0.5, ask=px + 0.5, lot_size=65))
    return out


def test_replay_reports_not_enough_data_honestly():
    sel = dict(PICK)
    lots = dict(buy_ce=1, sell_ce=1, sell_pe=1, buy_pe=1)
    r = diagonal_replay.run({}, sel, lots, 65)
    assert r['status'] == 'NOT_ENOUGH_DATA' and r['reasons']
    prices = {(HEDGE, 'CE', 25900): 120, (WEEKLY, 'CE', 25750): 60, (WEEKLY, 'PE', 25450): 55}
    r = diagonal_replay.run({'2026-11-23': _bars('2026-11-23', '2026-11-23T04:00:00Z', prices)}, sel, lots, 65)
    assert r['status'] == 'NOT_ENOUGH_DATA' and any('buy_pe' in x for x in r['reasons'])


def test_replay_applies_the_rules():
    sel = dict(PICK)
    lots = dict(buy_ce=1, sell_ce=1, sell_pe=1, buy_pe=1)
    days = ['2026-11-25', '2026-11-26', '2026-11-27', '2026-11-30', '2026-12-01']
    bars = {}
    for i, s in enumerate(days):
        decay = 1 - 0.18 * i
        p = {(HEDGE, 'CE', 25900): 120 - 4 * i, (WEEKLY, 'CE', 25750): 60 * decay, (WEEKLY, 'PE', 25450): 55 * decay, (HEDGE, 'PE', 25400): 110 - 4 * i}
        bars[s] = _bars(s, s + 'T04:00:00Z', p)
    r = diagonal_replay.run(bars, sel, lots, 65, charges=lambda rows: 200.0)
    assert r['status'] == 'OK', r['reasons']
    assert r['events'][0]['rule'] == 'DD:WEEKLY_TARGET'              # 60% captured on day 4
    assert [l['status'] for l in r['legs'] if l['side'] == 'SELL'] == ['CLOSED', 'CLOSED']
    assert r['net_rupees'] == pytest.approx(r['weekly_rupees'] + r['hedge_rupees'] - r['charges_rupees'], abs=0.05)


def test_replay_endpoint_without_recorded_bars(lab):
    m, app, ex, c = lab
    r = c.get('/api/v1/diagonal/replay', params=dict(PICK)).json()
    assert r['status'] == 'NOT_ENOUGH_DATA' and r['reasons']


def test_weekly_legs_settle_after_expiry_while_the_hedges_carry_on(lab):
    m, app, ex, c = lab
    d = enter(c)
    run_id = d['run']['id']
    m.clock.now = datetime(2026, 12, 2, 4, 0, 5, tzinfo=UTC)         # the day after the weekly expiry, 9:30 IST
    tick_all(m, SPOTS)
    ex.cycle()
    d = dd(c, run_id)
    assert d['run']['status'] == 'OPEN'
    hedges = [l for l in d['run']['legs'] if l['side'] == 'BUY']
    assert all(l['status'] == 'OPEN' for l in hedges)
    assert any(e.get('code') == 'EXPIRY_UNSETTLED_2026-12-01' for e in d['events'])     # waits for the official close
    from datetime import date
    ex.regime.bars = lambda: [dict(index_symbol='NIFTY', session_date=date(2026, 12, 1), close_status='OFFICIAL', close=25800.0)]
    m.clock.now += timedelta(minutes=1)
    tick_all(m, SPOTS)
    ex.cycle()
    d = dd(c, run_id)
    assert d['run']['status'] == 'OPEN'
    shorts = {l['option_type']: l for l in d['run']['legs'] if l['side'] == 'SELL'}
    assert all(l['status'] == 'CLOSED' for l in shorts.values())
    assert shorts['CE']['exit_price'] == pytest.approx(50.0) and shorts['PE']['exit_price'] == pytest.approx(0.0)   # intrinsic at 25800
    assert all(l['status'] == 'OPEN' for l in d['run']['legs'] if l['side'] == 'BUY')
    assert any(s['source'] in ('DD_REENTER', 'DD_REENTRY_BLOCKED', 'DD_END_CYCLE') for s in d['suggestions'])


def _decay_shorts(m, d, factor):
    for l in d['run']['legs']:
        if l['side'] == 'SELL' and l['status'] == 'OPEN':
            set_price(m, l['instrument_token'], round(l['entry_price'] * factor, 2))


def test_weekly_target_is_suggested_in_manual_and_booked_in_auto(lab):
    m, app, ex, c = lab
    d = enter(c)
    run_id = d['run']['id']
    m.clock.now += timedelta(minutes=1)
    tick_all(m, SPOTS)
    _decay_shorts(m, d, 0.25)                                          # 75% of the weekly credit captured
    ex.cycle()
    d = dd(c, run_id)
    assert all(l['status'] == 'OPEN' for l in d['run']['legs'])     # MANUAL: only a recommendation
    book = next(s for s in d['suggestions'] if s['source'] == 'DD_BOOK_WEEKLY')
    r = c.post(f'/api/v1/execution/runs/{run_id}/apply', json=dict(items=book['items'], source='SUGGESTION:DD_BOOK_WEEKLY'))
    assert r.status_code == 200, r.text
    assert all(l['status'] == 'CLOSED' for l in r.json()['legs'] if l['side'] == 'SELL')
    # AUTO on a fresh run
    d2 = enter(c, manage='AUTO')
    m.clock.now += timedelta(minutes=1)
    tick_all(m, SPOTS)
    _decay_shorts(m, d2, 0.25)
    ex.cycle()
    d2 = dd(c, d2['run']['id'])
    assert {l['closed_by'] for l in d2['run']['legs'] if l['side'] == 'SELL'} == {'DD:WEEKLY_TARGET'}
    assert all(l['status'] == 'OPEN' for l in d2['run']['legs'] if l['side'] == 'BUY')


def test_tested_short_gets_a_defensive_recommendation(lab):
    m, app, ex, c = lab
    d = enter(c)
    run_id = d['run']['id']
    step(m, ex, seconds=60, spots={'NIFTY': 25740.0, 'BANKNIFTY': 63425.9})   # at the short call
    ex.cycle()
    d = dd(c, run_id)
    assert 'CE' in d['diagonal']['risk']['tested']
    assert {'DD_CLOSE_TESTED', 'DD_ROLL_TESTED'} & {s['source'] for s in d['suggestions']}
