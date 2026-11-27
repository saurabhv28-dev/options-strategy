"""M4 market regime tests. Live inputs are TEST_FIXTURE / SIMULATED; history is the verified M4 artifact and the
validated Gate B archive."""
import copy
import csv
import json
import math
import random
import shutil
from datetime import date, datetime, timedelta, timezone

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

from backend.db import ROOT, migrate
from backend.live_storage import snapshots as snap_table
from backend.main import create_app
from backend.market_calendar import Calendar, IST
from backend.premium_engine import PremiumEngine
from backend.regime_engine import (DIRECTIONS, INSUFFICIENT, INTRADAY, MULTI_SESSION, NEXT_SESSION, RULES, DailyHistory, TradingCalendar, assess,
                                   daily_features, daily_outcome, daily_targets, directional, intraday_outcome, item, oi_features, premium_features,
                                   score_outcome)
from backend.regime_history import ArtifactError, build_history, load_artifact, pairs_from_csv, trading_calendar
from backend.regime_service import RegimeService
from backend.regime_sources import front_expiry_oi, read_index_report
from backend.regime_storage import assessments, outcomes, runs, session_bars
from backend.regime_validation import run_backtest, summarize, validate
from backend.tests.test_foundation import db  # noqa: F401
from backend.tests.test_premiums import Clock, make_market, tick_all

UTC = timezone.utc
ARCHIVE = ROOT / 'reports/backfill_5y'


@pytest.fixture(scope='module')
def artifact():
    return load_artifact()


@pytest.fixture(scope='module')
def hist(artifact):
    manifest, rows = artifact
    cal = Calendar()
    h, _ = build_history(cal, rows)
    return manifest, rows, cal, trading_calendar(cal, rows), h


@pytest.fixture(scope='module')
def pairs():
    return pairs_from_csv(ARCHIVE / 'atm_pairs_5y.csv')


# ---------------------------------------------------------------- verified history artifact

def test_artifact_checksum_and_counts_fail_closed(artifact, tmp_path):
    manifest, rows = artifact
    assert manifest['rows'] == len(rows) == 2950 and manifest['build_version'] == 'm4-history-1.0'
    assert manifest['summary']['NIFTY']['closes'] == 1712 and manifest['summary']['NIFTY']['ohlc'] == 1712
    assert manifest['summary']['BANKNIFTY']['first_close'] == '2023-04-03' and manifest['summary']['BANKNIFTY']['last_close'] == '2026-11-17'
    folder = tmp_path / 'regime_data'
    shutil.copytree(ROOT / 'backend/regime_data', folder)
    blob = (folder / 'daily_history.csv').read_bytes()
    (folder / 'daily_history.csv').write_bytes(blob.replace(b'25800.60', b'25800.61', 1))
    with pytest.raises(ArtifactError, match='CHECKSUM_MISMATCH'):
        load_artifact(folder)
    (folder / 'daily_history.csv').unlink()
    with pytest.raises(ArtifactError, match='MISSING'):
        load_artifact(folder)


def test_artifact_closes_equal_validated_archive_and_sources_are_labelled(artifact):
    _, rows = artifact
    archive = {r['trade_date']: r['nifty_close'] for r in csv.DictReader(open(ARCHIVE / 'imported_spot_history.csv', encoding='utf-8-sig'))}
    nifty = {r['trade_date']: r for r in rows if r['index_symbol'] == 'NIFTY'}
    assert set(archive) == set(nifty)
    assert all(float(nifty[d]['close']) == float(c) for d, c in archive.items())
    bank = [r for r in rows if r['index_symbol'] == 'BANKNIFTY' and r['close']]
    assert {r['price_source'] for r in bank} == {'NSE_INDEX_CLOSE_REPORT', 'NSE_FO_UNDERLYING'}
    assert all(r['trade_date'] > '2026-11-03' for r in bank if r['price_source'] == 'NSE_FO_UNDERLYING')
    # Sessions with no exchange file stay absent: nothing is carried forward into the missing 18-19 Nov 2026 sessions.
    assert not any(r['trade_date'] in ('2026-11-18', '2026-11-19') for r in rows if r['index_symbol'] == 'BANKNIFTY')
    evidence = json.loads((ROOT / 'reports/m4/history-build.json').read_text())
    assert evidence['fo']['files'] == 1238 and evidence['fo']['checksum_failures'] == [] and evidence['fo']['atm_oi_mismatches'] == []
    assert evidence['fo']['atm_oi_compared'] == 1231
    assert evidence['fo']['underlying']['NIFTY']['mismatches'] == [] and evidence['fo']['underlying']['BANKNIFTY']['mismatches'] == []
    assert evidence['index_reports']['checksum_failures'] == [] and evidence['index_reports']['nifty_close_mismatches'] == []


def test_front_expiry_window_rules():
    rows = []
    for expiry in ('2026-11-23', '2026-12-01'):
        for strike in range(25000, 26050, 50):
            for side in ('CE', 'PE'):
                rows.append((expiry, float(strike), side, 100.0 + strike / 1000, 1.0 if side == 'PE' else -1.0))
    out = front_expiry_oi(rows, '2026-11-23', 25525.0)
    assert out['front_expiry'] == '2026-12-01'                         # expiry-day contract is never the front expiry
    assert out['atm_strike'] == 25500.0 and out['window_strikes'] == 21   # exact tie -> lower strike, ATM +/- 10
    assert out['window_pe_oi_change'] == 21 and out['window_ce_oi_change'] == -21
    assert front_expiry_oi(rows, '2026-12-01', 25525.0) is None
    edge = front_expiry_oi(rows, '2026-11-23', 25010.0)
    assert edge['atm_strike'] == 25000.0 and edge['window_strikes'] == 11


def test_index_report_duplicate_rows(tmp_path):
    path = tmp_path / 'r.csv'
    header = 'Index Name,Index Date,Open Index Value,High Index Value,Low Index Value,Closing Index Value\n'
    path.write_text(header + 'Nifty Bank,02-09-2025,1,2,0.5,1.5\nNifty Bank,02-09-2025,1,2,0.5,1.5\n')
    assert read_index_report(path)['BANKNIFTY']['day'] == '2025-09-02'
    path.write_text(header + 'Nifty Bank,02-09-2025,1,2,0.5,1.5\nNifty Bank,02-09-2025,1,2,0.5,1.6\n')
    with pytest.raises(ValueError, match='CONFLICTING_DUPLICATE'):
        read_index_report(path)


# ---------------------------------------------------------------- calendar and target windows

def test_trading_clock_targets_and_fail_closed(hist):
    *_, cal, _ = hist
    t = datetime(2026, 11, 23, 14, 30, tzinfo=IST)
    assert cal.add_trading_minutes(t, 240).astimezone(IST) == datetime(2026, 11, 25, 12, 15, tzinfo=IST)   # 24 Nov holiday skipped
    assert cal.add_trading_minutes(datetime(2026, 11, 23, 10, 0, tzinfo=IST), 120).astimezone(IST) == datetime(2026, 11, 23, 12, 0, tzinfo=IST)
    ref, sessions = daily_targets(cal, datetime(2026, 11, 23, 13, 0, tzinfo=IST), MULTI_SESSION)
    assert ref == '2026-11-23' and sessions == ['2026-11-25', '2026-11-26', '2026-11-27', '2026-11-30', '2026-12-01']
    assert daily_targets(cal, datetime(2026, 11, 25, 8, 0, tzinfo=IST), NEXT_SESSION) == ('2026-11-23', ['2026-11-25'])
    assert daily_targets(cal, datetime(2026, 11, 22, 11, 0, tzinfo=IST), NEXT_SESSION) == ('2026-11-20', ['2026-11-23'])
    assert daily_targets(cal, datetime(2026, 12, 30, 16, 0, tzinfo=IST), MULTI_SESSION) is None   # 2027 calendar not verified
    assert cal.add_trading_minutes(datetime(2026, 12, 31, 14, 0, tzinfo=IST), 240) is None
    assert cal.next_open('2020-03-06') == '2020-03-09'     # before the exchange calendar: history sessions are authoritative
    assert cal.holidays_between('2026-11-23', '2026-11-25') == ['2026-11-24']


# ---------------------------------------------------------------- look-ahead prevention

def test_daily_features_are_point_in_time(hist, pairs):
    *_, cal, h = hist
    rnd = random.Random(7)
    days = [d for d in h.sessions if '2021-01-01' <= d <= '2026-11-13']
    for day in rnd.sample(days, 25):
        cut = h.truncated(day)
        for index in ('NIFTY', 'BANKNIFTY'):
            assert daily_features(h, index, day) == daily_features(cut, index, day), (index, day)
            assert oi_features(h, index, day) == oi_features(cut, index, day), (index, day)
        assert premium_features(pairs, day) == premium_features([p for p in pairs if str(p['trade_date']) <= day], day)


def test_backtest_assessment_ignores_future_data(hist, pairs):
    *_, cal, h = hist
    day = '2025-06-18'
    full = [a for a, _ in run_backtest(h, h, cal, pairs, 'NIFTY', start=day, end=day)]
    rows = []
    for i in ('NIFTY', 'BANKNIFTY'):
        for d, r in h.bars[i].items():
            r = dict(r)
            if d > day and r.get('close'):
                r['close'] = str(float(r['close']) * 1.5)      # tamper with every later session
                r['window_pe_oi'] = '1'
            rows.append(r)
    tampered = DailyHistory(rows, h.sessions)
    later_pairs = [dict(p, straddle_pct_spot=p['straddle_pct_spot'] * 3) if str(p['trade_date']) > day else p for p in pairs]
    again = [a for a, _ in run_backtest(tampered, tampered, cal, later_pairs, 'NIFTY', start=day, end=day)]
    strip = lambda a: {k: v for k, v in a.items() if k not in ('inputs',)}
    assert [strip(a) for a in full] == [strip(a) for a in again] and len(full) == 2


def test_backtest_records_fix_outcome_rules_at_cutoff(hist, pairs):
    *_, cal, h = hist
    recs = run_backtest(h, h, cal, pairs, 'NIFTY', start='2024-01-01', end='2024-03-31')
    assert recs
    for a, o in recs:
        assert all(s > a['session_date'] for s in a['target']['sessions']) and a['target']['reference_session'] == a['session_date']
        sig = a['outcome_rule']['sigma_daily']
        n = 1 if a['horizon'] == NEXT_SESSION else 5
        assert a['outcome_rule']['direction_threshold_log_return'] == pytest.approx(0.5 * sig * math.sqrt(n), abs=2e-6)  # stored at 6 dp
        assert all(i['as_of'] is None or str(i['as_of']) <= a['session_date'] for i in a['evidence'])
        assert a['probability_note'].startswith('Evidence scores are shares')
        if a['direction'] != INSUFFICIENT:
            assert sum(a['scores'].values()) == pytest.approx(100, abs=1e-3)
        if o and o['status'] == 'RESOLVED':
            r = o['realized_return']
            theta = a['outcome_rule']['direction_threshold_log_return']
            assert o['realized_direction'] == ('BULLISH' if r > theta else 'BEARISH' if r < -theta else 'SIDEWAYS')


# ---------------------------------------------------------------- scoring and outcomes

def synthetic_history(n=300, missing=()):
    sessions = [str(date(2025, 1, 1) + timedelta(days=i)) for i in range(n)]
    rows, price = [], 100.0
    rnd = random.Random(3)
    for i, d in enumerate(sessions):
        price *= math.exp(rnd.gauss(0, 0.01))
        if d in missing:
            continue
        rows.append(dict(index_symbol='NIFTY', trade_date=d, open=str(price * 0.999), high=str(price * 1.006), low=str(price * 0.994), close=str(price)))
    return DailyHistory(rows, sessions), sessions


def test_scores_labels_conviction_and_insufficient_evidence():
    h = NEXT_SESSION
    strong = [item('trend_20', 'PRICE', 't', h, value=2.0, direction=directional(2.0, 1.0)), item('momentum_5', 'PRICE', 'm', h, value=1.5, direction=directional(1.5, 1.0))]
    kw = dict(cutoff=datetime(2026, 1, 2, 10, tzinfo=UTC), session_date='2026-01-02', reference={}, sigma=0.01, outcome_vol=None, target=dict(sessions=['x']))
    a = assess('NIFTY', h, strong, **kw)
    # Only 2.0 of the configured direction weight is available: below the 50 % coverage floor.
    assert a['direction'] == INSUFFICIENT and 'DIRECTION_EVIDENCE_COVERAGE_BELOW_50_PCT' in a['insufficient_reasons'] and a['conviction'] is None
    filler = [item('last_session', 'PRICE', 'l', h, value=1.0, direction=directional(1.0, 1.0)), item('range_20', 'PRICE', 'r', h, value=0.5, direction=directional(0.0, 1.0)),
              item('oi_flow', 'OI_PCR', 'o', h, value=0.06, direction=directional(0.06, 0.03))]
    a = assess('NIFTY', h, strong + filler, **kw)
    # 3.75 of 6.25 configured weight (60 %): bullish share = (0.964 + 0.905 + 0.5*0.762 + 0.75*0.964) / 3.75
    assert a['direction'] == 'BULLISH' and abs(sum(a['scores'].values()) - 100) < 1e-6 and a['direction_coverage'] == pytest.approx(0.6)
    assert a['scores']['BULLISH'] == pytest.approx(100 * (math.tanh(2) + math.tanh(1.5) + 0.5 * math.tanh(1) + 0.75 * math.tanh(2)) / 3.75, abs=1e-3)
    assert a['conviction'] in ('LOW', 'MODERATE', 'HIGH') and {i['role'] for i in a['evidence']} <= {'SUPPORTING', 'CONFLICTING', 'NEUTRAL'}
    assert next(i for i in a['evidence'] if i['key'] == 'trend_20')['role'] == 'SUPPORTING'
    assert next(i for i in a['evidence'] if i['key'] == 'range_20')['role'] == 'CONFLICTING'   # votes sideways
    no_core = assess('NIFTY', h, filler + [item('premium_level', 'PREMIUM', 'p', h, value=50.0, direction=directional(0.0, 1.0))], **kw)
    assert no_core['direction'] == INSUFFICIENT and 'CORE_PRICE_EVIDENCE_MISSING' in no_core['insufficient_reasons']
    assert assess('NIFTY', h, strong + filler, **dict(kw, sigma=None))['direction'] == INSUFFICIENT


def test_daily_outcome_classification_and_missing_closes():
    h, sessions = synthetic_history()
    k = 200
    a = dict(index='NIFTY', horizon=MULTI_SESSION, direction='BULLISH', volatility_level='NORMAL', volatility_trend='STABLE',
             target=dict(reference_session=sessions[k], sessions=sessions[k + 1:k + 6]),
             outcome_rule=dict(direction_threshold_log_return=0.005, sigma_daily=0.01, vol_level_edges_annualized=[0.10, 0.16, 0.22], vol_trend_baseline_daily=0.01))
    o = daily_outcome(h, 'NIFTY', a)
    c = h.series['NIFTY']['close']
    r = math.log(c[k + 5] / c[k])
    assert o['status'] == 'RESOLVED' and o['realized_return'] == pytest.approx(r, abs=1e-6)
    assert o['realized_direction'] == ('BULLISH' if r > 0.005 else 'BEARISH' if r < -0.005 else 'SIDEWAYS')
    assert o['direction_hit'] == (o['realized_direction'] == 'BULLISH')
    assert o['checkpoint_return'] == pytest.approx(math.log(c[k + 3] / c[k]), abs=1e-6)
    var = [h.series['NIFTY']['var'][k + i] for i in range(1, 6)]
    assert o['realized_vol_daily'] == pytest.approx(math.sqrt(sum(var) / 5), abs=1e-6)
    gap, _ = synthetic_history(missing={sessions[k + 3]})
    miss = daily_outcome(gap, 'NIFTY', a)
    assert miss['status'] == 'UNAVAILABLE' and miss['details']['missing_sessions'] == [sessions[k + 3]]
    late = dict(a, target=dict(reference_session=sessions[-2], sessions=[sessions[-1], '2099-01-01']))
    assert daily_outcome(h, 'NIFTY', late) is None          # outcome window not yet in history: pending, never guessed


def test_intraday_outcome_needs_real_minutes():
    t0 = datetime(2026, 11, 25, 4, 0, tzinfo=UTC)
    end, chk = t0 + timedelta(minutes=240), t0 + timedelta(minutes=120)
    a = dict(horizon=INTRADAY, direction='SIDEWAYS', volatility_level='LOW', volatility_trend='STABLE', assessed_at=t0.isoformat(),
             reference=dict(price=100.0), target=dict(end=end.isoformat(), checkpoint=chk.isoformat()),
             outcome_rule=dict(direction_threshold_log_return=0.004, sigma_daily=0.01, vol_level_edges_annualized=[0.1, 0.15, 0.25], vol_trend_baseline_daily=0.008))
    path = [(t0 + timedelta(minutes=i), 100.0 * (1 + 0.00001 * i)) for i in range(0, 241)]
    o = intraday_outcome(a, path, end + timedelta(minutes=5))
    assert o['status'] == 'RESOLVED' and o['realized_direction'] == 'SIDEWAYS' and o['direction_hit'] is True
    assert o['realized_vol_daily'] is not None and o['details']['minute_returns'] == 240
    assert intraday_outcome(a, path, end + timedelta(minutes=1)) is None
    holed = [p for p in path if not (100 <= (p[0] - t0).seconds // 60 <= 200)]
    o = intraday_outcome(a, holed, end + timedelta(minutes=5))
    assert o['status'] == 'RESOLVED' and o['realized_vol_daily'] is None and o['details']['vol_reason'] == 'MINUTE_COVERAGE_BELOW_80_PCT'
    assert intraday_outcome(a, [p for p in path if p[0] < end - timedelta(minutes=3)], end + timedelta(minutes=5))['status'] == 'UNAVAILABLE'


# ---------------------------------------------------------------- live service (TEST_FIXTURE market)

def oi_ticks(m, when, oi_for):
    ticks = []
    for token, r in m.contracts.items():
        if r.get('segment') == 'NFO-OPT':
            q = m.quotes.get(token)
            if q:
                ticks.append(dict(instrument_token=token, last_price=q['ltp'], exchange_timestamp=when, oi=oi_for(r), last_trade_time=when,
                                  depth={'buy': [{'price': q['ltp'] - 0.05, 'quantity': 1}], 'sell': [{'price': q['ltp'] + 0.05, 'quantity': 1}]}))
    m.ingest(ticks)


def with_index_ohlc(m, when, spots, prev):
    m.ingest([dict(instrument_token=m.spots[i], last_price=spots[i], exchange_timestamp=when,
                   ohlc=dict(open=prev[i] * 0.998, high=spots[i] * 1.002, low=spots[i] * 0.99, close=prev[i])) for i in spots])


def live_stack(db, now):
    migrate(db)
    market = make_market(now)
    prev = {'NIFTY': 25800.6, 'BANKNIFTY': 64635.2}
    with_index_ohlc(market, now, {'NIFTY': 25611.7, 'BANKNIFTY': 63425.9}, prev)
    premium = PremiumEngine(market, db).attach()
    service = RegimeService(market, premium, db, validate_on_start=False).attach()
    return market, premium, service


def test_service_assesses_all_horizons_persists_and_captures_bars(db):
    now = datetime(2026, 11, 23, 5, 0, 5, tzinfo=UTC)          # 10:30 IST, open session
    market, premium, service = live_stack(db, now)
    oi_ticks(market, now, lambda r: 1000.0 + float(r['strike']) / 10 if r['instrument_type'] == 'PE' else 900.0)
    with market.lock:
        wanted = service.desired_tokens()
        front = service.front('NIFTY')
    assert front['expiry'] == '2026-12-01'
    assert len([t for t in wanted if market.contracts[t]['name'] == 'NIFTY']) == 22     # 11 listed strikes x 2 legs (window capped)
    service.tick()
    with db.connect() as con:
        rows = con.execute(sa.select(assessments.c.index_symbol, assessments.c.horizon, assessments.c.direction, assessments.c.mode)).all()
        bars = {(r.index_symbol, str(r.session_date)): r for r in con.execute(sa.select(session_bars))}
    assert sorted((r.index_symbol, r.horizon) for r in rows) == sorted((i, h) for i in ('NIFTY', 'BANKNIFTY') for h in (INTRADAY, NEXT_SESSION, MULTI_SESSION))
    assert {r.mode for r in rows} == {'LIVE'}
    assert bars[('NIFTY', '2026-11-20')].close_status == 'OFFICIAL' and float(bars[('NIFTY', '2026-11-20')].close) == 25800.6
    assert bars[('BANKNIFTY', '2026-11-20')].price_source == 'KITE_PREVIOUS_CLOSE'
    today = bars[('NIFTY', '2026-11-23')]
    assert today.close_status == 'PROVISIONAL' and float(today.high) == pytest.approx(25611.7 * 1.002, abs=1e-3)
    assert str(today.front_expiry) == '2026-12-01' and float(today.window_pe_oi) > float(today.window_ce_oi)
    over = service.overview('NIFTY')
    by = {h['horizon']: h for h in over['horizons']}
    nxt = by[NEXT_SESSION]
    assert nxt['target']['sessions'] == ['2026-11-25'] and nxt['target']['reference_session'] == '2026-11-23'
    assert nxt['reference']['price'] is None        # today's official close is not known at the cutoff
    keys = {i['key']: i for i in nxt['evidence']}
    assert keys['trend_20']['status'] == 'AVAILABLE' and keys['trend_20']['reliability'] == 'LIVE'
    assert keys['holiday_break']['volatility']['votes']['EXPANDING'] == 1.0      # 24 Nov holiday before the next session
    assert keys['news_feed']['status'] == 'NOT_AVAILABLE' and keys['news_feed']['direction']['weight'] == 0
    assert keys['oi_flow']['status'] == 'NOT_AVAILABLE'       # no previous-session OI for these contracts: not estimated
    intraday = by[INTRADAY]
    assert intraday['target']['end'] == datetime(2026, 11, 23, 9, 0, 5, tzinfo=UTC).isoformat()
    assert {i['key'] for i in intraday['evidence'] if i['status'] == 'AVAILABLE'} >= {'session_move', 'intraday_range', 'daily_trend', 'opening_gap'}
    bank = {h['horizon']: h for h in service.overview('BANKNIFTY')['horizons']}
    bank_items = {i['key']: i for i in bank[NEXT_SESSION]['evidence']}
    assert bank_items['premium_level']['reason'] == 'NO_VALIDATED_BANK_NIFTY_PREMIUM_HISTORY'
    assert service.overview('NIFTY')['history']['status'] == 'VERIFIED'


def test_service_without_login_keeps_daily_horizons_and_dedupes(db):
    now = datetime(2026, 11, 22, 6, 0, tzinfo=UTC)               # Sunday
    market, premium, service = live_stack(db, now)
    market.disconnect()
    service.tick()
    later = now + timedelta(minutes=10)
    market.clock.now = later
    service.tick()
    with db.connect() as con:
        rows = con.execute(sa.select(assessments.c.horizon, assessments.c.index_symbol, assessments.c.direction, assessments.c.session_date)).all()
    assert sorted((r.index_symbol, r.horizon) for r in rows) == sorted((i, h) for i in ('NIFTY', 'BANKNIFTY') for h in (NEXT_SESSION, MULTI_SESSION))
    rec = service.stored_latest('NIFTY', NEXT_SESSION)
    assert rec['target'] == dict(reference_session='2026-11-20', sessions=['2026-11-23'], start='2026-11-23', end='2026-11-23')
    assert rec['inputs']['feature_session'] == '2026-11-20' and rec['reference']['price'] == 25800.6
    assert rec['direction'] in DIRECTIONS + (INSUFFICIENT,)
    prem = {i['key']: i for i in rec['evidence']}['premium_level']
    # The 20 Nov 2026 F&O file is missing upstream, so there is no validated pair: reported, never estimated.
    assert prem['source'] == 'GATE_B_ARCHIVE' and prem['status'] == 'NOT_AVAILABLE' and prem['reason'] == 'NO_VALIDATED_PAIR'


def test_stale_spot_makes_intraday_insufficient(db):
    now = datetime(2026, 11, 23, 5, 0, 5, tzinfo=UTC)
    market, premium, service = live_stack(db, now)
    market.clock.now = now + timedelta(seconds=40)                # quotes age past the 10 s freshness limit
    rec = service.intraday_assessment('NIFTY', market.clock())
    assert rec['direction'] == INSUFFICIENT and 'LIVE_SPOT_NOT_LIVE' in rec['insufficient_reasons']
    assert rec['reference']['price'] is None


def write_snapshots(db, minutes, spot_for):
    with db.begin() as con:
        for minute in minutes:
            con.execute(snap_table.insert().values(id=str(minute.timestamp()), observed_at=minute, observed=[],
                        derived=[dict(index=i, spot=spot_for(i, minute), data_status='LIVE') for i in ('NIFTY', 'BANKNIFTY')]))


def test_live_intraday_outcome_resolves_from_m2_snapshots(db):
    start = datetime(2026, 11, 23, 4, 0, 5, tzinfo=UTC)          # 09:30 IST
    market, premium, service = live_stack(db, start)
    write_snapshots(db, [datetime(2026, 11, 23, 3, 46, tzinfo=UTC) + timedelta(minutes=i) for i in range(0, 15)], lambda i, m: 25611.7 if i == 'NIFTY' else 63425.9)
    rec = service.intraday_assessment('NIFTY', start)
    service.persist(rec)
    end = datetime.fromisoformat(rec['target']['end'])
    minutes = [datetime(2026, 11, 23, 4, 1, tzinfo=UTC) + timedelta(minutes=i) for i in range(0, 245)]
    write_snapshots(db, minutes, lambda i, m: (25611.7 if i == 'NIFTY' else 63425.9) * (1 + 0.004 * (m - minutes[0]).seconds / 14400))
    service.snaps.clear()
    market.clock.now = end + timedelta(minutes=5)
    service.resolve(market.clock())
    with db.connect() as con:
        o = con.execute(sa.select(outcomes).where(outcomes.c.assessment_id == rec['id'])).mappings().first()
    assert o['status'] == 'RESOLVED' and float(o['realized_return']) > 0
    assert o['record']['details']['end_minute'] <= end.isoformat()


def test_api_surface_is_get_only_and_validated(db):
    now = datetime(2026, 11, 23, 5, 0, 5, tzinfo=UTC)
    market, premium, service = live_stack(db, now)
    service.tick()
    client = TestClient(create_app(db, market, premium, service))
    over = client.get('/api/v1/regimes/overview?index=NIFTY').json()
    assert [h['horizon'] for h in over['horizons']] == [INTRADAY, NEXT_SESSION, MULTI_SESSION]
    listing = client.get('/api/v1/regimes/assessments?index=NIFTY&horizon=NEXT_SESSION').json()
    assert listing['total'] == 1 and listing['rows'][0]['outcome'] is None
    one = client.get('/api/v1/regimes/assessments/' + listing['rows'][0]['id']).json()
    assert one['evidence'] and one['rule_version'] == 'm4-rules-1.0'
    assert client.get('/api/v1/regimes/assessments/missing').status_code == 404
    csv_text = client.get('/api/v1/regimes/export?index=NIFTY').text
    assert csv_text.splitlines()[0].startswith('id,index,horizon,mode,assessed_at') and 'PENDING' in csv_text
    method = client.get('/api/v1/regimes/method').json()
    assert method['rules']['sideways_band_sigma'] == 0.5 and 'not probabilities' in method['definitions']['direction_scores']
    for q in ['overview?index=FAKE', 'assessments?horizon=WEEKLY', 'assessments?mode=PAPER', 'assessments?limit=0', 'performance?index=X']:
        assert client.get('/api/v1/regimes/' + q).status_code == 422, q
    paths = client.get('/openapi.json').json()['paths']
    assert all(set(ops) == {'get'} for p, ops in paths.items() if p.startswith('/api/v1/regimes'))
    # M6 adds paper execution under /strategy-lab and /execution; there is still no broker order or trade endpoint.
    assert not any(w in p for p in paths for w in ('order', 'trade'))
    health = client.get('/api/v1/health/sources').json()
    assert health['regime_engine']['rule_version'] == 'm4-rules-1.0'
    assert 'access_token' not in client.get('/api/v1/regimes/overview').text


def test_historical_validation_persists_once_and_reports_baselines(db, artifact, pairs):
    migrate(db)
    manifest, rows = artifact
    result, results = validate(db, Calendar(), manifest, rows, pairs)
    assert result['stored'] is True and result['parameters']['fitted_parameters'] == 'NONE'
    again, _ = validate(db, Calendar(), manifest, rows, pairs)
    assert again['stored'] is False and again['run_id'] == result['run_id']
    with db.connect() as con:
        n = con.execute(sa.select(sa.func.count()).select_from(assessments).where(assessments.c.mode == 'BACKTEST')).scalar()
        m = con.execute(sa.select(sa.func.count()).select_from(outcomes)).scalar()
        run = con.execute(sa.select(runs)).mappings().one()
    assert n == sum(len(v) for v in results.values()) and m > 0.98 * n
    s = run['summary']['NIFTY'][NEXT_SESSION]['direction']
    assert s['n'] > 1400 and 0 < s['accuracy'] < 1 and 'baseline_majority' in s and 'baseline_direction_persistence' in s
    assert set(s['calibration']) == set(DIRECTIONS) and s['evidence_diagnostics']
    assert run['summary']['BANKNIFTY'][MULTI_SESSION]['direction']['non_overlapping']['n'] > 100


def test_migration_0004_is_additive_and_reversible(tmp_path):
    bind = sa.create_engine('sqlite:///' + (tmp_path / 'm4.sqlite').as_posix())
    migrate(bind)
    tables = set(sa.inspect(bind).get_table_names())
    assert {'regime_assessments', 'regime_outcomes', 'regime_validation_runs', 'regime_session_bars', 'premium_observations', 'live_quote_snapshots'} <= tables
    config = Config()
    config.set_main_option('script_location', str(ROOT / 'backend/migrations'))
    with bind.begin() as con:
        config.attributes['connection'] = con
        command.downgrade(config, '0003_premium_intelligence')
    tables = set(sa.inspect(bind).get_table_names())
    assert not any(t.startswith('regime_') for t in tables) and 'premium_observations' in tables
    migrate(bind)
    assert 'regime_assessments' in sa.inspect(bind).get_table_names()


def test_m2_quotes_keep_exchange_day_ohlc_only_when_published():
    market = make_market()
    t = market.clock()
    token = market.spots['NIFTY']
    market.ingest([dict(instrument_token=token, last_price=25600.0, exchange_timestamp=t, ohlc=dict(open=25700.0, high=25750.0, low=25550.0, close=25800.6))])
    q = market.quotes[token]
    assert (q['open'], q['high'], q['low'], q['close']) == (25700.0, 25750.0, 25550.0, 25800.6)
    market.ingest([dict(instrument_token=token, last_price=25610.0, exchange_timestamp=t + timedelta(seconds=1))])
    assert market.quotes[token]['open'] is None and market.quotes[token]['close'] is None


def test_records_are_strict_json(hist, pairs):
    """PostgreSQL JSON rejects NaN/Infinity: every stored record must serialize strictly."""
    *_, cal, h = hist
    for index in ('NIFTY', 'BANKNIFTY'):
        for a, o in run_backtest(h, h, cal, pairs, index, start='2024-06-01', end='2024-09-30'):
            json.dumps(a, allow_nan=False)
            if o:
                json.dumps(o, allow_nan=False)


@pytest.fixture
def pg_scratch():
    """Optional PostgreSQL run: M3_TEST_DATABASE_URL must name a disposable *scratch* database."""
    import os
    from backend.import_archive import import_archive
    from backend.db import metadata
    url = os.getenv('M3_TEST_DATABASE_URL')
    if not url or 'scratch' not in url.rsplit('/', 1)[-1]:
        pytest.skip('Set M3_TEST_DATABASE_URL to a scratch PostgreSQL database to run storage tests on PostgreSQL')
    bind = sa.create_engine(url)
    import_archive(ARCHIVE, bind)
    yield bind
    with bind.begin() as con:
        metadata.drop_all(con)
        con.execute(sa.text('DROP TABLE IF EXISTS alembic_version'))
    bind.dispose()


def test_postgresql_validation_and_live_storage(pg_scratch, artifact, pairs):
    manifest, rows = artifact
    result, results = validate(pg_scratch, Calendar(), manifest, rows, pairs)
    assert result['stored'] is True
    now = datetime(2026, 11, 23, 5, 0, 5, tzinfo=UTC)
    market, premium, service = live_stack(pg_scratch, now)
    oi_ticks(market, now, lambda r: 1000.0 + float(r['strike']) / 10 if r['instrument_type'] == 'PE' else 900.0)
    service.tick()
    assert service.error_code is None and service.storage_error is None
    with pg_scratch.connect() as con:
        live = con.execute(sa.select(sa.func.count()).select_from(assessments).where(assessments.c.mode == 'LIVE')).scalar()
        back = con.execute(sa.select(sa.func.count()).select_from(assessments).where(assessments.c.mode == 'BACKTEST')).scalar()
        bar = con.execute(sa.select(session_bars).where(session_bars.c.index_symbol == 'NIFTY', session_bars.c.session_date == date(2026, 11, 20))).mappings().one()
        typed = con.execute(sa.select(assessments.c.assessed_at, assessments.c.bullish_score).where(assessments.c.mode == 'LIVE').limit(1)).first()
    assert live == 6 and back == sum(len(v) for v in results.values())
    assert bar['close_status'] == 'OFFICIAL' and float(bar['close']) == 25800.6
    assert typed.assessed_at.tzinfo is not None
    over = service.overview('NIFTY')
    assert service.performance('NIFTY')['status'] == 'READY' and over['learning']['LIVE']['NEXT_SESSION']['assessments'] == 1


def test_insufficient_daily_call_is_rechecked_after_login(db):
    now = datetime(2026, 11, 23, 5, 1, 5, tzinfo=UTC)               # 10:31 IST, inside the 10:30 slot
    market, premium, service = live_stack(db, now)
    market.stream_status = 'DISCONNECTED'
    service.tick()
    first = service.stored_latest('NIFTY', NEXT_SESSION)
    assert first['direction'] == INSUFFICIENT and 'NO_LIVE_INDEX_PRICE_DURING_SESSION' in first['insufficient_reasons']
    later = now + timedelta(minutes=5)                                # same 30-minute slot
    market.clock.now = later
    market.stream_status = 'CONNECTED'
    tick_all(market, {'NIFTY': 25611.7, 'BANKNIFTY': 63425.9}, when=later)
    with_index_ohlc(market, later, {'NIFTY': 25611.7, 'BANKNIFTY': 63425.9}, {'NIFTY': 25800.6, 'BANKNIFTY': 64635.2})
    service.tick()
    again = service.stored_latest('NIFTY', NEXT_SESSION)
    assert again['assessed_at'] == later.isoformat() and again['direction'] != INSUFFICIENT
    with db.connect() as con:
        n = con.execute(sa.select(sa.func.count()).select_from(assessments).where(assessments.c.horizon == NEXT_SESSION, assessments.c.index_symbol == 'NIFTY')).scalar()
    assert n == 2
    service.tick()                                                    # same 5-minute slot: nothing new
    with db.connect() as con:
        assert con.execute(sa.select(sa.func.count()).select_from(assessments).where(assessments.c.horizon == NEXT_SESSION, assessments.c.index_symbol == 'NIFTY')).scalar() == 2


def test_window_oi_accepts_quiet_contracts_from_this_session_only(db):
    now = datetime(2026, 11, 23, 5, 0, 5, tzinfo=UTC)
    market, premium, service = live_stack(db, now)
    oi_ticks(market, now, lambda r: 500.0)
    later = now + timedelta(minutes=3)
    market.clock.now = later
    tick_all(market, {'NIFTY': 25611.7, 'BANKNIFTY': 63425.9}, when=later)
    oi_ticks(market, later, lambda r: 500.0)            # full-mode option ticks always carry OI
    with market.lock:
        _, rows, _ = service.window('NIFTY')
        quiet = rows[0][1]['CE']
        market.quotes[quiet]['exchange_ts'] = (now - timedelta(minutes=40)).isoformat()   # quiet since 09:50 IST
        market.quotes[quiet]['received_at'] = (now - timedelta(minutes=40)).isoformat()
    w = service.live_window_oi('NIFTY')
    assert w['status'] == 'OK' and w['oldest'] == (now - timedelta(minutes=40)).isoformat() and w['window_strikes'] == len(rows)
    with market.lock:
        market.quotes[quiet]['exchange_ts'] = datetime(2026, 11, 20, 9, 59, tzinfo=UTC).isoformat()   # previous session
    assert service.live_window_oi('NIFTY')['status'] == 'WINDOW_OI_INCOMPLETE'
    market.stream_status = 'DISCONNECTED'
    assert service.live_window_oi('NIFTY')['status'] == 'FEED_NOT_CONNECTED'
