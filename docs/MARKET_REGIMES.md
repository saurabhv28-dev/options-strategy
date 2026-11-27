# M4 Market Regime Intelligence Engine

Read-only evidence assessments of direction and volatility for NIFTY and BANK NIFTY over three horizons. No orders, strategies or recommendations.

## What it does

| Capability | Where |
|---|---|
| Assessments for the next 2–4 trading hours, the next trading session and the next 3–5 sessions | `backend/regime_engine.py` (evidence, scoring, outcomes) · `backend/regime_service.py` (live scheduling) |
| Direction: BULLISH / SIDEWAYS / BEARISH evidence scores (0–100, not probabilities) or `INSUFFICIENT_EVIDENCE` | every assessment |
| Volatility: LOW / NORMAL / HIGH / EXTREME and EXPANDING / STABLE / CONTRACTING | every assessment |
| Explainability: each evidence item with value, source, reliability, time, votes and role (supporting / conflicting / neutral); unavailable inputs with reasons | `evidence` in each record · Market Regimes page |
| Verified daily history: index OHLC and front-expiry option OI built from hash-checked NSE files | `backend/regime_sources.py` → `backend/regime_data/` (artifact + manifest) |
| Learning dataset: every assessment with cutoff time, inputs, evidence, rule version and the outcome rule fixed at that time; outcomes attached later | tables `regime_assessments`, `regime_outcomes`, `regime_session_bars`, `regime_validation_runs` (migration `0004_market_regimes`) |
| Historical validation (walk-forward, no look-ahead) | `backend/regime_validation.py` · `regime_validation_runs` · `GET /api/v1/regimes/performance` |
| API (GET only) | `/api/v1/regimes/overview`, `/assessments`, `/assessments/{id}`, `/performance`, `/method`, `/export` |
| Dashboard | http://localhost:5173/regimes (`frontend/src/regimes.tsx`) |

## Inputs

- **Price behavior.** Daily: 20- and 5-session moves in units of trailing volatility, latest session move, position in the 20-session range, realized volatility (overnight gap² + high-low range estimator; close-to-close where OHLC is missing). Intraday: move since the previous close, 60- and 15-minute momentum, position in the day's range and intraday realized volatility from M2 one-minute snapshots.
- **M3 premium intelligence.** NIFTY ATM straddle (% of spot) for the nearest expiry after today against the validated 1Y same-DTE history (Gate B rank), premium-implied versus realized daily move, and the 60-minute rolling-ATM straddle trend. BANK NIFTY has no validated premium history, so premium evidence is not used for its daily horizons.
- **OI / PCR.** Front expiry (nearest expiry strictly after the trade date), ATM ± 10 listed strikes: net put-minus-call OI change, PCR change and PCR level against its prior year (extremes only, contrarian). History comes from NSE F&O bhavcopies; live values come from M4's own subscriptions on the single M2 ticker.
- **Material events.** Exchange-calendar holidays and long breaks, expiry in the next session, the session close inside an intraday window, opening gaps and price shocks (|move| ≥ 2.5σ). **No news or macro-event feed is connected**: it is reported as `NOT_AVAILABLE` with zero weight and nothing is inferred.

## Scoring

Each available item casts weighted votes (`RULES` in `regime_engine.py`, version `m4-rules-1.0`). Small moves vote SIDEWAYS, larger ones vote in their own direction (`tanh(|z|)`). Scores are the weighted shares of the available evidence. The label is the top score; conviction is the margin to the second (under 10 LOW, 10–25 MODERATE, above 25 HIGH). `INSUFFICIENT_EVIDENCE` when under 50% of the configured weight is available, core price evidence is missing, trailing volatility is unavailable, the live index price is not live during the session, or the target window cannot be verified from the exchange calendar (2027 is not yet covered).

The volatility level is the mean of the available percentiles (20-session realized vs the prior year, ATM straddle vs 1Y history, intraday realized): <25 LOW, 25–75 NORMAL, 75–95 HIGH, ≥95 EXTREME. The volatility trend is the top of weighted EXPANDING / STABLE / CONTRACTING votes.

## Outcomes (fixed at the cutoff and stored with each assessment)

| Horizon | Window | Direction outcome | Volatility outcome |
|---|---|---|---|
| Next 2–4 trading hours | 240 trading minutes from the cutoff (checkpoint at 120); crosses into the next session when needed | log return of the index vs the reference LTP; SIDEWAYS within ±0.5σ·√(240/375) | minute-return realized vol vs the prior-year distribution of the intraday range estimator |
| Next session | close of the reference session → close of the next session | SIDEWAYS within ±0.5σ | one-session realized vol vs its own prior-year distribution |
| Next 3–5 sessions | reference close → 5th session close (checkpoint at the 3rd) | SIDEWAYS within ±0.5σ·√5 | five-session realized vol vs its own prior-year distribution |

σ is the trailing 20-session daily volatility known at the cutoff. Volatility trend outcome: realized vol divided by the median of the same measure over the last 20 sessions (above 1.25 EXPANDING, below 0.80 CONTRACTING). Outcomes need real data: a missing minute or close leaves the outcome pending, then `UNAVAILABLE` with reasons. Official closes come from the verified history or, for newer sessions, from Kite's previous-close field the next trading day.

## Live operation

- M4 runs on its own worker thread every 5 s, so daily horizons keep updating without a Kite login. Intraday assessments run every 5 minutes while the market is open with a live feed; daily horizons every 30 minutes during the session (re-checked every 5 minutes while the last call was `INSUFFICIENT_EVIDENCE`) and whenever their inputs change outside the session. Identical repeats are not stored.
- M4 adds the front-expiry ATM ± 10 strikes of both indices to the existing M2 subscription through the extension hook (about 60–85 extra instruments). There is no second ticker or broker client.
- Session bars: Kite's previous close is stored as the OFFICIAL close of the previous session; today's open/high/low/last and window OI are stored as PROVISIONAL every 5 minutes.
- Historical validation runs once per rule/data version at startup in the background and is stored in `regime_validation_runs`.

## Rebuilding the verified history

```powershell
.venv\Scripts\python -m backend.regime_sources --out backend/regime_data --evidence reports/m4/history-build.json
```

Inputs are read-only: NIFTY annual files (`data/raw/nifty_spot`, SHA-256 must equal `reports/backfill_5y/spot_import.csv`; closes must equal the validated archive), NSE index close reports with acquisition receipts (`C:\nifty-research\...\raw\indices`), and the F&O bhavcopies listed in `reports/backfill_5y/download_manifest.csv` (SHA-256 must equal the manifest). The build fails closed on any mismatch. A rebuilt artifact changes the validation run identity, so the next API start stores a new run. The API image must be rebuilt to ship a new artifact.

## Verification

`.venv\Scripts\python -m pytest -q tests gate_b_tests backend/tests` · `.venv\Scripts\python -m backend.regime_validation --no-persist` · `.venv\Scripts\python reports/m4/verify_live.py` · `.venv\Scripts\python reports/m4/replay_intraday.py 2026-11-23` · `npm --prefix frontend test -- m4.spec.ts` · opt-in `$env:VERIFY_M4_LIVE='1'; npm --prefix frontend test -- m4-live.spec.ts`. See [M4 validation](../reports/m4/M4_VALIDATION.md).
