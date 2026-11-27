"""M3 premium intelligence tests. Market inputs are TEST_FIXTURE / SIMULATED; history is the real Gate B archive."""
import csv
import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from backend.db import ROOT, migrate
from backend.kite_adapter import Settings, CALLBACK
from backend.main import create_app
from backend.market_data import MarketService
from backend.premium_engine import PremiumEngine, series_metrics, ROLLING, FIXED, comparability
from backend.premium_history import (HistoryStore, boundary, sample, summarize, compare, coverage_qualified, parse_pair,
                                     reconcile_key, LOW_SAMPLE, RANK_MIN, TAIL_MIN, WINDOWS, FAMILIES, METRICS)
from backend.premium_storage import observations
from backend.tests.test_foundation import db  # noqa: F401  (imports the real archive into a temp SQLite DB)

ARCHIVE = ROOT / 'reports/backfill_5y'
UTC = timezone.utc
NIFTY_EXPIRIES = ['2026-11-23', '2026-12-01', '2026-12-29', '2027-01-26']
BANK_EXPIRIES = ['2026-11-23', '2026-12-29']
TIME_VALUE = {'2026-11-23': 80.0, '2026-12-01': 190.0, '2026-12-29': 420.0, '2027-01-26': 600.0}


class Clock:
    def __init__(self, now): self.now = now
    def __call__(self): return self.now


class Broker:
    def login_url(self): return 'https://kite.zerodha.com/connect/login?v=3&api_key=TEST_FIXTURE'
    def exchange(self, token): pass
    def clear(self): pass
    def quote(self, keys): return {}
    # Paper orders need the same Kite basket margin as Real: a fixed TEST_FIXTURE margin per call.
    required = 120000.0
    def margins(self, segment): return {'net': 0.0, 'available': {}, 'utilised': {}}
    def basket_margins(self, orders, consider_positions=True): return {'initial': {'total': self.required * 1.5}, 'final': {'total': self.required}}


def price(spot, strike, leg, expiry):
    intrinsic = max(spot - strike, 0) if leg == 'CE' else max(strike - spot, 0)
    return round(intrinsic + max(5.0, TIME_VALUE[expiry] - 0.4 * abs(spot - strike)), 2)


def master():
    rows = [dict(instrument_token=256265, exchange='NSE', tradingsymbol='NIFTY 50', name='NIFTY 50', instrument_type='EQ', segment='INDICES'),
            dict(instrument_token=260105, exchange='NSE', tradingsymbol='NIFTY BANK', name='NIFTY BANK', instrument_type='EQ', segment='INDICES')]
    token = 1000
    for name, expiries, strikes in [('NIFTY', NIFTY_EXPIRIES, range(25400, 25901, 50)), ('BANKNIFTY', BANK_EXPIRIES, range(63000, 64001, 100))]:
        for expiry in expiries:
            for strike in strikes:
                for leg in ('CE', 'PE'):
                    rows.append(dict(instrument_token=token, exchange='NFO', segment='NFO-OPT', name=name, tradingsymbol=f'{name}{expiry}{strike}{leg}',
                                     expiry=expiry, strike=float(strike), instrument_type=leg, lot_size=65, tick_size=0.05))
                    token += 1
    return rows


def tick_all(m, spots, when=None, skip=(), stale=None):
    """TEST_FIXTURE ticks for every contract at the given spot levels; `stale` maps token -> exchange time."""
    when = when or m.clock()
    ticks = []
    for index, token in m.spots.items():
        ticks.append(dict(instrument_token=token, last_price=spots[index], exchange_timestamp=when))
    for token, r in m.contracts.items():
        if r.get('segment') != 'NFO-OPT' or token in skip:
            continue
        ltp = price(spots[r['name']], float(r['strike']), r['instrument_type'], r['expiry'])
        ts = (stale or {}).get(token, when)
        ticks.append(dict(instrument_token=token, last_price=ltp, exchange_timestamp=ts, last_trade_time=ts,
                          depth={'buy': [{'price': round(ltp - 0.05, 2), 'quantity': 75}], 'sell': [{'price': round(ltp + 0.05, 2), 'quantity': 75}]}))
    m.ingest(ticks)


def make_market(now=datetime(2026, 11, 23, 5, 0, 5, tzinfo=UTC), spots=None):
    settings = Settings({'KITE_ENABLED': 'true', 'KITE_API_KEY': 'TEST_FIXTURE', 'KITE_API_SECRET': 'TEST_FIXTURE', 'KITE_REDIRECT_URL': CALLBACK})
    m = MarketService(settings=settings, adapter=Broker(), clock=Clock(now))
    m.load_master(master())
    m.authenticated, m.stream_status, m.session_status = True, 'CONNECTED', 'AUTHENTICATED'
    tick_all(m, spots or {'NIFTY': 25611.7, 'BANKNIFTY': 63425.9})
    return m


def token_for(m, index, expiry, strike, leg):
    return next(t for t, r in m.contracts.items() if r.get('name') == index and r.get('expiry') == expiry and float(r['strike']) == strike and r['instrument_type'] == leg)


@pytest.fixture
def market():
    return make_market()


@pytest.fixture
def pg(tmp_path):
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


def csv_rows(name):
    return list(csv.DictReader((ARCHIVE / name).open(encoding='utf-8-sig')))


# ---------- live premiums, DTE and expiry matching ----------

def test_tracked_expiries_roles_and_comparability(market):
    engine = PremiumEngine(market)
    with market.lock:
        nifty = engine.tracked('NIFTY')
        bank = engine.tracked('BANKNIFTY')
    assert [(e['expiry'], e['trading_dte'], e['expiry_family'], e['roles']) for e in nifty] == [
        ('2026-11-23', 0, 'monthly', ['NEAREST_LISTED', 'SELECTED']), ('2026-12-01', 5, 'weekly', ['NEAREST_AFTER_TODAY'])]
    assert [comparability('NIFTY', e) for e in nifty] == ['ZERO_DTE_NO_BENCHMARK', 'COMPARABLE']
    assert [comparability('BANKNIFTY', e) for e in bank] == ['NO_VALIDATED_HISTORY', 'NO_VALIDATED_HISTORY']
    # A later expiry is never treated as the historical nearest-expiry sample.
    assert comparability('NIFTY', dict(nifty[1], roles=['SELECTED'])) == 'NOT_NEAREST_EXPIRY'
    assert comparability('NIFTY', dict(nifty[1], trading_dte=None)) == 'CALENDAR_UNVERIFIED'
    assert comparability('NIFTY', dict(nifty[1], trading_dte=6)) == 'DTE_OUT_OF_RANGE'


def test_live_atm_premiums_normalized_with_decimal_math(market):
    engine = PremiumEngine(market)
    with market.lock:
        info = engine.tracked('NIFTY')[1]
        obs = engine.observe('NIFTY', info, ROLLING)
    assert obs['status'] == 'VALID' and obs['reasons'] == [] and obs['warnings'] == []
    assert obs['strike'] == 25600.0 and obs['atm_distance_points'] == Decimal('11.7')
    ce, pe = Decimal(str(price(25611.7, 25600, 'CE', '2026-12-01'))), Decimal(str(price(25611.7, 25600, 'PE', '2026-12-01')))
    assert obs['ce']['ltp'] == ce and obs['pe']['ltp'] == pe and obs['straddle_points'] == ce + pe
    spot = Decimal('25611.7')
    assert obs['ce_pct_spot'] == (100 * ce / spot).quantize(Decimal('1e-12'))
    assert obs['straddle_pct_spot'] == (100 * (ce + pe) / spot).quantize(Decimal('1e-12'))
    assert obs['quote_skew_seconds'] == 0
    # Exact tie between listed strikes selects the lower strike, as in Gate B and M2.
    tick_all(market, {'NIFTY': 25625.0, 'BANKNIFTY': 63450.0})
    with market.lock:
        assert engine.observe('NIFTY', info, ROLLING)['strike'] == 25600.0
        assert engine.observe('BANKNIFTY', engine.tracked('BANKNIFTY')[0], ROLLING)['strike'] == 63400.0


def test_stale_skew_and_missing_legs_are_invalid_not_filled(market):
    engine = PremiumEngine(market)
    now = market.clock()
    with market.lock:
        info = engine.tracked('NIFTY')[1]
    ce = token_for(market, 'NIFTY', '2026-12-01', 25600.0, 'CE')
    pe = token_for(market, 'NIFTY', '2026-12-01', 25600.0, 'PE')
    # A fresh packet whose exchange time trails the others by 4s breaches the 3s skew limit.
    market.ingest([dict(instrument_token=ce, last_price=200.0, exchange_timestamp=now + timedelta(seconds=4))])
    with market.lock:
        obs = engine.observe('NIFTY', info, ROLLING)
    assert obs['status'] == 'INVALID' and 'QUOTE_SKEW_EXCEEDED' in obs['reasons']
    assert obs['straddle_points'] is None and obs['straddle_pct_spot'] is None
    # Missing put quote: no fallback to another strike or carried-forward price.
    del market.quotes[pe]
    with market.lock:
        obs = engine.observe('NIFTY', info, ROLLING)
    assert 'PE_QUOTE_UNAVAILABLE' in obs['reasons'] and obs['strike'] == 25600.0 and obs['pe'].get('ltp') is None
    # Exchange time older than the freshness limit.
    market.clock.now = now + timedelta(seconds=30)
    tick_all(market, {'NIFTY': 25611.7, 'BANKNIFTY': 63425.9}, stale={pe: now})
    with market.lock:
        obs = engine.observe('NIFTY', info, ROLLING)
    assert obs['status'] == 'INVALID' and 'PE_DELAYED' in obs['reasons']
    # Depth that does not contain the LTP is flagged but does not invent a different price.
    market.ingest([dict(instrument_token=pe, last_price=150.0, exchange_timestamp=market.clock(), depth={'buy': [{'price': 160.0, 'quantity': 1}], 'sell': [{'price': 161.0, 'quantity': 1}]})])
    with market.lock:
        obs = engine.observe('NIFTY', info, ROLLING)
    assert obs['status'] == 'VALID' and 'PE_LTP_OUTSIDE_BID_ASK' in obs['warnings'] and obs['pe']['ltp'] == Decimal('150.0')
    # One tick beyond the ask is within tolerance and is not flagged.
    market.ingest([dict(instrument_token=pe, last_price=161.05, exchange_timestamp=market.clock(), depth={'buy': [{'price': 160.0, 'quantity': 1}], 'sell': [{'price': 161.0, 'quantity': 1}]})])
    with market.lock:
        obs = engine.observe('NIFTY', info, ROLLING)
    assert 'PE_LTP_OUTSIDE_BID_ASK' not in obs['warnings']


def test_feed_and_session_states_block_observations(market):
    engine = PremiumEngine(market)
    with market.lock:
        info = engine.tracked('NIFTY')[1]
    market.clock.now = datetime(2026, 11, 23, 10, 5, tzinfo=UTC)  # 15:35 IST, after the close
    with market.lock:
        assert engine.observe('NIFTY', info, ROLLING)['reasons'] == ['MARKET_CLOSED']
    engine.cycle()
    assert engine.recorded == {}
    market.clock.now = datetime(2026, 11, 23, 5, 0, 5, tzinfo=UTC)
    market.disconnect()
    with market.lock:
        assert engine.observe('NIFTY', info, ROLLING)['reasons'][0] == 'FEED_DISCONNECTED'
    engine.cycle()
    assert engine.recorded == {}
    market.disconnect(expired=True)
    with market.lock:
        assert engine.observe('NIFTY', info, ROLLING)['reasons'][0] == 'FEED_AUTH_EXPIRED'


# ---------- minute recording, rolling ATM vs fixed strike ----------

def run_session(market, engine):
    """Five TEST_FIXTURE minutes: ATM moves 25600 -> 25700, one minute without a valid sample, then recovery."""
    t0 = datetime(2026, 11, 23, 5, 0, 5, tzinfo=UTC)
    plan = [(t0, 25611.7, None), (t0 + timedelta(minutes=1), 25680.0, None), (t0 + timedelta(minutes=2), 25690.0, 'stale'),
            (t0 + timedelta(minutes=3), 25702.0, None), (t0 + timedelta(minutes=4), 25640.0, None)]
    for when, spot, mode in plan:
        market.clock.now = when
        if mode == 'stale':
            # Spot ticks stop: the spot quote ages past the freshness limit for the whole minute.
            market.ingest([dict(instrument_token=market.spots['NIFTY'], last_price=spot, exchange_timestamp=when - timedelta(seconds=40))])
            stamp_before = when - timedelta(seconds=40)
            tick_options_only(market, spot, when)
            engine.cycle()
            market.clock.now = when + timedelta(seconds=50)
            engine.cycle()
            assert market.quotes[market.spots['NIFTY']]['exchange_ts'] == stamp_before.isoformat()
        else:
            tick_all(market, {'NIFTY': spot, 'BANKNIFTY': 63425.9}, when=when)
            engine.cycle()
            engine.cycle()  # same minute: no duplicate row
    return t0


def tick_options_only(market, spot, when):
    ticks = []
    for token, r in market.contracts.items():
        if r.get('segment') == 'NFO-OPT' and r['name'] == 'NIFTY':
            ltp = price(spot, float(r['strike']), r['instrument_type'], r['expiry'])
            ticks.append(dict(instrument_token=token, last_price=ltp, exchange_timestamp=when, depth={'buy': [{'price': ltp - 0.05, 'quantity': 1}], 'sell': [{'price': ltp + 0.05, 'quantity': 1}]}))
    market.ingest(ticks)


def test_minute_series_rolling_vs_fixed_and_restart_restore(db, market):
    migrate(db)
    engine = PremiumEngine(market, db)
    t0 = run_session(market, engine)
    session = date(2026, 11, 23)
    rolling = engine.rows(session, 'NIFTY', '2026-12-01', ROLLING)
    fixed = engine.rows(session, 'NIFTY', '2026-12-01', FIXED)
    assert len(rolling) == len(fixed) == 5
    assert [r['status'] for r in rolling] == ['VALID', 'VALID', 'INVALID', 'VALID', 'VALID']
    assert 'SPOT_STALE' in rolling[2]['reasons'] and 'QUOTE_SKEW_EXCEEDED' in rolling[2]['reasons']
    assert rolling[2]['straddle_pct_spot'] is None and rolling[2]['minute'] == (t0 + timedelta(minutes=2)).replace(second=0).isoformat()
    assert [r['strike'] for r in rolling] == [25600.0, 25700.0, 25700.0, 25700.0, 25650.0]
    assert {r['strike'] for r in fixed} == {25600.0}
    # Fixed contracts accumulate intrinsic value as spot rises; rolling ATM stays near-the-money.
    assert fixed[1]['ce_ltp'] == price(25680.0, 25600, 'CE', '2026-12-01')
    assert rolling[1]['ce_ltp'] == price(25680.0, 25700, 'CE', '2026-12-01')
    for r in rolling + fixed:
        if r['status'] == 'VALID':
            assert r['straddle_points'] == pytest.approx(r['ce_ltp'] + r['pe_ltp'])
            assert r['straddle_pct_spot'] == pytest.approx(100 * r['straddle_points'] / r['spot'], abs=1e-11)
    metrics = series_metrics(rolling, ROLLING)
    assert metrics['coverage'] == dict(rows=5, valid=4, invalid=1, first_minute=rolling[0]['minute'], last_minute=rolling[-1]['minute'], expected_minutes=5, missing_minutes=0)
    assert [(c['from_strike'], c['to_strike']) for c in metrics['strike_changes']] == [(25600.0, 25700.0), (25700.0, 25650.0)]
    assert metrics['since_first']['straddle_pct_spot']['change'] == pytest.approx(rolling[4]['straddle_pct_spot'] - rolling[0]['straddle_pct_spot'])
    assert all(l['status'] == 'INSUFFICIENT_OBSERVATIONS' for l in metrics['lookbacks'] if l['minutes'] >= 5)
    fm = series_metrics(fixed, FIXED)
    assert fm['primary_metric'] == 'straddle_points' and fm['strike_changes'] == []
    assert fm['direction'] in ('EXPANSION', 'CONTRACTION', 'UNCHANGED')
    with db.connect() as con:
        stored = con.execute(sa.select(sa.func.count()).select_from(observations)).scalar()
        assert stored == 4 * 2 * 5  # 4 tracked expiries (2 per index) x 2 bases x 5 minutes; exactly one row per minute
    # Restart: a new engine restores the fixed-strike anchor and the stored series instead of re-anchoring.
    tick_all(market, {'NIFTY': 25840.0, 'BANKNIFTY': 63425.9}, when=market.clock())
    restarted = PremiumEngine(market, db)
    restarted.anchor_for((session, 'NIFTY', '2026-12-01'))
    assert restarted.anchors[(session, 'NIFTY', '2026-12-01')][0] == 25600.0
    assert restarted.rows(session, 'NIFTY', '2026-12-01', FIXED) == fixed
    with market.lock:
        assert {token_for(market, 'NIFTY', '2026-12-01', 25600.0, leg) for leg in ('CE', 'PE')} <= restarted.desired_tokens()


def test_bank_nifty_and_zero_dte_series_are_recorded_without_history(db, market):
    migrate(db)
    engine = PremiumEngine(market, db)
    engine.cycle()
    session = date(2026, 11, 23)
    with db.connect() as con:
        rows = con.execute(sa.select(observations.c.index_symbol, observations.c.expiry, observations.c.basis, observations.c.trading_dte, observations.c.status)).all()
    assert sorted((r.index_symbol, str(r.expiry), r.basis, r.trading_dte, r.status) for r in rows) == sorted([
        ('NIFTY', '2026-11-23', ROLLING, 0, 'VALID'), ('NIFTY', '2026-11-23', FIXED, 0, 'VALID'),
        ('NIFTY', '2026-12-01', ROLLING, 5, 'VALID'), ('NIFTY', '2026-12-01', FIXED, 5, 'VALID'),
        ('BANKNIFTY', '2026-11-23', ROLLING, 0, 'VALID'), ('BANKNIFTY', '2026-11-23', FIXED, 0, 'VALID'),
        ('BANKNIFTY', '2026-12-29', ROLLING, 24, 'VALID'), ('BANKNIFTY', '2026-12-29', FIXED, 24, 'VALID')])
    over = engine.overview('BANKNIFTY')
    assert over['history']['status'] == 'NOT_AVAILABLE'
    assert all(e['comparison']['status'] == 'NOT_COMPARABLE' and e['comparison']['cells'] == [] for e in over['expiries'])
    zero = next(e for e in engine.overview('NIFTY')['expiries'] if e['trading_dte'] == 0)
    assert zero['comparison']['reason'] == 'ZERO_DTE_NO_BENCHMARK' and zero['comparison']['cells'] == []
    assert zero['intraday']['rolling']['coverage']['valid'] == 1


def test_expiry_rollover_starts_new_series_without_splicing(db, market):
    migrate(db)
    engine = PremiumEngine(market, db)
    engine.cycle()
    # Next trading day (24 Nov is a holiday): 23 Nov contracts expired, 1 Dec is now nearest with 4 trading DTE.
    market.clock.now = datetime(2026, 11, 25, 4, 0, 5, tzinfo=UTC)
    market.load_master(master())
    market.roll()
    tick_all(market, {'NIFTY': 25700.0, 'BANKNIFTY': 63500.0})
    engine.cycle()
    assert market.selected['NIFTY'] == '2026-12-01' and 'Expired 2026-11-23' in market.roll_context['NIFTY']
    with market.lock:
        tracked = engine.tracked('NIFTY')
    assert [(e['expiry'], e['trading_dte'], e['roles']) for e in tracked] == [('2026-12-01', 4, ['NEAREST_LISTED', 'NEAREST_AFTER_TODAY', 'SELECTED'])]
    today = engine.intraday('NIFTY', '2026-12-01', date(2026, 11, 25))
    yesterday = engine.intraday('NIFTY', '2026-12-01', date(2026, 11, 23))
    assert [len(s['rows']) for s in today['series']] == [1, 1] and [len(s['rows']) for s in yesterday['series']] == [1, 1]
    assert today['anchor']['strike'] == 25700.0 and today['series'][0]['rows'][0]['trading_dte'] == 4
    assert yesterday['series'][0]['rows'][0]['trading_dte'] == 5  # separate session and DTE, never merged
    assert engine.intraday('NIFTY', '2026-11-23', date(2026, 11, 25))['status'] == 'NO_OBSERVATIONS'


def test_subscription_provider_feeds_existing_collector(market, monkeypatch):
    monkeypatch.setattr('backend.market_data.on_reactor', lambda action: action())
    engine = PremiumEngine(market).attach()
    subscribed = []

    class Ticker:
        MODE_FULL = 'full'
        def subscribe(self, tokens): subscribed.extend(tokens)
        def set_mode(self, mode, tokens): pass
        def unsubscribe(self, tokens): pass
    market.ticker = Ticker()
    market.reconcile()
    wanted = {token_for(market, 'NIFTY', '2026-12-01', float(s), leg) for s in range(25500, 25701, 50) for leg in ('CE', 'PE')}
    assert wanted <= set(subscribed)  # next-expiry ATM±2 is added to the single M2 ticker
    assert token_for(market, 'NIFTY', '2026-12-01', 25450.0, 'CE') not in subscribed
    assert market.spots['NIFTY'] in subscribed and len(market.extensions) == 1
    PremiumEngine(market).attach()
    assert len(market.extensions) == 1  # re-attaching replaces, never duplicates, the hook


def test_engine_failure_does_not_stop_collector(market, monkeypatch):
    engine = PremiumEngine(market).attach()
    monkeypatch.setattr(engine, 'observe', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('TEST_FIXTURE')))
    engine.cycle()
    assert engine.error_code == 'M3_RUNTIMEERROR' and market.authenticated


def test_series_metrics_lookbacks_never_interpolate():
    base = datetime(2026, 11, 23, 4, 0, tzinfo=UTC)
    def row(minute, value, status='VALID', strike=25600.0):
        return dict(minute=(base + timedelta(minutes=minute)).isoformat(), status=status, strike=strike, straddle_pct_spot=value,
                    ce_pct_spot=value / 2 if value else None, pe_pct_spot=value / 2 if value else None)
    rows = [row(0, 1.0), row(1, 1.1), row(2, None, 'INVALID')] + [row(m, 1.0 + m / 100) for m in range(3, 20)] + [row(40, 1.5), row(61, 1.2)]
    m = series_metrics(rows, ROLLING)
    lookbacks = {l['minutes']: l for l in m['lookbacks']}
    assert lookbacks[5]['status'] == 'INSUFFICIENT_OBSERVATIONS'   # 56-minute target has no row within 2 minutes
    assert lookbacks[60]['status'] == 'OK' and lookbacks[60]['changes']['straddle_pct_spot']['from_minute'] == rows[1]['minute']
    assert lookbacks[30]['status'] == 'INSUFFICIENT_OBSERVATIONS'
    assert m['coverage']['missing_minutes'] == 62 - len(rows)
    assert m['high']['value'] == 1.5 and m['low']['value'] == 1.0 and m['direction'] == 'EXPANSION'
    assert series_metrics([row(0, None, 'INVALID')], ROLLING)['status'] == 'NO_VALID_OBSERVATIONS'


# ---------- historical comparison and reconciliation ----------

def test_recomputed_benchmarks_match_published_gate_b_rows_exactly():
    pairs = [parse_pair(r) for r in csv_rows('atm_pairs_5y.csv')]
    published = csv_rows('dte_benchmarks.csv')
    assert len(pairs) == 1231 and len(published) == 180
    for r in published:
        stats, values = summarize(sample(pairs, date.fromisoformat(r['asof_date']), r['window'], int(r['dte']), r['family']), r['metric'])
        assert reconcile_key(r, stats) == [], (r['window'], r['dte'], r['family'], r['metric'])
        for field in ('mean', 'median', 'stddev', 'minimum', 'maximum', 'p10', 'p25', 'p50', 'p75', 'p90', 'p95'):
            assert stats[field] == (float(r[field]) if r[field] else None)  # bit-identical, not approximate
        assert len(values) == int(r['n_valid'])


def test_reproduces_gate_b_premium_anomalies_ranks_and_deviations():
    pairs = [parse_pair(r) for r in csv_rows('atm_pairs_5y.csv')]
    coverage = csv_rows('coverage_by_date.csv')
    rows = csv_rows('premium_anomalies.csv')
    checked = ranked = 0
    for r in rows:
        if r['status'] == 'UNAVAILABLE' and not r.get('window'):
            continue  # as-of session without an ATM pair: Gate B reports no comparison
        asof = date.fromisoformat(r['asof_date'])
        stats, values = summarize(sample(pairs, asof, r['window'], int(r['dte']), r['family']), r['metric'])
        stats.update(coverage_quality='QUALIFIED' if coverage_qualified(coverage, asof, r['window']) else 'PARTIAL', quality=None)
        result = compare(stats, values, float(r['current_pct']), reconciled=True)
        assert stats['n_valid'] == int(r['history_n'])
        expected_dev = float(r['deviation_pct']) if r['deviation_pct'] else None
        expected_rank = float(r['percentile_rank']) if r['percentile_rank'] else None
        assert result['deviation_from_mean_pct'] == pytest.approx(expected_dev, rel=1e-12) if expected_dev is not None else result['deviation_from_mean_pct'] is None
        assert result['percentile_rank'] == pytest.approx(expected_rank, rel=1e-12) if expected_rank is not None else result['percentile_rank'] is None
        checked += 1
        ranked += expected_rank is not None
    assert checked == 120 and ranked > 40


def test_sample_rules_match_gate_b_config():
    config = json.loads((ROOT / 'configs/backfill.json').read_text())
    assert [LOW_SAMPLE, RANK_MIN, TAIL_MIN] == config['sample_limits']
    assert boundary(date(2026, 11, 20), '5Y') == date(2021, 11, 20) and boundary(date(2026, 11, 20), '4W') == date(2026, 10, 23)
    assert boundary(date(2024, 5, 31), '3M') == date(2024, 2, 29)


def test_history_store_reconciles_all_keys_from_database(db):
    snapshot = HistoryStore(db).current()
    summary = snapshot.reconciliation()
    assert summary['status'] == 'MATCHED' and summary['matched'] == summary['keys'] == 180 and summary['validated_pairs'] == 1231
    assert summary['as_of'] == '2026-11-20' and summary['failed'] == []
    # A tampered summary fails closed: stats remain visible, the empirical rank is withheld.
    key = snapshot.keys[('5Y', 3, 'all_nearest', 'straddle_pct_spot')]
    key['reconciled'] = False
    cell = snapshot.compare(3, 'all_nearest', 'straddle_pct_spot', 1.0)[0]
    assert cell['percentile_rank'] is None and 'RECONCILIATION_FAILED' in cell['suppressed_reasons'] and cell['deviation_from_mean_pct'] is not None


def test_live_comparison_matches_dte_family_windows_and_gate_b_suppression(db, market):
    client = TestClient(create_app(db, market))
    over = client.get('/api/v1/premiums/overview?index=NIFTY').json()
    assert over['default_expiry'] == '2026-12-01' and over['history']['reconciliation'] == 'MATCHED'
    entry = next(e for e in over['expiries'] if e['expiry'] == '2026-12-01')
    comparison = entry['comparison']
    assert comparison['status'] == 'INDICATIVE_INTRADAY_VS_EOD' and comparison['source'] == 'LIVE'
    assert comparison['observation_basis'] == 'LIVE_LTP_INTRADAY' and 'Indicative' in comparison['label']
    assert comparison['families'] == ['weekly', 'all_nearest'] and len(comparison['cells']) == 2 * 3 * 4
    current = entry['rolling']['straddle_pct_spot']
    cells = {(c['family'], c['window'], c['metric']): c for c in comparison['cells']}
    pairs = [r for r in csv_rows('atm_pairs_5y.csv') if r['dte'] == '5' and '2021-11-20' <= r['trade_date'] < '2026-11-20']
    values = [float(r['straddle_pct_spot']) for r in pairs]
    five = cells['all_nearest', '5Y', 'straddle_pct_spot']
    assert five['n_valid'] == len(values) == 195 and five['trading_dte'] == 5 and five['status'] == 'AVAILABLE'
    assert five['percentile_rank'] == pytest.approx(100 * sum(v <= current for v in values) / 195)
    assert five['deviation_from_mean_pct'] == pytest.approx(100 * (current / five['mean'] - 1))
    weekly = cells['weekly', '5Y', 'straddle_pct_spot']
    weekly_values = [float(r['straddle_pct_spot']) for r in pairs if r['family'] == 'weekly']
    assert weekly['n_valid'] == len(weekly_values) and weekly['percentile_rank'] == pytest.approx(100 * sum(v <= current for v in weekly_values) / len(weekly_values))
    assert cells['all_nearest', '1Y', 'straddle_pct_spot']['status'] == 'AVAILABLE'       # n=38: rank allowed, no P95
    assert cells['all_nearest', '1Y', 'straddle_pct_spot']['p95'] is None
    three = cells['all_nearest', '3M', 'straddle_pct_spot']                               # n=9: deviation only
    assert three['status'] == 'DEVIATION_ONLY' and three['percentile_rank'] is None and 'SAMPLE_BELOW_20_FOR_RANK' in three['suppressed_reasons']
    four = cells['all_nearest', '4W', 'straddle_pct_spot']                                # PARTIAL coverage
    assert four['status'] == 'SUPPRESSED' and four['deviation_from_mean_pct'] is None and 'COVERAGE_PARTIAL' in four['suppressed_reasons']
    assert four['mean'] is not None  # published statistics stay visible, never removed
    # CE + PE components use their own distributions; tails are never added across legs.
    assert cells['all_nearest', '5Y', 'ce_pct_spot']['mean'] + cells['all_nearest', '5Y', 'pe_pct_spot']['mean'] == pytest.approx(five['mean'])
    zero = next(e for e in over['expiries'] if e['expiry'] == '2026-11-23')
    assert zero['comparison']['status'] == 'NOT_COMPARABLE' and zero['comparison']['reason'] == 'ZERO_DTE_NO_BENCHMARK'
    assert zero['rolling']['status'] == 'VALID'  # live 0-DTE premiums are still shown, just not compared


def test_non_expiry_day_matches_four_dte_and_after_close_uses_last_recorded(db):
    migrate(db)
    market = make_market(datetime(2026, 11, 25, 4, 0, 5, tzinfo=UTC), {'NIFTY': 25700.0, 'BANKNIFTY': 63500.0})
    client = TestClient(create_app(db, market))
    engine = client.app.state.premiums
    engine.cycle()
    entry = client.get('/api/v1/premiums/overview').json()['expiries'][0]
    assert entry['expiry'] == '2026-12-01' and entry['trading_dte'] == 4 and entry['comparability'] == 'COMPARABLE'
    assert {c['trading_dte'] for c in entry['comparison']['cells']} == {4}
    assert next(c for c in entry['comparison']['cells'] if c['family'] == 'all_nearest' and c['window'] == '5Y')['n_valid'] == 257
    market.clock.now = datetime(2026, 11, 25, 10, 15, tzinfo=UTC)   # 15:45 IST: market closed
    after = client.get('/api/v1/premiums/overview').json()['expiries'][0]
    assert after['rolling']['status'] == 'INVALID' and after['rolling']['reasons'] == ['MARKET_CLOSED']
    assert after['comparison']['source'] == 'LAST_RECORDED' and after['comparison']['observed_at'] == '2026-11-25T04:00:00+00:00'
    assert after['comparison']['status'] == 'INDICATIVE_INTRADAY_VS_EOD'


def test_api_contracts_validation_and_read_only_surface(db, market):
    client = TestClient(create_app(db, market))
    assert client.get('/api/v1/premiums/overview?index=BANKNIFTY').status_code == 200
    intraday = client.get('/api/v1/premiums/intraday?index=NIFTY&expiry=2026-12-01')
    assert intraday.status_code == 200 and intraday.json()['status'] == 'NO_OBSERVATIONS'
    dist = client.get('/api/v1/premiums/distribution?window=5Y&dte=3&family=all_nearest&metric=straddle_pct_spot').json()
    assert dist['status'] == 'HISTORICAL' and dist['reconciled'] and len(dist['observations']) == 260
    assert [o['value'] for o in dist['observations']] == sorted(o['value'] for o in dist['observations'])
    assert dist['stats']['mean'] == 1.1979014481296153
    assert client.get('/api/v1/premiums/distribution?index=BANKNIFTY&dte=3').json()['status'] == 'NOT_AVAILABLE'
    recon = client.get('/api/v1/premiums/reconciliation').json()
    assert recon['status'] == 'MATCHED' and recon['matched'] == 180
    for query in ['distribution?dte=0', 'distribution?dte=6', 'distribution?window=10Y&dte=3', 'overview?index=FAKE', 'intraday?expiry=bad', 'sessions?limit=0']:
        assert client.get('/api/v1/premiums/' + query).status_code == 422, query
    paths = client.get('/openapi.json').json()['paths']
    assert all(set(ops) == {'get'} for path, ops in paths.items() if path.startswith('/api/v1/premiums'))
    assert not any('order' in path or 'trade' in path for path in paths)
    health = client.get('/api/v1/health/sources').json()
    assert health['premium_engine']['engine_version'] == 'm3-premium-1.0'
    text = client.get('/api/v1/premiums/overview').text
    assert 'access_token' not in text and 'api_secret' not in text and 'api_key' not in text


def test_sessions_listing_after_recording(db, market):
    migrate(db)
    client = TestClient(create_app(db, market))
    client.app.state.premiums.cycle()
    listing = client.get('/api/v1/premiums/sessions?index=NIFTY').json()['sessions']
    assert {(s['expiry'], s['basis'], s['rows'], s['valid']) for s in listing} == {
        ('2026-11-23', ROLLING, 1, 1), ('2026-11-23', FIXED, 1, 1), ('2026-12-01', ROLLING, 1, 1), ('2026-12-01', FIXED, 1, 1)}


def test_postgresql_storage_restore_and_duplicate_minutes(pg):
    market = make_market()
    engine = PremiumEngine(market, pg)
    run_session(market, engine)
    session = date(2026, 11, 23)
    rows = engine.rows(session, 'NIFTY', '2026-12-01', ROLLING)
    assert [r['status'] for r in rows] == ['VALID', 'VALID', 'INVALID', 'VALID', 'VALID']
    restarted = PremiumEngine(market, pg)
    assert restarted.rows(session, 'NIFTY', '2026-12-01', ROLLING) == rows
    assert restarted.anchor_for((session, 'NIFTY', '2026-12-01'))[0] == 25600.0
    restarted.recorded.clear()
    market.clock.now = market.clock.now.replace(second=10)
    tick_all(market, {'NIFTY': 25640.0, 'BANKNIFTY': 63425.9})
    restarted.cycle()                      # same minute after a restart: unique constraint, no duplicate
    with pg.connect() as con:
        assert con.execute(sa.select(sa.func.count()).select_from(observations)).scalar() == 40
        typed = con.execute(sa.select(observations.c.straddle_pct_spot, observations.c.minute).where(observations.c.status == 'VALID').limit(1)).first()
    assert isinstance(typed.straddle_pct_spot, Decimal) and typed.minute.tzinfo is not None
    over = TestClient(create_app(pg, market, restarted)).get('/api/v1/premiums/overview').json()
    assert over['history']['reconciliation'] == 'MATCHED'
    listing = restarted.sessions('NIFTY')
    assert {(s['expiry'], s['basis'], s['rows'], s['valid']) for s in listing} >= {('2026-12-01', ROLLING, 5, 4), ('2026-12-01', FIXED, 5, 4)}


def test_migration_0003_is_additive_and_reversible(tmp_path):
    bind = sa.create_engine('sqlite:///' + (tmp_path / 'm3.sqlite').as_posix())
    migrate(bind)
    tables = set(sa.inspect(bind).get_table_names())
    assert {'premium_observations', 'live_quote_snapshots', 'premium_benchmarks'} <= tables
    config = Config()
    config.set_main_option('script_location', str(ROOT / 'backend/migrations'))
    with bind.begin() as con:
        config.attributes['connection'] = con
        command.downgrade(config, '0002_kite_live')
    tables = set(sa.inspect(bind).get_table_names())
    assert 'premium_observations' not in tables and {'live_quote_snapshots', 'premium_benchmarks'} <= tables
    migrate(bind)
    assert 'premium_observations' in sa.inspect(bind).get_table_names()
