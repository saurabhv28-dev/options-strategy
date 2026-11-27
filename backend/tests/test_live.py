"""M6.1 Paper/Real switch and real (Kite) execution against a simulated broker. No real order API is ever called."""
import pytest
from fastapi.testclient import TestClient
from backend.live_broker import LiveBroker, round_tick, classify
from backend.main import create_app
from backend.tests.test_foundation import db
from backend.tests.test_premiums import make_market, tick_all

EXPIRY = '2026-12-01'
REGISTERED = '203.0.113.7'
ENV = {'KITE_LIVE_ORDERS_ENABLED': 'true', 'KITE_STATIC_IP': REGISTERED}


class FakeKite:
    """TEST_FIXTURE broker: funds, basket margin, LIMIT orders with scripted fills, positions."""
    def __init__(self):
        self.cash, self.required, self.placed, self.cancelled, self.margin_calls = 500000.0, 150000.0, [], [], []
        self.fill = {}          # tradingsymbol -> 'NONE' | 'HALF' (default: full fill at the limit minus/plus a tick)
        self.reject = None      # exception text raised by place
        self.orders, self.net = {}, []

    def quote(self, keys): return {}
    def clear(self): pass

    def margins(self, segment):
        return {'net': self.cash, 'available': {'cash': self.cash, 'live_balance': self.cash, 'collateral': 0}, 'utilised': {'debits': 0, 'span': 0, 'exposure': 0}}

    def basket_margins(self, orders, consider_positions=True):
        self.margin_calls.append(orders)
        return {'initial': {'total': self.required * 1.6}, 'final': {'total': self.required}}

    def place(self, tradingsymbol, side, quantity, price, product, tag):
        if self.reject:
            raise Exception(self.reject)
        oid = str(250000 + len(self.placed))
        self.placed.append(dict(id=oid, tradingsymbol=tradingsymbol, side=side, quantity=quantity, price=price, product=product, tag=tag))
        how = self.fill.get(tradingsymbol)
        filled = 0 if how == 'NONE' else (quantity // 2 // 65 * 65 if how == 'HALF' else quantity)
        avg = round(price - 0.05, 2) if side == 'BUY' else round(price + 0.05, 2)
        self.orders[oid] = dict(status='COMPLETE' if filled == quantity else 'OPEN', filled_quantity=filled, average_price=avg if filled else 0)
        return oid

    def history(self, oid):
        return [dict(self.orders[oid])]

    def cancel(self, oid):
        self.cancelled.append(oid)
        self.orders[oid]['status'] = 'CANCELLED'

    def positions(self):
        return {'net': self.net}


class Clock:
    def __init__(self): self.t = 0.0
    def sleep(self, s): self.t += s
    def __call__(self): return self.t


@pytest.fixture
def live(db):
    m = make_market()
    kite = FakeKite()
    m.adapter = kite
    app = create_app(db, m)
    app.state.guard = lambda request: None
    ex = app.state.execution
    clock = Clock()
    ip = {'now': REGISTERED}
    ex.broker = LiveBroker(m, dict(ENV), ip_probe=lambda: ip['now'], sleep=clock.sleep, monotonic=clock)
    return m, kite, ex, ip, TestClient(app)


def go_live(c):
    return c.put('/api/v1/execution/settings', json=dict(mode='LIVE', confirm='REAL'))


def test_default_is_paper_and_real_needs_switch_ip_funds_and_confirmation(live, db):
    m, kite, ex, ip, c = live
    s = c.get('/api/v1/execution/settings').json()
    assert s['mode'] == 'PAPER' and s['default_mode'] == 'PAPER' and s['can_switch_to_live'] is True
    assert {k['key']: k['ok'] for k in s['checks']} == {'SERVER_SWITCH': True, 'KITE_LOGIN': True, 'STATIC_IP': True, 'FUNDS': True}
    assert s['funds']['available_rupees'] == 500000 and s['static_ip']['status'] == 'MATCH'
    assert c.put('/api/v1/execution/settings', json=dict(mode='LIVE')).json()['error']['code'] == 'CONFIRMATION_REQUIRED'
    ip['now'] = '198.51.100.9'
    r = c.put('/api/v1/execution/settings', json=dict(mode='LIVE', confirm='REAL'))
    assert r.status_code == 409 and r.json()['error']['detail']['failed'][0]['key'] == 'STATIC_IP'
    assert 'Kite will reject orders' in r.json()['error']['detail']['failed'][0]['detail']
    ip['now'] = REGISTERED
    kite.cash = 0
    ex.broker._funds = None
    assert go_live(c).json()['error']['detail']['failed'][0]['key'] == 'FUNDS'
    kite.cash = 500000.0
    ex.broker._funds = None
    off = LiveBroker(m, {'KITE_STATIC_IP': REGISTERED}, ip_probe=lambda: REGISTERED)
    ex.broker, on = off, ex.broker
    assert go_live(c).json()['error']['detail']['failed'][0]['key'] == 'SERVER_SWITCH'
    ex.broker = on
    body = go_live(c).json()
    assert body['mode'] == 'LIVE' and body['history'][0]['mode'] == 'LIVE' and body['history'][0]['ip'] == REGISTERED
    st = c.get('/api/v1/system/status').json()
    assert st['execution_enabled'] is True and st['mode'] == 'LIVE_EXECUTION'
    assert c.put('/api/v1/execution/settings', json=dict(mode='PAPER')).json()['mode'] == 'PAPER'
    assert not kite.placed


def test_paper_mode_never_calls_the_broker(live):
    m, kite, ex, ip, c = live
    run = c.post('/api/v1/strategy-lab/execute', json=dict(strategy='PLAIN_STRADDLE', index='NIFTY', expiry=EXPIRY)).json()
    assert run['mode'] == 'PAPER' and not kite.placed
    c.post(f"/api/v1/execution/runs/{run['id']}/close")
    assert not kite.placed


def test_real_entry_checks_margin_then_places_buys_first_and_records_kite_fills(live):
    m, kite, ex, ip, c = live
    go_live(c)
    kite.required = 480000.0   # +10% buffer exceeds 500000 available
    r = c.post('/api/v1/strategy-lab/execute', json=dict(strategy='IRON_CONDOR', index='NIFTY', expiry=EXPIRY))
    assert r.status_code == 409 and r.json()['error']['code'] == 'INSUFFICIENT_MARGIN' and not kite.placed
    assert r.json()['error']['detail']['shortfall_rupees'] == pytest.approx(480000 * 1.1 - 500000)
    kite.required = 150000.0
    ex.broker._margins.clear()
    run = c.post('/api/v1/strategy-lab/execute', json=dict(strategy='IRON_CONDOR', index='NIFTY', expiry=EXPIRY)).json()
    assert run['mode'] == 'LIVE' and len(run['legs']) == 4
    assert [p['side'] for p in kite.placed] == ['BUY', 'BUY', 'SELL', 'SELL'] and all(p['product'] == 'NRML' for p in kite.placed)
    assert all(p['tag'].startswith('M6') and len(p['tag']) <= 20 and p['tag'].isalnum() for p in kite.placed)
    sells = [l for l in run['legs'] if l['side'] == 'SELL']
    assert all(l['entry_basis'] == 'KITE' for l in run['legs'])
    q = m.quotes[sells[0]['instrument_token']]
    assert sells[0]['entry_price'] < q['bid']  # limit was through the bid; the fake fills 1 tick better than the limit
    activity = c.get('/api/v1/execution/broker/activity').json()['rows']
    assert len(activity) == 4 and {a['status'] for a in activity} == {'COMPLETE'}
    detail = c.get(f"/api/v1/execution/runs/{run['id']}").json()
    assert len(detail['broker_activity']) == 4


def test_freeze_quantity_slicing_and_partial_entry_is_flagged(live):
    m, kite, ex, ip, c = live
    go_live(c)
    ex.daily_loss_limit = 10_000_000   # 30 lots round-tripped through the buffer would trip the default ₹5,000 limit
    run = c.post('/api/v1/strategy-lab/execute', json=dict(strategy='PLAIN_STRADDLE', index='NIFTY', expiry=EXPIRY, lots=30)).json()
    assert [p['quantity'] for p in kite.placed] == [1755, 195, 1755, 195]   # 1950 > 1800 freeze, sliced on lot multiples
    assert all(l['quantity'] == 1950 for l in run['legs'])
    c.post(f"/api/v1/execution/runs/{run['id']}/close")
    kite.placed.clear()
    pe = next(l for l in run['legs'] if l['option_type'] == 'PE')['tradingsymbol']
    kite.fill[pe] = 'NONE'
    run = c.post('/api/v1/strategy-lab/execute', json=dict(strategy='PLAIN_STRADDLE', index='NIFTY', expiry=EXPIRY)).json()
    assert len(run['legs']) == 1 and kite.cancelled
    events = c.get(f"/api/v1/execution/runs/{run['id']}").json()['events']
    alert = next(e for e in events if e['kind'] == 'ALERT')
    assert alert['code'] == 'LIVE_ENTRY_INCOMPLETE' and next(e for e in events if e['kind'] == 'ENTRY')['status'] == 'INCOMPLETE'


def test_real_run_closes_at_kite_even_after_switching_back_and_keeps_legs_on_rejection(live):
    m, kite, ex, ip, c = live
    go_live(c)
    run = c.post('/api/v1/strategy-lab/execute', json=dict(strategy='PLAIN_STRADDLE', index='NIFTY', expiry=EXPIRY)).json()
    c.put('/api/v1/execution/settings', json=dict(mode='PAPER'))
    kite.placed.clear()
    kite.reject = 'IP 198.51.100.9 is not allowed to place orders for this app'
    r = c.post(f"/api/v1/execution/runs/{run['id']}/close")
    assert r.status_code == 502 and r.json()['error']['code'] == 'LIVE_NOT_FILLED'
    assert 'STATIC_IP_REJECTED' in r.json()['error']['detail']['orders'][0]['message']
    assert all(l['status'] == 'OPEN' for l in c.get(f"/api/v1/execution/runs/{run['id']}").json()['legs'])
    kite.reject = None
    ce = next(l for l in run['legs'] if l['option_type'] == 'CE')
    kite.fill[ce['tradingsymbol']] = 'NONE'
    kite.placed.clear()
    out = c.post(f"/api/v1/execution/runs/{run['id']}/close").json()
    assert [p['side'] for p in kite.placed] == ['BUY', 'BUY']          # an unfilled exit does not stop the other exit
    assert [(l['option_type'], l['status']) for l in out['legs']] == [('CE', 'OPEN'), ('PE', 'CLOSED')] and out['status'] == 'OPEN'
    kite.fill.clear()
    out = c.post(f"/api/v1/execution/runs/{run['id']}/close").json()
    assert out['status'] == 'CLOSED' and all(l['exit_basis'] == 'KITE' for l in out['legs'])


def test_partial_close_splits_the_leg(live):
    m, kite, ex, ip, c = live
    go_live(c)
    run = c.post('/api/v1/strategy-lab/execute', json=dict(strategy='PLAIN_STRADDLE', index='NIFTY', expiry=EXPIRY, lots=4)).json()
    ce = next(l for l in run['legs'] if l['option_type'] == 'CE')
    kite.fill[ce['tradingsymbol']] = 'HALF'
    out = c.post(f"/api/v1/execution/runs/{run['id']}/legs/close", json=dict(leg_ids=[ce['id']])).json()
    rows = sorted((l['status'], l['quantity']) for l in out['legs'] if l['option_type'] == 'CE')
    assert rows == [('CLOSED', 130), ('OPEN', 130)]
    assert any(e['kind'] == 'ALERT' and e['code'] == 'LIVE_ADJUSTMENT_INCOMPLETE' for e in out['events'])


def test_full_auto_is_off_for_real_runs_and_reconcile_flags_drift(live):
    m, kite, ex, ip, c = live
    go_live(c)
    r = c.post('/api/v1/strategy-lab/execute', json=dict(strategy='DYNAMIC_LEG_CUTTING', index='NIFTY', expiry=EXPIRY, adjust_mode='AUTO', max_loss=5000))
    assert r.json()['error']['code'] == 'LIVE_FULL_AUTO_DISABLED'
    run = c.post('/api/v1/strategy-lab/execute', json=dict(strategy='DYNAMIC_LEG_CUTTING', index='NIFTY', expiry=EXPIRY, adjust_mode='AUTO_CONFIRM', max_loss=5000)).json()
    assert run['config']['adjust_mode'] == 'AUTO_CONFIRM'
    assert c.put(f"/api/v1/execution/runs/{run['id']}/mode", json=dict(adjust_mode='AUTO')).json()['error']['code'] == 'LIVE_FULL_AUTO_DISABLED'
    ce = next(l for l in run['legs'] if l['option_type'] == 'CE')
    pe = next(l for l in run['legs'] if l['option_type'] == 'PE')
    kite.net = [dict(exchange='NFO', tradingsymbol=ce['tradingsymbol'], quantity=-65, product='NRML', average_price=100, last_price=99, pnl=65),
                dict(exchange='NFO', tradingsymbol='OTHER', quantity=50), dict(exchange='NSE', tradingsymbol='INFY', quantity=10)]
    rec = c.get('/api/v1/execution/broker/positions').json()
    assert rec['status'] == 'OK' and rec['mismatches'] == [pe['tradingsymbol']] and rec['in_sync'] is False
    assert {p['tradingsymbol'] for p in rec['positions']} == {ce['tradingsymbol'], 'OTHER', pe['tradingsymbol']}


def test_overview_shows_margin_against_funds(live):
    m, kite, ex, ip, c = live
    body = c.get('/api/v1/strategy-lab/overview?index=NIFTY&lots=2').json()
    mg = body['strategies'][1]['preview']['margin']
    assert mg['status'] == 'OK' and mg['margin']['required_rupees'] == 150000 and mg['sufficient'] is True
    assert mg['margin']['hedge_benefit_rupees'] == pytest.approx(90000)
    assert kite.margin_calls[0][0]['quantity'] == 130 and kite.margin_calls[0][0]['order_type'] == 'LIMIT'
    assert body['execution']['mode'] == 'PAPER' and body['execution']['live_orders'] == 'ENABLED_ON_SERVER'


def test_limit_prices_ticks_and_error_codes():
    b = LiveBroker(None, {'EXEC_LIVE_LIMIT_BUFFER_PCT': '3'}, ip_probe=lambda: None)
    assert b.limit_price('BUY', dict(ask=100.0, bid=99.9, ltp=100), 0.05) == 103.0
    assert b.limit_price('SELL', dict(ask=100.0, bid=99.9, ltp=100), 0.05) == 96.9
    assert b.limit_price('SELL', dict(bid=0.1, ltp=0.1), 0.05) == 0.05   # floor at one tick
    assert b.limit_price('BUY', dict(ask=1.0, ltp=1), 0.05) == 1.1      # at least two ticks of room
    assert round_tick(10.01, 0.05, True) == 10.05 and round_tick(10.04, 0.05, False) == 10.0
    assert b.slices('BANKNIFTY', 1000, 30) == [900, 100] and b.slices('NIFTY', 130, 65) == [130]
    assert classify(Exception('IP 1.2.3.4 is not allowed to place orders for this app')).code == 'STATIC_IP_REJECTED'
    assert b.ip_status()['status'] == 'NOT_CONFIGURED' and b.enabled is False and b.product == 'NRML'
