"""Pre-live review fixes: exits on quiet contracts, expiry settlement, net max-loss stop, auto-adjustment fallback,
per-run error isolation and tracking of open-position expiries. All quotes are TEST_FIXTURE / SIMULATED."""
from datetime import datetime, timedelta, timezone
import pytest
from backend.tests.test_foundation import db  # noqa: F401  (fixture)
from backend.tests.test_strategy import lab, EXPIRY  # noqa: F401  (fixture)
from backend.tests.test_premiums import tick_all

UTC = timezone.utc


def straddle(c, **kw):
    body = dict(strategy='DYNAMIC_LEG_CUTTING', index='NIFTY', expiry=EXPIRY, lots=2, **kw)
    r = c.post('/api/v1/strategy-lab/execute', json=body)
    assert r.status_code == 200, r.text
    return r.json()


def test_exits_use_a_recent_quote_but_entries_still_need_a_live_one(lab):
    m, app, ex, c = lab
    run = straddle(c)
    m.clock.now += timedelta(seconds=30)              # quotes are STALE (older than 10 s) but recent
    assert c.post('/api/v1/strategy-lab/execute', json=dict(strategy='PLAIN_STRADDLE', index='NIFTY', expiry=EXPIRY)).status_code == 409
    d = c.post(f"/api/v1/execution/runs/{run['id']}/close").json()
    assert d['status'] == 'CLOSED' and all(l['exit_basis'].endswith('_STALE') for l in d['legs'])


def test_exits_refuse_a_quote_older_than_two_minutes(lab):
    m, app, ex, c = lab
    run = straddle(c)
    m.clock.now += timedelta(seconds=200)
    r = c.post(f"/api/v1/execution/runs/{run['id']}/close")
    assert r.status_code == 409 and r.json()['error']['code'] == 'QUOTE_NOT_LIVE'


def test_position_left_open_through_expiry_is_cash_settled(lab):
    m, app, ex, c = lab
    run = straddle(c)
    ce = next(l for l in run['legs'] if l['option_type'] == 'CE')
    m.clock.now = datetime(2026, 12, 2, 4, 0, 5, tzinfo=UTC)      # the day after expiry
    ex.expiry_close = lambda index, day: None
    ex.last_minute = None
    ex.cycle()
    d = c.get('/api/v1/execution/runs/' + run['id']).json()
    assert d['status'] == 'OPEN' and any(e.get('code') == 'EXPIRY_UNSETTLED' for e in d['events'])
    ex.expiry_close = lambda index, day: (25700.0, 'TEST_FIXTURE')
    m.clock.now += timedelta(minutes=1)
    ex.cycle()
    d = c.get('/api/v1/execution/runs/' + run['id']).json()
    assert d['status'] == 'CLOSED' and d['closed_at'].startswith('2026-12-01T10:00')   # 15:30 IST on expiry day
    by = {l['option_type']: l for l in d['legs']}
    assert by['CE']['exit_price'] == 100.0 and by['PE']['exit_price'] == 0.0 and by['CE']['exit_basis'] == 'EXPIRY_SETTLEMENT'
    assert by['CE']['exit_charges'] == 0 and d['realized_pnl'] == pytest.approx((ce['entry_price'] - 100) * 130 + by['PE']['entry_price'] * 130, abs=0.01)
    assert not ex.open_tokens


def test_max_loss_stop_uses_net_pnl_after_charges(lab):
    m, app, ex, c = lab
    run = straddle(c, max_loss=50, adjust_mode='AUTO')
    t = c.get('/api/v1/execution/runs/' + run['id']).json()['totals']
    assert t['pnl_rupees'] > -50 > t['net_pnl_rupees']         # gross is inside the limit, net after charges is not
    ex.supervise(run['id'])
    assert c.get('/api/v1/execution/runs/' + run['id']).json()['status'] == 'CLOSED'


def test_auto_tries_the_next_pattern_when_the_first_has_nothing_to_do(lab):
    m, app, ex, c = lab
    run = straddle(c, max_loss=100000, adjust_mode='AUTO')
    adj = dict(description='d', risk='r')
    drift = dict(pattern='GRADUAL_DRIFT', urgency='HIGH', confidence=0.9, signals=dict(losing_leg='PE'), adjustment=adj)  # PE already at ATM
    vol = dict(pattern='VOL_EXPANSION', urgency='HIGH', confidence=0.6, signals={}, adjustment=adj)
    ex.analysis = lambda r: dict(status='OK', patterns=[drift, vol])
    ex.supervise(run['id'])
    d = c.get('/api/v1/execution/runs/' + run['id']).json()
    assert len(d['legs']) == 4 and any(e['kind'] == 'ADJUSTMENT' and e.get('source') == 'AUTO:VOL_EXPANSION' for e in d['events'])


def test_an_unexpected_error_on_one_position_does_not_stop_the_others(lab):
    m, app, ex, c = lab
    first, second = straddle(c), straddle(c)
    seen = []

    def supervise(run_id):
        seen.append(run_id)
        if run_id == second['id']:     # runs are walked newest first
            raise KeyError('boom')
    ex.supervise = supervise
    m.clock.now += timedelta(minutes=1)
    tick_all(m, {'NIFTY': 25611.7, 'BANKNIFTY': 63425.9})
    ex.cycle()
    assert seen == [second['id'], first['id']] and ex.error_code == 'EXECUTION_KEYERROR'


def test_open_position_expiry_stays_tracked_after_the_selection_changes(lab):
    m, app, ex, c = lab
    m.selected['NIFTY'] = '2026-12-29'
    run = c.post('/api/v1/strategy-lab/execute', json=dict(strategy='PLAIN_STRADDLE', index='NIFTY', expiry='2026-12-29')).json()
    m.selected['NIFTY'] = '2026-11-23'
    roles = {e['expiry']: e['roles'] for e in app.state.premiums.tracked('NIFTY')}
    assert roles['2026-12-29'] == ['OPEN_POSITION']
    c.post(f"/api/v1/execution/runs/{run['id']}/close")
    assert '2026-12-29' not in {e['expiry'] for e in app.state.premiums.tracked('NIFTY')}


def test_expiry_close_reads_the_official_session_bar(lab):
    from datetime import date
    m, app, ex, c = lab
    ex.regime.bars = lambda: [dict(index_symbol='NIFTY', session_date=date(2026, 12, 1), close_status='PROVISIONAL', close=25690.0),
                              dict(index_symbol='BANKNIFTY', session_date=date(2026, 12, 1), close_status='OFFICIAL', close=63000.0)]
    assert ex.expiry_close('NIFTY', date(2026, 12, 1)) is None            # a provisional close never settles a position
    ex.regime.bars = lambda: [dict(index_symbol='NIFTY', session_date=date(2026, 12, 1), close_status='OFFICIAL', close=25700.5)]
    assert ex.expiry_close('NIFTY', date(2026, 12, 1)) == (25700.5, 'SESSION_BAR_OFFICIAL')
