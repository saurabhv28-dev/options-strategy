// Double diagonal: monthly hedges + weekly premium selling. Paper only until its risk and margin figures are validated.
import React from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useSearchParams } from 'react-router-dom';
import { ResponsiveContainer, LineChart, Line, XAxis, YAxis, CartesianGrid, Tooltip, ReferenceLine, Legend } from 'recharts';
import { act, explain, get, invalidateAll, ist, istDate, num, rs, shortExpiry, tone, words, type Afford, type Charges, type Event, type Item, type Leg, type Suggestion } from './api';

type Expiry = { expiry: string; trading_dte: number | null; expiry_family: string | null };
type DLeg = { role: string; action: string; option_type: string; strike: number; expiry: string; lots: number; quantity: number | null; price: number | null; bid: number | null; ask: number | null;
  quote_status: string; est_cash_rupees: number | null };
type Greeks = { delta_rupees_per_point: number; theta_rupees_per_day: number; vega_rupees_per_vol_point: number };
type Stress = { move_pct: number; spot: number; pnl_rupees: number; pnl_vol_shock_rupees: number };
type Gap = { gap_pct: number; down_rupees: number; up_rupees: number; worst_rupees: number; basis: string };
type CurveRow = { move_pct: number; spot: number; pnl_rupees: number; pnl_iv_down_rupees: number; cycle_net_rupees?: number; cycle_net_iv_down_rupees?: number };
type Coverage = { verdict: string; min_recovered?: number; loss_bounded?: boolean; worst_at_weekly_expiry_rupees?: number; rows?: { move_pct: number; shorts_alone_rupees: number; hedged_rupees: number; recovered: number | null }[]; note?: string };
type Economics = { hedge_value_rupees: number; weekly_credit_rupees: number; costs_rupees: number; hedge_decay_to_weekly_rupees?: number; short_decay_if_unchanged_rupees?: number; carry_ratio?: number | null;
  pnl_if_unchanged_rupees?: number; one_sd_points?: number; pnl_one_sd_up_rupees?: number; pnl_one_sd_down_rupees?: number; expected_at_implied_rupees?: number | null; expected_if_calmer_rupees?: number | null; note?: string };
type Fit = { score: number | null; label: string | null; factors: { key: string; label: string; weight: number; score: number | null; note: string; status: string }[]; note?: string };
type IV = { strike: number; kind: string; expiry: string; side: string; iv: number; iv_source: string };
type Setup = { status: string; index: string; mode: string; paper_only: boolean; spot?: number; expiries: Expiry[]; weekly_expiry: string | null; hedge_expiry: string | null; weekly_strikes?: number[]; hedge_strikes?: number[];
  defaults?: Record<string, number>; selection?: Record<string, number | string>; legs: DLeg[]; lot_size?: number; errors: string[]; warnings: string[]; hedge_cost_rupees?: number; weekly_credit_rupees?: number; net_cash_rupees?: number;
  charges?: Charges; liquidity?: { leg: string; spread_pct: number | null; flags: string[] }[]; costs_rupees?: number; greeks?: Greeks; stress?: Stress[]; gap?: Gap; curve?: CurveRow[]; coverage?: Coverage; economics?: Economics;
  term?: { ratio: number | null; weekly_iv: number | null; hedge_iv: number | null }; iv?: IV[]; fit?: Fit; margin?: Afford; suggested_max_loss?: number; blockers?: string[]; can_execute?: boolean; rules?: Record<string, unknown> };
type Cycle = { cycle: number; weekly_expiry: string; status: string; credit_rupees: number; realized_rupees: number; open_rupees: number; charges_rupees: number; net_rupees: number; kept_pct: number | null; closed_by: string[];
  legs: { id: string; side: string; option_type: string; strike: number; lots: number; entry: number; exit: number | null; ltp: number | null; status: string; closed_by: string | null }[] };
type Risk = { spot: number; greeks: Greeks; gap: Gap; stress: Stress[]; coverage: Coverage; economics: Economics; curve: CurveRow[]; capture: number | null; tested: string[]; target_pct: number; pressure: boolean;
  hedge_dte: number | null; hedge_cost: number; hedge_value: number; hedge_left: number | null; hedge_iv_drop: number | null; overnight_limit: number; overnight_breach: boolean; overnight_after: string; shorts_open: number; iv: IV[] };
type DView = { hedge_expiry: string; hedge_dte: number | null; weekly_expiry: string | null; cycle: number; manage: string; max_loss: number; overnight_limit: number; weekly_target_pct: number; short_stop_mult: number;
  hedges: { id: string; option_type: string; strike: number; lots: number; entry: number; ltp: number | null; status: string; pnl_rupees: number | null }[]; cycles: Cycle[];
  totals: { hedge_cost_rupees: number; hedge_pnl_rupees: number; weekly_premium_sold_rupees: number; weekly_pnl_rupees: number; realized_rupees: number; unrealized_rupees: number; charges_rupees: number;
    est_exit_charges_rupees: number | null; net_rupees: number | null; max_loss_used_pct: number | null; margin_blocked_rupees: number | null };
  risk: Risk | null; rules: Record<string, string> };
type DSuggestion = Suggestion & { roll?: { weekly_expiry: string; sell_ce: number | null; sell_pe: number | null; lots: number } };
type DDetail = { run: { id: string; status: string; mode: string; index_symbol: string; opened_at: string; closed_at: string | null; spot: number | null; legs: (Leg & { expiry: string; closed_by?: string | null })[] };
  diagonal: DView; suggestions: DSuggestion[]; events: Event[] };
type RunRow = { id: string; strategy: string; index_symbol: string; expiry: string; status: string; totals: { net_pnl_rupees: number | null; partial_net_pnl_rupees?: number | null } };
type Replay = { status: string; reasons?: string[]; note?: string; sessions?: string[]; entered_at?: string; ended_at?: string; credit_rupees?: number; hedge_cost_rupees?: number; charges_rupees?: number; net_rupees?: number;
  weekly_rupees?: number; hedge_rupees?: number; worst_rupees?: number; best_rupees?: number; events?: { minute: string; rule: string; legs: string[]; net_rupees: number }[]; path?: { minute: string; net_rupees: number }[] };

const KEYS = ['buy_ce', 'sell_ce', 'sell_pe', 'buy_pe'] as const;
type K = typeof KEYS[number];
const LEG_LABEL: Record<K, string> = { buy_ce: 'Buy CE · monthly hedge', sell_ce: 'Sell CE · weekly', sell_pe: 'Sell PE · weekly', buy_pe: 'Buy PE · monthly hedge' };
const say = explain;
const VERDICT: Record<string, string> = { ADEQUATE: 'up', PARTIAL: 'warn-t', WEAK: 'dn', NO_SHORTS: 'muted' };
const RULE_NAME: Record<string, string> = { 'DD:SHORT_STOP': 'Short stop', 'DD:WEEKLY_TARGET': 'Weekly target', 'DD:OVERNIGHT': 'Overnight limit', 'DD:EXPIRY_DAY': 'Hedge expiry day',
  'DD:EXPIRY_CLOSE': 'Weekly expiry 3:15 PM', STOP_LOSS: 'Max loss', 'DD:WEEKLY': 'Weekly sold', EXPIRY_SETTLED: 'Expiry settlement' };
const rule = (c: string | null | undefined) => !c ? '—' : RULE_NAME[c] || (c.startsWith('SUGGESTION:') ? words(c.slice(11)) : words(c));

export function DiagonalPage() {
  const [params, setParams] = useSearchParams();
  const runs = useQuery({ queryKey: ['runs', 'OPEN'], queryFn: () => get<{ runs: RunRow[] }>('execution/runs?status=OPEN'), refetchInterval: 5000 });
  const open = (runs.data?.runs || []).filter(r => r.strategy === 'DOUBLE_DIAGONAL');
  const sel = params.get('run');
  const view = sel === 'new' ? null : sel && open.some(r => r.id === sel) ? sel : null;
  const pick = (id: string | null) => setParams(p => { if (id) p.set('run', id); else p.delete('run'); return p; });
  return <div className="page2">
    <section className="panel pad dd-intro" aria-label="About this strategy">
      <div><h2 style={{ margin: 0 }}>Double diagonal · monthly hedges, weekly premium</h2>
        <p className="muted" style={{ margin: '6px 0 0', maxWidth: 820, lineHeight: 1.55 }}>Buy a monthly OTM call and put as protection, sell weekly OTM options closer to the money, and sell a fresh weekly each week while the hedges last.
          This is held overnight and across weeks: the 3:15 PM square-off does not apply; its own hard rules do. Faster weekly decay is not profit by itself: the hedges lose value too and a move costs money, so every figure here is after that.</p></div>
      <span className="tag">PAPER ONLY</span>
    </section>
    <div className="ptabs" role="tablist" aria-label="Double diagonal positions">
      <button role="tab" aria-selected={!view} className={'ptab' + (!view ? ' on' : '')} onClick={() => pick('new')}><b>New setup</b><span className="muted">four legs, your strikes</span></button>
      {open.map(r => <button key={r.id} role="tab" aria-selected={view === r.id} className={'ptab' + (view === r.id ? ' on' : '')} onClick={() => pick(r.id)}>
        <b>{r.index_symbol} · hedges {shortExpiry(r.expiry)}</b><span className={'num ' + tone(r.totals.net_pnl_rupees ?? r.totals.partial_net_pnl_rupees)}>{rs(r.totals.net_pnl_rupees ?? r.totals.partial_net_pnl_rupees, true)} net</span></button>)}
    </div>
    {view ? <Dashboard id={view} /> : <SetupView onPlaced={id => pick(id)} />}
  </div>;
}

// ------------------------------------------------------------ setup
function SetupView({ onPlaced }: { onPlaced: (id: string) => void }) {
  const client = useQueryClient();
  const [index, setIndex] = React.useState<'NIFTY' | 'BANKNIFTY'>('NIFTY');
  const [we, setWe] = React.useState(''); const [he, setHe] = React.useState('');
  const [strikes, setStrikes] = React.useState<Partial<Record<K, number>>>({});
  const [lots, setLots] = React.useState<Record<K, number>>({ buy_ce: 1, sell_ce: 1, sell_pe: 1, buy_pe: 1 });
  const [maxLoss, setMaxLoss] = React.useState<number | ''>(''); const [overnight, setOvernight] = React.useState<number | ''>('');
  const [manage, setManage] = React.useState<'MANUAL' | 'AUTO'>('MANUAL'); const [target, setTarget] = React.useState(60);
  const [busy, setBusy] = React.useState(false); const [error, setError] = React.useState('');
  const qs = new URLSearchParams({ index });
  if (we) qs.set('weekly_expiry', we); if (he) qs.set('hedge_expiry', he);
  KEYS.forEach(k => { if (strikes[k] != null) qs.set(k, String(strikes[k])); qs.set(k + '_lots', String(lots[k])); });
  const q = useQuery({ queryKey: ['dd-setup', qs.toString()], queryFn: () => get<Setup>('diagonal/setup?' + qs), refetchInterval: 5000, placeholderData: p => p });
  const p = q.data;
  React.useEffect(() => { setStrikes({}); }, [index, we, he]);
  React.useEffect(() => { if (p?.suggested_max_loss && maxLoss === '') setMaxLoss(p.suggested_max_loss); }, [p?.suggested_max_loss]);
  const cur = (k: K) => strikes[k] ?? (p?.selection?.[k] as number | undefined) ?? p?.defaults?.[k];
  const list = (k: K) => (k.startsWith('buy') ? p?.hedge_strikes : p?.weekly_strikes) || [];
  const spot = p?.spot;
  const ws = p?.expiries.filter(e => !p.hedge_expiry || e.expiry <= (he || p.hedge_expiry)) || [];
  const hs = p?.expiries.filter(e => e.expiry >= (we || p?.weekly_expiry || '')) || [];
  async function place() {
    setBusy(true); setError('');
    try {
      const body = { index, weekly_expiry: p?.weekly_expiry, hedge_expiry: p?.hedge_expiry, ...Object.fromEntries(KEYS.map(k => [k, cur(k)])), ...Object.fromEntries(KEYS.map(k => [k + '_lots', lots[k]])),
        max_loss: maxLoss || null, overnight_limit: overnight || null, manage, weekly_target_pct: target };
      const d = await act<DDetail>('diagonal/execute', 'POST', body);
      await invalidateAll(client); onPlaced(d.run.id);
    } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }
  const curve = (p?.curve || []).map(r => ({ spot: r.spot, move: r.move_pct, base: Math.round(r.pnl_rupees), calm: Math.round(r.pnl_iv_down_rupees) }));
  const eco = p?.economics; const cov = p?.coverage; const m = p?.margin;
  return <div className="dd-grid">
    <section className="panel" aria-label="Four-leg setup">
      <div className="ph"><h2>Setup</h2><span className="tag">PAPER</span></div>
      <div className="tk-pad">
        <div className="formrow">
          <label className="lbl">Index<select value={index} onChange={e => { setIndex(e.target.value as 'NIFTY'); setWe(''); setHe(''); }}><option>NIFTY</option><option>BANKNIFTY</option></select></label>
          <label className="lbl">Weekly expiry (shorts)<select value={we || p?.weekly_expiry || ''} onChange={e => setWe(e.target.value)}>
            {ws.map(e => <option key={e.expiry} value={e.expiry}>{shortExpiry(e.expiry)} · {e.trading_dte ?? '?'}d {e.expiry_family === 'monthly' ? '· monthly' : ''}</option>)}</select></label>
          <label className="lbl">Hedge expiry (buys)<select value={he || p?.hedge_expiry || ''} onChange={e => setHe(e.target.value)}>
            {hs.map(e => <option key={e.expiry} value={e.expiry}>{shortExpiry(e.expiry)} · {e.trading_dte ?? '?'}d {e.expiry_family === 'monthly' ? '· monthly' : ''}</option>)}</select></label>
        </div>
        <div className="lbl">Spot {num(spot, 1)} · lot size {p?.lot_size ?? '—'} · defaults: weekly shorts ~1% out, hedges ~3% out</div>
        <div className="tscroll"><table className="t dd-legs"><thead><tr><th className="l">Leg</th><th>Strike</th><th>Lots</th><th>Price</th><th>Cash</th></tr></thead>
          <tbody>{KEYS.map((k, i) => { const l = p?.legs[i]; return <tr key={k}>
            <td className="l"><span className={'tag ' + (k.startsWith('sell') ? 's' : 'b')}>{k.startsWith('sell') ? 'SELL' : 'BUY'}</span> {k.startsWith('sell') ? 'Weekly' : 'Hedge'} {k.endsWith('ce') ? 'CE' : 'PE'}<small className="muted"> {l ? shortExpiry(l.expiry) : ''}</small></td>
            <td><select aria-label={LEG_LABEL[k] + ' strike'} value={cur(k) ?? ''} onChange={e => setStrikes(s => ({ ...s, [k]: Number(e.target.value) }))}>
              {list(k).map(v => <option key={v} value={v}>{num(v, 0)}{spot ? ` (${v >= spot ? '+' : '−'}${num(Math.abs(100 * (v / spot - 1)), 1)}%)` : ''}</option>)}</select></td>
            <td><input aria-label={LEG_LABEL[k] + ' lots'} className="num" type="number" min={1} max={50} value={lots[k]} style={{ width: 56 }} onChange={e => setLots(x => ({ ...x, [k]: Math.max(1, Number(e.target.value) || 1) }))} /></td>
            <td className="num">{num(l?.price)}{l && l.quote_status !== 'LIVE' && <small>{words(l.quote_status)}</small>}</td>
            <td className={'num ' + tone(l?.est_cash_rupees)}>{rs(l?.est_cash_rupees, true)}</td></tr>; })}</tbody></table></div>
        <button className="btn sm" style={{ alignSelf: 'flex-start' }} onClick={() => { setStrikes({}); setLots({ buy_ce: 1, sell_ce: 1, sell_pe: 1, buy_pe: 1 }); }}>Reset to defaults</button>
        {(p?.errors || []).map(e => <div key={e} className="alert">{say(e)}</div>)}
        {(p?.warnings || []).map(w => <div key={w} className="alert w">{say(w)}</div>)}
      </div>
      <div className="tk-pad">
        <div className="lbl tk-h">Risk limits and management</div>
        <div className="formrow">
          <label className="lbl">Max loss, whole cycle (₹)<input className="num" type="number" step={500} min={0} value={maxLoss} onChange={e => setMaxLoss(e.target.value === '' ? '' : Number(e.target.value))} /></label>
          <label className="lbl">Overnight gap limit (₹)<input className="num" type="number" step={500} min={0} placeholder="= max loss" value={overnight} onChange={e => setOvernight(e.target.value === '' ? '' : Number(e.target.value))} /></label>
        </div>
        <div className="formrow">
          <label className="lbl">Weekly profit booking<select value={manage} onChange={e => setManage(e.target.value as 'MANUAL')}><option value="MANUAL">Suggest (I decide)</option><option value="AUTO">Automatic</option></select></label>
          <label className="lbl">Weekly target (% of credit)<input className="num" type="number" min={20} max={95} step={5} value={target} onChange={e => setTarget(Number(e.target.value))} /></label>
        </div>
        <ul className="dd-rules">
          <li>Whole run closes at the max loss, even at a loss, on its own.</li>
          <li>A weekly short is bought back at 2× its sell price.</li>
          <li>Legs expiring today close at 3:15 PM; on the hedge expiry day everything closes.</li>
          <li>From 2:50 PM, if a {p?.gap?.gap_pct ?? 2}% gap would lose more than the overnight limit, the weekly shorts close at 3:15 PM.</li>
          <li>The next weekly is sold only when you choose it.</li>
        </ul>
        {p?.blockers && p.blockers.length > 0 && <div className="alert w">Cannot place now: {p.blockers.map(say).join(' ')}</div>}
        {error && <div className="alert">{error}</div>}
        <div className="ticketgo">
          <button className="btn wide pri" disabled={busy || !p?.can_execute || !maxLoss || m?.sufficient === false || q.isFetching && !q.data} onClick={place}>{busy ? 'Filling…' : 'Place 4 orders · Paper'}</button>
          <span className="muted">Paper fills at bid/ask with Kite basket margin and Zerodha charges. Real orders are not available for this strategy yet.</span>
        </div>
      </div>
    </section>

    <section className="panel" aria-label="Preview">
      <div className="ph"><h2>What this position does</h2>{p?.fit && <span className="tag">Fit {p.fit.score ?? '—'} · {words(p.fit.label)}</span>}</div>
      {q.isPending ? <div className="pad" role="status">Loading…</div> : q.isError ? <div className="alert">{q.error.message}</div> : p?.status !== 'OK' ? <div className="alert w" style={{ margin: 12 }}>{say(p?.status || '')}</div> : <>
        <dl className="kvgrid dd-kv">
          <div><dt className="lbl">Hedge cost (paid)</dt><dd className="num dn">{rs(-(p.hedge_cost_rupees || 0), true)}</dd></div>
          <div><dt className="lbl">Weekly premium (received)</dt><dd className="num up">{rs(p.weekly_credit_rupees, true)}</dd></div>
          <div><dt className="lbl">Net cash at entry</dt><dd className={'num ' + tone(p.net_cash_rupees)}>{rs(p.net_cash_rupees, true)}</dd></div>
          <div><dt className="lbl">Charges + half spread</dt><dd className="num">−{rs(p.costs_rupees)}</dd><span className="lbl">round trip {rs(p.charges?.round_trip_rupees)}</span></div>
          <div><dt className="lbl">Margin (Kite basket)</dt><dd className="num">{m?.margin?.status === 'OK' ? rs(m.margin.required_rupees) : words(m?.margin?.status || m?.status)}</dd>
            {m?.margin?.hedge_benefit_rupees ? <span className="lbl">hedge benefit {rs(m.margin.hedge_benefit_rupees)}</span> : null}{m?.sufficient === false && <span className="lbl dn">short by {rs(m.shortfall_rupees)}</span>}</div>
          <div><dt className="lbl">Overnight gap ±{p.gap?.gap_pct}%</dt><dd className={'num ' + tone(p.gap?.worst_rupees)}>{rs(p.gap?.worst_rupees, true)}</dd><span className="lbl">down {rs(p.gap?.down_rupees, true)} · up {rs(p.gap?.up_rupees, true)}</span></div>
        </dl>
        <div className="dd-sub"><b>P&amp;L at the weekly expiry</b><span className="muted"> · hedges valued at today's IV and at 20% lower IV · after costs</span></div>
        <div className="chart dd-chart" role="img" aria-label="Profit and loss at the weekly expiry across index levels">
          <ResponsiveContainer width="100%" height="100%"><LineChart data={curve} margin={{ left: 4, right: 16, top: 8, bottom: 4 }}>
            <CartesianGrid strokeDasharray="3 5" vertical={false} stroke="var(--line)" />
            <XAxis dataKey="spot" type="number" domain={['dataMin', 'dataMax']} tickFormatter={v => num(v, 0)} tick={{ fontSize: 11 }} />
            <YAxis tickFormatter={v => (v / 1000).toFixed(0) + 'k'} width={44} tick={{ fontSize: 11 }} />
            <Tooltip formatter={(v, n) => [rs(Number(v), true), n === 'base' ? 'IV unchanged' : 'IV −20%']} labelFormatter={l => 'Index ' + num(Number(l), 0)} />
            <ReferenceLine y={0} stroke="var(--muted)" /><ReferenceLine x={spot} stroke="var(--accent)" strokeDasharray="4 4" />
            <Line dataKey="base" stroke="var(--accent)" dot={false} strokeWidth={2} isAnimationActive={false} />
            <Line dataKey="calm" stroke="var(--warn)" dot={false} strokeWidth={1.5} strokeDasharray="5 4" isAnimationActive={false} />
            <Legend formatter={v => v === 'base' ? 'IV unchanged' : 'IV −20%'} />
          </LineChart></ResponsiveContainer></div>
        <div className="dd-two">
          <div><div className="dd-sub"><b>Is the decay worth it?</b></div>
            <dl className="kvgrid">
              <div><dt className="lbl">Hedges lose by weekly expiry</dt><dd className="num dn">{rs(eco?.hedge_decay_to_weekly_rupees, true)}</dd></div>
              <div><dt className="lbl">Carry ratio (short decay / hedge decay)</dt><dd className="num">{eco?.carry_ratio ?? '—'}</dd></div>
              <div><dt className="lbl">If the index does not move</dt><dd className={'num ' + tone(eco?.pnl_if_unchanged_rupees)}>{rs(eco?.pnl_if_unchanged_rupees, true)}</dd></div>
              <div><dt className="lbl">1σ move ({num(eco?.one_sd_points, 0)} pts) up · down</dt><dd className="num"><span className={tone(eco?.pnl_one_sd_up_rupees)}>{rs(eco?.pnl_one_sd_up_rupees, true)}</span> · <span className={tone(eco?.pnl_one_sd_down_rupees)}>{rs(eco?.pnl_one_sd_down_rupees, true)}</span></dd></div>
              <div><dt className="lbl">Expected at implied vol</dt><dd className={'num ' + tone(eco?.expected_at_implied_rupees)}>{rs(eco?.expected_at_implied_rupees, true)}</dd></div>
              <div><dt className="lbl">Expected if 20% calmer</dt><dd className={'num ' + tone(eco?.expected_if_calmer_rupees)}>{rs(eco?.expected_if_calmer_rupees, true)}</dd></div>
            </dl>
            <p className="muted dd-note">{eco?.note}</p></div>
          <div><div className="dd-sub"><b>Do the hedges protect the shorts?</b> <span className={VERDICT[cov?.verdict || ''] || ''}>{words(cov?.verdict)}</span></div>
            <table className="t"><thead><tr><th className="l">Move</th><th>Shorts alone</th><th>Hedged</th><th>Recovered</th></tr></thead>
              <tbody>{(cov?.rows || []).map(r => <tr key={r.move_pct}><td className="l">{r.move_pct > 0 ? '+' : ''}{r.move_pct}%</td><td className="num dn">{rs(r.shorts_alone_rupees, true)}</td>
                <td className={'num ' + tone(r.hedged_rupees)}>{rs(r.hedged_rupees, true)}</td><td className="num">{r.recovered == null ? '—' : Math.round(100 * r.recovered) + '%'}</td></tr>)}</tbody></table>
            <p className="muted dd-note">{cov?.loss_bounded ? 'Loss stops growing beyond the hedge strikes.' : 'Loss keeps growing beyond the hedges: add hedge lots.'} {cov?.note}</p></div>
        </div>
        <div className="dd-two">
          <div><div className="dd-sub"><b>Now: stress test</b><span className="muted"> · instant move, and with an IV shock</span></div>
            <table className="t"><thead><tr><th className="l">Move</th><th>Index</th><th>P&amp;L</th><th>With IV shock</th></tr></thead>
              <tbody>{(p.stress || []).map(r => <tr key={r.move_pct}><td className="l">{r.move_pct > 0 ? '+' : ''}{r.move_pct}%</td><td className="num">{num(r.spot, 0)}</td>
                <td className={'num ' + tone(r.pnl_rupees)}>{rs(r.pnl_rupees, true)}</td><td className={'num ' + tone(r.pnl_vol_shock_rupees)}>{rs(r.pnl_vol_shock_rupees, true)}</td></tr>)}</tbody></table></div>
          <div><div className="dd-sub"><b>Greeks, volatility and liquidity</b></div>
            <dl className="kvgrid">
              <div><dt className="lbl">Delta (₹ per point)</dt><dd className="num">{num(p.greeks?.delta_rupees_per_point)}</dd></div>
              <div><dt className="lbl">Theta (₹ per day)</dt><dd className={'num ' + tone(p.greeks?.theta_rupees_per_day)}>{rs(p.greeks?.theta_rupees_per_day, true)}</dd></div>
              <div><dt className="lbl">Vega (₹ per vol point)</dt><dd className="num">{rs(p.greeks?.vega_rupees_per_vol_point, true)}</dd></div>
              <div><dt className="lbl">Weekly IV / hedge IV</dt><dd className="num">{num(p.term?.weekly_iv)}% / {num(p.term?.hedge_iv)}%</dd></div>
            </dl>
            <ul className="dd-rules">{(p.liquidity || []).map(l => <li key={l.leg}>{l.leg}: spread {l.spread_pct == null ? '—' : num(l.spread_pct) + '%'}{l.flags.length ? ' · ' + l.flags.map(words).join(', ') : ''}</li>)}</ul>
            {p.iv?.some(x => x.iv_source !== 'IMPLIED') && <div className="alert w">Some IVs are borrowed from a neighbouring contract: treat the figures as rough.</div>}
          </div>
        </div>
        {p.fit && <div className="tk-pad"><div className="lbl">Fit factors (weighted rules, not a probability of profit)</div>
          <div className="why">{p.fit.factors.map(f => <span key={f.key} className={'c' + (f.status === 'MISSING' ? ' miss' : '')} title={f.note}>{f.label}: {f.score == null ? 'n/a' : f.score + '/' + f.weight}</span>)}</div></div>}
        <ReplayCard index={index} sel={{ weekly_expiry: p.weekly_expiry!, hedge_expiry: p.hedge_expiry!, ...Object.fromEntries(KEYS.map(k => [k, String(cur(k))])) }} lots={lots.sell_ce} maxLoss={maxLoss || undefined} />
      </>}
    </section>
  </div>;
}

function ReplayCard({ index, sel, lots, maxLoss }: { index: string; sel: Record<string, string>; lots: number; maxLoss?: number }) {
  const [on, setOn] = React.useState(false);
  const qs = new URLSearchParams({ index, ...sel, lots: String(lots), ...(maxLoss ? { max_loss: String(maxLoss) } : {}) });
  const q = useQuery({ queryKey: ['dd-replay', qs.toString()], queryFn: () => get<Replay>('diagonal/replay?' + qs), enabled: on });
  const r = q.data;
  return <div className="tk-pad dd-replay">
    <div className="dd-sub"><b>Replay on recorded data</b><span className="muted"> · 1-minute feed bars only; no re-entry</span></div>
    {!on ? <button className="btn sm" style={{ alignSelf: 'flex-start' }} onClick={() => setOn(true)}>Replay these strikes</button> :
      q.isFetching ? <span role="status">Replaying…</span> : q.isError ? <div className="alert">{q.error.message}</div> : r && <>
        {r.status !== 'OK' && <div className="alert w"><b>Not enough data.</b> {(r.reasons || []).join(' ')}</div>}
        {r.net_rupees != null && <dl className="kvgrid">
          <div><dt className="lbl">{r.status === 'OK' ? 'Result' : 'Partial result'}</dt><dd className={'num ' + tone(r.net_rupees)}>{rs(r.net_rupees, true)}</dd></div>
          <div><dt className="lbl">Weekly · hedges</dt><dd className="num"><span className={tone(r.weekly_rupees)}>{rs(r.weekly_rupees, true)}</span> · <span className={tone(r.hedge_rupees)}>{rs(r.hedge_rupees, true)}</span></dd></div>
          <div><dt className="lbl">Worst · best on the way</dt><dd className="num"><span className="dn">{rs(r.worst_rupees, true)}</span> · <span className="up">{rs(r.best_rupees, true)}</span></dd></div>
          <div><dt className="lbl">Rules fired</dt><dd>{(r.events || []).map(e => rule(e.rule) + ' ' + istDate(e.minute)).join(', ') || 'none'}</dd></div>
        </dl>}
        <p className="muted dd-note">{r.note} Sessions used: {(r.sessions || []).length}.</p></>}
  </div>;
}

// ------------------------------------------------------------ multi-week dashboard
function Dashboard({ id }: { id: string }) {
  const client = useQueryClient();
  const q = useQuery({ queryKey: ['dd-run', id], queryFn: () => get<DDetail>('diagonal/runs/' + id), refetchInterval: 5000 });
  const [busy, setBusy] = React.useState(false); const [error, setError] = React.useState(''); const [note, setNote] = React.useState('');
  const [roll, setRoll] = React.useState<{ weekly_expiry: string; sell_ce: number | null; sell_pe: number | null; lots: number; override: boolean } | null>(null);
  const [check, setCheck] = React.useState<{ gap: Gap; coverage: Coverage; credit_rupees: number } | null>(null);
  async function call<T>(path: string, method: string, body?: unknown) {
    setBusy(true); setError(''); setNote('');
    try { const r = await act<T>(path, method, body); await Promise.all([q.refetch(), invalidateAll(client)]); return r; }
    catch (e) { setError((e as Error).message); return null; }
    finally { setBusy(false); }
  }
  if (q.isPending) return <div className="panel pad" role="status">Loading position…</div>;
  if (q.isError || !q.data) return <div className="panel pad" role="alert">{q.error?.message}</div>;
  const { run, diagonal: d, suggestions } = q.data; const t = d.totals; const r = d.risk;
  const apply = (s: DSuggestion) => s.roll ? (setRoll({ ...s.roll, override: false }), setCheck(null)) :
    call('execution/runs/' + id + '/apply', 'POST', { items: s.items.map(i => i.close_leg_id ? { close_leg_id: i.close_leg_id } : { action: i.action, option_type: i.option_type, strike: i.strike, lots: i.lots, expiry: (i as Item & { expiry?: string }).expiry }),
      source: 'SUGGESTION:' + s.source });
  const curve = (r?.curve || []).map(x => ({ spot: x.spot, net: Math.round(x.cycle_net_rupees ?? x.pnl_rupees), calm: Math.round(x.cycle_net_iv_down_rupees ?? x.pnl_iv_down_rupees) }));
  return <>
    <section className="panel strip" aria-label="Cycle totals">
      <div className="stat"><span className="lbl">Net P&amp;L · whole cycle, after charges</span><span className={'num big ' + tone(t.net_rupees)}>{rs(t.net_rupees, true)}</span>
        <span className="num muted" style={{ fontSize: 11 }}>realized {rs(t.realized_rupees, true)} · open {rs(t.unrealized_rupees, true)} · charges −{rs(t.charges_rupees)}</span></div>
      <div className="stat"><span className="lbl">Weekly premium · sold / kept</span><span className="num mid">{rs(t.weekly_premium_sold_rupees)} / <span className={tone(t.weekly_pnl_rupees)}>{rs(t.weekly_pnl_rupees, true)}</span></span></div>
      <div className="stat"><span className="lbl">Hedges · cost / P&amp;L</span><span className="num mid">{rs(t.hedge_cost_rupees)} / <span className={tone(t.hedge_pnl_rupees)}>{rs(t.hedge_pnl_rupees, true)}</span></span>
        <span className="num muted" style={{ fontSize: 11 }}>{d.hedge_dte ?? '—'} trading days left · {r?.hedge_left != null ? Math.round(100 * r.hedge_left) + '% of cost left' : ''}</span></div>
      <div className="stat"><span className="lbl">Max loss used</span><span className="num mid">{t.max_loss_used_pct ?? 0}% of {rs(d.max_loss)}</span>
        <span className="lim"><i style={{ width: Math.min(100, t.max_loss_used_pct || 0) + '%', background: (t.max_loss_used_pct || 0) > 75 ? 'var(--dn)' : (t.max_loss_used_pct || 0) > 40 ? 'var(--warn)' : 'var(--up)' }} /></span></div>
      <div className="stat"><span className="lbl">Cycle · margin (paper)</span><span className="num mid">week {d.cycle} · {rs(t.margin_blocked_rupees)}</span></div>
    </section>
    {r?.overnight_breach && <div className="alert">Overnight check failed: a {r.gap.gap_pct}% gap would lose {rs(-r.gap.worst_rupees)} (limit {rs(r.overnight_limit)}). The weekly shorts close at 3:10 PM unless the risk comes down.</div>}
    <div className="dd-grid">
      <section className="panel" aria-label="Cycles">
        <div className="ph"><div><h2>{run.index_symbol} double diagonal · hedges {shortExpiry(d.hedge_expiry)} <span className="tag" style={{ marginLeft: 6 }}>PAPER</span></h2>
          <div className="sub">Opened {istDate(run.opened_at)} {ist(run.opened_at)} · spot {num(run.spot, 1)} · weekly booking {d.manage === 'AUTO' ? 'automatic' : 'suggested'} at {d.weekly_target_pct}%</div></div></div>
        <div className="lbl tk-h" style={{ padding: '8px 12px 0' }}>Monthly hedges</div>
        <div className="tscroll"><table className="t"><thead><tr><th className="l">Hedge</th><th>Lots</th><th>Entry</th><th>Now</th><th>P&amp;L</th><th>Status</th></tr></thead>
          <tbody>{d.hedges.map(h => <tr key={h.id} className={h.status !== 'OPEN' ? 'closed' : ''}><td className="l">BUY {num(h.strike, 0)} {h.option_type}</td><td className="num">{h.lots}</td><td className="num">{num(h.entry)}</td>
            <td className="num">{num(h.ltp)}</td><td className={'num ' + tone(h.pnl_rupees)}>{rs(h.pnl_rupees, true)}</td><td>{words(h.status)}</td></tr>)}</tbody></table></div>
        <div className="lbl tk-h" style={{ padding: '8px 12px 0' }}>Weekly cycles</div>
        <div className="tscroll"><table className="t"><thead><tr><th className="l">Week</th><th className="l">Shorts</th><th>Credit</th><th>Kept</th><th>Net</th><th className="l">Closed by</th></tr></thead>
          <tbody>{d.cycles.map(c => <tr key={c.cycle} className={c.status !== 'OPEN' ? 'closed' : ''}><td className="l">{c.cycle} · {shortExpiry(c.weekly_expiry)}</td>
            <td className="l">{c.legs.map(l => `${num(l.strike, 0)} ${l.option_type}`).join(' / ')}</td><td className="num">{rs(c.credit_rupees)}</td>
            <td className="num">{c.kept_pct == null ? '—' : Math.round(c.kept_pct) + '%'}</td><td className={'num ' + tone(c.net_rupees)}>{rs(c.net_rupees, true)}</td>
            <td className="l">{c.closed_by.length ? c.closed_by.map(rule).join(', ') : c.status === 'OPEN' ? 'open' : '—'}</td></tr>)}</tbody></table></div>
        <div className="dd-sub" style={{ padding: '12px 12px 0' }}><b>Cycle net at this weekly's expiry</b><span className="muted"> · includes everything booked so far</span></div>
        {curve.length > 0 ? <div className="chart dd-chart" role="img" aria-label="Cycle net P&L at the weekly expiry across index levels">
          <ResponsiveContainer width="100%" height="100%"><LineChart data={curve} margin={{ left: 4, right: 16, top: 8, bottom: 4 }}>
            <CartesianGrid strokeDasharray="3 5" vertical={false} stroke="var(--line)" />
            <XAxis dataKey="spot" type="number" domain={['dataMin', 'dataMax']} tickFormatter={v => num(v, 0)} tick={{ fontSize: 11 }} />
            <YAxis tickFormatter={v => (v / 1000).toFixed(0) + 'k'} width={44} tick={{ fontSize: 11 }} />
            <Tooltip formatter={(v, n) => [rs(Number(v), true), n === 'net' ? 'IV unchanged' : 'IV −20%']} labelFormatter={l => 'Index ' + num(Number(l), 0)} />
            <ReferenceLine y={0} stroke="var(--muted)" /><ReferenceLine x={run.spot ?? undefined} stroke="var(--accent)" strokeDasharray="4 4" />
            <Line dataKey="net" stroke="var(--accent)" dot={false} strokeWidth={2} isAnimationActive={false} />
            <Line dataKey="calm" stroke="var(--warn)" dot={false} strokeWidth={1.5} strokeDasharray="5 4" isAnimationActive={false} />
          </LineChart></ResponsiveContainer></div> : <p className="muted pad">No open weekly shorts.</p>}
        <Settings id={id} d={d} busy={busy} call={call} />
      </section>
      <section className="panel" aria-label="Risk and recommendations">
        <div className="ph"><h2>Risk now</h2>{r && <span className={'tag ' + (r.coverage.verdict === 'WEAK' ? 'warn' : '')}>Cover {words(r.coverage.verdict)}</span>}</div>
        {r ? <dl className="kvgrid dd-kv">
          <div><dt className="lbl">Weekly credit captured</dt><dd className="num">{r.capture == null ? '—' : Math.round(100 * r.capture) + '%'}</dd><span className="lbl">target {r.target_pct}%{r.pressure ? ' (lowered: market under pressure)' : ''}</span></div>
          <div><dt className="lbl">Tested side</dt><dd className={r.tested.length ? 'dn' : ''}>{r.tested.length ? r.tested.join(' + ') : 'None'}</dd></div>
          <div><dt className="lbl">Overnight gap ±{r.gap.gap_pct}%</dt><dd className={'num ' + tone(r.gap.worst_rupees)}>{rs(r.gap.worst_rupees, true)}</dd><span className="lbl">limit {rs(r.overnight_limit)} · checked from {r.overnight_after.slice(0, 5)}</span></div>
          <div><dt className="lbl">Delta · theta/day · vega</dt><dd className="num">{num(r.greeks.delta_rupees_per_point)} · {rs(r.greeks.theta_rupees_per_day, true)} · {rs(r.greeks.vega_rupees_per_vol_point, true)}</dd></div>
          <div><dt className="lbl">Hedge IV change since entry</dt><dd className={'num ' + (r.hedge_iv_drop != null && r.hedge_iv_drop > 0.2 ? 'dn' : '')}>{r.hedge_iv_drop == null ? '—' : (r.hedge_iv_drop > 0 ? '−' : '+') + Math.round(Math.abs(100 * r.hedge_iv_drop)) + '%'}</dd></div>
          <div><dt className="lbl">Expected this week at implied vol</dt><dd className={'num ' + tone(r.economics.expected_at_implied_rupees)}>{rs(r.economics.expected_at_implied_rupees, true)}</dd></div>
        </dl> : <p className="muted pad">Risk figures appear once quotes are live.</p>}
        <div className="lbl tk-h" style={{ padding: '8px 12px 0' }}>Recommendations</div>
        <ul className="dd-sugg">{suggestions.map(s => <li key={s.source + s.title} className={s.kind === 'DEFENSIVE' ? 'def' : s.kind === 'PROFIT' ? 'pro' : ''}>
          <div><b>{s.title}</b><span className="muted">{s.reason}</span>{s.risk && <span className="lbl">{s.risk}</span>}</div>
          {s.items.length > 0 && <button className={'btn sm' + (s.kind === 'PROFIT' ? ' pri' : '')} disabled={busy} onClick={() => apply(s)}>{s.roll ? 'Set up' : 'Apply'}{s.net_cash_rupees != null ? ' · ' + rs(s.net_cash_rupees, true) : ''}</button>}</li>)}</ul>
        {roll && <div className="tk-pad dd-roll" aria-label="Next weekly">
          <div className="lbl tk-h">Next weekly ({shortExpiry(roll.weekly_expiry)})</div>
          <div className="formrow">
            <label className="lbl">Sell CE<input className="num" type="number" step={50} value={roll.sell_ce ?? ''} onChange={e => setRoll({ ...roll, sell_ce: e.target.value ? Number(e.target.value) : null })} /></label>
            <label className="lbl">Sell PE<input className="num" type="number" step={50} value={roll.sell_pe ?? ''} onChange={e => setRoll({ ...roll, sell_pe: e.target.value ? Number(e.target.value) : null })} /></label>
            <label className="lbl">Lots<input className="num" type="number" min={1} max={50} value={roll.lots} onChange={e => setRoll({ ...roll, lots: Math.max(1, Number(e.target.value) || 1) })} /></label>
          </div>
          <label className="lbl"><input type="checkbox" checked={roll.override} onChange={e => setRoll({ ...roll, override: e.target.checked })} /> Override the same-day hard-stop rule</label>
          {check && <div className="alert flat">Check passed · credit {rs(check.credit_rupees)} · overnight gap {rs(check.gap.worst_rupees, true)} · cover {words(check.coverage.verdict)}</div>}
          <div className="ticketgo">
            <button className="btn" disabled={busy} onClick={async () => { const c = await call<{ gap: Gap; coverage: Coverage; credit_rupees: number }>('diagonal/runs/' + id + '/roll', 'POST', { ...roll, dry_run: true }); if (c) setCheck(c); }}>Check</button>
            <button className="btn pri" disabled={busy || !check} onClick={async () => { const ok = await call('diagonal/runs/' + id + '/roll', 'POST', roll); if (ok) { setRoll(null); setCheck(null); setNote('Next weekly sold.'); } }}>Sell next weekly · Paper</button>
            <button className="btn" onClick={() => { setRoll(null); setCheck(null); }}>Cancel</button>
          </div>
        </div>}
        {error && <div className="alert" style={{ margin: 12 }}>{error}</div>}
        {note && <div className="alert flat" style={{ margin: 12 }}>{note}</div>}
        <div className="lbl tk-h" style={{ padding: '8px 12px 0' }}>Rules on this position</div>
        <ul className="dd-rules" style={{ padding: '0 12px 12px 28px' }}>{Object.entries(d.rules).map(([k, v]) => <li key={k}>{v}</li>)}</ul>
        <div className="lbl tk-h" style={{ padding: '8px 12px 0' }}>Activity</div>
        <ul className="logl">{q.data.events.slice(0, 12).map(e => <li key={e.id}><time>{istDate(e.at)} {ist(e.at)}</time><div>{e.message || e.title || words(e.kind)}</div></li>)}</ul>
      </section>
    </div>
  </>;
}

function Settings({ id, d, busy, call }: { id: string; d: DView; busy: boolean; call: <T>(p: string, m: string, b?: unknown) => Promise<T | null> }) {
  const [s, setS] = React.useState({ manage: d.manage, max_loss: d.max_loss, overnight_limit: d.overnight_limit, weekly_target_pct: d.weekly_target_pct });
  return <div className="tk-pad"><div className="lbl tk-h">Settings</div>
    <div className="formrow">
      <label className="lbl">Weekly booking<select value={s.manage} onChange={e => setS({ ...s, manage: e.target.value })}><option value="MANUAL">Suggest</option><option value="AUTO">Automatic</option></select></label>
      <label className="lbl">Target %<input className="num" type="number" min={20} max={95} step={5} value={s.weekly_target_pct} onChange={e => setS({ ...s, weekly_target_pct: Number(e.target.value) })} /></label>
      <label className="lbl">Max loss ₹<input className="num" type="number" step={500} value={s.max_loss} onChange={e => setS({ ...s, max_loss: Number(e.target.value) })} /></label>
      <label className="lbl">Overnight ₹<input className="num" type="number" step={500} value={s.overnight_limit} onChange={e => setS({ ...s, overnight_limit: Number(e.target.value) })} /></label>
    </div>
    <button className="btn sm" style={{ alignSelf: 'flex-start' }} disabled={busy} onClick={() => call('diagonal/runs/' + id + '/settings', 'PUT', s)}>Save settings</button>
    <span className="lbl">Kite basket margin is the source of truth. The calendar-spread margin benefit can shrink on expiry day; this has not been validated on a live account yet.</span>
  </div>;
}

