"""Plan v2 exit rules: hard exits close on their own, soft exits at a loss ask first, profit is booked, legs are cut early
and taken back on a reversal, nothing is carried overnight, and iron-condor strikes are chosen by hand.
All quotes are TEST_FIXTURE / SIMULATED."""
from datetime import datetime, timedelta, timezone
from importlib import import_module
import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from backend.execution_service import ExecutionError
from backend.execution_storage import runs
from backend.exit_engine import SETTINGS, curves, exit_score, leg_decay, leg_reversal, leg_threat, settle_score, trail
from backend.market_calendar import IST
from backend.tests.test_foundation import db  # noqa: F401  (fixture)
from backend.tests.test_strategy import lab, EXPIRY  # noqa: F401  (fixture)
from backend.tests.test_premiums import tick_all

UTC = timezone.utc
SPOTS = {'NIFTY': 25611.7, 'BANKNIFTY': 63425.9}


def place(c, strategy='PLAIN_STRADDLE', **kw):
    r = c.post('/api/v1/strategy-lab/execute', json=dict(strategy=strategy, index='NIFTY', expiry=EXPIRY, lots=2, **kw))
    assert r.status_code == 200, r.text
    return r.json()


def set_price(m, token, ltp, spot=None):
    """TEST_FIXTURE tick for one contract (and the index), fresh at the market clock."""
    now = m.clock()
    ticks = [dict(instrument_token=token, last_price=ltp, exchange_timestamp=now, last_trade_time=now,
                  depth={'buy': [{'price': round(ltp - 0.05, 2), 'quantity': 75}], 'sell': [{'price': round(ltp + 0.05, 2), 'quantity': 75}]})]
    if spot is not None:
        ticks.append(dict(instrument_token=m.spots['NIFTY'], last_price=spot, exchange_timestamp=now))
    m.ingest(ticks)


def step(m, ex, seconds=60, spots=None):
    m.clock.now += timedelta(seconds=seconds)
    tick_all(m, spots or SPOTS)


def detail(c, run):
    return c.get('/api/v1/execution/runs/' + run['id']).json()


# ------------------------------------------------------------ pure rules
def test_curves_scores_and_floor():
    assert curves('PLAIN_STRADDLE', 0) == pytest.approx((0.70, 0.35)) and curves('PLAIN_STRADDLE', 100) == pytest.approx((0.30, 0.10))
    assert curves('IRON_CONDOR', 50) == pytest.approx((0.80, 0.50)) and curves('IRON_CONDOR', 100) == pytest.approx((0.50, 0.25))
    score, items, missing, have = exit_score({})
    assert score == 10 and items[0]['key'] == 'thin_data'          # nothing known: leans cautious, never blocks
    s, items, _, _ = exit_score(dict(regime=dict(direction='BULLISH', conviction='MODERATE'), adx=27, adx_prev=24, prem_change_10m=4.0, cushion_used=0.6))
    assert s == 10 + 15 + 10 + 10                                   # each signal adds on its own
    st = {}
    settle_score(st, 60, 0)
    settle_score(st, 20, 10)
    assert st['score_eff'] == 60                                    # down slowly
    settle_score(st, 20, 10 + SETTINGS['score_down_seconds'])
    assert st['score_eff'] == 20
    settle_score(st, 70, 500)
    assert st['score_eff'] == 70                                    # up at once
    st = {}
    assert not trail(st, 400, 0.35, 500) and st.get('floor') is None
    assert not trail(st, 6000, 0.35, 500) and st['floor'] == pytest.approx(3900)
    assert not trail(st, 6000, 0.10, 500) and st['floor'] == pytest.approx(5400)   # tighter give-back raises the floor
    assert not trail(st, 5500, 0.35, 500) and st['floor'] == pytest.approx(5400)   # never lowered
    assert trail(st, 5300, 0.35, 500)
    # DLC settings: higher buffer and a giveback floor
    assert SETTINGS['dlc_floor_buffer_min'] == 1500.0
    assert SETTINGS['dlc_giveback_min'] == 0.40


def test_dlc_trailing_floor_uses_wider_buffer_and_giveback():
    """DLC's trailing floor needs a higher profit before it activates, and the giveback never shrinks
    below dlc_giveback_min, so normal straddle premium swings don't close the position before the
    leg engine has a chance to cut and re-enter."""
    # A. The old buffer (500) would activate the trail; the DLC buffer (1500) should not
    st = {}
    assert not trail(st, 800, 0.35, SETTINGS['dlc_floor_buffer_min']), 'DLC trail must not activate at 800 (below 1500 buffer)'
    assert st.get('floor') is None
    # the same 800 profit WOULD activate with the old plain-straddle buffer
    st2 = {}
    assert not trail(st2, 800, 0.35, SETTINGS['floor_buffer_min'])
    assert st2['floor'] is not None, 'plain straddle trail should activate at 800 (above 500 buffer)'

    # B. The giveback floor: at high scores, DLC's giveback stays at dlc_giveback_min
    _, gb_raw = curves('DYNAMIC_LEG_CUTTING', 80)
    assert gb_raw < SETTINGS['dlc_giveback_min'], 'raw giveback at score 80 should be below the DLC floor'
    gb_clamped = max(gb_raw, SETTINGS['dlc_giveback_min'])
    assert gb_clamped == SETTINGS['dlc_giveback_min']

    # C. With the DLC giveback floor, the trail is wider: peak 2000, giveback 0.40 → floor at 1200
    st3 = {}
    assert not trail(st3, 2000, SETTINGS['dlc_giveback_min'], SETTINGS['dlc_floor_buffer_min'])
    assert st3['floor'] == pytest.approx(1200.0)
    assert not trail(st3, 1300, SETTINGS['dlc_giveback_min'], SETTINGS['dlc_floor_buffer_min']), 'should survive a 700-point dip from peak'
    assert trail(st3, 1100, SETTINGS['dlc_giveback_min'], SETTINGS['dlc_floor_buffer_min']), 'should exit when net falls through the floor'


def test_achievable_decay_shrinks_with_days_to_expiry():
    nine30 = datetime(2026, 11, 23, 9, 30, tzinfo=IST)
    d0, b0 = leg_decay('CE', 120.0, 25600, 25600, 0, nine30)
    d7, b7 = leg_decay('CE', 240.0, 25600, 25600, 7, nine30)
    assert b0 == b7 == 'BLACK_SCHOLES_IV' and d0 / 120 > 0.6 and d7 / 240 < 0.1
    square_off = datetime.combine(nine30.date(), SETTINGS['square_off'], IST)
    assert leg_decay('CE', 120.0, 25600, 25600, 0, square_off)[0] == 0.0


def test_leg_threat_and_reversal_scores():
    s, items = leg_threat('CE', 25600, 100.0, 121.0, 25700, None, None, {}, None, [], None)
    assert s == 30 + 20
    s, _ = leg_threat('CE', 25600, 100.0, 121.0, 25700, None, None, {}, dict(direction='SIDEWAYS', conviction='HIGH'), ['WHIPSAW'], None)
    assert s == 35                                                  # the chop guard asks for a little more proof
    s, items = leg_reversal('CE', 25600, 25660, 25730, 25590, 25620, 110.0, 160.0, {}, None)
    assert s == 20 + 10 + 15 + 15


# ------------------------------------------------------------ hard exits
def test_square_off_at_3_15_closes_even_at_a_loss(lab):
    m, app, ex, c = lab
    run = place(c)
    ce = next(l for l in run['legs'] if l['option_type'] == 'CE')
    m.clock.now = datetime(2026, 11, 23, 9, 45, 5, tzinfo=UTC)          # 15:15 IST
    tick_all(m, SPOTS)
    set_price(m, ce['instrument_token'], ce['entry_price'] * 1.2)
    ex.cycle()
    d = detail(c, run)
    assert d['status'] == 'CLOSED' and d['realized_pnl'] < 0 and all(l['closed_by'] == 'SQUARE_OFF' for l in d['legs'])
    assert not c.get('/api/v1/execution/confirmations').json()['items']


def test_square_off_persists_delayed_quote_basis(lab):
    m, _, ex, c = lab
    run = place(c, 'DYNAMIC_LEG_CUTTING')
    m.clock.now = datetime(2026, 11, 23, 9, 45, 5, tzinfo=UTC)
    tick_all(m, SPOTS)
    for leg in run['legs']:
        m.quotes[leg['instrument_token']]['exchange_ts'] = (m.clock() - timedelta(seconds=30)).isoformat()
        assert m.quote_status(m.quotes[leg['instrument_token']]) == 'DELAYED'
    ex.cycle()
    closed = detail(c, run)
    assert closed['status'] == 'CLOSED'
    assert all(leg['closed_by'] == 'SQUARE_OFF' and leg['exit_basis'] == 'ASK_DELAYED' for leg in closed['legs'])


def test_legacy_exit_basis_migration_preserves_existing_values():
    engine = sa.create_engine('sqlite://')
    migration = import_module('backend.migrations.versions.0013_exit_basis')
    with engine.begin() as connection:
        connection.exec_driver_sql('CREATE TABLE strategy_legs (exit_basis VARCHAR(4))')
        connection.exec_driver_sql("INSERT INTO strategy_legs VALUES ('ASK')")
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
        assert sa.inspect(connection).get_columns('strategy_legs')[0]['type'].length == 16
        assert connection.exec_driver_sql('SELECT exit_basis FROM strategy_legs').scalar_one() == 'ASK'
    engine.dispose()


def test_square_off_retries_without_the_market_collector(lab):
    m, _, ex, client = lab
    run = place(client, 'DYNAMIC_LEG_CUTTING')
    m.clock.now = datetime(2026, 11, 23, 9, 44, 59, tzinfo=UTC)
    ex.square_off_cycle(m.clock())
    assert ex.run(run['id'])['status'] == 'OPEN'
    m.clock.now += timedelta(seconds=1)
    ex.square_off_cycle(m.clock())
    assert any(event.get('code') == 'EXIT_FAILED_SQUARE_OFF' for event in ex.events_for(run['id']))
    assert client.get('/api/v1/desk/status').json()['square_off_pending'] == 1
    m.clock.now += timedelta(seconds=15)
    tick_all(m, SPOTS)
    ex.square_off_cycle(m.clock())
    assert ex.run(run['id'])['status'] == 'CLOSED'
    assert client.get('/api/v1/desk/status').json()['square_off_pending'] == 0


def test_square_off_catches_previous_session_carry_at_next_open(lab):
    m, _, ex, client = lab
    run = place(client)
    m.clock.now += timedelta(days=1)
    ex.square_off_cycle(m.clock())  # November 24 is an exchange holiday.
    assert ex.run(run['id'])['status'] == 'OPEN'
    m.clock.now += timedelta(days=1)
    tick_all(m, SPOTS)
    ex.square_off_cycle(m.clock())
    assert ex.run(run['id'])['status'] == 'CLOSED'
    assert all(leg['closed_by'] == 'SQUARE_OFF' for leg in ex.run(run['id'])['legs'])


def test_no_new_risk_after_2_45(lab):
    m, app, ex, c = lab
    run = place(c, 'DYNAMIC_LEG_CUTTING')
    m.clock.now = datetime(2026, 11, 23, 9, 16, tzinfo=UTC)             # 14:46 IST
    tick_all(m, SPOTS)
    r = c.post('/api/v1/strategy-lab/execute', json=dict(strategy='PLAIN_STRADDLE', index='NIFTY', expiry=EXPIRY))
    assert r.status_code == 409 and r.json()['error']['code'] == 'ENTRY_CUTOFF'
    r = c.post(f"/api/v1/execution/runs/{run['id']}/apply", json=dict(items=[dict(action='BUY', option_type='CE', strike=25800, lots=2)]))
    assert r.json()['error']['code'] == 'RISK_CUTOFF'
    r = c.post(f"/api/v1/execution/runs/{run['id']}/close")
    assert r.status_code == 200                                         # closing is always allowed


def test_max_loss_closes_on_its_own_in_manual_mode(lab):
    m, app, ex, c = lab
    run = place(c, max_loss=50)
    step(m, ex)
    ex.cycle()
    d = detail(c, run)
    assert d['status'] == 'CLOSED' and all(l['closed_by'] == 'STOP_LOSS' for l in d['legs'])


# ------------------------------------------------------------ soft exits and the popup
def test_soft_exit_at_a_loss_waits_for_confirmation(lab):
    m, app, ex, c = lab
    run = place(c)
    step(m, ex, spots={'NIFTY': 25611.7 + 700, 'BANKNIFTY': 63425.9})   # far past the upper breakeven
    ex.cycle()
    d = detail(c, run)
    assert d['status'] == 'OPEN'
    items = c.get('/api/v1/execution/confirmations').json()['items']
    assert len(items) == 1 and items[0]['confirm_loss'] and items[0]['code'] == 'TRIGGER' and 'breakeven' in items[0]['reason']
    # Hold: not asked again for the same reason while the loss stays similar
    c.post(f"/api/v1/execution/runs/{run['id']}/actions/{items[0]['id']}/reject")
    step(m, ex, seconds=5, spots={'NIFTY': 25611.7 + 700, 'BANKNIFTY': 63425.9})
    ex.cycle()
    assert not c.get('/api/v1/execution/confirmations').json()['items']
    # After the re-ask window it asks again; Confirm closes the position
    step(m, ex, seconds=SETTINGS['hold_reask_seconds'] + 5, spots={'NIFTY': 25611.7 + 700, 'BANKNIFTY': 63425.9})
    ex.cycle()
    items = c.get('/api/v1/execution/confirmations').json()['items']
    assert len(items) == 1
    d = c.post(f"/api/v1/execution/runs/{run['id']}/actions/{items[0]['id']}/confirm").json()
    assert d['status'] == 'CLOSED' and d['legs'][0]['closed_by'] == 'EXIT:TRIGGER_CONFIRMED'


def test_profit_is_booked_without_asking(lab):
    m, app, ex, c = lab
    run = place(c)
    legs = run['legs']
    step(m, ex)
    for l in legs:
        set_price(m, l['instrument_token'], round(l['entry_price'] * 0.6, 2))
    ex.cycle()
    d = detail(c, run)
    assert d['status'] == 'CLOSED' and d['realized_pnl'] > 0 and d['legs'][0]['closed_by'].startswith('EXIT:')
    assert any(e['kind'] == 'EXIT' for e in d['events'])


# ------------------------------------------------------------ leg engine
def test_dynamic_ignores_single_leg_premium_spike_below_position_stop(lab):
    m, _, ex, c = lab
    run = place(c, 'DYNAMIC_LEG_CUTTING', max_loss=100000)
    ce = next(l for l in run['legs'] if l['option_type'] == 'CE')
    pe = next(l for l in run['legs'] if l['option_type'] == 'PE')
    step(m, ex)
    set_price(m, ce['instrument_token'], round(ce['entry_price'] * 1.45, 2), spot=25611.7 + 60)
    set_price(m, pe['instrument_token'], round(pe['entry_price'] * 0.55, 2))
    assert ex.view(ex.run(run['id']))['totals']['net_pnl_rupees'] > -10_000
    ex.cycle()
    current = detail(c, run)
    assert current['status'] == 'OPEN'
    assert current['exit']['stop_loss_rupees'] == 10_000


def test_dynamic_single_leg_close_is_rejected(lab):
    _, _, _, c = lab
    run = place(c, 'DYNAMIC_LEG_CUTTING')
    r = c.post(f"/api/v1/execution/runs/{run['id']}/legs/close", json=dict(leg_ids=[run['legs'][0]['id']]))
    assert r.status_code == 409
    assert r.json()['error']['code'] == 'DLC_UNPAIRED_SHORT'
    assert all(l['status'] == 'OPEN' for l in detail(c, run)['legs'])


def test_dynamic_cut_waits_for_both_quotes_and_retries_after_entry_cutoff(lab):
    m, _, ex, c = lab
    run = place(c, 'DYNAMIC_LEG_CUTTING', adjust_mode='AUTO', max_loss=100000)
    ce, pe = sorted(run['legs'], key=lambda l: l['option_type'])
    m.clock.now = datetime(2026, 11, 23, 9, 16, tzinfo=UTC)  # 14:46 IST
    tick_all(m, SPOTS, skip={pe['instrument_token']})
    ex.leg_states(run, ex.xs(run))
    with pytest.raises(ExecutionError, match='QUOTE_NOT_LIVE'):
        ex.cut(run, 'CE', ce, m.clock(), 'LEG_THREAT', 'test', mode='AUTO')
    pending = ex.run(run['id'])
    assert all(l['status'] == 'OPEN' for l in pending['legs'])
    assert pending['config']['dlc_flatten_source'] == 'LEG:LEG_THREAT'
    m.clock.now += timedelta(seconds=15)
    tick_all(m, SPOTS)
    ex.cycle()
    assert detail(c, run)['status'] == 'CLOSED'


def test_dynamic_retries_remaining_quantity_after_partial_broker_exit(lab, monkeypatch):
    m, _, ex, c = lab
    run = place(c, 'DYNAMIC_LEG_CUTTING', adjust_mode='AUTO', max_loss=100000)
    with ex.db.begin() as con:
        con.execute(runs.update().where(runs.c.id == run['id']).values(mode='LIVE'))
    requests = []

    def fill(run_id, source, index, orders, closes):
        requests.append([o['quantity'] for o in orders])
        return [(o, dict(status='PARTIAL' if len(requests) == 1 and i == 1 else 'COMPLETE',
                         filled_quantity=o['quantity'] // 2 if len(requests) == 1 and i == 1 else o['quantity'],
                         average_price=o['price'], message=None)) for i, o in enumerate(orders)]

    monkeypatch.setattr(ex, '_live', fill)
    ex.hard_close(ex.run(run['id']), 'LEG:LEG_THREAT', m.clock(), 'test')
    assert ex.run(run['id'])['status'] == 'OPEN'
    ex.fast(ex.run(run['id']), m.clock())
    assert requests == [[130, 130]]
    m.clock.now += timedelta(seconds=15)
    tick_all(m, SPOTS)
    ex.fast(ex.run(run['id']), m.clock())
    assert ex.run(run['id'])['status'] == 'CLOSED'
    assert requests == [[130, 130], [65]]


def test_dynamic_ignores_threat_conditions_in_all_entry_modes(lab):
    m, app, ex, c = lab
    auto = place(c, 'DYNAMIC_LEG_CUTTING', adjust_mode='AUTO', max_loss=100000)
    manual = place(c, 'DYNAMIC_LEG_CUTTING', max_loss=100000)
    up = {'NIFTY': 25611.7 + 120, 'BANKNIFTY': 63425.9}
    step(m, ex, spots=up)
    for r in (auto, manual):
        ce = next(l for l in r['legs'] if l['option_type'] == 'CE')
        set_price(m, ce['instrument_token'], round(ce['entry_price'] * 1.25, 2))
    ex.cycle()
    step(m, ex, seconds=3, spots=up)
    for r in (auto, manual):
        ce = next(l for l in r['legs'] if l['option_type'] == 'CE')
        set_price(m, ce['instrument_token'], round(ce['entry_price'] * 1.25, 2))
    ex.cycle()
    for run in (auto, manual):
        current = detail(c, run)
        assert current['status'] == 'OPEN' and not current['suggestions']
        assert not any(event['kind'] in ('LEG_CUT', 'ACTION') for event in current['events'])


def test_dynamic_profit_trail_arms_and_persists_until_strictly_below_floor(lab):
    m, _, ex, c = lab
    run = place(c, 'DYNAMIC_LEG_CUTTING')
    actual = ex.run(run['id'])
    ex.dlc_profit_trail(actual, m.clock(), 1499, 100)
    assert detail(c, run)['exit']['floor'] is None
    ex.dlc_profit_trail(actual, m.clock(), 2000, 100)
    ex.xstate.pop(run['id'])
    actual = ex.run(run['id'])
    assert actual['config']['exit']['dlc_trail'] == dict(peak=2000, floor=1200)
    ex.dlc_profit_trail(actual, m.clock(), 1200, 100)
    assert ex.run(run['id'])['status'] == 'OPEN'
    ex.dlc_profit_trail(actual, m.clock(), 1199.99, 100)
    closed = detail(c, run)
    assert closed['status'] == 'CLOSED'
    assert all(leg['closed_by'] == 'EXIT:TRAIL' for leg in closed['legs'])


def test_dynamic_displays_both_cut_signals_and_protected_reentry_without_orders(lab, monkeypatch):
    m, _, ex, c = lab
    run = place(c, 'DYNAMIC_LEG_CUTTING')
    monkeypatch.setattr('backend.exit_supervisor.leg_threat', lambda *args: (55, []))
    monkeypatch.setattr('backend.exit_supervisor.leg_reversal', lambda *args: (65, []))
    for _ in range(2):
        step(m, ex)
        ex.cycle()
    active = detail(c, run)
    assert {side: leg['reads'] for side, leg in active['exit']['legs'].items()} == {'CE': 2, 'PE': 2}
    assert active['status'] == 'OPEN' and active['totals']['open_legs'] == 2
    pe = next(leg for leg in active['legs'] if leg['option_type'] == 'PE')
    hedge = dict(action='BUY', option_type='CE', strike=25800, lots=2)
    assert c.post(f"/api/v1/execution/runs/{run['id']}/apply", json=dict(items=[hedge])).status_code == 200
    assert c.post(f"/api/v1/execution/runs/{run['id']}/legs/close", json=dict(leg_ids=[pe['id']])).status_code == 200
    for _ in range(2):
        step(m, ex)
        ex.cycle()
    watched = detail(c, run)
    missing = watched['exit']['legs']['PE']
    assert missing['state'] == 'OUT' and missing['reversal'] == 65 and missing['closes'] == 2
    assert missing['reentry_blocked'] is None and len(watched['legs']) == 3
    assert watched['status'] == 'OPEN' and not watched['suggestions']


# ------------------------------------------------------------ iron condor strikes
def test_iron_condor_with_your_own_strikes(lab):
    m, app, ex, c = lab
    q = c.get(f'/api/v1/strategy-lab/condor?index=NIFTY&expiry={EXPIRY}&lots=1&sell_ce=25750&buy_ce=25900&sell_pe=25500&buy_pe=25400').json()
    assert q['status'] == 'OK' and q['max_loss_side_rupees']['CE'] > q['max_loss_side_rupees']['PE'] and len(q['breakevens']) == 2
    bad = c.get(f'/api/v1/strategy-lab/condor?index=NIFTY&expiry={EXPIRY}&sell_ce=25800&buy_ce=25700&sell_pe=25500&buy_pe=25400').json()
    assert bad['status'] == 'CONDOR_CALL_WING_NOT_ABOVE_SHORT'
    run = place(c, 'IRON_CONDOR', sell_ce=25750, buy_ce=25900, sell_pe=25500, buy_pe=25400)
    got = sorted((l['side'], l['option_type'], l['strike']) for l in run['legs'])
    assert got == [('BUY', 'CE', 25900.0), ('BUY', 'PE', 25400.0), ('SELL', 'CE', 25750.0), ('SELL', 'PE', 25500.0)]


def test_partial_close_of_a_leg(lab):
    m, app, ex, c = lab
    run = place(c)
    leg = run['legs'][0]
    d = c.post(f"/api/v1/execution/runs/{run['id']}/apply", json=dict(items=[dict(close_leg_id=leg['id'], lots=1)])).json()
    same = [l for l in d['legs'] if l['tradingsymbol'] == leg['tradingsymbol']]
    assert sorted((l['status'], l['lots']) for l in same) == [('CLOSED', 1), ('OPEN', 1)]
