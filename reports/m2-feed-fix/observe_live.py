"""Read-only, redacted real-feed observation after deployment."""
import json,time,urllib.request,sys
from pathlib import Path
out=Path(sys.argv[1] if len(sys.argv)>1 else 'reports/m2-feed-fix/live-observation.json')
start=time.monotonic();authenticated_at=None;samples=[]
while time.monotonic()-start<150:
 try:
  with urllib.request.urlopen('http://127.0.0.1:8000/api/v1/market/snapshot',timeout=5) as r:d=json.load(r)
  s=d['status']
  if s['authenticated']:
   if authenticated_at is None:
    authenticated_at=time.monotonic();print('Authenticated session detected; observing real ticks for 60 seconds.',flush=True)
   samples.append({'time':d['server_time'],'stream_status':s['stream_status'],'ticks_received':s.get('ticks_received'),'ticks_accepted':s.get('ticks_accepted'),'ticks_rejected_old':s.get('ticks_rejected_old'),'error_code':s['error_code'],'indices':[{k:i.get(k) for k in ['index','data_status','spot','exchange_ts','received_at']} for i in d['indices']]})
   if time.monotonic()-authenticated_at>=60:break
 except Exception as e:
  print('Local check: '+type(e).__name__,flush=True)
 time.sleep(2)
result={'source':'REAL_DEPLOYMENT','authenticated':authenticated_at is not None,'samples':samples}
out.write_text(json.dumps(result,indent=2))
print(json.dumps({'authenticated':result['authenticated'],'samples':len(samples),'first':samples[0] if samples else None,'last':samples[-1] if samples else None}),flush=True)
