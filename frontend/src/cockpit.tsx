import React from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { NavLink } from 'react-router-dom';
import { ExitPanel, LegCutDistance } from './exits';
import { PBS, PbsEntryTicket } from './pbs-entry';
import { useIndex, IndexSeg } from './trade';
import { act, contract, explain, get, invalidateAll, ist, num, ordinal, pts, rs, rs2, shortExpiry, stratName, tone, words, useDesk,
  type Overview, type Panel, type Preview, type Run, type RunDetail, type Strategy, type Suggestion, type Item, type Summary, type PbsView } from './api';

type ApplyItem = { close_leg_id: string } | { action: string; option_type: string; strike: number; lots: number };

const STRAT_INFO: Record<string, { icon: string; desc: string }> = {
  PLAIN_STRADDLE: { icon: '◎', desc: 'Sell ATM CE + PE · whole-position exits' },
  DYNAMIC_LEG_CUTTING: { icon: '✂', desc: 'Short straddle · whole-position loss stop' },
  IRON_CONDOR: { icon: '▱', desc: 'Four legs · limited payoff risk' },
  PROGRESSIVE_BOUNDARY_STRADDLE: { icon: '⊞', desc: 'ATM straddle · boundaries tighten as profit grows' },
  DOUBLE_DIAGONAL: { icon: '◇', desc: 'Multi-week · rolling weekly shorts' },
};

function ScoreBadge({ score, label }: { score: number | null; label: string | null }) {
  if (score == null) return <span className="sc-score muted">—</span>;
  const cls = score >= 75 ? 'up' : score >= 55 ? 'warn-t' : 'dn';
  return <span className={'sc-score ' + cls}>{score}<small>{label || ''}</small></span>;
}

function StrategyCards({ strategies, selected, onSelect, best }: {
  strategies: Strategy[]; selected: string | null; onSelect: (key: string) => void; best: Strategy | null;
}) {
  return <section className="panel ck-strats" aria-label="Strategy selection">
    <div className="sc-cards">
      {strategies.map(s => <button key={s.key} className={'sc-card' + (s.key === selected ? ' on' : '')} onClick={() => onSelect(s.key)}>
        <div className="sc-card-top">
          <span className="sc-card-icon">{STRAT_INFO[s.key]?.icon || '○'}</span>
          <ScoreBadge score={s.score} label={s.label} />
        </div>
        <div className="sc-card-name">{s.name}{best?.key === s.key && <span className="tag b" style={{ marginLeft: 6, fontSize: 9 }}>BEST</span>}</div>
        <div className="sc-card-desc">{STRAT_INFO[s.key]?.desc || s.structure}</div>
        {s.status === 'INSUFFICIENT_EVIDENCE' && <div className="sc-card-note">Insufficient data</div>}
      </button>)}
    </div>
  </section>;
}

function FactorBreakdown({ strategies }: { strategies: Strategy[] }) {
  const [open, setOpen] = React.useState(false);
  const scored = strategies.filter(s => s.factors.length > 0);
  if (!scored.length) return null;
  const allFactors = scored[0].factors;
  return <section className="sc-factors-wrap">
    <button className="sc-factors-toggle" onClick={() => setOpen(x => !x)}>
      {open ? 'Hide' : 'Show'} factor breakdown
    </button>
    {open && <div className="sc-factors-table">
      <table className="t">
        <thead>
          <tr>
            <th className="l">Factor</th>
            <th className="num">Wt</th>
            {scored.map(s => <th key={s.key} className="num">{s.name.split(' ').map(w => w[0]).join('')}</th>)}
          </tr>
        </thead>
        <tbody>
          {allFactors.map((f, fi) => <tr key={f.key}>
            <td className="l"><span style={{ fontWeight: 500 }}>{f.label}</span></td>
            <td className="num muted">{f.weight}</td>
            {scored.map(s => {
              const sf = s.factors[fi];
              return <td key={s.key} className={'num ' + (sf?.score == null ? 'muted' : sf.score >= 7 ? 'up' : sf.score <= 3 ? 'dn' : '')} title={sf?.note || ''}>
                {sf?.score != null ? sf.score + '/10' : 'No data'}
              </td>;
            })}
          </tr>)}
        </tbody>
        <tfoot>
          <tr>
            <td className="l" style={{ fontWeight: 600 }}>Overall</td>
            <td></td>
            {scored.map(s => <td key={s.key} className="num" style={{ fontWeight: 600 }}>
              <ScoreBadge score={s.score} label={s.label} />
            </td>)}
          </tr>
        </tfoot>
      </table>
    </div>}
  </section>;
}

export function CockpitPage() {
  const { index, params, set } = useIndex();
  const expiry = params.get('expiry') || '';
  const lots = Math.max(1, Math.min(50, Number(params.get('lots') || 1)));
  const desk = useDesk().data;
  const live = desk?.mode === 'LIVE';

  const overview = useQuery({ queryKey: ['lab', index, expiry, lots], queryFn: () => get<Overview>(`strategy-lab/overview?index=${index}&lots=${lots}${expiry ? '&expiry=' + expiry : ''}`), refetchInterval: 10000 });
  const runs = useQuery({ queryKey: ['runs', 'OPEN'], queryFn: () => get<{ runs: Run[]; book: string }>('execution/runs?status=OPEN'), refetchInterval: 5000 });
  const summary = useQuery({ queryKey: ['exec-summary'], queryFn: () => get<Summary>('execution/summary'), refetchInterval: 10000 });

  const open = runs.data?.runs || [];
  const selectedRunId = params.get('run') && open.some(r => r.id === params.get('run')) ? params.get('run')! : open[0]?.id;
  const hasPosition = !!selectedRunId;

  const [chosen, setChosen] = React.useState<string | null>(null);
  const [builderOpen, setBuilderOpen] = React.useState(false);
  const [researchOpen, setResearchOpen] = React.useState(false);

  const o = overview.data;
  const capacity = summary.data?.mode === o?.execution.mode ? summary.data : undefined;
  const m = o?.market;
  const best = o?.strategies.reduce<Strategy | null>((b, s) => s.score != null && (!b || (b.score ?? -1) < s.score) ? s : b, null) ?? null;
  const sel = o?.strategies.find(s => s.key === chosen) || best || o?.strategies[0];

  if (overview.isPending) return <div className="page2"><div className="panel pad" role="status">Loading cockpit…</div></div>;
  if (overview.isError) return <div className="page2"><div className="panel pad" role="alert">{overview.error.message} <button className="btn sm" onClick={() => overview.refetch()}>Retry</button></div></div>;

  const ts = o?.theta_stall;

  return <div className="page2 cockpit">
    {/* ---- Top context strip ---- */}
    <section className="panel strip ck-strip" aria-label="Session context">
      <div className="chip"><span className="lbl">Index</span><IndexSeg index={index} set={set} /></div>
      <div className="chip"><label className="lbl" htmlFor="ck-exp">Expiry</label><select id="ck-exp" value={o!.expiry || ''} onChange={e => set('expiry', e.target.value)}>
        {o!.expiries.map(e => <option key={e.expiry} value={e.expiry}>{shortExpiry(e.expiry)} · {e.trading_dte ?? '?'} DTE{e.expiry_family ? ' · ' + e.expiry_family : ''}</option>)}</select></div>
      <div className="chip"><label className="lbl" htmlFor="ck-lots">Lots{sel?.preview.lot_size ? ` x ${sel.preview.lot_size}` : ''}</label><input id="ck-lots" className="num" type="number" min={1} max={50} value={lots} style={{ width: 70 }}
        onChange={e => set('lots', String(Math.max(1, Math.min(50, Number(e.target.value) || 1))))} /></div>
      <div className="chip"><span className="lbl">ATM straddle</span><span className="num" style={{ fontWeight: 600 }}>{m?.premium ? `${ordinal(m.premium.percentile_rank)} pct · ${num(m.premium.current_pct, 2)}%` : '—'}</span></div>
      {ts && <div className="chip"><span className="lbl">Theta stall</span><span className={'num ' + (ts.verdict === 'STALL' ? 'dn' : ts.verdict === 'CAUTION' ? 'warn-t' : 'up')} style={{ fontWeight: 600 }}>{ts.verdict} ({ts.count}/{ts.total})</span></div>}
      <div className="chip grow"><span className="lbl">Day P&L · {live ? 'Real' : desk?.mode === 'REPLAY' ? 'Replay' : 'Paper'}</span>
        <span className={'num ' + tone(summary.data?.day?.total_rupees)} style={{ fontWeight: 600 }}>{rs(summary.data?.day?.total_rupees, true)}</span></div>
    </section>

    {/* ---- Strategy cards with scores ---- */}
    <StrategyCards strategies={o!.strategies} selected={sel?.key || null} onSelect={setChosen} best={best} />

    {/* ---- Factor breakdown (hidden by default) ---- */}
    <FactorBreakdown strategies={o!.strategies} />

    {/* ---- Build area for selected strategy ---- */}
    {sel && <section className="panel sc-build-area" aria-label="Build position">
      <div className="ph">
        <h2>{sel.name}</h2>
        <span className="lbl">{sel.description}</span>
        <span className="lbl" style={{ marginLeft: 'auto' }}>{capacity && `${capacity.open_runs} / ${capacity.max_open_runs} open`}</span>
        <button className="btn pri" disabled={!o!.execution.can_execute} onClick={() => setBuilderOpen(true)}>
          {hasPosition ? 'Build another position' : 'Build position'}
        </button>
      </div>
      {!o!.execution.can_execute && <div className="pad muted" role="status">{o!.execution.blockers.map(explain).join(' ')}</div>}
      {!hasPosition && sel.preview.legs.length > 0 && <div className="tscroll"><table className="t">
        <thead><tr><th>Leg</th><th className="l">Contract</th><th>Qty</th><th>Price</th><th>Est. cash</th></tr></thead>
        <tbody>{sel.preview.legs.map((l, i) => <tr key={i}>
          <td><span className={'tag ' + (l.action === 'SELL' ? 's' : 'b')}>{l.action}</span></td>
          <td className="l">{contract(l.tradingsymbol, l.strike, l.option_type)}</td>
          <td className="num">{l.quantity ?? '—'}</td>
          <td className="num">{num(l.price ?? l.indicative_price)}{l.quote_status !== 'LIVE' && <small>{words(l.quote_status)}</small>}</td>
          <td className={'num ' + tone(l.est_cash_rupees)}>{rs(l.est_cash_rupees, true)}</td>
        </tr>)}</tbody>
      </table></div>}
      {!hasPosition && <div className="sc-build-summary">
        <div><span className="lbl">Net credit</span><span className="num up">{rs(sel.preview.credit_rupees, true)}</span></div>
        <div><span className="lbl">{sel.key === 'DYNAMIC_LEG_CUTTING' ? 'Position loss stop' : 'Max loss'}</span><span className="num">{sel.preview.max_loss_rupees != null ? rs(sel.preview.max_loss_rupees) : sel.key === 'DYNAMIC_LEG_CUTTING' ? '—' : 'Unlimited'}</span></div>
        <div><span className="lbl">Breakevens</span><span className="num">{sel.preview.breakevens?.map(b => num(b, 0)).join(' / ') || '—'}</span></div>
      </div>}
    </section>}

    {/* ---- Research section (collapsible) ---- */}
    <ResearchSection o={o!} open={researchOpen} onToggle={() => setResearchOpen(x => !x)} />

    {/* ---- Active position (action zone) ---- */}
    {runs.isPending ? <div className="panel pad" role="status">Loading positions…</div> :
      !selectedRunId ? null :
        <>
          {open.length > 1 && <div className="ptabs" role="tablist" aria-label="Open positions">
            {open.map(r => <button key={r.id} role="tab" aria-selected={r.id === selectedRunId} className={'ptab' + (r.id === selectedRunId ? ' on' : '')}
              onClick={() => set('run', r.id)}>
              <span style={{ display: 'flex', gap: 8, alignItems: 'center' }}><b>{stratName(r.strategy)} · {r.index_symbol} {shortExpiry(r.expiry)}</b>
                <span className={'tag' + (r.mode === 'LIVE' ? ' real' : r.mode === 'REPLAY' ? ' replay' : '')}>{r.mode === 'LIVE' ? 'REAL' : r.mode === 'REPLAY' ? 'REPLAY' : 'PAPER'}</span></span>
              <span className={'num ' + tone(r.totals.net_pnl_rupees ?? r.totals.partial_net_pnl_rupees)}>{rs(r.totals.net_pnl_rupees ?? r.totals.partial_net_pnl_rupees, true)} net</span>
            </button>)}
          </div>}
          <CockpitRunView id={selectedRunId} />
        </>}

    {/* ---- Footer strip ---- */}
    <div className="ck-footer">
      <span>Intraday exit: start 15:10, fully flat target 15:15 IST</span>
      <span>Automatic risk veto: monetary stop, boundary breach, hard square-off</span>
      <span>Entry: manual approval only</span>
    </div>

    {/* ---- Build Position popup overlay ---- */}
    {builderOpen && sel && <BuildPopup key={sel.key} s={sel} o={o!} onClose={() => setBuilderOpen(false)}
      onOpened={run => { set('run', run.id); setBuilderOpen(false); }} />}
  </div>;
}

/* ============ Research cards ============ */
function ResearchSection({ o, open, onToggle }: { o: Overview; open: boolean; onToggle: () => void }) {
  const m = o.market;
  const intra = m.regime.intraday;
  return <section className="ck-research" aria-label="Research context">
    <div className="ck-research-head">
      <h2>Research &amp; context</h2>
      <span className="lbl">{o.trading_dte ?? '?'} DTE · same-time comparison</span>
      <span style={{ flex: 1 }} />
      <button className="btn sm" onClick={onToggle}>{open ? 'Collapse ▴' : 'Expand ▾'}</button>
    </div>
    {open && <div className="ck-research-grid">
      {/* Card 1: ATM straddle premium vs history */}
      <div className="panel ck-rcard">
        <div className="ck-rcard-head"><span>ATM straddle premium</span><span className="tag b">1</span></div>
        <div className="ck-rcard-metric">{m.premium ? `${ordinal(m.premium.percentile_rank)} pct` : '—'}</div>
        <div className="ck-rcard-val num">{m.premium ? num(m.premium.current_pct, 2) + '% of spot' : '—'}</div>
        <div className="ck-rcard-detail">vs {m.premium?.window || '1Y'} history{m.premium && m.premium.percentile_rank >= 70 ? ' · Elevated' : m.premium && m.premium.percentile_rank <= 30 ? ' · Low' : ''}</div>
      </div>
      {/* Card 2: Regime / Direction */}
      <div className="panel ck-rcard">
        <div className="ck-rcard-head"><span>Regime · next 2–4h</span><span className="tag">2</span></div>
        <div className="ck-rcard-metric">{intra ? words(intra.direction) : '—'}</div>
        {intra && <div className="ck-rcard-val">{words(intra.conviction)} · Vol {words(intra.volatility_level).toLowerCase()}</div>}
        <div className="ck-rcard-detail">{intra?.volatility_trend ? 'Volatility ' + words(intra.volatility_trend).toLowerCase() : 'Not assessed yet'}</div>
      </div>
      {/* Card 3: Active patterns */}
      <div className="panel ck-rcard">
        <div className="ck-rcard-head"><span>Straddle patterns</span><span className="tag">3</span></div>
        <div className={'ck-rcard-metric' + (m.active_patterns.length ? ' warn-t' : ' up')}>{m.active_patterns.length ? m.active_patterns.length + ' active' : 'None'}</div>
        {m.active_patterns.length > 0 && <div className="ck-rcard-val warn-t">{m.active_patterns.map(p => words(p.pattern)).join(', ')}</div>}
        <div className="ck-rcard-detail">{m.active_patterns.length ? m.active_patterns.map(p => p.urgency.toLowerCase()).join(', ') : 'No threat patterns detected'}</div>
      </div>
      {/* Card 4: Indicators summary */}
      <div className="panel ck-rcard">
        <div className="ck-rcard-head"><span>Indicators (5m)</span><NavLink to={'/markets' + (o.index !== 'NIFTY' ? '?index=' + o.index : '')} className="btn sm" style={{ marginLeft: 'auto', padding: '0 6px', minHeight: 22, fontSize: 11 }}>Details</NavLink></div>
        <IndicatorSummary panel={o.indicators} />
      </div>
    </div>}
  </section>;
}

function IndicatorSummary({ panel }: { panel?: Panel }) {
  if (!panel || !panel.items.length) return <div className="ck-rcard-detail muted">{panel?.reason || 'Not computed yet'}</div>;
  const by = Object.fromEntries(panel.items.map(i => [i.key, i]));
  return <div className="ck-ind-grid">
    {panel.items.slice(0, 6).map(i => <div key={i.key} className="ck-ind">
      <span className="lbl">{i.label}</span>
      <span className="num" style={{ fontWeight: 600 }}>{i.value == null ? '—' : num(i.value, ['pcr', 'bollinger', 'vix'].includes(i.key) ? 2 : 1)}</span>
      {i.signal && <span className={'sig ' + (i.tone || 'neutral')} style={{ fontSize: 10 }}>{i.signal}</span>}
    </div>)}
  </div>;
}

/* ============ Active position view ============ */
function CockpitRunView({ id }: { id: string }) {
  const client = useQueryClient();
  const q = useQuery({ queryKey: ['run', id], queryFn: () => get<RunDetail>('execution/runs/' + id), refetchInterval: 5000 });
  const [checked, setChecked] = React.useState<Set<string>>(new Set());
  const [error, setError] = React.useState(''); const [busy, setBusy] = React.useState(false);
  const [pick, setPick] = React.useState(0); const [dismissed, setDismissed] = React.useState<string[]>([]);
  const [chartsOpen, setChartsOpen] = React.useState(false);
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
  const pending = run.exit?.stop_loss_rupees != null ? [] : run.events.filter(e => e.kind === 'ACTION' && e.status === 'PENDING' && !e.confirm_loss);
  const sugg = run.suggestions.filter(s => !dismissed.includes(s.source));
  const top = sugg[Math.min(pick, Math.max(0, sugg.length - 1))];
  const t = run.totals;
  const exit = run.exit;
  const dynamicStop = exit?.stop_loss_rupees;
  const net = t.net_pnl_rupees;
  const stopBuffer = dynamicStop != null && net != null ? dynamicStop + net : null;
  const freshPair = openLegs.length === 2 && new Set(openLegs.map(l => l.option_type)).size === 2 &&
    openLegs.every(l => l.side === 'SELL' && l.quote_status === 'LIVE' && l.ltp != null && l.quantity > 0);
  const showPremiumEstimate = dynamicStop != null && freshPair && stopBuffer != null && stopBuffer > 0 && !exit?.leg_advisory?.flattening;

  return <>
    {/* Position header */}
    <section className={'panel ck-position' + (real ? ' realb' : '')} aria-label="Active position">
      <div className="ck-pos-header">
        <div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            <h2 style={{ margin: 0, fontSize: 15 }}>{stratName(run.strategy)} · {run.index_symbol} {shortExpiry(run.expiry)}</h2>
            <span className={'tag' + (real ? ' real' : run.mode === 'REPLAY' ? ' replay' : '')}>{real ? 'REAL · ZERODHA' : run.mode === 'REPLAY' ? 'REPLAY' : 'PAPER'}</span>
            {run.auto_supported && <div className="seg sm" role="group" aria-label="Adjustment mode">{run.adjust_modes.map(m => <button key={m} disabled={busy} className={m === mode ? 'on' : ''}
              onClick={() => call(`execution/runs/${id}/mode`, 'PUT', { adjust_mode: m })}>{m === 'MANUAL' ? 'Manual' : m === 'AUTO' ? 'Auto' : 'Confirm'}</button>)}</div>}
            {run.strategy === 'DOUBLE_DIAGONAL' && <NavLink className="btn sm" to={'/diagonal?run=' + run.id}>Multi-week dashboard</NavLink>}
          </div>
          <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>Opened {ist(run.opened_at)} · spot {num(run.spot, 1)} · entry credit {rs(t.entry_credit_rupees)} · adj {t.adjustments} / {run.config.max_adjustments ?? 3}
            {run.config.margin_blocked ? ` · margin ${rs(run.config.margin_blocked)}` : ''}</div>
        </div>
        <div className="ck-pos-right">
          <div className="ck-net"><span className="lbl">Net if closed now · incl. charges</span>
            <strong className={'num ' + tone(t.net_pnl_rupees ?? t.partial_net_pnl_rupees)} style={{ fontSize: 22 }}>{rs(t.net_pnl_rupees ?? t.partial_net_pnl_rupees, true)}</strong></div>
          <button className="btn danger" disabled={busy || openLegs.length === 0} onClick={() => call(`execution/runs/${id}/close`, 'POST')}>Exit entire position</button>
        </div>
      </div>

      {dynamicStop != null && <div className="ck-stop-summary" aria-label="Dynamic Cutter exit distances">
        <div><span className="lbl">Whole-position loss stop</span><strong className="num">{rs(dynamicStop)} net loss</strong>
          <span className={stopBuffer != null && stopBuffer <= 0 ? 'warn-t' : 'lbl'}>{stopBuffer == null ? 'Net P&L unavailable' :
            stopBuffer < 0 ? 'Stop breached' : stopBuffer === 0 ? 'At threshold · closes on a larger loss' : `${rs2(stopBuffer)} to threshold`}</span></div>
        <div><span className="lbl">Profit booking floor</span><strong className="num">{exit?.floor != null ? rs(exit.floor) : 'Waiting to arm'}</strong>
          {exit?.floor != null && net != null && <span className="lbl">{net <= 0 ? 'Requires positive net profit' :
            net < exit.floor ? 'Floor breached' : `${rs(net - exit.floor)} to floor`}</span>}</div>
        <div><span className="lbl">Scheduled exit</span><strong className="num">{exit?.times.square_off} IST</strong>
          <span className="lbl">Whole-position square-off</span></div>
      </div>}

      {/* Leg table */}
      <div className="tscroll"><table className="t">
        <thead><tr><th><input type="checkbox" aria-label="Select all open legs" checked={all} onChange={() => setChecked(all ? new Set() : new Set(openLegs.map(l => l.id)))} /></th>
          <th className="l">Instrument / strike</th><th>Side</th><th>Qty</th><th>Entry</th><th>Current</th><th>P&amp;L (pts)</th><th>P&amp;L (₹)</th><th>Charges</th>
          {dynamicStop != null && <th className="l">Cut signal · advisory</th>}</tr></thead>
        <tbody>{run.legs.map(l => <tr key={l.id} className={l.status === 'CLOSED' ? 'closed' : ''}>
          <td>{l.status === 'OPEN' ? <input type="checkbox" aria-label={'Select ' + l.tradingsymbol} checked={checked.has(l.id)} onChange={() => toggle(l.id)} /> : <span className="lbl">closed</span>}</td>
          <td className="l"><b>{contract(l.tradingsymbol, l.strike, l.option_type)}</b><small>{l.opened_by === 'ENTRY' ? 'entry' : words(l.opened_by)} {ist(l.entry_at)}</small></td>
          <td><span className={'tag ' + (l.side === 'SELL' ? 's' : 'b')}>{l.side}</span></td><td className="num">{l.quantity}</td><td className="num">{num(l.entry_price)}</td>
          <td className="num">{num(l.status === 'CLOSED' ? l.exit_price : l.ltp)}{l.status === 'OPEN' && l.quote_status !== 'LIVE' && <small>{words(l.quote_status)}</small>}</td>
          <td className={'num ' + tone(l.pnl_points)}>{pts(l.pnl_points)}</td><td className={'num ' + tone(l.pnl_rupees)}>{rs(l.pnl_rupees, true)}</td>
          <td className="num muted">{l.entry_charges == null ? '—' : '−' + rs((l.entry_charges || 0) + (l.exit_charges || 0))}</td>
          {dynamicStop != null && exit && <td className="l ck-cut-distance"><LegCutDistance leg={l} exit={exit} />
            {showPremiumEstimate && l.status === 'OPEN' && l.ltp != null && <small>≈{num(l.ltp + stopBuffer / l.quantity)} premium at loss stop</small>}
          </td>}</tr>)}</tbody>
        <tfoot>
          <tr><td></td><td className="l">Gross</td><td></td><td></td><td></td><td></td><td></td>
            <td className={'num ' + tone(t.pnl_rupees ?? t.partial_pnl_rupees)}>{rs(t.pnl_rupees ?? t.partial_pnl_rupees, true)}{!t.complete && <small>partial</small>}</td>
            <td className="num muted">−{rs(t.charges_paid_rupees)}</td>{dynamicStop != null && <td />}</tr>
          <tr><td></td><td className="l">Net <span className="lbl">(incl. est. exit {rs(t.est_exit_charges_rupees)})</span></td><td></td><td></td><td></td><td></td><td></td>
            <td className={'num ' + tone(t.net_pnl_rupees ?? t.partial_net_pnl_rupees)} style={{ fontSize: 14 }}>{rs(t.net_pnl_rupees ?? t.partial_net_pnl_rupees, true)}</td><td></td>{dynamicStop != null && <td />}</tr>
        </tfoot>
      </table></div>
      {dynamicStop != null && <p className="ck-stop-note muted">The cut score flags a leg for review. Automatic stops close the whole position.
        {showPremiumEstimate && ' Each premium estimate holds the other leg’s price and estimated charges fixed.'}</p>}

      {error && <div className="alert" style={{ marginTop: 12 }}>{error}</div>}
      <div className="foot">
        <span className="note">{real ? 'Closing a Real position sends Kite orders.' : 'Paper exits fill at bid/ask with real charges.'}</span>
        <button className="btn" disabled={busy || checked.size === 0} onClick={() => call(`execution/runs/${id}/legs/close`, 'POST', { leg_ids: [...checked] })}>{busy && real ? 'Placing…' : `Close selected (${checked.size})`}</button>
      </div>
    </section>

    {/* ---- PBS / Exit + Health panels side by side ---- */}
    <div className="ck-panels">
      {run.pbs && <PbsPanel pbs={run.pbs} />}
      <ExitPanel run={run} />
      <HealthPanel run={run} />
    </div>

    {/* ---- Pending confirmations ---- */}
    {pending.map(e => <section key={e.id} className="panel warnb"><div className="ph"><h2>Awaiting confirmation · {words(e.pattern)}</h2><span className="tag warn">{ist(e.at)}</span></div>
      <p className="muted" style={{ padding: '10px 16px 0', fontSize: 12 }}>{e.title} · est. {rs(e.est_net_cash_rupees, true)}</p>
      <div className="foot" style={{ borderTop: 0 }}><button className="btn" disabled={busy} onClick={() => call(`execution/runs/${id}/actions/${e.id}/reject`, 'POST')}>Reject</button>
        <button className={'btn ' + (real ? 'real' : 'pri')} disabled={busy} onClick={() => call(`execution/runs/${id}/actions/${e.id}/confirm`, 'POST')}>Confirm &amp; {real ? 'send to Kite' : 'fill'}</button></div></section>)}

    {/* ---- Suggestion card ---- */}
    {run.adjustable && top && <SuggestionCard key={top.source} s={top} busy={busy} real={real}
      onDismiss={() => { setDismissed(d => [...d, top.source]); setPick(0); }}
      onRun={items => call(`execution/runs/${id}/apply`, 'POST', { items, source: 'SUGGESTION:' + top.source })} />}
    {sugg.length > 1 && <section className="panel"><div className="ph"><h2>Other adjustment options</h2></div><div className="opts">
      {sugg.map((s, i) => s === top ? null : <button key={s.source + i} className="opt" onClick={() => setPick(i)}><span>{s.title}</span><span className={'num ' + tone(s.net_cash_rupees)}>{rs(s.net_cash_rupees, true)}</span></button>)}
    </div></section>}

    {/* ---- Orders / Activity (collapsible) ---- */}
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
    </section>
  </>;
}

/* ============ PBS boundaries panel ============ */
function PbsPanel({ pbs }: { pbs: PbsView }) {
  const breached = !!pbs.breach;
  return <section className="panel" aria-label="PBS boundaries">
    <div className="ph"><h2>Boundaries</h2><span className={'tag' + (breached ? ' warn' : ' b')}>{pbs.stage}{breached ? ' · BREACHED ' + pbs.breach : ''}</span></div>
    <div className="ck-health">
      <div className="ck-health-metric"><span className="lbl">Lower</span><strong className="num">{num(pbs.lower, 2)}</strong><small className="muted">↕ {num(pbs.to_lower, 2)}</small></div>
      <div className="ck-health-metric"><span className="lbl">Upper</span><strong className="num">{num(pbs.upper, 2)}</strong><small className="muted">↕ {num(pbs.to_upper, 2)}</small></div>
      <div className="ck-health-metric"><span className="lbl">Entry spot</span><strong className="num">{num(pbs.entry_spot, 2)}</strong></div>
      <div className="ck-health-metric"><span className="lbl">Combined prem.</span><strong className="num">{num(pbs.combined_premium, 2)}</strong></div>
      <div className="ck-health-metric"><span className="lbl">P&amp;L pts</span><strong className={'num ' + tone(pbs.net_pnl_points)}>{pts(pbs.net_pnl_points)}</strong></div>
      <div className="ck-health-metric"><span className="lbl">Profit %</span><strong className={'num ' + tone(pbs.profit_pct)}>{pbs.profit_pct != null ? num(pbs.profit_pct, 1) + '%' : '—'}</strong></div>
    </div>
    <div className="ck-health-notes">
      {pbs.next_milestone && <div className="ck-insight"><span className="ck-insight-icon">▶</span><span>Next milestone: {pbs.next_milestone.label} (need {num(pbs.next_milestone.profit_needed)} pts)</span></div>}
      <div className="ck-insight"><span className="ck-insight-icon">{pbs.milestones_hit.length ? '✓' : '○'}</span><span>Milestones hit: {pbs.milestones_hit.length ? pbs.milestones_hit.join(', ') : 'none yet'}</span></div>
    </div>
  </section>;
}

/* ============ Position health panel ============ */
function HealthPanel({ run }: { run: RunDetail }) {
  const t = run.totals;
  const creditPct = t.pnl_pct_of_credit;
  const net = t.net_pnl_rupees ?? t.partial_net_pnl_rupees;
  const profitable = net > 0;
  return <section className="panel" aria-label="Position health">
    <div className="ph"><h2>Position health</h2><span className="tag">{profitable ? 'PROFITABLE' : 'DRAWDOWN'}</span></div>
    <div className="ck-health">
      <div className="ck-health-metric"><span className="lbl">Profit % of credit</span><strong className={'num ' + tone(creditPct)}>{creditPct != null ? (creditPct > 0 ? '+' : '') + num(creditPct, 1) + '%' : '—'}</strong></div>
      <div className="ck-health-metric"><span className="lbl">Net P&amp;L</span><strong className={'num ' + tone(net)}>{rs(net, true)}</strong></div>
      <div className="ck-health-metric"><span className="lbl">Gross P&amp;L</span><strong className={'num ' + tone(t.pnl_rupees)}>{rs(t.pnl_rupees ?? t.partial_pnl_rupees, true)}</strong></div>
    </div>
    <div className="ck-health-notes">
      <div className="ck-insight"><span className="ck-insight-icon">i</span><span>Open legs: {t.open_legs} · Closed: {t.closed_legs} · Adjustments: {t.adjustments}</span></div>
      <div className="ck-insight"><span className="ck-insight-icon green">✓</span><span>Risk engine overrides research. Square-off starts 15:10; flat before 15:15 IST.</span></div>
    </div>
  </section>;
}

/* ============ Build Position popup ============ */
function BuildPopup(props: { s: Strategy; o: Overview; onClose: () => void; onOpened: (run: Run) => void }) {
  const { s, o, onClose, onOpened } = props;
  if (s.key !== PBS) return <StandardBuildPopup {...props} />;
  return <div className="ck-backdrop" onClick={e => { if (e.target === e.currentTarget) onClose(); }}>
    <div className={'ck-modal' + (o.execution.mode === 'LIVE' ? ' realb' : '')} role="dialog" aria-modal="true" aria-label={s.name}
      onKeyDown={e => { if (e.key === 'Escape') onClose(); }}>
      <div className="ph"><h2>{s.name}</h2><button className="btn sm" aria-label="Close" autoFocus onClick={onClose}>✕</button></div>
      <div className="ck-modal-body"><PbsEntryTicket o={o} onOpened={onOpened} /></div>
    </div>
  </div>;
}

function StandardBuildPopup({ s, o, onClose, onOpened }: { s: Strategy; o: Overview; onClose: () => void; onOpened: (run: Run) => void }) {
  const client = useQueryClient();
  const live = o.execution.mode === 'LIVE';
  const dynamic = s.key === 'DYNAMIC_LEG_CUTTING', condor = s.key === 'IRON_CONDOR';
  const [maxLoss, setMaxLoss] = React.useState(5000);
  const legAt = (action: string, kind: string) => s.preview.legs.find(l => l.action === action && l.option_type === kind)?.strike ?? 0;
  const [picks, setPicks] = React.useState({ sell_ce: legAt('SELL', 'CE'), buy_ce: legAt('BUY', 'CE'), sell_pe: legAt('SELL', 'PE'), buy_pe: legAt('BUY', 'PE') });
  const custom = condor && (picks.sell_ce !== legAt('SELL', 'CE') || picks.buy_ce !== legAt('BUY', 'CE') || picks.sell_pe !== legAt('SELL', 'PE') || picks.buy_pe !== legAt('BUY', 'PE'));
  const cq = useQuery({ queryKey: ['condor', o.index, o.expiry, o.lots, picks], enabled: custom && !!o.expiry, refetchInterval: 10000,
    queryFn: () => get<Preview>(`strategy-lab/condor?index=${o.index}&expiry=${o.expiry}&lots=${o.lots}&sell_ce=${picks.sell_ce}&buy_ce=${picks.buy_ce}&sell_pe=${picks.sell_pe}&buy_pe=${picks.buy_pe}`) });
  const [armed, setArmed] = React.useState(false); const [busy, setBusy] = React.useState(false); const [error, setError] = React.useState('');
  const p: Preview = custom && cq.data ? cq.data : s.preview;
  const m = p.margin, ch = p.charges?.entry;
  const strikeList = s.preview.strikes || [];
  const marginOk = m?.margin?.status === 'OK';
  const afterCharges = p.credit_rupees != null && ch ? p.credit_rupees - ch.total : null;
  const orders = p.legs.length;

  async function go() {
    if (live && !armed) { setArmed(true); return; }
    setBusy(true); setError(''); setArmed(false);
    try {
      const run = await act<Run>('strategy-lab/execute', 'POST', { strategy: s.key, index: o.index, expiry: o.expiry, lots: o.lots,
        max_loss: dynamic ? p.max_loss_rupees : maxLoss || null, adjust_mode: 'MANUAL', ...(condor ? picks : {}) });
      await invalidateAll(client);
      onOpened(run);
    } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }

  React.useEffect(() => {
    const esc = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose(); };
    window.addEventListener('keydown', esc);
    return () => window.removeEventListener('keydown', esc);
  }, [onClose]);

  return <div className="ck-backdrop" onClick={e => { if (e.target === e.currentTarget) onClose(); }}>
    <div className={'ck-modal' + (live ? ' realb' : '')} role="dialog" aria-modal="true">
      <div className="ph"><div>
        <div className="lbl" style={{ marginBottom: 4 }}>Build position · {live ? 'Real · Zerodha' : 'Paper'}</div>
        <h2 style={{ margin: 0 }}>{s.name}</h2></div>
        <button className="btn sm" onClick={onClose}>✕</button></div>

      <div className="ck-modal-body">
        {/* Legs */}
        <div className="lbl" style={{ padding: '0 0 6px' }}>Legs</div>
        <div className="tscroll"><table className="t">
          <thead><tr><th>Leg</th><th className="l">Contract</th><th>Qty</th><th>Price</th></tr></thead>
          <tbody>{[...p.legs].sort((a, b) => (a.action === 'BUY' ? 0 : 1) - (b.action === 'BUY' ? 0 : 1)).map((l, i) => <tr key={i}>
            <td><span className={'tag ' + (l.action === 'SELL' ? 's' : 'b')}>{l.action}</span></td><td className="l">{contract(l.tradingsymbol, l.strike, l.option_type)}</td>
            <td className="num">{l.quantity ?? '—'}</td><td className="num">{num(l.price ?? l.indicative_price)}{l.quote_status !== 'LIVE' && <small>{words(l.quote_status)}</small>}</td></tr>)}</tbody>
        </table></div>

        {/* Cost summary */}
        <dl className="kvgrid" style={{ padding: '10px 0' }}>
          <div><dt className="lbl">Net credit</dt><dd className="num up">{rs(p.credit_rupees, true)}</dd></div>
          <div><dt className="lbl">{dynamic ? 'Position loss stop' : 'Max loss'}</dt><dd className="num">{p.max_loss_rupees != null ? rs(p.max_loss_rupees) : dynamic ? '—' : 'Unlimited'}</dd></div>
          <div><dt className="lbl">Margin (Kite basket)</dt><dd className="num">{marginOk ? rs(m!.margin!.required_rupees) : m ? words(m.margin?.status || m.status) : '—'}</dd></div>
          <div><dt className="lbl">Funds after</dt><dd className={'num' + (m?.sufficient === false ? ' dn' : '')}>{marginOk && m?.available_rupees != null ? rs(m.available_rupees - m.margin!.required_rupees) : '—'}</dd></div>
        </dl>

        {ch && <div className="chargebox">
          <div className="r"><span className="lbl">Entry charges</span><span className="num">−{rs2(ch.total)}</span></div>
          <div className="r t"><span className="lbl">Credit after charges</span><span className="num up" style={{ fontWeight: 600 }}>{rs(afterCharges, true)}</span></div>
        </div>}

        {dynamic ? <p className="muted">Whole-position exits use the {rs(p.max_loss_rupees)} net-loss stop, the 40% profit trail, and the 15:15 IST square-off.</p> :
        <div className="formrow" style={{ padding: '10px 0' }}>
          <label className="lbl">Max loss exit (₹)<input className="num" type="number" step={500} min={0} value={maxLoss} onChange={e => setMaxLoss(Number(e.target.value))} /></label>
        </div>}

        {condor && <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}><div className="lbl">Condor strikes</div>
          <div className="cpick">{([['buy_ce', 'Buy CE (wing)'], ['sell_ce', 'Sell CE'], ['sell_pe', 'Sell PE'], ['buy_pe', 'Buy PE (wing)']] as const).map(([k, label]) =>
            <label key={k} className="lbl">{label}<select value={picks[k]} onChange={e => setPicks(x => ({ ...x, [k]: Number(e.target.value) }))}>
              {strikeList.map(v => <option key={v} value={v}>{num(v, 0)}{v === p.atm ? ' · ATM' : ''}</option>)}</select></label>)}</div>
          {custom && <button className="btn sm" style={{ alignSelf: 'flex-start' }} onClick={() => setPicks({ sell_ce: legAt('SELL', 'CE'), buy_ce: legAt('BUY', 'CE'), sell_pe: legAt('SELL', 'PE'), buy_pe: legAt('BUY', 'PE') })}>Reset to defaults</button>}
          {custom && p.status !== 'OK' && <div className="alert w">{explain(p.status)}</div>}
        </div>}

        {!o.execution.can_execute && <div className="alert w">Cannot place now: {o.execution.blockers.map(explain).join(' ')}</div>}
        {m?.sufficient === false && <div className="alert w">Short by {rs(m.shortfall_rupees)} incl. {m.buffer_pct}% buffer</div>}
        {live && armed && <div className="alert">This sends {orders} real order{orders === 1 ? '' : 's'} to Zerodha, hedges first. Press again to confirm.</div>}
        {error && <div className="alert">{error}</div>}
      </div>

      <div className="foot">
        <span className="note">{live ? 'Kite LIMIT orders, hedges first.' : 'Paper fills at bid/ask with real charges.'}</span>
        {armed && <button className="btn" onClick={() => setArmed(false)}>Back</button>}
        <button className={'btn wide ' + (live ? 'real' : 'pri')} style={{ maxWidth: 300 }} disabled={busy || !o.execution.can_execute || m?.sufficient === false || !p.legs.length || (custom && (cq.isFetching && !cq.data || p.status !== 'OK'))} onClick={go}>
          {busy ? (live ? 'Placing orders…' : 'Filling…') : live ? (armed ? `Confirm ${orders} real orders` : `Place ${orders} orders · Real`) : `Place ${orders} orders · Paper`}</button>
      </div>
    </div>
  </div>;
}

/* ============ Suggestion card (reused from positions) ============ */
function SuggestionCard({ s, busy, real, onRun, onDismiss }: { s: Suggestion; busy: boolean; real: boolean; onRun: (items: ApplyItem[]) => void; onDismiss: () => void }) {
  const [on, setOn] = React.useState<boolean[]>(s.items.map(() => true));
  const chosen = s.items.filter((_, i) => on[i]);
  const net = chosen.every(i => i.est_cash_rupees != null) ? chosen.reduce((a, i) => a + (i.est_cash_rupees || 0), 0) : null;
  const toApply = (list: Item[]) => list.map(({ close_leg_id, action, option_type, strike, lots }): ApplyItem => close_leg_id ? { close_leg_id } : { action, option_type, strike, lots });
  return <section className={'panel' + (s.kind === 'PATTERN' ? ' warnb' : '')}>
    <div className="ph"><h2>{s.title}</h2>{s.urgency ? <span className="tag warn">{s.urgency}</span> : <span className="tag">OPTION</span>}</div>
    <p className="muted" style={{ padding: '10px 16px 0', fontSize: 12, lineHeight: 1.5 }}>{s.reason} <em>Risk: {s.risk}</em></p>
    <div className="tscroll"><table className="t"><thead><tr><th></th><th className="l">Order</th><th>Qty</th><th>Est. ₹</th></tr></thead>
      <tbody>{s.items.map((it, i) => <tr key={i}><td><input type="checkbox" checked={on[i]} onChange={() => setOn(o => o.map((v, j) => j === i ? !v : v))} /></td>
        <td className="l"><span className={'tag ' + (it.action === 'SELL' ? 's' : 'b')}>{it.action}</span> {contract(it.tradingsymbol, it.strike, it.option_type)} {it.close_leg_id && <span className="muted">close</span>}</td>
        <td className="num">{it.quantity ?? '—'}</td><td className={'num ' + tone(it.est_cash_rupees)}>{rs(it.est_cash_rupees, true)}</td></tr>)}</tbody>
      <tfoot><tr><td></td><td className="l">Net</td><td></td><td className={'num ' + tone(net)}>{rs(net, true)}</td></tr></tfoot></table></div>
    <div className="foot" style={{ borderTop: 0 }}><button className="btn" onClick={onDismiss}>Dismiss</button>
      <button className={'btn ' + (s.source === 'CLOSE_ALL' ? 'danger' : real ? 'real' : 'pri')} disabled={busy || chosen.length === 0} onClick={() => onRun(toApply(chosen))}>Execute {chosen.length} order{chosen.length === 1 ? '' : 's'}{real ? ' at Kite' : ''}</button></div>
  </section>;
}
