import React from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { NavLink, useNavigate } from 'react-router-dom';
import { act, get, invalidateAll, istDate, ist, rs, words, useSettings, ThemeContext } from './api';

type KiteStatus = { configured: boolean; authenticated: boolean; stream_status: string; session_status: string; error_code: string | null; is_market_open: boolean };
type FeedStatus = { enabled: boolean; session_bars: number; last_flush_at: string | null; error_code: string | null; tracked_tokens: number };
type Health = { as_of: string | null; data_status: string; summary: { validated_pairs?: number; matched_sessions?: number; scheduled_sessions?: number; exceptions?: number };
  sources: { id: string; filename: string; sha256: string; record_count: number }[]; premium_engine?: Record<string, any>; regime_engine?: Record<string, any>; execution_engine?: Record<string, any> };

const SECTIONS: [string, string][] = [['paper', 'Paper account'], ['charges', 'Charges'], ['real', 'Real orders'], ['risk', 'Risk limits'], ['system', 'Data & system'], ['display', 'Display']];

export function SettingsPage() {
  const q = useSettings(); const s = q.data; const client = useQueryClient(); const nav = useNavigate();
  const kite = useQuery({ queryKey: ['kite'], queryFn: () => get<KiteStatus>('kite/status'), refetchInterval: 10000 });
  const feed = useQuery({ queryKey: ['feed-status'], queryFn: () => get<FeedStatus>('feed/status'), refetchInterval: 30000 });
  const health = useQuery({ queryKey: ['health'], queryFn: () => get<Health>('health/sources'), refetchInterval: 60000 });
  const [theme, setTheme] = React.useContext(ThemeContext);
  const [limits, setLimits] = React.useState<{ daily_loss_limit: string; max_open_runs: string; margin_buffer_pct: string } | null>(null);
  const [capital, setCapital] = React.useState(''); const [resetOpen, setResetOpen] = React.useState(false); const [typed, setTyped] = React.useState('');
  const [msg, setMsg] = React.useState(''); const [error, setError] = React.useState(''); const [busy, setBusy] = React.useState(false); const [tech, setTech] = React.useState(false);
  const [active, setActive] = React.useState('paper');
  React.useEffect(() => { if (s && !limits) setLimits({ daily_loss_limit: String(s.limits.daily_loss_limit), max_open_runs: String(s.limits.max_open_runs), margin_buffer_pct: String(s.limits.margin_buffer_pct) }); }, [s, limits]);
  React.useEffect(() => { if (s && !capital) setCapital(String(s.paper_account.capital_rupees)); }, [s, capital]);
  async function run(fn: () => Promise<unknown>, ok: string) {
    setBusy(true); setError(''); setMsg('');
    try { await fn(); await invalidateAll(client); setMsg(ok); } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }
  const saveLimits = () => limits && run(() => act('execution/settings', 'PUT', { daily_loss_limit: Number(limits.daily_loss_limit), max_open_runs: Number(limits.max_open_runs), margin_buffer_pct: Number(limits.margin_buffer_pct) }), 'Risk limits saved.');
  const reset = () => run(async () => { await act('paper/account/reset', 'POST', { confirm: typed, capital: Number(capital) || undefined }); setResetOpen(false); setTyped(''); }, 'Paper account reset. A new paper journal has started.');
  const logout = () => run(async () => { await act('kite/disconnect', 'POST'); nav('/login'); }, 'Logged out of Kite.');
  const a = s?.paper_account; const healthy = kite.data?.authenticated && kite.data.stream_status === 'CONNECTED' && !feed.data?.error_code;
  const go = (id: string) => { setActive(id); document.getElementById(id)?.scrollIntoView({ behavior: 'smooth', block: 'start' }); };
  return <div className="page2" style={{ maxWidth: 1200 }}>
    <div className="cols">
      <nav className="side-nav" aria-label="Settings sections">{SECTIONS.map(([id, label]) => <a key={id} href={'#' + id} className={active === id ? 'on' : ''} onClick={e => { e.preventDefault(); go(id); }}>{label}</a>)}</nav>
      <div style={{ flex: '999 1 600px', minWidth: 0, display: 'flex', flexDirection: 'column', gap: 16 }}>
        {(msg || error) && <div className={'alert flat' + (msg ? ' w' : '')} role="status" style={msg ? { color: 'var(--up)', borderColor: 'var(--border)' } : undefined}>{msg || error}</div>}
        <section className="panel" id="paper" aria-label="Paper account">
          <div className="ph"><h2>Paper account</h2><span className="muted">Separate journal from Real</span></div>
          <div className="row2"><span>Starting virtual funds</span><span className="num">{rs(a?.capital_rupees)}{a?.started_at ? <span className="muted"> · since {istDate(a.started_at)}</span> : null}</span></div>
          <div className="row2"><span>Paper equity now</span><span className="num" style={{ fontWeight: 600 }}>{rs(a?.equity_rupees)} <span className="muted" style={{ fontWeight: 400 }}>· margin blocked {rs(a?.margin_blocked_rupees)} · available {rs(a?.available_rupees)}</span></span></div>
          <div className="row2"><span>Realized since start</span><span className="num">{rs(a?.realized_gross_rupees, true)} gross · −{rs(a?.charges_rupees)} charges · <b>{rs(a?.realized_net_rupees, true)} net</b></span></div>
          <div className="row2"><span>Margin model</span><span className="muted">Kite basket-margin API, the same call as a Real order (hedge benefit counted)</span></div>
          <div className="row2"><span>Start a fresh paper account</span><button className="btn danger" onClick={() => setResetOpen(o => !o)}>Reset paper journal…</button></div>
          {resetOpen && <div className="row2" style={{ background: 'var(--inset)' }}>
            <span className="muted" style={{ fontSize: 12, flex: '1 1 240px' }}>The current paper account is closed and kept in the Journal. All paper positions must be closed first.</span>
            <span style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}><label className="lbl">New funds (₹)<input className="num" value={capital} onChange={e => setCapital(e.target.value.replace(/[^0-9]/g, ''))} /></label>
              <label className="lbl">Type RESET<input value={typed} onChange={e => setTyped(e.target.value)} placeholder="RESET" autoComplete="off" style={{ width: 100, textAlign: 'left' }} /></label>
              <button className="btn danger" disabled={busy || typed.trim().toUpperCase() !== 'RESET'} onClick={reset}>Reset</button></span></div>}
        </section>

        <section className="panel" id="charges" aria-label="Charges">
          <div className="ph"><h2>Charges · Zerodha F&amp;O options</h2><span className="muted">Applied to Paper and Real alike</span></div>
          {s?.charges.items.map(c => <div className="row2" key={c.key}><span>{c.label}</span><span className="num muted">{c.value}</span></div>)}
          <div className="row2"><span>Rates last checked</span><span className="muted">{s?.charges.checked} · override in backend/.env (CHARGES_*) when Zerodha or NSE changes them</span></div>
        </section>

        <section className="panel" id="real" aria-label="Real orders">
          <div className="ph"><h2>Real orders</h2><span className="muted">Kite checks run on the sign-in page</span></div>
          <div className="row2"><span>Order type</span><span className="num muted">{s ? `LIMIT · ${s.broker.product} · ${s.broker.limit_buffer_pct}% through touch · cancel after ${s.broker.fill_timeout_seconds} s` : '—'}</span></div>
          <div className="row2"><span>Real orders on the server</span><span className={s?.broker.enabled ? 'up' : 'muted'}>{s?.broker.enabled ? 'Enabled (KITE_LIVE_ORDERS_ENABLED)' : 'Off (KITE_LIVE_ORDERS_ENABLED=false)'}</span></div>
          <div className="row2"><span>Static IP</span><span className={s?.static_ip.status === 'MATCH' ? 'up' : 'muted'}>{s ? `${words(s.static_ip.status)}${s.static_ip.current_ip ? ' · server ' + s.static_ip.current_ip : ''}` : '—'}</span></div>
          <div className="row2"><span>Full auto adjustments with real money</span><span className="muted">{s?.broker.full_auto_allowed ? 'On (EXEC_LIVE_FULL_AUTO)' : 'Off (Auto · confirm allowed)'}</span></div>
          <div className="row2"><span>Kite session</span><span style={{ display: 'flex', gap: 8, alignItems: 'center' }}><span className="muted">{kite.data?.authenticated ? 'Logged in · expires 06:00 IST' : 'Logged out'}</span>
            {kite.data?.authenticated ? <button className="btn" disabled={busy} onClick={logout}>Log out</button> : <NavLink className="btn pri" to="/login">Log in</NavLink>}</span></div>
          {s && s.history.length > 0 && <div className="row2"><span>Last mode change</span><span className="muted">{words(s.history[0].mode === 'LIVE' ? 'real' : 'paper')} at {ist(s.history[0].at)} · {istDate(s.history[0].at)}</span></div>}
        </section>

        <section className="panel" id="risk" aria-label="Risk limits">
          <div className="ph"><h2>Risk limits</h2><span className="muted">Per book · saved on the server</span></div>
          {limits && <>
            <div className="row2"><label htmlFor="dll">Daily loss limit (₹, after charges)</label><input id="dll" value={limits.daily_loss_limit} onChange={e => setLimits({ ...limits, daily_loss_limit: e.target.value.replace(/[^0-9.]/g, '') })} /></div>
            <div className="row2"><label htmlFor="mop">Max open positions</label><input id="mop" value={limits.max_open_runs} onChange={e => setLimits({ ...limits, max_open_runs: e.target.value.replace(/[^0-9]/g, '') })} /></div>
            <div className="row2"><label htmlFor="mb">Margin safety buffer (%)</label><input id="mb" value={limits.margin_buffer_pct} onChange={e => setLimits({ ...limits, margin_buffer_pct: e.target.value.replace(/[^0-9.]/g, '') })} /></div>
            <div className="foot"><button className="btn pri" disabled={busy} onClick={saveLimits}>Save limits</button></div></>}
        </section>

        <section className="panel" id="system" aria-label="Data and system">
          <div className="ph"><h2>Data &amp; system</h2><span className={healthy ? 'up' : 'warn-t'} style={{ fontWeight: 600 }}>{healthy ? 'All healthy' : kite.data?.authenticated ? 'Check feed' : 'Kite logged out'}</span></div>
          <div className="row2"><span>Live feed</span><span className="muted">{kite.data ? `${words(kite.data.stream_status)} · market ${kite.data.is_market_open ? 'open' : 'closed'}` : '…'}</span></div>
          <div className="row2"><span>Feed recorder</span><span className="muted">{feed.data ? (!feed.data.enabled ? 'Off' : `${feed.data.error_code ? words(feed.data.error_code) : 'Recording'} · ${feed.data.session_bars.toLocaleString('en-IN')} bars today · last write ${ist(feed.data.last_flush_at)}`) : '…'}</span></div>
          <div className="row2"><span>Historical archive (NSE EOD)</span><span className="muted">{health.data ? `As of ${health.data.as_of || 'not imported'} · ${(health.data.summary.validated_pairs ?? 0).toLocaleString('en-IN')} sessions validated` : '…'}</span></div>
          <div className="row2"><span>Engines</span><span className="muted">Premium · Regime · Indicators · Execution {health.data?.execution_engine?.error_code ? '(' + words(health.data.execution_engine.error_code) + ')' : 'running'}</span></div>
          <div className="row2"><span>Technical details</span><a href="#system" onClick={e => { e.preventDefault(); setTech(t => !t); }}>{tech ? 'Hide' : 'Show'} source files, import status and raw engine status</a></div>
          {tech && health.data && <div style={{ padding: '0 18px 16px', display: 'flex', flexDirection: 'column', gap: 8 }}>
            <div className="tscroll"><table className="t"><thead><tr><th>Source file</th><th>Records</th><th>SHA-256</th></tr></thead>
              <tbody>{health.data.sources.map(x => <tr key={x.id}><td>{x.filename}</td><td className="num">{x.record_count.toLocaleString('en-IN')}</td><td className="num muted" style={{ fontSize: 11 }}>{x.sha256.slice(0, 16)}…</td></tr>)}</tbody></table></div>
            <details><summary className="lbl">Raw engine status</summary><pre style={{ fontSize: 11, overflowX: 'auto' }}>{JSON.stringify({ premium: health.data.premium_engine, regime: health.data.regime_engine, execution: health.data.execution_engine }, null, 2)}</pre></details>
          </div>}
        </section>

        <section className="panel" id="display" aria-label="Display">
          <div className="ph"><h2>Display</h2></div>
          <div className="row2"><span>Theme</span><div className="seg">{[['light', 'Light'], ['dark', 'Dark'], ['system', 'System']].map(([k, l]) => <button key={k} className={theme === k ? 'on' : ''} onClick={() => setTheme(k)}>{l}</button>)}</div></div>
          <div className="row2"><span>Time zone</span><span className="muted">Asia/Kolkata (IST)</span></div>
        </section>
        <p className="disclaim">Fit scores and regime labels are rule-based evidence, not probabilities. Live premiums are compared against end-of-day history. Paper trading simulates fills against live quotes; real results can differ.</p>
      </div>
    </div>
  </div>;
}
