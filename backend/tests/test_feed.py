"""M7 feed recorder: ticks -> 1-minute bars -> backtest API. All quotes are TEST_FIXTURE, never market data."""
import csv
import io
from datetime import datetime, timedelta, timezone
import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from backend.db import migrate
from backend.feed_recorder import FeedRecorder
from backend.feed_storage import feed_ticks
from backend.main import create_app
from backend.tests.test_foundation import db
from backend.tests.test_premiums import make_market, tick_all, token_for

UTC = timezone.utc
T0 = datetime(2026, 11, 23, 5, 0, 5, tzinfo=UTC)   # 10:30:05 IST


@pytest.fixture
def feed(db):
    m = make_market()
    app = create_app(db, m, feed=FeedRecorder(m, db, {'FEED_STRIKE_RADIUS': '2', 'FEED_EXPIRIES': '2'}))
    app.state.guard = lambda request: None
    return m, app.state.feed, app, TestClient(app)


def at(m, seconds):
    m.clock.now = T0 + timedelta(seconds=seconds)


def test_window_covers_spots_vix_and_two_expiries_and_stays_sticky(feed):
    m, rec, app, c = feed
    with m.lock:
        tokens = rec.desired_tokens()
    nifty = [m.contracts[t] for t in tokens if m.contracts.get(t, {}).get('name') == 'NIFTY']
    assert {r['expiry'] for r in nifty} == {'2026-11-23', '2026-12-01', '2026-12-29'}   # nearest two (0 DTE included) + next monthly
    assert sorted({float(r['strike']) for r in nifty}) == [25500.0, 25550.0, 25600.0, 25650.0, 25700.0]  # ATM 25600 ± 2
    assert set(m.spots.values()) <= tokens
    tick_all(m, {'NIFTY': 25811.7, 'BANKNIFTY': 63425.9})
    with m.lock:
        moved = rec.desired_tokens()
    strikes = {float(m.contracts[t]['strike']) for t in moved if m.contracts.get(t, {}).get('name') == 'NIFTY'}
    assert {25500.0, 25900.0} <= strikes                                              # old window kept, new one added


def test_ticks_fold_into_minute_bars_with_bid_ask_volume_and_oi(feed, db):
    m, rec, app, c = feed
    ce = token_for(m, 'NIFTY', '2026-12-01', 25600.0, 'CE')
    spot = m.spots['NIFTY']

    def tick(sec, px, vol, oi=1000):
        at(m, sec)
        m.ingest([dict(instrument_token=ce, last_price=px, volume_traded=vol, oi=oi, exchange_timestamp=m.clock(),
                       depth={'buy': [{'price': px - 0.1, 'quantity': 65}], 'sell': [{'price': px + 0.1, 'quantity': 65}]}),
                  dict(instrument_token=spot, last_price=25600 + px / 100, exchange_timestamp=m.clock())], stream=True)

    tick(0, 200.0, 1000)        # 10:30:05
    tick(20, 205.5, 1300)
    tick(40, 198.0, 1500, 1100)
    tick(60, 201.0, 1800)       # 10:31:05 -> new minute closes the 10:30 bar
    at(m, 62); rec.cycle()      # 10:31:07: 10:30 bar flushed, 10:31 still open
    tick(65, 202.0, 2100)
    at(m, 130); rec.cycle()     # 10:32:15: 10:31 bar flushed
    rows = c.get('/api/v1/feed/bars?session=2026-11-23&index=NIFTY&strike=25600&option_type=CE').json()['rows']
    bars = [r for r in rows if r['kind'] == 'CE']
    assert [b['minute'] for b in bars] == ['2026-11-23T05:00:00+00:00', '2026-11-23T05:01:00+00:00']
    b = bars[0]
    assert (b['open'], b['high'], b['low'], b['close'], b['ticks']) == (200.0, 205.5, 198.0, 198.0, 3)
    assert (b['bid'], b['ask'], b['oi'], b['volume'], b['volume_delta']) == (197.9, 198.1, 1100, 1500, None)
    assert bars[1]['volume_delta'] == 2100 - 1500 and bars[1]['tradingsymbol'].endswith('25600CE') and bars[1]['lot_size'] == 65
    assert any(r['kind'] == 'INDEX' for r in rows)
    late = rec.late_ticks
    at(m, 131)
    m.ingest([dict(instrument_token=ce, last_price=1.0, exchange_timestamp=T0 + timedelta(seconds=10))])   # older than last quote: collector rejects
    assert rec.late_ticks == late
    st = c.get('/api/v1/feed/status').json()
    assert st['enabled'] and st['bars_written'] == 4 and st['sessions'][0]['session_date'] == '2026-11-23' and st['sessions'][0]['instruments'] == 2
    text = c.get('/api/v1/feed/bars?session=2026-11-23&index=NIFTY&format=csv').text
    first = next(csv.DictReader(io.StringIO(text)))
    assert set(first) >= {'minute', 'tradingsymbol', 'open', 'close', 'bid', 'ask', 'volume_delta', 'oi'}
    assert c.get('/api/v1/health/sources').json()['feed_recorder']['bars_written'] == 4


def test_restart_rewrite_is_ignored_not_fatal(feed):
    m, rec, app, c = feed
    tok = m.spots['NIFTY']
    at(m, 0); m.ingest([dict(instrument_token=tok, last_price=25600.0, exchange_timestamp=m.clock())])
    at(m, 70); rec.cycle()
    rec2 = FeedRecorder(m, rec.db, {})
    rec2.on_tick(tok, dict(ltp=25601.0, exchange_ts=(T0).isoformat(), received_at=T0.isoformat()))
    rec2.cycle()                # same (minute, token) already stored: skipped, no exception
    assert rec2.error_code is None and len(rec.sessions()) == 1


def test_tick_archive_preserves_duplicate_and_late_packets_and_retries(tmp_path, monkeypatch):
    bind = sa.create_engine('sqlite:///' + (tmp_path / 'ticks.sqlite').as_posix())
    migrate(bind)
    m = make_market()
    app = create_app(bind, m)
    rec, c = app.state.feed, TestClient(app)
    token = m.spots['NIFTY']
    packet = dict(instrument_token=token, last_price=25601.0, exchange_timestamp=T0, last_trade_time=T0,
                  depth={'buy': [{'price': 25600.5, 'quantity': 65, 'orders': 2}]})
    m.ingest([packet, dict(packet)], stream=True)
    at(m, 61)
    m.ingest([dict(packet, exchange_timestamp=T0 - timedelta(seconds=1), last_price=25600.0)], stream=True)
    m.ingest([dict(packet, exchange_timestamp=m.clock(), last_price=25602.0)])
    assert m.ticks_rejected_old == 1

    def unavailable():
        raise sa.exc.OperationalError('insert', {}, RuntimeError('unavailable'))

    with monkeypatch.context() as patch:
        patch.setattr(rec.db, 'begin', unavailable)
        rec.flush_ticks()
    status = rec.status()['tick_archive']
    assert status['pending_ticks'] == 3 and status['error_code'] == 'TICK_STORAGE_UNAVAILABLE'

    rec.flush_ticks()
    rec.flush_ticks()
    status = c.get('/api/v1/feed/status').json()['tick_archive']
    assert status['ticks_written'] == 3 and status['pending_ticks'] == 0 and status['error_code'] is None
    with rec.db.connect() as con:
        assert con.scalar(sa.select(sa.func.count()).select_from(feed_ticks)) == 3

    url = f'/api/v1/feed/ticks?session=2026-11-23&instrument_token={token}&limit=2'
    first = c.get(url).json()
    assert [r['packet']['last_price'] for r in first['rows']] == [25601.0, 25601.0]
    row = first['rows'][0]
    assert row['packet']['depth'] == packet['depth'] and row['packet']['last_trade_time'] == T0.isoformat()
    assert row['received_at'] == row['exchange_ts'] == T0.isoformat() and row['kind'] == 'INDEX'
    second = c.get(url + f"&after_id={first['next_after_id']}").json()
    assert second['count'] == 1 and second['next_after_id'] is None
    assert second['rows'][0]['packet']['last_price'] == 25600.0
    assert second['rows'][0]['received_at'] == m.clock().isoformat()


def test_tick_archive_uses_receipt_session_when_kite_sends_zero_exchange_time(tmp_path):
    bind = sa.create_engine('sqlite:///' + (tmp_path / 'ticks.sqlite').as_posix())
    migrate(bind)
    market = make_market(T0)
    recorder = FeedRecorder(market, bind, {}).attach()
    token = token_for(market, 'NIFTY', '2026-12-01', 25600.0, 'CE')
    epoch = datetime.fromtimestamp(0, UTC)
    market.ingest([dict(instrument_token=token, last_price=200, exchange_timestamp=epoch)], stream=True)
    recorder.flush_ticks()

    rows, _ = recorder.query_ticks(T0.date())
    assert len(rows) == 1
    assert rows[0]['kind'] == 'CE' and rows[0]['exchange_ts'] is None
    assert rows[0]['received_at'] == T0.isoformat()
    assert rows[0]['packet']['exchange_timestamp'] == epoch.isoformat()
    assert recorder.query_ticks(epoch.date()) == ([], False)


def test_execution_export_replays_runs_with_events_and_marks(feed):
    m, rec, app, c = feed
    run = c.post('/api/v1/strategy-lab/execute', json=dict(strategy='PLAIN_STRADDLE', index='NIFTY', expiry='2026-12-01')).json()
    app.state.execution.mark(app.state.execution.run(run['id']), T0.replace(second=0))
    c.post(f"/api/v1/execution/runs/{run['id']}/close")
    out = c.get('/api/v1/execution/export?start=2026-11-23&end=2026-11-23').json()
    assert out['count'] == 1
    r = out['runs'][0]
    assert r['mode'] == 'PAPER' and r['status'] == 'CLOSED' and len(r['legs']) == 2 and r['entry_score'] is not None
    assert [e['kind'] for e in r['events']][:1] == ['ENTRY'] and r['marks'] and r['broker_orders'] == []
    assert c.get('/api/v1/execution/export?start=2026-11-24&end=2026-11-24').json()['count'] == 0
    assert c.get('/api/v1/execution/export?start=2026-11-24&end=2026-11-23').status_code == 422


def test_disabled_recorder_subscribes_and_stores_nothing(db):
    m = make_market()
    rec = FeedRecorder(m, db, {'FEED_RECORD_ENABLED': 'false'})
    assert rec.desired_tokens() == set() and rec.status()['enabled'] is False
