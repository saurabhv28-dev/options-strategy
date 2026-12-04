"""Single process-owned collector; latest cache plus compact minute evidence."""
import hashlib
import threading
import time
from datetime import date, datetime, timezone, timedelta
from uuid import uuid4
import sqlalchemy as sa
from backend.kite_adapter import Settings, KiteAdapter, normalize_stream_ticks, on_reactor
from backend.market_calendar import Calendar, IST

UTC = timezone.utc
INDICES = ('NIFTY', 'BANKNIFTY')

def utcnow(): return datetime.now(UTC)
def stamp(value):
    if value is None: return None
    if isinstance(value, str): value = datetime.fromisoformat(value)
    return (value.replace(tzinfo=IST) if value.tzinfo is None else value).astimezone(UTC)
def iso(value): return value.isoformat() if value else None

class MarketService:
    def __init__(self, db=None, settings=None, adapter=None, calendar=None, clock=utcnow, *, include_selected_options=True):
        self.db, self.settings = db, settings or Settings()
        self.adapter = adapter or KiteAdapter(self.settings)
        self.calendar, self.clock = calendar or Calendar(), clock
        self.lock = threading.RLock()
        self.contracts, self.quotes, self.spots = {}, {}, {}
        self.vix_token = None
        self.futures = {}   # index -> nearest index future record (history/VWAP only; never streamed)
        self.selected = {i: None for i in INDICES}
        self.radii = {i: 5 for i in INDICES}
        self.roll_context = {}
        self.authenticated = False
        self.session_status = 'LOGIN_REQUIRED' if self.settings.configured else 'NOT_CONFIGURED'
        self.stream_status = 'DISCONNECTED'
        self.error_code = self.settings.error
        self.last_success_at = self.last_connect = self.last_disconnect = self.master_at = None
        self.login_day = None
        self.ticker = None
        self.subscribed = set()
        self.sequence = 0
        self.epoch = str(uuid4())
        self.stop_event = threading.Event()
        self.include_selected_options = include_selected_options
        self.worker = None
        self.last_snapshot_minute = None
        self.last_reconcile = 0
        self.last_refresh_attempt = None
        self.master_attempts = 0
        self.next_master_retry = 0
        self.events = []
        self.needs_snapshot = False
        self.last_tick_at = None
        self.stream_started_at = None
        self.recovery_attempts = 0
        self.next_recovery = 0
        self.restart_pending = False
        self.ticks_received = 0
        self.ticks_accepted = 0
        self.ticks_rejected_old = 0
        # Read-only analytics (M3) reuse this collector: extra subscriptions plus a per-loop cycle.
        self.extensions = {}
        # Listeners run with self.lock held and must do no I/O.
        self.tick_hooks = []
        self.stream_tick_hooks = []

    def event(self, code):
        record = {'at':iso(self.clock()),'code':code}
        self.events = (self.events + [record])[-30:]
        if self.db is not None:
            from backend.live_storage import connection_events
            try:
                with self.db.begin() as c: c.execute(connection_events.insert().values(id=str(uuid4()), record=record))
            except sa.exc.SQLAlchemyError: self.error_code = 'STORAGE_UNAVAILABLE'

    def start(self):
        if self.worker and self.worker.is_alive(): return
        self.stop_event.clear()
        self.worker = threading.Thread(target=self.run, name='kite-collector', daemon=True)
        self.worker.start()

    def stop(self):
        self.stop_event.set()
        self.disconnect()
        if self.worker: self.worker.join(timeout=12)

    def disconnect(self, expired=False):
        with self.lock:
            self.authenticated = False
            self.session_status = 'AUTH_EXPIRED' if expired else ('LOGIN_REQUIRED' if self.settings.configured else 'NOT_CONFIGURED')
            self.stream_status = 'DISCONNECTED'
            self.last_disconnect = iso(self.clock())
            old, self.ticker = self.ticker, None
            if old:
                on_reactor(lambda: old.close())
            self.adapter.clear()
            self.subscribed.clear()
            self.event('AUTH_EXPIRED' if expired else 'DISCONNECTED')

    def authenticate(self, token):
        with self.lock:
            self.disconnect()
            try:
                self.adapter.exchange(token)
            except Exception:
                self.error_code = 'AUTH_EXCHANGE_FAILED'
                self.event(self.error_code)
                return False
            self.authenticated = True
            self.login_day = self.clock().astimezone(IST).date()
            self.session_status = 'AUTHENTICATED'
            self.last_success_at = iso(self.clock())
            self.error_code = None
            self.last_refresh_attempt = None
            self.master_attempts = 0
            self.next_master_retry = 0
            self.recovery_attempts = 0
            self.next_recovery = 0
            self.restart_pending = False
            self.last_tick_at = None
            self.quotes.clear()
            self.event('AUTHENTICATED')
            return True

    def status(self):
        with self.lock:
            opened, session = self.calendar.state(self.clock())
            return dict(configured=self.settings.configured, authenticated=self.authenticated,
                        stream_status=self.stream_status,session_status=self.session_status,
                        last_success_at=self.last_success_at,error_code=self.error_code,
                        callback_url='http://127.0.0.1:8765/kite/callback',
                        is_market_open=opened,session_type=session,
                        last_connect=self.last_connect,last_disconnect=self.last_disconnect,
                        instrument_master_at=self.master_at,subscriptions=sorted(self.subscribed),
                        worker_alive=bool(self.worker and self.worker.is_alive()),
                        last_tick_at=self.last_tick_at,ticks_received=self.ticks_received,
                        ticks_accepted=self.ticks_accepted,ticks_rejected_old=self.ticks_rejected_old,
                        recovery_attempts=self.recovery_attempts,
                        quote_ages_seconds={str(t):{'received':max(0,(self.clock()-stamp(q['received_at'])).total_seconds()),'exchange':max(0,(self.clock()-stamp(q['exchange_ts'])).total_seconds()) if q['exchange_ts'] else None} for t,q in self.quotes.items() if t in self.subscribed},events=self.events)

    def load_master(self, records):
        now = self.clock()
        contracts, spots, vix, futures = {}, {}, None, {}
        today = str(now.astimezone(IST).date())
        for raw in records:
            r = dict(raw)
            name = r.get('name')
            for index, symbol in self.settings.symbols.items():
                if r.get('exchange') == 'NSE' and r.get('tradingsymbol') == symbol: spots[index] = int(r['instrument_token'])
            if r.get('exchange') == 'NSE' and r.get('tradingsymbol') == self.settings.vix_symbol: vix = int(r['instrument_token'])
            if r.get('exchange') == 'NFO' and r.get('segment') == 'NFO-FUT' and name in INDICES and r.get('expiry') and str(r['expiry']) >= today:
                if name not in futures or str(r['expiry']) < futures[name]['expiry']:
                    futures[name] = dict(instrument_token=int(r['instrument_token']), tradingsymbol=r.get('tradingsymbol'), expiry=str(r['expiry']))
            option = r.get('exchange') == 'NFO' and r.get('segment') == 'NFO-OPT' and name in INDICES and r.get('instrument_type') in ('CE','PE')
            if not option and int(r['instrument_token']) not in spots.values() and int(r['instrument_token']) != vix: continue
            expiry = r.get('expiry')
            r['expiry'] = str(expiry) if expiry else None
            if option and r['expiry'] < str(now.astimezone(IST).date()): continue
            r['instrument_uid'] = hashlib.sha256('|'.join(str(r.get(k,'')) for k in ['exchange','tradingsymbol','expiry','strike','instrument_type']).encode()).hexdigest()
            r['downloaded_at'] = iso(now)
            contracts[int(r['instrument_token'])] = r
        if set(spots) != set(INDICES): raise ValueError('INDEX_MAPPING_UNRESOLVED')
        with self.lock:
            # Token reuse must not attach an old quote to a new contract.
            self.quotes = {t:q for t,q in self.quotes.items() if t in contracts and q['instrument_uid']==contracts[t]['instrument_uid']}
            self.contracts, self.spots, self.master_at = contracts, spots, iso(now)
            self.vix_token, self.futures = vix, futures
            self.roll()
        if self.db is not None:
            from backend.live_storage import master_versions
            with self.db.begin() as c:
                c.execute(master_versions.insert().values(id=str(uuid4()),downloaded_at=now,record=list(contracts.values())))

    def expiries(self, index):
        today = self.clock().astimezone(IST).date()
        dates = sorted({r['expiry'] for r in self.contracts.values() if r.get('name')==index and r.get('expiry') and r['expiry']>=str(today)})
        result=[]
        for d in dates:
            # Last listed date of a complete month; farthest incomplete month stays unknown.
            complete = any(e[:7] > d[:7] for e in dates)
            family = ('monthly' if d==max(e for e in dates if e[:7]==d[:7]) else 'weekly') if complete else None
            dte = self.calendar.dte(today,date.fromisoformat(d))
            result.append(dict(expiry=d,expiry_family=family,trading_dte=dte,calendar_status='VERIFIED' if dte is not None else 'CALENDAR_UNVERIFIED'))
        return result

    def roll(self):
        for i in INDICES:
            dates=[e['expiry'] for e in self.expiries(i)]
            old=self.selected[i]
            if old not in dates:
                self.selected[i]=dates[0] if dates else None
                if old: self.roll_context[i]=f'Expired {old}; rolled to {self.selected[i]}'

    def selection(self, index, expiry, radius):
        with self.lock:
            if expiry not in [e['expiry'] for e in self.expiries(index)]: raise ValueError('EXPIRY_NOT_LISTED')
            self.selected[index], self.radii[index] = expiry, radius

    def option_pairs(self, index, expiry):
        rows={}
        for token,r in self.contracts.items():
            if r.get('name')==index and r.get('expiry')==expiry:
                rows.setdefault(float(r['strike']),{})[r['instrument_type']]=token
        return rows

    def window(self,index,expiry,radius):
        spot = self.quotes.get(self.spots.get(index),{}).get('ltp')
        rows = self.option_pairs(index, expiry)
        if not spot or not rows: return None,[]
        strikes=sorted(rows)
        atm=min(strikes,key=lambda s:(abs(s-spot),s)) # exact tie -> lower listed strike
        if not {'CE','PE'} <= rows[atm].keys(): return atm,[]
        n=strikes.index(atm)
        return atm,[(s,rows[s]) for s in strikes[max(0,n-radius):n+radius+1]]

    def ingest(self,ticks,stream=False):
        with self.lock:
            now=self.clock()
            if stream:
                self.last_tick_at=iso(now)
                self.ticks_received+=len(ticks)
            for tick in ticks:
                token=tick.get('instrument_token')
                ts=stamp(tick.get('exchange_timestamp') or tick.get('timestamp'))
                if stream:
                    for hook in self.stream_tick_hooks:
                        hook(token, tick, now, ts)
                if token not in self.contracts or tick.get('last_price') is None: continue
                previous=self.quotes.get(token)
                if previous and previous['exchange_ts'] and (ts is None or ts<stamp(previous['exchange_ts'])):
                    if stream: self.ticks_rejected_old+=1
                    continue
                if stream:
                    self.ticks_accepted+=1
                    self.recovery_attempts=0
                depth=tick.get('depth') or {}
                def price(side):
                    levels=depth.get(side) or []
                    return levels[0]['price'] if levels and levels[0].get('quantity',0)>0 and levels[0].get('price',0)>0 else None
                ohlc=tick.get('ohlc') or {}
                close=ohlc.get('close')
                self.quotes[token]=dict(instrument_uid=self.contracts[token]['instrument_uid'],instrument_token=token,
                    ltp=tick['last_price'],bid=price('buy'),ask=price('sell'),oi=tick.get('oi'),volume=tick.get('volume_traded',tick.get('volume')),
                    oi_change=None,iv=None,exchange_ts=iso(ts),received_at=iso(now),source='KITE',quality='OK' if ts else 'EXCHANGE_TIMESTAMP_UNAVAILABLE',
                    close=close,last_trade_ts=iso(stamp(tick.get('last_trade_time'))),
                    # Day open/high/low as published by the exchange (M4 session bars); absent values stay null.
                    open=ohlc.get('open') or None,high=ohlc.get('high') or None,low=ohlc.get('low') or None)
                for hook in self.tick_hooks:
                    hook(token,self.quotes[token])
            self.sequence+=1

    def quote_status(self,q):
        if not self.settings.configured: return 'NOT_CONFIGURED'
        if self.session_status=='AUTH_EXPIRED': return 'AUTH_EXPIRED'
        if not self.authenticated or self.stream_status!='CONNECTED': return 'DISCONNECTED'
        opened,session=self.calendar.state(self.clock())
        if session=='CALENDAR_UNVERIFIED': return 'NOT_AVAILABLE'
        if not opened: return 'MARKET_CLOSED'
        if not q: return 'NOT_AVAILABLE'
        receive_age=(self.clock()-stamp(q['received_at'])).total_seconds()
        if receive_age>self.settings.max_age: return 'STALE'
        if not q['exchange_ts']: return 'DELAYED'
        age=(self.clock()-stamp(q['exchange_ts'])).total_seconds()
        return 'LIVE' if -1<=age<=self.settings.max_age else 'DELAYED'

    def vix(self):
        with self.lock:
            q=self.quotes.get(self.vix_token) if self.vix_token else None
            close=q.get('close') if q else None
            return dict(symbol=self.settings.vix_symbol,source='KITE',data_status=self.quote_status(q) if self.vix_token else 'NOT_LISTED',
                        value=q['ltp'] if q else None,previous_close=close,change=q['ltp']-close if q and close else None,
                        change_pct=100*(q['ltp']/close-1) if q and close else None,exchange_ts=q['exchange_ts'] if q else None)

    def chain(self,index,expiry=None,radius=5):
        with self.lock:
            expiry=expiry or self.selected[index]
            atm,window=self.window(index,expiry,radius)
            def quote(token):
                q=self.quotes.get(token)
                return dict(q,data_status=self.quote_status(q)) if q else None
            return dict(schema_version='1.0',index=index,expiry=expiry,atm_strike=atm,source='KITE',
                data_status=self.quote_status(self.quotes.get(self.spots.get(index))),
                error_reasons=[] if window else ['SPOT_OR_MATCHING_ATM_PAIR_UNAVAILABLE'],
                rows=[dict(strike=s,ce=quote(pair.get('CE')),pe=quote(pair.get('PE'))) for s,pair in window])

    def snapshot(self,index):
        with self.lock:
            self.roll()
            q=self.quotes.get(self.spots.get(index))
            expiry=self.selected[index]
            e=next((e for e in self.expiries(index) if e['expiry']==expiry),{})
            chain=self.chain(index,expiry,self.radii[index])
            row=next((r for r in chain['rows'] if r['strike']==chain['atm_strike']),{})
            ce,pe=row.get('ce'),row.get('pe')
            valid=all(x and self.quote_status(x)=='LIVE' for x in [q,ce,pe])
            if valid:
                times=[stamp(x['exchange_ts']) for x in [q,ce,pe]]
                valid=(max(times)-min(times)).total_seconds()<=self.settings.max_skew
            valid=bool(valid and q['ltp']>0)
            spot=q['ltp'] if q else None
            normalized={m:None for m in ['ce_pct_spot','pe_pct_spot','straddle_pct_spot']}
            if valid:
                normalized=dict(ce_pct_spot=100*ce['ltp']/spot,pe_pct_spot=100*pe['ltp']/spot,straddle_pct_spot=100*(ce['ltp']+pe['ltp'])/spot)
            opened,session=self.calendar.state(self.clock())
            reasons=[] if valid else ['INVALID_QUOTE']
            if e.get('trading_dte') is None: reasons.append('CALENDAR_UNVERIFIED')
            close=q.get('close') if q else None
            return dict(schema_version='1.0',index=index,source='KITE',data_status=self.quote_status(q),spot=spot,
                spot_change_points=spot-close if close and spot else None,spot_change_pct=100*(spot/close-1) if close and spot else None,
                exchange_ts=q['exchange_ts'] if q else None,received_at=q['received_at'] if q else None,
                selected_expiry=expiry,trading_dte=e.get('trading_dte'),expiry_family=e.get('expiry_family'),atm_strike=chain['atm_strike'],atm_call=ce,atm_put=pe,
                straddle_ltp=ce['ltp']+pe['ltp'] if valid else None,**normalized,
                benchmark_comparison_status='NOT_AVAILABLE' if index=='BANKNIFTY' else 'INDICATIVE_VS_EOD' if valid and e.get('trading_dte') in range(1,6) and e.get('expiry_family') else 'UNAVAILABLE',
                error_reasons=reasons,session_type=session,is_market_open=opened,roll_context=self.roll_context.get(index))

    def payload(self):
        with self.lock:
            self.sequence+=1
            return dict(schema_version='1.0',epoch=self.epoch,sequence=self.sequence,server_time=iso(self.clock()),indices=[self.snapshot(i) for i in INDICES],status=self.status())

    def connect_stream(self):
        ticker=self.adapter.ticker()
        self.ticker=ticker
        self.stream_started_at=iso(self.clock())
        self.stream_status='CONNECTING'
        def connected(ws,response):
            if self.ticker is not ws: return
            with self.lock:
                self.stream_status='CONNECTED'; self.last_connect=iso(self.clock()); self.subscribed.clear(); self.needs_snapshot=True
                self.error_code=None
                self.event('STREAM_CONNECTED')
        def closed(ws,*args):
            if self.ticker is not ws: return
            with self.lock:
                self.stream_status='DISCONNECTED'; self.last_disconnect=iso(self.clock()); self.event('STREAM_DISCONNECTED')
        def failed(ws,code,*args):
            if self.ticker is not ws: return
            if code in (403,401): self.disconnect(expired=True)
            else:
                closed(ws); self.error_code='STREAM_ERROR'
        ticker.on_connect=connected
        ticker.on_close=closed
        ticker.on_error=failed
        def exhausted(ws):
            if self.ticker is not ws: return
            with self.lock:
                self.restart_pending=True
                self.error_code='STREAM_RETRIES_EXHAUSTED'
                self.event(self.error_code)
        ticker.on_noreconnect=exhausted
        ticker.on_ticks=lambda ws,ticks: self.ingest(normalize_stream_ticks(ticks),stream=True) if self.ticker is ws and self.authenticated else None
        def start_socket():
            if self.ticker is not ticker or not self.authenticated: return
            try: ticker.connect(threaded=True)
            except Exception:
                failed(ticker,0)
                exhausted(ticker)
        on_reactor(start_socket)

    def restart_stream(self,manual=False):
        """Recreate only the market socket, preserving the authorized session."""
        with self.lock:
            if not self.authenticated: return False
            if manual:
                self.recovery_attempts=0
                self.next_recovery=0
            if time.monotonic()<self.next_recovery: return False
            if self.recovery_attempts>=3:
                self.error_code='STREAM_RECOVERY_EXHAUSTED'
                return False
            old,self.ticker=self.ticker,None
            if old: on_reactor(lambda: old.close())
            self.subscribed.clear()
            self.needs_snapshot=True
            self.last_tick_at=None
            self.restart_pending=False
            self.recovery_attempts+=1
            self.next_recovery=time.monotonic()+30
            self.event('STREAM_RECOVERY_REQUESTED')
            self.connect_stream()
            return True

    def check_stream(self):
        with self.lock:
            opened,_=self.calendar.state(self.clock())
            baseline=max(filter(None,(self.last_tick_at,self.last_connect,self.stream_started_at)),default=None)
            silent=bool(opened and baseline and (self.clock()-stamp(baseline)).total_seconds()>45)
            # Let the SDK finish its own bounded retries before replacing a socket.
            stalled=self.stream_status in ('CONNECTED','CONNECTING') and silent
            if self.restart_pending or stalled: self.restart_stream()

    def reconcile(self):
        with self.lock:
            desired=set(self.spots.values())|({self.vix_token} if self.vix_token else set())
            if self.include_selected_options:
                for i in INDICES:
                    _,window=self.window(i,self.selected[i],self.radii[i])
                    desired.update(t for _,pair in window for t in pair.values())
            for extension in list(self.extensions.values()):
                desired.update(t for t in extension.desired_tokens() if t in self.contracts)
            if not self.ticker or self.stream_status!='CONNECTED': return
            added,removed=desired-self.subscribed,self.subscribed-desired
            # KiteTicker's Twisted transport is owned by the reactor thread.
            ticker=self.ticker
            def apply():
                if ticker is not self.ticker: return
                try:
                    if removed: ticker.unsubscribe(list(removed))
                    if added:
                        ticker.subscribe(list(added)); ticker.set_mode(ticker.MODE_FULL,list(added))
                except Exception:
                    with self.lock:
                        self.restart_pending=True
                        self.error_code='SUBSCRIPTION_FAILED'
                        self.event(self.error_code)
            on_reactor(apply)
            self.subscribed=desired
            refresh=desired if self.needs_snapshot else added
            self.needs_snapshot=False
            keys=[self.contracts[t]['exchange']+':'+self.contracts[t]['tradingsymbol'] for t in refresh]
        if keys: self.ingest(list(self.adapter.quote(keys).values()))

    def persist(self):
        minute=self.clock().replace(second=0,microsecond=0)
        if self.db is None or self.last_snapshot_minute==minute: return
        from backend.live_storage import snapshots
        with self.lock:
            derived=[self.snapshot(i) for i in INDICES]
            observed=[dict(q) for t,q in self.quotes.items() if t in self.subscribed]
        with self.db.begin() as c:
            c.execute(snapshots.insert().values(id=str(uuid4()),observed_at=minute,observed=observed,derived=derived))
        self.last_snapshot_minute=minute

    def run(self):
        while not self.stop_event.wait(1):
            if not self.authenticated: continue
            try:
                now=self.clock().astimezone(IST)
                if now.date()!=self.login_day and now.hour>=6:
                    self.disconnect(expired=True); continue
                day=str(now.date())
                if self.last_refresh_attempt != day:
                    self.last_refresh_attempt=day; self.master_attempts=0
                if (not self.master_at or stamp(self.master_at).astimezone(IST).date()!=now.date()) and self.master_attempts<3 and time.monotonic()>=self.next_master_retry:
                    self.master_attempts+=1
                    self.next_master_retry=time.monotonic()+60
                    self.load_master(self.adapter.instruments())
                if not self.master_at: continue
                if self.ticker is None: self.connect_stream()
                self.check_stream()
                if time.monotonic()-self.last_reconcile>=3:
                    self.roll(); self.reconcile(); self.last_reconcile=time.monotonic()
                self.persist()
                for extension in list(self.extensions.values()):
                    extension.cycle()  # Extensions trap their own errors; streaming is unaffected.
            except Exception as exc:
                if type(exc).__name__=='TokenException': self.disconnect(expired=True)
                else:
                    self.error_code='COLLECTOR_'+type(exc).__name__.upper()
                    self.event(self.error_code)
                    self.stop_event.wait(5)
