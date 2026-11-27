# Kite feed repair — 2026-11-23

## Problem and causes

The authenticated collector could show CONNECTED while index prices stopped at the initial REST snapshot, then became STALE. After disconnect/login it could also remain DISCONNECTED.

1. KiteTicker decodes binary Unix epochs with `datetime.fromtimestamp`, returning a host-local naive datetime. The container is UTC, but the shared ingestion helper treated all naive broker times as Asia/Kolkata (appropriate for REST). Stream timestamps moved 5h30m backwards, and the monotonic quote guard correctly rejected them against newer REST timestamps.
2. Socket connect/close operations were called from worker/HTTP threads even after Twisted's reactor was running. Subscription changes were dispatched correctly, but lifecycle operations were not. Re-login could leave a new socket stalled. Exhausted SDK retries also had no collector recovery path.
3. Live browser validation found an independent option-chain HTTP 422: FastAPI does not coerce query string `radius=5` to an integer Literal. The default integer worked, while the browser's explicit parameter failed.

## Changes

- Normalize SDK stream timestamps from host-local time to aware UTC at the stream boundary. REST timestamp handling stays in exchange local time. Preserve the older-packet rejection rule.
- Dispatch socket connect/close/subscription operations onto the running reactor. Initial connection starts the single reactor; reconnect never stops it.
- Detect an open-market stream silent for 45 seconds. Replace its socket with a 30-second cooldown and at most three unsuccessful collector recovery attempts; SDK backoff remains bounded. No automatic recovery churn for quiet closed markets.
- Add session/Origin/action-header-protected `POST /api/v1/kite/reconnect` and Settings **Retry live feed**, preserving the access token. This is a market-data socket restart only.
- Track received/accepted/rejected tick counts and last tick time in redacted health diagnostics. Clear cached quotes when a new authenticated session begins. Ignore callbacks from replaced sockets.
- Label cached non-live tile values **Last received price — not live**, display exchange time in IST and quote age. Clear derived normalized values when the browser socket disconnects.
- Parse radius as an integer query parameter, then explicitly validate 3/5/10. Invalid radii still return 422.
- Credentials, historical data, read-only boundaries and regime scope are unchanged. Access tokens are still memory-only, so deployment restarts require login.

## Tests

- Full Python/history/M2 suite: **38 passed** (`backend-tests.txt`).
- Real SDK binary-packet parsing and market tests in an isolated UTC Linux container: **15 passed** (`linux-tests.txt`).
- Final focused M2 suite including radius query requests: **15 passed** (`final-kite-tests.txt`).
- Frontend TypeScript/Vite build: passed.
- Browser regression suite: **5 passed** (`browser-tests.txt`), including cached-price warning and authenticated retry control using labeled fixtures.
- Live browser acceptance is opt-in: `$env:VERIFY_KITE_LIVE='1'; npm --prefix frontend test -- live-verification.spec.ts`. This avoids requiring an active broker account in ordinary regression runs.

## Real feed evidence

After the user authenticated, 31 observations over approximately 62 seconds showed both NIFTY and BANK NIFTY **LIVE** throughout. Accepted ticks increased from **218 to 4,608**, with **zero** older-timestamp rejections and no collector errors. This is real Kite data, not fixture replay. Evidence: `live-observation.json`.

The stream remained live in the user's browser during inspection. The first browser acceptance run then exposed the separate radius validation issue; that issue was fixed and tested before the final deployment. Final-deployment evidence is recorded separately in `final-live-observation.json` and `live-browser-tests.txt`.

## Screenshots

![Live Settings](live-settings.png)

![Live option chain](live-chain.png)

See the final live browser log for the result of screen verification. Automated tests cannot guarantee future broker/network availability; disconnected, delayed and stale states remain explicit.


## Final live acceptance (2026-11-23, approximately 15:10 IST)

Real authenticated browser acceptance passed: both index timestamps advance, both tiles are LIVE, and the option chain is populated. Screenshots live-settings.png and live-chain.png now show the actual final running application. Redacted final-runtime-status.json confirms the authenticated stream and tick counters. The earlier final-live-observation.json recorded a login wait timeout, not a feed failure; it is superseded for current state by this successful browser/runtime check. Subsequent application milestones visible in the UI were not implemented by this feed-repair task.
