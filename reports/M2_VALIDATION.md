# M2 Validation — Kite Live Data Integration

Date: 2026-11-22 (Asia/Kolkata). Scope: M2.1–M2.4 only. Market Regime Engine, strategies, exits, orders and P&L have not been implemented.

## Outcome

Implementation is deployed to the existing local application. Automated and local transport checks pass. **Real broker authorization and market-session acceptance are NOT passed:** the real Connect button reaches Zerodha's login form, which requires the user's login; the backend remains LOGIN_REQUIRED. The exchange calendar reports a closed Sunday. No fixture is presented as a real market observation.

## Architecture and ports inspected before implementation

Existing FastAPI `/api/v1/*` API and React application were running as Docker Compose project `options-intelligence`, with PostgreSQL on host 5433. Vite development proxy targeted 8000; deployed UI uses nginx. Port 8765 was unused. Existing historical tables/importer, source manifests, audit records and read-only archive mount were retained.

Final routing:

| Surface | Host address | Destination |
|---|---|---|
| React UI | http://localhost:5173 | Existing nginx container, port 80 |
| REST APIs | http://127.0.0.1:8000/api/v1 | Existing FastAPI container, port 8000 |
| Registered callback | http://127.0.0.1:8765/kite/callback | Same FastAPI process, container port 8000 |
| Browser push | ws://localhost:5173/ws/v1/market | nginx upgrade proxy to same API |

No duplicate backend or broker stream was started. All host bindings are loopback. Access logging is disabled for API/nginx. Internal 0.0.0.0 is only the container listener; host ports remain 127.0.0.1.

The supplied architecture-spec and api-contracts.ts filenames were absent; existing backend/main.py, frontend/src/contracts.ts, OpenAPI, migrations, importer and tests were inspected instead. The handoff ZIP was read as implementation requirements, not as authority for trading or unrelated actions.

## M2.1 — Authentication and credential checks

**Implemented; automated security tests PASS; real login BLOCKED on user authentication.**

- Official kiteconnect SDK 5.0.1 isolates login, token exchange, instruments, quotes and ticker. No trading wrapper methods or execution routes.
- Runtime configuration only; callback URL mismatch produces CONFIGURATION_ERROR. Missing configuration remains NOT_CONFIGURED.
- Existing credential file was actually `backend/env`, not `backend/.env`. Contents were not displayed or rewritten. Compose now mounts that existing file read-only at `/workspace/backend/.env`; host runtime supports the same legacy filename. `.env`, `env`, token state and logs are excluded from image/build or Git as applicable. An empty `.env` directory created by Docker's initial missing bind source was removed; no credential file was removed.
- Current runtime reports configured=true, authenticated=false, LOGIN_REQUIRED, no configuration error.
- Real Settings button -> port 8765 -> official Zerodha login page verified in browser. The broker form requires user ID/password; no stored broker login was available.
- Five-minute one-use state plus HttpOnly binding cookie; callback token exchange occurs once server-side. Replay/wrong state rejected. Callback success is fixture-tested, not real-broker verified.
- A 30-second one-use opaque local handoff establishes the localhost UI session cookie, then redirects to clean `/settings`. It contains no broker token. Cookies are HttpOnly, local-only, with SameSite restrictions. Callback/handoff responses are no-store/no-referrer. Local mutation endpoints require session, allowed Origin and explicit action header.
- Tokens remain in memory; restart/disconnect invalidates the local session. No token persistence. SDK raw error logging is suppressed; diagnostics store only time/code. Daily expiry/403 stops the feed and requires login.

## M2.2 — Instruments, expiry and calendar checks

**Implemented; fixture tests PASS; real master retrieval pending broker login.**

- Both index tokens resolve from NSE metadata and configurable symbol names, not fixed IDs. NFO CE/PE contracts retain metadata and stable identity hashes; reused tokens cannot inherit a different contract's quote.
- Expiries are actual listed dates per index; no fixed weekday/strike-step or BANK NIFTY weekly assumption. Monthly classification uses the last listed expiry of a complete month; the incomplete farthest month is explicitly unknown.
- ATM is nearest listed strike; equal-distance ties select the lower strike. Both CE and PE must exist. Windows support radius 3/5/10.
- Trading DTE counts eligible sessions strictly after observation through expiry. Expiry-day zero is never mapped to one. Tests cover historical Thursday and Tuesday expiries, Nov 24 holiday, special-session hours and unknown future calendar.
- Existing archive calendar retained. Evidence-backed extension covers 2026-11-21 through 2026-12-31 using [NSE F&O holiday circular FAOP71777](https://nsearchives.nseindia.com/content/circulars/FAOP71777.pdf). Uncovered 2027 dates fail closed with CALENDAR_UNVERIFIED.
- Unexpired user selection is retained; expired selection rolls with visible context. Instrument master refresh occurs after authentication and daily, with three bounded attempts separated by at least 60 seconds.

## M2.3 — Collector, transport and storage checks

**Implemented; local transport and fixture tests PASS; actual broker ticks/reconnect pending authorization and market session.**

- One process-owned collector thread and one KiteTicker; REST requests and browser connections do not create ticker connections. Full quote mode, bounded selected windows, incremental subscription reconciliation every 3 seconds.
- REST snapshot requested for added subscriptions and on reconnect. Retry cap and backoff use SDK support. Reconnect test confirms connection reuse and expiry stops ticker.
- Original exchange timestamp and UTC receive time retained separately. Older packets cannot overwrite newer broker timestamps. Missing bid/ask, OI, OI-change and IV remain null.
- Freshness, session state and cross-instrument skew gate normalized values. Missing/stale/skewed legs do not produce comparable straddles. LTP remains distinct from depth.
- Server WebSocket pushes every 500ms with epoch and increasing sequence. Actual deployed transport was checked, receiving both index records and increasing sequence (`m2/websocket-check.json`). No authenticated broker ticks were present.
- Additive migration 0002 creates instrument_master_versions, live_quote_snapshots and kite_connection_events using the existing flat application schema. Contract master metadata is stored in versioned JSON, rather than introducing a separate normalized instrument_contracts table. Minute snapshots separate observed quotes from derived values; no raw tick firehose.
- Retention/archive policy documented in KITE_SETUP.md: 90-day local minute retention target, checksum-verified archive before deletion. Automatic archival/deletion is not implemented; nothing is silently discarded.

## M2.4 — Dashboard, option chain and benchmark checks

**Implemented; UI and regression tests PASS; real populated chains and live comparison pending broker login.**

- Simultaneous NIFTY/BANK NIFTY tiles, actual selected-expiry/DTE fields, ATM legs, normalized premiums and truthful null/disconnected states.
- Option chain includes CE-left/strike/PE-right, bid/ask, OI, volume, null OI change, timestamps, expiry/index/radius controls.
- Settings connection controls and Data Health show token/stream state, worker state, selected subscriptions, master retrieval, broker connect/disconnect times, quote ages and redacted events.
- WebSocket reconnect fetches REST before newer push events; older sequence events are rejected. Live query updates are isolated from the historical chart. Option chain and comparison refresh in the background.
- Comparison matches NIFTY DTE/family/window/metric and records original benchmark version/quality/sample count. Percentage units preserved; deviation is `100*(current/mean-1)`. No precise rank invented from quantiles; available brackets only. Intraday comparisons always INDICATIVE_VS_EOD.
- BANK NIFTY history stays NOT_AVAILABLE. Zero DTE, missing calendar/family/quotes and inadequate samples produce explicit unavailability. EOD data is never rewritten from Kite ticks.
- Regimes, strategies and execution remain NOT_READY shells.

## Historical preservation check

**PASS.** All 15 files in reports/backfill_5y, including the Gate B SQLite archive, were SHA-256 compared before/after: no changes (`m2/archive-integrity.json`). Current PostgreSQL/API evidence retains 1,231 validated ATM pairs and 180 benchmark records. The 5Y/all_nearest/3-DTE straddle mean is exactly **1.1979014481296153%** at API float precision. Existing regression tests also check all statistics against original CSV decimal values and import idempotency/atomicity.

## Test commands and results

| Check | Command/evidence | Result |
|---|---|---|
| Python, historical, contracts and M2 | `.venv\Scripts\python -m pytest tests backend/tests gate_b_tests -q` | 34 passed (13.96s), one deprecation warning |
| Frontend TypeScript/build | `npm --prefix frontend run types`; `npm --prefix frontend run build`; Docker UI build | PASS |
| Browser UI/integration tests | `npm --prefix frontend test` | 4 passed |
| Real local WebSocket | Docker Python websockets client, two successive payloads | PASS, 2 indices, sequence increases |
| Fixture browser render latency | Clearly labeled TEST_FIXTURE / SIMULATED push | 148 ms on final browser run; **not broker end-to-end latency** |
| Runtime API/DB reconciliation | `python reports/m2/validate_runtime.py` | PASS; public/redacted JSON saved |
| Credential exposure boundary | status JSON excludes tokens; fixtures verify token absence/replay/CSRF; image exclusions and disabled access logs | PASS for inspected paths; real authorized callback still unverified |

Nonblocking warnings: existing Starlette TestClient/httpx deprecation; Vite warns about the approximately 748 kB JS bundle. There is no standalone frontend unit-test framework in the existing app; Playwright tests exercise UI behavior and push ordering. No separate unit-runner pass is claimed.

Initial browser test failed because credentials were not mounted from the actual legacy filename; corrected and rerun successfully. One runtime evidence request during container replacement disconnected; rerun after healthy startup passed. Initial sandbox tests lacked Windows socket access; rerun with local socket access passed.

## Screenshots

These are the deployed app with real **unauthenticated** state, not simulated populated market data.

![Settings](m2/settings.png)

![Dashboard](m2/dashboard.png)

![Option chain](m2/option-chain.png)

![Data health](m2/health.png)

## Unresolved acceptance items and review boundary

1. User must complete Zerodha authentication from Settings. Browser navigation reaches the correct broker login form, but successful real token exchange/account authorization is not verified. No credentials or OTP were requested in chat.
2. Real instrument-master entitlements, actual option/spot ticks, real disconnection recovery and sub-2-second broker-receive-to-browser latency require that authorization and a live exchange session. Today is Sunday 2026-11-22. No real-feed pass is claimed from fixtures.
3. Calendar coverage beyond 2026-12-31 requires reviewed exchange calendar evidence. Far-month family classifications deliberately remain unknown when the listed schedule is incomplete.
4. Long-term snapshot export/retention is a documented operational policy, not an automated archive job. Multi-process/multi-user production deployment is outside the local single-worker scope.

Stop here for M2 review. Do not begin the Market Regime Engine until separately requested.

## Evidence files

- m2/backend-tests.txt — full Python regression output
- m2/browser-tests.txt — browser tests and labeled fixture latency
- m2/api-evidence.json — redacted live deployment API snapshots
- m2/websocket-check.json — actual local transport check
- m2/archive-before.json and m2/archive-integrity.json — historical hashes and comparison
- m2/services.txt — actual port mappings
- docs/KITE_SETUP.md — configuration, daily login, security boundary and operations

## 2026-11-23 live-feed repair

See [feed repair validation](m2-feed-fix/VALIDATION.md) for the UTC/IST timestamp correction, reactor-safe socket lifecycle, bounded feed recovery, stale-price labels and option-chain radius correction. User authentication and real streaming were subsequently verified: 31 observations over 62 seconds kept both indices LIVE, with accepted ticks rising from 218 to 4,608 and zero timestamp rejections. This supersedes the original report's pending real-login/real-tick result for those checks; long-term reliability is not inferred from a short observation.
