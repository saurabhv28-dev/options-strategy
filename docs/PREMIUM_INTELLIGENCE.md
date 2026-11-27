# M3 Premium Intelligence Engine

Read-only analytics on top of the M2 Kite collector and the validated Gate B NIFTY EOD archive. No orders, regimes or strategies.

## What it does

| Capability | Where |
|---|---|
| Live ATM CE, PE and straddle premiums, each normalized as `100 * premium / index LTP` | `backend/premium_engine.py` · `GET /api/v1/premiums/overview` |
| Comparison with 5Y / 1Y / 3M / 4W EOD distributions for the matching trading DTE and expiry family | `backend/premium_history.py` · `overview` cells, `GET /api/v1/premiums/distribution` |
| One-minute rolling-ATM and fixed-strike observations, expansion/contraction metrics | `premium_observations` table (migration `0003_premium_intelligence`) · `GET /api/v1/premiums/intraday`, `GET /api/v1/premiums/sessions` |
| Historical reconciliation of every benchmark key before ranks are shown | `GET /api/v1/premiums/reconciliation` |
| Dashboard | http://localhost:5173/premiums (`frontend/src/premiums.tsx`) |

All five endpoints are GET only. The engine adds no broker connection: it registers as an extension of the single M2 `MarketService` collector, adding ATM±2 strikes of the tracked expiries and the anchored fixed-strike contracts to the existing KiteTicker subscription, and runs once per collector loop. Engine errors are reported as `M3_*` codes and never stop streaming.

## Rules

- **Tracked expiries** per index: the nearest listed expiry (may be 0 DTE), the nearest expiry strictly after today, and the user's selected expiry.
- **ATM**: nearest listed strike with both CE and PE; an exact tie takes the lower strike. No fallback to another strike when a leg is missing.
- **Validity**: spot, CE and PE quotes must be LIVE (exchange time ≤ `KITE_MAX_QUOTE_AGE_SECONDS`, default 10 s) and within `KITE_MAX_QUOTE_SKEW_SECONDS` (default 3 s) of each other, with positive prices, during a verified open session. Otherwise the observation is INVALID with reason codes and no derived values. LTP outside bid/ask, missing depth and last trade older than 60 s are warnings.
- **Historical match**: only NIFTY; only the nearest expiry strictly after today (this is how Gate B built its sample, so on an expiry day the next expiry is the comparable one); trading DTE 1–5. 0 DTE is never compared with 1 DTE. Families: the expiry's own family (weekly/monthly) and `all_nearest`.
- **Statistics** reproduce Gate B: window `boundary(as_of, window) <= trade_date < as_of`; deviation `100 * (current / mean - 1)` only with ≥5 samples and QUALIFIED coverage; empirical percentile rank `100 * count(history ≤ current) / n` only with ≥20 samples, QUALIFIED coverage and a reconciled sample. Published quantiles are never interpolated into ranks; suppressed values stay null with reasons.
- **Indicative**: live intraday LTPs versus NSE EOD closing premiums are always labeled `INDICATIVE_INTRADAY_VS_EOD`. After the close the last valid recorded minute of the session is used and labeled `LAST_RECORDED`.
- **Minute recording**: the first valid sample in each minute is stored; if none arrives by second 50 an INVALID row with reasons is stored. One row per index/expiry/basis/minute (unique constraint). Gaps are never filled.
- **Fixed strike**: the contracts of the session's first valid rolling-ATM observation. The anchor is restored from storage after an API restart, so restarts do not re-anchor.
- **Expiry and day changes** start new series (keyed by session date and expiry); series are never spliced.
- **BANK NIFTY**: live premiums and intraday tracking only; history is NOT_AVAILABLE until validated.

## Operation

Deploy with the existing procedure (`docker compose -p options-intelligence up -d --build api ui`); the API startup command applies migration 0003 automatically. An API restart drops the in-memory Kite session, so reconnect Kite in Settings afterwards. Storage grows by roughly 3,000 rows per trading day (8 series × 375 minutes); the M2 retention policy (90 days local, archive before deletion, no automatic deletion) applies.

Verification: `python -m pytest -q tests gate_b_tests backend/tests`, `python reports/m3/reconcile_history.py --api`, `python reports/m3/verify_live.py 20` (real feed), `npm --prefix frontend test`.
