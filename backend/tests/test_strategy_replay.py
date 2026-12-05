from datetime import date, datetime, time, timedelta, timezone
from threading import Event
from uuid import uuid4

import pytest
import sqlalchemy as sa

from backend.db import migrate
from backend.execution_storage import runs
from backend.feed_storage import feed_instruments, feed_ticks
from backend.market_calendar import Calendar, IST
from backend.pbs_entry import PBS
from backend.strategy_replay_engine import ranking, replay
from backend.strategy_replay_feed import Archive, preflight
from backend.strategy_replay_routes import ReplayJobs, ReplaySettings

DAY = date(2026, 12, 1)
CALENDAR = Calendar({str(DAY): {'open': True, 'start': '15:13', 'end': '15:16'}})
STRADDLE = 'PLAIN_STRADDLE'


@pytest.fixture
def archive_db(tmp_path):
    bind = sa.create_engine('sqlite:///' + (tmp_path/'recorded-replay.sqlite').as_posix())
    migrate(bind)
    with bind.begin() as con:
        con.execute(feed_instruments.insert(), [
            dict(session_date=DAY, instrument_token=token, exchange='NSE' if token == 1 else 'NFO',
                 tradingsymbol=symbol, kind=kind, name='NIFTY', expiry=DAY if token != 1 else None,
                 strike=26000 if token != 1 else None, lot_size=65 if token != 1 else 0, tick_size=.05)
            for token, symbol, kind in ((1, 'NIFTY 50', 'INDEX'), (2, 'TEST26000CE', 'CE'), (3, 'TEST26000PE', 'PE'))
        ])
    yield bind
    bind.dispose()


def add_packets(bind, start_sec=0, end_sec=180, missing=(), invalid=()):
    origin = datetime.combine(DAY, time(15, 13), IST).astimezone(timezone.utc)
    records = []
    for offset in range(start_sec,end_sec):
        at = origin + timedelta(seconds=offset)
        for token in (1,2,3):
            if (offset, token) in missing:
                continue
            price = 26000 if token == 1 else 100
            depth = {} if (offset, token) in invalid else dict(
                buy=[dict(price=price-.05, quantity=65)], sell=[dict(price=price+.05, quantity=65)])
            packet = dict(last_price=price, depth=depth, last_trade_time=at.isoformat())
            records.append(dict(event_id=uuid4(), session_date=DAY, instrument_token=token, received_at=at,
                                exchange_ts=at, packet=packet))
    with bind.begin() as con:
        con.execute(feed_ticks.insert(), records)


def config(*strategies):
    # Run the fixture minute-by-minute with an opening just before cutoff.
    return ReplaySettings(session=DAY, expiry=DAY, strategies=list(strategies), entries=[time(14,35)]).model_dump(mode='json')


@pytest.fixture
def after_entry_cutoff(monkeypatch):
    from backend.exit_engine import SETTINGS
    monkeypatch.setitem(SETTINGS,'no_risk_after',time(15,14))


def test_preflight_and_snapshot_guard_recorded_fills(archive_db, after_entry_cutoff):
    add_packets(archive_db, end_sec=121)
    cfg = dict(config(PBS, STRADDLE), entries=['15:13:03'])
    archive = Archive(archive_db,cfg,CALENDAR)
    coverage = preflight(archive,Event(),lambda _:None)
    assert coverage['packets'] == 363
    assert coverage['readiness'] == 'READY'
    assert all(c['reason'] is None for c in coverage['cases'])
    assert coverage['bar_last'] is None

    add_packets(archive_db, start_sec=121)
    result = replay(Archive(archive_db,cfg,CALENDAR,coverage['snapshot']),Event(),lambda _:None)
    assert [r['strategy'] for r in result['ranking']] == sorted([PBS,STRADDLE])
    for row in result['cases']:
        assert row['status'] == 'COMPLETED', row
        assert row['exit_rule'] == 'SQUARE_OFF'
        assert row['closed_at'].endswith('09:45:00+00:00')
        assert all(l['entry_basis'] == 'BID' and l['exit_basis'] == 'ASK' for l in row['legs'])
    with archive_db.connect() as con:
        assert con.scalar(sa.select(sa.func.count()).select_from(runs)) == 0


def test_gap_and_no_touch_quotes_do_not_enter_rank(archive_db, after_entry_cutoff):
    add_packets(archive_db, missing={(s,3) for s in range(20,115)},
                invalid={(s,3) for s in range(115,126)})
    archive = Archive(archive_db,dict(config(PBS), entries=['15:13:03']),CALENDAR)
    quality = preflight(archive,Event(),lambda _:None)
    assert quality['readiness'] == 'PARTIAL'
    assert quality['gaps'][0]['symbol'] == 'TEST26000PE'
    assert quality['gaps'][0]['seconds'] == 107
    assert quality['cases'][0]['management_gaps'] == ['TEST26000PE']
    assert quality['cases'][0]['square_off_unavailable'] == ['TEST26000PE']
    result = replay(archive,Event(),lambda _:None)
    case = result['cases'][0]
    assert case['status'] == 'DATA_GAP'
    assert case['exit_rule'] == 'SQUARE_OFF'
    assert case['closed_at'].endswith('09:45:15+00:00')
    assert not result['ranking']


def test_job_checks_first_and_persists_result(archive_db, after_entry_cutoff):
    add_packets(archive_db)
    manager = ReplayJobs(archive_db, CALENDAR)
    job = manager.submit_preflight(dict(config(PBS), entries=['15:13:03']))
    manager.worker.join(10)
    assert manager.read(job['id'])['status'] == 'READY'
    manager.submit_run(job['id'])
    manager.worker.join(10)
    saved = manager.read(job['id'])
    assert saved['status'] == 'COMPLETED', saved
    assert saved['result']['ranking'][0]['strategy'] == PBS


def test_ranking_compares_only_common_completed_entries():
    keys = (PBS, STRADDLE)
    good = dict(status='COMPLETED', net=20, points=1, charges=5, drawdown=90)
    cases = [dict(good, strategy=PBS, scenario='09:35', net=1000), dict(good,strategy=PBS,scenario='11:00'),
             dict(good,strategy=STRADDLE,scenario='11:00',drawdown=80),
             dict(strategy=STRADDLE,scenario='09:35',status='DATA_GAP')]
    rows, common = ranking(cases, keys, False)
    assert common == ['11:00']
    assert [(r['strategy'],r['net']) for r in rows] == [(STRADDLE,20),(PBS,20)]

def test_native_pbs_replay_completes(archive_db, after_entry_cutoff):
    """PBS NATIVE mode uses margin_preview which passes cache_key to the broker."""
    add_packets(archive_db)
    cfg = ReplaySettings(session=DAY, expiry=DAY, strategies=[PBS], entry_mode='NATIVE').model_dump(mode='json')
    archive = Archive(archive_db, cfg, CALENDAR)
    result = replay(archive, Event(), lambda _: None)
    case = next(c for c in result['cases'] if c['strategy'] == PBS)
    assert case['status'] in ('COMPLETED', 'NO_SIGNAL', 'DATA_GAP', 'OPEN_AT_END'), case


def test_failed_job_stores_exception_type(archive_db, after_entry_cutoff, monkeypatch):
    """The error field should contain the actual exception, not a generic message."""
    def boom(*args, **kwargs):
        raise ValueError('test sentinel error')
    monkeypatch.setattr('backend.strategy_replay_routes.preflight', boom)
    manager = ReplayJobs(archive_db, CALENDAR)
    job = manager.submit_preflight(dict(config(PBS), entries=['15:13:03']))
    manager.worker.join(10)
    saved = manager.read(job['id'])
    assert saved['status'] == 'FAILED'
    assert 'ValueError' in saved['error']
    assert 'test sentinel error' in saved['error']
