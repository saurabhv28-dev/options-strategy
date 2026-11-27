# Backtest data (M7)

## Live feed: `feed_bars` + `feed_instruments`

Every accepted Kite tick is folded into a 1-minute bar per instrument and written once the minute closes (5 s grace).

| Column | Meaning |
|---|---|
| `minute` | Bar start, UTC (exchange timestamp when Kite sends one) |
| `open/high/low/close` | LTP during the minute |
| `bid`, `ask` | Best bid / ask at the last tick of the minute (use these to model fills) |
| `volume`, `volume_delta` | Cumulative day volume at the close; volume traded inside the minute |
| `oi`, `ticks`, `last_exchange_ts` | Open interest, ticks seen, last exchange time |

Coverage: NIFTY 50 and NIFTY BANK spot, India VIX, and options on the nearest `FEED_EXPIRIES` (2) expiries at ATM ± `FEED_STRIKE_RADIUS` (15) strikes,
plus every contract the app subscribes for positions or previews. A strike that enters the window stays recorded for the rest of the session.
`feed_instruments` keeps each session's contract list (symbol, expiry, strike, lot size, tick size) so expired options stay resolvable.
The index futures are not streamed (they are only used for VWAP history).

Size: about 250 instruments × 375 minutes ≈ 95,000 rows per session, roughly 5–6 GB a year in PostgreSQL with indexes. Nothing is deleted automatically.

## Executions

Already stored since M6 and M6.1: `strategy_runs` (mode PAPER/LIVE, config, fit score at entry), `strategy_legs` (every fill with price basis),
`strategy_events` (entries, adjustments, alerts, pending actions), `strategy_marks` (per-minute P&L and straddle of each run),
`broker_orders` (every Kite order) and `execution_mode_log` (Paper/Real switches).

## API

- `GET /api/v1/feed/status`, `GET /api/v1/feed/sessions`
- `GET /api/v1/feed/bars?session=YYYY-MM-DD&index=NIFTY[&expiry&option_type&strike]&format=csv|json`
- `GET /api/v1/execution/export?start=YYYY-MM-DD&end=YYYY-MM-DD` (runs with legs, events, marks and Kite orders)

The Data Health page shows the recorder and has download buttons.
