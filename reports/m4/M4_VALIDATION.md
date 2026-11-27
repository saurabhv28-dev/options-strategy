# M4 Validation — Market Regime Intelligence Engine

Date: 2026-11-23 (Asia/Kolkata). Scope: M4 only. No strategy selection, execution, orders or P&L were implemented. The application remains read-only.

## Outcome

M4 is implemented, tested and deployed to the local Docker Compose stack. It has been running on the real Kite feed since 13:12 IST.

- **Three horizons per index.** NIFTY and BANK NIFTY are assessed for the next 2–4 trading hours, the next trading session and the next 3–5 sessions. Each assessment has BULLISH / SIDEWAYS / BEARISH evidence scores, a volatility level (LOW / NORMAL / HIGH / EXTREME) and a volatility trend (EXPANDING / STABLE / CONTRACTING), or `INSUFFICIENT_EVIDENCE` with reasons.
- **Inputs.** Price behavior, M3 premium intelligence, front-expiry OI/PCR and material market events. Events come from the exchange calendar and observed price shocks; no news feed exists, so news is reported as `NOT_AVAILABLE` and never inferred.
- **Explainability.** Each assessment lists every evidence item with its value, source, reliability, timestamp, votes and role (supporting, conflicting or neutral). Unavailable inputs are listed with reasons.
- **Verified history.** A new daily history (index OHLC and front-expiry option OI) was built from hash-checked NSE files. It gives BANK NIFTY a validated price history (2023-04-03 onward) for the first time.
- **Validation.** A walk-forward backtest over about 1,570 NIFTY and 760 BANK NIFTY sessions per daily horizon. It uses no look-ahead, fits no parameters, and is compared with naive baselines. The result is honest and modest:
  - **Direction:** no evidence of 3-class skill. Accuracy is 36–38%, below the hindsight always-SIDEWAYS baseline (37–44%) and close to persistence (34–37%). The one notable signal is NIFTY next-session bull/bear calls getting the sign right 54.6% of the time (p = 0.007); BANK NIFTY shows no such edge.
  - **Volatility:** modestly informative (Spearman 0.33–0.44). For NIFTY it is slightly better than persistence; for BANK NIFTY the volatility level is worse than persistence.
  - **Scores are not probabilities.** The calibration table confirms it: realized frequencies are nearly flat across score bands.
- **Learning dataset.** Every assessment is stored with its cutoff time, inputs, evidence, rule version (`m4-rules-1.0`, rules digest) and the outcome rule fixed at that time. Outcomes attach automatically when real data arrive.
- **Dashboard.** The new **Market Regimes** page at http://localhost:5173/regimes shows all three horizons, scores, explanations, historical performance and the learning dataset.
- **Tests.** 79 Python tests pass (57 existing unchanged, 22 new) plus 2 opt-in PostgreSQL tests (both pass on a scratch database). 13 browser tests pass (5 new). On the real deployment, 109 live checks pass with 0 failures. The validated archive is byte-identical before and after deployment.

At your request, extended live validation is deferred: the after-close checks, the intraday replay of 23 Nov and the first live outcomes. What is still open is listed under *Deferred validation*.

## Inspected before changing anything

Read in full: the M2 collector (`market_data.py`), Kite adapter and routes, calendar, importer, storage and migrations 0001–0003, the M3 engine (`premium_engine.py`, `premium_history.py`, routes, storage, tests), `main.py`, the frontend (`main.tsx`, `live.tsx`, `premiums.tsx`, CSS, all Playwright specs) and the M2/M3 reports and docs. The running stack was inspected read-only: live feed authenticated, PostgreSQL at 0003, 292 minute snapshots, 888 M3 rows. Baseline: 57 Python tests passed (1 opt-in skip).

Facts that shaped the design:

1. The validated archive has **NIFTY daily closes only** (no OHLC) and ATM-strike OI only. BANK NIFTY has no history.
2. Original exchange files exist locally and are hash-traceable:
   - the 7 NIFTY 50 annual files (OHLC), whose digests are recorded in `spot_import.csv`;
   - 889 NSE daily index close reports with acquisition receipts (NIFTY BANK OHLC, 2023-04 to 2026-11-03);
   - all 1,238 F&O bhavcopies of the Gate B manifest, with digests in `download_manifest.csv`.
3. There is no intraday history before the M2 feed (first real ticks 23 Nov 2026), so the 2–4 hour horizon cannot be validated historically.
4. The M2 extension hook lets M4 add subscriptions to the single ticker. M2 minute snapshots already store every subscribed quote (spot and OI).
5. The collector loop skips extensions when Kite is not logged in. M4 therefore runs its own worker thread, so daily horizons update without a login.

## Verified daily history (`backend/regime_sources.py` → `backend/regime_data/`)

Built offline from read-only inputs, failing closed on any mismatch (`reports/m4/history-build.json`):

| Check | Result |
|---|---|
| NIFTY annual files: SHA-256 vs `spot_import.csv` | 7 / 7 match; 1,712 sessions with OHLC (2020-01-01 → 2026-11-20) |
| NIFTY closes vs the validated archive (`imported_spot_history.csv`) | 1,712 / 1,712 identical |
| NSE index close reports: SHA-256 vs receipts, receipt URL date vs file date | 889 / 889 match. 3 reports print the date month-first (06, 10, 11 Apr 2023); they were accepted only because the transposition is exact and their NIFTY close equals the validated close |
| NIFTY close in index reports vs annual files | 0 mismatches in 889 |
| F&O bhavcopies: SHA-256 vs the Gate B manifest | 1,238 / 1,238 match |
| Derived ATM CE/PE OI vs Gate B's validated pairs (same date, expiry and strike) | 1,231 / 1,231 identical |
| F&O underlying price vs official close | NIFTY 586 / 586 identical; BANK NIFTY 577 / 577 identical |

Result: 2,950 rows, artifact SHA-256 `c11ef7700e4bf38c…`.

- **NIFTY:** OHLC 2020-01-01 → 2026-11-20, with front-expiry OI for 1,238 sessions.
- **BANK NIFTY:** OHLC 2023-04-03 → 2026-11-03 from the index reports. Closes for 4–17 Nov 2026 come from the F&O underlying price, which is used only because it matched every overlapping report. Window OI covers 898 sessions; expiry-level OI covers 1,238.
- **Missing upstream:** 18–19 Nov 2026 for BANK NIFTY, and the 18–20 Nov F&O files. These stay missing; nothing is filled.

The API verifies the artifact digest at load. A tampered or missing artifact gives `INSUFFICIENT_EVIDENCE` (tested).

## Design

```
NSE files (hash-checked) ─► regime_sources (offline) ─► backend/regime_data (artifact + manifest)
                                                              │
KiteTicker (single, M2) ─► MarketService quotes + minute snapshots ─┐
   ▲ extra subscriptions: front-expiry ATM±10 (M4 extension hook)    ├─► RegimeService (own thread, 5 s)
M3 PremiumEngine.overview (straddle, 1Y rank, 60-min trend) ────────┘     ├─ assess: intraday every 5 min (open + live);
Gate B validated pairs (HistoryStore) ──────────────────────────────────┘      daily every 30 min + on input change
                                                                            ├─ session bars (Kite prev close = OFFICIAL)
                                                                            ├─ outcome resolver (real data only)
                                                                            └─ startup validation run (background)
regime_assessments / regime_outcomes / regime_validation_runs / regime_session_bars ─► GET /api/v1/regimes/* ─► /regimes
```

- **Evidence and scoring** (`regime_engine.py`, pure functions). Each item casts weighted votes. A move of z standard deviations votes `tanh(|z|)` in its own direction and the rest SIDEWAYS. "Movement" evidence (rich premiums, rising volatility) splits between BULLISH and BEARISH. Scores are the weighted shares (0–100). Coverage is the available share of the horizon's configured weight. `INSUFFICIENT_EVIDENCE` applies below 50% coverage, or when core price evidence, trailing volatility, a live index price during the session, or a verifiable target window is missing.
- **Volatility.** The level is the mean of the available percentiles: 20-session realized vs the prior year, ATM straddle vs the 1Y same-DTE history, and intraday realized. The trend comes from weighted votes: realized 5/20-session ratio, premium-implied vs realized, intraday premium trend, holidays, shocks and expiry.
- **Outcomes** are fixed at the cutoff and stored with the assessment. Direction is the log return to the end of the window; SIDEWAYS means within ±0.5σ·√h, with σ the trailing 20-session daily volatility. Volatility uses the realized measure of the same length, banded against its own prior-year distribution (level) and its last-20-session median (trend). Windows:
  - intraday: 240 trading minutes, checkpoint at 120, crossing the session close when needed;
  - next session: close to close;
  - 3–5 sessions: reference close to the 5th session close, checkpoint at the 3rd.
- **Look-ahead prevention.**
  - Features at session D read only sessions ≤ D (a property test checks this across random sessions, and with every later value tampered).
  - Percentiles use only samples before D.
  - Thresholds and band edges are stored at the cutoff.
  - Outcomes read only later data.
  - The backtest fits nothing (`fitted_parameters: NONE`).
  - Live daily horizons during a session use the live price as a provisional close, with volatility statistics from the previous completed session.
- **Reuse and read-only.** No second ticker, broker client or thread in M2/M3. M4 adds about 64 instruments to the existing subscription through the extension hook (66 → 130 live) and reads M2 snapshots and M3 views. It writes only its own four tables. All six endpoints are GET.

## Implementation

| File | Change |
|---|---|
| `backend/regime_engine.py` | New. Rules (`m4-rules-1.0`), trading clock, point-in-time daily history and features, evidence builders (daily and intraday), scoring, outcome definitions |
| `backend/regime_service.py` | New. Live service: worker thread, M2 extension (OI window subscriptions), M2 snapshot reader, session bars, persistence with dedupe, outcome resolver, background validation, API views |
| `backend/regime_validation.py` | New. Walk-forward backtest, baselines, metrics (accuracy and CIs, binomial tests, calibration, confusion, per-year, per-evidence diagnostics), run persistence, CLI |
| `backend/regime_sources.py`, `backend/regime_history.py`, `backend/regime_data/*` | New. Offline history build with verification; artifact loader (digest-checked) |
| `backend/regime_storage.py`, `backend/migrations/versions/0004_market_regimes.py` | New. Additive tables `regime_assessments`, `regime_outcomes`, `regime_validation_runs`, `regime_session_bars`; reversible migration |
| `backend/regime_routes.py` | New. `GET /api/v1/regimes/{overview, assessments, assessments/{id}, performance, method, export}` |
| `backend/market_data.py` | Additive only: quotes keep the exchange day open/high/low from tick OHLC |
| `backend/main.py` | Wires the service and routes; `health/sources` gains `regime_engine` |
| `frontend/src/regimes.tsx`, `main.tsx`, `style.css` | New Market Regimes page; nav and labels (M4) |
| `backend/tests/test_regimes.py`, `frontend/e2e/m4.spec.ts`, `m4-live.spec.ts` (opt-in), `fixtures/m4-*` | New tests and generated TEST_FIXTURE payloads |
| `docs/MARKET_REGIMES.md`, `README.md`, `docs/openapi.json`, `frontend/src/contracts.ts` | Documentation; OpenAPI regenerated (6 new paths, existing operations unchanged) |
| `reports/m4/*` | Evidence scripts and outputs |

## Requirement evidence

| Requirement | Evidence | Result |
|---|---|---|
| Three horizons, both indices | Live: 6 assessments per cycle (2 indices × 3 horizons); `test_service_assesses_all_horizons_persists_and_captures_bars`; API test | PASS |
| Inputs: price, M3 premiums, OI/PCR, events | Evidence keys per horizon (engine); live 13:15 IST NIFTY intraday used all 14 items (news `NOT_AVAILABLE`) | PASS |
| Bullish/sideways/bearish evidence scores, not probabilities | Scores sum to 100; `probability_note` stored; calibration tables; UI banner and per-bar label | PASS |
| Volatility level and trend | Every assessment; outcome definitions; backtest metrics | PASS |
| Supporting/conflicting evidence and data reliability | Role per item; reliability per item and overall; unavailable inputs with reasons (UI and API tests) | PASS |
| Actual outcomes defined | `score_outcome`, `daily_outcome`, `intraday_outcome`; stored `outcome_rule` | PASS |
| No look-ahead | `test_daily_features_are_point_in_time`, `test_backtest_assessment_ignores_future_data`, `test_backtest_records_fix_outcome_rules_at_cutoff` | PASS |
| Historical predictive performance where reliable data exists | Walk-forward run stored in the DB, bit-identical to an independent recomputation; intraday reported `NOT_AVAILABLE` historically | PASS (results modest, see below) |
| Dashboard | `/regimes`; 4 fixture browser tests; real-deployment browser test | PASS |
| Learning dataset | 4,672 BACKTEST and growing LIVE records with cutoff, inputs, evidence, rule version and rules digest; outcomes table; CSV export | PASS |
| Never fabricate; allow `INSUFFICIENT_EVIDENCE` | Missing closes, OI, premiums and news are reported, never filled. Without a live price during the session, daily horizons are not called. BANK NIFTY never borrows NIFTY premium history | PASS |
| Reuse M2/M3; read-only | Single ticker (subscriptions added through the hook); GET-only OpenAPI test; no order, trade or strategy routes | PASS |

## Tests

| Suite | Command | Result |
|---|---|---|
| Python: pilot, Gate B, M1, M2, M3, M4 | `.venv\Scripts\python -m pytest -v tests gate_b_tests backend/tests` | **79 passed, 2 skipped** (`backend-tests.txt`). The 57 pre-existing tests are unchanged and pass; 22 are new. The 2 skips are the opt-in PostgreSQL tests |
| PostgreSQL storage (scratch DB `m4_scratch`, created and dropped) | `M3_TEST_DATABASE_URL=…/m4_scratch` with the M3 and M4 test files | **41 passed**, including M3's and M4's PostgreSQL tests (full validation persisted; live assessments, outcomes and session bars typed correctly) |
| Browser, against the deployed UI (logged in) | `npm --prefix frontend test -- --grep-invert "M2 real deployment"` with `VERIFY_M4_LIVE=1` | **13 passed, 2 skipped** (opt-in M2/M3 real-feed specs) (`browser-tests.txt`). The excluded M2 deployment test needs the logged-out state by design, as in M3. M1–M3 evidence screenshots were backed up and restored byte-for-byte |
| Frontend types and build | `npm --prefix frontend run types`, `run build` | PASS (existing bundle-size warning only) |
| Validation reproducibility | `python -m backend.regime_validation --no-persist` vs `GET /api/v1/regimes/performance` | Identical summaries for both indices (run `63f0f06f2ce48ace347ac07aecde98d9`) |

## Historical validation

Each session is assessed at its close from data up to that close, then scored against what happened. No rule parameter was fitted to these data. The sample starts once a prior year of 20-session volatility exists: NIFTY from July 2020, BANK NIFTY from October 2023. Premium and OI evidence exist for NIFTY from November 2021.

| Index · horizon | Sessions | Called / resolved | Engine accuracy (95% CI) | Always-majority (hindsight) | Persistence | p vs majority | Sign of bull/bear calls | p vs 50% |
|---|---|---|---|---|---|---|---|---|
| NIFTY · Next session | 2020-07-23 → 2026-11-20 | 1572 / 1572 | 36.8% (34%–39%) | 41.1% (sideways) | 37.1% | 1.000 | 54.6% (n=746) | 0.007 |
| NIFTY · Next 3–5 sessions | 2020-07-23 → 2026-11-20 | 1568 / 1568 | 36.1% (34%–39%) | 37.1% (sideways) | 33.6% | 0.806 | 53.1% (n=708) | 0.053 |
| BANKNIFTY · Next session | 2023-10-19 → 2026-11-17 | 760 / 761 | 37.8% (34%–41%) | 44.1% (sideways) | 34.0% | 1.000 | 49.7% (n=374) | 0.562 |
| BANKNIFTY · Next 3–5 sessions | 2023-10-19 → 2026-11-17 | 753 / 753 | 35.6% (32%–39%) | 42.2% (sideways) | 34.3% | 1.000 | 48.4% (n=335) | 0.744 |

Non-overlapping 3–5 session windows (every 5th assessment): NIFTY 35.0% (n=314, p=0.889), BANK NIFTY 37.8% (n=151, p=0.958).

| Index · horizon | Vol level accuracy (95% CI) | Level persistence | Level majority | Spearman (level pct vs realized vol) | Vol trend accuracy | Trend persistence | Trend majority |
|---|---|---|---|---|---|---|---|
| NIFTY · Next session | 45.6% (43%–48%) | 46.4% | 47.0% | 0.34 | 43.8% (41%–46%) | 41.6% | 40.3% |
| NIFTY · Next 3–5 sessions | 53.3% (51%–56%) | 51.7% | 44.8% | 0.43 | 57.0% (54%–59%) | 51.0% | 57.5% |
| BANKNIFTY · Next session | 39.8% (36%–43%) | 42.8% | 47.4% | 0.33 | 40.4% (37%–44%) | 37.9% | 38.6% |
| BANKNIFTY · Next 3–5 sessions | 48.5% (45%–52%) | 52.7% | 40.6% | 0.44 | 56.5% (53%–60%) | 53.1% | 53.7% |

Calibration, NIFTY next session (realized frequency of each class by its evidence-score band). The near-flat columns show the scores are not probabilities:

| Score band | Bullish: n · realized | Sideways: n · realized | Bearish: n · realized |
|---|---|---|---|
| 0–20 | 538 · 34.8% | 75 · 38.7% | 755 · 22.0% |
| 20–40 | 529 · 31.0% | 529 · 40.5% | 467 · 28.5% |
| 40–60 | 333 · 31.5% | 775 · 42.4% | 236 · 35.6% |
| 60–80 | 165 · 33.3% | 181 · 38.1% | 110 · 26.4% |
| 80–100 | 7 · 42.9% | 12 · 41.7% | 4 · 0.0% |

**Interpretation.**

- **Direction.** The rule set does not beat naive forecasts for three-class direction on either index. It calls SIDEWAYS more often (51–56%) than SIDEWAYS occurs (37–44%) and is right about 37% of the time. Accuracy varies by year (28–51%) with no consistent improvement, and is not higher at HIGH conviction.
- **NIFTY sign edge.** NIFTY's bull/bear calls carry a small sign edge on the next session (54.6%, p = 0.007, one of about ten headline tests). It weakens over 3–5 sessions (53.1%, p = 0.053) and is absent for BANK NIFTY. Treat it as a hypothesis for the learning dataset, not a tradeable signal.
- **Volatility.** It clusters, and the engine's level ranks realized volatility (Spearman 0.33–0.44). It adds little over persistence: slightly better for NIFTY, worse for BANK NIFTY.
- **Diagnostics.** In-sample diagnostics (`validation-tables.md`, NOT used to change rules) show that trend, momentum and range votes have about 55% sign accuracy for NIFTY. The contrarian PCR-extreme reading was wrong-signed in sample (38%, n = 128).
- **Full list.** All metrics, per-year results and confusion matrices are in `validation-summary.json` and `validation-tables.md`, and live on the dashboard.

**One definitional change before release.** The first backtest banded realized volatility against the 20-session distribution. A single session's realized volatility is noisier than a 20-session average, which pushed outcomes toward LOW/CONTRACTING (53% LOW). Outcomes now use the same measure's own distribution (one session, five sessions, or intraday range), giving base rates close to the intended 25/50/20/5 (NIFTY next session 30/47/18/5). No prediction weight or threshold was changed. The direction results above are identical before and after this change.

## Live deployment verification (real Kite feed, 23 Nov 2026)

- **Deploy and login.** Deployed at 13:12 IST; Kite was reconnected within seconds. The single ticker went from 66 to 130 subscriptions (M4's front-expiry ATM ± 10 windows added through the hook), with 0 ticks rejected. M3 kept recording.
- **Startup.** Migration `0004_market_regimes` applied. The validation run was stored at startup in the background (2,336 assessments per daily horizon, 4,672 outcomes) and is identical to the local recomputation.
- **Session bars.** Kite's previous close for 20 Nov was stored as OFFICIAL: NIFTY 25,800.60, equal to verified history; BANK NIFTY 64,635.20, the only source for that session. Today's PROVISIONAL bars carry exchange day OHLC (NIFTY O 25,929.15 H 25,992.60 L 25,458.25) and, for NIFTY, the 21-strike front-expiry window OI (2026-12-01).
- **Assessments on real data** (13:15–13:25 IST):
  - NIFTY next 2–4 hours: SIDEWAYS, MODERATE then LOW (≈10 / 51 / 39), 100% evidence coverage. The day's −1.31% move near the low, falling 60-minute momentum and calm intraday volatility (×0.76) outweighed a +3.1σ 20-session uptrend.
  - BANK NIFTY next 2–4 hours: BEARISH, MODERATE (12 / 39 / 49).
  - Daily horizons were `INSUFFICIENT_EVIDENCE` at 13:12 because they were assessed before the login; they re-assess at the 13:30 slot.
- **Checks.** `verify_live.py`: **109 checks, 0 failures**, run twice (`live-verification.json`). It recomputes evidence from stored inputs and checks stored thresholds, Kite closes vs verified history, label/score consistency, disclaimers, distinct records, one validation run and the GET-only surface. The real-deployment browser test passed (`live-dashboard*.png`; `*-market-hours.png` at 13:20 IST).

## Deferred validation (at your request)

1. **Live outcomes.** The first intraday outcomes resolve on 25 Nov around 11:00 IST (240 trading minutes cross the 24 Nov holiday). Next-session outcomes resolve after the 26 Nov login brings the official 25 Nov close. The resolver runs automatically; `GET /api/v1/regimes/performance` reports live results next to the backtest.
2. **Intraday replay of 23 Nov.** `reports/m4/replay_intraday.py 2026-11-23` rebuilds the intraday horizon point-in-time from stored M2/M3 data. Run it after the close: assessments up to about 11:30 IST resolve the same day. One session is a pipeline check, not evidence of skill.
3. **After-close behavior.** The final provisional close, the after-close daily assessment and the next-day OFFICIAL close capture are covered by fixture tests but not yet observed live.

## Deployment and preservation

- **Rollback images:** `options-intelligence-api:m3-backup-20261123`, `options-intelligence-ui:m3-backup-20261123`.
- **Deploy:** `docker compose -p options-intelligence up -d --build api ui` (`deployment.txt`), then one UI-only redeploy (`deployment-ui.txt`, API container ID unchanged, Kite session untouched).
- **Database, before → after** (`db-before-deploy.txt`, `db-after-deploy.txt`): benchmark rows 180 → 180, archive evidence 8,668 → 8,668, benchmark versions 1 → 1. M2 snapshots and M3 observations kept growing normally. Only the 4 new M4 tables were added.
- **Archive:** all 15 files in `reports/backfill_5y` are SHA-256 identical to the M2 baseline before and after deployment (`archive-before-deploy.json`, `archive-after-deploy.json`).
- **Security:** the credentials file, token handling and loopback bindings are unchanged. No endpoint returns tokens (tested); no mutation endpoint was added.

## Limitations and remaining issues

1. **Four small backend fixes are in the source and tests but not yet running.** Deploying them needs one more API restart and a Kite reconnect; I did not interrupt you again. They go live with `docker compose -p options-intelligence up -d --build api`, best after 15:30.
   - An `INSUFFICIENT_EVIDENCE` daily call is re-checked every 5 minutes, not every 30.
   - Session OI evidence is labelled with its real start time (today it started at 13:13 IST, not the open).
   - Quiet far-month contracts count toward the OI window when their OI is from today. Until then, BANK NIFTY window OI is not captured live.
   - Session bars record OI window details.
2. **BANK NIFTY daily horizons will mostly be `INSUFFICIENT_EVIDENCE` this week.** The 18–19 Nov BANK NIFTY sessions are missing upstream, so the 20-session range and 5-session volatility lack enough sessions. Calls should become available as new sessions accumulate: 5-session volatility from about 27 Nov, OI evidence once the fixes above are live. The missing sessions are not filled.
3. **No news or macro-event feed.** Events are limited to the exchange calendar and observed price shocks. A verified source is needed before news can count.
4. **The intraday horizon has no historical validation.** Only live outcomes will show its performance. Its weights are untested judgment.
5. **Calendar.** The exchange calendar ends on 2026-12-31. From late December, windows that reach into 2027 are `INSUFFICIENT_EVIDENCE` (`TARGET_WINDOW_UNVERIFIED`) until the 2027 NSE holiday circular is added to `backend/nse_calendar.json`.
6. **Premiums.** BANK NIFTY premium history is not validated, so premium evidence is not used for its daily horizons. Intraday premium evidence for both indices is live-only.
7. **Storage.** M2 minute snapshots now hold about 130 instruments instead of 66 (roughly double the size). The manual retention policy is unchanged. M4 adds about 200 assessment rows per trading day.
8. **Pre-existing, out of M4 scope.** `GET /api/v1/system/status` still hardcodes `live_feed`/`milestone`. The M2 deployment browser test needs the logged-out state. The frontend bundle-size warning remains.

## Evidence files (`reports/m4/`)

- `history-build.json`, `history-build.log`: verification of the daily history build
- `validation-summary.json`, `validation-tables.md`, `validation_tables.py`: historical validation output and tables
- `backend-tests.txt`, `browser-tests.txt`: test runs
- `live-verification.json`, `verify_live.py`: real-deployment checks
- `live-dashboard*.png` (`*-market-hours.png` at 13:20 IST), `dashboard-fixture.png`, `dashboard-mobile-fixture.png`: screenshots (fixture images are TEST_FIXTURE)
- `make_ui_fixtures.py`: SIMULATED fixture generator (real backend code, simulated market)
- `replay_intraday.py`: point-in-time intraday replay (deferred run)
- `deployment.txt`, `deployment-ui.txt`, `db-before-deploy.txt`, `db-after-deploy.txt`, `archive-before-deploy.json`, `archive-after-deploy.json`: deployment and preservation

## Review boundary

M4 is complete for independent review. M5 (strategy selection, execution, orders, P&L) has not been started.
