"""TEST_FIXTURE / SIMULATED preview server for the M3 dashboard (never real market data).

Builds a temporary SQLite application DB with the real validated archive, a simulated Kite collector
state and ~150 simulated minute observations, then serves the M3 API on 127.0.0.1:8010.
Run: .venv/Scripts/python reports/m3/fixture_preview.py   (then: $env:API_PROXY='http://127.0.0.1:8010'; npm --prefix frontend run dev)
"""
import math, random, sys, tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import sqlalchemy as sa
import uvicorn
from backend.import_archive import import_archive
from backend.main import create_app
from backend.tests.test_premiums import make_market, tick_all

UTC = timezone.utc
db_path = Path(tempfile.mkdtemp()) / 'fixture.sqlite'
db = sa.create_engine('sqlite:///' + db_path.as_posix())
import_archive(ROOT / 'reports/backfill_5y', db)
start = datetime(2026, 11, 25, 3, 45, 5, tzinfo=UTC)   # 09:15:05 IST on a simulated non-expiry session
market = make_market(start, {'NIFTY': 25600.0, 'BANKNIFTY': 63400.0})
app = create_app(db, market)
engine = app.state.premiums
market.start = market.stop = lambda: None   # no collector thread: the simulated state stays fixed
random.seed(7)
spot, bank = 25600.0, 63400.0
for minute in range(150):
    when = start + timedelta(minutes=minute)
    market.clock.now = when
    spot += random.gauss(0, 9) + 2 * math.sin(minute / 15)
    bank += random.gauss(0, 25)
    if minute in (40, 41, 97):   # simulated feed gaps: no ticks for these minutes
        market.clock.now = when + timedelta(seconds=50)   # second 55 of the minute: past the 50 s recording deadline
        engine.cycle()
        continue
    tick_all(market, {'NIFTY': round(spot, 2), 'BANKNIFTY': round(bank, 2)}, when=when)
    engine.cycle()
market.clock.now = start + timedelta(minutes=149, seconds=20)
tick_all(market, {'NIFTY': round(spot, 2), 'BANKNIFTY': round(bank, 2)}, when=market.clock.now)
print('SIMULATED preview ready on http://127.0.0.1:8010 ·', db_path, flush=True)
uvicorn.run(app, host='127.0.0.1', port=8010, log_level='warning')
