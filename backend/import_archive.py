"""Read existing artifacts only. No downloads or historical recalculation writes."""
import argparse
import csv
import hashlib
import io
import itertools
import json
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from uuid import uuid4
import sqlalchemy as sa
from backend.db import engine, migrate, versions, benchmarks, sources, evidence, jobs

STATS = ['mean','median','stddev','minimum','maximum','p10','p25','p50','p75','p90','p95']
FILES = ['dte_benchmarks.csv','atm_pairs_5y.csv','coverage_by_date.csv','exceptions.csv','download_manifest.csv','source_audit.csv','imported_spot_history.csv']

def read_archive(folder):
    blobs = {name: (folder / name).read_bytes() for name in FILES if (folder / name).exists()}
    if 'dte_benchmarks.csv' not in blobs:
        raise ValueError('dte_benchmarks.csv is required')
    records = {name: list(csv.DictReader(io.StringIO(blob.decode('utf-8-sig')))) for name, blob in blobs.items()}
    rows = records['dte_benchmarks.csv']
    expected = set(itertools.product(['5Y','1Y','3M','4W'], range(1,6), ['all_nearest','weekly','monthly'], ['ce_pct_spot','pe_pct_spot','straddle_pct_spot']))
    keys = [(r['window'], int(r['dte']), r['family'], r['metric']) for r in rows]
    if len(rows) != 180 or set(keys) != expected:
        raise ValueError('Expected exactly 180 unique benchmark keys')
    if len({r['asof_date'] for r in rows}) != 1 or len({r['algorithm_version'] for r in rows}) != 1:
        raise ValueError('Mixed snapshot dates or algorithms')
    for r in rows:
        date.fromisoformat(r['asof_date'])
        for field in STATS:
            if r[field] and not Decimal(r[field]).is_finite():
                raise ValueError('Non-finite statistic')
        if int(r['n_valid']) < 0 or r['quality'] not in ['OK','LIMITED_TAIL_SAMPLE','LOW_SAMPLE','VERY_LOW_SAMPLE'] or r['coverage_quality'] not in ['QUALIFIED','PARTIAL']:
            raise ValueError('Invalid sample or quality')
    keyed = dict(zip(keys, rows))
    for w,d,f in itertools.product(['5Y','1Y','3M','4W'], range(1,6), ['all_nearest','weekly','monthly']):
        group = [keyed[w,d,f,m]['mean'] for m in ['ce_pct_spot','pe_pct_spot','straddle_pct_spot']]
        if all(group) and abs(Decimal(group[0])+Decimal(group[1])-Decimal(group[2])) > Decimal('0.00000001'):
            raise ValueError('CE + PE mean does not reconcile')
    pairs = [p for p in records.get('atm_pairs_5y.csv', []) if p['quality_status']=='VALID']
    if len({p['trade_date'] for p in pairs}) != len(pairs):
        raise ValueError('Duplicate valid pair dates')
    spot_rows = {r['trade_date']:r for r in records.get('imported_spot_history.csv', [])}
    for p in pairs:
        spot = Decimal(p['nifty_close'])
        if spot_rows and (p['trade_date'] not in spot_rows or Decimal(spot_rows[p['trade_date']]['nifty_close']) != spot):
            raise ValueError('Independent spot history mismatch')
        for leg, field in [('ce','ce_close'),('pe','pe_close'),('straddle','straddle_points')]:
            if spot <= 0 or abs(100*Decimal(p[field])/spot-Decimal(p[leg+'_pct_spot'])) > Decimal('0.000001'):
                raise ValueError('Pair normalization mismatch on '+p['trade_date'])
        if abs(Decimal(p['ce_close'])+Decimal(p['pe_close'])-Decimal(p['straddle_points'])) > Decimal('0.000001'):
            raise ValueError('Pair premium mismatch')
    coverage = [r for r in records.get('coverage_by_date.csv',[]) if r['is_open']=='True']
    outcomes = {status: sum(r['status']==status for r in coverage) for status in sorted({r['status'] for r in coverage})}
    summary = {'benchmark_rows':len(rows), 'validated_pairs':len(pairs) if 'atm_pairs_5y.csv' in records else None,
        'scheduled_sessions':len(coverage) or None, 'outcomes':outcomes,
        'matched_sessions':sum(r['status']!='MISSING_INPUT' for r in coverage) if coverage else None,
        'exceptions':len(records.get('exceptions.csv',[])), 'pair_validation':'PASSED' if pairs else 'NOT_AVAILABLE'}
    digests = {name:hashlib.sha256(blob).hexdigest() for name,blob in blobs.items()}
    version = hashlib.sha256(json.dumps(digests,sort_keys=True).encode()).hexdigest()
    return version, records, digests, summary

def import_archive(folder, bind, dry_run=False):
    if dry_run:
        version, records, digests, summary = read_archive(folder)
        return dict(summary, version=version, dry_run=True)
    migrate(bind)
    job = str(uuid4())
    with bind.begin() as con:
        con.execute(jobs.insert().values(id=job, started_at=datetime.now(timezone.utc), status='RUNNING', summary={}))
    try:
        version, records, digests, summary = read_archive(folder)
        with bind.begin() as con:
            # Serialize imports in PostgreSQL so concurrent startups remain idempotent.
            if bind.dialect.name == 'postgresql':
                con.execute(sa.text('SELECT pg_advisory_xact_lock(740011)'))
            exists = con.execute(sa.select(versions.c.id).where(versions.c.id==version)).first()
            if not exists:
                first = records['dte_benchmarks.csv'][0]
                con.execute(versions.insert().values(id=version, asof_date=date.fromisoformat(first['asof_date']), created_at=datetime.now(timezone.utc), algorithm_version=first['algorithm_version'], summary=summary))
                for r in records['dte_benchmarks.csv']:
                    con.execute(benchmarks.insert().values(version_id=version, window=r['window'], dte=int(r['dte']), family=r['family'], metric=r['metric'], n_valid=int(r['n_valid']), record=r, **{k:Decimal(r[k]) if r[k] else None for k in STATS}))
                for name, rows in records.items():
                    sid = hashlib.sha256((version+name).encode()).hexdigest()
                    con.execute(sources.insert().values(id=sid, version_id=version, filename=name, sha256=digests[name], record_count=len(rows)))
                    if rows:
                        con.execute(evidence.insert(), [{'source_id':sid,'row_number':i+2,'record':r} for i,r in enumerate(rows)])
            con.execute(jobs.update().where(jobs.c.id==job).values(status='SUCCEEDED',finished_at=datetime.now(timezone.utc),summary=dict(summary,version=version,reused=bool(exists))))
        return dict(summary, version=version, reused=bool(exists))
    except Exception as exc:
        with bind.begin() as con:
            con.execute(jobs.update().where(jobs.c.id==job).values(status='FAILED',finished_at=datetime.now(timezone.utc),summary={'error':str(exc)}))
        raise

if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--input',type=Path,default=Path('reports/backfill_5y'))
    parser.add_argument('--dry-run',action='store_true')
    args = parser.parse_args()
    print(json.dumps(import_archive(args.input,engine(),args.dry_run),indent=2))
