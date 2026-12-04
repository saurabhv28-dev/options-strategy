"""Offline comparisons must preserve actual scheduler, fills and hard risk rules."""
from datetime import datetime, timedelta
import pytest
from backend import research_replay as R


def rows(n):
    return [dict(timestamp=datetime(2023, 5, 26, 9, 15)+timedelta(seconds=i), spot=40000., call_strike=40000.,
                 put_strike=40000., call_ltp=200., put_ltp=200., call_qty=25, put_qty=25) for i in range(n)]


MANIFEST = dict(filename='fixture.csv', expiry_date='2023-06-01', dte_bucket='DTE5', regime='fixture')


def test_surface_preserves_both_anchor_prices_and_is_monotone():
    r = rows(1)[0]
    r.update(call_ltp=240., put_ltp=160.)
    f, sd = R.surface(r)
    call = R.normal_call(f, 40000, sd)
    assert call == pytest.approx(240, abs=1e-6)
    assert call-f+40000 == pytest.approx(160, abs=1e-6)
    prices = [R.normal_call(f, k, sd) for k in range(39000,41001,100)]
    assert all(a>=b for a,b in zip(prices,prices[1:]))
    assert all(prices[i-1]-2*prices[i]+prices[i+1]>=-1e-8 for i in range(1,len(prices)-1))


def test_pbs_does_not_tighten_on_two_second_milestone(monkeypatch):
    data = rows(5)
    data[2].update(call_ltp=179., put_ltp=179.)
    data[4]['spot'] = 40090.
    monkeypatch.setattr(R, 'load_feed', lambda _: data)
    result = R.run_case(MANIFEST, 'PROGRESSIVE_BOUNDARY_STRADDLE')
    state = result['run']['config']['pbs_state']
    assert state['combined_premium'] == 399.
    assert state['distance'] == 119.7
    assert state['stage'] == 'INITIAL'
    assert result['exit_reason'] == 'RESEARCH_END_OF_FEED'


def test_pbs_tightens_on_minute_then_breaches_on_fast_cycle(monkeypatch):
    data = rows(63)
    data[60].update(call_ltp=179., put_ltp=179.)
    data[62]['spot'] = 40090.
    monkeypatch.setattr(R, 'load_feed', lambda _: data)
    result = R.run_case(MANIFEST, 'PROGRESSIVE_BOUNDARY_STRADDLE')
    assert result['exit_reason'] == 'PBS_BOUNDARY_BREACH'
    assert result['run']['config']['pbs_state']['stage'] == '10%'
    assert not result['forced']


@pytest.mark.parametrize('strategy', R.STRATEGIES)
def test_every_strategy_uses_shared_fills_and_charge_accounting(monkeypatch, strategy):
    monkeypatch.setattr(R, 'load_feed', lambda _: rows(3))
    result = R.run_case(MANIFEST, strategy)
    legs = result['run']['legs']
    gross = sum((l['exit_price']-l['entry_price'])*l['quantity']*(1 if l['side']=='BUY' else -1) for l in legs)
    charges = sum(l['entry_charges']+l['exit_charges'] for l in legs)
    assert result['gross'] == pytest.approx(gross, abs=.02)
    assert result['net'] == pytest.approx(gross-charges, abs=.02)
    assert charges > 0
    assert all(l['status']=='CLOSED' for l in legs)
    assert not result['errors']


def test_pbs_max_loss_is_enforced(monkeypatch):
    data = rows(5)
    data[2].update(call_ltp=350., put_ltp=350.)
    monkeypatch.setattr(R, 'load_feed', lambda _: data)
    result = R.run_case(MANIFEST, 'PROGRESSIVE_BOUNDARY_STRADDLE')
    assert result['exit_reason'] == 'STOP_LOSS'
    assert result['net'] < -5000
    assert not result['forced']


def test_input_gaps_fail_instead_of_changing_clock_speed():
    data = rows(3)
    data[-1]['timestamp'] += timedelta(seconds=1)
    with pytest.raises(AssertionError, match='cadence'):
        R.validate_rows(data)


def test_broker_orders_are_impossible():
    broker = R.OfflineBroker(None, {})
    assert not broker.enabled
    with pytest.raises(RuntimeError, match='cannot place'):
        broker.place({})
