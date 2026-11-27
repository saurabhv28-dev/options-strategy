"""Generate TEST_FIXTURE / SIMULATED API payloads for the M3 browser tests from the real backend code.

Market data is simulated (expiry day 2026-11-23); historical statistics come from the real validated archive.
Writes frontend/e2e/fixtures/m3-*.json. Run: .venv/Scripts/python reports/m3/make_ui_fixtures.py
"""
import json, sys, tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import sqlalchemy as sa
from fastapi.testclient import TestClient
from backend.import_archive import import_archive
from backend.main import create_app
from backend.tests.test_premiums import make_market, tick_all

UTC = timezone.utc
OUT = ROOT / 'frontend/e2e/fixtures'
db = sa.create_engine('sqlite:///' + (Path(tempfile.mkdtemp()) / 'fixtures.sqlite').as_posix())
import_archive(ROOT / 'reports/backfill_5y', db)
start = datetime(2026, 11, 23, 4, 30, 5, tzinfo=UTC)          # 10:00:05 IST on the 23 Nov expiry day
market = make_market(start, {'NIFTY': 25600.0, 'BANKNIFTY': 63400.0})
client = TestClient(create_app(db, market))
engine = client.app.state.premiums
path = [25600.0, 25612.0, 25631.0, 25648.0, 25660.0, 25671.0, 25668.0, 25655.0, 25640.0, 25626.0]
for minute, spot in enumerate(path * 3):
    market.clock.now = start + timedelta(minutes=minute)
    tick_all(market, {'NIFTY': spot, 'BANKNIFTY': 63400.0 + 3 * minute})
    engine.cycle()
def save(name, payload):
    payload = json.loads(json.dumps(payload).replace('"source": "KITE"', '"source": "TEST_FIXTURE"'))
    payload['fixture'] = 'TEST_FIXTURE / SIMULATED market data; historical statistics from the validated Gate B archive'
    (OUT / name).write_text(json.dumps(payload, indent=1))
save('m3-overview-live.json', client.get('/api/v1/premiums/overview?index=NIFTY').json())
save('m3-intraday.json', client.get('/api/v1/premiums/intraday?index=NIFTY&expiry=2026-12-01').json())
save('m3-distribution.json', client.get('/api/v1/premiums/distribution?window=5Y&dte=5&family=weekly&metric=straddle_pct_spot').json())
save('m3-overview-bank.json', client.get('/api/v1/premiums/overview?index=BANKNIFTY').json())
# Spot quote goes stale (no ticks for 40 s): live values withheld, comparison falls back to the last recorded minute.
market.clock.now = start + timedelta(minutes=29, seconds=45)
save('m3-overview-stale.json', client.get('/api/v1/premiums/overview?index=NIFTY').json())
print('fixtures written to', OUT)
