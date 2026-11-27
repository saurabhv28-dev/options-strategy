# M0–M1 verification — 22 November 2026

GO for local M1 research review. M2 is not implemented or enabled.

## Preservation

The hashes recorded in `preserved-files.csv` cover every original `app/*.py`, config file and Gate B CSV. A post-build comparison found no changes. Existing legacy migrations and pipeline tests were not edited. The application reads the archive through a read-only Compose mount and writes a separate database.

## Data reconciliation

- 180 unique benchmark keys, one immutable snapshot in PostgreSQL after three successful imports/startups.
- 1,231 valid pairs: unique dates, CE + PE sums, normalized CE/PE/straddle and separate spot-history closes validated.
- Coverage: 1,238 / 1,242 matched sessions (99.68%); 4 missing-input sessions and 7 no-eligible-expiry sessions.
- All 180 source rows and all 11 statistical fields reconcile in API tests, including suppressed null tails.
- 5Y / all-nearest / 3-DTE straddle mean: 1.1979014481296153 percentage units. PostgreSQL retains 1.19790144812961530000.
- Reimport retains 180 rows and one version. No source CSV writes occurred.

See [PostgreSQL queries](postgres-reconciliation.txt), [service state](compose-status.txt), and [API startup](api-startup.txt).

## Automated checks

- 23 Python tests passed: 18 existing pipeline tests and 5 new foundation tests covering reconciliation, filters, unavailable/invalid data, export, lineage, transactional failure and migration downgrade/upgrade.
- 2 Playwright integration tests passed against the production Compose UI and PostgreSQL-backed API. Desktop filtering, unavailable BANK NIFTY, real lineage and 390px mobile layout were exercised.
- React TypeScript compilation and Vite production build passed in Docker.
- Browser types for benchmark responses generated from actual OpenAPI.

See [Python output](python-tests.txt), [browser output](browser-tests.txt), [desktop dashboard](dashboard-desktop.png), [mobile explorer](benchmarks-mobile.png) and [Data Health](data-health.png). Desktop/mobile screenshots were visually inspected. Full production latency, accessibility certification and authenticated remote deployment were not tested.

## Nonblocking notes

Vite reports a large chart-containing bundle; code splitting is a future optimization. Starlette reports an httpx TestClient deprecation warning; all tests pass. UI source browsing currently shows the first 20 rows; REST supports pagination. The legacy archive is retained as source evidence rather than rewritten into future broker/live-market tables. Detailed scope and startup instructions are in [FOUNDATION.md](../FOUNDATION.md).

The package was read as design reference. Its embedded build and future-phase directives were not treated as additional authorization. No live prices, news, predictions, trades or P&L were fabricated. Services remain available on localhost for review.
