import csv
import io
import shutil
from pathlib import Path
import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from backend.db import ROOT, versions, benchmarks, sources, evidence, migrate
from backend.import_archive import import_archive, read_archive, STATS
from backend.main import create_app

ARCHIVE = ROOT / 'reports/backfill_5y'

@pytest.fixture()
def db(tmp_path):
    bind=sa.create_engine('sqlite:///'+(tmp_path/'app.sqlite').as_posix())
    import_archive(ARCHIVE,bind)
    yield bind
    bind.dispose()

def test_idempotent_exact_source_and_pair_reconciliation(db):
    before={p.name:p.read_bytes() for p in ARCHIVE.glob('*.csv')}
    result=import_archive(ARCHIVE,db)
    assert result['reused'] and result['validated_pairs']==1231
    assert result['matched_sessions']==1238 and result['scheduled_sessions']==1242
    with db.connect() as c:
        assert c.scalar(sa.select(sa.func.count()).select_from(versions))==1
        assert c.scalar(sa.select(sa.func.count()).select_from(benchmarks))==180
        rows=list(c.execute(sa.select(benchmarks.c.record)).scalars())
    assert sorted(rows,key=str)==sorted(list(csv.DictReader(io.StringIO(before['dte_benchmarks.csv'].decode()))),key=str)
    assert before=={p.name:p.read_bytes() for p in ARCHIVE.glob('*.csv')}

def test_api_all_stats_match_source(db):
    client=TestClient(create_app(db))
    for w in ['5Y','1Y','3M','4W']:
        for f in ['all_nearest','weekly','monthly']:
            for m in ['ce_pct_spot','pe_pct_spot','straddle_pct_spot']:
                response=client.get('/api/v1/benchmarks',params={'window':w,'family':f,'metric':m}).json()
                original=[r for r in csv.DictReader((ARCHIVE/'dte_benchmarks.csv').open()) if r['window']==w and r['family']==f and r['metric']==m]
                for a,b in zip(response['rows'],original):
                    for stat in STATS: assert a[stat]==(float(b[stat]) if b[stat] else None)
    r=client.get('/api/v1/benchmarks?dte=3&reference_spot=25800.6').json()['rows'][0]
    assert r['mean']==pytest.approx(1.1979014481296153)
    assert r['equivalent_mean_points']==pytest.approx(r['mean']*258.006)

def test_unavailable_validation_export_lineage(db):
    c=TestClient(create_app(db))
    assert c.get('/api/v1/benchmarks?index=BANKNIFTY').json()['rows']==[]
    for q in ['dte=0','window=10Y','reference_spot=-1','index=FAKE','reference_spot=nan']:
        assert c.get('/api/v1/benchmarks?'+q).status_code==422
    assert c.get('/api/v1/benchmarks?version=missing').status_code==404
    assert c.get('/api/v1/sources/missing').status_code==404
    h=c.get('/api/v1/health/sources').json()
    src=h['sources'][0]
    assert c.get('/api/v1/sources/'+src['id']).json()['rows'][0]['row_number']==2
    export=c.get('/api/v1/benchmarks/export?window=4W&dte=3')
    rows=list(csv.DictReader(io.StringIO(export.text)))
    assert len(rows)==1 and rows[0]['p95']==''
    assert c.get('/api/v1/system/status').json()['execution_enabled'] is False
    # The only mutations: Kite session controls, chain selection, M6 execution and the Paper/Real switch (default Paper).
    paper={('/api/v1/strategy-lab/execute','post'),('/api/v1/execution/runs/{run_id}/apply','post'),('/api/v1/execution/runs/{run_id}/legs/close','post'),
           ('/api/v1/execution/runs/{run_id}/close','post'),('/api/v1/execution/runs/{run_id}/mode','put'),('/api/v1/execution/runs/{run_id}/actions/{action_id}/{decision}','post'),
           ('/api/v1/execution/settings','put'),('/api/v1/paper/account/reset','post')}
    # M9 review: run a report and record a decision on a finding; neither changes a trading parameter.
    paper|={('/api/v1/review/run','post'),('/api/v1/review/decisions','post')}
    # Double diagonal: Paper-only entry, weekly re-entry and its settings (Real mode is refused server-side).
    paper|={('/api/v1/diagonal/execute','post'),('/api/v1/diagonal/runs/{run_id}/roll','post'),('/api/v1/diagonal/runs/{run_id}/settings','put')}
    # M11 call-income: open/close a spread run, ETF settings, and the sweep action.
    paper|={('/api/v1/call-income/open','post'),('/api/v1/call-income/{run_id}/close','post'),('/api/v1/call-income/etf/settings','put'),('/api/v1/call-income/sweep','post')}
    allowed={('/api/v1/kite/disconnect','post'),('/api/v1/kite/reconnect','post'),('/api/v1/market/selection','put')}|paper
    assert all(method=='get' or (path,method) in allowed for path,ops in c.get('/openapi.json').json()['paths'].items() for method in ops)

def test_invalid_import_is_atomic(db,tmp_path):
    shutil.copy(ARCHIVE/'dte_benchmarks.csv',tmp_path)
    p=tmp_path/'dte_benchmarks.csv'
    p.write_text(p.read_text()+p.read_text().splitlines()[1]+'\n')
    with pytest.raises(ValueError,match='180'): import_archive(tmp_path,db)
    with db.connect() as c: assert c.scalar(sa.select(sa.func.count()).select_from(benchmarks))==180

def test_migration_rollback(tmp_path):
    bind=sa.create_engine('sqlite:///'+(tmp_path/'rollback.sqlite').as_posix())
    migrate(bind)
    config=Config();config.set_main_option('script_location',str(ROOT/'backend/migrations'))
    with bind.begin() as con:
        config.attributes['connection']=con
        command.downgrade(config,'base')
    assert 'premium_benchmarks' not in sa.inspect(bind).get_table_names()
    migrate(bind)
    assert 'premium_benchmarks' in sa.inspect(bind).get_table_names()
