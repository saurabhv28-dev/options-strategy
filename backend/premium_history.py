"""M3 historical premium distributions from the imported, validated Gate B EOD archive.

The sample for a window/DTE/family/metric key reproduces Gate B (app/rolling.py) exactly:
boundary(as_of, window) <= trade_date < as_of, same trading DTE, family filter (all_nearest
includes weekly and monthly), VALID pairs only. Every key is recomputed from the daily pairs and
reconciled with the imported benchmark summary before an empirical percentile rank is reported.
Suppression thresholds and the rank definition are Gate B's own (configs/backfill.json).
"""
import math
import threading
import time
from bisect import bisect_right
from calendar import monthrange
from datetime import date, timedelta
from statistics import mean, median, stdev
import sqlalchemy as sa
from backend.db import versions, benchmarks, sources, evidence

WINDOWS = ('5Y', '1Y', '3M', '4W')
FAMILIES = ('all_nearest', 'weekly', 'monthly')
METRICS = ('ce_pct_spot', 'pe_pct_spot', 'straddle_pct_spot')
DTES = (1, 2, 3, 4, 5)
HISTORY_INDEX = 'NIFTY'
# Gate B sample_limits (configs/backfill.json): deviation needs >=5 samples, quartile/decile
# percentiles and percentile rank need >=20, P95 needs >=100. Rank needs QUALIFIED coverage.
LOW_SAMPLE, RANK_MIN, TAIL_MIN = 5, 20, 100
QUANTILES = ('p10', 'p25', 'p50', 'p75', 'p90', 'p95')
STAT_FIELDS = ('mean', 'median', 'stddev', 'minimum', 'maximum') + QUANTILES
RANK_METHOD = 'Gate B empirical rank: 100 * count(historical value <= current) / n'


def boundary(asof, window):
    """Inclusive start of a lookback; identical to Gate B's calendar-month/4-week rule."""
    if window == '4W':
        return asof - timedelta(weeks=4)
    months = {'5Y': 60, '1Y': 12, '3M': 3}[window]
    y, m = divmod(asof.year * 12 + asof.month - 1 - months, 12)
    return date(y, m + 1, min(asof.day, monthrange(y, m + 1)[1]))


def parse_pair(record):
    return dict(trade_date=date.fromisoformat(record['trade_date']), expiry_date=record['expiry_date'],
                dte=int(record['dte']), family=record['family'], quality_status=record['quality_status'],
                **{m: float(record[m]) for m in METRICS})


def sample(pairs, asof, window, dte, family):
    start = boundary(asof, window)
    return [p for p in pairs if start <= p['trade_date'] < asof and p['dte'] == dte
            and (family == 'all_nearest' or p['family'] == family) and p['quality_status'] == 'VALID']


def summarize(rows, metric):
    """Gate B statistics for one sample (linear-interpolated percentiles, ddof=1 stddev)."""
    values = sorted(r[metric] for r in rows)
    n = len(values)
    out = dict(n_valid=n, unique_cycles=len({r['expiry_date'] for r in rows}),
               earliest=str(min(r['trade_date'] for r in rows)) if rows else None,
               latest=str(max(r['trade_date'] for r in rows)) if rows else None,
               **{k: None for k in STAT_FIELDS})
    if n:
        out.update(mean=mean(values), median=median(values), p50=median(values),
                   stddev=stdev(values) if n > 1 else None, minimum=values[0], maximum=values[-1])
        for p in (10, 25, 75, 90, 95):
            if n >= (TAIL_MIN if p == 95 else RANK_MIN):
                pos = (n - 1) * p / 100
                i = int(pos)
                out['p%d' % p] = values[i] + (pos - i) * (values[min(n - 1, i + 1)] - values[i])
    return out, values


def percentile_rank(values, current):
    return 100 * bisect_right(values, current) / len(values) if values else None


def coverage_qualified(coverage, asof, window, minimum=0.95):
    """Gate B qualified_window: >=95% VALID among open sessions in the lookback, excluding NO_ELIGIBLE_EXPIRY."""
    start = boundary(asof, window)
    rows = [r for r in coverage if r['is_open'] == 'True' and start <= date.fromisoformat(r['trade_date']) < asof
            and r['status'] != 'NO_ELIGIBLE_EXPIRY']
    return bool(rows) and sum(r['status'] == 'VALID' for r in rows) / len(rows) >= minimum


def _number(text):
    return float(text) if text not in (None, '') else None


def _same(a, b):
    if a is None or b is None:
        return a is None and b is None
    return math.isclose(a, b, rel_tol=1e-12, abs_tol=1e-15)


def reconcile_key(record, recomputed):
    """Compare a recomputed sample summary with the imported benchmark row; list mismatching fields."""
    mismatches = []
    if int(record['n_valid']) != recomputed['n_valid']:
        mismatches.append('n_valid')
    if record.get('unique_cycles') not in (None, '') and int(record['unique_cycles']) != recomputed['unique_cycles']:
        mismatches.append('unique_cycles')
    for field in ('earliest', 'latest'):
        if (record.get(field) or None) != recomputed[field]:
            mismatches.append(field)
    for field in STAT_FIELDS:
        if not _same(_number(record.get(field)), recomputed[field]):
            mismatches.append(field)
    return mismatches


def bracket(stats, current):
    """Position against the published quantiles that exist; suppressed quantiles stay unavailable."""
    points = [(q.upper(), stats[q]) for q in QUANTILES if stats.get(q) is not None]
    if not points:
        return None
    lower = [q for q, v in points if v <= current]
    upper = [q for q, v in points if v > current]
    if not lower:
        return 'below ' + upper[0]
    if not upper:
        return 'above ' + lower[-1]
    return lower[-1] + '–' + upper[0]


def compare(stats, values, current, reconciled, raw_available=True):
    """One window/family/metric comparison following Gate B suppression rules; never extrapolates."""
    n = stats['n_valid']
    reasons = []
    if n == 0:
        reasons.append('NO_HISTORICAL_SAMPLES')
    if stats['coverage_quality'] != 'QUALIFIED':
        reasons.append('COVERAGE_' + stats['coverage_quality'])
    if 0 < n < LOW_SAMPLE:
        reasons.append('SAMPLE_BELOW_%d' % LOW_SAMPLE)
    deviation_ok = not reasons and stats['mean'] is not None and stats['mean'] > 0
    rank_reasons = list(reasons)
    if LOW_SAMPLE <= n < RANK_MIN:
        rank_reasons.append('SAMPLE_BELOW_%d_FOR_RANK' % RANK_MIN)
    if not raw_available:
        rank_reasons.append('RAW_SAMPLES_UNAVAILABLE')
    elif not reconciled:
        rank_reasons.append('RECONCILIATION_FAILED')
    rank_ok = not rank_reasons and bool(values)
    rank = percentile_rank(values, current) if rank_ok else None
    if stats['minimum'] is None:
        position = None
    else:
        position = 'BELOW_HISTORICAL_MINIMUM' if current < stats['minimum'] else 'ABOVE_HISTORICAL_MAXIMUM' if current > stats['maximum'] else 'WITHIN_HISTORICAL_RANGE'
    status = 'AVAILABLE' if rank_ok and deviation_ok else 'DEVIATION_ONLY' if deviation_ok else 'SUPPRESSED'
    return dict(stats, current_pct=current, status=status,
                deviation_from_mean_pct=100 * (current / stats['mean'] - 1) if deviation_ok else None,
                difference_from_mean_pp=current - stats['mean'] if deviation_ok else None,
                deviation_from_median_pct=100 * (current / stats['median'] - 1) if deviation_ok and stats['median'] else None,
                percentile_rank=rank, percentile_bracket=bracket(stats, current) if deviation_ok else None,
                range_position=position if deviation_ok else None,
                suppressed_reasons=sorted(set(rank_reasons)), reconciliation='MATCHED' if reconciled else 'FAILED' if raw_available else 'NOT_AVAILABLE')


class HistorySnapshot:
    """Immutable in-memory view of one imported benchmark version."""
    def __init__(self, version, records, pair_records):
        self.version_id = version['id']
        self.as_of = version['asof_date'] if isinstance(version['asof_date'], date) else date.fromisoformat(str(version['asof_date']))
        self.algorithm_version = version['algorithm_version']
        self.raw_available = pair_records is not None
        self.pairs = [parse_pair(r) for r in pair_records or []]
        self.keys = {}
        for r in records:
            key = (r['window'], int(r['dte']), r['family'], r['metric'])
            published = dict(n_valid=int(r['n_valid']), unique_cycles=int(r['unique_cycles']) if r.get('unique_cycles') else None,
                             earliest=r.get('earliest') or None, latest=r.get('latest') or None,
                             quality=r['quality'], coverage_quality=r['coverage_quality'], algorithm_version=r['algorithm_version'],
                             **{k: _number(r.get(k)) for k in STAT_FIELDS})
            values, mismatches = [], ['RAW_SAMPLES_UNAVAILABLE']
            if self.raw_available:
                recomputed, values = summarize(sample(self.pairs, self.as_of, key[0], key[1], key[2]), key[3])
                mismatches = reconcile_key(r, recomputed)
            self.keys[key] = dict(stats=published, values=values, mismatches=mismatches,
                                  reconciled=self.raw_available and not mismatches)

    def reconciliation(self):
        matched = sum(k['reconciled'] for k in self.keys.values())
        failed = [dict(window=w, dte=d, family=f, metric=m, mismatches=k['mismatches'])
                  for (w, d, f, m), k in sorted(self.keys.items()) if not k['reconciled']]
        status = 'NOT_AVAILABLE' if not self.raw_available else 'MATCHED' if matched == len(self.keys) == 180 else 'FAILED'
        return dict(status=status, benchmark_version=self.version_id, as_of=str(self.as_of),
                    algorithm_version=self.algorithm_version, keys=len(self.keys), matched=matched,
                    validated_pairs=len(self.pairs), failed=failed, rank_method=RANK_METHOD,
                    sample_limits=dict(deviation=LOW_SAMPLE, rank_and_quartiles=RANK_MIN, p95=TAIL_MIN))

    def compare(self, dte, family, metric, current):
        results = []
        for window in WINDOWS:
            key = self.keys.get((window, dte, family, metric))
            if key is None:
                results.append(dict(window=window, status='MISSING_BENCHMARK', current_pct=current))
                continue
            results.append(dict(compare(key['stats'], key['values'], current, key['reconciled'], self.raw_available), window=window))
        return results

    def distribution(self, window, dte, family, metric):
        key = self.keys.get((window, dte, family, metric))
        if key is None:
            return None
        rows = sample(self.pairs, self.as_of, window, dte, family) if self.raw_available else []
        observations = sorted(({'trade_date': str(r['trade_date']), 'expiry_date': r['expiry_date'], 'family': r['family'], 'value': r[metric]} for r in rows), key=lambda r: (r['value'], r['trade_date']))
        return dict(stats=key['stats'], reconciled=key['reconciled'], mismatches=key['mismatches'], observations=observations)


class HistoryStore:
    """Loads the latest imported benchmark version (or reloads when a new version is imported)."""
    def __init__(self, db, check_seconds=60):
        self.db, self.check_seconds = db, check_seconds
        self.lock = threading.Lock()
        self.snapshot, self.checked, self.error = None, None, None

    def current(self):
        with self.lock:
            if self.db is None:
                return None
            if self.checked is not None and time.monotonic() - self.checked < self.check_seconds:
                return self.snapshot
            self.checked = time.monotonic()
            try:
                with self.db.connect() as con:
                    version = con.execute(sa.select(versions).order_by(versions.c.asof_date.desc(), versions.c.created_at.desc()).limit(1)).mappings().first()
                    if version is None:
                        self.snapshot, self.error = None, 'NO_HISTORICAL_SNAPSHOT'
                        return None
                    if self.snapshot is not None and self.snapshot.version_id == version['id']:
                        return self.snapshot
                    records = list(con.execute(sa.select(benchmarks.c.record).where(benchmarks.c.version_id == version['id'])).scalars())
                    source = con.execute(sa.select(sources.c.id).where(sources.c.version_id == version['id'], sources.c.filename == 'atm_pairs_5y.csv')).scalar()
                    pairs = list(con.execute(sa.select(evidence.c.record).where(evidence.c.source_id == source).order_by(evidence.c.row_number)).scalars()) if source else None
                self.snapshot, self.error = HistorySnapshot(dict(version), records, pairs), None
            except sa.exc.SQLAlchemyError:
                self.error = 'HISTORY_STORAGE_UNAVAILABLE'
                self.checked = None
            return self.snapshot
