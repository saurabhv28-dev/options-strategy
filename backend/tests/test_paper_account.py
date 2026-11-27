"""M8 Zerodha charges, the paper account (virtual funds, Kite margin) and separate Paper / Real journals.
All quotes and broker answers are TEST_FIXTURE / SIMULATED."""
from datetime import timedelta
import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from backend.charges import order_charges, basket_charges
from backend.db import migrate
from backend.live_broker import LiveBroker
from backend.main import create_app
from backend.tests.test_foundation import db
from backend.tests.test_live import FakeKite, Clock, ENV, REGISTERED, go_live
from backend.tests.test_premiums import make_market, tick_all

EXPIRY = '2026-12-01'


def test_zerodha_option_charges_match_the_published_schedule():
    sell = order_charges('SELL', 100, 65)          # turnover 6,500
    assert sell['brokerage'] == 20 and sell['stt'] == pytest.approx(6.5) and sell['stamp'] == 0
    assert sell['exchange'] == pytest.approx(6500 * 0.0003503, abs=0.01) and sell['sebi'] == pytest.approx(0.01, abs=0.01)
    assert sell['gst'] == pytest.approx(0.18 * (20 + 6500 * 0.0003503 + 6500 * 1e-6), abs=0.01)
    buy = order_charges('BUY', 100, 65)
    assert buy['stt'] == 0 and buy['stamp'] == pytest.approx(0.2, abs=0.01)
    assert order_charges('SELL', 100, 1950, orders=2)['brokerage'] == 40   # two freeze-quantity slices, two orders
    assert basket_charges([dict(side='SELL', price=None, quantity=65)]) is None


@pytest.fixture
def lab(db):
    m = make_market()
    kite = FakeKite()
    kite.cash = 400000.0
    m.adapter = kite
    app = create_app(db, m)
    app.state.guard = lambda request: None
    ex = app.state.execution
    clock = Clock()
    ex.broker = LiveBroker(m, dict(ENV), ip_probe=lambda: REGISTERED, sleep=clock.sleep, monotonic=clock)
    return m, kite, ex, TestClient(app)


def execute(c, strategy='IRON_CONDOR', lots=1):
    return c.post('/api/v1/strategy-lab/execute', json=dict(strategy=strategy, index='NIFTY', expiry=EXPIRY, lots=lots))


def test_paper_account_starts_at_ten_lakh_and_blocks_kite_margin(lab):
    m, kite, ex, c = lab
    a = c.get('/api/v1/paper/account').json()
    assert a['capital_rupees'] == 1000000 and a['available_rupees'] == 1000000 and a['margin_blocked_rupees'] == 0
    kite.required = 950000.0                      # +10% buffer exceeds the paper funds
    r = execute(c)
    assert r.status_code == 409 and r.json()['error']['code'] == 'INSUFFICIENT_MARGIN' and r.json()['error']['detail']['book'] == 'PAPER'
    kite.required = 150000.0
    ex.broker._margins.clear()
    run = execute(c).json()
    assert run['mode'] == 'PAPER' and run['config']['margin_blocked'] == 150000 and not kite.placed
    assert all(call for call in kite.margin_calls)   # the same Kite margin call a real order makes
    assert all(l['entry_charges'] > 0 for l in run['legs'])
    assert run['totals']['charges_paid_rupees'] == pytest.approx(sum(l['entry_charges'] for l in run['legs']), abs=0.01)
    assert run['totals']['net_pnl_rupees'] < run['totals']['pnl_rupees']
    a = c.get('/api/v1/paper/account').json()
    assert a['margin_blocked_rupees'] == 150000 and a['available_rupees'] < 1000000 - 150000
    # Closing releases the margin and books the result net of entry and exit charges.
    d = c.post(f"/api/v1/execution/runs/{run['id']}/close").json()
    assert d['status'] == 'CLOSED' and all(l['exit_charges'] > 0 for l in d['legs'])
    assert d['net_pnl'] == pytest.approx(d['realized_pnl'] - d['charges_rupees'], abs=0.01) and d['config']['margin_blocked'] == 0
    a = c.get('/api/v1/paper/account').json()
    assert a['margin_blocked_rupees'] == 0 and a['equity_rupees'] == pytest.approx(1000000 + d['net_pnl'], abs=0.01)
    j = c.get('/api/v1/journal?book=PAPER').json()
    assert j['totals']['closed'] == 1 and j['runs'][0]['net_rupees'] == d['net_pnl'] and j['runs'][0]['charges_complete']
    assert j['by_strategy']['IRON_CONDOR']['charges_rupees'] == d['charges_rupees']


def test_paper_adjustment_needs_margin_but_exits_never_do(lab):
    m, kite, ex, c = lab
    run = execute(c, 'PLAIN_STRADDLE').json()
    kite.required = 2000000.0
    sell = dict(action='SELL', option_type='CE', strike=25800.0, lots=1)
    r = c.post(f"/api/v1/execution/runs/{run['id']}/apply", json=dict(items=[sell]))
    assert r.status_code == 409 and r.json()['error']['code'] == 'INSUFFICIENT_MARGIN'
    leg = run['legs'][0]['id']
    d = c.post(f"/api/v1/execution/runs/{run['id']}/legs/close", json=dict(leg_ids=[leg])).json()
    assert d['status'] == 'OPEN' and next(l for l in d['legs'] if l['id'] == leg)['status'] == 'CLOSED'


def test_paper_and_real_books_are_separate(lab):
    m, kite, ex, c = lab
    paper = execute(c).json()
    go_live(c)
    assert c.get('/api/v1/execution/runs').json()['runs'] == []       # the Real book is empty
    real = execute(c).json()
    assert real['mode'] == 'LIVE' and all(l['entry_charges'] > 0 for l in real['legs'])
    assert [r['id'] for r in c.get('/api/v1/execution/runs').json()['runs']] == [real['id']]
    assert [r['id'] for r in c.get('/api/v1/execution/runs?book=PAPER').json()['runs']] == [paper['id']]
    assert c.get('/api/v1/execution/summary').json()['open_runs'] == 1
    c.post(f"/api/v1/execution/runs/{real['id']}/close")
    c.put('/api/v1/execution/settings', json=dict(mode='PAPER'))
    assert c.get('/api/v1/journal?book=LIVE').json()['totals']['closed'] == 1
    assert c.get('/api/v1/journal?book=PAPER').json()['totals'] == dict(closed=0, wins=0, open=1, gross_rupees=0, charges_rupees=0, net_rupees=0, win_rate_pct=None)


def test_reset_starts_a_new_paper_journal_and_needs_flat_book(lab):
    m, kite, ex, c = lab
    run = execute(c).json()
    assert c.post('/api/v1/paper/account/reset', json=dict(confirm='RESET')).json()['error']['code'] == 'PAPER_RUNS_OPEN'
    c.post(f"/api/v1/execution/runs/{run['id']}/close")
    assert c.post('/api/v1/paper/account/reset', json=dict(confirm='yes')).status_code == 422
    m.clock.now += timedelta(seconds=1)
    a = c.post('/api/v1/paper/account/reset', json=dict(confirm='RESET', capital=500000)).json()
    assert a['capital_rupees'] == 500000 and a['equity_rupees'] == 500000 and len(a['accounts']) == 2
    assert c.get('/api/v1/journal?book=PAPER').json()['totals']['closed'] == 0
    old = a['accounts'][1]['id']
    assert c.get('/api/v1/journal?book=PAPER&account_id=' + old).json()['totals']['closed'] == 1


def test_risk_limits_are_saved(lab, db):
    m, kite, ex, c = lab
    s = c.put('/api/v1/execution/settings', json=dict(daily_loss_limit=7500, max_open_runs=3, margin_buffer_pct=15)).json()
    assert s['limits'] == dict(daily_loss_limit=7500, max_open_runs=3, margin_buffer_pct=15) and s['mode'] == 'PAPER'
    fresh = create_app(db, make_market()).state.execution
    assert fresh.limits() == dict(daily_loss_limit=7500, max_open_runs=3, margin_buffer_pct=15)


def test_sign_in_checks(lab):
    m, kite, ex, c = lab
    s = c.get('/api/v1/session/checks').json()
    by = {k['key']: k for k in s['checks']}
    assert s['paper_ready'] and s['real_ready'] and by['STATIC_IP']['ok'] and by['FUNDS']['ok']
    assert s['paper_account']['capital_rupees'] == 1000000 and s['confirm_text'] == 'REAL'
    m.authenticated = False
    s = c.get('/api/v1/session/checks').json()
    assert not s['paper_ready'] and {k['key'] for k in s['checks'] if not k['ok']} >= {'KITE_SESSION', 'LIVE_FEED', 'FUNDS'}
    assert 'token' not in str(s).lower()


def test_migration_adds_charge_columns_to_an_existing_database(tmp_path):
    bind = sa.create_engine('sqlite:///' + (tmp_path / 'old.sqlite').as_posix())
    migrate(bind, '0007_feed_recorder')
    with bind.begin() as con:   # what a pre-M8 database looks like
        con.exec_driver_sql('ALTER TABLE strategy_legs DROP COLUMN entry_charges')
        con.exec_driver_sql('ALTER TABLE strategy_legs DROP COLUMN exit_charges')
    migrate(bind)
    cols = {c['name'] for c in sa.inspect(bind).get_columns('strategy_legs')}
    assert {'entry_charges', 'exit_charges'} <= cols and sa.inspect(bind).has_table('paper_accounts')
    bind.dispose()
