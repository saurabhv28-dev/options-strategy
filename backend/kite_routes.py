"""Loopback browser boundary. Broker tokens never enter a JSON response."""
import asyncio
import os
import secrets
import time
from datetime import date
from typing import Literal
from urllib.parse import urlencode
from fastapi import HTTPException, Request, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from backend.kite_adapter import CALLBACK, UI
from backend.recorder_credentials import publish_session

Index=Literal['NIFTY','BANKNIFTY']
ORIGINS={'http://localhost:5173','http://127.0.0.1:5173','http://127.0.0.1:8765','http://127.0.0.1:8000'}
class Selection(BaseModel):
    index: Index
    expiry: date
    radius: Literal[3,5,10]=5
class Quote(BaseModel):
    instrument_uid:str
    instrument_token:int
    ltp:float
    bid:float|None=None
    ask:float|None=None
    oi:float|None=None
    volume:float|None=None
    oi_change:float|None=None
    iv:float|None=None
    exchange_ts:str|None=None
    received_at:str
    source:str
    quality:str
    data_status:str|None=None
    close:float|None=None
class Snapshot(BaseModel):
    schema_version:str='1.0'
    index:Index
    source:str
    data_status:str
    spot:float|None
    spot_change_points:float|None
    spot_change_pct:float|None
    exchange_ts:str|None
    received_at:str|None
    selected_expiry:str|None
    trading_dte:int|None
    expiry_family:str|None
    atm_strike:float|None
    atm_call:Quote|None
    atm_put:Quote|None
    straddle_ltp:float|None
    ce_pct_spot:float|None
    pe_pct_spot:float|None
    straddle_pct_spot:float|None
    benchmark_comparison_status:str
    error_reasons:list[str]
    session_type:str
    is_market_open:bool
    roll_context:str|None
class MarketPayload(BaseModel):
    schema_version:str='1.0'
    epoch:str
    sequence:int
    server_time:str
    indices:list[Snapshot]
    status:dict

def mount(app,service,benchmarks):
    from fastapi.middleware.cors import CORSMiddleware
    app.add_middleware(CORSMiddleware,allow_origins=["http://localhost:5173","http://127.0.0.1:5173"],allow_credentials=True,allow_methods=["POST","PUT"],allow_headers=["Content-Type","X-Research-Action"])
    pending={}
    browser_sessions={}
    handoffs={}
    def guard(request):
        if request.headers.get('origin') not in ORIGINS or request.headers.get('x-research-action')!='1': raise HTTPException(403,'Same-origin user action required')
        session=request.cookies.get('kite_session','')
        if browser_sessions.get(session,0)<time.monotonic(): raise HTTPException(401,'Login required')
        if not service.authenticated: raise HTTPException(401,'Login required')
    app.state.guard=guard
    @app.middleware('http')
    async def local_security(request,call_next):
        if request.url.hostname not in {'localhost','127.0.0.1','testserver','api'}:
            from fastapi.responses import JSONResponse
            return JSONResponse({'error':{'code':'LOCAL_ONLY'}},status_code=403)
        response=await call_next(request)
        if 'kite' in request.url.path:
            response.headers['Cache-Control']='no-store'
            response.headers['Referrer-Policy']='no-referrer'
        return response
    @app.get('/api/v1/kite/status')
    def status()->dict: return service.status()
    @app.get('/api/v1/kite/auth/start')
    def auth_start(request:Request):
        # Always set the binding cookie on the callback host, not localhost.
        if request.url.hostname!='127.0.0.1' or request.url.port!=8765:
            return RedirectResponse('http://127.0.0.1:8765/api/v1/kite/auth/start',status_code=303)
        if not service.settings.configured or service.settings.error: raise HTTPException(503,service.settings.error or 'NOT_CONFIGURED')
        now=time.monotonic()
        for key in list(pending):
            if pending[key][1]<now: pending.pop(key,None)
        if len(pending)>=20: raise HTTPException(429,'Too many pending logins')
        state,binding=secrets.token_urlsafe(32),secrets.token_urlsafe(32)
        pending[state]=(binding,now+300)
        response=RedirectResponse(service.adapter.login_url()+'&'+urlencode({'redirect_params':urlencode({'state':state})}),status_code=303)
        response.set_cookie('kite_login',binding,max_age=300,httponly=True,samesite='lax',path='/')
        return response
    @app.get('/api/v1/kite/auth/callback',include_in_schema=False)
    @app.get('/kite/callback')
    def callback(request:Request):
        state=request.query_params.get('state','')
        token=request.query_params.get('request_token','')
        with service.lock:
            entry=pending.pop(state,None)
            valid=entry and entry[1]>=time.monotonic() and secrets.compare_digest(entry[0],request.cookies.get('kite_login',''))
            response=RedirectResponse(UI,status_code=303)
            response.delete_cookie('kite_login',path='/')
            if not valid or not token:
                service.error_code='AUTH_CALLBACK_REJECTED'
                service.event('AUTH_CALLBACK_REJECTED')
            elif service.authenticate(token):
                path = os.environ.get('RECORDER_DESK_SESSION_FILE')
                if path:
                    try:
                        publish_session(path, service.adapter, service.clock())
                    except (OSError, ValueError):
                        service.event('RECORDER_SESSION_HANDOFF_FAILED')
                browser_sessions.clear()
                sid=secrets.token_urlsafe(32)
                browser_sessions[sid]=time.monotonic()+24*3600
                handoff=secrets.token_urlsafe(32)
                handoffs[handoff]=(sid,time.monotonic()+30)
                response=RedirectResponse('http://localhost:5173/api/v1/kite/auth/finish?code='+handoff,status_code=303)
                response.delete_cookie('kite_login',path='/')
            return response
    @app.get('/api/v1/kite/auth/finish',include_in_schema=False)
    def finish(request:Request):
        entry=handoffs.pop(request.query_params.get('code',''),None)
        response=RedirectResponse(UI,status_code=303)
        if entry and entry[1]>=time.monotonic():
            response.set_cookie('kite_session',entry[0],max_age=86400,httponly=True,samesite='strict',path='/')
        return response
    @app.post('/api/v1/kite/disconnect')
    def disconnect(request:Request)->dict:
        guard(request); service.disconnect(); browser_sessions.clear()
        return service.status()
    @app.post('/api/v1/kite/reconnect')
    def reconnect(request:Request)->dict:
        guard(request)
        service.restart_stream(manual=True)
        return service.status()
    @app.put('/api/v1/market/selection')
    def selection(body:Selection,request:Request)->dict:
        guard(request)
        try: service.selection(body.index,str(body.expiry),body.radius)
        except ValueError: raise HTTPException(422,'EXPIRY_NOT_LISTED')
        return service.snapshot(body.index)
    @app.get('/api/v1/market/snapshot',response_model=MarketPayload)
    def snapshot(indices:str='NIFTY,BANKNIFTY'):
        wanted=indices.split(',')
        if not wanted or any(i not in ('NIFTY','BANKNIFTY') for i in wanted): raise HTTPException(422,'Unknown index')
        payload=service.payload(); payload['indices']=[s for s in payload['indices'] if s['index'] in wanted]
        return payload
    @app.get('/api/v1/expiries')
    def expiries(index:Index='NIFTY')->list[dict]: return service.expiries(index)
    @app.get('/api/v1/options/chain')
    def chain(index:Index='NIFTY',expiry:date|None=None,radius:int=Query(5))->dict:
        if radius not in (3,5,10): raise HTTPException(422,'Radius must be 3, 5 or 10')
        return service.chain(index,str(expiry) if expiry else None,radius)
    @app.get('/api/v1/benchmarks/compare')
    def compare(index:Index='NIFTY',expiry:date|None=None,window:Literal['5Y','1Y','3M','4W']='5Y',metric:Literal['ce_pct_spot','pe_pct_spot','straddle_pct_spot']='straddle_pct_spot',family:Literal['all_nearest','weekly','monthly']|None=None)->dict:
        s=service.snapshot(index)
        base=dict(index=index,status='UNAVAILABLE',observation_basis='INDICATIVE_VS_EOD',reason=None,
            explanation='Current intraday premium compared with historical end-of-day premiums; not a statistically equivalent percentile.',current_pct=None,mean_pct=None,deviation_from_mean_pct=None,percentile_bracket=None,percentile_rank=None)
        if index=='BANKNIFTY': return dict(base,status='NOT_AVAILABLE',reason='BANK NIFTY history has not been validated.')
        if expiry and str(expiry)!=s['selected_expiry']: return dict(base,reason='EXPIRY_NOT_SUBSCRIBED')
        if s['trading_dte'] not in range(1,6): return dict(base,reason='DTE_OUT_OF_RANGE_OR_CALENDAR_UNVERIFIED')
        if not s['expiry_family'] or (family and family!='all_nearest' and family!=s['expiry_family']): return dict(base,reason='EXPIRY_FAMILY_UNVERIFIED_OR_MISMATCH')
        if family=='all_nearest' and str(expiry or s['selected_expiry'])!=service.expiries(index)[0]['expiry']: return dict(base,reason='NOT_NEAREST_EXPIRY')
        current=s[metric]
        if current is None: return dict(base,reason='INVALID_QUOTE')
        result=benchmarks(index=index,family=family or s['expiry_family'],window=window,metric=metric,dte=s['trading_dte'],reference_spot=None,version=None)
        if not result.rows: return dict(base,reason='MISSING_BENCHMARK')
        r=result.rows[0]
        provenance=dict(benchmark_version=result.benchmark_version,as_of=str(result.as_of),n_valid=r.n_valid,quality=r.quality,coverage_quality=r.coverage_quality,window=window,metric=metric,family=result.family,trading_dte=r.trading_dte)
        if not r.mean or r.n_valid<20: return dict(base,**provenance,status='INSUFFICIENT_DATA',reason='INADEQUATE_SAMPLES_OR_ZERO_MEAN')
        points=[(p,getattr(r,p.lower())) for p in ['P10','P25','P50','P75','P90','P95'] if getattr(r,p.lower()) is not None]
        lower=max([p for p,v in points if v<=current],key=lambda p:int(p[1:]),default='below first available quantile')
        upper=next((p for p,v in points if v>current),'above last available quantile')
        return dict(base,**provenance,status='INDICATIVE_VS_EOD',current_pct=current,mean_pct=r.mean,deviation_from_mean_pct=100*(current/r.mean-1),percentile_bracket=f'{lower} – {upper}' if points else None)
    @app.websocket('/ws/v1/market')
    async def market_ws(ws:WebSocket):
        if ws.headers.get('origin') not in ORIGINS:
            await ws.close(code=1008); return
        await ws.accept()
        try:
            while True:
                await ws.send_json(service.payload())
                await asyncio.sleep(0.5)
        except (WebSocketDisconnect,RuntimeError): pass
