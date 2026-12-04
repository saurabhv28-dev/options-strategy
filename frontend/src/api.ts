// Shared API helpers, types and formatters for the Options Desk UI.
import React from 'react';
import { useQuery, type QueryClient } from '@tanstack/react-query';

export async function get<T>(path: string): Promise<T> {
  const r = await fetch('/api/v1/' + path);
  if (!r.ok) { const e = await r.json().catch(() => ({})); throw new Error(explain(e.error?.code || e.error?.message || e.detail || 'Request failed (' + r.status + ')')); }
  return r.json();
}

export async function act<T>(path: string, method: string, body?: unknown): Promise<T> {
  const r = await fetch('/api/v1/' + path, { method, headers: { 'X-Research-Action': '1', 'Content-Type': 'application/json' }, body: body ? JSON.stringify(body) : undefined });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(r.status === 401 ? 'Log in with Kite first.' : r.status === 403 ? 'Action refused: open the app from localhost.' : explain(data.error?.code || data.error?.message || String(r.status)));
  return data;
}

const ERR: Record<string, string> = {
  DLC_UNPAIRED_SHORT: 'This change would leave one unhedged short leg. Exit the entire Dynamic Cutter position instead.',
  DLC_EXIT_PENDING: 'Dynamic Cutter is still closing this position. Check the remaining legs.',
  DLC_BROKER_ORDER_UNRESOLVED: 'Check the outstanding Kite order before retrying this exit.',
  QUOTE_NOT_LIVE: 'A contract quote is not live; nothing was filled.', SPOT_NOT_LIVE: 'The index quote is not live.', MARKET_CLOSED: 'Market is closed.',
  LIVE_FEED_NOT_CONNECTED: 'Kite live feed is not connected.', MAX_OPEN_RUNS_REACHED: 'Maximum open positions reached.', DAILY_LOSS_LIMIT_REACHED: 'Daily loss limit reached.',
  STRIKE_NOT_LISTED: 'That strike is not listed.', RUN_CLOSED: 'This position is already closed.', LEG_NOT_OPEN: 'That leg is already closed.',
  AUTO_ONLY_FOR_DYNAMIC_LEG_CUTTING: 'Auto adjustments are only for Dynamic Leg Cutting.', ACTION_NOT_PENDING: 'That action is no longer pending.',
  EXECUTION_STORAGE_UNAVAILABLE: 'Execution storage unavailable.', CONFIRMATION_REQUIRED: 'Type the confirmation word to continue.',
  LIVE_CHECKS_FAILED: 'Real mode checks did not pass.', INSUFFICIENT_MARGIN: 'Not enough margin: Kite needs more than the funds available.',
  LIVE_ORDERS_DISABLED_ON_SERVER: 'Real orders are switched off on the server (KITE_LIVE_ORDERS_ENABLED).', KITE_NOT_AUTHENTICATED: 'Log in with Kite first.',
  STATIC_IP_MISMATCH: 'This server\'s IP is not the one registered with Zerodha; Kite would reject the orders.', STATIC_IP_NOT_CONFIGURED: 'Static IP not configured (KITE_STATIC_IP).',
  STATIC_IP_UNVERIFIED: 'Could not verify the server\'s public IP.', STATIC_IP_INVALID_CONFIG: 'KITE_STATIC_IP is not a valid IP address.',
  LIVE_ENTRY_NOT_FILLED: 'Kite did not fill the entry; no position was opened.', LIVE_NOT_FILLED: 'Kite did not fill any of the orders; nothing changed.',
  LIVE_FULL_AUTO_DISABLED: 'Full auto is off for real money. Use Auto with confirmation.', KITE_SESSION_EXPIRED: 'Kite session expired; log in again.',
  PAPER_RUNS_OPEN: 'Close every open paper position before resetting the paper account.', RATE_LIMITED: 'Kite rate limit hit; try again in a moment.',
  ENTRY_CUTOFF: 'No new positions after 2:45 PM. Intraday square-off starts at 3:15 PM.', RISK_CUTOFF: 'Nothing that adds risk after 2:45 PM. Closing legs is still allowed.',
  CONDOR_STRIKES_INCOMPLETE: 'Pick all four condor strikes.', CONDOR_CALL_WING_NOT_ABOVE_SHORT: 'The bought call must be above the sold call.',
  CONDOR_PUT_WING_NOT_BELOW_SHORT: 'The bought put must be below the sold put.', CONDOR_SHORT_CALL_BELOW_SHORT_PUT: 'The sold call must be at or above the sold put.',
  // double diagonal
  PBS_MANUAL_ONLY: 'Progressive Boundary Straddle runs in Manual mode only — no auto adjustments.',
  PAPER_ONLY_STRATEGY: 'The double diagonal runs in Paper only until its risk and margin figures are validated.', MAX_LOSS_REQUIRED: 'Set a max loss for the whole monthly cycle.',
  OVERNIGHT_RISK_ABOVE_LIMIT: 'An overnight gap would lose more than your overnight limit. Move the shorts further out or raise the limit.',
  CALL_HEDGE_BELOW_SHORT_CALL: 'The bought call must be at or above the sold call.', PUT_HEDGE_ABOVE_SHORT_PUT: 'The bought put must be at or below the sold put.',
  SHORT_CALL_BELOW_SHORT_PUT: 'The sold call must be at or above the sold put.', CALL_SHORTS_EXCEED_HEDGE: 'More sold calls than hedge calls: that would be a naked short.',
  PUT_SHORTS_EXCEED_HEDGE: 'More sold puts than hedge puts: that would be a naked short.', WEEKLY_AFTER_HEDGE_EXPIRY: 'The weekly must expire before (or with) the hedges.',
  WEEKLY_EXPIRES_TODAY: 'That weekly expires today; pick the next one.', EXPIRY_NOT_LISTED: 'That expiry is not listed.',
  LOTS_OUT_OF_RANGE: 'Lots must be between 1 and 50.', DIAGONAL_STRIKES_INCOMPLETE: 'Pick all four strikes.', HEDGE_GAP_SHORT: 'The hedges expire only a few trading days after the weekly.',
  SAME_EXPIRY_IS_A_CONDOR: 'Both expiries are the same: this is an iron condor, not a diagonal.', WEEKLY_ONE_DAY_LEFT: 'The weekly has one trading day left: high gamma.',
  HEDGE_NOT_MONTHLY: 'The hedge expiry is not a monthly.', SHORT_CALL_IN_THE_MONEY: 'The sold call is in the money.', SHORT_PUT_IN_THE_MONEY: 'The sold put is in the money.',
  REENTRY_NOT_ALLOWED: 'Re-entry is not allowed right now.', WEEKLY_SHORT_ALREADY_OPEN: 'A weekly short on that side is still open.', SHORT_OUTSIDE_HEDGE: 'That short would sit outside the hedge.',
  SHORTS_EXCEED_HEDGE: 'More short lots than hedge lots on that side.', QUOTES_INCOMPLETE: 'Some quotes are not live yet.', SPOT_OR_CHAIN_UNAVAILABLE: 'Index or option chain not available.',
};
export const explain = (code: string) => ERR[code] || String(code).replace(/_/g, ' ').toLowerCase().replace(/^./, c => c.toUpperCase());

// ------------------------------------------------------------ formatters
export const num = (n: number | null | undefined, d = 2) => n == null ? '—' : n.toLocaleString('en-IN', { minimumFractionDigits: d, maximumFractionDigits: d });
export const rs = (n: number | null | undefined, sign = false) => n == null ? '—' : (sign && n > 0 ? '+' : n < 0 ? '−' : '') + '₹' + Math.abs(n).toLocaleString('en-IN', { maximumFractionDigits: 0 });
export const rs2 = (n: number | null | undefined) => n == null ? '—' : (n < 0 ? '−' : '') + '₹' + Math.abs(n).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
export const pts = (n: number | null | undefined, d = 2) => n == null ? '—' : (n > 0 ? '+' : n < 0 ? '−' : '') + num(Math.abs(n), d);
export const tone = (n: number | null | undefined) => n == null ? '' : n > 0 ? 'up' : n < 0 ? 'dn' : '';
export const words = (s: string | null | undefined) => !s ? '—' : s.replace(/_/g, ' ').toLowerCase().replace(/^./, c => c.toUpperCase());
export const ist = (v: string | null | undefined, sec = false) => v ? new Date(v).toLocaleTimeString('en-IN', { timeZone: 'Asia/Kolkata', hour12: false, hour: '2-digit', minute: '2-digit', ...(sec ? { second: '2-digit' } : {}) }) : '—';
export const istDate = (v: string | null | undefined) => v ? new Date(v).toLocaleDateString('en-IN', { timeZone: 'Asia/Kolkata', day: '2-digit', month: 'short' }) : '—';
export const shortExpiry = (e: string | null | undefined) => e ? new Date(e + 'T00:00:00Z').toLocaleDateString('en-IN', { timeZone: 'UTC', day: '2-digit', month: 'short' }) : '—';
export const inclusiveDte = (dte: number | null | undefined, session?: string) =>
  dte == null || session === 'CALENDAR_UNVERIFIED' ? 'DTE unavailable' : `${dte + 1} DTE`;
export const ordinal = (n: number | null | undefined) => { if (n == null) return '—'; const r = Math.round(n); const s = r % 100 >= 11 && r % 100 <= 13 ? 'th' : ['th', 'st', 'nd', 'rd'][r % 10] || 'th'; return r + s; };
export const STRATEGY_NAMES: Record<string, string> = { PLAIN_STRADDLE: 'Plain straddle', IRON_CONDOR: 'Iron condor', DYNAMIC_LEG_CUTTING: 'Dynamic leg cutting', PROGRESSIVE_BOUNDARY_STRADDLE: 'Progressive boundary straddle', DOUBLE_DIAGONAL: 'Double diagonal' };
export const stratName = (k: string) => STRATEGY_NAMES[k] || words(k);
/** "25650 CE" from the leg's own strike and type; the raw Kite symbol only when those are missing. */
export const contract = (sym: string | null | undefined, strike?: number | null, kind?: string | null) =>
  strike != null && kind ? `${Number(strike)} ${kind}` : sym || '—';

// ------------------------------------------------------------ types
export type Factor = { key: string; label: string; weight: number; score: number | null; note: string; status: string };
export type ChargeSet = { brokerage: number; stt: number; exchange: number; sebi: number; stamp: number; gst: number; total: number; turnover: number };
export type Charges = { entry: ChargeSet | null; exit_estimate: ChargeSet | null; round_trip_rupees: number | null };
export type PreviewLeg = { action: string; option_type: string; strike: number; tradingsymbol: string | null; price: number | null; indicative_price: number | null; price_basis: string | null; quote_status: string; quantity?: number; est_cash_rupees?: number | null; limit?: number | null };
export type Afford = { status: string; message?: string; book?: string; margin?: { status: string; required_rupees: number; initial_rupees: number; hedge_benefit_rupees: number; message?: string }; funds?: { status: string; available_rupees?: number };
  required_with_buffer_rupees?: number; available_rupees?: number; shortfall_rupees?: number; sufficient?: boolean; buffer_pct?: number };
export type Preview = { status: string; legs: PreviewLeg[]; margin?: Afford; charges?: Charges; atm?: number; quantity?: number; lots?: number; lot_size?: number; credit_points?: number; credit_rupees?: number; max_loss_rupees?: number | null; max_loss_basis?: string; breakevens?: number[]; strikes?: number[]; max_loss_side_rupees?: { CE: number; PE: number } };
export type Stats = { closed: number; wins: number; realized_rupees: number; gross_rupees?: number; charges_rupees?: number; win_rate_pct: number | null; avg_adjustments: number | null };
export type Strategy = { key: string; name: string; description: string; structure: string; risk: string; adjustable: boolean; score: number | null; label: string | null; status: string; factors: Factor[]; missing: string[]; note: string; preview: Preview; stats?: Stats };
export type Indicator = { key: string; label: string; value: number | null; signal: string | null; tone: string | null; detail: string | null; status: string };
export type Panel = { status: string; reason?: string; items: Indicator[]; computed_at?: string; candle_source?: string | null; candles?: number; errors?: string[] };
export type Regime = { direction: string; conviction: string | null; volatility_level: string; volatility_trend: string } | null;
export type Day = { book: string; realized_rupees: number; unrealized_rupees: number; total_rupees: number; gross_rupees: number; charges_rupees: number; daily_loss_limit: number; limit_used_pct: number | null; breached: boolean; complete: boolean };
export type PaperAccount = { status: string; id: string; started_at: string | null; capital_rupees: number; realized_net_rupees: number; realized_gross_rupees: number; charges_rupees: number;
  unrealized_net_rupees: number; equity_rupees: number; margin_blocked_rupees: number; available_rupees: number; open_runs: number; closed_runs: number; margin_model: string };
export type Limits = { daily_loss_limit: number; max_open_runs: number; margin_buffer_pct: number };
export type ThetaStall = { verdict: string; count: number; total: number } | null;
export type Overview = {
  index: string; server_time: string; session_type?: string; is_market_open: boolean; expiry: string | null; trading_dte: number | null; lots: number; defaults: { short_offset: number; wing_width: number };
  market: { spot: number | null; spot_status: string; spot_change_pct: number | null; vix: { value: number | null; change_pct: number | null; data_status: string }; premium: { window: string; percentile_rank: number; current_pct: number } | null;
    regime: { intraday: Regime; next_session: Regime }; active_patterns: { pattern: string; urgency: string }[] };
  expiries: { expiry: string; trading_dte: number | null; expiry_family: string | null; roles: string[] }[];
  strategies: Strategy[]; indicators: Panel; theta_stall: ThetaStall;
  execution: { mode: string; live_orders: string; can_execute: boolean; blockers: string[]; day: Day | null; paper_account: PaperAccount | null; limits: Limits };
};
export type Leg = { id: string; tradingsymbol: string; strike: number; option_type: string; side: string; lots: number; quantity: number; lot_size: number; entry_price: number; entry_basis: string; entry_at: string; exit_price: number | null; exit_at: string | null;
  status: string; opened_by: string; ltp: number | null; quote_status: string; pnl_points: number | null; pnl_rupees: number | null; pnl_pct_of_premium: number | null; entry_charges: number | null; exit_charges: number | null; premium_delta?: number | null };
export type Item = { close_leg_id?: string; action: string; option_type: string; strike: number; lots: number; tradingsymbol?: string | null; est_price?: number | null; price_basis?: string | null; quantity?: number | null; est_cash_rupees?: number | null; quote_status?: string };
export type Suggestion = { source: string; kind: string; urgency: string | null; confidence?: number; title: string; reason: string; risk: string; items: Item[]; net_cash_rupees: number | null };
export type Event = { id: string; at: string; kind: string; status: string | null; message?: string; pattern?: string; items?: Item[]; title?: string; est_net_cash_rupees?: number | null; source?: string; code?: string;
  confirm_loss?: boolean; reason?: string; net_rupees?: number | null; rule?: string };
export type ScoreItem = { key: string; label: string; points: number };
export type LegState = { state: 'HELD' | 'OUT' | 'CLOSED'; strike: number; lots: number; entry: number; threat: number | null; threat_items: ScoreItem[] | null; reads: number;
  reversal: number | null; reversal_items: ScoreItem[] | null; closes: number; reentries: number; cut_reason: string | null; cut_price: number | null; ltp: number | null; reentry_blocked: string | null };
export type ExitView = { score: number | null; score_raw: number | null; items: ScoreItem[]; target: number | null; target_share: number | null; giveback: number | null; achievable: number | null;
  achievable_basis: string | null; peak: number | null; floor: number | null; half_done: boolean; legs: Record<string, LegState>; leg_stop_pct: number | null; stop_loss_rupees?: number | null;
  leg_advisory?: { as_of: string | null; cut_score: number; cut_checks: number; reentry_score: number; reentry_checks: number;
    flattening: boolean; min_profit: number; charge_multiple: number } | null; times: { no_risk_after: string; square_off: string; flat_by: string } };
export type Confirmation = Event & { run_id: string; strategy: string; index_symbol: string; expiry: string; mode: string; live_net_rupees: number | null; legs: { tradingsymbol: string; side: string; quantity: number; ltp: number | null }[] };
export type Totals = { pnl_rupees: number | null; partial_pnl_rupees: number; complete: boolean; entry_credit_rupees: number; pnl_pct_of_credit: number | null; open_legs: number; closed_legs: number; adjustments: number;
  charges_paid_rupees: number; est_exit_charges_rupees: number; net_pnl_rupees: number | null; partial_net_pnl_rupees: number; premium_change_pts?: number | null; nifty_change_pts?: number | null };
export type Run = { id: string; strategy: string; index_symbol: string; expiry: string; mode: string; status: string; config: Record<string, any>; opened_at: string; closed_at: string | null; realized_pnl: number | null; charges_rupees: number; net_pnl: number | null;
  legs: Leg[]; spot: number | null; totals: Totals };
export type BrokerRow = { id: string; broker_order_id: string | null; tradingsymbol: string; side: string; quantity: number; limit_price: number; status: string; filled_quantity: number; average_price: number | null; message: string | null; placed_at: string; purpose: string };
export type PbsView = { entry_spot: number; combined_premium: number; lower: number; upper: number; distance: number; stage: string; milestones_hit: string[];
  to_lower: number; to_upper: number; net_pnl_points: number; profit_pct: number | null; next_milestone: { label: string; profit_needed: number; pct: number } | null; breach: string | null };
export type RunDetail = Run & { broker_activity: BrokerRow[]; analysis: { status: string; patterns: { pattern: string; urgency: string; confidence: number }[]; marks?: number }; suggestions: Suggestion[]; events: Event[]; adjustable: boolean; auto_supported: boolean; adjust_modes: string[]; exit?: ExitView; pbs?: PbsView | null };
export type Summary = { status: string; mode: string; book: string; day: Day; stats: Record<string, Stats>; open_runs: number; max_open_runs: number; blockers: string[]; paper_account: PaperAccount | null; limits: Limits };
export type Check = { key: string; label: string; ok: boolean; detail: string | null; paper?: boolean; real?: boolean };
export type Funds = { status: string; message?: string; available_rupees?: number; cash_rupees?: number; live_balance_rupees?: number; used_rupees?: number; collateral_rupees?: number };
export type Settings = { mode: 'PAPER' | 'LIVE' | 'REPLAY'; since: string | null; confirm_text: string; can_switch_to_live: boolean; checks: Check[]; funds: Funds;
  static_ip: { status: string; current_ip: string | null; registered: string[] }; broker: { enabled: boolean; full_auto_allowed: boolean; product: string; limit_buffer_pct: number; margin_buffer_pct: number; fill_timeout_seconds: number };
  open_live_runs: number; notes: string[]; history: { at: string; mode: string }[]; limits: Limits; paper_account: PaperAccount;
  charges: { checked: string; items: { key: string; label: string; value: string }[] } };
export type DeskStatus = { server_time: string; indices: Record<string, { spot: number | null; change_pct: number | null; data_status: string }>; vix: { value: number | null; change_pct: number | null; data_status: string };
  kite: { configured: boolean; authenticated: boolean; stream_status: string; error_code: string | null }; market: { open: boolean; session_type: string }; mode: 'PAPER' | 'LIVE' | 'REPLAY';
  funds: { book: string; label: string; status: string; available_rupees: number | null; equity_rupees?: number | null }; open_live_runs: number; square_off_pending?: number;
  replay?: { active: boolean; feed_id?: string; status?: string; spot?: number | null } | null };
export type SessionChecks = { server_time: string; checks: Check[]; authenticated: boolean; mode: string; paper_ready: boolean; real_ready: boolean; paper_account: PaperAccount | null; funds: Funds; confirm_text: string; note: string };

// ------------------------------------------------------------ shared queries
export const useDesk = () => useQuery({ queryKey: ['desk'], queryFn: () => get<DeskStatus>('desk/status'), refetchInterval: 5000 });
export const useSettings = () => useQuery({ queryKey: ['exec-settings'], queryFn: () => get<Settings>('execution/settings'), refetchInterval: 30000 });
export const KEYS_AFTER_TRADE = ['desk', 'lab', 'exec-summary', 'runs', 'run', 'journal', 'exec-settings', 'paper-account'];
export const invalidateAll = (client: QueryClient) => Promise.all(KEYS_AFTER_TRADE.map(k => client.invalidateQueries({ queryKey: [k] })));
export const ThemeContext = React.createContext<readonly [string, (t: string) => void]>(['dark', () => undefined]);
export const ReplayContext = React.createContext<{ active: boolean; setActive: (v: boolean) => void }>({ active: false, setActive: () => {} });
export const useReplay = () => React.useContext(ReplayContext);
