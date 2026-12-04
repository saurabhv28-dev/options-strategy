import React from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { NavLink, useNavigate, useSearchParams } from 'react-router-dom';
import { PBS, PbsEntryTicket } from './pbs-entry';
import { act, contract, explain, get, invalidateAll, num, ordinal, rs, rs2, shortExpiry, tone, words, useSettings, useReplay, type Overview, type Panel, type Preview, type Run, type Strategy } from './api';

const fitColor = (s: number | null) => s == null ? 'var(--muted)' : s >= 75 ? 'var(--up)' : s >= 55 ? 'var(--warn)' : 'var(--dn)';

export function useIndex() {
  const [params, setParams] = useSearchParams();
  const index = params.get('index') === 'BANKNIFTY' ? 'BANKNIFTY' : 'NIFTY';
  const set = (k: string, v: string) => setParams(p => { if (v) p.set(k, v); else p.delete(k); return p; });
  return { index, params, set };
}

export function IndexSeg({ index, set }: { index: string; set: (k: string, v: string) => void }) {
  return <div className="seg" role="group" aria-label="Index">{['NIFTY', 'BANKNIFTY'].map(i => <button key={i} className={index === i ? 'on' : ''} onClick={() => { set('index', i === 'NIFTY' ? '' : i); set('expiry', ''); }}>{i}</button>)}</div>;
}

/** One line of the 5-minute indicators for the context strip; the full grid lives on Markets. */
export function indicatorLine(p: Panel | undefined) {
  if (!p || !p.items.length) return p?.reason ? words(p.status) : 'Not computed yet';
  const by = Object.fromEntries(p.items.map(i => [i.key, i]));
  const out: string[] = [];
  if (by.rsi?.value != null) out.push('RSI ' + Math.round(by.rsi.value));
  if (by.vwap?.signal) out.push(by.vwap.signal.toLowerCase() + ' VWAP');
  if (by.adx?.value != null) out.push('ADX ' + Math.round(by.adx.value));
  if (by.pcr?.value != null) out.push('PCR ' + num(by.pcr.value, 2));
  return out.length ? out.join(' · ') : 'Unavailable';
}

const legsText = (s: Strategy) => {
  const l = s.preview.legs; if (!l.length) return s.structure;
  const sells = l.filter(x => x.action === 'SELL').map(x => `${x.strike} ${x.option_type}`), buys = l.filter(x => x.action === 'BUY').map(x => `${x.strike} ${x.option_type}`);
  return ['Sell ' + sells.join(' + '), buys.length ? 'buy ' + buys.join(' + ') : ''].filter(Boolean).join(' · ');
};

export function TradePage() {
  const { index, params, set } = useIndex();
  const replay = useReplay();
  const expiry = params.get('expiry') || '';
  const lots = Math.max(1, Math.min(50, Number(params.get('lots') || 1)));
  const q = useQuery({ queryKey: ['lab', index, expiry, lots], queryFn: () => get<Overview>(`strategy-lab/overview?index=${index}&lots=${lots}${expiry ? '&expiry=' + expiry : ''}`), refetchInterval: 10000 });
  const [chosen, setChosen] = React.useState<string | null>(null);
  if (q.isPending) return <div className="page2"><div className="panel pad" role="status">Loading strategies…</div></div>;
  if (q.isError) return <div className="page2"><div className="panel pad" role="alert">{q.error.message} <button className="btn sm" onClick={() => q.refetch()}>Retry</button></div></div>;
  const o = q.data, m = o.market, intra = m.regime.intraday;
  const best = o.strategies.reduce<Strategy | null>((b, s) => s.score != null && (!b || (b.score ?? -1) < s.score) ? s : b, null);
  const sel = replay.active
    ? o.strategies.find(s => s.key === (chosen || 'PROGRESSIVE_BOUNDARY_STRADDLE')) || o.strategies.find(s => s.key === 'PROGRESSIVE_BOUNDARY_STRADDLE') || o.strategies[0]
    : o.strategies.find(s => s.key === chosen) || best || o.strategies[0];
  return <div className="page2">
    {replay.active && <div className="replay-banner">REPLAY MODE — Synthetic Bank Nifty feed · Progressive Boundary Straddle</div>}

    {!replay.active && <section className="panel strip" aria-label="Setup and market context">
      <div className="chip"><span className="lbl">Index</span><IndexSeg index={index} set={set} /></div>
      <div className="chip"><label className="lbl" htmlFor="exp">Expiry</label><select id="exp" value={o.expiry || ''} onChange={e => set('expiry', e.target.value)}>
        {o.expiries.map(e => <option key={e.expiry} value={e.expiry}>{shortExpiry(e.expiry)} · {e.trading_dte ?? '?'} DTE{e.expiry_family ? ' · ' + e.expiry_family : ''}</option>)}</select></div>
      <div className="chip"><label className="lbl" htmlFor="lots">Lots{sel?.preview.lot_size ? ` × ${sel.preview.lot_size}` : ''}</label><input id="lots" className="num" type="number" min={1} max={50} value={lots} style={{ width: 80 }}
        onChange={e => set('lots', String(Math.max(1, Math.min(50, Number(e.target.value) || 1))))} /></div>
      <div className="chip"><span className="lbl">Regime (2–4h)</span><span style={{ fontWeight: 600 }}>{intra ? <><span className={intra.direction === 'BEARISH' ? 'dn' : intra.direction === 'BULLISH' ? 'up' : ''}>{words(intra.direction)}</span> · {words(intra.conviction)}</> : <span className="muted">Not assessed yet</span>}</span></div>
      <div className="chip"><span className="lbl">ATM straddle vs {m.premium?.window || '1Y'}</span><span className="num" style={{ fontWeight: 600 }}>{m.premium ? `${ordinal(m.premium.percentile_rank)} pct · ${num(m.premium.current_pct, 2)}%` : '—'}</span></div>
      <div className="chip"><span className="lbl">Straddle patterns</span><span style={{ fontWeight: 600 }} className={m.active_patterns.length ? 'warn-t' : 'up'}>{m.active_patterns.length ? m.active_patterns.map(p => `${words(p.pattern)} (${p.urgency.toLowerCase()})`).join(' · ') : 'None active'}</span></div>
      <div className="chip grow"><span className="lbl">Indicators (5m)</span><span style={{ fontWeight: 600 }}>{indicatorLine(o.indicators)} <NavLink to={'/markets' + (index !== 'NIFTY' ? '?index=' + index : '')} style={{ fontWeight: 500, marginLeft: 6 }}>Details</NavLink></span></div>
    </section>}

    <div className="stackv">
      <section className="panel" aria-label="Strategies">
        <div className="ph"><h2>{replay.active ? 'Strategies · Replay mode' : `Strategies for ${o.index} · ${shortExpiry(o.expiry)}`}</h2>
          {!replay.active && <span className="lbl">Fit = weighted rules, not a win probability</span>}
          {replay.active && <span className="tag replay">REPLAY</span>}
        </div>
        <div className="tscroll"><table className="t">
          <thead><tr><th>Strategy</th><th>Fit</th><th>Credit</th><th>Max loss</th>{!replay.active && <><th>Margin</th><th>Breakevens</th></>}<th>Record</th><th></th></tr></thead>
          <tbody>{o.strategies.map(s => { const p = s.preview; const on = s.key === sel?.key; const replayReady = s.key === 'PROGRESSIVE_BOUNDARY_STRADDLE'; return <tr key={s.key} className={on ? 'sel' : ''}>
            <td><div style={{ fontWeight: 600, fontSize: 14 }}>{s.name}{!replay.active && best?.key === s.key && <span className="tag b" style={{ marginLeft: 8 }}>BEST FIT</span>}{replay.active && replayReady && <span className="tag replay" style={{ marginLeft: 8 }}>REPLAY READY</span>}</div><div className="muted" style={{ fontSize: 12, marginTop: 2 }}>{legsText(s)}</div></td>
            <td><div style={{ display: 'flex', alignItems: 'center', gap: 8, justifyContent: 'flex-end' }}><span className="bar2"><i style={{ width: (s.score || 0) + '%', background: fitColor(s.score) }} /></span><span className="num" style={{ fontWeight: 600, minWidth: 22 }}>{s.score ?? '—'}</span></div></td>
            <td className="num up">{rs(p.credit_rupees, true)}</td>
            <td className="num">{p.max_loss_rupees != null ? rs(p.max_loss_rupees) : <span className="muted">{p.max_loss_basis ? 'Unlimited' : '—'}</span>}</td>
            {!replay.active && <><td className="num">{p.margin?.margin?.status === 'OK' ? rs(p.margin.margin.required_rupees) : <span className="muted">{p.margin ? words(p.margin.margin?.status || p.margin.status) : '—'}</span>}</td>
            <td className="num">{p.breakevens?.length ? p.breakevens.map(b => num(b, 0)).join(' – ') : '—'}</td></>}
            <td className="muted">{s.stats?.closed ? `${num(s.stats.win_rate_pct, 0)}% of ${s.stats.closed}` : 'None yet'}</td>
            <td>{replay.active && !replayReady
              ? <span className="muted" style={{ fontSize: 11 }}>Coming soon</span>
              : <button className={'btn sm' + (on ? ' pri' : '')} onClick={() => setChosen(s.key)}>{on ? 'Selected' : 'Select'}</button>}</td></tr>; })}</tbody>
        </table></div>
        {sel && !replay.active && <div className="why"><span className="lbl" style={{ marginRight: 4 }}>Why {sel.name.toLowerCase()} {sel.score != null && sel.score >= 55 ? 'fits' : 'scores ' + (sel.score ?? '—')}:</span>
          {sel.factors.map(f => f.status === 'MISSING' ? <span key={f.key} className="c miss">{f.note}</span> : <span key={f.key} className="c">{f.note} <b className="num">{num(f.score, 0)}/10</b></span>)}</div>}
      </section>
      {sel && (replay.active ? <ReplayTicket /> : sel.key === PBS ? <PbsTicket o={o} s={sel} /> :
        <Ticket key={sel.key + (o.expiry || '') + lots} s={sel} o={o} />)}
    </div>
    {!replay.active && <p className="disclaim">Fit scores and regime labels are rule-based evidence, not probabilities. Live premiums are compared against end-of-day history.</p>}
  </div>;
}

function PbsTicket({ s, o }: { s: Strategy; o: Overview }) {
  const nav = useNavigate();
  return <section className="panel ticketw" aria-label="Order ticket">
    <div className="ph"><h2>Order ticket · {s.name}</h2></div>
    <PbsEntryTicket key={o.server_time.slice(0, 10)} o={o} onOpened={run => nav('/positions?run=' + run.id)} />
  </section>;
}

function Ticket({ s, o }: { s: Strategy; o: Overview }) {
  const nav = useNavigate(); const client = useQueryClient(); const settings = useSettings().data;
  const dynamic = s.key === 'DYNAMIC_LEG_CUTTING', autoCapable = s.key === 'POINT_TRACKER', condor = s.key === 'IRON_CONDOR';
  const live = o.execution.mode === 'LIVE', fullAuto = !!settings?.broker.full_auto_allowed;
  const [maxLoss, setMaxLoss] = React.useState(5000);
  const [mode, setMode] = React.useState(autoCapable ? 'AUTO' : 'MANUAL');
  const legAt = (action: string, kind: string) => s.preview.legs.find(l => l.action === action && l.option_type === kind)?.strike ?? 0;
  const [picks, setPicks] = React.useState({ sell_ce: legAt('SELL', 'CE'), buy_ce: legAt('BUY', 'CE'), sell_pe: legAt('SELL', 'PE'), buy_pe: legAt('BUY', 'PE') });
  const custom = condor && (picks.sell_ce !== legAt('SELL', 'CE') || picks.buy_ce !== legAt('BUY', 'CE') || picks.sell_pe !== legAt('SELL', 'PE') || picks.buy_pe !== legAt('BUY', 'PE'));
  const cq = useQuery({ queryKey: ['condor', o.index, o.expiry, o.lots, picks], enabled: custom && !!o.expiry, refetchInterval: 10000,
    queryFn: () => get<Preview>(`strategy-lab/condor?index=${o.index}&expiry=${o.expiry}&lots=${o.lots}&sell_ce=${picks.sell_ce}&buy_ce=${picks.buy_ce}&sell_pe=${picks.sell_pe}&buy_pe=${picks.buy_pe}`) });
  const [armed, setArmed] = React.useState(false); const [busy, setBusy] = React.useState(false); const [error, setError] = React.useState('');
  React.useEffect(() => { if (live && mode === 'AUTO' && !fullAuto) setMode('AUTO_CONFIRM'); }, [live, mode, fullAuto]);
  const p: Preview = custom && cq.data ? cq.data : s.preview, m = p.margin, ch = p.charges?.entry;
  const strikeList = s.preview.strikes || [];
  const marginOk = m?.margin?.status === 'OK';
  const afterCharges = p.credit_rupees != null && ch ? p.credit_rupees - ch.total : null;
  const orders = p.legs.length;
  async function go() {
    if (live && !armed) { setArmed(true); return; }
    setBusy(true); setError(''); setArmed(false);
    try {
      const run = await act<Run>('strategy-lab/execute', 'POST', { strategy: s.key, index: o.index, expiry: o.expiry, lots: o.lots,
        max_loss: dynamic ? p.max_loss_rupees : maxLoss || null, adjust_mode: autoCapable ? mode : 'MANUAL', ...(condor ? picks : {}) });
      await invalidateAll(client);
      nav('/positions?run=' + run.id + (o.index !== 'NIFTY' ? '&index=' + o.index : ''));
    } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }
  return <section className={'panel ticketw' + (live ? ' realb' : '')} aria-label="Order ticket">
    <div className="ph"><h2>Order ticket · {s.name}</h2><span className={'tag' + (live ? ' real' : '')}>{live ? 'REAL · ZERODHA' : 'PAPER'}</span></div>
    <div className="tk-grid"><div className="tk-col">
    <div className="lbl tk-h">Legs</div>
    <div className="tscroll"><table className="t">
      <thead><tr><th>Leg</th><th className="l">Contract</th><th>Qty</th><th>Price</th></tr></thead>
      <tbody>{[...p.legs].sort((a, b) => (a.action === 'BUY' ? 0 : 1) - (b.action === 'BUY' ? 0 : 1)).map((l, i) => <tr key={i}>
        <td><span className={'tag ' + (l.action === 'SELL' ? 's' : 'b')}>{l.action}</span></td><td className="l">{contract(l.tradingsymbol, l.strike, l.option_type)}</td>
        <td className="num">{l.quantity ?? '—'}</td><td className="num">{num(l.price ?? l.indicative_price)}{l.quote_status !== 'LIVE' && <small>{words(l.quote_status)}</small>}</td></tr>)}</tbody>
    </table></div>
    </div><div className="tk-col">
    <div className="lbl tk-h">Cost and margin</div>
    <dl className="kvgrid">
      <div><dt className="lbl">Net credit</dt><dd className="num up">{rs(p.credit_rupees, true)}</dd></div>
      <div><dt className="lbl">{dynamic ? 'Position loss stop' : 'Max loss'}</dt><dd className="num">{p.max_loss_rupees != null ? rs(p.max_loss_rupees) : dynamic ? '—' : 'Unlimited'}</dd></div>
      <div><dt className="lbl">Margin (Kite basket)</dt><dd className="num">{marginOk ? rs(m!.margin!.required_rupees) : m ? words(m.margin?.status || m.status) : '—'}</dd>
        {marginOk && m!.margin!.hedge_benefit_rupees > 0 && <span className="lbl">hedge benefit {rs(m!.margin!.hedge_benefit_rupees)}</span>}</div>
      <div><dt className="lbl">{live ? 'Zerodha funds after' : 'Paper funds after'}</dt><dd className={'num' + (m?.sufficient === false ? ' dn' : '')}>{marginOk && m?.available_rupees != null ? rs(m.available_rupees - m.margin!.required_rupees) : '—'}</dd>
        {m?.sufficient === false && <span className="lbl dn">short by {rs(m.shortfall_rupees)} incl. {m.buffer_pct}% buffer</span>}</div>
    </dl>
    {ch && <div className="chargebox">
      <div className="r"><span className="lbl">Charges (Zerodha F&amp;O, entry)</span><span className="num" style={{ fontWeight: 600 }}>−{rs2(ch.total)}</span></div>
      <div className="num muted" style={{ fontSize: 11, lineHeight: 1.6 }}>Brokerage {rs2(ch.brokerage)} · STT {rs2(ch.stt)} · Exchange {rs2(ch.exchange)} · GST {rs2(ch.gst)} · Stamp {rs2(ch.stamp)} · SEBI {rs2(ch.sebi)}</div>
      <div className="r t"><span className="lbl">Credit after charges</span><span className="num up" style={{ fontWeight: 600 }}>{rs(afterCharges, true)}</span></div>
      {p.charges?.round_trip_rupees != null && <span className="lbl">Round trip (entry + exit at today's prices) ≈ {rs(p.charges.round_trip_rupees)}</span>}
    </div>}
    </div><div className="tk-col">
    <div className="lbl tk-h">Settings and place</div>
    {dynamic ? <p className="muted">Whole-position exits use the {rs(p.max_loss_rupees)} net-loss stop, the 40% profit trail, and the 15:15 IST square-off.</p> : <div className="formrow">
      <label className="lbl">Adjustments<select value={mode} disabled={!autoCapable} onChange={e => setMode(e.target.value)}>
        <option value="MANUAL">Manual</option>{autoCapable && <option value="AUTO_CONFIRM">Auto · confirm</option>}{autoCapable && <option value="AUTO" disabled={live && !fullAuto}>Auto{live && !fullAuto ? ' (off for real money)' : ''}</option>}</select></label>
      <label className="lbl">Max loss exit (₹)<input className="num" type="number" step={500} min={0} value={maxLoss} onChange={e => setMaxLoss(Number(e.target.value))} /></label>
    </div>}
    {condor && <div className="tk-pad" aria-label="Condor strikes"><div className="lbl">Your four strikes {custom ? '' : '(defaults)'}</div>
      <div className="cpick">{([['buy_ce', 'Buy CE (wing)'], ['sell_ce', 'Sell CE'], ['sell_pe', 'Sell PE'], ['buy_pe', 'Buy PE (wing)']] as const).map(([k, label]) =>
        <label key={k} className="lbl">{label}<select value={picks[k]} onChange={e => setPicks(x => ({ ...x, [k]: Number(e.target.value) }))}>
          {strikeList.map(v => <option key={v} value={v}>{num(v, 0)}{v === p.atm ? ' · ATM' : ''}</option>)}</select></label>)}</div>
      {custom && <button className="btn sm" style={{ alignSelf: 'flex-start' }} onClick={() => setPicks({ sell_ce: legAt('SELL', 'CE'), buy_ce: legAt('BUY', 'CE'), sell_pe: legAt('SELL', 'PE'), buy_pe: legAt('BUY', 'PE') })}>Reset to defaults</button>}
      {custom && p.status !== 'OK' && <div className="alert w">{explain(p.status)}</div>}
      {p.max_loss_side_rupees && <div className="lbl">Max loss if spot ends above the call wing {rs(p.max_loss_side_rupees.CE)} · below the put wing {rs(p.max_loss_side_rupees.PE)}</div>}
    </div>}
    <div className="tk-pad"><div className="lbl">No new positions after 2:45 PM. Everything closes at 3:15 PM.</div></div>
    {!o.execution.can_execute && <div className="alert w">Cannot place now: {o.execution.blockers.map(explain).join(' ')}</div>}
    {live && armed && <div className="alert">This sends {orders} real order{orders === 1 ? '' : 's'} to Zerodha for {p.quantity ?? '?'} qty each, hedges first. Press again to confirm.</div>}
    {error && <div className="alert">{error}</div>}
    <div className="ticketgo">
      {armed && <button className="btn" onClick={() => setArmed(false)}>Back</button>}
      <button className={'btn wide ' + (live ? 'real' : 'pri')} disabled={busy || !o.execution.can_execute || m?.sufficient === false || !p.legs.length || (custom && (cq.isFetching && !cq.data || p.status !== 'OK'))} onClick={go}>
        {busy ? (live ? 'Placing orders at Kite…' : 'Filling…') : live ? (armed ? `Confirm: place ${orders} real orders` : `Place ${orders} orders · Real`) : `Place ${orders} orders · Paper`}</button>
      <span className="muted">{live ? 'Kite LIMIT orders through the touch, hedges first. Unfilled remainders are cancelled.' : 'Paper fills at bid/ask with the same Kite margin and Zerodha charges as a real order.'}</span>
      {o.execution.day && <span className="muted">Today {o.execution.mode === 'LIVE' ? 'Real' : 'Paper'} book: <span className={tone(o.execution.day.total_rupees)}>{rs(o.execution.day.total_rupees, true)}</span> after charges</span>}
    </div>
    </div></div>
  </section>;
}

type Feed = { id: string; filename: string; dte: string; regime: string; label: string; source: string; n_real_days: number };
const REPLAY_DTES = ['DTE1', 'DTE2', 'DTE3', 'DTE4', 'DTE5'];
const REPLAY_REGIMES = ['volatile', 'whipsaw', 'trending', 'calm'];
const REPLAY_SPEEDS = ['1x', '10x', '60x', 'max'] as const;

function ReplayTicket() {
  const nav = useNavigate(); const client = useQueryClient();
  const [dte, setDte] = React.useState('DTE3');
  const [regime, setRegime] = React.useState('calm');
  const [speed, setSpeed] = React.useState('1x');
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState('');
  const feeds = useQuery({ queryKey: ['replay-feeds'], queryFn: () => get<{ feeds: Feed[] }>('replay/feeds') });
  const selectedFeed = React.useMemo(() => {
    if (!feeds.data?.feeds) return null;
    return feeds.data.feeds.find(f => f.dte === dte && f.regime === regime) || null;
  }, [feeds.data, dte, regime]);

  async function start() {
    if (!selectedFeed) return;
    setBusy(true); setError('');
    try {
      await act('replay/start', 'POST', { feed_id: selectedFeed.id, speed });
      await client.invalidateQueries({ queryKey: ['replay-state'] });
      await client.invalidateQueries({ queryKey: ['replay-runs'] });
      nav('/positions');
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }

  return <section className="panel ticketw" style={{ borderColor: 'color-mix(in srgb, var(--warn) 50%, var(--border))' }} aria-label="Replay ticket">
    <div className="ph"><h2>Replay ticket · Progressive Boundary Straddle</h2><span className="tag replay">REPLAY</span></div>
    <div className="tk-grid">
      <div className="tk-col">
        <div className="lbl tk-h">Synthetic feed</div>
        <div style={{ padding: '8px 16px', display: 'flex', flexDirection: 'column', gap: 10 }}>
          <label className="lbl">DTE bucket
            <select value={dte} onChange={e => setDte(e.target.value)}>
              {REPLAY_DTES.map(d => <option key={d} value={d}>{d} ({d === 'DTE1' ? 'Thu expiry' : d === 'DTE2' ? 'Wed' : d === 'DTE3' ? 'Tue' : d === 'DTE4' ? 'Mon' : 'Fri'})</option>)}
            </select>
          </label>
          <label className="lbl">Regime
            <select value={regime} onChange={e => setRegime(e.target.value)}>
              {REPLAY_REGIMES.map(r => <option key={r} value={r}>{r.charAt(0).toUpperCase() + r.slice(1)}</option>)}
            </select>
          </label>
          {selectedFeed && <span className="muted" style={{ fontSize: 11 }}>Feed: {selectedFeed.label} · {selectedFeed.source === 'real' ? `${selectedFeed.n_real_days} real days` : selectedFeed.source} · Bank Nifty × 25</span>}
          {!selectedFeed && feeds.data && <span className="muted" style={{ fontSize: 11 }}>No feed for {dte} × {regime}</span>}
        </div>
      </div>
      <div className="tk-col">
        <div className="lbl tk-h">Strategy</div>
        <div style={{ padding: '8px 16px', display: 'flex', flexDirection: 'column', gap: 8 }}>
          <div style={{ fontWeight: 600, fontSize: 14 }}>Progressive Boundary Straddle</div>
          <span className="muted" style={{ fontSize: 12 }}>Sell ATM call and put · boundaries tighten as profit grows</span>
          <span className="muted" style={{ fontSize: 12 }}>Milestones at 10% and 15% of combined premium</span>
          <span className="muted" style={{ fontSize: 12 }}>Exits on boundary breach or 15:15 IST square-off</span>
        </div>
      </div>
      <div className="tk-col">
        <div className="lbl tk-h">Speed and start</div>
        <div style={{ padding: '8px 16px', display: 'flex', flexDirection: 'column', gap: 10 }}>
          <label className="lbl">Playback speed
            <select value={speed} onChange={e => setSpeed(e.target.value)}>
              {REPLAY_SPEEDS.map(s => <option key={s} value={s}>{s === 'max' ? 'Max (instant)' : s}</option>)}
            </select>
          </label>
          <span className="muted" style={{ fontSize: 11 }}>Replay drives synthetic second-by-second data through the real PBS engine. Slippage: 0.5 pts per side.</span>
        </div>
        {error && <div className="alert" style={{ margin: '0 16px 8px' }}>{error}</div>}
        <div className="ticketgo">
          <button className="btn wide pri" disabled={busy || !selectedFeed} onClick={start}>
            {busy ? 'Starting replay…' : 'Start replay'}
          </button>
          <span className="muted">Replay opens on the Positions tab. Speed can be changed while running.</span>
        </div>
      </div>
    </div>
  </section>;
}
