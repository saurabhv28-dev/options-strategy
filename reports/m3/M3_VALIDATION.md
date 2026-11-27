# M3 Validation — Premium Intelligence Engine

Date: 2026-11-23 (Asia/Kolkata). Scope: M3 only. No market regimes, strategy selection, execution, orders or P&L were implemented. The application remains read-only.

## Outcome

M3 is implemented, integrated into the existing application and deployed to the local Docker Compose stack.

- **Live ATM premiums:** call, put and straddle LTP premiums, each normalized as `100 × premium / index LTP`, for the nearest listed expiry, the nearest expiry after today, and the selected expiry, for NIFTY and BANK NIFTY.
- **Historical comparison:** rolling-ATM premiums are matched to the 5Y/1Y/3M/4W Gate B distributions for the same trading DTE (1–5) and expiry family (own family plus `all_nearest`). Each comparison reports the deviation, the empirical percentile rank, the quantile band, the sample size, sample quality, coverage quality and reconciliation status. It is always labeled indicative (intraday LTP vs EOD close).
- **Intraday tracking:** one observation per minute per series, in a new `premium_observations` table. Rolling-ATM and fixed-strike series are kept separate. Expansion and contraction are measured since the first valid minute and over 5/15/30/60-minute lookbacks, with ATM-change tracking and coverage counts.
- **Dashboard:** a new **Premium Intelligence** page at http://localhost:5173/premiums.
- **Validation:** 58 Python tests pass (20 new). All browser tests pass (4 new fixture tests, plus a new opt-in real-feed test that passed on the live feed). The engine recomputes all 180 historical benchmark rows bit-identically from the 1,231 validated daily pairs, and reproduces every Gate B percentile rank and deviation exactly. On the real Kite feed, every automated check passed: 8 live series recorded one valid row per minute, real ATM strike changes were tracked, and stored values recompute exactly. The validated archive is byte-identical before and after deployment.

## Inspected before changing anything

Read in full: `backend/` (FastAPI app, M2 `MarketService` collector, Kite adapter/routes, importer, calendar, migrations 0001–0002, tests), `app/` Gate B pipeline (`rolling.py`, `backfill.py`, `publish.py`, `pilot.py`), `configs/backfill.json`, `reports/backfill_5y` (benchmarks, daily pairs, coverage, anomalies, validation notes), `reports/M2_VALIDATION.md`, `reports/m2-feed-fix/VALIDATION.md`, `docs/FOUNDATION.md`, `docs/KITE_SETUP.md`, the frontend (`main.tsx`, `live.tsx`, CSS, Playwright specs) and the UI architecture spec in Downloads (its "M3 = regimes" section conflicts with this assignment; the user's M3 definition was followed). The running stack was inspected read-only: live feed authenticated, PostgreSQL at revision 0002, 148 minute snapshots, 1 benchmark version. Baseline: 38 Python tests passed.

Key facts that shaped the design:

1. Gate B's `all_nearest` sample uses the **nearest expiry strictly after the trade date** with DTE ≤ 5. On an expiry day the historical observation is therefore the *next* expiry (mostly DTE 5), and 0 DTE never appears in history. M2's `/benchmarks/compare` treats "nearest" as the first listed expiry, which is today's 0-DTE contract on expiry days, so it cannot compare the correct contract on those days. M3 implements Gate B's definition; M2's endpoint is left unchanged for compatibility.
2. The importer already stores every validated daily pair (`atm_pairs_5y.csv`) in `archive_evidence`. Raw samples are available, so an empirical percentile rank can be computed with Gate B's own definition rather than estimated from summary quantiles.
3. Gate B's suppression rules (`sample_limits [5, 20, 100]`, coverage ≥ 95% → QUALIFIED) are part of the validated method. The 4W windows are PARTIAL (18–20 Nov inputs missing), so their deviations and ranks are suppressed.
4. Kite tokens are memory-only, so deploying requires one re-login. The deployment was scheduled with the user.

## Design

```
KiteTicker (single, M2) ─► MarketService quote cache ─► PremiumEngine.cycle() once per collector loop
                                ▲                         ├─ observe(): rolling ATM + fixed strike (Decimal math)
     extra subscriptions ───────┘                         ├─ premium_observations (1 row / series / minute)
     (ATM±2 of tracked expiries, anchored contracts)      └─ HistoryStore: validated pairs + benchmarks, reconciled
GET /api/v1/premiums/{overview, intraday, distribution, reconciliation, sessions} ─► React /premiums
```

- **Reuse of streaming.** M3 registers as an *extension* of the existing `MarketService`. It supplies extra tokens to the M2 subscription reconciler and runs once per collector loop. There is no second ticker, thread or broker client. Engine exceptions become `M3_*` codes and cannot stop streaming. Measured on the real 4,974-contract master: 0.6 ms per cycle (`tracked()` results are cached by master/date/selection).
- **Observation validity.** Spot, CE and PE must be LIVE (M2 freshness: exchange time ≤ 10 s, receive time ≤ 10 s), with ≤ 3 s cross-quote skew, positive prices, and a verified open session. Otherwise the observation is INVALID with explicit reasons (`SPOT_STALE`, `PE_DELAYED`, `QUOTE_SKEW_EXCEEDED`, `FEED_DISCONNECTED`, `MARKET_CLOSED`, `CE_QUOTE_UNAVAILABLE`, `ATM_PAIR_UNAVAILABLE`, …) and no derived values. LTP outside bid/ask, missing depth and a last trade older than 60 s are warnings.
- **ATM.** Nearest listed strike with both CE and PE; an exact tie takes the lower strike (Gate B and M2 rule). There is no fallback to a farther strike when a leg is missing.
- **Comparability.** NIFTY only; the nearest expiry after today; trading DTE 1–5; known calendar. `ZERO_DTE_NO_BENCHMARK`, `NOT_NEAREST_EXPIRY`, `DTE_OUT_OF_RANGE`, `CALENDAR_UNVERIFIED` and `NO_VALIDATED_HISTORY` (BANK NIFTY) yield no comparison cells. Only the rolling-ATM series is compared, because fixed-strike contracts stop being ATM once spot moves.
- **Statistics.** These are Gate B's own definitions: the window `boundary(as_of, window) ≤ trade_date < as_of` (as of 2026-11-20); deviation `100 × (current / mean − 1)` with n ≥ 5 and QUALIFIED coverage; percentile rank `100 × count(history ≤ current) / n` with n ≥ 20, QUALIFIED coverage and a reconciled sample. The quantile band uses the available published quantiles only, and suppressed values stay null with reasons. Before any rank is shown, every key's sample is recomputed from the daily pairs and reconciled with the imported benchmark row; a mismatch withholds the rank (`RECONCILIATION_FAILED`).
- **Minute recording.** The first valid sample in each minute is stored. If none arrives by second 50, an INVALID row with reasons is stored instead. A unique constraint on (index, expiry, basis, minute) gives exactly one row per minute. Observed inputs (LTP, bid/ask, exchange timestamps, instrument UIDs) are stored separately from derived values. Nothing is interpolated or carried forward.
- **Fixed strike.** The anchor is the contracts of the session's first valid rolling-ATM observation. It stays subscribed even when spot moves away, and is restored from storage after an API restart.
- **Expiry and day changes.** Series are keyed by session date and expiry, so expiry rollovers and new sessions start new series and are never spliced. Rolling-ATM strike changes are recorded and counted.
- **After the close.** Comparisons use the last valid recorded minute of the session, labeled `LAST_RECORDED` with its time.

## Implementation

| File | Change |
|---|---|
| `backend/premium_history.py` | New. Gate B sample rules, statistics, reconciliation, comparison and suppression; `HistoryStore` loads the latest imported version from the DB |
| `backend/premium_engine.py` | New. Tracked expiries, comparability, live observations, subscriptions, minute recorder, anchors, intraday metrics, API views |
| `backend/premium_storage.py`, `backend/migrations/versions/0003_premium_intelligence.py` | New additive `premium_observations` table (unique minute key, check constraints, series index); reversible migration |
| `backend/premium_routes.py` | New. Five GET endpoints with typed response models |
| `backend/market_data.py` | Additive only: `extensions` hook (extra subscriptions + per-loop cycle) and `last_trade_ts` on quotes |
| `backend/main.py` | Wires the engine and routes; `health/sources` gains a `premium_engine` status block |
| `frontend/src/premiums.tsx`, `main.tsx`, `style.css` | New Premium Intelligence page; nav entry; M3 labels |
| `frontend/playwright.config.ts` | `UI_BASE_URL` override (default unchanged) |
| `backend/tests/test_premiums.py`, `frontend/e2e/m3.spec.ts`, `frontend/e2e/m3-live.spec.ts` (opt-in real feed), `frontend/e2e/fixtures/*` | New tests and generated TEST_FIXTURE payloads |
| `docs/openapi.json`, `frontend/src/contracts.ts` | Regenerated; 5 new paths, 17 existing operations unchanged |
| `docs/PREMIUM_INTELLIGENCE.md`, `docs/KITE_SETUP.md`, `README.md` | M3 documentation |
| `reports/m3/*` | Evidence scripts and outputs |

API: `GET /api/v1/premiums/overview?index=`, `/intraday?index=&expiry=&session_date=`, `/distribution?index=&window=&dte=&family=&metric=`, `/reconciliation`, `/sessions?index=&limit=`. All are GET; the OpenAPI test asserts no other method exists under `/api/v1/premiums` and no order/trade paths exist.

## Requirement evidence

| Requirement | Evidence | Result |
|---|---|---|
| Live CE/PE/straddle and normalized premiums | `test_live_atm_premiums_normalized_with_decimal_math`; real-master replay (`predeploy-replay.json`): M3 matched M2's live ATM strike and both LTPs for both indices; live verification | PASS |
| Correct DTE and expiry type | `test_tracked_expiries_roles_and_comparability`, `test_live_comparison_matches_dte_family_windows_and_gate_b_suppression` (expiry day: Dec 1 weekly at 5 DTE, n=195 for 5Y all_nearest), `test_non_expiry_day_matches_four_dte...` (n=257 at 4 DTE) | PASS |
| 5Y/1Y/3M/4W deviations, percentiles, quality | Same tests; ranks recomputed independently from `atm_pairs_5y.csv`; 1Y has rank but no P95 (n<100); 3M deviation only (n<20); 4W suppressed (PARTIAL) with statistics still shown | PASS |
| Normalized premiums for history | Comparisons use `*_pct_spot` only; CE and PE use their own distributions (tails never added) | PASS |
| EOD benchmarks, intraday labeled indicative | Every comparison has `status=INDICATIVE_INTRADAY_VS_EOD`, `observation_basis=LIVE_LTP_INTRADAY`, an explicit label; the UI shows "INDICATIVE · INTRADAY vs EOD" | PASS |
| Never mix 0 DTE with 1 DTE | `ZERO_DTE_NO_BENCHMARK` yields no cells; tests on expiry-day fixtures and on the live expiry day | PASS |
| Never invent prices/percentiles/confidence | INVALID rows carry no derived values; missing minutes are counted, not filled; ranks only from reconciled raw samples; quantile bands only from published quantiles; no confidence intervals or z-scores are produced | PASS |
| Stale quotes, missing data | `test_stale_skew_and_missing_legs_are_invalid_not_filled`, `test_feed_and_session_states_block_observations`, browser stale fixture | PASS |
| Expiry changes | `test_expiry_rollover_starts_new_series_without_splicing` (23 Nov expiry → 25 Nov, DTE 5 → 4, separate series) | PASS |
| ATM strike changes; rolling vs fixed | `test_minute_series_rolling_vs_fixed_and_restart_restore` (25600→25700→25650 rolling, fixed stays 25600, anchor restored after restart, anchor stays subscribed) | PASS |
| One-minute storage | Unique-minute constraint tested on SQLite and PostgreSQL (`test_postgresql_storage_restore_and_duplicate_minutes`) | PASS |
| Reuse streaming; read-only | `test_subscription_provider_feeds_existing_collector` (single ticker, hook replaced not duplicated), `test_engine_failure_does_not_stop_collector`, OpenAPI method test | PASS |
| BANK NIFTY | Live premiums and tracking; history `NOT_AVAILABLE`; never borrows NIFTY history (API and browser tests) | PASS |
| Migration | 0003 upgrade/downgrade/upgrade test; applied on deployment (`db-after-deploy.txt`) | PASS |

## Tests

| Suite | Command | Result |
|---|---|---|
| Python: pilot, Gate B, M1, M2, M3 (incl. PostgreSQL scratch DB) | `.venv\Scripts\python -m pytest -v tests gate_b_tests backend/tests` with `M3_TEST_DATABASE_URL` set to a scratch DB | **58 passed** (`backend-tests.txt`); 38 pre-existing tests unchanged and passing |
| Browser regression against the deployed UI (before Kite login) | `npm --prefix frontend test` | **9 passed, 1 skipped** (opt-in real-broker test) (`browser-tests.txt`) |
| Browser regression after final UI polish (logged in) | `npm --prefix frontend test -- --grep-invert "M2 real deployment\|real authenticated feed\|REAL feed"` | **8 passed** (`browser-tests-final.txt`). The excluded M2 deployment test requires the logged-out state by design; it passed in the run above |
| Real-feed browser acceptance (M3) | `$env:VERIFY_KITE_LIVE='1'; npm --prefix frontend test -- m3-live.spec.ts` | **1 passed** (`live-browser-test.txt`) |
| Real-feed API/storage verification | `.venv\Scripts\python reports/m3/verify_live.py 1` | **All checks pass, 0 failures** (`live-verification.json`) |
| Frontend types/build | `npm --prefix frontend run types`, `npm --prefix frontend run build` | PASS (existing bundle-size warning only) |
| Historical reconciliation | `.venv\Scripts\python reports/m3/reconcile_history.py --api` | PASS (`history-reconciliation.json`) |

The PostgreSQL storage test runs only when `M3_TEST_DATABASE_URL` names a database whose name contains `scratch`. It was run against a temporary `m3_scratch` database that was created and dropped for the run; the application database was not used. M1/M2 Playwright specs overwrite their evidence screenshots, so those files were backed up before the run and restored byte-for-byte afterwards.

## Historical reconciliation

`reconcile_history.py` (also covered by tests):

- All **180/180** benchmark rows were recomputed from the 1,231 validated daily pairs with the M3 code. All 180 are **bit-identical** to `dte_benchmarks.csv` across n, cycles, date range, mean, median, stddev, min, max and P10–P95, with suppressed values matching.
- All **120** comparison rows in Gate B's `premium_anomalies.csv` were reproduced: **57 percentile ranks and 87 deviations, maximum absolute difference 0**. Suppressions also matched.
- The deployed API recomputes the same reconciliation from PostgreSQL at load: `status=MATCHED, matched=180/180, validated_pairs=1231, as_of=2026-11-20`.

## Live-feed verification

Real Kite data on the deployed stack, 2026-11-23 (a NIFTY monthly-expiry day; 24 Nov is a holiday).

**Pre-deployment replay** (`predeploy-replay.json`). The engine was run offline on the real 4,974-contract instrument master and the live quotes from the running M2 API. M3's rolling ATM for the selected 0-DTE expiry matched M2's snapshot exactly for both indices (NIFTY 25550: CE 59.05 / PE 86.05; BANK NIFTY 63300: CE 213.25 / PE 299.95). The 1 Dec NIFTY weekly was identified as the comparable 5-DTE contract. It was not yet subscribed by M2, so it was correctly INVALID with `CE/PE_QUOTE_UNAVAILABLE` rather than filled.

**Deployment and login.** The API was restarted at 11:18 IST and the user reconnected Kite at 11:21:34 IST. Within seconds, the single existing ticker went from 2 to 66 subscriptions (the M2 window plus M3's ATM±2 strikes and anchors), with no second connection and 0 ticks rejected.

**Automated real-feed check** (`verify_live.py` → `live-verification.json`). This was shortened at the user's request to one minute of sampling (6 samples), plus a check of everything stored from 11:21 to 11:29 IST. **Every check passed; 0 failures.**

| Check | Passes |
|---|---:|
| Valid observation: straddle = CE + PE | 48 |
| Valid observation: % of spot = 100 × premium / spot | 48 |
| Valid observation: fresh quotes, ≤ 3 s skew | 48 |
| Rolling ATM strike equals M2 snapshot ATM (selected expiry) | 12 |
| 0 DTE never compared | 12 |
| BANK NIFTY never uses history | 12 |
| Comparison cells carry the expiry's own DTE; comparison labeled indicative | 6 + 6 |
| Stored rows: straddle equals legs; derived % recomputes exactly (Decimal, 12 dp) | 72 + 72 |
| Stored series: one row per minute; fixed strike constant | 8 + 4 |
| Spot exchange time advancing (each index) | 2 |

**Stored series, 11:21–11:29 IST.** There are 8 series: NIFTY 23 Nov (0 DTE) and 1 Dec (5 DTE), and BANK NIFTY 23 Nov (0 DTE) and 29 Dec (24 DTE), each with a rolling and a fixed series. Each has 9 rows, all VALID, with no missing minutes. Rolling ATM changed strike on real data: NIFTY 25600↔25650 (2 changes) and BANK NIFTY 63400→63500→63600 (3 changes). Each fixed-strike series stayed on its anchor (25600 / 63400). The first minute was sampled 40 s into the minute because login completed at 11:21:34.

**Live readings at 11:29 IST** (indicative). NIFTY 25,618.85, LIVE, 2.9 s old.
- 1 Dec weekly, 5 DTE, comparable: ATM 25600 CE 272.80 + PE 258.85 = **531.65 pts = 2.0752% of spot**.
  - 5Y weekly (n=153): +37.3% vs mean, percentile rank 88.2.
  - 5Y all-nearest (n=195): +37.8%, rank 88.7.
  - 1Y weekly / all-nearest: ranks 87.1 / 89.5.
  - 3M: deviation only (+42.3% / +45.8%, n < 20).
  - 4W: suppressed (PARTIAL coverage).
- 23 Nov 0-DTE ATM straddle (148.50 pts, 0.58%): tracked and never compared.
- BANK NIFTY 0 DTE and 29 Dec (24 DTE): tracked live with `NO_VALIDATED_HISTORY`.

These readings are recorded only as evidence that the comparison runs correctly. They are not a trading signal: intraday LTP is not an EOD close, and an expiry-day next-week straddle is not a time-of-day matched sample.

**Browser on the real feed** (`live-browser-test.txt`; opt-in `VERIFY_KITE_LIVE=1 npm --prefix frontend test -- m3-live.spec.ts`): **PASS**. The test covers LIVE freshness, reconciled history, the matched expiry selected, the 0-DTE tab labeled, the indicative comparison with a numeric 5Y row, the minute recorder advancing, BANK NIFTY without history, and the mobile layout without page overflow. Screenshots: `live-dashboard.png`, `live-dashboard-banknifty.png`, `live-dashboard-mobile.png`.

**Not performed on the real feed**, because the user asked to finalize: a longer intraday soak, 15–60-minute lookbacks, and the after-close check. `after_close.py` is ready to run after 15:30 IST; it checks that recording stops, that live values are withheld with `MARKET_CLOSED`, that comparisons switch to `LAST_RECORDED`, and that coverage holds across the full session. These behaviors are covered by fixture tests (`test_series_metrics_lookbacks_never_interpolate`, `test_non_expiry_day_matches_four_dte_and_after_close_uses_last_recorded`, `test_feed_and_session_states_block_observations`).

## Deployment and preservation

- Rollback images were tagged before deployment: `options-intelligence-api:m2-backup-20261123`, `options-intelligence-ui:m2-backup-20261123`.
- Deployed with `docker compose -p options-intelligence up -d --build api ui` (`deployment.txt`, no secrets). The startup importer applied migration `0003_premium_intelligence` and reused the existing benchmark version.
- Before vs after (`db-before-deploy.txt`, `db-after-deploy.txt`): benchmark rows 180 → 180, archive evidence rows 8,668 → 8,668, benchmark versions 1 → 1, M2 minute snapshots and master versions untouched.
- All 15 files in `reports/backfill_5y` are SHA-256 identical to the M2 baseline before and after deployment (`archive-before-deploy.json`, `archive-after-deploy.json`).
- After the login, three UI-only polish redeploys (`docker compose ... up -d --no-deps --build ui`, `deployment-ui-2..4.txt`) were made: calmer quote-note wording, 3-decimal intraday axis, compact card tables and stacked mobile expiry tabs. The API container ID was verified unchanged each time, so the Kite session was never interrupted.
- Credentials file, token handling, callback flow and loopback bindings are unchanged. No endpoint returns tokens, and no mutation endpoint was added.

## Limitations and remaining issues

1. **Indicative only.** Live LTPs are not NSE closing prices, and intraday premiums decay through the session. An exact EOD-to-EOD comparison needs the new sessions' NSE bhavcopy closes imported through the Gate B pipeline. That was not done, and nothing in M3 rewrites the EOD archive.
2. **Benchmark as-of date.** Windows are anchored at the imported benchmark as-of date (2026-11-20), as published. They roll forward only when a new validated Gate B snapshot is imported. 18–20 Nov inputs are missing upstream, which is why 4W is PARTIAL.
3. **Fixed-strike anchor** is set at the first valid M3 observation of the session (e.g. after a mid-session deployment or login), not necessarily 09:15. The anchor time is shown.
4. **Illiquid contracts** (e.g. far BANK NIFTY months) can be INVALID for long stretches under the 10 s freshness rule. This is deliberate; reasons are recorded.
5. **Retention.** About 3,000 rows per trading day. The M2 retention policy applies; automated archival/deletion is still not implemented.
6. **Restarts** drop the Kite session (memory-only tokens, unchanged security boundary). Each API deployment needs a re-login.
7. **Quote notes are strict.** "Last trade outside current bid/ask" fires for any distance, so on a fast expiry day it appears often (e.g. LTP one tick above the ask). It is informational and never changes validity or values. A tolerance (e.g. one tick or a fraction of the spread) would be a reasonable refinement.
8. **Live soak not completed.** At the user's request the real-feed window covered 11:21–11:29 IST plus a one-minute sampling run. Longer-horizon lookbacks and after-close behavior are verified with fixtures only; `after_close.py` can be run after any session.
9. Pre-existing and out of M3 scope: `GET /api/v1/system/status` still reports hardcoded `live_feed: DISCONNECTED` and `milestone: M0–M1`; M2's `/benchmarks/compare` keeps its first-listed-expiry rule (use `/premiums/overview` for expiry-day comparisons); frontend bundle-size warning.

## Evidence files (`reports/m3/`)

- `backend-tests.txt`, `browser-tests.txt`: test runs
- `history-reconciliation.json` and `reconcile_history.py`: historical reconciliation
- `predeploy-replay.json` and `predeploy_replay.py`: engine on the real instrument master and real live quotes before deployment
- `live-verification.json`, `verify_live.py`, `live-browser-test.txt`, `live-dashboard*.png`: real-feed verification
- `browser-tests-final.txt`, `deployment-ui-2..4.txt`: UI polish redeploys and regression after them
- `after_close.py`: after-close / full-session check (ready; not run, see limitations)
- `archive-before-deploy.json`, `archive-after-deploy.json`, `archive_integrity.py`: archive hashes
- `db-before-deploy.txt`, `db-after-deploy.txt`, `deployment.txt`: deployment
- `dashboard-fixture.png`, `dashboard-mobile-fixture.png`: TEST_FIXTURE screenshots generated by the browser tests
- `fixture_preview.py`, `make_ui_fixtures.py`: simulated preview/fixture generators (never real data)

## Review boundary

M3 is complete for independent review by Codex. M4 (market regimes, strategy execution, live orders) has not been started.
