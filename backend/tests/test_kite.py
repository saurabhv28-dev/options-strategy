"""All synthetic inputs are explicitly TEST_FIXTURE / SIMULATED; never production."""
from datetime import date,datetime,timedelta,timezone
from urllib.parse import urlparse,parse_qs
import pytest
from fastapi.testclient import TestClient
from backend.kite_adapter import Settings,CALLBACK
from backend.market_data import MarketService
from backend.market_calendar import Calendar
from backend.main import create_app
from backend.tests.test_foundation import db

class Broker:
    def __init__(self): self.exchanges=0
    def login_url(self): return 'https://kite.zerodha.com/connect/login?v=3&api_key=TEST_FIXTURE'
    def exchange(self,token):
        assert token=='TEST_FIXTURE'; self.exchanges+=1
    def clear(self): pass

@pytest.fixture
def live():
    now=datetime(2026,11,23,5,0,tzinfo=timezone.utc)
    settings=Settings({'KITE_ENABLED':'true','KITE_API_KEY':'TEST_FIXTURE','KITE_API_SECRET':'TEST_FIXTURE','KITE_REDIRECT_URL':CALLBACK})
    m=MarketService(settings=settings,adapter=Broker(),clock=lambda:now)
    rows=[dict(instrument_token=1,exchange='NSE',tradingsymbol='NIFTY 50'),dict(instrument_token=2,exchange='NSE',tradingsymbol='NIFTY BANK')]
    token=10
    for name in ['NIFTY','BANKNIFTY']:
        for expiry in ['2026-11-26','2026-12-01','2026-12-29','2027-01-26']:
            for strike in [100,110,125]:
                for leg in ['CE','PE']:
                    rows.append(dict(instrument_token=token,exchange='NFO',segment='NFO-OPT',name=name,tradingsymbol=f'{name}{expiry}{strike}{leg}',expiry=expiry,strike=strike,instrument_type=leg,lot_size=65,tick_size=.05));token+=1
    m.load_master(rows)
    m.authenticated=True;m.stream_status='CONNECTED';m.session_status='AUTHENTICATED'
    ticks=[dict(instrument_token=t,last_price=105 if t in (1,2) else 1,exchange_timestamp=now) for t in m.contracts]
    m.ingest(ticks)
    return m

def test_actual_contract_atm_dte_and_normalization(live):
    s=live.snapshot('NIFTY')
    assert s['trading_dte']==2 # Nov 24 holiday, strictly after observation
    assert s['atm_strike']==100 # lower tie, no fixed increment
    assert s['straddle_pct_spot']==pytest.approx(200/105)
    assert s['atm_call']['oi'] is None and s['atm_call']['iv'] is None
    assert live.snapshot('BANKNIFTY')['benchmark_comparison_status']=='NOT_AVAILABLE'
    assert live.expiries('NIFTY')[0]['expiry_family']=='monthly'
    assert live.expiries('NIFTY')[-1]['trading_dte'] is None

def test_partial_stale_skew_and_monotonic(live):
    token=live.spots['NIFTY'];before=live.quotes[token].copy()
    live.ingest([dict(instrument_token=token,last_price=1,exchange_timestamp=live.clock()-timedelta(seconds=1))])
    assert live.quotes[token]==before
    live.ingest([dict(instrument_token=token,last_price=106,exchange_timestamp=live.clock()+timedelta(seconds=4))])
    assert live.snapshot('NIFTY')['straddle_pct_spot'] is None
    live.clock=lambda:datetime(2026,11,23,5,1,tzinfo=timezone.utc)
    assert live.snapshot('NIFTY')['data_status']=='STALE'
    live.disconnect()
    assert live.snapshot('NIFTY')['data_status']=='DISCONNECTED'
    live.disconnect(expired=True)
    assert live.snapshot('NIFTY')['data_status']=='AUTH_EXPIRED'

def test_calendar_switch_special_and_zero():
    c=Calendar()
    assert c.dte(date(2024,6,12),date(2024,6,13))==1
    assert c.dte(date(2025,9,8),date(2025,9,9))==1
    assert c.dte(date(2026,11,26),date(2026,11,26))==0
    assert c.dte(date(2026,12,31),date(2027,1,1)) is None
    special=Calendar({'2026-11-22':{'open':True,'start':'18:00','end':'19:00','special':True,'verified_hours':True}})
    assert special.state(datetime(2026,11,22,13,tzinfo=timezone.utc))==(True,'SPECIAL')

def test_roll_token_reuse_and_missing_pair(live):
    live.selection('NIFTY','2026-12-01',3);live.roll()
    assert live.selected['NIFTY']=='2026-12-01'
    live.clock=lambda:datetime(2026,12,2,5,tzinfo=timezone.utc);live.roll()
    assert live.selected['NIFTY']=='2026-12-29'
    assert 'Expired' in live.roll_context['NIFTY']
    records=list(live.contracts.values());records[0]=dict(records[0],tradingsymbol='CHANGED')
    # Mapping fails safely rather than reuse a hardcoded spot token.
    with pytest.raises(ValueError): live.load_master(records)

def test_auth_binding_replay_and_csrf(db,live):
    live.disconnect()
    c=TestClient(create_app(db,live),base_url='http://127.0.0.1:8765')
    start=c.get('/api/v1/kite/auth/start',follow_redirects=False)
    assert start.status_code==303
    redirect=parse_qs(urlparse(start.headers['location']).query)['redirect_params'][0]
    state=parse_qs(redirect)['state'][0]
    cb=f'/kite/callback?state={state}&request_token=TEST_FIXTURE'
    response=c.get(cb,follow_redirects=False)
    assert 'TEST_FIXTURE' not in response.headers['location']
    assert live.adapter.exchanges==1
    finish=c.get(response.headers['location'],follow_redirects=False)
    assert finish.headers['location']=='http://localhost:5173/login'
    c.get(cb,follow_redirects=False);assert live.adapter.exchanges==1
    assert c.post('/api/v1/kite/disconnect').status_code==403
    r=c.post('http://localhost:5173/api/v1/kite/disconnect',headers={'Origin':'http://localhost:5173','X-Research-Action':'1'})
    assert r.status_code==200
    assert not live.authenticated
    assert 'TEST_FIXTURE' not in c.get('/api/v1/kite/status').text

def test_auth_missing_wrong_cookie_and_configuration(db,live):
    c=TestClient(create_app(db,live),base_url='http://127.0.0.1:8765')
    c.get('/kite/callback?state=bad&request_token=TEST_FIXTURE')
    assert live.adapter.exchanges==0
    m=MarketService(settings=Settings({}),adapter=Broker())
    c=TestClient(create_app(db,m),base_url='http://127.0.0.1:8765')
    assert c.get('/api/v1/kite/auth/start').status_code==503
    assert c.get('/api/v1/market/snapshot').json()['indices'][0]['data_status']=='NOT_CONFIGURED'
    assert Settings({'KITE_ENABLED':'true','KITE_API_KEY':'x','KITE_API_SECRET':'y','KITE_REDIRECT_URL':'wrong'}).error=='CONFIGURATION_ERROR'

def test_compare_contracts_and_ws(db,live):
    c=TestClient(create_app(db,live))
    for radius in (3,5,10):
        chain=c.get('/api/v1/options/chain',params={'index':'NIFTY','expiry':'2026-11-26','radius':radius})
        assert chain.status_code==200 and chain.json()['rows']
    for radius in ('4','0','abc'):
        assert c.get('/api/v1/options/chain',params={'radius':radius}).status_code==422
    s=c.get('/api/v1/market/snapshot').json();assert len(s['indices'])==2
    assert c.get('/api/v1/benchmarks/compare?index=BANKNIFTY').json()['status']=='NOT_AVAILABLE'
    b=c.get('/api/v1/benchmarks/compare').json()
    assert b['status']=='INDICATIVE_VS_EOD'
    assert b['deviation_from_mean_pct']==pytest.approx(100*(b['current_pct']/b['mean_pct']-1))
    assert b['percentile_rank'] is None
    with c.websocket_connect('/ws/v1/market',headers={'origin':'http://localhost:5173'}) as ws:
        first=ws.receive_json();second=ws.receive_json();assert second['sequence']>first['sequence']
    live.clock=lambda:datetime(2026,11,26,5,tzinfo=timezone.utc)
    assert c.get('/api/v1/benchmarks/compare').json()['reason']=='DTE_OUT_OF_RANGE_OR_CALENDAR_UNVERIFIED'
    assert not any('order' in path for path in c.get('/openapi.json').json()['paths'])

def test_storage_observed_separate_from_derived(db,live):
    from backend.live_storage import snapshots
    import sqlalchemy as sa
    live.db=db;live.persist();live.persist()
    with db.connect() as con:
        rows=con.execute(sa.select(snapshots)).mappings().all()
    assert len(rows)==1 and 'derived' in rows[0] and 'observed' in rows[0]

def test_ticker_reconnect_single_connection_and_expiry(db,live):
    class Ticker:
        MODE_FULL='full'
        def connect(self,threaded): self.on_connect(self,{})
        def stop_retry(self): pass
        def close(self): self.on_close(self,1000,'closed')
    ticker=Ticker(); calls=[]
    def make(): calls.append(1);return ticker
    live.adapter.ticker=make
    live.connect_stream()
    assert live.stream_status=='CONNECTED'
    c=TestClient(create_app(db,live))
    for _ in range(3):c.get('/api/v1/market/snapshot')
    assert len(calls)==1
    ticker.on_close(ticker,1006,'TEST_FIXTURE')
    assert live.snapshot('NIFTY')['data_status']=='DISCONNECTED'
    ticker.on_connect(ticker,{})
    assert live.needs_snapshot and len(calls)==1
    ticker.on_error(ticker,403,'TEST_FIXTURE')
    assert live.session_status=='AUTH_EXPIRED' and live.ticker is None

def test_depth_missing_pair_and_recycled_token(live):
    token=10
    live.ingest([dict(instrument_token=token,last_price=2,exchange_timestamp=live.clock(),oi=120,volume_traded=1000,depth={'buy':[{'price':1.9,'quantity':2}],'sell':[{'price':2.1,'quantity':3}]})])
    q=live.quotes[token];assert (q['bid'],q['ask'],q['oi'],q['volume'])==(1.9,2.1,120,1000)
    records=[dict(r) for r in live.contracts.values()]
    next(r for r in records if r['instrument_token']==token)['tradingsymbol']='NEW_CONTRACT'
    live.load_master(records)
    assert token not in live.quotes
    del live.contracts[11] # nearest strike has no matching PE
    assert live.chain('NIFTY')['rows']==[]

def test_market_closed_and_unknown_calendar(live):
    live.clock=lambda:datetime(2026,11,23,12,tzinfo=timezone.utc)
    assert live.snapshot('NIFTY')['data_status']=='MARKET_CLOSED'
    assert live.snapshot('NIFTY')['straddle_pct_spot'] is None
    live.clock=lambda:datetime(2027,1,4,5,tzinfo=timezone.utc)
    assert live.snapshot('NIFTY')['session_type']=='CALENDAR_UNVERIFIED'
    assert live.snapshot('NIFTY')['trading_dte'] is None

def test_sdk_binary_tick_after_rest_is_not_dropped(live):
    """TEST_FIXTURE: real SDK epoch decoding, including UTC Linux container semantics."""
    import struct
    from kiteconnect import KiteTicker
    from backend.kite_adapter import normalize_stream_ticks
    t=live.spots['NIFTY'];when=live.clock()+timedelta(seconds=1)
    # 32-byte full index packet; timestamp is a Unix epoch, not an IST wall clock.
    packet=struct.pack('>8I',t,10600,10700,9900,10000,10000,0,int(when.timestamp()))
    raw=KiteTicker('TEST_FIXTURE','TEST_FIXTURE')._parse_binary(struct.pack('>HH',1,len(packet))+packet)
    ticks=normalize_stream_ticks(raw)
    assert ticks[0]['exchange_timestamp']==when
    live.clock=lambda:when
    live.ingest(ticks,stream=True)
    assert live.snapshot('NIFTY')['spot']==106
    assert live.snapshot('NIFTY')['data_status']=='LIVE'
    assert live.ticks_accepted==1 and live.ticks_rejected_old==0


def test_socket_operations_dispatched_to_running_reactor(monkeypatch):
    import sys
    from types import SimpleNamespace
    from backend.kite_adapter import on_reactor
    queued=[];ran=[]
    reactor=SimpleNamespace(running=True,callFromThread=queued.append)
    monkeypatch.setitem(sys.modules,'twisted.internet',SimpleNamespace(reactor=reactor))
    on_reactor(lambda:ran.append('connect'))
    on_reactor(lambda:ran.append('close'))
    assert ran==[] and len(queued)==2
    for action in queued:action()
    assert ran==['connect','close']
    reactor.running=False
    on_reactor(lambda:ran.append('initial startup'))
    assert ran[-1]=='initial startup'


def test_silent_feed_recovers_without_losing_auth_and_is_bounded(live,monkeypatch):
    monkeypatch.setattr('backend.market_data.on_reactor',lambda action:action())
    class Ticker:
        def close(self):pass
        def connect(self,threaded):self.on_connect(self,{})
    created=[]
    def make():
        t=Ticker();created.append(t);return t
    live.adapter.ticker=make
    live.connect_stream()
    baseline=live.clock()
    for attempt in range(3):
        live.clock=lambda attempt=attempt:baseline+timedelta(seconds=60*(attempt+1))
        live.next_recovery=0
        live.check_stream()
    assert len(created)==4 and live.authenticated
    live.clock=lambda:baseline+timedelta(seconds=300)
    live.next_recovery=0;live.check_stream()
    assert len(created)==4 and live.error_code=='STREAM_RECOVERY_EXHAUSTED'
    live.restart_stream(manual=True)
    assert len(created)==5 and live.authenticated
    created[-1].on_noreconnect(created[-1])
    assert live.restart_pending
    live.disconnect()
    assert not live.restart_stream(manual=True)


def test_old_socket_callbacks_cannot_restore_disconnected_session(live,monkeypatch):
    monkeypatch.setattr('backend.market_data.on_reactor',lambda action:action())
    class Ticker:
        def close(self):pass
        def connect(self,threaded):self.on_connect(self,{})
    ticker=Ticker();live.adapter.ticker=lambda:ticker
    live.connect_stream();live.disconnect()
    ticker.on_connect(ticker,{})
    ticker.on_ticks(ticker,[{'instrument_token':1,'last_price':999,'exchange_timestamp':live.clock()}])
    assert not live.authenticated and live.stream_status=='DISCONNECTED'
    assert live.quotes[1]['ltp']==105
