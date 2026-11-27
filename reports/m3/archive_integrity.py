"""SHA-256 of every validated history file; compares with the M2 baseline. Read-only."""
import hashlib
import json
import sys
from pathlib import Path, PureWindowsPath

ROOT = Path(__file__).resolve().parents[2]
archive = ROOT / 'reports/backfill_5y'
current = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(archive.iterdir()) if p.is_file()}
# M2 baseline format: [{"Path": "C:\...\name", "Hash": "UPPERCASE SHA-256"}]
records = json.loads((ROOT / 'reports/m2/archive-before.json').read_text(encoding='utf-8-sig'))
baseline = {PureWindowsPath(r['Path']).name: r['Hash'].lower() for r in records}
result = dict(files=len(current), identical_to_m2_baseline=current == baseline,
              changed=[k for k in current if baseline.get(k) != current[k]], missing=[k for k in baseline if k not in current], sha256=current)
out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).with_name('archive-integrity.json')
out.write_text(json.dumps(result, indent=2))
print(json.dumps({k: result[k] for k in ('files', 'identical_to_m2_baseline', 'changed', 'missing')}))
