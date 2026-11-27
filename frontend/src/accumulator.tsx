import React from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { act, get, num, rs, rs2, pts, tone, explain, stratName, ist, istDate, shortExpiry, type ChargeSet } from './api';

type Factor = { key: string; label: string; weight: number; score: number | null; note: string; status: string };
type ScoreResult = { index: string; score: number | null; label: string | null; factors: Factor[]; skip: boolean; skip_reason: string | null; note: string };
type PreviewLeg = { action: string; option_type: string; strike: number; price: number | null; price_basis: string | null; tradingsymbol: string | null; quote_status: string };
type SpreadPreview = { status: string; legs: PreviewLeg[]; sell_strike: number; buy_strike: number; credit_points: number; credit_rupees: number; max_loss_points: number; max_loss_rupees: number; width: number; breakeven: number; quantity: number; lots: number; lot_size: number; expiry: string; index: string; spot: number; charges?: ChargeSet };
type Holding = { total_units: number; avg_cost: number; total_invested: number; current_price: number | null; current_value: number; unrealized_gain: number | null; pledge: { gross_value: number; haircut_pct: number; collateral_value: number }; reserve: number; etf_symbol: string; lots: { units: number; price_per_unit: number; at: string }[] };
type Sweep = { id: string; trade_date: string; gross_pnl: number; charges: number; net_pnl: number; action: string; amount_rupees: number; etf_units: number | null; etf_price: number | null; reserve_before: number; reserve_after: number; at: string };
type Run = { id: string; strategy: string; status: string; mode: string; expiry: string; opened_at: string; closed_at: string | null; realized_pnl: number | null; net_pnl: number | null; charges_rupees: number; config: Record<string, unknown>; legs: { id: string; strike: number; option_type: string; side: string; entry_price: number; exit_price: number | null; status: string; pnl_rupees?: number; ltp?: number }[] };
type Comparison = { etf: { invested: number; current_value: number; gain: number; gain_pct: number | null; xirr_pct: number | null }; sip: { invested: number; current_value: number; gain: number; gain_pct: number | null; xirr_pct: number | null } };

export function AccumulatorPage() {
  const client = useQueryClient();
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState('');
  const [lots, setLots] = React.useState(1);
  const [tab, setTab] = React.useState<'setup' | 'open' | 'closed' | 'sweeps' | 'compare'>('setup');
  const [sel, setSel] = React.useState<Set<string>>(new Set());

  const score = useQuery({ queryKey: ['ci-score'], queryFn: () => get<ScoreResult>('call-income/score'), refetchInterval: 30000 });
  const preview = useQuery({ queryKey: ['ci-preview', lots], queryFn: () => get<SpreadPreview>('call-income/preview?lots=' + lots), refetchInterval: 10000 });
  const holdings = useQuery({ queryKey: ['ci-holdings'], queryFn: () => get<Holding>('call-income/etf/holdings'), refetchInterval: 30000 });
  const sweeps = useQuery({ queryKey: ['ci-sweeps'], queryFn: () => get<Sweep[]>('call-income/sweeps'), refetchInterval: 60000 });
  const runs = useQuery({ queryKey: ['ci-runs'], queryFn: () => get<Run[]>('call-income/runs?limit=50'), refetchInterval: 15000 });
  const comparison = useQuery({ queryKey: ['ci-comparison'], queryFn: () => get<{ comparison: Comparison; etf_symbol: string }>('call-income/etf/comparison'), refetchInterval: 60000 });

  const openRuns = (runs.data || []).filter(r => r.status === 'OPEN');
  const closedRuns = (runs.data || []).filter(r => r.status !== 'OPEN');
  const h = holdings.data;

  const dayPnl = openRuns.reduce((s, r) => {
    return s + r.legs.reduce((ls, l) => {
      if (l.ltp == null) return ls;
      const diff = l.side === 'SELL' ? l.entry_price - l.ltp : l.ltp - l.entry_price;
      return ls + diff * (runs.data?.[0]?.config?.lot_size as number || 75);
    }, 0);
  }, 0);

  function toggleSel(id: string) {
    setSel(prev => { const n = new Set(prev); n.has(id) ? n.delete(id) : n.add(id); return n; });
  }
  function toggleAll() {
    if (sel.size === openRuns.length) setSel(new Set());
    else setSel(new Set(openRuns.map(r => r.id)));
  }

  async function openSpread() {
    setBusy(true); setError('');
    try {
      await act('call-income/open', 'POST', { index: 'NIFTY', lots });
      client.invalidateQueries({ queryKey: ['ci-runs'] });
      client.invalidateQueries({ queryKey: ['ci-preview'] });
    } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }

  async function closeRun(runId: string) {
    setBusy(true); setError('');
    try {
      await act('call-income/' + runId + '/close', 'POST');
      client.invalidateQueries({ queryKey: ['ci-runs'] });
      client.invalidateQueries({ queryKey: ['ci-holdings'] });
    } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }

  async function closeSelected() {
    setBusy(true); setError('');
    try {
      for (const id of sel) await act('call-income/' + id + '/close', 'POST');
      setSel(new Set());
      client.invalidateQueries({ queryKey: ['ci-runs'] });
      client.invalidateQueries({ queryKey: ['ci-holdings'] });
    } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }

  async function runSweep() {
    setBusy(true); setError('');
    try {
      await act('call-income/sweep', 'POST');
      client.invalidateQueries({ queryKey: ['ci-sweeps'] });
      client.invalidateQueries({ queryKey: ['ci-holdings'] });
      client.invalidateQueries({ queryKey: ['ci-comparison'] });
    } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }

  return <div className="page2">
    {/* ── summary strip ── */}
    <div className="panel strip">
      <div className="stat"><span className="lbl">{h?.etf_symbol || 'NIFTYBEES'}</span><span className="num">{h ? h.total_units + ' units' : '—'}</span></div>
      <div className="stat"><span className="lbl">Value</span><span className="num">{h ? rs(h.current_value) : '—'}</span></div>
      <div className="stat"><span className="lbl">Reserve</span><span className="num">{h ? rs(h.reserve) : '—'}</span></div>
      <div className="stat"><span className="lbl">Pledge</span><span className="num">{h ? rs(h.pledge.collateral_value) : '—'}</span></div>
      <div className="stat"><span className="lbl">Day P&L</span><span className={'num ' + tone(dayPnl)}>{rs(dayPnl, true)}</span></div>
      <div className="stat"><span className="lbl">Unrealised</span><span className={'num ' + tone(h?.unrealized_gain)}>{h?.unrealized_gain != null ? rs(h.unrealized_gain, true) : '—'}</span></div>
      <div className="stat"><span className="lbl">Mode</span><span className="badge">Paper</span></div>
    </div>

    {error && <div className="alert flat">{error}</div>}

    {/* ── tabs ── */}
    <div className="ptabs">
      {(['setup', 'open', 'closed', 'sweeps', 'compare'] as const).map(t =>
        <button key={t} className={'ptab' + (tab === t ? ' on' : '')} onClick={() => setTab(t)}>
          {t === 'setup' ? 'New spread' : t === 'open' ? `Open (${openRuns.length})` : t === 'closed' ? `Closed (${closedRuns.length})` : t === 'sweeps' ? 'Sweeps' : 'ETF vs SIP'}
        </button>
      )}
    </div>

    {/* ── setup tab ── */}
    {tab === 'setup' && <div className="cols">
      <div className="panel main">
        {score.data && <>
          <div className="ph">Market fit</div>
          {score.data.skip && <div className="alert w flat">Skipped: {explain(score.data.skip_reason || '')}</div>}
          {score.data.score != null
            ? <div className="strip" style={{ padding: '8px 12px' }}><span className="lbl">Score</span><span className={'num ' + (score.data.score >= 75 ? 'up' : score.data.score >= 55 ? '' : 'dn')}>{score.data.score} &middot; {score.data.label}</span></div>
            : <p className="muted" style={{ padding: '8px 12px' }}>Not enough data for a score</p>}
          <div className="tscroll"><table className="t">
            <thead><tr><th>Factor</th><th style={{ textAlign: 'right' }}>Score</th><th>Note</th></tr></thead>
            <tbody>{score.data.factors.map(f =>
              <tr key={f.key} className={f.status === 'MISSING' ? 'muted' : ''}>
                <td>{f.label}</td><td style={{ textAlign: 'right' }}>{f.score != null ? f.score + '/10' : '—'}</td><td className="muted">{f.note}</td>
              </tr>)}
            </tbody>
          </table></div>
        </>}

        {preview.data && preview.data.status !== 'QUOTES_INCOMPLETE' && <>
          <div className="ph" style={{ marginTop: 12 }}>Spread preview</div>
          <div className="strip" style={{ padding: '8px 12px', flexWrap: 'wrap', gap: 16 }}>
            <span><span className="lbl">Sell</span> <span className="num">{preview.data.sell_strike} CE</span></span>
            <span><span className="lbl">Buy</span> <span className="num">{preview.data.buy_strike} CE</span></span>
            <span><span className="lbl">Width</span> <span className="num">{preview.data.width} pts</span></span>
            <span><span className="lbl">Expiry</span> <span className="num">{shortExpiry(preview.data.expiry)}</span></span>
          </div>
          <div className="strip" style={{ padding: '8px 12px', flexWrap: 'wrap', gap: 16 }}>
            <span><span className="lbl">Credit</span> <span className="num up">{num(preview.data.credit_points)} pts &middot; {rs(preview.data.credit_rupees)}</span></span>
            <span><span className="lbl">Max loss</span> <span className="num dn">{num(preview.data.max_loss_points)} pts &middot; {rs(preview.data.max_loss_rupees)}</span></span>
            <span><span className="lbl">Breakeven</span> <span className="num">{num(preview.data.breakeven)}</span></span>
            <span><span className="lbl">Qty</span> <span className="num">{preview.data.quantity} ({preview.data.lots}L)</span></span>
          </div>
          {preview.data.charges && <div className="muted" style={{ padding: '4px 12px' }}>Est. charges: {rs2(preview.data.charges.total)}</div>}
        </>}
        {preview.data && preview.data.status === 'QUOTES_INCOMPLETE' && <p className="muted" style={{ padding: 12 }}>Waiting for live quotes…</p>}
      </div>

      <aside className="side">
        <div className="panel pad">
          <div className="ph">Open new spread</div>
          <label className="lbl" style={{ display: 'block', marginBottom: 8 }}>Lots
            <input type="number" min={1} max={50} value={lots} onChange={e => setLots(Math.max(1, Math.min(50, +e.target.value || 1)))} style={{ width: 60, marginLeft: 8 }} />
          </label>
          <button className="btn" onClick={openSpread} disabled={busy} style={{ width: '100%' }}>Open spread (Paper)</button>
        </div>
        {h && <div className="panel pad" style={{ marginTop: 8 }}>
          <div className="ph">Tax lots ({h.lots.length})</div>
          {h.lots.length > 0 ? <div className="tscroll"><table className="t">
            <thead><tr><th>Units</th><th>Cost</th><th>Date</th></tr></thead>
            <tbody>{h.lots.map((l, i) => <tr key={i}><td>{l.units}</td><td>{rs2(l.price_per_unit)}</td><td>{istDate(l.at)}</td></tr>)}</tbody>
          </table></div> : <p className="muted">No lots yet</p>}
        </div>}
        <div className="panel pad" style={{ marginTop: 8 }}>
          <button className="btn sm" onClick={runSweep} disabled={busy} style={{ width: '100%' }}>Run daily sweep</button>
        </div>
      </aside>
    </div>}

    {/* ── open positions tab ── */}
    {tab === 'open' && <div className="panel">
      <div className="ph">Open positions</div>
      {openRuns.length === 0 ? <p className="muted" style={{ padding: 12 }}>No open spreads.</p> : <>
        <div className="tscroll"><table className="t">
          <thead><tr>
            <th><input type="checkbox" checked={sel.size === openRuns.length && openRuns.length > 0} onChange={toggleAll} /></th>
            <th>Opened</th><th>Contract</th><th>Side</th><th>Qty</th><th>Entry</th><th>LTP</th><th>P&L pts</th><th>P&L ₹</th>
          </tr></thead>
          <tbody>{openRuns.flatMap(r => r.legs.map(l => {
            const lotSize = (r.config?.lot_size as number) || 75;
            const pnlPts = l.ltp != null ? (l.side === 'SELL' ? l.entry_price - l.ltp : l.ltp - l.entry_price) : null;
            const pnlRs = pnlPts != null ? pnlPts * lotSize : null;
            return <tr key={l.id} className={sel.has(r.id) ? 'sel' : ''}>
              <td><input type="checkbox" checked={sel.has(r.id)} onChange={() => toggleSel(r.id)} /></td>
              <td>{istDate(r.opened_at)}</td>
              <td>{l.strike} CE {shortExpiry(r.expiry)}</td>
              <td className={l.side === 'SELL' ? 'dn' : 'up'}>{l.side}</td>
              <td>{lotSize}</td>
              <td>{num(l.entry_price, 2)}</td>
              <td>{l.ltp != null ? num(l.ltp, 2) : '—'}</td>
              <td className={tone(pnlPts)}>{pnlPts != null ? num(pnlPts, 2) : '—'}</td>
              <td className={tone(pnlRs)}>{pnlRs != null ? rs(pnlRs, true) : '—'}</td>
            </tr>;
          }))}</tbody>
          <tfoot><tr>
            <td colSpan={7}></td>
            <td className="lbl">Net</td>
            <td className={tone(dayPnl)}>{rs(dayPnl, true)}</td>
          </tr></tfoot>
        </table></div>
        <div className="foot">
          <button className="btn sm" disabled={sel.size === 0 || busy} onClick={closeSelected}>Close selected ({sel.size})</button>
        </div>
      </>}
    </div>}

    {/* ── closed positions tab ── */}
    {tab === 'closed' && <div className="panel">
      <div className="ph">Closed spreads</div>
      {closedRuns.length === 0 ? <p className="muted" style={{ padding: 12 }}>No closed spreads yet.</p> :
        <div className="tscroll"><table className="t">
          <thead><tr><th>Date</th><th>Sell</th><th>Buy</th><th>Status</th><th>Gross P&L</th><th>Charges</th><th>Net P&L</th></tr></thead>
          <tbody>{closedRuns.map(r => <tr key={r.id}>
            <td>{istDate(r.opened_at)}</td>
            <td>{r.legs.find(l => l.side === 'SELL')?.strike} CE</td>
            <td>{r.legs.find(l => l.side === 'BUY')?.strike} CE</td>
            <td><span className={'badge ' + (r.status === 'STOPPED' ? 'w' : '')}>{r.status}</span></td>
            <td className={tone(r.realized_pnl)}>{r.realized_pnl != null ? rs(r.realized_pnl, true) : '—'}</td>
            <td>{rs2(r.charges_rupees)}</td>
            <td className={tone(r.net_pnl)}>{r.net_pnl != null ? rs(r.net_pnl, true) : '—'}</td>
          </tr>)}</tbody>
        </table></div>}
    </div>}

    {/* ── sweeps tab ── */}
    {tab === 'sweeps' && <div className="panel">
      <div className="ph">Daily sweep history</div>
      {!(sweeps.data || []).length ? <p className="muted" style={{ padding: 12 }}>No sweeps yet.</p> :
        <div className="tscroll"><table className="t">
          <thead><tr><th>Date</th><th>Net P&L</th><th>Action</th><th>Amount</th><th>ETF units</th><th>Reserve after</th></tr></thead>
          <tbody>{(sweeps.data || []).map(s => <tr key={s.id}>
            <td>{s.trade_date}</td>
            <td className={tone(s.net_pnl)}>{rs(s.net_pnl, true)}</td>
            <td>{s.action.replace(/_/g, ' ')}</td>
            <td>{rs(s.amount_rupees)}</td>
            <td>{s.etf_units ?? '—'}</td>
            <td>{rs(s.reserve_after)}</td>
          </tr>)}</tbody>
        </table></div>}
    </div>}

    {/* ── comparison tab ── */}
    {tab === 'compare' && <div className="panel">
      <div className="ph">ETF accumulator vs monthly SIP</div>
      {!comparison.data ? <p className="muted" style={{ padding: 12 }}>No comparison data yet.</p> : (() => {
        const c = comparison.data.comparison;
        return <div className="tscroll"><table className="t">
          <thead><tr><th></th><th>Accumulator</th><th>Monthly SIP</th></tr></thead>
          <tbody>
            <tr><td className="lbl">Invested</td><td>{rs(c.etf.invested)}</td><td>{rs(c.sip.invested)}</td></tr>
            <tr><td className="lbl">Current value</td><td>{rs(c.etf.current_value)}</td><td>{rs(c.sip.current_value)}</td></tr>
            <tr><td className="lbl">Gain</td><td className={tone(c.etf.gain)}>{rs(c.etf.gain, true)}</td><td className={tone(c.sip.gain)}>{rs(c.sip.gain, true)}</td></tr>
            <tr><td className="lbl">Gain %</td><td className={tone(c.etf.gain_pct)}>{c.etf.gain_pct != null ? pts(c.etf.gain_pct, 1) + '%' : '—'}</td><td className={tone(c.sip.gain_pct)}>{c.sip.gain_pct != null ? pts(c.sip.gain_pct, 1) + '%' : '—'}</td></tr>
            <tr><td className="lbl">XIRR</td><td className={tone(c.etf.xirr_pct)}>{c.etf.xirr_pct != null ? num(c.etf.xirr_pct, 1) + '%' : '—'}</td><td className={tone(c.sip.xirr_pct)}>{c.sip.xirr_pct != null ? num(c.sip.xirr_pct, 1) + '%' : '—'}</td></tr>
          </tbody>
        </table></div>;
      })()}
    </div>}
  </div>;
}
