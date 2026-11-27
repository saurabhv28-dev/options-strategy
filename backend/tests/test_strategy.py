"""M6 Strategy Lab and paper execution. All quotes are TEST_FIXTURE / SIMULATED, never market data."""
import math
from datetime import datetime, timedelta, timezone
import pytest
from fastapi.testclient import TestClient
from backend.indicators import rsi, ema_series, macd, bollinger, adx, vwap, resample, summarize
from backend.strategy_engine import score_strategy, leg_plan, preview, suggestions, auto_pick, fill_price, DEFAULTS
from backend.execution_service import ExecutionService, ExecutionError
from backend.main import create_app
from backend.tests.test_foundation import db
from backend.tests.test_premiums import make_market, tick_all, master

UTC = timezone.utc
EXPIRY = '2026-12-01'


# ------------------------------------------------------------ indicators
def candles(closes, spread=5.0, volume=0):
    t0 = datetime(2026, 11, 23, 3, 45, tzinfo=UTC)
    return [dict(time=t0 + timedelta(minutes=5 * i), open=c, high=c + spread, low=c - spread, close=c, volume=volume) for i, c in enumerate(closes)]


def test_indicator_math_against_hand_values():
    up = [100 + i for i in range(30)]
    assert rsi(up) == 100.0 and rsi([100] * 30) == 50.0 and rsi(up[:10]) is None
    alt = [100 + (1 if i % 2 else -1) for i in range(40)]
    assert rsi(alt) == pytest.approx(50, abs=5)
    assert ema_series([1, 2, 3, 4], 2) == [1.5, 2.5, 3.5]
    assert macd(up[:20]) is None and macd([100 + i for i in range(40)])['macd'] > 0
    b = bollinger([10] * 19 + [12])
    assert b['middle'] == pytest.approx(10.1) and b['upper'] > 12 > b['lower'] or b['percent_b'] > 0.5
    flat = adx(candles([100] * 40))
    assert flat['adx'] == pytest.approx(0)
    trend = adx(candles([100 + 3 * i for i in range(40)]))
    assert trend['adx'] > 25 and trend['plus_di'] > trend['minus_di']
    assert vwap(candles([100, 110], volume=0)) is None
    assert vwap([dict(high=11, low=9, close=10, volume=1), dict(high=21, low=19, close=20, volume=3)]) == pytest.approx(17.5)


def test_resample_and_summary_labels():
    t0 = datetime(2026, 11, 23, 3, 46, tzinfo=UTC)
    bars = resample([(t0 + timedelta(minutes=i), 100 + i) for i in range(12)], 5)
    assert [b['open'] for b in bars] == [100, 104, 109] and bars[0]['close'] == 103 and bars[1]['high'] == 108
    items = {i['key']: i for i in summarize(candles([100 - 0.01 * i * i for i in range(60)]), vwap_value=95, vix=14.8, pcr=1.3)}
    assert items['rsi']['signal'] == 'OVERSOLD' and items['ema20']['signal'] == 'BELOW' and items['macd']['tone'] == 'bearish'
    assert items['vix']['signal'] == 'NORMAL' and items['pcr']['signal'] == 'PUT HEAVY' and items['vwap']['signal'] == 'BELOW'
    empty = {i['key']: i for i in summarize([])}
    assert all(i['status'] == 'UNAVAILABLE' for k, i in empty.items())


# ------------------------------------------------------------ scoring
CTX = dict(vix=14.8, intraday=dict(direction='SIDEWAYS', conviction='LOW', volatility_trend='STABLE'),
           premium_rank=dict(percentile_rank=62, window='1Y'), dte=3, stats={})


def test_scores_drop_missing_factors_and_withhold_when_thin():
    s = score_strategy('PLAIN_STRADDLE', CTX)
    assert s['status'] == 'SCORED' and s['missing'] == ['history'] and s['weight_used'] == 85
    assert s['score'] == round(100 * (20 * .8 + 25 * .9 + 20 * .7 + 20 * .5) / 85)
    thin = score_strategy('PLAIN_STRADDLE', dict(dte=3))
    assert thin['score'] is None and thin['status'] == 'INSUFFICIENT_EVIDENCE'
    assert 'not a probability' in s['note']


def test_directional_regime_and_patterns_favour_defined_or_managed_risk():
    ctx = dict(CTX, intraday=dict(direction='BEARISH', conviction='HIGH', volatility_trend='EXPANDING'),
               patterns=[dict(pattern='SUDDEN_MOVE', urgency='CRITICAL')], dte=1)
    s = {k: score_strategy(k, ctx)['score'] for k in ('PLAIN_STRADDLE', 'IRON_CONDOR', 'DYNAMIC_LEG_CUTTING')}
    assert s['PLAIN_STRADDLE'] < s['IRON_CONDOR'] and s['PLAIN_STRADDLE'] < s['DYNAMIC_LEG_CUTTING']
    history = score_strategy('IRON_CONDOR', dict(CTX, stats={'IRON_CONDOR': dict(closed=8, wins=6)}))
    assert next(f for f in history['factors'] if f['key'] == 'history')['score'] == 7.5


def test_leg_plans_preview_and_paper_fill_basis():
    strikes = [float(s) for s in range(25000, 26201, 50)]
    assert leg_plan('PLAIN_STRADDLE', 25600.0, strikes, DEFAULTS['NIFTY']) == [('SELL', 'CE', 25600.0), ('SELL', 'PE', 25600.0)]
    condor = leg_plan('IRON_CONDOR', 25600.0, strikes, DEFAULTS['NIFTY'])
    assert condor == [('SELL', 'CE', 25750.0), ('SELL', 'PE', 25450.0), ('BUY', 'CE', 25900.0), ('BUY', 'PE', 25300.0)]
    legs = [dict(action=a, option_type=k, strike=s, price=p) for (a, k, s), p in zip(condor, [60, 55, 20, 18])]
    p = preview('IRON_CONDOR', legs, 65, 2)
    assert p['credit_points'] == 77 and p['credit_rupees'] == 77 * 130 and p['max_loss_rupees'] == (150 - 77) * 130
    assert p['breakevens'] == [25450 - 77, 25750 + 77]
    assert preview('PLAIN_STRADDLE', legs[:2], 65, 1)['max_loss_basis'] == 'Unlimited'
    assert fill_price('SELL', dict(ltp=10, bid=9.95, ask=10.05)) == (9.95, 'BID') and fill_price('BUY', dict(ltp=10)) == (10, 'LTP')


def test_suggestions_map_patterns_to_concrete_legs():
    legs = [dict(id='ce', option_type='CE', side='SELL', strike=25600.0, lots=1, status='OPEN'),
            dict(id='pe', option_type='PE', side='SELL', strike=25600.0, lots=1, status='OPEN')]
    strikes = [float(s) for s in range(25000, 26201, 50)]
    adj = dict(description='d', risk='r')
    drift = [dict(pattern='GRADUAL_DRIFT', urgency='HIGH', confidence=0.9, signals=dict(losing_leg='PE'), adjustment=adj)]
    out = suggestions(drift, legs, 25450.0, 25440.0, strikes, DEFAULTS['NIFTY'], 1)
    assert out[0]['source'] == 'GRADUAL_DRIFT'
    assert out[0]['items'] == [dict(close_leg_id='pe', action='BUY', option_type='PE', strike=25600.0, lots=1), dict(action='SELL', option_type='PE', strike=25450.0, lots=1)]
    assert [s['source'] for s in out] == ['GRADUAL_DRIFT', 'ADD_WINGS', 'CLOSE_ALL']
    trap = suggestions([dict(pattern='THETA_DECAY_TRAP', urgency='HIGH', signals={}, adjustment=adj)], legs, 25900.0, 25910.0, strikes, DEFAULTS['NIFTY'], 1)
    assert trap[0]['items'][0]['close_leg_id'] == 'ce'
    assert auto_pick(drift, {'GRADUAL_DRIFT'}, {}, 100.0)['pattern'] == 'GRADUAL_DRIFT'
    assert auto_pick(drift, {'GRADUAL_DRIFT'}, {'GRADUAL_DRIFT': 0.0}, 100.0) is None
    assert auto_pick(drift, {'SUDDEN_MOVE'}, {}, 100.0) is None


# ------------------------------------------------------------ paper execution
@pytest.fixture
def lab(db):
    m = make_market()
    app = create_app(db, m)
    app.state.guard = lambda request: None   # the Kite browser-session guard is covered in test_kite
    return m, app, app.state.execution, TestClient(app)


def test_overview_scores_previews_and_reports_paper_mode(lab):
    m, app, ex, c = lab
    body = c.get('/api/v1/strategy-lab/overview?index=NIFTY').json()
    assert body['expiry'] == EXPIRY and body['execution']['mode'] == 'PAPER' and body['execution']['live_orders'] == 'DISABLED_ON_SERVER'
    keys = [s['key'] for s in body['strategies']]
    assert keys == ['PLAIN_STRADDLE', 'IRON_CONDOR', 'DYNAMIC_LEG_CUTTING']
    straddle = body['strategies'][0]['preview']
    assert straddle['status'] == 'OK' and straddle['atm'] == 25600.0 and straddle['lot_size'] == 65
    assert [l['price_basis'] for l in straddle['legs']] == ['BID', 'BID']
    assert body['market']['vix']['data_status'] == 'NOT_LISTED' and body['indicators']['status'] == 'NOT_COMPUTED'
    assert c.get('/api/v1/strategy-lab/overview?expiry=2030-01-01').status_code == 422
    assert c.get('/api/v1/system/status').json()['live_feed'] == 'CONNECTED'


def test_execute_mark_adjust_and_close_in_rupees(lab):
    m, app, ex, c = lab
    r = c.post('/api/v1/strategy-lab/execute', json=dict(strategy='DYNAMIC_LEG_CUTTING', index='NIFTY', expiry=EXPIRY, lots=2, max_loss=5000))
    assert r.status_code == 200, r.text
    run = r.json()
    assert run['status'] == 'OPEN' and run['mode'] == 'PAPER' and len(run['legs']) == 2
    ce = next(l for l in run['legs'] if l['option_type'] == 'CE')
    assert ce['quantity'] == 130 and ce['entry_basis'] == 'BID' and ce['pnl_rupees'] == pytest.approx(-0.05 * 130)
    # Spot falls 60 points: the put loses, the call gains; P&L is per leg and in rupees (inside the 40% fixed leg stop).
    m.clock.now += timedelta(minutes=1)
    tick_all(m, {'NIFTY': 25551.7, 'BANKNIFTY': 63425.9})
    ex.cycle()
    d = c.get('/api/v1/execution/runs/' + run['id']).json()
    pe = next(l for l in d['legs'] if l['option_type'] == 'PE')
    assert pe['pnl_rupees'] < 0 < next(l for l in d['legs'] if l['option_type'] == 'CE')['pnl_rupees']
    assert d['totals']['pnl_rupees'] == pytest.approx(sum(l['pnl_rupees'] for l in d['legs']))
    assert {s['source'] for s in d['suggestions']} >= {'ADD_WINGS', 'CLOSE_ALL'} and d['auto_supported']
    wings = next(s for s in d['suggestions'] if s['source'] == 'ADD_WINGS')
    assert all(i['action'] == 'BUY' and i['quantity'] == 130 for i in wings['items']) and wings['net_cash_rupees'] < 0
    # Execute only the call wing from the suggestion.
    item = {k: wings['items'][0][k] for k in ('action', 'option_type', 'strike', 'lots')}
    d = c.post(f"/api/v1/execution/runs/{run['id']}/apply", json=dict(items=[item], source='SUGGESTION:ADD_WINGS')).json()
    assert len(d['legs']) == 3 and d['totals']['adjustments'] == 1 and d['events'][0]['kind'] == 'ADJUSTMENT'
    # Close one leg, then the rest; realized P&L equals the sum of the closed legs.
    d = c.post(f"/api/v1/execution/runs/{run['id']}/legs/close", json=dict(leg_ids=[pe['id']])).json()
    assert next(l for l in d['legs'] if l['id'] == pe['id'])['status'] == 'CLOSED' and d['status'] == 'OPEN'
    d = c.post(f"/api/v1/execution/runs/{run['id']}/close").json()
    assert d['status'] == 'CLOSED' and d['realized_pnl'] == pytest.approx(sum(l['pnl_rupees'] for l in d['legs']), abs=0.01)
    assert c.get('/api/v1/execution/runs?status=CLOSED').json()['runs'][0]['id'] == run['id']
    assert c.post(f"/api/v1/execution/runs/{run['id']}/close").status_code == 409
    stats = c.get('/api/v1/execution/summary').json()['stats']['DYNAMIC_LEG_CUTTING']
    assert stats['closed'] == 1 and stats['avg_adjustments'] == 1


def test_fills_refuse_stale_quotes_and_respect_limits(lab, monkeypatch):
    m, app, ex, c = lab
    m.clock.now += timedelta(seconds=30)            # every quote is now older than the 10 s freshness limit
    r = c.post('/api/v1/strategy-lab/execute', json=dict(strategy='PLAIN_STRADDLE', index='NIFTY', expiry=EXPIRY))
    assert r.status_code == 409 and r.json()['error']['code'] == 'SPOT_NOT_LIVE'
    tick_all(m, {'NIFTY': 25611.7, 'BANKNIFTY': 63425.9})
    assert c.post('/api/v1/strategy-lab/execute', json=dict(strategy='PLAIN_STRADDLE', index='NIFTY', expiry=EXPIRY, adjust_mode='AUTO')).status_code == 422
    for _ in range(2):
        assert c.post('/api/v1/strategy-lab/execute', json=dict(strategy='IRON_CONDOR', index='NIFTY', expiry=EXPIRY)).status_code == 200
    r = c.post('/api/v1/strategy-lab/execute', json=dict(strategy='PLAIN_STRADDLE', index='NIFTY', expiry=EXPIRY))
    assert r.status_code == 409 and r.json()['error']['code'] == 'MAX_OPEN_RUNS_REACHED'
    m.clock.now = datetime(2026, 11, 23, 12, 0, tzinfo=UTC)   # 17:30 IST
    assert 'MARKET_CLOSED' in c.get('/api/v1/strategy-lab/overview').json()['execution']['blockers']


def test_auto_mode_stop_loss_and_pending_confirmation(lab):
    m, app, ex, c = lab
    run = c.post('/api/v1/strategy-lab/execute', json=dict(strategy='DYNAMIC_LEG_CUTTING', index='NIFTY', expiry=EXPIRY, max_loss=100000,
                                                           adjust_mode='AUTO_CONFIRM')).json()
    # A pending action is created from an M5 pattern and only filled after confirmation.
    pattern = dict(pattern='VOL_EXPANSION', urgency='HIGH', confidence=0.8, signals={}, adjustment=dict(description='d', risk='r'))
    ex.analysis = lambda r: dict(status='OK', patterns=[pattern])
    ex.supervise(run['id'])
    d = c.get('/api/v1/execution/runs/' + run['id']).json()
    action = next(e for e in d['events'] if e['kind'] == 'ACTION')
    assert action['status'] == 'PENDING' and len(d['legs']) == 2
    ex.supervise(run['id'])     # no duplicate while one is pending
    assert sum(1 for e in c.get('/api/v1/execution/runs/' + run['id']).json()['events'] if e['kind'] == 'ACTION') == 1
    d = c.post(f"/api/v1/execution/runs/{run['id']}/actions/{action['id']}/confirm").json()
    assert 'legs' in d, d
    assert len(d['legs']) == 4 and next(e for e in d['events'] if e['id'] == action['id'])['status'] == 'APPLIED'
    # Max-loss stop: in auto modes the position is closed at market.
    c.put(f"/api/v1/execution/runs/{run['id']}/mode", json=dict(adjust_mode='AUTO', max_loss=1))
    m.clock.now += timedelta(minutes=1)
    tick_all(m, {'NIFTY': 25311.7, 'BANKNIFTY': 63425.9})
    ex.supervise(run['id'])
    d = c.get('/api/v1/execution/runs/' + run['id']).json()
    assert d['status'] == 'CLOSED' and any(e['kind'] == 'CLOSED' and e.get('source') == 'STOP_LOSS' for e in d['events'])


def test_mutations_need_the_same_origin_guard(db):
    c = TestClient(create_app(db, make_market()))
    r = c.post('/api/v1/strategy-lab/execute', json=dict(strategy='PLAIN_STRADDLE', index='NIFTY', expiry=EXPIRY))
    assert r.status_code == 403


def test_vix_and_index_future_from_master():
    rows = master() + [dict(instrument_token=264969, exchange='NSE', tradingsymbol='INDIA VIX', name='INDIA VIX', segment='INDICES'),
                       dict(instrument_token=9001, exchange='NFO', segment='NFO-FUT', name='NIFTY', tradingsymbol='NIFTY26DECFUT', expiry='2026-12-29', instrument_type='FUT'),
                       dict(instrument_token=9000, exchange='NFO', segment='NFO-FUT', name='NIFTY', tradingsymbol='NIFTY26NOVFUT', expiry='2026-11-24', instrument_type='FUT')]
    m = make_market()
    m.load_master(rows)
    assert m.vix_token == 264969 and m.futures['NIFTY']['tradingsymbol'] == 'NIFTY26NOVFUT' and 9000 not in m.contracts
    m.ingest([dict(instrument_token=264969, last_price=14.82, exchange_timestamp=m.clock(), ohlc=dict(close=14.0))])
    v = m.vix()
    assert v['value'] == 14.82 and v['data_status'] == 'LIVE' and v['change_pct'] == pytest.approx(100 * (14.82 / 14 - 1))
    assert 'NIFTY' not in {r.get('name') for t, r in m.contracts.items() if t == 264969}


def test_minute_marks_feed_m5_analysis_on_the_runs_own_strikes(lab):
    m, app, ex, c = lab
    run = c.post('/api/v1/strategy-lab/execute', json=dict(strategy='PLAIN_STRADDLE', index='NIFTY', expiry=EXPIRY)).json()
    assert c.get('/api/v1/execution/runs/' + run['id']).json()['analysis']['status'] == 'WARMING_UP'
    for i in range(4):
        m.clock.now += timedelta(minutes=1)
        tick_all(m, {'NIFTY': 25611.7 - 20 * i, 'BANKNIFTY': 63425.9})
        ex.cycle()
        ex.cycle()                       # a second call in the same minute writes nothing
    a = c.get('/api/v1/execution/runs/' + run['id']).json()['analysis']
    assert a['status'] == 'OK' and a['marks'] == 4 and a['anchor_strike'] == 25600.0 and a['trading_dte'] == 5
