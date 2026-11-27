# Gate B execution evidence

All seven annual price-index exports were imported. The annual series contains 1,712 distinct dates. All 1,231 valid pairs matched the annual spot by date, and their normalized straddles independently recalculated within 0.000001 percentage points. The database has 1,712 distinct spot dates and 1,231 distinct valid pair dates. All 180 benchmark group rows were exported. Repeating the full run from the checksum cache reproduced identical CSV hashes. All 18 tests passed. SQLite was exercised locally.

See [source audit](source_audit.csv), [recovered spot records](spot_recovery.csv) and [session coverage](coverage_by_date.csv).

## Reproduce from the project root

Run the following with the project Python environment. Configure local source directories in configs/backfill.json. Additional approved daily files can be supplied as data/gate_b/options/YYYY-MM-DD.csv.zip and data/gate_b/indices/YYYY-MM-DD.csv with optional SHA-256 provenance receipts. Existing source caches are read in place. The checkpoint database preserves different checksums as separate versions.

```powershell
python -m app.backfill --end-date 2026-11-20 --dry-run --out reports/plan
python -m app.backfill --end-date 2026-11-20 --batch-size 25
python -m pytest -q tests gate_b_tests
python -m app.publish
```

SQLite is the default. The publisher accepts a PostgreSQL SQLAlchemy URL through GATE_B_DATABASE_URL with a suitable driver. Reports remain available offline without a server.
