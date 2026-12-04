from datetime import datetime, timedelta
from types import SimpleNamespace
from uuid import UUID
from time import monotonic, sleep

from fastapi.testclient import TestClient
import sqlalchemy as sa

from backend.feed_storage import feed_ticks
from backend.archive_feeds import ArchiveFeeds
from backend.market_calendar import Calendar, IST
from backend.market_data import MarketService
from backend.recorder_app import create_recorder_app, schedule
from backend.recorder_credentials import publish_session, read_session
from backend.recorder_spool import DurableRecorder

NOW = datetime(2026,12,4,9,0,tzinfo=IST)


def test_schedule_starts_at_nine_and_extends_index_derivatives():
    calendar = Calendar()
    assert tuple(x.strftime('%H:%M') for x in schedule(calendar,NOW)) == ('09:00','15:30')
    assert schedule(calendar,NOW+timedelta(days=1)) is None
    assert tuple(x.strftime('%H:%M') for x in schedule(calendar,NOW+timedelta(days=3))) == ('09:00','15:45')


def test_session_file_has_daily_expiry_and_key_binding(tmp_path):
    path=tmp_path/'kite.json'
    adapter=SimpleNamespace(access_token='fixture', settings=SimpleNamespace(key='app'))
    publish_session(path,adapter,NOW)
    assert read_session(path,'app',NOW)['token']=='fixture'
    assert read_session(path,'other',NOW) is None
    assert read_session(path,'app',NOW.replace(hour=6)+timedelta(days=1)) is None


def test_backend_token_requires_bearer_and_does_not_reflect_invalid_body():
    received=[]
    client=TestClient(create_recorder_app(SimpleNamespace(redeem=received.append,
        request_start=lambda: {'state':'AWAITING_TICKS'}), 'management-key'))
    prefix='/api/v1/recorder/'
    browser={'Origin':'http://localhost:5173','X-Research-Action':'1'}
    assert client.post(prefix+'start',headers=browser).status_code==200
    assert client.post(prefix+'start', headers={'Origin':'https://example.com', 'X-Research-Action':'1'}).status_code==403
    assert client.post(prefix+'token',headers=browser,json={'request_token':'fixture'}).status_code==403
    service={'Authorization':'Bearer management-key'}
    response=client.post(prefix+'token',headers=service,json={'request_token':{'unexpected':'sensitive'}})
    assert response.status_code==422 and 'sensitive' not in response.text
    assert client.post(prefix+'token',headers=service,json={'request_token':'fixture'}).json()=={'status':'TOKEN_STORED'}
    assert received==['fixture']


def test_recorder_tracks_eight_paired_strikes_of_the_nearest_weekly(tmp_path):
    market = MarketService(clock=lambda: NOW, include_selected_options=False)
    market.spots = {'NIFTY': 1, 'BANKNIFTY': 2}
    market.vix_token = 3
    market.quotes = {1: {'ltp': 26000}, 2: {'ltp': 63000}}
    expiries = [('NIFTY', '2026-12-08', 26000), ('NIFTY', '2026-12-15', 26000),
                ('NIFTY', '2026-12-29', 26000), ('NIFTY', '2027-01-05', 26000),
                ('BANKNIFTY', '2026-12-29', 63000), ('BANKNIFTY', '2027-01-25', 63000)]
    for index, expiry, center in expiries:
        for strike in range(center - 500, center + 501, 50):
            for kind in ('CE', 'PE'):
                token = len(market.contracts) + 10
                market.contracts[token] = dict(name=index, expiry=expiry, strike=strike, instrument_type=kind)
    recorder = DurableRecorder(market, sa.create_engine('sqlite://'), tmp_path/'spool.sqlite').attach()
    tokens = recorder.desired_tokens()
    rows = [market.contracts[token] for token in tokens]
    assert len(rows) == 16
    assert {(row['name'], row['expiry']) for row in rows} == {('NIFTY', '2026-12-08')}
    assert {row['strike'] for row in rows} == set(range(25800, 26151, 50))
    assert all(recorder.in_scope(token) for token in (1, 2, 3))

    market.quotes[1]['ltp'] = 26250
    moved = recorder.desired_tokens()
    assert len(moved) == 16
    assert {market.contracts[token]['strike'] for token in moved} == set(range(26050, 26401, 50))
    assert all(not recorder.in_scope(token) for token in tokens - moved)


def test_durable_spool_survives_reopen_and_retry_is_idempotent(tmp_path):
    bind=sa.create_engine('sqlite:///'+(tmp_path/'archive.sqlite').as_posix())
    market=MarketService(clock=lambda:NOW)
    market.spots={'NIFTY':1}
    market.contracts={1:{'tradingsymbol':'NIFTY 50','exchange':'NSE'}}
    recorder=DurableRecorder(market, bind, tmp_path/'spool.sqlite', batch_seconds=3600)
    recorder.start()
    try:
        recorder.capture_allowed=True
        market.clock=lambda:NOW
        recorder.on_stream_tick(1,{'instrument_token':1,'last_price':26000},NOW,NOW)
    finally:
        recorder.stop()
    restarted=DurableRecorder(market,bind,recorder.spool_path,batch_seconds=3600)
    restarted.ensure_schema()
    with restarted.connection() as con:
        row=con.execute('SELECT * FROM backlog').fetchone()
        assert row and UUID(row[1])
        restarted.flush_spool(con)
        with con:
            con.execute('INSERT INTO backlog VALUES (?,?,?,?,?,?)',row)
        restarted.flush_spool(con)
        assert con.execute('SELECT count(*) FROM backlog').fetchone()[0]==0
    with bind.connect() as con:
        tick=con.execute(sa.select(feed_ticks)).one()
        assert tick.packet['last_price']==26000
        assert tick.event_id==UUID(row[1])
    bind.dispose()


def test_archive_cutover_leaves_older_sessions_on_original_store():
    current, archive = sa.create_engine('sqlite://'), sa.create_engine('sqlite://')
    try:
        feeds = ArchiveFeeds(MarketService(clock=lambda:NOW), current, archive, NOW.date())
        assert feeds.bind_for(NOW.date()-timedelta(days=1)) is current
        assert feeds.bind_for(NOW.date().isoformat()) is archive
    finally:
        current.dispose()
        archive.dispose()


def test_archive_outage_keeps_receiving_until_database_recovers(tmp_path, monkeypatch):
    bind = sa.create_engine('sqlite:///' + (tmp_path/'archive.sqlite').as_posix())
    market = MarketService(clock=lambda:NOW)
    market.spots = {'NIFTY':1}
    market.contracts = {1:{'tradingsymbol':'NIFTY 50', 'exchange':'NSE'}}
    recorder = DurableRecorder(market, bind, tmp_path/'spool.sqlite', batch_seconds=1)
    ensure = recorder.ensure_schema
    available = False

    def check_schema():
        if not available:
            raise sa.exc.OperationalError('fixture', {}, RuntimeError('archive offline'))
        ensure()

    def check_until(predicate):
        deadline = monotonic()+13
        while monotonic() < deadline:
            if predicate():
                return
            sleep(.05)
        raise AssertionError('Recorder did not reach expected state')

    monkeypatch.setattr(recorder, 'ensure_schema', check_schema)
    recorder.start()
    try:
        recorder.capture_allowed = True
        recorder.on_stream_tick(1, {'instrument_token':1, 'last_price':26000}, NOW, NOW)
        check_until(lambda: recorder.spool_count == 1 and recorder.tick_error_code == 'ARCHIVE_WRITE_UNAVAILABLE')
        assert recorder.dropped_ticks == 0
        available = True
        recorder.drain()
        check_until(lambda: recorder.ticks_written == 1)
        assert recorder.spool_count == 0 and recorder.tick_error_code is None
    finally:
        recorder.stop()
        bind.dispose()
