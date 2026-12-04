import React from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { get, act, num, rs, pts, tone, type PbsView } from './api';
import { PbsPanel } from './positions';
import { DeltaStrip } from './delta';

type Feed = { id: string; filename: string; dte: string; regime: string; label: string; source: string; n_real_days: number };
type ReplayLeg = { id: string; option_type: string; side: string; strike: number; quantity: number; entry_price: number; ltp: number; status: string; pnl_points: number; pnl_rupees: number; tradingsymbol: string; entry_basis: string; exit_price: number | null; premium_delta?: number | null };
type PathPoint = { second: number; time: string; spot: number; pnl_points: number; lower: number; upper: number; stage: string };
type ReplayState = {
  status: 'RUNNING' | 'FINISHED' | 'STOPPED' | 'NO_SESSION';
  exit_reason?: string | null;
  feed_id?: string;
  speed?: string;
  tick?: number;
  total_ticks?: number;
  progress_pct?: number;
  timestamp?: string;
  spot?: number;
  pbs?: PbsView;
  legs?: ReplayLeg[];
  totals?: { pnl_rupees: number; net_pnl_rupees: number; pnl_points: number; peak_pnl_points: number; worst_pnl_points: number; entry_credit: number; combined_premium: number; slippage_total: number; complete: boolean; premium_change_rupees?: number | null };
  entry?: { spot: number; call_fill: number; put_fill: number; credit: number; call_strike: number; put_strike: number };
  milestones?: { second: number; time: string; stage: string; pnl: number }[];
  path?: PathPoint[];
  lot_size?: number;
};

const SPEEDS = ['1x', '10x', '60x', 'max'] as const;
const DTES = ['DTE1', 'DTE2', 'DTE3', 'DTE4', 'DTE5'];
const REGIMES = ['volatile', 'whipsaw', 'trending', 'calm'];


export function ReplayControls({ embedded }: { embedded?: boolean }) {
  const client = useQueryClient();
  const [dte, setDte] = React.useState('DTE3');
  const [regime, setRegime] = React.useState('calm');
  const [speed, setSpeed] = React.useState<string>('1x');
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState('');

  const feeds = useQuery({ queryKey: ['replay-feeds'], queryFn: () => get<{ feeds: Feed[] }>('replay/feeds') });
  const state = useQuery({ queryKey: ['replay-state'], queryFn: () => get<ReplayState>('replay/state'), refetchInterval: 500 });

  const isRunning = state.data?.status === 'RUNNING';
  const isFinished = state.data?.status === 'FINISHED' || state.data?.status === 'STOPPED';
  const hasSession = state.data?.status !== 'NO_SESSION' && state.data?.status != null;

  const selectedFeed = React.useMemo(() => {
    if (!feeds.data?.feeds) return null;
    return feeds.data.feeds.find(f => f.dte === dte && f.regime === regime) || null;
  }, [feeds.data, dte, regime]);

  async function start() {
    if (!selectedFeed) return;
    setBusy(true); setError('');
    try {
      await act('replay/start', 'POST', { feed_id: selectedFeed.id, speed });
      void client.invalidateQueries({ queryKey: ['replay-state'] });
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }

  async function stop() {
    setBusy(true); setError('');
    try {
      await act('replay/stop', 'POST');
      void client.invalidateQueries({ queryKey: ['replay-state'] });
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }

  async function changeSpeed(s: string) {
    setSpeed(s);
    if (isRunning) {
      try { await act('replay/speed', 'POST', { speed: s }); } catch {}
    }
  }

  const s = state.data;

  return <>
    {!embedded && <div className="replay-banner">REPLAY MODE \u2014 Synthetic Bank Nifty feed \u00b7 Lot size 25</div>}

    <section className="panel">
      <div className="ph"><h2>Feed selector</h2><span className="tag replay">REPLAY</span></div>
      <div className="replay-controls">
        <label className="lbl">DTE bucket
          <select value={dte} onChange={e => setDte(e.target.value)} disabled={isRunning}>
            {DTES.map(d => <option key={d} value={d}>{d} ({d === 'DTE1' ? 'Thu expiry' : d === 'DTE2' ? 'Wed' : d === 'DTE3' ? 'Tue' : d === 'DTE4' ? 'Mon' : 'Fri'})</option>)}
          </select>
        </label>
        <label className="lbl">Regime
          <select value={regime} onChange={e => setRegime(e.target.value)} disabled={isRunning}>
            {REGIMES.map(r => <option key={r} value={r}>{r.charAt(0).toUpperCase() + r.slice(1)}</option>)}
          </select>
        </label>
        <label className="lbl">Speed
          <select value={speed} onChange={e => changeSpeed(e.target.value)}>
            {SPEEDS.map(s => <option key={s} value={s}>{s === 'max' ? 'Max (instant)' : s}</option>)}
          </select>
        </label>
        <div className="replay-actions">
          {!isRunning && <button className="btn pri" disabled={busy || !selectedFeed} onClick={start}>
            {isFinished ? 'Restart' : 'Start'} replay
          </button>}
          {isRunning && <button className="btn danger" disabled={busy} onClick={stop}>Stop</button>}
        </div>
      </div>
      {selectedFeed && <p className="muted" style={{ padding: '0 16px 12px', fontSize: 12 }}>
        Feed: {selectedFeed.label} \u00b7 {selectedFeed.source === 'real' ? `${selectedFeed.n_real_days} real days` : selectedFeed.source} \u00b7 {selectedFeed.filename}
      </p>}
      {!selectedFeed && feeds.data && <p className="muted" style={{ padding: '0 16px 12px', fontSize: 12 }}>No feed for {dte} \u00d7 {regime}</p>}
      {error && <div className="alert" style={{ margin: '0 16px 12px' }}>{error}</div>}
    </section>

    {hasSession && s && <>
      <section className="panel">
        <div className="ph">
          <h2>Replay progress</h2>
          <span className={'tag' + (s.status === 'RUNNING' ? ' b' : s.status === 'FINISHED' ? (s.exit_reason?.startsWith('BOUNDARY') ? ' warn' : '') : ' warn')}>
            {s.status === 'RUNNING' ? `Playing ${s.speed}` : s.exit_reason || s.status}
          </span>
        </div>
        <div className="replay-progress-bar">
          <div className="replay-progress-fill" style={{ width: `${s.progress_pct || 0}%` }} />
        </div>
        <div className="replay-info">
          <span>Time: <b>{s.timestamp}</b></span>
          <span>Tick: {s.tick?.toLocaleString()} / {s.total_ticks?.toLocaleString()}</span>
          <span>Spot: <b>{num(s.spot, 1)}</b></span>
          <span className={tone(s.totals?.pnl_points)}>P&L: <b>{pts(s.totals?.pnl_points)}</b> pts ({rs(s.totals?.pnl_rupees, true)})</span>
        </div>
      </section>

      {s.legs && s.legs.length > 0 && <DeltaStrip total={s.totals?.premium_change_rupees} warmup="Builds after 2 minutes of replay time"
        legs={s.legs.map(l => ({ label: `${Number(l.strike)} ${l.option_type}`, delta: l.premium_delta ?? null }))} />}

      {s.pbs && <PbsPanel pbs={s.pbs} />}

      {s.legs && s.legs.length > 0 && <section className="panel">
        <div className="ph"><h2>Legs</h2><span className="tag">{s.legs.every(l => l.status === 'OPEN') ? 'OPEN' : 'CLOSED'}</span></div>
        <div className="tscroll"><table className="t">
          <thead><tr><th className="l">Contract</th><th>Side</th><th>Qty</th><th>Entry</th><th>{isFinished ? 'Exit' : 'LTP'}</th><th>P&L pts</th><th>P&L \u20b9</th></tr></thead>
          <tbody>{s.legs.map(l => <tr key={l.id}>
            <td className="l"><b>{Number(l.strike)} {l.option_type}</b></td>
            <td><span className={'tag ' + (l.side === 'SELL' ? 's' : 'b')}>{l.side}</span></td>
            <td className="num">{l.quantity}</td>
            <td className="num">{num(l.entry_price)}</td>
            <td className="num">{num(isFinished && l.exit_price ? l.exit_price : l.ltp)}</td>
            <td className={'num ' + tone(l.pnl_points)}>{pts(l.pnl_points)}</td>
            <td className={'num ' + tone(l.pnl_rupees)}>{rs(l.pnl_rupees, true)}</td>
          </tr>)}</tbody>
          {s.totals && <tfoot><tr>
            <td className="l">Net</td><td></td><td></td><td></td><td></td>
            <td className={'num ' + tone(s.totals.pnl_points)}>{pts(s.totals.pnl_points)}</td>
            <td className={'num ' + tone(s.totals.pnl_rupees)}>{rs(s.totals.pnl_rupees, true)}</td>
          </tr></tfoot>}
        </table></div>
      </section>}

      {s.totals && <section className="panel">
        <div className="ph"><h2>Summary</h2></div>
        <dl className="kvgrid" style={{ padding: '10px 16px' }}>
          <div><dt className="lbl">Entry credit</dt><dd className="num">{num(s.totals.entry_credit)} pts</dd></div>
          <div><dt className="lbl">Combined premium</dt><dd className="num">{num(s.totals.combined_premium)} pts</dd></div>
          <div><dt className="lbl">Peak P&L</dt><dd className="num up">{pts(s.totals.peak_pnl_points)}</dd></div>
          <div><dt className="lbl">Worst P&L</dt><dd className={'num ' + tone(s.totals.worst_pnl_points)}>{pts(s.totals.worst_pnl_points)}</dd></div>
          <div><dt className="lbl">Slippage (round-trip)</dt><dd className="num">{num(s.totals.slippage_total)} pts</dd></div>
          <div><dt className="lbl">Lot size</dt><dd className="num">{s.lot_size}</dd></div>
        </dl>
      </section>}
    </>}
  </>;
}


export function ReplayPage() {
  const client = useQueryClient();
  const [dte, setDte] = React.useState('DTE3');
  const [regime, setRegime] = React.useState('calm');
  const [speed, setSpeed] = React.useState<string>('1x');
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState('');

  const feeds = useQuery({ queryKey: ['replay-feeds'], queryFn: () => get<{ feeds: Feed[] }>('replay/feeds') });
  const state = useQuery({ queryKey: ['replay-state'], queryFn: () => get<ReplayState>('replay/state'), refetchInterval: 500 });

  const isRunning = state.data?.status === 'RUNNING';
  const isFinished = state.data?.status === 'FINISHED' || state.data?.status === 'STOPPED';
  const hasSession = state.data?.status !== 'NO_SESSION' && state.data?.status != null;

  const selectedFeed = React.useMemo(() => {
    if (!feeds.data?.feeds) return null;
    return feeds.data.feeds.find(f => f.dte === dte && f.regime === regime) || null;
  }, [feeds.data, dte, regime]);

  async function start() {
    if (!selectedFeed) return;
    setBusy(true); setError('');
    try {
      await act('replay/start', 'POST', { feed_id: selectedFeed.id, speed });
      void client.invalidateQueries({ queryKey: ['replay-state'] });
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }

  async function stop() {
    setBusy(true); setError('');
    try {
      await act('replay/stop', 'POST');
      void client.invalidateQueries({ queryKey: ['replay-state'] });
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }

  async function changeSpeed(s: string) {
    setSpeed(s);
    if (isRunning) {
      try { await act('replay/speed', 'POST', { speed: s }); } catch {}
    }
  }

  const s = state.data;

  return <div className="page2">
    <div className="replay-banner">REPLAY MODE — Synthetic Bank Nifty feed · Lot size 25</div>

    <div className="replay-layout">
      <section className="panel">
        <div className="ph"><h2>Feed selector</h2></div>
        <div className="replay-controls">
          <label className="lbl">DTE bucket
            <select value={dte} onChange={e => setDte(e.target.value)} disabled={isRunning}>
              {DTES.map(d => <option key={d} value={d}>{d} ({d === 'DTE1' ? 'Thu expiry' : d === 'DTE2' ? 'Wed' : d === 'DTE3' ? 'Tue' : d === 'DTE4' ? 'Mon' : 'Fri'})</option>)}
            </select>
          </label>
          <label className="lbl">Regime
            <select value={regime} onChange={e => setRegime(e.target.value)} disabled={isRunning}>
              {REGIMES.map(r => <option key={r} value={r}>{r.charAt(0).toUpperCase() + r.slice(1)}</option>)}
            </select>
          </label>
          <label className="lbl">Speed
            <select value={speed} onChange={e => changeSpeed(e.target.value)}>
              {SPEEDS.map(s => <option key={s} value={s}>{s === 'max' ? 'Max (instant)' : s}</option>)}
            </select>
          </label>
          <div className="replay-actions">
            {!isRunning && <button className="btn pri" disabled={busy || !selectedFeed} onClick={start}>
              {isFinished ? 'Restart' : 'Start'} replay
            </button>}
            {isRunning && <button className="btn danger" disabled={busy} onClick={stop}>Stop</button>}
          </div>
        </div>
        {selectedFeed && <p className="muted" style={{ padding: '0 16px 12px', fontSize: 12 }}>
          Feed: {selectedFeed.label} · {selectedFeed.source === 'real' ? `${selectedFeed.n_real_days} real days` : selectedFeed.source} · {selectedFeed.filename}
        </p>}
        {!selectedFeed && feeds.data && <p className="muted" style={{ padding: '0 16px 12px', fontSize: 12 }}>No feed for {dte} × {regime}</p>}
        {error && <div className="alert" style={{ margin: '0 16px 12px' }}>{error}</div>}
      </section>

      {hasSession && s && <>
        <section className="panel">
          <div className="ph">
            <h2>Replay progress</h2>
            <span className={'tag' + (s.status === 'RUNNING' ? ' b' : s.status === 'FINISHED' ? (s.exit_reason?.startsWith('BOUNDARY') ? ' warn' : '') : ' warn')}>
              {s.status === 'RUNNING' ? `Playing ${s.speed}` : s.exit_reason || s.status}
            </span>
          </div>
          <div className="replay-progress-bar">
            <div className="replay-progress-fill" style={{ width: `${s.progress_pct || 0}%` }} />
          </div>
          <div className="replay-info">
            <span>Time: <b>{s.timestamp}</b></span>
            <span>Tick: {s.tick?.toLocaleString()} / {s.total_ticks?.toLocaleString()}</span>
            <span>Spot: <b>{num(s.spot, 1)}</b></span>
            <span className={tone(s.totals?.pnl_points)}>P&L: <b>{pts(s.totals?.pnl_points)}</b> pts ({rs(s.totals?.pnl_rupees, true)})</span>
          </div>
        </section>

        <div className="replay-panels">
          {s.pbs && <PbsPanel pbs={s.pbs} />}

          <section className="panel">
            <div className="ph"><h2>Legs</h2><span className="tag">{s.legs?.every(l => l.status === 'OPEN') ? 'OPEN' : 'CLOSED'}</span></div>
            <div className="tscroll"><table className="t">
              <thead><tr><th className="l">Contract</th><th>Side</th><th>Qty</th><th>Entry</th><th>{isFinished ? 'Exit' : 'LTP'}</th><th>P&L pts</th><th>P&L ₹</th></tr></thead>
              <tbody>{s.legs?.map(l => <tr key={l.id}>
                <td className="l"><b>{Number(l.strike)} {l.option_type}</b></td>
                <td><span className={'tag ' + (l.side === 'SELL' ? 's' : 'b')}>{l.side}</span></td>
                <td className="num">{l.quantity}</td>
                <td className="num">{num(l.entry_price)}</td>
                <td className="num">{num(isFinished && l.exit_price ? l.exit_price : l.ltp)}</td>
                <td className={'num ' + tone(l.pnl_points)}>{pts(l.pnl_points)}</td>
                <td className={'num ' + tone(l.pnl_rupees)}>{rs(l.pnl_rupees, true)}</td>
              </tr>)}</tbody>
              {s.totals && <tfoot><tr>
                <td className="l">Net</td><td></td><td></td><td></td><td></td>
                <td className={'num ' + tone(s.totals.pnl_points)}>{pts(s.totals.pnl_points)}</td>
                <td className={'num ' + tone(s.totals.pnl_rupees)}>{rs(s.totals.pnl_rupees, true)}</td>
              </tr></tfoot>}
            </table></div>
          </section>

          {s.totals && <section className="panel">
            <div className="ph"><h2>Summary</h2></div>
            <dl className="kvgrid" style={{ padding: '10px 16px' }}>
              <div><dt className="lbl">Entry credit</dt><dd className="num">{num(s.totals.entry_credit)} pts</dd></div>
              <div><dt className="lbl">Combined premium</dt><dd className="num">{num(s.totals.combined_premium)} pts</dd></div>
              <div><dt className="lbl">Peak P&L</dt><dd className="num up">{pts(s.totals.peak_pnl_points)}</dd></div>
              <div><dt className="lbl">Worst P&L</dt><dd className={'num ' + tone(s.totals.worst_pnl_points)}>{pts(s.totals.worst_pnl_points)}</dd></div>
              <div><dt className="lbl">Slippage (round-trip)</dt><dd className="num">{num(s.totals.slippage_total)} pts</dd></div>
              <div><dt className="lbl">Lot size</dt><dd className="num">{s.lot_size}</dd></div>
            </dl>
          </section>}

          {s.milestones && s.milestones.length > 0 && <section className="panel">
            <div className="ph"><h2>Milestones</h2></div>
            <ul className="logl">{s.milestones.map((m, i) => <li key={i}>
              <time>{m.time}</time>
              <div><b>Stage {m.stage}</b> <span className="muted">at tick {m.second}, P&L {pts(m.pnl)} pts</span></div>
            </li>)}</ul>
          </section>}
        </div>
      </>}
    </div>
  </div>;
}
