# Straddle Cockpit Redesign — Cut List & Design Rationale

> **Review verdict.** Keep the single-screen workflow and the order ticket overlay. Give the first screen to open exposure, pending orders, and risk actions. Before live rollout, verify that a trader can identify their book, trust or qualify every price, see what actually filled, and act while a secondary service is failing. Priority labels below apply to the review comments.

## What was cut and why

### Tabs removed (8 → 1 single-screen cockpit)

> **Review · P1.** Make Cockpit the default and move Markets, Journal, Review, and Settings into a compact workspace menu. Keep broker orders and position reconciliation one click from the active position. Keep the Double Diagonal dashboard linked until the cockpit shows both expiries, hedge coverage, next roll, and overnight risk.
>
> **Implementation check.** The current header still has nine navigation items, and Double Diagonal still links out. The cockpit renders four research cards, including three named for removal, while corridor and premium pressure are absent. Agree which features move to secondary navigation and bring the screen and cut list into sync. [Navigation](../frontend/src/main.tsx#L20) · [Research cards](../frontend/src/cockpit.tsx#L117) · [Diagonal link](../frontend/src/cockpit.tsx#L208)

| Old tab | Verdict | Reason |
|---|---|---|
| **Trade** | Cut | Strategy fit scores, strike scanning, and ticket now live inside the cockpit's strategy selector + Build overlay. No separate page needed. |
| **Diagonal** | Merged | Double Diagonal is one of the 5 strategies. Its cycle/roll management appears as strategy-specific panels when that strategy is selected, inside the same cockpit. |
| **Positions** | Merged | The active position section IS the cockpit's center — always above the fold. No tab switch to see your legs. |
| **Markets** | Cut | NIFTY, BANKNIFTY, VIX are in the top bar. That's all you need mid-trade. Full market screens are a distraction during execution. |
| **Journal** | Cut | Post-trade journaling is a different workflow. Doesn't belong in an execution cockpit. Can be a separate tool entirely. |
| **Review** | Cut | Historical review is what Replay mode covers. No separate tab — replay controls are embedded in the cockpit itself. |
| **Settings** | Cut | Settings (adjustments mode, max loss, square-off time) are set at build time in the Build overlay or as inline controls on the position. No settings page. |

### Research cards removed (6 → 3)

> **Review · P2.** Keep the percentile, corridor, and two-minute premium pressure as a compact pre-trade view. Add the lookback and sample size to the percentile, the units and reference window to the corridor, and the timestamp and mark basis to premium pressure. Replace **BEST** with **Highest rule fit** and make the top scoring factors inspectable. Directional indicators belong in research. An actionable DLC cut or re-entry signal belongs with the affected leg. [Fit badge](../frontend/src/cockpit.tsx#L73) · [Score definition](../backend/strategy_routes.py#L189)

| Card | Verdict | Reason |
|---|---|---|
| **ATM premium vs history (hero)** | Kept | The single most important pre-trade signal: is premium rich enough to sell? |
| **Realized movement corridor** | Kept | Tells you if the market is moving more than implied — directly affects straddle profitability. |
| **Combined premium pressure (2-min)** | Kept | Real-time decay health — are you bleeding or collecting? |
| **Regime / direction indicators** | Cut | Straddle selling is non-directional. Showing direction biases the trader toward leg-cutting decisions that should be mechanical. |
| **Straddle pattern library** | Cut | Nice to have for research, not needed during execution. Research happens before the cockpit. |
| **5-min candle indicators** | Cut | Directional signals. Same problem as regime — introduces bias into a non-directional strategy. |

### UI elements removed

> **Review · P0.** The connection dot compresses three different states. Show market session, quote freshness, and order gateway status independently, with the last quote and broker sync times available. Pair each state with text. Keep an expandable margin detail with required margin, buffer, available funds, and when the estimate was checked. [Current connection display](../frontend/src/main.tsx#L63) · [Ticket margin](../frontend/src/cockpit.tsx#L390)

| Element | Reason |
|---|---|
| **Tab navigation bar** | Single screen, no tabs. |
| **Full index segment control** | Simplified to NIFTY/BANKNIFTY toggle in context strip. |
| **Separate Kite connection panel** | Reduced to a dot indicator in top bar. Connection is binary — it works or it doesn't. |
| **Multi-index comparison** | Not needed during execution. You're trading one index at a time. |
| **Detailed margin breakdown page** | Margin shown in Build overlay and context strip. That's enough. |
| **P&L charts as separate section** | Charts are collapsible and secondary. Leg table + strategy panels are what you act on. |

---

## What makes this design efficient during execution

### 1. Zero tab-switching

> **Review · P0.** Keep the position table and exits available through research outages or index and expiry changes. The current overview loading and error paths replace the whole cockpit. A failed open-runs query can also render **No open paper position**. Show **Positions unavailable** on an initial failure. With cached positions, show the last successful sync and clearly qualify stale values and the availability of actions. [Overview and position queries](../frontend/src/cockpit.tsx#L30) · [Position empty state](../frontend/src/cockpit.tsx#L86)
Everything that matters during a live trade is on one screen. The old 8-tab layout meant you'd click to Positions to check legs, then to Trade to see fit scores, then back to Cockpit for research. Each switch is a decision tax and a context reset.

### 2. Information hierarchy follows the execution flow

> **Review · P1.** When a position is open, put its header, net liquidation estimate, working-order count, and exit action directly under a compact session bar. Put legs in the center and strategy triggers, pending confirmations and the next timed action to the right on desktop. Put the order blotter directly beneath the table or in a persistent drawer. Collapse the five strategy tiles into **New position** during monitoring. Check that the selected position, P&L quality and exit control are visible without scrolling at 1280 × 720.
>
> **Terminal styling.** Keep the prototype's neutral background, subtle row separators, tabular figures and right-aligned quantities and prices. Keep instrument and column headers visible while scrolling. Reserve strong color for risk and actions, with labels for status. Label the current headline **Estimated net at LTP** and mark partial totals with their missing legs. With fresh book quotes, show a separate **Estimated net to close** using the ask to buy back shorts and the bid to sell longs. Show the quote timestamp and price basis in both views. [Page order](../frontend/src/cockpit.tsx#L54) · [P&L headline](../frontend/src/cockpit.tsx#L217) · [Current valuation](../backend/execution_service.py#L464)
- **Top bar**: market state at a glance (index, VIX, feed health, mode, funds)
- **Context strip**: trade parameters (index, expiry, lots, ATM premium, day P&L)
- **Research**: collapses when position is open — you don't need it once you're in
- **Strategy selector**: always visible for new positions, but doesn't compete with active position
- **Active position**: ALWAYS above the fold — net P&L headline, leg table, exit button
- **Strategy panels + exit plan**: side-by-side below position — these are your decision surfaces

### 3. Mode-aware visual safety

> **Review · P0.** Use explicit **PAPER**, **LIVE · ZERODHA**, and **REPLAY** labels in the session bar, ticket, action confirmation, and position. Give Replay a simulated clock and feed name. Drive labels, displayed balances, and allowed actions from the same effective context. The app currently tracks replay selection separately from the backend book; the build ticket only chooses between Real and Paper. Keep a persistent route to manage any live exposure when viewing Paper or Replay. [Mode switch and live exposure entry point](../frontend/src/main.tsx#L32) · [Ticket mode](../frontend/src/cockpit.tsx#L332)
- **Paper**: neutral dark theme, "PAPER" tags
- **Real**: red top-bar glow, red border on position panel, red exit button, "REAL · ZERODHA" tags — impossible to mistake for paper
- **Replay**: purple accents, embedded replay controls, "REPLAY" tags — clearly not live

### 4. Research collapses, position doesn't

> **Review · P1.** Preserve the compact research strip with DTE, percentile and corridor as specified. Keep alert conditions visible for open positions. Research collapse should change screen density while position risk and working orders remain visible. The current collapsed header only shows DTE. [Collapsed research header](../frontend/src/cockpit.tsx#L117)
Research is pre-trade context. Once you have a position open, it auto-collapses to one line showing the key numbers (DTE, percentile, corridor). The position and its panels never collapse — they're what you're acting on.

### 5. Strategy-specific panels appear contextually

> **Review · P1.** Each panel should answer what would trigger the next action, how far away it is, and who acts. Show PBS distance to both boundaries, DLC state and next allowed re-entry by leg, condor distances to short strikes and wings plus payoff bounds, and diagonal weekly/monthly expiry and next roll. Replace the generic **Position health** panel with risk status and the next trigger. Profit and loss already have a prominent position on the screen. [Strategy and health panels](../frontend/src/cockpit.tsx#L251)
- PBS selected → PBS Boundaries panel appears
- DLC selected → Leg Cutting Status panel appears
- Iron Condor → wing distances and max-loss panel appears
- Plain Straddle → simpler exit plan only
No wasted space showing DLC controls when you're running PBS.

### 6. Loss confirmation is a deliberate gate

> **Review · P0.** Define three paths explicitly. Manual Live close should open a compact review with legs, quantities and expected close cost. A soft automated loss exit should show the reason, the latest estimate, and the next check after Hold. Hard exits should show progress as **Triggered**, **Working**, **Partially filled**, and **Flat**, with a prominent escalation for remaining exposure. The manual exit button currently submits directly. The cockpit quotes a 15:10 start and 15:15 flat target, while the intraday supervisor starts at 15:15 and escalates at 15:20. Draw the schedule from the active run and surface intraday and overnight treatment separately. [Manual exit](../frontend/src/cockpit.tsx#L217) · [Loss prompt](../frontend/src/exits.tsx#L27) · [Intraday timings](../backend/exit_engine.py#L16) · [Diagonal policy](../backend/diagonal_supervisor.py#L1)
Exiting at a loss requires a confirmation popup with: the loss amount, which legs are closing, what happens if you hold, and when the system will ask again. The max-loss stop and 3:10 PM square-off bypass this — they fire automatically.

### 7. Build overlay, not a separate page

> **Review · P0.** The live confirmation should refer to the exact ticket the trader reviewed. Invalidate it when a strike, size, book, risk setting or approved price changes. For a custom condor, require a successful preview for the selected strikes. The current fallback can show the default legs after a custom preview fails, and confirmation can remain armed through edits. Show leg bid/ask, intended limit or pricing rule, credit or debit after fees, margin with buffer, and a distinct configured stop versus structural payoff risk. Keep submission progress visible if the ticket closes. Use an accessible dialog with an explicit title, focus management and a safe initial focus. [Confirmation logic](../frontend/src/cockpit.tsx#L343) · [Submit gating](../frontend/src/cockpit.tsx#L413) · [W3C modal dialog pattern](https://www.w3.org/WAI/ARIA/apg/patterns/dialog-modal/)
Building a position is a modal overlay on top of the cockpit, not a page navigation. You see the legs, credit, charges, margin impact, and settings. One click to place. The cockpit underneath stays loaded — no reload, no context loss.

---

## Screens in the prototype

> **Review · P0.** Add exception screens for acknowledged but unfilled orders, partial entry or exit, rejection, unknown broker state, stale quotes, positions unavailable, and app/broker quantity mismatch. Show filled and remaining quantities per leg, latest broker timestamp, order IDs, and residual exposure. The existing Kite Orders view already has some of this data. The visible Kite Positions tab has no content handler, and submission currently closes the ticket without displaying the returned run. A successful request should lead to a visible order or reconciliation state. Mark a position **Flat** after the broker confirms zero exposure. [Current blotter and tab](../frontend/src/cockpit.tsx#L272) · [Build submission](../frontend/src/cockpit.tsx#L356) · [Kite order lifecycle](https://kite.trade/docs/connect/v3/orders/) · [Kite partial-fill updates](https://www.kite.trade/docs/connect/v3/postbacks/)

1. **Idle / Research** — no position open, research expanded, strategy selector visible, empty position state
2. **Build Position** — modal overlay with leg table, credit, charges, margin, settings
3. **Monitor (Paper)** — PBS strategy, collapsed research, leg table + PBS boundaries + exit plan
4. **Monitor (Live)** — DLC strategy, red border, Kite orders, leg cutting status
5. **Replay Mode** — purple theme, embedded replay controls, Iron Condor position
6. **Loss Confirmation** — modal popup for closing at a loss on a real position

## Prototype design comments

I reviewed the [six-screen Straddle Cockpit HTML prototype](../frontend/straddle-cockpit-prototype.html) alongside the cut list and the React cockpit.

- **Idle and Monitor.** Preserve the prototype's compact research summary and its single **New position** control above the position. Port those details to React. Give the selected position and any working orders priority over research on a narrow screen.
- **Build.** Put execution settings and basket economics under distinct labels. For example, use **Payoff risk** for the position structure and **Stop trigger** for the configured ₹5,000 rule. The prototype presents both as variants of “Max loss.” Clarify whether each price is indicative or a proposed limit.
- **Order details and leg history.** Put working orders and remaining exposure closer to the position. Show what the view looks like when a basket has only partly filled or a close order is rejected. In the legs table, put entry, cut and re-entry details on a distinct secondary line. They currently run into the instrument name in the desktop prototype.
- **Loss confirmation.** Show the order the confirmation sends. For a short leg, write **BUY TO CLOSE** and include the applicable price basis. The prototype currently labels the original side as **SELL** next to **Confirm close at Kite**. [Loss confirmation screen](../frontend/straddle-cockpit-prototype.html#L764)

### One Monitor for Paper, Live, and Replay

> **Review · P1.** Use one Monitor screen with the same position header, leg columns, risk layout and exit location across modes. In the demo, make Paper, Live and Replay states of Monitor driven by its mode selector. Use the effective book for labels, records and actions. Paper shows simulated fills, Live adds Kite order status and reconciliation, and Replay adds playback controls, feed name and simulated time. Strategy controls follow the selected run. For example, PBS boundaries should appear for a PBS run in either supported book. The React cockpit already has a shared run view to build on. [Shared run view](../frontend/src/cockpit.tsx#L171)

### Two-minute change in the leg table

> **Review · P1.** Put **2m Δ (₹)** immediately after **LTP / exit** and show the combined change in the footer. This shows which leg drove the recent move while keeping P&L since entry in its own columns. Use the position perspective and explain it in the column help. A falling premium improves a short leg's mark and worsens a long leg's mark. Show **—** for a closed leg or when a new leg, a stale quote or missing history makes the comparison unavailable. Label any aggregate based on only some open legs **Partial**. Keep the column visible on narrow layouts.
>
> **Data check.** The existing Positions table already renders the side- and quantity-adjusted `premium_delta`. Its source uses the first and last samples in a window of up to 120 seconds, suppresses the result if the underlying moved less than 0.5 points, and leaves the Replay values empty. For Monitor, compute premium change independently of underlying movement, require a usable lookback, and derive Replay values on the replay clock when the feed provides adequate leg history. A flat underlying can still have changing option premiums. [Existing column](../frontend/src/positions.tsx#L108) · [Sampling logic](../backend/exit_supervisor.py#L253) · [Replay data](../backend/replay_service.py#L384)

## Browser checks on the HTML prototype

All six demo screens rendered at 1440 × 900, 1280 × 720 and 390 × 844. The active position header and exit button fit in the desktop viewport on the three monitor screens. At 390 × 844 the Live exit was visible, while Paper and Replay exits required scrolling with the demo screen switcher present. The phone view puts the leg table near or below the fold, so compacting session and entry controls still matters. Prototype actions were assessed as screen mockups.

## Browser checks on the React implementation

I used mocked positions, research and broker responses. The browser blocked order submissions during the check.

| Viewport | Active position | Exit button | Orders and activity |
|---|---|---|---|
| 1440 × 900 | Visible in full | Visible | Below the fold |
| 1280 × 720 | Extends 99 px below the fold | Visible | Below the fold |
| 768 × 700 | Extends 255 px below the fold | Visible | Below the fold |
| 390 × 844 | Starts 96 px below the fold | Below the fold | Below the fold |

- A simulated overview outage hid the active position. A simulated open-runs outage showed **No open paper position**.
- Opening the Build ticket left keyboard focus on the button behind the overlay.
- The frontend TypeScript check passed. The broker order lifecycle and timing behavior were reviewed in source and documentation. Live fills were outside the browser check.
