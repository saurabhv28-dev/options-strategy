import React from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { NavLink, useSearchParams } from 'react-router-dom';
import { ExitPanel } from './exits';
import { act, contract, explain, get, invalidateAll, ist, num, pts, rs, shortExpiry, stratName, tone, words, useDesk, type Item, type Run, type RunDetail, type Suggestion, type Summary } from './api';

type ApplyItem = { close_leg_id: string } | { action: string; option_type: string; strike: number; lots: number };
type KitePositions = { status: string; message?: string; positions: { tradingsymbol: string; product?: string; quantity: number; app_quantity: number; tracked: boolean }[]; mismatches: string[]; in_sync: boolean | null };

export function PositionsPage() {
  const [params, setParams] = useSearchParams();
  const client = useQueryClient();
  const desk = useDesk().data; const live = desk?.mode === 'LIVE';
  const replayActive = desk?.replay?.active === true;
  const runs = useQuery({ queryKey: ['runs', 'OPEN'], queryFn: () => get<{ runs: Run[]; book: string }>('execution/runs?status=OPEN'), refetchInterval: 5000 });
  const closed = useQuery({ queryKey: ['runs', 'CLOSED'], queryFn: () => get<{ runs: Run[]; book: string }>('execution/runs?status=CLOSED&limit=10'), refetchInterval: 30000 });
  const replayRuns = useQuery({ queryKey: ['replay-runs'], queryFn: () => get<{ runs: Run[] }>('replay/runs'), refetchInterval: 1000, enabled: replayActive });
  const summary = useQuery({ queryKey: ['exec-summary'], queryFn: () => get<Summary>('execution/summary'), refetchInterval: 10000 });
  const kite = useQuery({ queryKey: ['broker-positions'], queryFn: () => get<KitePositions>('execution/broker/positions'), refetchInterval: 15000, enabled: live });
  const replayOpen = replayRuns.data?.runs?.filter(r => r.status === 'OPEN') || [];
  const open = [...replayOpen, ...(runs.data?.runs || [])];
  const done = closed.data?.runs || [];
  const allRuns = [...open, ...done];
  const selected = params.get('run') && allRuns.some(r => r.id === params.get('run')) ? params.get('run')! : open[0]?.id || done[0]?.id;
  const selectedIsClosed = done.some(r => r.id === selected);
  const isReplayRun = selected === 'replay-live';
  const s = summary.data; const day = s?.day;
  const [clearing, setClearing] = React.useState(false);
  const lossUsed = day ? Math.max(0, -day.total_rupees) : 0;
  const book = live ? 'Real' : 'Paper';
  const margin = live ? null : s?.paper_account?.margin_blocked_rupees;
  return <div className="page2">
    <section className="panel strip" aria-label="Today">
      <div className="stat"><span className="lbl">Day P&amp;L · {book} book, after charges</span><span className={'num big ' + tone(day?.total_rupees)}>{rs(day?.total_rupees, true)}</span>
        <span className="num muted" style={{ fontSize: 11 }}>gross {rs(day?.gross_rupees, true)} · charges −{rs(day?.charges_rupees)}{day && !day.complete ? ' · partial' : ''}</span></div>
      <div className="stat"><span className="lbl">Realized · Open</span><span className="num mid"><span className={tone(day?.realized_rupees)}>{rs(day?.realized_rupees, true)}</span> · <span className={tone(day?.unrealized_rupees)}>{rs(day?.unrealized_rupees, true)}</span></span></div>
      <div className="stat"><span className="lbl">{live ? 'Zerodha funds available' : 'Margin used (paper)'}</span><span className="num mid">{live ? rs(desk?.funds.available_rupees) : rs(margin)}</span>
        {!live && s?.paper_account && <span className="num muted" style={{ fontSize: 11 }}>available {rs(s.paper_account.available_rupees)}</span>}</div>
      <div className="stat"><span className="lbl">Daily loss limit</span><span className="num mid">{rs(lossUsed)} / {rs(day?.daily_loss_limit)}</span>
        {day && <span className="lim"><i style={{ width: Math.min(100, 100 * lossUsed / (day.daily_loss_limit || 1)) + '%', background: lossUsed / (day.daily_loss_limit || 1) > .75 ? 'var(--dn)' : lossUsed / (day.daily_loss_limit || 1) > .4 ? 'var(--warn)' : 'var(--up)' }} /></span>}</div>
      <div className="stat"><span className="lbl">Positions{live ? ' · Kite sync' : ''}</span><span className="mid"><span className="num">{s?.open_runs ?? '—'} / {s?.max_open_runs ?? '—'}</span>
        {live && <> · {kite.data?.status === 'OK' ? <span className={kite.data.in_sync ? 'up' : 'dn'}>{kite.data.in_sync ? 'In sync' : 'Mismatch'}</span> : <span className="muted">{kite.data ? explain(kite.data.status) : '…'}</span>}</>}</span></div>
    </section>

    {(open.length > 0 || done.length > 0) && <div className="ptabs" role="tablist" aria-label="Positions">
      {open.map(r => <button key={r.id} role="tab" aria-selected={r.id === selected} className={'ptab' + (r.id === selected ? ' on' : '')} onClick={() => setParams(p => { p.set('run', r.id); return p; })}>
        <span style={{ display: 'flex', gap: 8, alignItems: 'center' }}><b>{stratName(r.strategy)} · {r.index_symbol} {shortExpiry(r.expiry)}</b><span className={'tag' + (r.mode === 'LIVE' ? ' real' : '')}>{r.mode === 'LIVE' ? 'REAL' : 'PAPER'}</span></span>
        <span className={'num ' + tone(r.totals.net_pnl_rupees ?? r.totals.partial_net_pnl_rupees)}>{rs(r.totals.net_pnl_rupees ?? r.totals.partial_net_pnl_rupees, true)} net · {r.totals.open_legs} legs</span></button>)}
      {done.length > 0 && <>
        {open.length > 0 && <span className="muted" style={{ fontSize: 12, width: '100%', marginTop: 4 }}>Closed</span>}
        {done.map(r => <button key={r.id} role="tab" aria-selected={r.id === selected} className={'ptab' + (r.id === selected ? ' on' : '') + ' settled'} onClick={() => setParams(p => { p.set('run', r.id); return p; })}>
          <span style={{ display: 'flex', gap: 8, alignItems: 'center' }}><b>{stratName(r.strategy)} · {r.index_symbol} {shortExpiry(r.expiry)}</b><span className="tag">CLOSED</span></span>
          <span className={'num ' + tone(r.net_pnl)}>{rs(r.net_pnl, true)} net · {ist(r.closed_at)}</span></button>)}
      </>}
      <div style={{ display: 'flex', alignItems: 'center', gap: 12, width: '100%' }}>
        <span className="muted" style={{ fontSize: 12 }}>{book} book · switch {live ? 'to Paper' : 'to Real'} in the top bar to see {live ? 'paper' : 'real'} positions</span>
        {done.length > 0 && <button className="btn sm" disabled={clearing} onClick={async () => {
          setClearing(true);
          try { await act('execution/runs/closed', 'DELETE'); await Promise.all([closed.refetch(), summary.refetch(), client.invalidateQueries({ queryKey: ['runs'] })]); }
          catch {} finally { setClearing(false); }
        }}>{clearing ? 'Clearing…' : 'Clear closed'}</button>}
      </div>
    </div>}

    {runs.isPending ? <div className="panel pad" role="status">Loading positions…</div> : runs.isError ? <div className="panel pad" role="alert">{runs.error.message}</div> :
      !selected ? <section className="panel"><div className="empty2"><b>No {book.toLowerCase()} positions</b><span>Pick a strategy on the Trade tab and place it.</span><NavLink className="btn pri" to="/trade">Open Trade</NavLink></div></section> :
        <RunView id={selected} kite={kite.data} closed={selectedIsClosed} replay={isReplayRun} />}
  </div>;
}

function RunView({ id, kite, closed, replay }: { id: string; kite?: KitePositions; closed?: boolean; replay?: boolean }) {
  const client = useQueryClient();
  const q = useQuery({ queryKey: ['run', id], queryFn: () => get<RunDetail>(replay ? 'replay/runs/' + id : 'execution/runs/' + id), refetchInterval: closed ? false : replay ? 1000 : 5000 });
  const [checked, setChecked] = React.useState<Set<string>>(new Set());
  const [error, setError] = React.useState(''); const [busy, setBusy] = React.useState(false);
  const [pick, setPick] = React.useState(0); const [dismissed, setDismissed] = React.useState<string[]>([]);
  const [sub, setSub] = React.useState<'orders' | 'activity' | 'kite'>('activity');
  React.useEffect(() => { setChecked(new Set()); setPick(0); setDismissed([]); }, [id]);
  const run = q.data;
  React.useEffect(() => { if (run?.mode === 'LIVE') setSub('orders'); }, [run?.mode]);
  async function call(path: string, method: string, body?: unknown) {
    setBusy(true); setError('');
    try { await act(path, method, body); setChecked(new Set()); await Promise.all([q.refetch(), invalidateAll(client)]); }
    catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }
  if (q.isPending) return <div className="panel pad" role="status">Loading position…</div>;
  if (q.isError || !run) return <div className="panel pad" role="alert">{q.error?.message}</div>;
  const real = run.mode === 'LIVE';
  const openLegs = run.legs.filter(l => l.status === 'OPEN');
  const all = openLegs.length > 0 && openLegs.every(l => checked.has(l.id));
  const toggle = (legId: string) => setChecked(s => { const n = new Set(s); if (n.has(legId)) n.delete(legId); else n.add(legId); return n; });
  const mode = run.config.adjust_mode || 'MANUAL';
  const pending = closed || run.exit?.stop_loss_rupees != null ? [] : run.events.filter(e => e.kind === 'ACTION' && e.status === 'PENDING' && !e.confirm_loss);
  const sugg = closed ? [] : run.suggestions.filter(s => !dismissed.includes(s.source));
  const top = sugg[Math.min(pick, Math.max(0, sugg.length - 1))];
  const t = run.totals;
  return <>
    <div className="cols">
      <section className={'panel main' + (real ? ' realb' : '')} aria-label="Legs">
        <div className="ph">
          <div><h2>{stratName(run.strategy)} · {run.index_symbol} {shortExpiry(run.expiry)} <span className={'tag' + (closed ? '' : real ? ' real' : '')} style={{ marginLeft: 6 }}>{closed ? 'CLOSED' : real ? 'REAL · ZERODHA' : 'PAPER'}</span></h2>
            <div className="sub">Opened {ist(run.opened_at)}{closed && run.closed_at ? ` · closed ${ist(run.closed_at)}` : ''} · spot {num(run.spot, 1)} · entry credit {rs(t.entry_credit_rupees)} · adjustments {t.adjustments} / {run.config.max_adjustments ?? 3}
              {run.config.margin_blocked ? ` · margin ${rs(run.config.margin_blocked)}` : ''}</div>
            {run.strategy === 'DOUBLE_DIAGONAL' && <NavLink className="btn sm" style={{ marginTop: 6, display: 'inline-block' }} to={'/diagonal?run=' + run.id}>Multi-week dashboard</NavLink>}</div>
          {!closed && run.auto_supported && <div className="seg" role="group" aria-label="Adjustment mode">{run.adjust_modes.map(m => <button key={m} disabled={busy} className={m === mode ? 'on' : ''}
            onClick={() => call(`execution/runs/${id}/mode`, 'PUT', { adjust_mode: m })}>{m === 'MANUAL' ? 'Manual' : m === 'AUTO' ? 'Auto' : 'Auto · confirm'}</button>)}</div>}
        </div>
        <div className="tscroll"><table className="t">
          <thead><tr>{!closed && <th><input type="checkbox" aria-label="Select all open legs" checked={all} onChange={() => setChecked(all ? new Set() : new Set(openLegs.map(l => l.id)))} /></th>}
            <th className="l">Contract</th><th>Side</th><th>Qty</th><th>Entry</th><th>{closed ? 'Exit' : 'LTP / exit'}</th><th>P&amp;L (pts)</th><th>P&amp;L (₹)</th><th>Prem Δ (₹)</th><th>Charges</th></tr></thead>
          <tbody>{run.legs.map(l => <tr key={l.id} className={l.status === 'CLOSED' ? 'closed' : ''}>
            {!closed && <td>{l.status === 'OPEN' ? <input type="checkbox" aria-label={'Select ' + l.tradingsymbol} checked={checked.has(l.id)} onChange={() => toggle(l.id)} /> : <span className="lbl">closed</span>}</td>}
            <td className="l"><b>{contract(l.tradingsymbol, l.strike, l.option_type)}</b><small>{l.opened_by === 'ENTRY' ? 'entry' : words(l.opened_by)} {ist(l.entry_at)} · {l.entry_basis === 'KITE' ? 'Kite fill' : l.entry_basis.toLowerCase()}</small></td>
            <td><span className={'tag ' + (l.side === 'SELL' ? 's' : 'b')}>{l.side}</span></td><td className="num">{l.quantity}</td><td className="num">{num(l.entry_price)}</td>
            <td className="num">{num(l.status === 'CLOSED' ? l.exit_price : l.ltp)}{l.status === 'OPEN' && l.quote_status !== 'LIVE' && <small>{words(l.quote_status)}</small>}</td>
            <td className={'num ' + tone(l.pnl_points)}>{pts(l.pnl_points)}</td><td className={'num ' + tone(l.pnl_rupees)}>{rs(l.pnl_rupees, true)}</td>
            <td className={'num ' + (l.premium_delta != null ? tone(l.premium_delta) : 'muted')}>{l.premium_delta != null ? rs(l.premium_delta, true) : '—'}</td>
            <td className="num muted">{l.entry_charges == null ? '—' : '−' + rs((l.entry_charges || 0) + (l.exit_charges || 0))}</td></tr>)}</tbody>
          <tfoot>
            <tr>{!closed && <td></td>}<td className="l">Gross</td><td></td><td></td><td></td><td></td><td></td><td className={'num ' + tone(t.pnl_rupees ?? t.partial_pnl_rupees)}>{rs(t.pnl_rupees ?? t.partial_pnl_rupees, true)}{!t.complete && <small>partial</small>}</td><td className={'num ' + tone(t.premium_change_pts)}>{t.premium_change_pts != null ? rs(t.premium_change_pts, true) : '—'}{t.nifty_change_pts != null && <small> · NIFTY {pts(t.nifty_change_pts)}</small>}</td><td className="num muted">−{rs(t.charges_paid_rupees)}</td></tr>
            <tr>{!closed && <td></td>}<td className="l">{closed ? 'Net realized' : <>Net if closed now <span className="lbl">(incl. est. exit charges {rs(t.est_exit_charges_rupees)})</span></>}</td><td></td><td></td><td></td><td></td><td></td>
              <td className={'num ' + tone(t.net_pnl_rupees ?? t.partial_net_pnl_rupees)} style={{ fontSize: 14 }}>{rs(t.net_pnl_rupees ?? t.partial_net_pnl_rupees, true)}</td><td></td><td></td></tr>
          </tfoot>
        </table></div>
        {error && <div className="alert" style={{ marginTop: 12 }}>{error}</div>}
        {!closed && <div className="foot">
          <span className="note">{real ? 'Closing a Real position sends Kite orders. Exits are never blocked by margin.' : 'Paper exits fill at bid/ask and are charged like real ones.'}</span>
          <button className="btn" disabled={busy || checked.size === 0} onClick={() => call(`execution/runs/${id}/legs/close`, 'POST', { leg_ids: [...checked] })}>{busy && real ? 'Placing orders…' : `Close selected (${checked.size})`}</button>
          <button className="btn danger" disabled={busy || openLegs.length === 0} onClick={() => call(`execution/runs/${id}/close`, 'POST')}>Close all{real ? ' at Kite' : ''}</button>
        </div>}
      </section>

      {!closed && <aside className="side" aria-label="Adjustments">
        {run.pbs && <PbsPanel pbs={run.pbs} />}
        <ExitPanel run={run} />
        {pending.map(e => <section key={e.id} className="panel warnb"><div className="ph"><h2>Awaiting confirmation · {words(e.pattern)}</h2><span className="tag warn">{ist(e.at)}</span></div>
          <p className="muted" style={{ padding: '10px 16px 0', fontSize: 12 }}>{e.title} · est. {rs(e.est_net_cash_rupees, true)}</p>
          <div className="foot" style={{ borderTop: 0 }}><button className="btn" disabled={busy} onClick={() => call(`execution/runs/${id}/actions/${e.id}/reject`, 'POST')}>Reject</button>
            <button className={'btn ' + (real ? 'real' : 'pri')} disabled={busy} onClick={() => call(`execution/runs/${id}/actions/${e.id}/confirm`, 'POST')}>Confirm &amp; {real ? 'send to Kite' : 'fill'}</button></div></section>)}
        {!run.adjustable ? <section className="panel"><div className="ph"><h2>Adjustments</h2></div><p className="muted" style={{ padding: 16 }}>This structure has no pattern adjustments; close legs from the table.</p></section> :
          top ? <SuggestionCard key={top.source} s={top} busy={busy} real={real} onDismiss={() => { setDismissed(d => [...d, top.source]); setPick(0); }}
            onRun={items => call(`execution/runs/${id}/apply`, 'POST', { items, source: 'SUGGESTION:' + top.source })} /> :
            <section className="panel"><div className="ph"><h2>Adjustments</h2></div><p className="muted" style={{ padding: 16 }}>{run.analysis.status === 'WARMING_UP' ? 'Pattern detection starts after a few minutes of marks.' : 'No adjustment suggested right now.'}</p></section>}
        {sugg.length > 1 && <section className="panel"><div className="ph"><h2>Other choices</h2></div><div className="opts">
          {sugg.map((s, i) => s === top ? null : <button key={s.source + i} className="opt" onClick={() => setPick(i)}><span>{s.title}</span><span className={'num ' + tone(s.net_cash_rupees)}>{rs(s.net_cash_rupees, true)}</span></button>)}
        </div></section>}
      </aside>}
    </div>

    <section className="panel" aria-label="Orders and activity">
      <div className="subtabs" role="tablist">
        {real && <button role="tab" aria-selected={sub === 'orders'} className={'subtab' + (sub === 'orders' ? ' on' : '')} onClick={() => setSub('orders')}>Kite orders</button>}
        <button role="tab" aria-selected={sub === 'activity'} className={'subtab' + (sub === 'activity' ? ' on' : '')} onClick={() => setSub('activity')}>Activity</button>
        {real && <button role="tab" aria-selected={sub === 'kite'} className={'subtab' + (sub === 'kite' ? ' on' : '')} onClick={() => setSub('kite')}>Kite positions</button>}
      </div>
      {sub === 'orders' && real && (run.broker_activity.length === 0 ? <p className="muted" style={{ padding: 16 }}>No orders recorded.</p> :
        <div className="tscroll"><table className="t"><thead><tr><th>Time</th><th className="l">Contract</th><th>Side</th><th>Qty</th><th>Limit</th><th>Filled</th><th>Avg</th><th>Status</th><th>Kite id</th></tr></thead>
          <tbody>{run.broker_activity.map(b => <tr key={b.id} title={b.message || ''}><td className="num">{ist(b.placed_at, true)}</td><td className="l">{b.tradingsymbol}</td><td><span className={'tag ' + (b.side === 'SELL' ? 's' : 'b')}>{b.side}</span></td>
            <td className="num">{b.quantity}</td><td className="num">{num(b.limit_price)}</td><td className="num">{b.filled_quantity}</td><td className="num">{num(b.average_price)}</td>
            <td className={b.status === 'COMPLETE' ? 'up' : b.status === 'REJECTED' || b.status === 'UNKNOWN' ? 'dn' : 'warn-t'}>{words(b.status)}{b.message && <small>{b.message}</small>}</td><td className="num muted">{b.broker_order_id || '—'}</td></tr>)}</tbody></table></div>)}
      {sub === 'activity' && (run.events.length === 0 ? <p className="muted" style={{ padding: 16 }}>No events.</p> :
        <ul className="logl">{run.events.map(e => <li key={e.id}><time>{ist(e.at)}</time><div><b>{words(e.kind)}</b> <span className="muted">{e.message || e.title}</span></div>
          {e.status && <span className={'tag' + (e.status === 'PENDING' || e.status === 'INCOMPLETE' ? ' warn' : e.status === 'FILLED' || e.status === 'APPLIED' ? ' b' : '')}>{e.status}</span>}</li>)}</ul>)}
      {sub === 'kite' && real && (!kite ? <p className="muted" style={{ padding: 16 }}>Loading…</p> : kite.status !== 'OK' ? <p className="muted" style={{ padding: 16 }}>{explain(kite.status)}</p> :
        kite.positions.length === 0 ? <p className="muted" style={{ padding: 16 }}>No NFO positions at Kite.</p> :
          <div className="tscroll"><table className="t"><thead><tr><th className="l">Contract</th><th>Kite qty</th><th>App qty</th><th>Status</th></tr></thead>
            <tbody>{kite.positions.map(p => <tr key={p.tradingsymbol + (p.product || '')}><td className="l">{p.tradingsymbol}{!p.tracked && <small>not from this app</small>}</td><td className="num">{p.quantity}</td><td className="num">{p.tracked ? p.app_quantity : '—'}</td>
              <td className={kite.mismatches.includes(p.tradingsymbol) ? 'dn' : 'up'}>{kite.mismatches.includes(p.tradingsymbol) ? 'Mismatch' : 'OK'}</td></tr>)}</tbody></table></div>)}
    </section>
  </>;
}

export function PbsPanel({ pbs }: { pbs: { entry_spot: number; combined_premium: number; lower: number; upper: number; distance: number; stage: string; milestones_hit: string[]; to_lower: number; to_upper: number; net_pnl_points: number; profit_pct: number | null; next_milestone: { label: string; profit_needed: number; pct: number } | null; breach: string | null } }) {
  return <section className="panel">
    <div className="ph"><h2>PBS Boundaries</h2><span className={'tag' + (pbs.breach ? ' warn' : pbs.stage !== 'INITIAL' ? ' b' : '')}>{pbs.breach ? 'BREACHED' : pbs.stage}</span></div>
    <dl className="kvgrid" style={{ padding: '10px 16px' }}>
      <div><dt className="lbl">Lower boundary</dt><dd className="num">{num(pbs.lower, 1)}<small> ({num(pbs.to_lower, 1)} pts away)</small></dd></div>
      <div><dt className="lbl">Upper boundary</dt><dd className="num">{num(pbs.upper, 1)}<small> ({num(pbs.to_upper, 1)} pts away)</small></dd></div>
      <div><dt className="lbl">Distance</dt><dd className="num">{num(pbs.distance, 1)} pts</dd></div>
      <div><dt className="lbl">Entry spot</dt><dd className="num">{num(pbs.entry_spot, 1)}</dd></div>
      <div><dt className="lbl">Combined premium</dt><dd className="num">{num(pbs.combined_premium, 1)}</dd></div>
      <div><dt className="lbl">P&L (points)</dt><dd className={'num ' + tone(pbs.net_pnl_points)}>{pts(pbs.net_pnl_points)}</dd></div>
      {pbs.profit_pct != null && <div><dt className="lbl">Profit % of premium</dt><dd className={'num ' + tone(pbs.profit_pct)}>{num(pbs.profit_pct, 1)}%</dd></div>}
      {pbs.next_milestone && <div><dt className="lbl">Next milestone</dt><dd className="num">{pbs.next_milestone.label} (need {num(pbs.next_milestone.profit_needed, 1)} pts)</dd></div>}
      <div><dt className="lbl">Milestones hit</dt><dd className="num">{pbs.milestones_hit.length ? pbs.milestones_hit.join(', ') : 'None'}</dd></div>
    </dl>
  </section>;
}

function SuggestionCard({ s, busy, real, onRun, onDismiss }: { s: Suggestion; busy: boolean; real: boolean; onRun: (items: ApplyItem[]) => void; onDismiss: () => void }) {
  const [on, setOn] = React.useState<boolean[]>(s.items.map(() => true));
  const chosen = s.items.filter((_, i) => on[i]);
  const net = chosen.every(i => i.est_cash_rupees != null) ? chosen.reduce((a, i) => a + (i.est_cash_rupees || 0), 0) : null;
  const toApply = (list: Item[]) => list.map(({ close_leg_id, action, option_type, strike, lots }): ApplyItem => close_leg_id ? { close_leg_id } : { action, option_type, strike, lots });
  return <section className={'panel' + (s.kind === 'PATTERN' ? ' warnb' : '')}>
    <div className="ph"><h2>{s.title}</h2>{s.urgency ? <span className="tag warn">{s.urgency}</span> : <span className="tag">OPTION</span>}</div>
    <p className="muted" style={{ padding: '10px 16px 0', fontSize: 12, lineHeight: 1.5 }}>{s.reason} <em>Risk: {s.risk}</em></p>
    <div className="tscroll"><table className="t"><thead><tr><th></th><th className="l">Order</th><th>Qty</th><th>Est. ₹</th></tr></thead>
      <tbody>{s.items.map((it, i) => <tr key={i}><td><input type="checkbox" aria-label={`Include ${it.action} ${it.tradingsymbol || it.strike}`} checked={on[i]} onChange={() => setOn(o => o.map((v, j) => j === i ? !v : v))} /></td>
        <td className="l"><span className={'tag ' + (it.action === 'SELL' ? 's' : 'b')}>{it.action}</span> {contract(it.tradingsymbol, it.strike, it.option_type)} {it.close_leg_id && <span className="muted">close</span>}
          {it.quote_status && it.quote_status !== 'LIVE' && <small>{words(it.quote_status)}</small>}</td>
        <td className="num">{it.quantity ?? '—'}</td><td className={'num ' + tone(it.est_cash_rupees)}>{rs(it.est_cash_rupees, true)}</td></tr>)}</tbody>
      <tfoot><tr><td></td><td className="l">Net</td><td></td><td className={'num ' + tone(net)}>{rs(net, true)}</td></tr></tfoot></table></div>
    <div className="foot" style={{ borderTop: 0 }}><button className="btn" onClick={onDismiss}>Dismiss</button>
      <button className={'btn ' + (s.source === 'CLOSE_ALL' ? 'danger' : real ? 'real' : 'pri')} disabled={busy || chosen.length === 0} onClick={() => onRun(toApply(chosen))}>Execute {chosen.length} order{chosen.length === 1 ? '' : 's'}{real ? ' at Kite' : ''}</button></div>
  </section>;
}
