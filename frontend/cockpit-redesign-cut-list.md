# Straddle Cockpit Redesign — Cut List & Design Rationale

## What was cut and why

### Tabs reduced (8 → 4: Cockpit + Review + Journal + Settings)

| Old tab | Verdict | Reason |
|---|---|---|
| **Trade** | Cut → merged into Cockpit | Strategy fit scores, strike scanning, and ticket now live inside the cockpit's strategy selector + Build overlay. No separate page needed. |
| **Diagonal** | Merged into Cockpit | Double Diagonal is one of the 5 strategies. Its cycle/roll management appears as strategy-specific panels when that strategy is selected, inside the same cockpit. |
| **Positions** | Merged into Cockpit | The active position section IS the cockpit's center — always above the fold. No tab switch to see your legs. |
| **Markets** | Cut | NIFTY, BANKNIFTY, VIX are in the top bar. That's all you need mid-trade. Full market screens are a distraction during execution. |
| **Journal** | **Kept as-is** | Paper/Real journal with closed positions, by-strategy breakdown, feed recorder. Needed for tracking performance across runs. |
| **Review** | **Kept** (renamed "Review / History") | Log of all previous runs with filters, summary stats, per-run detail, and replay-this-session shortcut. |
| **Settings** | **Kept as-is** | Paper account, charges, real orders (Kite), risk limits, data & system health, display theme. Needed for configuration. |

### Research cards removed (6 → 3)

| Card | Verdict | Reason |
|---|---|---|
| **ATM premium vs history (hero)** | Kept | The single most important pre-trade signal: is premium rich enough to sell? |
| **Realized movement corridor** | Kept | Tells you if the market is moving more than implied — directly affects straddle profitability. |
| **Combined premium pressure (2-min)** | Kept | Real-time decay health — are you bleeding or collecting? |
| **Regime / direction indicators** | Cut | Straddle selling is non-directional. Showing direction biases the trader toward leg-cutting decisions that should be mechanical. |
| **Straddle pattern library** | Cut | Nice to have for research, not needed during execution. Research happens before the cockpit. |
| **5-min candle indicators** | Cut | Directional signals. Same problem as regime — introduces bias into a non-directional strategy. |

### UI elements removed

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
Everything that matters during a live trade is on one screen. The old 8-tab layout meant you'd click to Positions to check legs, then to Trade to see fit scores, then back to Cockpit for research. Each switch is a decision tax and a context reset.

### 2. Information hierarchy follows the execution flow
- **Top bar**: market state at a glance (index, VIX, feed health, mode, funds)
- **Context strip**: trade parameters (index, expiry, lots, ATM premium, day P&L)
- **Research**: collapses when position is open — you don't need it once you're in
- **Strategy selector**: always visible for new positions, but doesn't compete with active position
- **Active position**: ALWAYS above the fold — net P&L headline, leg table, exit button
- **Strategy panels + exit plan**: side-by-side below position — these are your decision surfaces

### 3. Mode-aware visual safety
- **Paper**: neutral dark theme, "PAPER" tags
- **Real**: red top-bar glow, red border on position panel, red exit button, "REAL · ZERODHA" tags — impossible to mistake for paper
- **Replay**: purple accents, embedded replay controls, "REPLAY" tags — clearly not live

### 4. Research collapses, position doesn't
Research is pre-trade context. Once you have a position open, it auto-collapses to one line showing the key numbers (DTE, percentile, corridor). The position and its panels never collapse — they're what you're acting on.

### 5. Strategy-specific panels appear contextually
- PBS selected → PBS Boundaries panel appears
- DLC selected → Leg Cutting Status panel appears
- Iron Condor → wing distances and max-loss panel appears
- Plain Straddle → simpler exit plan only
No wasted space showing DLC controls when you're running PBS.

### 6. Loss confirmation is a deliberate gate
Exiting at a loss requires a confirmation popup with: the loss amount, which legs are closing, what happens if you hold, and when the system will ask again. The max-loss stop and 3:10 PM square-off bypass this — they fire automatically.

### 7. Build overlay, not a separate page
Building a position is a modal overlay on top of the cockpit, not a page navigation. You see the legs, credit, charges, margin impact, and settings. One click to place. The cockpit underneath stays loaded — no reload, no context loss.

---

## Screens in the prototype

1. **Idle / Research** — no position open, research expanded, strategy selector visible, empty position state, 2m Δ (₹) in context strip
2. **Build Position** — modal overlay with leg table, credit, charges, margin, settings
3. **Monitor** — unified screen for Paper/Real/Replay (click mode toggle to switch). Prominent 2-min Δ (₹) strip always visible. Mode-specific: red border + Kite orders panel for Real, purple replay controls for Replay. PBS strategy shown with boundaries + exit plan.
4. **Loss Confirmation** — modal popup with 2m Δ showing deterioration rate, loss details, Hold/Confirm
5. **Review / History** — run log with filters (mode, strategy, index, period), summary stats, per-run detail with activity log, "Replay this session" shortcut
6. **Journal** — kept as-is: Paper/Real journal tabs, closed positions table, by-strategy breakdown, feed recorder for backtests
7. **Settings** — kept as-is: paper account, Zerodha charges, real orders (Kite), risk limits, data & system health, display theme
