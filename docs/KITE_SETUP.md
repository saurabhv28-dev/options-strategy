# Kite M2 local setup

The running application uses Docker Compose project `options-intelligence`: UI host port 5173 -> nginx 80; REST host port 8000 -> FastAPI 8000; callback host port 8765 -> **the same FastAPI process**, container port 8000. All host mappings bind 127.0.0.1. No second broker worker or callback bridge is started.

Keep the registered redirect exactly `http://127.0.0.1:8765/kite/callback`. In this workspace the existing credential file is named backend/env (without a leading dot). Compose mounts it as /workspace/backend/.env read-only; host development supports the same legacy filename fallback. The credential file is mounted read-only, excluded from images and never rewritten by application code. Configuration loads at runtime. Use backend/.env.example only as a template; do not overwrite an existing .env. A mismatch yields CONFIGURATION_ERROR. Restart the API after intentional configuration changes.

Start/update: `docker compose -p options-intelligence up -d --build api ui`. This retains the PostgreSQL volume and mounts the validated archive read-only. Do not use `down -v`. The additive migration runs through the existing import startup command. For host development, run one API worker on port 8000 and arrange the same loopback 8765 callback mapping; the supported turnkey configuration is Compose. Vite proxies /api and /ws to 8000. Open **http://localhost:5173/login**.

Choose Connect Kite, complete Zerodha authentication yourself, and return to Settings. The 8765 host sets an HttpOnly login-binding cookie and a five-minute one-use state; token exchange is server-side. An opaque one-use 30-second local handoff establishes the localhost UI's HttpOnly session cookie, then immediately redirects to clean /settings. This handoff contains no broker token. Access logging is disabled on both proxies and API to avoid callback query retention. Responses use no-store and no-referrer. No credentials are stored in browser JavaScript or local storage. Access tokens live only in backend memory; API restarts require login again. Disconnect stops the worker's broker connection and discards its local token, without calling trading APIs. Mutations require the local session, explicit Origin and action header. Open the UI at localhost (the callback host is 127.0.0.1).

Kite sessions expire daily; failures/403 require login again. There is no silent token refresh. Only instruments, quotes, authentication and KiteTicker are wrapped; there are no orders, holdings, funds or positions routes. One collector thread owns a single ticker, reconnect is bounded, incremental subscriptions reconcile every 3 seconds, full mode is used, REST snapshots occur on subscription changes/reconnect. Stream snapshots push every 500 ms; React reconnect first fetches REST then accepts increasing sequence numbers for that server epoch.

Instrument master refreshes on authentication and daily; UIDs are derived from contract identity, not recycled broker tokens. ATM ties select the lower listed strike and require both CE and PE. Complete months use the last listed expiry as monthly; the farthest incomplete month remains unclassified. Expired selections roll visibly; unexpired selections are retained. Calendar dates outside verified coverage fail closed. Historical calendar is read from coverage_by_date.csv; backend/nse_calendar.json extends coverage from 2026-11-21 through 2026-12-31 using NSE F&O circular FAOP71777. Special sessions require explicitly verified hours. Update calendar evidence before using 2027; never extrapolate weekdays.

Minute evidence is stored in additive flat tables matching the existing application's schema convention: instrument_master_versions (complete contract metadata per retrieval), live_quote_snapshots (observed quotes separate from derived values), kite_connection_events (redacted code/time). Raw ticks remain in memory. Retention: retain minute evidence locally for 90 days, then export older complete partitions to checksum-verified Parquet with a manifest before any deletion. Automatic deletion is deliberately disabled; master provenance is retained with the archived partition. Storage failures appear in Data Health.

LTP is monitoring-only. Missing depth, OI reference and IV remain null. Freshness uses broker timestamps and receive time separately; normalized premiums require fresh spot and both legs with <=3-second skew. Closed markets do not yield fresh comparable EOD observations. Comparison requires matched index/DTE/family and >=20 samples; only percentile brackets from available quantiles are exposed. BANK NIFTY never borrows NIFTY history. DTE zero never maps to one.

Official references consulted:
- https://kite.trade/docs/connect/v3/user/
- https://kite.trade/docs/connect/v3/market-quotes/
- https://kite.trade/docs/connect/v3/websocket/
- https://kite.trade/docs/pykiteconnect/v4/
- https://nsearchives.nseindia.com/content/circulars/FAOP71777.pdf

This is a single-user loopback development service. Remote exposure, extra workers and production HTTPS deployment are outside M2.

### 2026-11-23 feed recovery update

Settings now includes **Retry live feed** to restart only the market-data socket without discarding the authenticated token. Use Connect Kite only for LOGIN_REQUIRED/AUTH_EXPIRED or after an API process restart. An open-market stream silent for 45 seconds is recovered with bounded retries. Stream SDK timestamps are normalized from host-local time into UTC separately from REST exchange-local timestamps, so running the container in UTC is supported. Health includes accepted/received/rejected tick counts and last tick time. Stale tiles retain the last observation with an explicit non-live label.

### 2026-11-23 M3 premium intelligence

The same single collector now also subscribes ATM±2 strikes of the nearest listed expiry, the nearest expiry after today and the selected expiry, plus each session's anchored fixed-strike contracts (typically 30–50 extra instruments). M3 records one premium observation per minute per series in `premium_observations`; see [Premium Intelligence](PREMIUM_INTELLIGENCE.md). No additional broker connection, credential handling or order capability is introduced.
