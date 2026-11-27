"""Real-deployment verification of M4 (read-only HTTP + SQL). Writes reports/m4/live-verification.json.

Checks the deployed API and database on the real feed: persisted assessments, evidence integrity (sources,
reasons, no votes from unavailable inputs), recomputation of key evidence values from stored inputs, session
bars against verified history, the single shared ticker, the stored validation run and the GET-only surface.
Usage: .venv\\Scripts\\python reports/m4/verify_live.py
"""
import json
import math
import sys
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import sqlalchemy as sa  # noqa: E402

API = 'http://127.0.0.1:8000/api/v1/'
DB = 'postgresql+psycopg://options:local-research-only@127.0.0.1:5433/intelligence'
checks, failures = Counter(), []


def get(path):
    with urllib.request.urlopen(API + path, timeout=20) as r:
        return json.loads(r.read())


def check(name, ok, detail=None):
    checks[name] += 1
    if not ok:
        failures.append(dict(check=name, detail=detail))


def main():
    from backend.regime_history import load_artifact
    manifest, rows = load_artifact()
    verified = {(r['index_symbol'], r['trade_date']): r for r in rows}
    out = dict(checked_at=datetime.now(timezone.utc).isoformat(), indices={})
    kite = get('kite/status')
    out['feed'] = dict(authenticated=kite['authenticated'], stream_status=kite['stream_status'], subscriptions=len(kite['subscriptions']),
                       ticks_accepted=kite['ticks_accepted'], ticks_rejected_old=kite['ticks_rejected_old'], error_code=kite['error_code'])
    check('single ticker connected', kite['stream_status'] == 'CONNECTED' and kite['authenticated'], out['feed'])
    for index in ('NIFTY', 'BANKNIFTY'):
        o = get('regimes/overview?index=' + index)
        res = dict(horizons={})
        check('overview has three horizons', [h['horizon'] for h in o['horizons']] == ['INTRADAY_2_4H', 'NEXT_SESSION', 'MULTI_SESSION_3_5'])
        check('history artifact verified', o['history']['status'] == 'VERIFIED' and o['history']['artifact_sha256'] == manifest['sha256'])
        for h in o['horizons']:
            if h['status'] == 'NO_ASSESSMENT':
                res['horizons'][h['horizon']] = dict(status='NO_ASSESSMENT')
                continue
            ev = h['evidence']
            res['horizons'][h['horizon']] = dict(direction=h['direction'], conviction=h['conviction'], scores=h['scores'], volatility_level=h['volatility_level'],
                                                 volatility_trend=h['volatility_trend'], reliability=h['reliability'], coverage=h['direction_coverage'],
                                                 assessed_at=h['assessed_at'], available=sum(e['status'] == 'AVAILABLE' for e in ev),
                                                 unavailable={e['key']: e['reason'] for e in ev if e['status'] != 'AVAILABLE'})
            check('probability disclaimer stored', h['probability_note'].startswith('Evidence scores are shares'))
            if h['direction'] == 'INSUFFICIENT_EVIDENCE':
                check('insufficient has reasons', bool(h['insufficient_reasons']))
            else:
                check('scores sum to 100', abs(sum(h['scores'].values()) - 100) < 1e-3, h['scores'])
                check('label is top score', h['direction'] == max(h['scores'], key=h['scores'].get), h['scores'])
            for e in ev:
                if e['status'] == 'AVAILABLE':
                    check('available evidence has reliability', e['reliability'] != 'NOT_AVAILABLE', e['key'])
                else:
                    check('unavailable evidence has a reason and casts no vote', bool(e['reason']) and e['direction']['votes'] is None and e['volatility']['votes'] is None, e['key'])
            keys = {e['key']: e for e in ev}
            rule = h['outcome_rule']
            if h['horizon'] == 'INTRADAY_2_4H' and h['direction'] != 'INSUFFICIENT_EVIDENCE':
                prev = h['inputs'].get('prev_close')
                ref = h['reference']['price']
                z = math.log(ref / prev) / rule['sigma_daily']
                check('intraday session move recomputes from stored inputs', abs(z - keys['session_move']['value']) < 1e-3, (z, keys['session_move']['value']))
                check('intraday threshold = 0.5 sigma sqrt(240/375)', abs(rule['direction_threshold_log_return'] - 0.5 * rule['sigma_daily'] * math.sqrt(240 / 375)) < 2e-6)
            if h['horizon'] in ('NEXT_SESSION', 'MULTI_SESSION_3_5') and h['direction'] != 'INSUFFICIENT_EVIDENCE':
                n = 1 if h['horizon'] == 'NEXT_SESSION' else 5
                check('daily threshold = 0.5 sigma sqrt(h)', abs(rule['direction_threshold_log_return'] - 0.5 * rule['sigma_daily'] * math.sqrt(n)) < 2e-6)
                check('target sessions are after the cutoff session', all(s > h['session_date'] or (h['inputs']['in_session'] and s > h['session_date'])
                                                                          for s in h['target']['sessions']), h['target'])
        out['indices'][index] = res
    engine = sa.create_engine(DB)
    with engine.connect() as con:
        out['assessments'] = [dict(mode=r[0], horizon=r[1], index=r[2], n=r[3]) for r in con.execute(sa.text(
            'select mode, horizon, index_symbol, count(*) from regime_assessments group by 1,2,3 order by 1,2,3'))]
        out['outcomes'] = [dict(mode=r[0], status=r[1], n=r[2]) for r in con.execute(sa.text(
            'select a.mode, o.status, count(*) from regime_outcomes o join regime_assessments a on a.id = o.assessment_id group by 1,2 order by 1,2'))]
        bars = [dict(r._mapping) for r in con.execute(sa.text('select * from regime_session_bars order by index_symbol, session_date'))]
        runs = [dict(r._mapping) for r in con.execute(sa.text('select run_id, status, rule_version, created_at from regime_validation_runs'))]
        live = con.execute(sa.text("select count(*), count(distinct inputs_digest) from regime_assessments where mode='LIVE'")).first()
    out['session_bars'] = [{k: (str(v) if v is not None else None) for k, v in b.items() if k != 'details'} | dict(details=b['details']) for b in bars]
    out['validation_runs'] = [{k: str(v) for k, v in r.items()} for r in runs]
    check('one complete validation run for the rule version', len(runs) == 1 and runs[0]['status'] == 'COMPLETE', runs)
    check('live assessments are distinct records', live[0] == live[1], tuple(live))
    for b in bars:
        key = (b['index_symbol'], str(b['session_date']))
        if b['close_status'] == 'OFFICIAL' and key in verified and verified[key].get('close'):
            check('Kite previous close equals verified history', float(b['close']) == float(verified[key]['close']), (key, b['close'], verified[key]['close']))
    paths = get('../../openapi.json')['paths'] if False else json.loads(urllib.request.urlopen('http://127.0.0.1:8000/openapi.json', timeout=20).read())['paths']
    check('regime API is GET only', all(set(ops) == {'get'} for p, ops in paths.items() if p.startswith('/api/v1/regimes')))
    check('no order/trade/strategy routes', not any(w in p for p in paths for w in ('order', 'trade', 'strategy', 'execute')))
    out['checks'] = dict(checks)
    out['failures'] = failures
    target = ROOT / 'reports/m4/live-verification.json'
    target.write_text(json.dumps(out, indent=1, default=str), encoding='utf-8')
    print(json.dumps(dict(checks=sum(checks.values()), failures=len(failures)), indent=1))
    for f in failures:
        print('FAIL', f)


if __name__ == '__main__':
    main()
