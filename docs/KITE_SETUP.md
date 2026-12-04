# Kite M2 local setup

The running application uses Docker Compose project `options-intelligence`. The UI uses host port 5173, the trading API uses 8000, and the Kite login callback uses 8765. The standalone tick recorder uses 8766. Host ports bind to the loopback interface.

Keep the registered redirect exactly `http://127.0.0.1:8765/kite/callback`. In this workspace the existing credential file is named backend/env (without a leading dot). Compose mounts it as /workspace/backend/.env read-only; host development supports the same legacy filename fallback. The credential file is mounted read-only, excluded from images and never rewritten by application code. Configuration loads at runtime. Use backend/.env.example only as a template; do not overwrite an existing .env. A mismatch yields CONFIGURATION_ERROR. Restart the API after intentional configuration changes.

For initial setup, follow [the intern setup guide](INTERN_SETUP.md) to create `backend/env` and build all services, including the recorder. To keep recording during desk maintenance, replace only `api` or `ui` with Compose. The PostgreSQL volumes persist across restarts, and the validated archive is mounted read-only. Startup applies the application migrations and imports the archive. Vite proxies `/api` and `/ws` to port 8000 for frontend development. Open **http://localhost:5173/login**.

Choose Connect Kite, complete Zerodha authentication yourself, and return to Settings. The 8765 host sets an HttpOnly login-binding cookie and a five-minute one-use state; token exchange is server-side. An opaque one-use 30-second local handoff establishes the localhost UI's HttpOnly session cookie, then immediately redirects to clean /settings. This handoff contains no broker token. Access logging is disabled on both proxies and API to avoid callback query retention. Responses use no-store and no-referrer. No credentials are stored in browser JavaScript or local storage. The trading API keeps its access token in memory and shares a daily copy with the standalone recorder through a private volume. Trading API restarts require a new trading sign-in. Disconnect stops the worker's broker connection and discards its local token, without calling trading APIs. Mutations require the local session, explicit Origin and action header. Open the UI at localhost (the callback host is 127.0.0.1).

Kite sessions expire daily. An expired session requires another sign-in. The default Paper book simulates fills, and Real orders require a separate server setting and a dashboard mode switch. One collector thread owns the desk ticker, reconciles incremental subscriptions every three seconds, and requests REST snapshots on subscription changes or reconnect. React resumes from a REST snapshot, then accepts increasing WebSocket sequence numbers for that server run.

Instrument master refreshes on authentication and daily; UIDs are derived from contract identity, not recycled broker tokens. ATM ties select the lower listed strike and require both CE and PE. Complete months use the last listed expiry as monthly; the farthest incomplete month remains unclassified. Expired selections roll visibly; unexpired selections are retained. Calendar dates outside verified coverage fail closed. Historical calendar is read from coverage_by_date.csv; backend/nse_calendar.json extends coverage from 2026-11-21 through 2026-12-31 using NSE F&O circular FAOP71777. Special sessions require explicitly verified hours. Update calendar evidence before using 2027; never extrapolate weekdays.

Minute evidence is stored in additive flat tables matching the existing application's schema convention: instrument_master_versions (complete contract metadata per retrieval), live_quote_snapshots (observed quotes separate from derived values), kite_connection_events (redacted code/time). Retain minute evidence locally for 90 days, then export older complete partitions to checksum-verified Parquet with a manifest before any deletion. Automatic deletion is disabled. Storage failures appear in Data Health.

### Standalone recorder

Start the independent `archive-db` and `recorder` services alongside the desk. The recorder executable is `python -m backend.recorder_app`, run by its own container with a restart policy and dedicated spool volume. It opens its own Kite WebSocket for spot, VIX and its rolling option watchlist. The trading API publishes the daily Kite access token to a private local volume at sign-in. The recorder continues after the trading API stops. A desk restart still requires a trading sign-in before trading resumes.

Cockpit's **Start recording** control calls the recorder. The recorder also starts at 09:00 IST on regular verified sessions and uses the calendar for special sessions. It records through the applicable close plus a two-minute arrival grace and drains the backlog. It keeps each raw packet with its receipt and exchange timestamp, and writes to PostgreSQL about every two minutes. An archive outage leaves a backlog on disk until writes recover. Cockpit and `/api/v1/recorder/status` show feed state, drops, pending packets, and the last confirmed database update.

The direct recorder API listens on `http://127.0.0.1:8766`. Send `POST /api/v1/recorder/token` with a JSON `request_token` from an authorized Kite login, then `POST /api/v1/recorder/start` to start early or let the schedule start it. Both backend calls accept the recorder bearer credential in `Authorization: Bearer ...`. The credential resides at `/var/lib/options-recorder/control.key` in the recorder service. Keep it and Kite tokens out of URLs, shell history and logs. The token endpoint exchanges and stores the token on the server.

The desk reads `feed_ticks` and `feed_bars` from the standalone archive for sessions on or after the configured `FEED_ARCHIVE_FROM` date. Older sessions remain in their original database. Data from both stores is available through the existing feed and replay endpoints.

For replay data, call `/api/v1/feed/ticks?session=YYYY-MM-DD` once per trading day, optionally with `instrument_token`. Pass the returned `next_after_id` as `after_id` to fetch the next page, and stop when it is null. The existing `/api/v1/feed/bars` endpoint continues serving one-minute history.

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
