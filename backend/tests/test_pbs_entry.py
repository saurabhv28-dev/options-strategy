"""PBS paper comparisons on deterministic NIFTY quote fixtures."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from backend.db import metadata
from backend.main import create_app
from backend.market_calendar import IST
from backend.pbs_entry import PBS, decide
from backend.pbs_engine import initial_boundaries
from backend.premium_storage import observations
from backend.tests.test_premiums import make_market, tick_all

EXPIRY = '2026-12-01'
OPEN = datetime(2026, 11, 23, 9, 15, tzinfo=IST)
ORDER = dict(strategy=PBS, index='NIFTY', expiry=EXPIRY, lots=1, max_loss=5000)


@pytest.fixture
def paper(tmp_path):
    db = sa.create_engine('sqlite:///' + (tmp_path / 'pbs.sqlite').as_posix())
    market = make_market(OPEN.astimezone(timezone.utc))
    app = create_app(db, market)
    metadata.create_all(db)
    app.state.guard = lambda request: None
    yield market, app.state.premiums, app.state.execution, TestClient(app)
    db.dispose()


def publish(market, premium, minute, *, gap=15, move=0, record=True):
    market.clock.now = (OPEN + timedelta(minutes=minute)).astimezone(timezone.utc)
    tick_all(market, {'NIFTY': 25600 + move, 'BANKNIFTY': 63400})
    market.quotes[market.spots['NIFTY']].update(open=25600, close=25600-gap)
    if record:
        premium.cycle()


def issue(client, risk=None):
    query = dict(expiry=EXPIRY, lots=1, max_loss=5000)
    if risk:
        query['global_risk'] = risk
    response = client.post('/api/v1/strategy-lab/pbs-entry', params=query)
    assert response.status_code == 200, response.text
    return response.json()


def test_expiry_day_history_uses_the_validated_family_controls(paper, monkeypatch):
    market, premium, _, client = paper
    as_of = OPEN.date() - timedelta(days=3)
    monkeypatch.setattr(premium.history, 'current', lambda: SimpleNamespace(as_of=as_of))
    for family, expected in [('weekly', 201), ('monthly', 60)]:
        response = client.get('/api/v1/strategy-lab/pbs-expiry-history', params={'family': family})
        assert response.status_code == 200
        payload = response.json()
        assert payload['source'] == 'NSE_EXPIRY_DAY_CONTROLS' and payload['reconciled']
        assert len(payload['observations']) == expected
        assert all(r['trade_date'] < str(as_of) and r['value'] > 0 for r in payload['observations'])


def test_manual_override_rechecks_quotes_and_preserves_margin_and_account_limits(paper, monkeypatch):
    market, premium, execution, client = paper
    path = '/api/v1/strategy-lab/pbs-entry'
    params = dict(expiry=EXPIRY, lots=1, max_loss=5000, global_risk='LOW')
    publish(market, premium, 1, gap=170, record=False)
    baseline = client.post(path, params=params).json()
    assert baseline['status'] == 'SKIP' and baseline['override_available'] and not baseline.get('approval_id')

    def override():
        return client.post(path, params=dict(params, entry_override='true')).json()

    with monkeypatch.context() as patch:
        patch.setattr(execution, 'margin_preview', lambda *args: dict(status='OK', sufficient=False))
        rejected = override()
        assert rejected['status'] == 'SKIP' and 'INSUFFICIENT_MARGIN' in rejected['reasons'] and not rejected.get('approval_id')

    decision = override()
    assert decision['status'] == 'READY' and decision['overridden_reasons'] == ['EXTREME_MARKET_CONDITIONS']
    market.clock.now += timedelta(seconds=11)
    stale = client.post('/api/v1/strategy-lab/execute', json=dict(ORDER, pbs_approval=decision['approval_id']))
    assert stale.status_code == 409
    assert not override().get('approval_id')

    publish(market, premium, 2, gap=170, record=False)
    with monkeypatch.context() as patch:
        patch.setattr(execution, 'blockers', lambda **kwargs: ['DAILY_LOSS_LIMIT_REACHED'])
        blocked = override()
        assert blocked['reasons'] == ['DAILY_LOSS_LIMIT_REACHED'] and not blocked.get('approval_id')
    decision = override()
    order = dict(ORDER, pbs_approval=decision['approval_id'])
    result = client.post('/api/v1/strategy-lab/execute', json=order)
    assert result.status_code == 200, result.text
    assessment = execution.run(result.json()['id'])['config']['pbs_entry_assessment']
    assert assessment['entry_override'] and assessment['reviewed_overridden_reasons'] == ['EXTREME_MARKET_CONDITIONS']
    assert client.post('/api/v1/strategy-lab/execute', json=order).status_code == 409


@pytest.mark.parametrize(('risk', 'minute'), [('NONE', 3), ('LOW', 5), ('MEDIUM', 15), ('HIGH', 45)])
def test_observation_floors_and_override_order(risk, minute):
    now = OPEN + timedelta(minutes=minute)
    metrics = [dict(minutes=2, spot_range=10, premium_change_pct=-1, imbalance_pct=2),
               dict(minutes=5, spot_range=15, premium_change_pct=-2, imbalance_pct=4)]
    rich = [dict(window='5Y', deviation_pct=30)]
    assert decide(now - timedelta(seconds=1), risk, 0, metrics, rich)['status'] == 'WAIT'
    assert decide(now, risk, 0, metrics, rich)['status'] == 'READY'
    assert decide(now, risk, -160, metrics, rich)['status'] == 'SKIP'
    assert decide(now, risk, 0, metrics, rich, ['DAILY_LOSS_LIMIT_REACHED'])['status'] == 'SKIP'
    assert decide(now, risk, 0, metrics, rich, quote_reasons=['SPOT_STALE'])['status'] == 'WAIT'
    assert decide(now + timedelta(minutes=5), risk, 50, metrics, rich)['status'] == 'READY'
    assert decide(now + timedelta(minutes=5), risk, -50, metrics, [])['status'] == 'WAIT'
    assert decide(now + timedelta(minutes=5), risk, 80, metrics, rich)['status'] == 'WAIT'


def test_later_assessment_uses_recent_observations_instead_of_opening_gap():
    stable = [dict(minutes=minutes, spot_range=12, premium_change_pct=-2, imbalance_pct=0) for minutes in (2, 5)]
    morning = OPEN.replace(hour=10, minute=14, second=59)
    intraday = OPEN.replace(hour=10, minute=15)
    assert decide(morning, 'LOW', -170, stable, [])['status'] == 'SKIP'
    result = decide(intraday, 'LOW', -170, stable, [])
    assert (result['phase'], result['status'], result['minimum_at'], result['earliest_at']) == ('INTRADAY', 'READY', None, None)
    assert result['gap_band'] == 'EXTREME' and 'RECENT_MARKET_WITHIN_ENTRY_LIMITS' in result['reasons']
    assert decide(intraday, 'LOW', None, stable, [])['status'] == 'READY'
    assert decide(intraday, 'LOW', None, stable[:1], [])['reasons'] == ['OBSERVATION_WINDOW_INCOMPLETE']
    assert decide(intraday, 'LOW', None, stable, [], blockers=['MARKET_CLOSED'])['status'] == 'SKIP'
    assert decide(intraday, 'LOW', None, stable, [], quote_reasons=['SPOT_STALE'])['status'] == 'WAIT'
    volatile = [dict(stable[0], premium_change_pct=12), stable[1]]
    assert decide(intraday, 'LOW', None, volatile, [])['reasons'][0] == 'MARKET_NEEDS_TO_SETTLE'
    assert decide(intraday, 'LOW', None, stable + [dict(stable[0], minutes=15, spot_range=100)], [])['status'] == 'READY'


def test_intraday_ticket_uses_session_data_from_before_the_ticket_opened(paper):
    market, premium, _, client = paper
    publish(market, premium, 0, gap=170)
    for minute in range(69, 85):
        publish(market, premium, minute, gap=170, move=5)
    assessment = issue(client, 'LOW')
    assert assessment['status'] == 'READY' and assessment['phase'] == 'INTRADAY'
    assert {row['minutes'] for row in assessment['lookbacks']} == {2, 5, 15}
    context = assessment['session_context']
    assert datetime.fromisoformat(context['first_at']).astimezone(IST) == OPEN
    assert context['observed_minutes'] == 16
    assert context['low_spot'] == 25600 and context['high_spot'] == 25605 and context['spot_change'] == 5


@pytest.mark.parametrize('change', [
    {'spot_range': 45},
    {'premium_change_pct': 12},
    {'imbalance_pct': -25},
])
def test_none_at_minimum_still_waits_for_unsettled_market(change):
    now = OPEN + timedelta(minutes=3)
    metrics = [dict(minutes=2, spot_range=10, premium_change_pct=-1, imbalance_pct=2) | change]
    result = decide(now, 'NONE', 0, metrics, [dict(window='4W', deviation_pct=40)])
    assert result['status'] == 'WAIT'
    assert 'MARKET_NEEDS_TO_SETTLE' in result['reasons']


def test_benchmarks_match_dte_family_and_exact_ist_minute(paper):
    market, premium, execution, client = paper
    for i in range(6):
        publish(market, premium, i, gap=50)
    with execution.db.begin() as connection:
        current = dict(connection.execute(sa.select(observations).where(
            observations.c.index_symbol == 'NIFTY', observations.c.expiry == datetime.fromisoformat(EXPIRY).date(),
            observations.c.basis == 'ROLLING_ATM').order_by(observations.c.minute.desc())).mappings().first())
        today = current['session_date']
        target = (OPEN + timedelta(minutes=8)).astimezone(timezone.utc)
        for days in (3, 4, 5, 6, 7, 80, 180, 400):
            offset = timedelta(days=days)
            connection.execute(observations.insert().values(**dict(current, id=str(uuid4()), session_date=today-offset,
                expiry=current['expiry']-offset, minute=target-offset, sampled_at=target-offset, straddle_pct_spot=1)))
        for i, changes in enumerate(({'trading_dte': current['trading_dte'] + 1}, {'expiry_family': 'other'},
                                    {'basis': 'FIXED_STRIKE'}, {'minute': target - timedelta(days=2, minutes=1)},
                                    {'source': 'PAPER'})):
            offset = timedelta(days=2)
            connection.execute(observations.insert().values(**(dict(current, id=str(uuid4()), session_date=today-offset,
                expiry=current['expiry']+timedelta(days=i),
                minute=target-offset, sampled_at=target-offset, straddle_pct_spot=99) | changes)))
    for i in range(6, 9):
        publish(market, premium, i, gap=50)
    result = issue(client, 'NONE')
    assert result['status'] == 'READY', result
    assert result['premium_signal'] == 'EXCEPTIONAL' and result['signal_window'] == '4W'
    assert result['benchmark_minute'] == '09:23' and result['earliest_at'] == '09:23'
    assert [b['samples'] for b in result['benchmarks']] == [8, 7, 6, 5]
    assert all(b['mean_pct'] == 1 for b in result['benchmarks'])
    publish(market, premium, 9, gap=50)
    result = issue(client, 'NONE')
    assert result['status'] == 'WAIT' and result['premium_signal'] == 'UNAVAILABLE'


def test_approval_is_single_use_bound_to_ticket_and_revalidated(paper, monkeypatch):
    market, premium, execution, client = paper
    for i in range(6):
        publish(market, premium, i)
    assert issue(client)['reasons'] == ['GLOBAL_RISK_UNASSESSED']
    ready = issue(client, 'LOW')
    assert ready['status'] == 'READY' and all(b['status'] == 'UNAVAILABLE' for b in ready['benchmarks'])
    assert client.post('/api/v1/strategy-lab/execute', json=ORDER).json()['error']['code'] == 'PBS_APPROVAL_REQUIRED'
    wrong_lots = dict(ORDER, pbs_approval=ready['approval_id'], lots=2)
    wrong_loss = dict(ORDER, pbs_approval=issue(client, 'LOW')['approval_id'], max_loss=6000)
    assert client.post('/api/v1/strategy-lab/execute', json=wrong_lots).status_code == 409
    assert client.post('/api/v1/strategy-lab/execute', json=wrong_loss).status_code == 409

    approved = dict(ORDER, pbs_approval=issue(client, 'LOW')['approval_id'])
    unused = dict(ORDER, pbs_approval=issue(client, 'LOW')['approval_id'])
    market.clock.now += timedelta(seconds=11)
    stale = client.post('/api/v1/strategy-lab/execute', json=approved)
    assert stale.status_code == 409 and stale.json()['error']['detail']['status'] == 'WAIT'
    market.clock.now += timedelta(seconds=20)
    expired = client.post('/api/v1/strategy-lab/execute', json=unused)
    assert expired.json()['error']['code'] == 'PBS_APPROVAL_REQUIRED'
    publish(market, premium, 6)
    approved = dict(ORDER, pbs_approval=issue(client, 'LOW')['approval_id'])

    affordability = execution.broker.paper_affordability

    def market_moves_during_margin(*args, **kwargs):
        result = affordability(*args, **kwargs)
        publish(market, premium, 6, move=100, record=False)
        return result

    with monkeypatch.context() as patch:
        patch.setattr(execution.broker, 'paper_affordability', market_moves_during_margin)
        rejected = client.post('/api/v1/strategy-lab/execute', json=approved)
    assert rejected.status_code == 409 and rejected.json()['error']['detail']['status'] == 'SKIP'
    assert not execution.load_runs('OPEN')

    publish(market, premium, 6, record=False)
    refused = client.post('/api/v1/strategy-lab/execute', json=approved)
    assert refused.json()['error']['code'] == 'PBS_APPROVAL_REQUIRED'
    approved = dict(ORDER, pbs_approval=issue(client, 'LOW')['approval_id'])
    result = client.post('/api/v1/strategy-lab/execute', json=approved)
    assert result.status_code == 200, result.text
    run = execution.run(result.json()['id'])
    assert run['config']['pbs_state']['lower'] == ready['proposal']['lower']
    detail = client.get(f"/api/v1/execution/runs/{run['id']}")
    assert detail.status_code == 200, detail.text
    boundaries = detail.json()['pbs']
    assert boundaries['lower'] == run['config']['pbs_state']['lower']
    assert boundaries['upper'] == run['config']['pbs_state']['upper']
    assert any(e['kind'] == 'PBS_ENTRY_DECISION' for e in execution.events_for(run['id']))
    assert client.post('/api/v1/strategy-lab/execute', json=approved).json()['error']['code'] == 'PBS_APPROVAL_REQUIRED'


@pytest.mark.parametrize(('gap', 'adaptive_minute', 'exit_reason'), [
    (15, 3, 'SQUARE_OFF'),
    (60, 13, 'PBS_BOUNDARY_BREACH'),
    (170, None, 'SQUARE_OFF'),
])
def test_adaptive_vs_original_pbs_paper(paper, gap, adaptive_minute, exit_reason):
    market, premium, execution, client = paper
    publish(market, premium, 0, gap=gap)
    baseline = execution._execute(PBS, 'NIFTY', EXPIRY, 1, dict(adjust_mode='MANUAL', max_loss=5000))
    adaptive = None
    for minute in range(1, 15):
        publish(market, premium, minute, gap=gap)
        decision = issue(client, 'NONE')
        if decision['status'] == 'READY':
            assert minute == adaptive_minute
            response = client.post('/api/v1/strategy-lab/execute', json=dict(ORDER, pbs_approval=decision['approval_id']))
            assert response.status_code == 200, response.text
            adaptive = execution.run(response.json()['id'])
            break
    assert (adaptive is not None) == (adaptive_minute is not None)

    runs = [baseline] + ([adaptive] if adaptive else [])
    for run in runs:
        state = run['config']['pbs_state']
        assert state == initial_boundaries(25600, sum(leg['entry_price'] for leg in run['legs']))
    publish(market, premium, 360 if exit_reason == 'SQUARE_OFF' else 15, gap=gap,
            move=120 if exit_reason == 'PBS_BOUNDARY_BREACH' else 0, record=False)
    execution.cycle()
    for run in runs:
        closed = execution.run(run['id'])
        assert closed['status'] == 'CLOSED'
        assert any(e.get('source') == exit_reason for e in execution.events_for(run['id']))
        if adaptive:
            assert closed['net_pnl'] == execution.run(baseline['id'])['net_pnl']
