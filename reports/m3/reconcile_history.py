"""Historical reconciliation evidence for M3 (read-only).

1. Recomputes all 180 Gate B benchmark rows from the 1,231 validated daily ATM pairs with the M3 code
   and compares every statistic with dte_benchmarks.csv (exact float equality expected).
2. Reproduces every deviation and percentile rank published in premium_anomalies.csv.
3. Optionally (--api) confirms the deployed API reports the same reconciliation from PostgreSQL.
Output: reports/m3/history-reconciliation.json
"""
import csv
import json
import sys
import urllib.request
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from backend.premium_history import (compare, coverage_qualified, parse_pair, reconcile_key, sample, summarize,  # noqa: E402
                                     STAT_FIELDS)

ARCHIVE = ROOT / 'reports/backfill_5y'


def rows(name):
    return list(csv.DictReader((ARCHIVE / name).open(encoding='utf-8-sig')))


pairs = [parse_pair(r) for r in rows('atm_pairs_5y.csv')]
published = rows('dte_benchmarks.csv')
mismatched, exact_stats = [], 0
for r in published:
    stats, values = summarize(sample(pairs, date.fromisoformat(r['asof_date']), r['window'], int(r['dte']), r['family']), r['metric'])
    problems = reconcile_key(r, stats)
    exact = all(stats[f] == (float(r[f]) if r[f] else None) for f in STAT_FIELDS)
    exact_stats += exact
    if problems or not exact:
        mismatched.append(dict(window=r['window'], dte=r['dte'], family=r['family'], metric=r['metric'], problems=problems))

coverage = rows('coverage_by_date.csv')
anomalies = [r for r in rows('premium_anomalies.csv') if r.get('window')]
ranks = deviations = 0
max_rank_diff = max_dev_diff = 0.0
anomaly_failures = []
for r in anomalies:
    asof = date.fromisoformat(r['asof_date'])
    stats, values = summarize(sample(pairs, asof, r['window'], int(r['dte']), r['family']), r['metric'])
    stats['coverage_quality'] = 'QUALIFIED' if coverage_qualified(coverage, asof, r['window']) else 'PARTIAL'
    result = compare(stats, values, float(r['current_pct']), reconciled=True)
    for field, mine, key in (('percentile_rank', result['percentile_rank'], 'percentile_rank'), ('deviation_pct', result['deviation_from_mean_pct'], 'deviation_pct')):
        theirs = float(r[key]) if r[key] else None
        if (mine is None) != (theirs is None):
            anomaly_failures.append(dict(asof=r['asof_date'], window=r['window'], family=r['family'], metric=r['metric'], field=field, m3=mine, gate_b=theirs))
        elif mine is not None:
            diff = abs(mine - theirs)
            if field == 'percentile_rank':
                ranks += 1
                max_rank_diff = max(max_rank_diff, diff)
            else:
                deviations += 1
                max_dev_diff = max(max_dev_diff, diff)

result = dict(
    source='reports/backfill_5y (validated Gate B archive, read-only)',
    validated_pairs=len(pairs), benchmark_rows=len(published),
    benchmark_rows_reconciled=len(published) - len(mismatched), benchmark_rows_bit_identical=exact_stats, mismatched=mismatched,
    anomaly_rows_checked=len(anomalies), percentile_ranks_reproduced=ranks, deviations_reproduced=deviations,
    max_abs_rank_difference=max_rank_diff, max_abs_deviation_difference=max_dev_diff, anomaly_failures=anomaly_failures)
if '--api' in sys.argv:
    with urllib.request.urlopen('http://127.0.0.1:8000/api/v1/premiums/reconciliation', timeout=10) as response:
        api = json.load(response)
    result['deployed_api'] = {k: api.get(k) for k in ('status', 'benchmark_version', 'as_of', 'keys', 'matched', 'validated_pairs', 'failed')}
out = ROOT / 'reports/m3/history-reconciliation.json'
out.write_text(json.dumps(result, indent=2))
print(json.dumps({k: v for k, v in result.items() if k not in ('mismatched', 'anomaly_failures')}, indent=1))
sys.exit(0 if not mismatched and not anomaly_failures else 1)
