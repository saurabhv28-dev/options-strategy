# Paper and Real execution (M6.1)

The Strategy Lab and Execution & P&L pages have a **Paper / Real** switch at the top. Paper is the default, and the API
always comes back in Paper after a restart.

## Turning Real on

1. In `backend/env` set `KITE_LIVE_ORDERS_ENABLED=true` and `KITE_STATIC_IP=<your public IP>` (optional `KITE_STATIC_IP_BACKUP`).
2. Register the same IP on **developers.kite.trade → Profile → IP Whitelist** (SEBI retail-algo rule: orders from any other IP are rejected).
   A home broadband IP usually changes; ask your ISP for a static IP or run the app on a machine/VPS that has one.
3. Rebuild: `docker compose -p options-intelligence up -d --build api ui` (migration `0006_live_execution` runs at startup), then log in to Kite again.
4. On the dashboard press **Real**. The panel shows four checks: server switch, Kite login, static IP match, funds. Type `REAL` and press **Switch to Real**.

## What happens on a real entry or adjustment

| Step | Detail |
|---|---|
| Blockers | Market open, live feed, max open runs, daily loss limit, server switch, Kite login, static IP match |
| Margin | Kite basket margin (`final.total`, existing positions counted for hedge benefit) × (1 + `EXEC_LIVE_MARGIN_BUFFER_PCT`) must not exceed `net` funds from `margins('equity')`. Exits are never blocked by margin. |
| Orders | LIMIT, variety regular, product `EXEC_LIVE_PRODUCT` (NRML), priced `EXEC_LIVE_LIMIT_BUFFER_PCT` through the touch (at least two ticks). BUY legs first. Sliced at the freeze quantity, paced under 10 orders/second. Tag `M6` + run id. |
| Fills | Order history is polled; after `EXEC_LIVE_FILL_TIMEOUT_SECONDS` the unfilled remainder is cancelled. Legs record Kite's average price (basis `KITE`). |
| Partial | Entry stops at the first leg that does not fully fill; what filled is kept and an alert is raised. On exits every leg is tried; a partly filled exit splits the leg. Nothing is silently unwound. |
| Audit | Every broker order: table `broker_orders`; every Paper/Real switch: `execution_mode_log`. |

A run keeps the mode it was opened in: closing or adjusting a Real run sends real orders even after switching back to Paper.
Full auto adjustments are off for Real unless `EXEC_LIVE_FULL_AUTO=true`; Auto with confirmation works. A max-loss stop in
Auto modes places real exit orders.

The **Zerodha positions** panel compares Kite's NFO net quantities with what the app's open Real legs expect.

## Endpoints

`GET/PUT /api/v1/execution/settings`, `GET /api/v1/execution/broker/positions`, `GET /api/v1/execution/broker/activity`.
Overview previews carry `margin` (required, available, shortfall) whenever Kite is logged in.
