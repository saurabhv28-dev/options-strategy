"""M3 real-feed verification against the deployed API (read-only GETs plus read-only SQL).

Samples /api/v1/premiums/overview and /api/v1/market/snapshot every 10 s for N minutes, then checks the
stored minute series. Market data is REAL (Kite); nothing is simulated. No credentials or tokens are read.
Usage: .venv/Scripts/python reports/m3/verify_live.py [minutes] [output.json]
"""
import json
import sys
import time
import urllib.request
from collections import Counter, defaultdict
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
import sqlalchemy as sa

API = 'http://127.0.0.1:8000/api/v1/'
DB = 'postgresql+psycopg://options:local-research-only@127.0.0.1:5433/intelligence'
minutes = float(sys.argv[1]) if len(sys.argv) > 1 else 10
out = Path(sys.argv[2] if len(sys.argv) > 2 else Path(__file__).with_name('live-verification.json'))


def get(path):
    with urllib.request.urlopen(API + path, timeout=10) as r:
        return json.load(r)


def close(a, b, tol):
    return a is not None and b is not None and abs(a - b) <= tol


checks = Counter()
failures = []
samples = []
spot_times = defaultdict(set)


def check(name, ok, detail=None):
    checks[name + (':pass' if ok else ':FAIL')] += 1
    if not ok and len(failures) < 50:
        failures.append(dict(check=name, detail=detail))


start = time.monotonic()
while time.monotonic() - start < minutes * 60:
    try:
        snap = get('market/snapshot')
        overviews = {i: get('premiums/overview?index=' + i) for i in ('NIFTY', 'BANKNIFTY')}
    except Exception as exc:  # recorded, never hidden
        failures.append(dict(check='request', detail=type(exc).__name__))
        time.sleep(10)
        continue
    m2 = {s['index']: s for s in snap['indices']}
    sample = dict(server_time=snap['server_time'], indices={})
    for index, over in overviews.items():
        feed = over['feed']
        spot_times[index].add(feed['spot_exchange_ts'])
        entries = []
        for e in over['expiries']:
            r, f, c = e['rolling'], e['fixed'], e['comparison']
            for obs in (r, f):
                if obs['status'] == 'VALID':
                    ce, pe, spot = obs['ce']['ltp'], obs['pe']['ltp'], obs['spot']
                    check('straddle_equals_ce_plus_pe', close(obs['straddle_points'], ce + pe, 1e-6), obs['sampled_at'])
                    check('normalized_equals_100x_over_spot', close(obs['straddle_pct_spot'], 100 * (ce + pe) / spot, 1e-9), obs['sampled_at'])
                    check('valid_quotes_fresh_and_within_skew', obs['quote_skew_seconds'] is not None and obs['quote_skew_seconds'] <= 3, obs['quote_skew_seconds'])
                else:
                    check('invalid_has_reasons_and_no_derived_values', bool(obs['reasons']) and obs['straddle_pct_spot'] is None, obs['reasons'])
            if e['trading_dte'] == 0:
                check('zero_dte_never_compared', c['status'] == 'NOT_COMPARABLE' and not c['cells'], c['status'])
            if index == 'BANKNIFTY':
                check('bank_nifty_never_uses_history', c['status'] == 'NOT_COMPARABLE' and not c['cells'], c['status'])
            if c['status'] == 'INDICATIVE_INTRADAY_VS_EOD':
                check('cells_match_expiry_dte', all(x['trading_dte'] == e['trading_dte'] for x in c['cells']), e['trading_dte'])
                check('comparison_labeled_indicative', 'Indicative' in c['label'] and c['observation_basis'] == 'LIVE_LTP_INTRADAY', c['label'])
            m2s = m2[index]
            if e['expiry'] == m2s['selected_expiry'] and r['status'] == 'VALID' and m2s['data_status'] == 'LIVE' and m2s['straddle_pct_spot'] is not None:
                check('rolling_atm_strike_matches_m2_snapshot', r['strike'] == m2s['atm_strike'], [r['strike'], m2s['atm_strike']])
            entries.append(dict(expiry=e['expiry'], dte=e['trading_dte'], family=e['expiry_family'], roles=e['roles'], comparability=e['comparability'],
                                rolling=dict(status=r['status'], reasons=r['reasons'], strike=r['strike'], ce=r['ce'].get('ltp'), pe=r['pe'].get('ltp'),
                                             straddle=r['straddle_points'], pct=r['straddle_pct_spot'], skew=r['quote_skew_seconds'], warnings=r['warnings']),
                                fixed=dict(status=f['status'], strike=f['strike'], straddle=f['straddle_points'], pct=f['straddle_pct_spot']),
                                comparison=dict(status=c['status'], source=c['source'], cells=[dict(family=x['family'], window=x['window'], n=x['n_valid'],
                                    rank=x['percentile_rank'], deviation=x['deviation_from_mean_pct'], status=x['status']) for x in c['cells'] if x['metric'] == 'straddle_pct_spot'])))
        sample['indices'][index] = dict(spot=feed['spot'], spot_status=feed['spot_status'], spot_exchange_ts=feed['spot_exchange_ts'],
                                        spot_age_seconds=feed['spot_age_seconds'], recorder=over['recorder'], expiries=entries)
    samples.append(sample)
    time.sleep(10)

for index, stamps in spot_times.items():
    check('spot_exchange_time_advances_' + index, len(stamps) > max(1, len(samples) // 3), len(stamps))

# Stored minute series: one row per series per minute, derived values recompute exactly from observed inputs.
db = sa.create_engine(DB, connect_args={'connect_timeout': 5})
series = {}
with db.connect() as con:
    rows = con.execute(sa.text("select index_symbol, expiry, basis, minute, sampled_at, strike, spot, ce_ltp, pe_ltp, straddle_points, "
                               "ce_pct_spot, pe_pct_spot, straddle_pct_spot, status, reasons, trading_dte, expiry_family from premium_observations "
                               "where session_date = :d order by index_symbol, expiry, basis, minute"), dict(d=date.today())).mappings().all()
for r in rows:
    key = f"{r['index_symbol']} {r['expiry']} {r['basis']}"
    s = series.setdefault(key, dict(rows=0, valid=0, invalid=0, minutes=set(), strikes=[], reasons=Counter(), first=None, last=None,
                                    dte=set(), family=set(), max_sample_lag_seconds=0.0))
    s['rows'] += 1
    s['minutes'].add(r['minute'])
    s['dte'].add(r['trading_dte'])
    s['family'].add(r['expiry_family'])
    s['first'] = s['first'] or r['minute'].isoformat()
    s['last'] = r['minute'].isoformat()
    s['max_sample_lag_seconds'] = max(s['max_sample_lag_seconds'], (r['sampled_at'] - r['minute']).total_seconds())
    if r['status'] == 'VALID':
        s['valid'] += 1
        s['strikes'].append(float(r['strike']))
        straddle = r['ce_ltp'] + r['pe_ltp']
        check('stored_straddle_equals_legs', r['straddle_points'] == straddle, key)
        check('stored_pct_recomputes_exactly', r['straddle_pct_spot'] == (100 * straddle / r['spot']).quantize(Decimal('1e-12'))
              and r['ce_pct_spot'] == (100 * r['ce_ltp'] / r['spot']).quantize(Decimal('1e-12')), key)
    else:
        s['invalid'] += 1
        s['reasons'].update(r['reasons'])
summary = {}
for key, s in series.items():
    check('one_row_per_minute', len(s['minutes']) == s['rows'], key)
    span = int((max(s['minutes']) - min(s['minutes'])).total_seconds() // 60) + 1
    changes = sum(1 for a, b in zip(s['strikes'], s['strikes'][1:]) if a != b)
    if 'FIXED' in key:
        check('fixed_strike_constant', len(set(s['strikes'])) <= 1, sorted(set(s['strikes'])))
    summary[key] = dict(rows=s['rows'], valid=s['valid'], invalid=s['invalid'], span_minutes=span, missing_minutes=span - s['rows'],
                        first_minute=s['first'], last_minute=s['last'], strike_changes=changes, distinct_strikes=sorted(set(s['strikes'])),
                        invalid_reasons=dict(s['reasons']), trading_dte=sorted(x for x in s['dte'] if x is not None),
                        expiry_family=sorted(x for x in s['family'] if x), max_sample_lag_seconds=round(s['max_sample_lag_seconds'], 3))

result = dict(source='REAL_KITE_FEED_DEPLOYED_API', generated_at=datetime.now().astimezone().isoformat(), sampled_minutes=minutes,
              samples=len(samples), checks=dict(sorted(checks.items())), failures=failures, stored_series=summary,
              first_sample=samples[0] if samples else None, last_sample=samples[-1] if samples else None)
out.write_text(json.dumps(result, indent=2, default=str))
print(json.dumps(dict(samples=len(samples), checks=result['checks'], failures=failures[:10],
                      stored={k: {x: v[x] for x in ('rows', 'valid', 'invalid', 'missing_minutes', 'strike_changes')} for k, v in summary.items()}), indent=1))
