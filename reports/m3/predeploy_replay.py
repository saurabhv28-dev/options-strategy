"""Pre-deployment replay: run the M3 engine offline on the REAL instrument master and REAL live quotes.

Read-only: SELECTs the latest stored Kite instrument master from PostgreSQL and GETs the running
M2 API's option chain/snapshot. No broker call, no write. Output: reports/m3/predeploy-replay.json
"""
import json, sys, urllib.request
from datetime import datetime, timezone
from pathlib import Path
import sqlalchemy as sa
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backend.kite_adapter import Settings, CALLBACK
from backend.market_data import MarketService
from backend.live_storage import master_versions
from backend.premium_engine import PremiumEngine

API = 'http://127.0.0.1:8000/api/v1/'
def get(path):
    with urllib.request.urlopen(API + path, timeout=10) as r: return json.load(r)

db = sa.create_engine('postgresql+psycopg://options:local-research-only@127.0.0.1:5433/intelligence', connect_args={'connect_timeout': 5})
with db.connect() as con:
    record = con.execute(sa.select(master_versions.c.record).order_by(master_versions.c.downloaded_at.desc()).limit(1)).scalar()
snap = get('market/snapshot')
now = datetime.fromisoformat(snap['server_time'])
m = MarketService(settings=Settings({'KITE_ENABLED': 'true', 'KITE_API_KEY': 'REPLAY', 'KITE_API_SECRET': 'REPLAY', 'KITE_REDIRECT_URL': CALLBACK}), adapter=None, clock=lambda: now)
m.load_master(record)
m.authenticated, m.stream_status, m.session_status = True, 'CONNECTED', 'AUTHENTICATED'
ticks = []
for s in snap['indices']:
    ticks.append(dict(instrument_token=m.spots[s['index']], last_price=s['spot'], exchange_timestamp=s['exchange_ts']))
chains = {i: get(f'options/chain?index={i}&radius=10') for i in ('NIFTY', 'BANKNIFTY')}
for chain in chains.values():
    for row in chain['rows']:
        for q in (row['ce'], row['pe']):
            if q:
                depth = {'buy': [{'price': q['bid'], 'quantity': 1}] if q['bid'] else [], 'sell': [{'price': q['ask'], 'quantity': 1}] if q['ask'] else []}
                ticks.append(dict(instrument_token=q['instrument_token'], last_price=q['ltp'], exchange_timestamp=q['exchange_ts'], depth=depth))
m.ingest(ticks)
engine = PremiumEngine(m, None)
out = {'source': 'REAL_MASTER_AND_LIVE_QUOTES_REPLAYED_OFFLINE', 'server_time': snap['server_time'], 'contracts': len(m.contracts), 'indices': {}}
for s in snap['indices']:
    over = engine.overview(s['index'])
    entries = []
    for e in over['expiries']:
        r = e['rolling']
        entries.append(dict(expiry=e['expiry'], dte=e['trading_dte'], family=e['expiry_family'], roles=e['roles'], comparability=e['comparability'],
                            rolling_status=r['status'], reasons=r['reasons'], strike=r['strike'], ce=r['ce'].get('ltp'), pe=r['pe'].get('ltp'),
                            straddle=r['straddle_points'], straddle_pct=r['straddle_pct_spot'], comparison=e['comparison']['status']))
    m2 = dict(selected_expiry=s['selected_expiry'], atm_strike=s['atm_strike'], ce=(s['atm_call'] or {}).get('ltp'), pe=(s['atm_put'] or {}).get('ltp'), straddle_pct=s['straddle_pct_spot'], status=s['data_status'])
    same = next((x for x in entries if x['expiry'] == s['selected_expiry']), None)
    agree = bool(same and same['strike'] == m2['atm_strike'] and same['ce'] == m2['ce'] and same['pe'] == m2['pe']) if m2['status'] == 'LIVE' else None
    out['indices'][s['index']] = dict(m3=entries, m2_snapshot=m2, m3_matches_m2_on_selected_expiry=agree)
Path(__file__).with_name('predeploy-replay.json').write_text(json.dumps(out, indent=2))
print(json.dumps(out, indent=1))
