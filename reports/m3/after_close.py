"""After-close checks on the REAL session (read-only GETs and SQL).

- No minute rows exist at or after 15:30 IST, and the recorder stops advancing after the close.
- Live observations become INVALID with MARKET_CLOSED; comparable expiries fall back to the last
  recorded valid minute, labeled LAST_RECORDED and still INDICATIVE.
- Full-session coverage per series (rows, valid, invalid reasons, missing minutes, ATM changes).
Output: reports/m3/after-close.json
"""
import json
import time
import urllib.request
from collections import Counter
from datetime import date
from pathlib import Path
import sqlalchemy as sa

API = 'http://127.0.0.1:8000/api/v1/'
db = sa.create_engine('postgresql+psycopg://options:local-research-only@127.0.0.1:5433/intelligence', connect_args={'connect_timeout': 5})


def get(path):
    with urllib.request.urlopen(API + path, timeout=10) as r:
        return json.load(r)


checks, failures = Counter(), []


def check(name, ok, detail=None):
    checks[name + (':pass' if ok else ':FAIL')] += 1
    if not ok:
        failures.append(dict(check=name, detail=detail))


first = {i: get('premiums/overview?index=' + i) for i in ('NIFTY', 'BANKNIFTY')}
time.sleep(120)
second = {i: get('premiums/overview?index=' + i) for i in ('NIFTY', 'BANKNIFTY')}
check('recorder_stopped_after_close', first['NIFTY']['recorder']['recorded_today'] == second['NIFTY']['recorder']['recorded_today'],
      [first['NIFTY']['recorder']['recorded_today'], second['NIFTY']['recorder']['recorded_today']])
closed = {}
for index, over in second.items():
    check('market_closed_reported_' + index, over['feed']['is_market_open'] is False, over['feed']['is_market_open'])
    for e in over['expiries']:
        r, c = e['rolling'], e['comparison']
        check('live_observation_withheld_after_close', r['status'] == 'INVALID' and 'MARKET_CLOSED' in r['reasons'], r['reasons'])
        if e['comparability'] == 'COMPARABLE':
            check('comparison_uses_last_recorded_minute', c['source'] == 'LAST_RECORDED' and c['status'] == 'INDICATIVE_INTRADAY_VS_EOD', [c['source'], c['status']])
        closed[f"{index} {e['expiry']}"] = dict(dte=e['trading_dte'], comparability=e['comparability'], rolling_reasons=r['reasons'],
            comparison=dict(status=c['status'], source=c['source'], observed_at=c['observed_at'],
                            straddle=[dict(family=x['family'], window=x['window'], n=x['n_valid'], current=x['current_pct'], mean=x['mean'],
                                           deviation=x['deviation_from_mean_pct'], rank=x['percentile_rank'], band=x['percentile_bracket'], status=x['status'])
                                      for x in c['cells'] if x['metric'] == 'straddle_pct_spot']),
            intraday={b: dict(status=m['status'], coverage=m['coverage'], direction=m.get('direction'),
                              since_first=(m.get('since_first') or {}).get(m.get('primary_metric') or ''),
                              strike_changes=len(m.get('strike_changes') or []), high=m.get('high'), low=m.get('low'))
                      for b, m in e['intraday'].items()})
with db.connect() as con:
    after = con.execute(sa.text("select count(*) from premium_observations where session_date = :d and minute >= ((cast(:d as date) + time '10:00') at time zone 'UTC')"),
                        dict(d=date.today())).scalar()
    per_series = con.execute(sa.text("select index_symbol, expiry, basis, count(*) rows, sum(case when status='VALID' then 1 else 0 end) valid, "
                                     "min(minute) first_minute, max(minute) last_minute, count(distinct minute) minutes "
                                     "from premium_observations where session_date = :d group by 1,2,3 order by 1,2,3"), dict(d=date.today())).mappings().all()
check('no_rows_at_or_after_1530_ist', after == 0, after)
for r in per_series:
    check('one_row_per_minute_full_session', r['rows'] == r['minutes'], dict(r))
result = dict(source='REAL_KITE_SESSION_AFTER_CLOSE', checks=dict(sorted(checks.items())), failures=failures,
              series=[{k: str(v) if k.endswith('minute') else v for k, v in dict(r).items()} for r in per_series], after_close=closed)
Path(__file__).with_name('after-close.json').write_text(json.dumps(result, indent=2, default=str))
print(json.dumps(dict(checks=result['checks'], failures=failures, series=result['series']), indent=1, default=str))
