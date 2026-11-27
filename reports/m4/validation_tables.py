"""Render the stored validation summary as Markdown tables for M4_VALIDATION.md (read-only).

Usage: .venv\\Scripts\\python reports/m4/validation_tables.py [reports/m4/validation-summary.json]
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NAMES = {'NEXT_SESSION': 'Next session', 'MULTI_SESSION_3_5': 'Next 3–5 sessions'}


def pct(x, d=1):
    return '—' if x is None else ('%.' + str(d) + 'f%%') % (100 * x)


def ci(m):
    c = m.get('accuracy_ci95')
    return '' if not c else ' (%s–%s)' % (pct(c[0], 0), pct(c[1], 0))


def main():
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / 'reports/m4/validation-summary.json'
    r = json.loads(path.read_text(encoding='utf-8'))
    s = r['summary']
    print('Run `%s` · rule %s · history artifact `%s` · fitted parameters: %s\n' % (r['run_id'], r['parameters']['rule_version'],
          r['parameters']['history_artifact_sha256'][:16], r['parameters']['fitted_parameters']))
    print('| Index · horizon | Sessions | Called / resolved | Engine accuracy (95% CI) | Always-majority (hindsight) | Persistence | p vs majority | Sign of bull/bear calls | p vs 50% |')
    print('|---|---|---|---|---|---|---|---|---|')
    for index, hz in s.items():
        for h, m in hz.items():
            d = m['direction']
            sign = d['directional_sign']
            print('| %s · %s | %s → %s | %d / %d | %s%s | %s (%s) | %s | %s | %s (n=%d) | %s |' % (
                index, NAMES[h], m['first_session'], m['last_session'], d['n'], d['resolved'], pct(d['accuracy']), ci(d),
                pct(d['baseline_majority']['accuracy']), d['baseline_majority']['label'].lower(), pct(d['baseline_direction_persistence']['accuracy']),
                '%.3f' % d['p_value_vs_majority'], pct(sign['accuracy']), sign['n'], '%.3f' % sign['p_value_vs_half']))
    print('\nNon-overlapping 3–5 session windows (every 5th assessment):\n')
    print('| Index | n | Accuracy (95% CI) | p vs majority |')
    print('|---|---|---|---|')
    for index, hz in s.items():
        n = hz['MULTI_SESSION_3_5']['direction']['non_overlapping']
        print('| %s | %d | %s%s | %.3f |' % (index, n['n'], pct(n['accuracy']), ci(n), n['p_value_vs_majority']))
    print('\nRealized direction base rates and engine call rates:\n')
    print('| Index · horizon | Realized B / S / Be | Called B / S / Be | By conviction (LOW · MODERATE · HIGH) | Full-evidence period |')
    print('|---|---|---|---|---|')
    for index, hz in s.items():
        for h, m in hz.items():
            d = m['direction']
            rb, pb = d['realized_base_rates'], d['predicted_rates']
            conv = ' · '.join('%s (n=%d)' % (pct(d['by_conviction'][c]['accuracy']), d['by_conviction'][c]['n']) for c in ('LOW', 'MODERATE', 'HIGH'))
            fe = d.get('full_evidence_period') or {}
            print('| %s · %s | %s / %s / %s | %s / %s / %s | %s | %s (n=%d, from %s) |' % (index, NAMES[h], pct(rb['BULLISH']), pct(rb['SIDEWAYS']), pct(rb['BEARISH']),
                  pct(pb['BULLISH']), pct(pb['SIDEWAYS']), pct(pb['BEARISH']), conv, pct(fe.get('accuracy')), fe.get('n', 0), fe.get('first_session')))
    print('\nVolatility:\n')
    print('| Index · horizon | Level accuracy (95% CI) | Level persistence | Level majority | Spearman (level pct vs realized vol) | Trend accuracy (95% CI) | Trend persistence | Trend majority |')
    print('|---|---|---|---|---|---|---|---|')
    for index, hz in s.items():
        for h, m in hz.items():
            lv, tr = m['volatility']['level'], m['volatility']['trend']
            print('| %s · %s | %s%s | %s | %s | %.2f | %s%s | %s | %s |' % (index, NAMES[h], pct(lv['accuracy']), ci(lv), pct(lv['baseline_vol_level_persistence']['accuracy']),
                  pct(lv['baseline_majority']['accuracy']), lv['spearman_level_percentile_vs_realized_vol'], pct(tr['accuracy']), ci(tr),
                  pct(tr['baseline_vol_trend_persistence']['accuracy']), pct(tr['baseline_majority']['accuracy'])))
    print('\nCalibration (NIFTY next session): realized frequency of each class by its evidence-score band\n')
    cal = s['NIFTY']['NEXT_SESSION']['direction']['calibration']
    print('| Score band | Bullish: n · realized | Sideways: n · realized | Bearish: n · realized |')
    print('|---|---|---|---|')
    for i in range(5):
        cells = []
        for c in ('BULLISH', 'SIDEWAYS', 'BEARISH'):
            b = cal[c][i]
            cells.append('%d · %s' % (b['n'], pct(b['realized_frequency'])))
        print('| %d–%d | %s |' % (cal['BULLISH'][i]['score_from'], round(cal['BULLISH'][i]['score_to']), ' | '.join(cells)))
    print('\nIn-sample evidence diagnostics (NIFTY next session; NOT used to change any rule):\n')
    print('| Evidence | Directional votes | Sign accuracy | Mean signed outcome (σ) | Strong sideways votes | Realized sideways |')
    print('|---|---|---|---|---|---|')
    for k, e in s['NIFTY']['NEXT_SESSION']['direction']['evidence_diagnostics'].items():
        print('| %s | %d | %s | %s | %d | %s |' % (k, e['directional_n'], pct(e['directional_sign_accuracy']),
              '—' if e['mean_signed_outcome_sigma'] is None else '%+.3f' % e['mean_signed_outcome_sigma'], e['sideways_n'], pct(e['sideways_realized_rate'])))
    print('\nBy year (direction accuracy, NEXT_SESSION / MULTI_SESSION_3_5):\n')
    for index, hz in s.items():
        a, b = hz['NEXT_SESSION']['direction']['by_year'], hz['MULTI_SESSION_3_5']['direction']['by_year']
        print('- %s: ' % index + ' · '.join('%s %s / %s' % (y, pct(a[y]['accuracy']), pct(b.get(y, {}).get('accuracy'))) for y in sorted(a)))


if __name__ == '__main__':
    main()
