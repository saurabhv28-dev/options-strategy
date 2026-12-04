import React from 'react';
import './pbs-entry.css';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { act, contract, explain, get, inclusiveDte, invalidateAll, ist, num, pts, shortExpiry, type Overview, type Run } from './api';

export const PBS = 'PROGRESSIVE_BOUNDARY_STRADDLE';
const RISKS = { UNASSESSED: 'Unassessed', NONE: 'None', LOW: 'Low', MEDIUM: 'Medium', HIGH: 'High' };
type Risk = keyof typeof RISKS;
type Proposal = {
  strike: number; credit_points: number; lower: number; upper: number;
  legs: { option_type: string; tradingsymbol: string; price: number; quantity: number }[];
};
type Assessment = {
  status: 'WAIT' | 'READY' | 'SKIP'; reasons: string[]; evaluated_at: string;
  phase: 'OPENING' | 'INTRADAY';
  approval_id?: string; approval_expires_at?: string; proposal: Proposal | null;
  override_available?: boolean; entry_override?: boolean; overridden_reasons?: string[];
  gap_points?: number | null; gap_band?: string; gap_override?: boolean; volatility?: string; minimum_at?: string | null; earliest_at?: string | null;
  lookbacks: { minutes: number; spot_range: number; premium_change_pct: number; imbalance_pct: number }[];
  trading_dte?: number | null; benchmark_minute?: string; normalized_pct?: number | null; anchor_strike?: number | null;
  fixed_observation?: { spot: number; ce_ltp: number; pe_ltp: number } | null;
  session_context?: { first_at: string; observed_minutes: number; low_spot: number; high_spot: number; spot_change: number;
    first_premium: number; current_premium: number; premium_change_pct: number } | null;
  benchmarks: { window: string; samples: number; mean_pct: number | null; deviation_pct: number | null; reason: string | null }[];
  signal_window: string | null;
};

type ClosingHistory = {
  as_of: string | null; reconciled: boolean | null; reason: string | null;
  observations: { trade_date: string; value: number }[];
};
const CLOSING_WINDOWS = [['5Y', 60], ['4Y', 48], ['3Y', 36], ['2Y', 24], ['1Y', 12], ['3M', 3], ['4W', 0]] as const;

function closingWindowStart(asOf: string, months: number) {
  const date = new Date(asOf + 'T00:00:00Z');
  if (months === 0) date.setUTCDate(date.getUTCDate() - 28);
  else {
    const day = date.getUTCDate();
    date.setUTCDate(1);
    date.setUTCMonth(date.getUTCMonth() - months);
    const lastDay = new Date(Date.UTC(date.getUTCFullYear(), date.getUTCMonth() + 1, 0)).getUTCDate();
    date.setUTCDate(Math.min(day, lastDay));
  }
  return date.toISOString().slice(0, 10);
}

function PbsClosingHistory({ o }: { o: Overview }) {
  const expiry = o.expiries.find(e => e.expiry === o.expiry);
  const dte = expiry?.trading_dte;
  const family = expiry?.expiry_family;
  const expiryDay = dte === 0;
  const eligible = o.index === 'NIFTY' && (family === 'weekly' || family === 'monthly') &&
    (expiryDay || (dte != null && dte >= 1 && dte <= 5 && expiry?.roles.includes('NEAREST_AFTER_TODAY')));
  const history = useQuery({
    queryKey: expiryDay ? ['pbs-expiry-history', family] : ['distribution', o.index, '5Y', dte, family, 'straddle_pct_spot'],
    queryFn: () => get<ClosingHistory>(expiryDay ? `strategy-lab/pbs-expiry-history?family=${family}` :
      `premiums/distribution?index=${o.index}&window=5Y&dte=${dte}&family=${family}&metric=straddle_pct_spot`),
    enabled: !!eligible,
    staleTime: 600_000,
  });
  if (o.index !== 'NIFTY') return null;
  const data = history.data;
  const asOf = data?.as_of;
  return <section aria-label="Historical NSE closing premiums">
    <h3>Historical NSE closing premiums</h3>
    {!eligible ? <p className="muted">History covers expiry day and the nearest later NIFTY expiry at 2–6 DTE for known expiry families.</p> :
      history.isPending ? <p role="status">Loading closing history…</p> :
        history.isError ? <p role="alert">{history.error.message} <button className="btn sm" onClick={() => history.refetch()}>Retry</button></p> :
          !data?.reconciled || !asOf ? <p className="muted">Closing history unavailable{data?.reason ? ` · ${explain(data.reason)}` : ''}.</p> : <>
            <p>{inclusiveDte(dte)} · {family} {expiryDay ? 'expiry-day closes' : 'expiry'} · archive as of {asOf}. Closing premiums are for reference.</p>
            <div className="tscroll"><table className="t">
              <thead><tr><th>Lookback</th><th>Mean ATM straddle (% of spot)</th><th>Matched sessions</th></tr></thead>
              <tbody>{CLOSING_WINDOWS.map(([label, months]) => {
                const start = closingWindowStart(asOf, months);
                const values = data.observations.filter(row => row.trade_date >= start && row.trade_date < asOf);
                const mean = values.length ? values.reduce((total, row) => total + row.value, 0) / values.length : null;
                return <tr key={label}><td>{label}</td><td>{mean == null ? '—' : `${num(mean, 4)}%`}</td>
                  <td>{values.length}{values.length > 0 && values.length < 5 && ' · Small sample'}</td></tr>;
              })}</tbody>
            </table></div>
          </>}
  </section>;
}

const REASONS: Record<string, string> = {
  GLOBAL_RISK_UNASSESSED: 'Select today’s Global Risk level.',
  OBSERVATION_WINDOW_INCOMPLETE: 'Waiting for consecutive observations of the fixed-strike pair.',
  OBSERVATION_TIME_NOT_REACHED: 'The observation period is still running.',
  BENCHMARKS_UNAVAILABLE: 'Matched intraday benchmarks are unavailable.',
  PREMIUM_BELOW_OPPORTUNITY_THRESHOLD: 'Current premium is less than 30% above the selected benchmark.',
  EXCEPTIONAL_PREMIUM_SHORTENS_MODERATE_WAIT: 'Premium is at least 30% above the selected benchmark. The moderate-volatility delay is five minutes shorter.',
  EXCEPTIONAL_PREMIUM: 'Premium is at least 30% above the selected benchmark.',
  MARKET_NEEDS_TO_SETTLE: 'Spot movement or option premiums are still unsettled.',
  EXTREME_MARKET_CONDITIONS: 'The opening gap or recent market movement exceeds the strategy’s entry limit.',
  MARKET_WITHIN_ENTRY_LIMITS: 'The opening gap and recent market movement are within the entry limits.',
  RECENT_MARKET_WITHIN_ENTRY_LIMITS: 'Recent spot movement and fixed-strike premiums are within the entry limits.',
  DAILY_PNL_UNAVAILABLE: 'Current book P&L is incomplete. The daily loss limit cannot be verified.',
  MANUAL_ENTRY_OVERRIDE: 'Manual entry override. Review the current orders before approving.',
};

export function PbsEntryTicket({ o, onOpened }: { o: Overview; onOpened: (run: Run) => void }) {
  const client = useQueryClient();
  const [risk, setRisk] = React.useState<Risk>('UNASSESSED');
  const [maxLoss, setMaxLoss] = React.useState(5000);
  const [review, setReview] = React.useState<{ assessment: Assessment; scope: string; deadline: number }>();
  const [gapOverride, setGapOverride] = React.useState(false);
  const [entryOverride, setEntryOverride] = React.useState(false);
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState('');
  const live = o.execution.mode === 'LIVE';
  const scope = [o.index, o.expiry, o.lots, o.execution.mode, risk, maxLoss, gapOverride, entryOverride].join('/');
  const query = useQuery({
    queryKey: ['pbs-entry', scope], refetchInterval: 3000, retry: false,
    queryFn: () => act<Assessment>(`strategy-lab/pbs-entry?index=${o.index}&expiry=${o.expiry || ''}&lots=${o.lots}&global_risk=${risk}${maxLoss ? '&max_loss=' + maxLoss : ''}${gapOverride ? '&gap_override=true' : ''}${entryOverride ? '&entry_override=true' : ''}`, 'POST'),
    enabled: o.index === 'NIFTY' && !!o.expiry && maxLoss >= 0 && maxLoss <= 10_000_000,
  });
  const assessment = query.data;
  const sessionContext = assessment?.session_context;
  const ready = assessment?.status === 'READY' && !query.isError && !!assessment.approval_id;
  const reviewed = review?.scope === scope ? review : undefined;
  const expired = reviewed != null && Date.now() >= reviewed.deadline;
  const proposal = reviewed?.assessment.proposal ?? (ready ? assessment?.proposal : null);
  const book = live ? 'Real · Zerodha' : 'Paper';

  async function approve() {
    if (!reviewed || expired || !ready || busy) return;
    setBusy(true);
    setError('');
    try {
      const run = await act<Run>('strategy-lab/execute', 'POST', {
        strategy: PBS, index: o.index, expiry: o.expiry, lots: o.lots, adjust_mode: 'MANUAL', max_loss: maxLoss || null,
        pbs_approval: reviewed.assessment.approval_id,
      });
      await invalidateAll(client);
      onOpened(run);
    } catch (e) {
      setError((e as Error).message);
      await query.refetch();
    } finally {
      setReview(undefined);
      setBusy(false);
    }
  }

  return <div className="pbs-entry pad" aria-label="PBS adaptive entry">
    <div className="pbs-entry-context">
      <label className="lbl">Global Risk <select value={risk} disabled={busy} onChange={event => {
        setRisk(event.target.value as Risk); setReview(undefined); setError('');
      }}>{Object.entries(RISKS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
      <label className="lbl">Max loss exit (₹)<input className="num" type="number" step={500} min={0} max={10_000_000}
        value={maxLoss} disabled={busy} onChange={event => {
          setMaxLoss(Number(event.target.value)); setReview(undefined); setError('');
        }} /></label>
      <span>{o.index} · {shortExpiry(o.expiry)} · {o.lots} {o.lots === 1 ? 'lot' : 'lots'} · {book}</span>
    </div>
    <div role="status">
      {o.index !== 'NIFTY' ? <p><b>SKIP</b> · PBS adaptive entry requires NIFTY.</p> :
        !o.expiry ? <p><b>WAIT</b> · No tracked expiry.</p> :
        maxLoss < 0 || maxLoss > 10_000_000 ? <p><b>WAIT</b> · Enter a valid max loss.</p> :
        query.isError ? <p><b>WAIT</b> · {query.error.message}</p> :
        !assessment ? <p><b>WAIT</b> · Checking Kite observations…</p> : <>
          <p><b>{assessment.status}</b> · {ist(assessment.evaluated_at, true)} IST{assessment.phase === 'INTRADAY' && ' · Intraday assessment'}</p>
          {assessment.phase === 'OPENING' && assessment.reasons.includes('OBSERVATION_TIME_NOT_REACHED') && assessment.earliest_at && !entryOverride &&
            <p>Opening observation runs until <b>{assessment.earliest_at} IST</b> under the current conditions.</p>}
          <ul>{assessment.reasons.map(reason => <li key={reason}>{REASONS[reason] || explain(reason)}</li>)}</ul>
          {assessment.phase === 'OPENING' && assessment.status === 'SKIP' && assessment.gap_band === 'EXTREME' && !gapOverride && !entryOverride && <div className="alert w" style={{ display: 'flex', alignItems: 'center', gap: 8, marginTop: 8 }}>
            <span>Opening gap ({pts(assessment.gap_points!)} pts) is blocking entry.</span>
            <button className="btn sm" onClick={() => { setGapOverride(true); setReview(undefined); setError(''); }}>Override gap block</button>
          </div>}
          {gapOverride && assessment.phase === 'OPENING' && <div className="alert" style={{ display: 'flex', alignItems: 'center', gap: 8, marginTop: 8 }}>
            <span>Gap override active — the {pts(assessment?.gap_points ?? 0)} pt opening gap will not block entry.</span>
            <button className="btn sm" onClick={() => { setGapOverride(false); setReview(undefined); setError(''); }}>Remove override</button>
          </div>}
        </>}
    </div>
    {assessment && !query.isError && <>
      <p>Opening gap {assessment.gap_points == null ? 'unavailable' : `${pts(assessment.gap_points)} pts${assessment.gap_band ? ' · ' + assessment.gap_band.toLowerCase() : ''}`}
        {assessment.volatility && ` · ${assessment.volatility.toLowerCase()} volatility`}
        {assessment.anchor_strike != null && ` · Fixed strike ${num(assessment.anchor_strike, 0)} CE + PE`}</p>
      {assessment.fixed_observation && <p>NIFTY spot {num(assessment.fixed_observation.spot)} ·
        Fixed CE {num(assessment.fixed_observation.ce_ltp)} pts · Fixed PE {num(assessment.fixed_observation.pe_ltp)} pts</p>}
      {assessment.phase === 'INTRADAY' && sessionContext && <section aria-label="Recorded session context">
        <h3>Session so far</h3>
        <p>Since {ist(sessionContext.first_at)} IST · {sessionContext.observed_minutes} recorded minutes</p>
        <p>NIFTY range {num(sessionContext.low_spot)}–{num(sessionContext.high_spot)} · net move {pts(sessionContext.spot_change)} pts</p>
        <p>Fixed CE + PE {num(sessionContext.first_premium)} → {num(sessionContext.current_premium)} pts ({pts(sessionContext.premium_change_pct, 1)}%)</p>
      </section>}
      {assessment.lookbacks.length > 0 && <div className="tscroll"><table className="t">
        <thead><tr><th>Lookback</th><th>Spot range</th><th>Premium change</th><th>CE–PE imbalance</th></tr></thead>
        <tbody>{assessment.lookbacks.map(m => <tr key={m.minutes}><td>{m.minutes} min{m.minutes === 15 && ' · context'}</td><td>{num(m.spot_range)} pts</td>
          <td>{pts(m.premium_change_pct)}%</td><td>{pts(m.imbalance_pct)}%</td></tr>)}</tbody>
      </table></div>}
    </>}
    <PbsClosingHistory o={o} />
    {assessment && !query.isError && assessment.benchmarks.length > 0 && <section aria-label="Same-minute Kite benchmarks">
        <h3>Same-minute Kite benchmarks</h3>
        <p>ATM premium {assessment.normalized_pct == null ? 'unavailable' : `${num(assessment.normalized_pct, 4)}% of spot`}
          {assessment.benchmark_minute && ` · ${assessment.benchmark_minute} IST · ${inclusiveDte(assessment.trading_dte, o.session_type)}`}</p>
        {assessment.benchmarks.some(b => b.samples > 0) ? <div className="tscroll"><table className="t">
          <thead><tr><th>History</th><th>Mean % of spot</th><th>Deviation</th><th>Matched days</th></tr></thead>
          <tbody>{assessment.benchmarks.map(b => <tr key={b.window}><td>{b.window}{b.window === assessment.signal_window && ' · Used'}</td>
            <td>{b.mean_pct == null ? 'Unavailable' : num(b.mean_pct, 4) + '%'}</td>
            <td title={b.reason ? explain(b.reason) : undefined}>{b.deviation_pct == null ? '—' : pts(b.deviation_pct, 1) + '%'}</td><td>{b.samples}</td></tr>)}</tbody>
        </table></div> : <p className="muted">No prior Kite sessions match this minute, DTE, and expiry family.</p>}
        <p className="muted">The PBS premium signal requires at least five prior sessions at the same minute, DTE and expiry family.</p>
    </section>}
    {proposal && <div className="pbs-entry-proposal">
      <h3>{reviewed ? 'Review PBS orders' : 'Proposed PBS orders'}</h3>
      <ul>{proposal.legs.map(leg => <li key={leg.option_type}>
        Sell {contract(leg.tradingsymbol, proposal.strike, leg.option_type)} · Qty {leg.quantity} · {num(leg.price)} pts
      </li>)}</ul>
      <p>Estimated credit <b>{num(proposal.credit_points)} pts</b> · Initial boundaries <b>{num(proposal.lower)} to {num(proposal.upper)}</b></p>
    </div>}
    {error && <p className="alert" role="alert">{error}</p>}
    {reviewed && (expired || !ready) && <p className="alert w">Assessment changed or expired. Review a fresh READY proposal.</p>}
    {entryOverride && <div className="alert w">
      <p><b>Manual entry override selected.</b> Quote, account and margin checks still apply.</p>
      {!!(reviewed?.assessment.overridden_reasons ?? assessment?.overridden_reasons)?.length && <ul>
        {(reviewed?.assessment.overridden_reasons ?? assessment?.overridden_reasons ?? []).map(reason => <li key={reason}>{REASONS[reason] || explain(reason)}</li>)}
      </ul>}
      <button className="btn sm" disabled={busy} onClick={() => { setEntryOverride(false); setReview(undefined); setError(''); }}>Cancel override</button>
    </div>}
    <div className="pbs-entry-context">
      {!entryOverride && !ready && assessment?.override_available && !query.isError && <button className="btn" disabled={busy}
        onClick={() => { setEntryOverride(true); setReview(undefined); setError(''); }}>Take position anyway</button>}
      {reviewed && <button className="btn" disabled={busy} onClick={() => setReview(undefined)}>Back</button>}
      {reviewed && !expired && ready ?
        <button className={'btn ' + (live ? 'real' : 'pri')} disabled={busy} onClick={approve}>
          {busy ? 'Checking and placing…' : live ? 'Approve and send to Kite' : 'Approve and paper fill'}
        </button> :
        <button className="btn pri" disabled={!ready || busy} onClick={() => {
          if (!assessment) return;
          const lifetime = Date.parse(assessment.approval_expires_at!) - Date.parse(assessment.evaluated_at);
          setReview({ assessment, scope, deadline: query.dataUpdatedAt + Math.min(lifetime, 30000) });
          setError('');
        }}>{entryOverride ? 'Review override entry' : 'Review entry'}</button>}
    </div>
  </div>;
}
