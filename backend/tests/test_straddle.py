"""M5 straddle pattern detection. All inputs are SIMULATED minute rows, never market data."""
from datetime import datetime, timedelta, timezone
from fastapi.testclient import TestClient
from backend.straddle_engine import PATTERNS, detect_patterns, straddle_health, adjustment_summary
from backend.main import create_app
from backend.tests.test_foundation import db
from backend.tests.test_premiums import market

T0 = datetime(2026, 11, 23, 4, 0, tzinfo=timezone.utc)


def rows(spots, ce, pe, strike=25600, basis='FIXED_STRIKE', status='VALID', strikes=None):
    out = []
    for i, (s, c, p) in enumerate(zip(spots, ce, pe)):
        out.append(dict(minute=(T0 + timedelta(minutes=i)).isoformat(), spot=s, ce_ltp=c, pe_ltp=p, straddle_points=c + p,
                        straddle_pct_spot=100 * (c + p) / s, strike=strikes[i] if strikes else strike, basis=basis, status=status))
    return out


def linear(a, b, n):
    return [a + (b - a) * i / (n - 1) for i in range(n)]


def test_gradual_drift_names_losing_leg_and_regime_alignment():
    n = 60
    spots = linear(25600, 25420, n)            # -0.70% over an hour, small 30-minute range
    fixed = rows(spots, linear(120, 70, n), linear(90, 175, n))
    rolling = rows(spots, [105] * n, [105] * n, basis='ROLLING_ATM')
    found = detect_patterns(rolling, fixed, 25600, 3, dict(direction='BEARISH', volatility_trend='STABLE'))
    drift = next(p for p in found if p['pattern'] == 'GRADUAL_DRIFT')
    assert drift['signals']['losing_leg'] == 'PE' and drift['signals']['drift_direction'] == 'BEARISH'
    assert drift['urgency'] == 'HIGH' and drift['regime_alignment']['aligned'] is True


def test_critical_patterns_are_ranked_first():
    n = 20
    spots = [25600] * 5 + linear(25600, 25150, 15)   # -1.76% inside 14 minutes
    fixed = rows(spots, linear(120, 40, n), linear(90, 400, n))
    rolling = rows(spots, [105] * n, [105] * n, basis='ROLLING_ATM')
    found = detect_patterns(rolling, fixed, 25600, 3, None)
    assert found[0]['pattern'] == 'SUDDEN_MOVE' and found[0]['urgency'] == 'CRITICAL'
    order = ['LOW', 'MEDIUM', 'HIGH', 'CRITICAL']
    assert [order.index(p['urgency']) for p in found] == sorted((order.index(p['urgency']) for p in found), reverse=True)


def test_vol_expansion_without_direction():
    n = 40
    spots = [25600 + (1 if i % 2 else -1) for i in range(n)]
    fixed = rows(spots, linear(100, 115, n), linear(100, 115, n))
    rolling = rows(spots, linear(100, 115, n), linear(100, 115, n), basis='ROLLING_ATM')
    names = [p['pattern'] for p in detect_patterns(rolling, fixed, 25600, 3, None)]
    assert 'VOL_EXPANSION' in names and 'GRADUAL_DRIFT' not in names and 'SUDDEN_MOVE' not in names


def test_whipsaw_and_near_expiry_patterns():
    n = 30
    spots = [25560 if (i // 4) % 2 else 25640 for i in range(n)]
    fixed = rows(spots, [100] * n, [100] * n)
    rolling = rows(spots, [100] * n, [100] * n, basis='ROLLING_ATM', strikes=[25550 if (i // 4) % 2 else 25650 for i in range(n)])
    assert 'WHIPSAW' in [p['pattern'] for p in detect_patterns(rolling, fixed, 25600, 3, None)]
    far = [25900] * n                           # 1.17% from the strike at 1 DTE
    trap = detect_patterns(rows(far, [300] * n, [5] * n, basis='ROLLING_ATM'), rows(far, [300] * n, [5] * n), 25600, 1, None)
    assert 'THETA_DECAY_TRAP' in [p['pattern'] for p in trap]
    pinned = [25610] * n
    pin = detect_patterns(rows(pinned, [40] * n, [30] * n, basis='ROLLING_ATM'), rows(pinned, [40] * n, [30] * n), 25600, 1,
                          dict(direction='SIDEWAYS', volatility_trend='EXPANDING'))
    assert pin[0]['pattern'] == 'GAMMA_SQUEEZE' and pin[0]['urgency'] == 'CRITICAL'


def test_insufficient_and_invalid_rows_detect_nothing():
    assert detect_patterns([], [], 25600, 3, None) == []
    bad = rows([25000] * 10, [1] * 10, [500] * 10, status='INVALID')
    assert detect_patterns(bad, bad, 25600, 3, None) == []
    assert straddle_health([], [], 25600) == dict(status='NO_DATA')
    assert adjustment_summary([], {})['status'] == 'NO_PATTERN'


def test_health_keeps_zero_values_and_pnl_sign():
    fixed = rows([25600] * 3, [100, 100, 100], [100, 100, 120])
    h = straddle_health(rows([25600] * 3, [1] * 3, [1] * 3, basis='ROLLING_ATM'), fixed, 25600)
    assert h['unrealized_pnl_points'] == -20 and h['is_losing'] is True
    assert h['spot_distance_from_strike'] == 0 and h['spot_distance_pct'] == 0


def test_analysis_route_reports_pattern_count(db, market):
    client = TestClient(create_app(db, market))
    body = client.get('/api/v1/straddle/analysis?index=NIFTY').json()
    assert body['status'] == 'OK' and body['method']['patterns_checked'] == len(PATTERNS)
    assert client.get('/api/v1/straddle/patterns').json()['patterns'][0]['name'] == PATTERNS[0]


def test_whipsaw_ignores_spot_flickering_at_the_strike_and_boundaries():
    n = 30
    # Spot hovers ±10 points around the sold strike (inside the 0.1% band): a straddle's best case, not whipsaw.
    spots = [25590 if i % 2 else 25610 for i in range(n)]
    fixed = rows(spots, [100] * n, [100] * n)
    rolling = rows(spots, [100] * n, [100] * n, basis='ROLLING_ATM')
    assert 'WHIPSAW' not in [p['pattern'] for p in detect_patterns(rolling, fixed, 25600, 3, None)]
    # Spot flickers around the 25625 ATM boundary: the rolling ATM flips 25600/25650 but spot barely moves.
    edge = [25620 if i % 2 else 25630 for i in range(n)]
    flick = rows(edge, [100] * n, [100] * n, basis='ROLLING_ATM', strikes=[25600 if i % 2 else 25650 for i in range(n)])
    assert 'WHIPSAW' not in [p['pattern'] for p in detect_patterns(flick, rows(edge, [100] * n, [100] * n), 25600, 3, None)]


def test_gamma_pin_with_falling_volatility_is_only_a_suggestion():
    n = 30
    pinned = [25610] * n
    pin = detect_patterns(rows(pinned, [40] * n, [30] * n, basis='ROLLING_ATM'), rows(pinned, [40] * n, [30] * n), 25600, 1,
                          dict(direction='SIDEWAYS', volatility_trend='CONTRACTING'))
    g = next(p for p in pin if p['pattern'] == 'GAMMA_SQUEEZE')
    assert g['urgency'] == 'MEDIUM'
