"""Collect only public/redacted API evidence; never request login URLs or credentials."""
import json
import urllib.request
from pathlib import Path
out={}
for name,path in {'kite':'kite/status','market':'market/snapshot','history':'benchmarks?dte=3','health':'health/sources','expiries':'expiries?index=NIFTY','chain':'options/chain?index=NIFTY','comparison':'benchmarks/compare?index=NIFTY'}.items():
 with urllib.request.urlopen('http://127.0.0.1:8000/api/v1/'+path) as response: out[name]=json.load(response)
Path('reports/m2/api-evidence.json').write_text(json.dumps(out,indent=2))
assert out['history']['rows'][0]['mean']==1.1979014481296153
assert out['health']['summary']['validated_pairs']==1231
assert out['health']['summary']['benchmark_rows']==180
print(json.dumps({'configured':out['kite']['configured'],'authenticated':out['kite']['authenticated'],'market_open':out['kite']['is_market_open'],'pairs':1231,'benchmarks':180,'mean_pct':out['history']['rows'][0]['mean']},indent=2))
