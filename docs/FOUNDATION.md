# M0–M1 application foundation

This application reads the existing Gate B outputs. `app/`, the legacy migrations, raw archives, configs and historical reports retain their original bytes. No NSE acquisition or historical calculation is invoked by application startup.

## Start the complete application

From `C:\options-strategy`, with Docker Desktop running:

```powershell
docker compose up --build -d
```

Open http://localhost:5173. API documentation: http://localhost:8000/docs. PostgreSQL is bound to localhost:5433. All exposed ports bind only to loopback. The development password in Compose is local-only; configure `POSTGRES_PASSWORD` before using a shared deployment. The API has no authentication and must not be exposed publicly as supplied.

Startup migrates the separate application database, validates and imports `/archive`, then starts FastAPI. The existing `reports/backfill_5y` directory is mounted read-only. Persistent application storage uses the `options-intelligence_application-db` Docker volume. `docker compose stop` stops services without deleting data.

## What is implemented

- React, TypeScript, Vite, React Router and TanStack Query; dark/light/system preference, URL-preserved filters and responsive navigation.
- Dashboard with both index tiles, explicit disconnected states, real historical curves and sample/coverage statistics.
- Historical explorer: index, four windows, three families, three metrics, DTE 1–5, optional reference spot, all source statistics, null-tail handling, immutable version ID, and server CSV export.
- Data Health: snapshot coverage and exceptions, hashes and record counts, stored source rows with original CSV line numbers, successful/failed import history.
- Future route shells for option chain, regimes, strategies, execution and events. No live-feed worker or order endpoints.
- Independent application Alembic migration and PostgreSQL storage for versions, numeric premium statistics, original records, evidence, source manifests and import jobs.

## Import and versioning

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r backend/requirements.txt
.venv\Scripts\python -m backend.import_archive --input reports/backfill_5y --dry-run
.venv\Scripts\python -m backend.import_archive --input reports/backfill_5y
```

Host commands default to `data/application.sqlite` for offline development. Set `DATABASE_URL` to a SQLAlchemy PostgreSQL URL to use PostgreSQL. The application does not use `GATE_B_DATABASE_URL` and does not touch the existing Gate B database.

The importer requires exactly 180 distinct window/DTE/family/metric keys, one date and algorithm, finite statistics, valid quality flags, and reconciled CE + PE means. Available pair records are validated for unique dates, component sums, daily normalization and independently imported spot closes. Optional missing evidence files are reported as unavailable, never fabricated. Evidence is retained as exact source field strings; numeric columns use NUMERIC(30,20). API numbers are read from the original decimal strings to preserve the source's float values across SQLite and PostgreSQL.

The version ID hashes the complete set of available artifact digests. Repeating an import is idempotent; a changed artifact set creates a new immutable snapshot. PostgreSQL serializes concurrent imports with a transaction advisory lock. Readers select the latest as-of date, then latest import; a benchmark `version` parameter pins older versions. Writes are available only through the local import command. Failed validation does not partially install a snapshot and is recorded in import jobs. No HTTP retry/write controls are exposed.

Imported when present: `dte_benchmarks.csv`, `atm_pairs_5y.csv`, `coverage_by_date.csv`, `exceptions.csv`, `download_manifest.csv`, `source_audit.csv`, `imported_spot_history.csv`. Raw ZIP/CSV market inputs remain in place. Source lineage pagination supports `offset` and `limit` (maximum 100); the UI displays the first 20 rows.

## Development and checks

```powershell
.venv\Scripts\python -m uvicorn backend.main:app --reload
# In a separate terminal:
cd frontend
npm ci
npm run dev
```

Stop Compose's API/UI first if using the same host ports. `API_PROXY` can point Vite to another API address. For browser verification keep the full Compose stack running:

```powershell
.venv\Scripts\python -m pytest -q tests gate_b_tests backend/tests
cd frontend
npm run build
npx playwright install chromium
npm test
```

`docs/openapi.json` is generated from `backend.main.app.openapi()`. `npm run types` regenerates `frontend/src/contracts.ts`; the benchmark UI consumes those generated types. Health/job views currently use small handwritten TypeScript read models. The supplied ZIP contracts were a reference, not an independently authoritative API.

API examples:

```text
GET /api/v1/benchmarks?window=5Y&family=all_nearest&metric=straddle_pct_spot&dte=3
GET /api/v1/benchmarks?index=BANKNIFTY
GET /api/v1/benchmarks/export?window=4W&metric=ce_pct_spot
GET /api/v1/health/sources
GET /api/v1/health/jobs?limit=20
GET /api/v1/sources/{id}?offset=20&limit=20
```

Invalid queries return 422 with a request ID; unknown source/version IDs return 404. Database failures return 503. `mean=1.1979014481296153` is a percentage, and equivalent points are `mean / 100 * reference_spot`. Missing percentiles remain JSON null and blank CSV cells.

## Scope and remaining work

M0–M1 is a local research application. It does not infer market-open state, provide quotes, calculate percentile ranks from summary quantiles, or generate signals/returns/P&L. BANK NIFTY remains unavailable. The source's 2026-11-20 snapshot is labeled historical, not current.

The schema deliberately retains existing archive rows in an evidence table rather than introducing unused broker instrument, quote and trading tables. Those normalized live-data models and a worker belong to M2. Authentication, a restricted read-only database role, remote deployment, import scheduling/admin controls, full lineage browsing UI and measured production performance remain future hardening tasks. The current frontend bundle has a Vite size warning; chart code splitting is a follow-up optimization, not a correctness failure. The original folder has no Git repository, so no commit or Git diff is available.

Review M1 before authorizing M2. No M2 integration has been started.
