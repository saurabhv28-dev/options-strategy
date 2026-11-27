import React from 'react';
import { useQuery } from '@tanstack/react-query';
import { ResponsiveContainer, LineChart, Line, XAxis, YAxis, CartesianGrid, Tooltip, Legend } from 'recharts';
import type { components } from './contracts';
import { act, get, num, ordinal, shortExpiry, words, type Panel, type Regime } from './api';
import { useMarket } from './live';
import { PremiumIntelligence } from './premiums';
import { MarketRegimes } from './regimes';
import { IndexSeg, useIndex } from './trade';

type Quote = components['schemas']['Quote'];
type Benchmark = components['schemas']['BenchmarkResponse'];
type Context = { index: string; expiry: string | null; trading_dte: number | null; ranks: Record<string, { percentile_rank: number | null; current_pct: number | null; mean_pct: number | null; n_valid: number | null }>;
  premium: { current_pct: number } | null; premium_direction: string | null; premium_status: string; premium_reason: string | null; regime: { intraday: Regime; next_session: Regime }; indicators: Panel };
type Dist = { status: string; reason?: string | null; observations: { value: number }[] };

export function MarketsPage() {
  const { index, params, set } = useIndex();
  const view = params.get('view') || 'chain';
  const market = useMarket(); const snap = market.data?.indices.find(x => x.index === index);
  const expiries = useQuery({ queryKey: ['expiries', index], queryFn: () => get<{ expiry: string; trading_dte: number | null; expiry_family: string | null }[]>('expiries?index=' + index), refetchInterval: 30000 });
  const [radius, setRadius] = React.useState(5); const [error, setError] = React.useState('');
  const expiry = snap?.selected_expiry || '';
  async function select(e: string, r: number) { try { await act('market/selection', 'PUT', { index, expiry: e, radius: r }); setRadius(r); void market.refetch(); setError(''); } catch (x) { setError((x as Error).message); } }
  const tabs: [string, string][] = [['chain', 'Option chain'], ['premium', 'Premium vs history'], ['regime', 'Regime']];
  return <div className="page2" style={{ paddingTop: 0 }}>
    <div className="mhead">
      <div className="subtabs flush" role="tablist" aria-label="Market views" style={{ borderBottom: 0 }}>{tabs.map(([k, label]) => <button key={k} role="tab" aria-selected={view === k} className={'subtab' + (view === k ? ' on' : '')} onClick={() => set('view', k === 'chain' ? '' : k)}>{label}</button>)}</div>
      <div className="ctl"><IndexSeg index={index} set={set} />
        {view === 'chain' && <><select aria-label="Expiry" value={expiry} disabled={!expiries.data?.length} onChange={e => void select(e.target.value, radius)}>{!expiry && <option value="">No listed expiry</option>}
          {expiries.data?.map(e => <option key={e.expiry} value={e.expiry}>{shortExpiry(e.expiry)} · {e.trading_dte ?? '?'} DTE{e.expiry_family ? ' · ' + e.expiry_family : ''}</option>)}</select>
          <select aria-label="Strikes shown" value={radius} onChange={e => void select(expiry, Number(e.target.value))}>{[3, 5, 10].map(r => <option key={r} value={r}>±{r} strikes</option>)}</select></>}
      </div>
    </div>
    {error && <div className="alert flat">{error}</div>}
    {view === 'chain' && <div className="cols"><Chain index={index} expiry={expiry} radius={radius} atm={snap?.atm_strike ?? null} straddle={snap?.straddle_ltp ?? null} pct={snap?.straddle_pct_spot ?? null} status={snap?.data_status} />
      <SidePanels index={index} /></div>}
    {view === 'premium' && <div className="legacy"><PremiumIntelligence index={index} /><Benchmarks index={index} /></div>}
    {view === 'regime' && <div className="legacy"><MarketRegimes index={index} /></div>}
  </div>;
}

const oiL = (v: number | null | undefined) => v == null ? '—' : num(v / 1e5, 1);
const chg = (v: number | null | undefined) => v == null ? '—' : (v > 0 ? '+' : v < 0 ? '−' : '') + num(Math.abs(v) / 1e5, 1);

function Chain({ index, expiry, radius, atm, straddle, pct, status }: { index: string; expiry: string; radius: number; atm: number | null; straddle: number | null; pct: number | null; status?: string }) {
  const params = new URLSearchParams({ index, radius: String(radius) }); if (expiry) params.set('expiry', expiry);
  const c = useQuery({ queryKey: ['chain', params.toString()], queryFn: () => get<{ rows: { strike: number; ce: Quote | null; pe: Quote | null }[] }>('options/chain?' + params), refetchInterval: 2000 });
  const rows = c.data?.rows || [];
  return <section className="panel main" aria-label="Option chain">
    <div className="ph"><h2>{index} {shortExpiry(expiry)} · ATM {num(atm, 0)} · straddle <span className="num">{num(straddle)}</span> ({num(pct, 2)}% of spot)</h2>
      <span className="lbl">{status === 'LIVE' ? 'Live' : words(status || 'connecting')} · LTP, bid/ask, OI in lakh, OI change since open</span></div>
    <div className="tscroll"><table className="t">
      <thead><tr><th colSpan={4} style={{ textAlign: 'center', color: 'var(--up)' }}>CALLS</th><th></th><th colSpan={4} style={{ textAlign: 'center', color: 'var(--dn)' }}>PUTS</th></tr>
        <tr><th>OI chg</th><th>OI (L)</th><th>Bid / Ask</th><th>LTP</th><th style={{ textAlign: 'center' }}>Strike</th><th>LTP</th><th>Bid / Ask</th><th>OI (L)</th><th>OI chg</th></tr></thead>
      <tbody>{rows.map(r => { const ceItm = atm != null && r.strike < atm ? ' itm' : '', peItm = atm != null && r.strike > atm ? ' itm' : ''; return <tr key={r.strike} className={r.strike === atm ? 'atm' : ''}>
        <td className={'num ' + ((r.ce?.oi_change ?? 0) > 0 ? 'up' : (r.ce?.oi_change ?? 0) < 0 ? 'dn' : '')}>{chg(r.ce?.oi_change)}</td><td className={'num' + ceItm}>{oiL(r.ce?.oi)}</td>
        <td className={'num muted' + ceItm}>{num(r.ce?.bid)} / {num(r.ce?.ask)}</td><td className={'num' + ceItm} style={{ fontWeight: 600 }}>{num(r.ce?.ltp)}</td>
        <td className="k num">{num(r.strike, 0)}</td>
        <td className={'num' + peItm} style={{ fontWeight: 600 }}>{num(r.pe?.ltp)}</td><td className={'num muted' + peItm}>{num(r.pe?.bid)} / {num(r.pe?.ask)}</td>
        <td className={'num' + peItm}>{oiL(r.pe?.oi)}</td><td className={'num ' + ((r.pe?.oi_change ?? 0) > 0 ? 'up' : (r.pe?.oi_change ?? 0) < 0 ? 'dn' : '')}>{chg(r.pe?.oi_change)}</td></tr>; })}</tbody>
    </table>{!rows.length && <div className="empty2"><b>No option quotes</b><span>{c.isError ? c.error.message : 'Log in with Kite to stream the chain.'}</span></div>}</div>
  </section>;
}

function SidePanels({ index }: { index: string }) {
  const q = useQuery({ queryKey: ['markets-context', index], queryFn: () => get<Context>('markets/context?index=' + index), refetchInterval: 15000 });
  const x = q.data; const dte = x?.trading_dte;
  const dist = useQuery({ queryKey: ['distribution', index, '1Y', dte], queryFn: () => get<Dist>(`premiums/distribution?index=${index}&window=1Y&dte=${dte}&family=all_nearest&metric=straddle_pct_spot`), enabled: index === 'NIFTY' && dte != null && dte >= 1 && dte <= 5, staleTime: 600000 });
  const current = x?.ranks['1Y']?.current_pct ?? x?.premium?.current_pct ?? null;
  const hist = React.useMemo(() => {
    const vals = dist.data?.status === 'HISTORICAL' ? dist.data.observations.map(o => o.value) : [];
    if (!vals.length) return null;
    const lo = Math.min(...vals), hi = Math.max(...vals), bins = 14, w = (hi - lo) / bins || 1;
    const counts = Array(bins).fill(0); for (const v of vals) counts[Math.min(bins - 1, Math.floor((v - lo) / w))]++;
    const nowBin = current == null ? -1 : Math.max(0, Math.min(bins - 1, Math.floor((current - lo) / w)));
    const max = Math.max(...counts);
    return { counts, nowBin, max, lo, hi, mid: (lo + hi) / 2 };
  }, [dist.data, current]);
  const reg = (r: Regime, label: string) => <div><div className="lbl">{label}</div>{r ? <><div style={{ fontWeight: 600, marginTop: 3 }}><span className={r.direction === 'BEARISH' ? 'dn' : r.direction === 'BULLISH' ? 'up' : ''}>{words(r.direction)}</span> · {words(r.conviction)}</div>
    <div className="muted" style={{ fontSize: 12 }}>Vol {words(r.volatility_level).toLowerCase()}, {words(r.volatility_trend).toLowerCase()}</div></> : <div className="muted" style={{ marginTop: 3 }}>Not assessed yet</div>}</div>;
  return <aside className="side">
    <section className="panel" aria-label="Premium vs history">
      <div className="ph"><h2>ATM straddle vs history</h2><span className="lbl">% of spot · {dte ?? '?'} DTE</span></div>
      <div style={{ padding: '14px 16px', display: 'flex', flexDirection: 'column', gap: 12 }}>
        {index !== 'NIFTY' ? <p className="muted">BANK NIFTY history has not been validated, so there is no comparison.</p> : <>
          <div style={{ display: 'flex', gap: 22, flexWrap: 'wrap' }}>
            <div><div className="lbl">Now</div><div className="num" style={{ fontSize: 20, fontWeight: 600 }}>{current == null ? '—' : num(current, 2) + '%'}</div></div>
            <div><div className="lbl">1Y rank</div><div className="num" style={{ fontSize: 20, fontWeight: 600 }}>{ordinal(x?.ranks['1Y']?.percentile_rank)}</div></div>
            <div><div className="lbl">5Y rank</div><div className="num" style={{ fontSize: 20, fontWeight: 600 }}>{ordinal(x?.ranks['5Y']?.percentile_rank)}</div></div>
            <div><div className="lbl">Today</div><div style={{ fontSize: 14, fontWeight: 600, marginTop: 4 }} className={x?.premium_direction === 'CONTRACTING' ? 'up' : x?.premium_direction === 'EXPANDING' ? 'dn' : ''}>{words(x?.premium_direction)}</div></div>
          </div>
          {hist ? <><div className="hist" role="img" aria-label="1Y distribution of the ATM straddle at this DTE; the current bucket is highlighted">{hist.counts.map((c, i) => <i key={i} className={i === hist.nowBin ? 'now' : ''} style={{ height: (100 * c / hist.max) + '%' }} />)}</div>
            <div style={{ display: 'flex', justifyContent: 'space-between' }} className="lbl num"><span>{num(hist.lo, 2)}%</span><span>{num(hist.mid, 2)}%</span><span>{num(hist.hi, 2)}%</span></div></> :
            <p className="muted" style={{ fontSize: 12 }}>{x?.premium_reason ? words(x.premium_reason) : dist.isFetching ? 'Loading distribution…' : 'Distribution unavailable for this DTE.'}</p>}
        </>}
      </div>
    </section>
    <section className="panel" aria-label="Regime"><div className="ph"><h2>Regime</h2></div>
      <div style={{ padding: '12px 16px', display: 'grid', gridTemplateColumns: 'repeat(2, minmax(0, 1fr))', gap: 12 }}>{reg(x?.regime.intraday ?? null, 'Next 2–4 hours')}{reg(x?.regime.next_session ?? null, 'Next session')}</div></section>
    <Indicators panel={x?.indicators} index={index} />
  </aside>;
}

export function Indicators({ panel, index }: { panel?: Panel; index: string }) {
  return <section className="panel" aria-label="Technical indicators">
    <div className="ph"><h2>Indicators · {index} 5m</h2><span className="lbl">{panel?.candle_source ? words(panel.candle_source) : words(panel?.status || 'loading')}</span></div>
    {!panel || !panel.items.length ? <p className="muted" style={{ padding: 16 }}>{panel?.reason || 'Not computed yet.'}</p> :
      <div className="indg">{panel.items.map(i => <div key={i.key} className="ind2" title={i.detail || ''}><span className="lbl">{i.label}</span>
        <div className="v"><b className="num">{i.value == null ? '—' : num(i.value, ['pcr', 'bollinger', 'vix'].includes(i.key) ? 2 : 1)}</b>{i.signal && <span className={'sig ' + (i.tone || 'neutral')}>{i.signal}</span>}</div></div>)}</div>}
  </section>;
}

function Benchmarks({ index }: { index: string }) {
  const [win, setWin] = React.useState('5Y'); const [family, setFamily] = React.useState('all_nearest'); const [metric, setMetric] = React.useState('straddle_pct_spot'); const [dte, setDte] = React.useState('');
  const query = new URLSearchParams({ index, window: win, family, metric }); if (dte) query.set('dte', dte);
  const b = useQuery({ queryKey: ['benchmarks', query.toString()], queryFn: () => get<Benchmark>('benchmarks?' + query) });
  return <section className="panel"><div className="section-heading"><div><p className="eyebrow">EOD HISTORY</p><h2>Premium by trading days to expiry</h2></div><span className="badge">{b.data?.data_status || 'LOADING'}</span></div>
    <div className="filters">
      <label>History window<select value={win} onChange={e => setWin(e.target.value)}>{['5Y', '1Y', '3M', '4W'].map(x => <option key={x}>{x}</option>)}</select></label>
      <label>Expiry family<select value={family} onChange={e => setFamily(e.target.value)}><option value="all_nearest">All nearest</option><option value="weekly">Weekly</option><option value="monthly">Monthly</option></select></label>
      <label>Premium metric<select value={metric} onChange={e => setMetric(e.target.value)}><option value="straddle_pct_spot">Straddle</option><option value="ce_pct_spot">Call (CE)</option><option value="pe_pct_spot">Put (PE)</option></select></label>
      <label>Trading DTE<select value={dte} onChange={e => setDte(e.target.value)}><option value="">All 1–5</option>{[1, 2, 3, 4, 5].map(d => <option key={d}>{d}</option>)}</select></label>
    </div>
    {b.isPending ? <p role="status">Loading historical snapshot…</p> : b.isError ? <p role="alert">{b.error.message}</p> : b.data.data_status === 'NOT_AVAILABLE' ? <p className="muted">History unavailable: {b.data.reason}</p> : <>
      <div className="chart-header"><p className="muted">{win} · {family.replace('_', ' ')} · % of spot at each close · as of {b.data.as_of}</p><a className="btn sm" href={'/api/v1/benchmarks/export?' + query + '&version=' + b.data.benchmark_version}>Export CSV</a></div>
      <div className="chart" role="img" aria-label="Historical mean and median percentage of spot by DTE; exact values in the table below."><ResponsiveContainer width="100%" height="100%"><LineChart data={b.data.rows} margin={{ left: 0, right: 24, top: 16, bottom: 8 }}>
        <CartesianGrid strokeDasharray="3 5" vertical={false} stroke="var(--border)" /><XAxis dataKey="trading_dte" tickFormatter={v => `${v} DTE`} stroke="var(--muted)" /><YAxis tickFormatter={v => `${v}%`} width={60} stroke="var(--muted)" />
        <Tooltip formatter={v => `${num(Number(v), 3)}%`} contentStyle={{ background: 'var(--surface)', border: '1px solid var(--border)' }} /><Legend />
        <Line isAnimationActive={false} name="Mean %" type="linear" dataKey="mean" stroke="#3DD6B5" strokeWidth={2.5} dot={{ r: 3 }} /><Line isAnimationActive={false} name="Median %" type="linear" dataKey="median" stroke="#8D9EEB" strokeWidth={2} strokeDasharray="5 5" dot={false} /></LineChart></ResponsiveContainer></div>
      <div className="tscroll"><table className="t"><thead><tr>{['DTE', 'Samples', 'Mean %', 'Median %', 'P10', 'P25', 'P75', 'P90', 'Min', 'Max', 'Quality'].map(x => <th key={x}>{x}</th>)}</tr></thead>
        <tbody>{b.data.rows.map(r => <tr key={r.trading_dte}><td>{r.trading_dte} DTE</td><td className="num">{r.n_valid}</td>{(['mean', 'median', 'p10', 'p25', 'p75', 'p90', 'minimum', 'maximum'] as const).map(k => <td key={k} className="num">{num(r[k], 3)}</td>)}<td className="muted">{words(r.quality)}</td></tr>)}</tbody></table></div>
    </>}
  </section>;
}
