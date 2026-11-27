"""M4 historical validation: walk-forward point-in-time assessments, actual outcomes and performance metrics.

Look-ahead prevention: at each session D the features read only sessions <= D (DailyHistory truncation is
tested to give identical assessments), percentiles use samples strictly before D, outcome thresholds are fixed
from data <= D and stored with the assessment, and outcomes read only the sessions after D. No parameter of the
rule set is fitted to these data. Baselines are computed with the same point-in-time information.
"""
import argparse
import hashlib
import json
import math
from collections import Counter, defaultdict
from datetime import date, datetime, time, timezone
from uuid import uuid4

import sqlalchemy as sa

from backend.market_calendar import IST
from backend.regime_engine import (DIRECTIONS, HORIZON_SPEC, INSUFFICIENT, MULTI_SESSION, NEXT_SESSION, OUTCOME_VERSION, RULE_VERSION, RULES, RULES_DIGEST,
                                   VOL_LEVELS, VOL_TRENDS, ANNUAL, assess, band, quantile, calendar_events, classify_direction, classify_trend,
                                   daily_evidence, daily_features, daily_outcome, daily_targets, oi_features, premium_features)

UTC = timezone.utc
VALIDATION_VERSION = 'm4-validation-1.0'
BUCKETS = [(0, 20), (20, 40), (40, 60), (60, 80), (80, 100.0001)]


def eod_cutoff(cal, day):
    b = cal.bounds(day)
    return b[1] if b else datetime.combine(date.fromisoformat(day), time(15, 30), IST).astimezone(UTC)


def baselines(h, index, day, f, horizon):
    """Point-in-time naive forecasts for the same horizon (known at the cutoff)."""
    s, k = h.series[index], h.pos[day]
    n = HORIZON_SPEC[horizon]['sessions']
    sig = f.get('sigma')
    out = {}
    if sig and k - n >= 0 and s['close'][k - n] and s['close'][k]:
        theta = RULES['sideways_band_sigma'] * sig * math.sqrt(n)
        out['direction_persistence'] = classify_direction(math.log(s['close'][k] / s['close'][k - n]), theta)
    ref = (f.get('outcome_vol') or {}).get(horizon)
    if ref and ref.get('last') is not None:
        # Naive volatility forecasts: the latest realized value of the same measure, and its trend versus the
        # median of the 20 sessions before that window.
        out['vol_level_persistence'] = band(ref['last'] * math.sqrt(ANNUAL), ref['edges'])
        key = {NEXT_SESSION: 'dvol', MULTI_SESSION: 'five'}[horizon]
        prior = [v for v in s[key][max(0, k - n - 19):k - n + 1] if v is not None] if k - n >= 0 else []
        if len(prior) >= RULES['rv_long_min']:
            out['vol_trend_persistence'] = classify_trend(ref['last'], quantile(prior, 50))
    return out


def run_backtest(h, h_out, cal, pairs, index, horizons=(NEXT_SESSION, MULTI_SESSION), start=None, end=None, run_id='BACKTEST'):
    """Assess every session D (EOD cutoff) and score the actual outcome. Returns [(assessment, outcome|None)]."""
    results = []
    for day in h.sessions:
        if (start and day < start) or (end and day > end):
            continue
        k = h.pos[day]
        if h.series[index]['close'][k] is None:
            continue
        f = daily_features(h, index, day)
        if f.get('rv_percentile') is None:
            continue          # warm-up: the volatility level cannot be classified point-in-time yet
        cutoff = eod_cutoff(cal, day)
        oi = oi_features(h, index, day)
        prem = premium_features(pairs, day) if index == 'NIFTY' else None
        for horizon in horizons:
            targets = daily_targets(cal, cutoff, horizon, eod=True)
            front = oi.get('front_expiry') if oi.get('status') == 'OK' else (h.bars[index].get(day) or {}).get('front_expiry') or None
            events = calendar_events(cal, index, horizon, day, targets, front, f, day) if targets else []
            items = daily_evidence(index, horizon, f, oi, prem, events, as_of=day)
            target = dict(reference_session=targets[0], sessions=targets[1], start=targets[1][0], end=targets[1][-1]) if targets else None
            a = assess(index, horizon, items, cutoff=cutoff, session_date=day, mode='BACKTEST',
                       reference=dict(session=day, price=f['close'], source=f.get('price_source'), basis='EOD_CLOSE'),
                       sigma=f.get('sigma'), outcome_vol=(f.get('outcome_vol') or {}).get(horizon), target=target,
                       inputs=dict(run_id=run_id, information_cutoff='EOD close of %s; no data after this session is read' % day,
                                   baselines=baselines(h, index, day, f, horizon)))
            outcome = daily_outcome(h_out, index, a) if target else None
            results.append((a, outcome))
    return results


# ---------------------------------------------------------------- metrics

def wilson(k, n, z=1.96):
    if not n:
        return None
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    r = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return [round((c - r) / d, 4), round((c + r) / d, 4)]


def binomial_tail(k, n, p):
    """P[X >= k] for X ~ Binomial(n, p) (exact, log-space)."""
    if not n:
        return None
    if k <= 0:
        return 1.0
    logs = [math.lgamma(n + 1) - math.lgamma(i + 1) - math.lgamma(n - i + 1) + i * math.log(p) + (n - i) * math.log(1 - p) for i in range(k, n + 1)]
    m = max(logs)
    return min(1.0, math.exp(m) * sum(math.exp(x - m) for x in logs))


def rate(k, n):
    return round(k / n, 4) if n else None


def class_metrics(pairs, predicted, realized, classes, baseline_keys=()):
    """pairs: [(assessment, outcome)] with a called prediction and a realized class."""
    rows = [(a, o) for a, o in pairs if predicted(a) in classes and realized(o) in classes]
    n = len(rows)
    hits = sum(predicted(a) == realized(o) for a, o in rows)
    real = Counter(realized(o) for _, o in rows)
    pred = Counter(predicted(a) for a, _ in rows)
    out = dict(n=n, hits=hits, accuracy=rate(hits, n), accuracy_ci95=wilson(hits, n),
               realized_base_rates={c: rate(real[c], n) for c in classes}, predicted_rates={c: rate(pred[c], n) for c in classes},
               confusion={p: {r: sum(1 for a, o in rows if predicted(a) == p and realized(o) == r) for r in classes} for p in classes})
    if n:
        majority = max(classes, key=lambda c: real[c])
        out['baseline_majority'] = dict(label=majority, accuracy=rate(real[majority], n), note='Most frequent realized class over the whole period (uses hindsight; an upper bound for a constant forecast).')
        p0 = real[majority] / n
        out['p_value_vs_majority'] = round(binomial_tail(hits, n, p0), 6) if 0 < p0 < 1 else None
    for key in baseline_keys:
        b = [(a, o) for a, o in rows if (a.get('inputs') or {}).get('baselines', {}).get(key) in classes]
        bh = sum(a['inputs']['baselines'][key] == realized(o) for a, o in b)
        mh = sum(predicted(a) == realized(o) for a, o in b)
        out['baseline_' + key] = dict(n=len(b), accuracy=rate(bh, len(b)), engine_accuracy_same_rows=rate(mh, len(b)))
    return out


def direction_metrics(pairs, horizon):
    resolved = [(a, o) for a, o in pairs if o and o.get('status') == 'RESOLVED']
    called = [(a, o) for a, o in resolved if a['direction'] in DIRECTIONS and o.get('realized_direction')]
    out = class_metrics(called, lambda a: a['direction'], lambda o: o['realized_direction'], DIRECTIONS, ('direction_persistence',))
    step = HORIZON_SPEC[horizon]['sessions']
    if step > 1 and called:
        sub = called[::step]
        sm = class_metrics(sub, lambda a: a['direction'], lambda o: o['realized_direction'], DIRECTIONS)
        out['non_overlapping'] = dict(n=sm['n'], accuracy=sm['accuracy'], accuracy_ci95=sm['accuracy_ci95'], p_value_vs_majority=sm.get('p_value_vs_majority'),
                                      note='Every %dth assessment, so outcome windows do not overlap.' % step)
    by_conv = {}
    for c in ('LOW', 'MODERATE', 'HIGH'):
        rows = [(a, o) for a, o in called if a['conviction'] == c]
        by_conv[c] = dict(n=len(rows), accuracy=rate(sum(a['direction'] == o['realized_direction'] for a, o in rows), len(rows)))
    out['by_conviction'] = by_conv
    calib = {}
    for c in DIRECTIONS:
        table = []
        for lo, hi in BUCKETS:
            rows = [(a, o) for a, o in called if a['scores'] and lo <= a['scores'][c] < hi]
            table.append(dict(score_from=lo, score_to=min(hi, 100), n=len(rows), realized_frequency=rate(sum(o['realized_direction'] == c for _, o in rows), len(rows)),
                              mean_score=round(sum(a['scores'][c] for a, _ in rows) / len(rows), 2) if rows else None))
        calib[c] = table
    out['calibration'] = calib
    directional = [(a, o) for a, o in called if a['direction'] in ('BULLISH', 'BEARISH') and o.get('realized_return') not in (None, 0)]
    sign_hits = sum((o['realized_return'] > 0) == (a['direction'] == 'BULLISH') for a, o in directional)
    out['directional_sign'] = dict(n=len(directional), hits=sign_hits, accuracy=rate(sign_hits, len(directional)), accuracy_ci95=wilson(sign_hits, len(directional)),
                                   p_value_vs_half=round(binomial_tail(sign_hits, len(directional), 0.5), 6) if directional else None,
                                   note='Among BULLISH/BEARISH calls: share where the realized return had the called sign.')
    mean_by = {}
    for c in DIRECTIONS:
        rs = [o['realized_return'] / a['outcome_rule']['sigma_daily'] / math.sqrt(HORIZON_SPEC[horizon]['sessions_equivalent']) for a, o in called if a['direction'] == c]
        mean_by[c] = dict(n=len(rs), mean_sigma=round(sum(rs) / len(rs), 4) if rs else None)
    out['mean_realized_return_sigma_by_call'] = mean_by
    years = defaultdict(list)
    for a, o in called:
        years[a['session_date'][:4]].append(a['direction'] == o['realized_direction'])
    out['by_year'] = {y: dict(n=len(v), accuracy=rate(sum(v), len(v))) for y, v in sorted(years.items())}
    full = [(a, o) for a, o in called if all(any(i['category'] == c and i['status'] == 'AVAILABLE' and i['direction']['weight'] for i in a['evidence'])
                                             for c in ('PRICE', 'OI_PCR') + (('PREMIUM',) if a['index'] == 'NIFTY' else ()))]
    out['full_evidence_period'] = dict(n=len(full), accuracy=rate(sum(a['direction'] == o['realized_direction'] for a, o in full), len(full)),
                                       first_session=min((a['session_date'] for a, _ in full), default=None),
                                       note='Assessments where price, OI/PCR (and, for NIFTY, premium) evidence were all available.')
    out['evidence_diagnostics'] = evidence_diagnostics(called, horizon)
    out['assessments'] = len(pairs)
    out['insufficient'] = sum(a['direction'] == INSUFFICIENT for a, _ in pairs)
    out['resolved'] = len(resolved)
    out['unavailable_outcomes'] = sum(1 for _, o in pairs if o and o.get('status') == 'UNAVAILABLE')
    return out


def evidence_diagnostics(called, horizon):
    """In-sample diagnostics per evidence item (for the learning dataset; NOT used to set any rule parameter).

    directional: the item's strongest vote was BULLISH or BEARISH (>= 0.5 and >= 0.25 above the other) -> share with the right sign.
    sideways: the item's SIDEWAYS vote was >= 0.75 -> share of outcomes that were SIDEWAYS.
    """
    out = {}
    scale = math.sqrt(HORIZON_SPEC[horizon]['sessions_equivalent'])
    keys = sorted({i['key'] for a, _ in called for i in a['evidence'] if i['direction']['weight']})
    for key in keys:
        hits = n = side_n = side_hits = 0
        signed = []
        for a, o in called:
            it = next((i for i in a['evidence'] if i['key'] == key), None)
            if not it or not it['direction']['votes'] or o.get('realized_return') is None:
                continue
            v = it['direction']['votes']
            best = max(('BULLISH', 'BEARISH'), key=lambda c: v[c])
            other = 'BEARISH' if best == 'BULLISH' else 'BULLISH'
            if v[best] >= 0.5 and v[best] - v[other] >= 0.25:     # movement-only votes (equal split) are not directional
                n += 1
                hits += (o['realized_return'] > 0) == (best == 'BULLISH')
                signed.append((1 if best == 'BULLISH' else -1) * o['realized_return'] / a['outcome_rule']['sigma_daily'] / scale)
            if v['SIDEWAYS'] >= 0.75:
                side_n += 1
                side_hits += o['realized_direction'] == 'SIDEWAYS'
        out[key] = dict(directional_n=n, directional_sign_accuracy=rate(hits, n), mean_signed_outcome_sigma=round(sum(signed) / len(signed), 4) if signed else None,
                        sideways_n=side_n, sideways_realized_rate=rate(side_hits, side_n))
    return out


def spearman(xs, ys):
    def ranks(v):
        order = sorted(range(len(v)), key=lambda i: v[i])
        r = [0.0] * len(v)
        i = 0
        while i < len(order):
            j = i
            while j + 1 < len(order) and v[order[j + 1]] == v[order[i]]:
                j += 1
            for t in range(i, j + 1):
                r[order[t]] = (i + j) / 2
            i = j + 1
        return r
    if len(xs) < 3:
        return None
    rx, ry = ranks(xs), ranks(ys)
    mx, my = sum(rx) / len(rx), sum(ry) / len(ry)
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    den = math.sqrt(sum((a - mx) ** 2 for a in rx) * sum((b - my) ** 2 for b in ry))
    return round(num / den, 4) if den else None


def volatility_metrics(pairs):
    resolved = [(a, o) for a, o in pairs if o and o.get('status') == 'RESOLVED']
    lvl = class_metrics(resolved, lambda a: a['volatility_level'], lambda o: o.get('realized_vol_level'), VOL_LEVELS, ('vol_level_persistence',))
    rows = [(a, o) for a, o in resolved if a.get('volatility_level_percentile') is not None and o.get('realized_vol_annualized') is not None]
    lvl['spearman_level_percentile_vs_realized_vol'] = spearman([a['volatility_level_percentile'] for a, _ in rows], [o['realized_vol_annualized'] for _, o in rows])
    trend = class_metrics(resolved, lambda a: a['volatility_trend'], lambda o: o.get('realized_vol_trend'), VOL_TRENDS, ('vol_trend_persistence',))
    return dict(level=lvl, trend=trend)


def summarize(results_by_key):
    summary = {}
    for (index, horizon), pairs in results_by_key.items():
        dates = [a['session_date'] for a, _ in pairs]
        summary.setdefault(index, {})[horizon] = dict(first_session=min(dates) if dates else None, last_session=max(dates) if dates else None,
                                                      direction=direction_metrics(pairs, horizon), volatility=volatility_metrics(pairs))
    return summary


# ---------------------------------------------------------------- persistence

def run_identity(manifest, pairs_dig):
    return hashlib.sha256('|'.join([VALIDATION_VERSION, RULE_VERSION, RULES_DIGEST, OUTCOME_VERSION, manifest['sha256'], pairs_dig]).encode()).hexdigest()[:32]


def assessment_row(a, run_id):
    from backend.regime_service import db_assessment
    return db_assessment(a, run_id)


def persist_run(db, run_id, mode, results_by_key, summary, parameters):
    from backend.regime_storage import assessments, outcomes, runs
    from backend.regime_service import db_assessment, db_outcome
    now = datetime.now(UTC)
    with db.begin() as con:
        if con.execute(sa.select(runs.c.run_id).where(runs.c.run_id == run_id)).first():
            return False
        a_rows, o_rows = [], []
        for pairs in results_by_key.values():
            for a, o in pairs:
                a['id'] = str(uuid4())
                a_rows.append(db_assessment(a, run_id, now))
                if o:
                    o_rows.append(db_outcome(a['id'], o, now))
        for i in range(0, len(a_rows), 500):
            con.execute(assessments.insert(), a_rows[i:i + 500])
        for i in range(0, len(o_rows), 500):
            con.execute(outcomes.insert(), o_rows[i:i + 500])
        con.execute(runs.insert().values(run_id=run_id, mode=mode, created_at=now, rule_version=RULE_VERSION, status='COMPLETE',
                                         parameters=parameters, summary=summary))
    return True


def validate(db, calendar, manifest, rows, pairs, persist=True):
    """Full historical validation for both indices and both daily horizons."""
    from backend.regime_history import build_history, trading_calendar, pairs_digest
    cal = trading_calendar(calendar, rows)
    h, _ = build_history(calendar, rows)
    run_id = run_identity(manifest, pairs_digest(pairs))
    results = {}
    for index in ('NIFTY', 'BANKNIFTY'):
        recs = run_backtest(h, h, cal, pairs, index, run_id=run_id)
        for horizon in (NEXT_SESSION, MULTI_SESSION):
            results[(index, horizon)] = [(a, o) for a, o in recs if a['horizon'] == horizon]
    summary = summarize(results)
    parameters = dict(validation_version=VALIDATION_VERSION, rule_version=RULE_VERSION, rules_digest=RULES_DIGEST,
                      history_artifact_sha256=manifest['sha256'], history_build=manifest.get('build_version'), pairs_digest=pairs_digest(pairs),
                      validated_pairs=len(pairs), cutoff='EOD close of each session', fitted_parameters='NONE',
                      sample_start={i: min((a['session_date'] for (ix, _), p in results.items() if ix == i for a, _ in p), default=None) for i in ('NIFTY', 'BANKNIFTY')})
    stored = persist_run(db, run_id, 'BACKTEST', results, summary, parameters) if (persist and db is not None) else False
    return dict(run_id=run_id, stored=stored, parameters=parameters, summary=summary), results


def main():
    from backend.db import engine, migrate
    from backend.market_calendar import Calendar
    from backend.regime_history import load_artifact, pairs_from_csv
    from backend.db import ROOT
    parser = argparse.ArgumentParser(description='Run the M4 historical validation (read-only inputs; writes the learning dataset).')
    parser.add_argument('--no-persist', action='store_true')
    parser.add_argument('--output', default=str(ROOT / 'reports/m4/validation-summary.json'))
    args = parser.parse_args()
    db = None if args.no_persist else engine()
    if db is not None:
        migrate(db)
    manifest, rows = load_artifact()
    pairs = pairs_from_csv(ROOT / 'reports/backfill_5y/atm_pairs_5y.csv')
    result, _ = validate(db, Calendar(), manifest, rows, pairs, persist=db is not None)
    with open(args.output, 'w', encoding='utf-8') as f:
        json.dump(result, f, indent=2, default=str)
    print(json.dumps(dict(run_id=result['run_id'], stored=result['stored']), indent=2))


if __name__ == '__main__':
    main()
