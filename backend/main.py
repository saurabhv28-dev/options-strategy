import csv
import io
import os
from datetime import date, datetime
from typing import Literal
from uuid import uuid4
import sqlalchemy as sa
from fastapi import FastAPI, Query, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel
from backend.db import engine, versions, benchmarks, sources, evidence, jobs
from backend.import_archive import STATS
from backend.market_data import MarketService
from backend.kite_routes import mount
from backend.premium_engine import PremiumEngine
from backend.premium_routes import mount_premiums
from backend.regime_service import RegimeService
from backend.regime_routes import mount_regimes
from backend.straddle_routes import mount_straddle
from backend.indicator_service import IndicatorService
from backend.execution_service import ExecutionService
from backend.feed_recorder import FeedRecorder
from backend.archive_feeds import ArchiveFeeds
from backend.feed_routes import mount_feed
from backend.strategy_routes import mount_strategy
from backend.review_service import ReviewService
from backend.review_routes import mount_review
from backend.diagonal_routes import mount_diagonal
from backend.theta_stall_routes import mount_theta_stall
from backend.call_income_routes import mount_call_income
from backend.cash_routes import mount_cash
from backend.point_tracker_routes import mount_point_tracker
from backend.replay_service import ReplayManager
from backend.replay_routes import mount_replay
from backend.strategy_replay_routes import ReplayJobs, mount_strategy_replay
from contextlib import asynccontextmanager

Index = Literal['NIFTY','BANKNIFTY']
Family = Literal['all_nearest','weekly','monthly']
Window = Literal['5Y','1Y','3M','4W']
Metric = Literal['ce_pct_spot','pe_pct_spot','straddle_pct_spot']

class BenchmarkRow(BaseModel):
    trading_dte: int
    n_valid: int
    unique_cycles: int | None
    earliest: str | None
    latest: str | None
    mean: float | None
    median: float | None
    stddev: float | None
    minimum: float | None
    maximum: float | None
    p10: float | None
    p25: float | None
    p50: float | None
    p75: float | None
    p90: float | None
    p95: float | None
    quality: str
    coverage_quality: str
    algorithm_version: str
    equivalent_mean_points: float | None

class BenchmarkResponse(BaseModel):
    schema_version: str = '1.0'
    index: Index
    as_of: date | None = None
    source: str = 'NSE_EOD_GATE_B'
    data_status: Literal['HISTORICAL','NOT_AVAILABLE']
    reason: str | None = None
    benchmark_version: str | None = None
    family: Family
    window: Window
    metric: Metric
    unit: str = 'pct_spot'
    reference_spot: float | None = None
    rows: list[BenchmarkRow] = []

def create_app(bind=None, market=None, premiums=None, regimes=None, indicators=None, execution=None, feed=None, review=None):
    db = bind if bind is not None else engine()
    service = market or MarketService(db)
    premium = (premiums or PremiumEngine(service, db)).attach()
    regime = (regimes or RegimeService(service, premium, db)).attach()
    indicator = (indicators or IndicatorService(service, regime)).attach()
    executor = (execution or ExecutionService(service, premium, regime, db)).attach()
    archive_url = os.environ.get('FEED_ARCHIVE_DATABASE_URL') if bind is None else None
    if archive_url and feed is None:
        archive = sa.create_engine(archive_url, pool_size=2, max_overflow=0, pool_timeout=3, pool_pre_ping=True,
                                   connect_args={'connect_timeout': 3, 'options': '-c default_transaction_read_only=on -c statement_timeout=180000'})
        recorder = ArchiveFeeds(service, db, archive, date.fromisoformat(os.environ['FEED_ARCHIVE_FROM']),
                                os.environ.get('FEED_RECORDER_STATUS_URL'))
    else:
        recorder = (feed or FeedRecorder(service, db)).attach()
    reviewer = review or ReviewService(service, premium, regime, executor, db)
    strategy_replays = ReplayJobs(db, service.calendar, recorder if isinstance(recorder, ArchiveFeeds) else None)
    @asynccontextmanager
    async def lifespan(app):
        recorder.start()
        try:
            service.start()
            executor.start_square_off()
            regime.start()
            reviewer.start()
            strategy_replays.recover()
            yield
        finally:
            strategy_replays.shutdown()
            reviewer.stop()
            regime.stop()
            executor.stop_square_off()
            service.stop()
            recorder.stop()
    app = FastAPI(title='Options Intelligence · research and paper execution',version='1.1.0', lifespan=lifespan)
    db = bind if bind is not None else engine()

    @app.middleware('http')
    async def request_id(request: Request, call_next):
        request.state.request_id = str(uuid4())
        response = await call_next(request)
        response.headers['X-Request-ID'] = request.state.request_id
        return response

    def error(request, code, message, status):
        return JSONResponse(status_code=status,content={'schema_version':'1.0','error':{'code':code,'message':message,'request_id':request.state.request_id}})

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return error(request,'INVALID_QUERY',str(exc),422)

    @app.exception_handler(HTTPException)
    async def unavailable(request, exc):
        return error(request,'NOT_AVAILABLE',str(exc.detail),exc.status_code)

    @app.exception_handler(sa.exc.SQLAlchemyError)
    async def database_error(request, exc):
        return error(request,'DATABASE_UNAVAILABLE','Database unavailable or migrations pending',503)

    def latest(con):
        return con.execute(sa.select(versions).order_by(versions.c.asof_date.desc(),versions.c.created_at.desc()).limit(1)).mappings().first()

    @app.get('/api/v1/system/status')
    def status() -> dict:
        with db.connect() as con:
            con.execute(sa.select(sa.literal(1)))
        s = service.status()
        return {'schema_version':'1.0','mode':'LIVE_EXECUTION' if executor.mode=='LIVE' else 'PAPER_EXECUTION','live_feed':s['stream_status'],'session_status':s['session_status'],
                'execution_enabled':executor.mode=='LIVE','execution_mode':executor.mode,'live_orders_on_server':executor.broker.enabled,
                'paper_execution':executor.db is not None,'milestone':'M8'}

    @app.get('/api/v1/indices')
    def indices() -> list[dict]:
        return [{'index':i,'live_status':service.snapshot(i)['data_status'],'historical_status':'AVAILABLE' if i=='NIFTY' else 'NOT_AVAILABLE'} for i in ['NIFTY','BANKNIFTY']]

    @app.get('/api/v1/benchmarks',response_model=BenchmarkResponse)
    def get_benchmarks(index:Index='NIFTY',family:Family='all_nearest',window:Window='5Y',metric:Metric='straddle_pct_spot',dte:int|None=Query(None,ge=1,le=5),reference_spot:float|None=Query(None,gt=0,le=10000000),version:str|None=None):
        result = dict(index=index,family=family,window=window,metric=metric,reference_spot=reference_spot,data_status='NOT_AVAILABLE',rows=[])
        if index=='BANKNIFTY':
            return BenchmarkResponse(**result,reason='BANK NIFTY history has not been validated.')
        with db.connect() as con:
            v = con.execute(sa.select(versions).where(versions.c.id==version)).mappings().first() if version else latest(con)
            if not v:
                if version: raise HTTPException(404,'Unknown benchmark version')
                return BenchmarkResponse(**result,reason='No historical snapshot imported.')
            query = sa.select(benchmarks).where(benchmarks.c.version_id==v['id'],benchmarks.c.family==family,benchmarks.c.window==window,benchmarks.c.metric==metric)
            if dte is not None: query = query.where(benchmarks.c.dte==dte)
            for row in con.execute(query.order_by(benchmarks.c.dte)).mappings():
                r = row['record']
                # Original decimal text is the canonical source, avoiding binary/SQLite rounding.
                stats = {k:float(r[k]) if r[k] else None for k in STATS}
                result['rows'].append(dict(trading_dte=row['dte'],n_valid=row['n_valid'],unique_cycles=int(r['unique_cycles']) if r['unique_cycles'] else None,earliest=r['earliest'] or None,latest=r['latest'] or None,quality=r['quality'],coverage_quality=r['coverage_quality'],algorithm_version=r['algorithm_version'],equivalent_mean_points=stats['mean']/100*reference_spot if reference_spot and stats['mean'] is not None else None,**stats))
            result.update(as_of=v['asof_date'],benchmark_version=v['id'],data_status='HISTORICAL')
        return BenchmarkResponse(**result)

    @app.get('/api/v1/benchmarks/export')
    def export(index:Index='NIFTY',family:Family='all_nearest',window:Window='5Y',metric:Metric='straddle_pct_spot',dte:int|None=Query(None,ge=1,le=5),reference_spot:float|None=Query(None,gt=0,le=10000000),version:str|None=None):
        result = get_benchmarks(index,family,window,metric,dte,reference_spot,version)
        if not result.rows: raise HTTPException(404,result.reason)
        output = io.StringIO()
        rows = [dict(as_of=str(result.as_of),version=result.benchmark_version,index=index,family=family,window=window,metric=metric,unit='pct_spot',reference_spot=reference_spot,**r.model_dump()) for r in result.rows]
        writer = csv.DictWriter(output,fieldnames=list(rows[0]))
        writer.writeheader(); writer.writerows(rows)
        return Response(output.getvalue(),media_type='text/csv',headers={'Content-Disposition':'attachment; filename="benchmarks.csv"'})

    @app.get('/api/v1/health/sources')
    def health() -> dict:
        with db.connect() as con:
            v = latest(con)
            manifest = list(con.execute(sa.select(sources).where(sources.c.version_id==v['id'])).mappings()) if v else []
        return {'data_status':'HISTORICAL' if v else 'NOT_AVAILABLE','as_of':v['asof_date'] if v else None,'version':v['id'] if v else None,'summary':v['summary'] if v else {},'sources':[dict(r) for r in manifest], 'kite':service.status(),'live_feed':service.snapshot('NIFTY')['data_status'],'premium_engine':premium.status(),'regime_engine':regime.status(),'execution_engine':executor.status(),'feed_recorder':recorder.status(),'performance_review':reviewer.status(),'indicators':{i:indicator.panel(i).get('status') for i in ['NIFTY','BANKNIFTY']},'vix':service.vix(),'bank_history':'NOT_AVAILABLE','news':'NOT_AVAILABLE'}

    @app.get('/api/v1/health/jobs')
    def import_jobs(limit:int=Query(20,ge=1,le=100)) -> list[dict]:
        with db.connect() as con:
            return [dict(r) for r in con.execute(sa.select(jobs).order_by(jobs.c.started_at.desc()).limit(limit)).mappings()]

    @app.get('/api/v1/sources/{source_id}')
    def lineage(source_id:str,offset:int=Query(0,ge=0),limit:int=Query(20,ge=1,le=100)) -> dict:
        with db.connect() as con:
            source = con.execute(sa.select(sources).where(sources.c.id==source_id)).mappings().first()
            if not source: raise HTTPException(404,'Unknown source ID')
            rows = con.execute(sa.select(evidence.c.row_number,evidence.c.record).where(evidence.c.source_id==source_id).order_by(evidence.c.row_number).offset(offset).limit(limit)).mappings()
            return {'source':dict(source),'rows':[dict(r) for r in rows],'offset':offset,'limit':limit}
    mount(app,service,get_benchmarks)
    mount_premiums(app,premium)
    mount_regimes(app,regime)
    mount_straddle(app,premium,regime)
    mount_strategy(app,service,premium,regime,indicator,executor)
    mount_feed(app,recorder,executor)
    mount_review(app,reviewer)
    mount_diagonal(app,executor,recorder)
    mount_theta_stall(app,premium,service,recorder)
    mount_call_income(app,service,premium,regime,indicator,executor)
    mount_cash(app,service)
    mount_point_tracker(app)
    replay_mgr = ReplayManager()
    mount_replay(app, replay_mgr)
    mount_strategy_replay(app, strategy_replays)
    app.state.replay = replay_mgr
    app.state.market = service
    app.state.premiums = premium
    app.state.regimes = regime
    app.state.indicators = indicator
    app.state.execution = executor
    app.state.feed = recorder
    app.state.review = reviewer
    return app

app = create_app()
