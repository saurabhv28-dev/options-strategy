import React from 'react';
import { createRoot } from 'react-dom/client';
import { BrowserRouter, NavLink, Navigate, Route, Routes, useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { QueryClient, QueryClientProvider, useQueryClient } from '@tanstack/react-query';
import './style.css';
import './desk.css';
import { MarketConnection } from './live';
import { act, get, invalidateAll, num, pts, rs, tone, useDesk, useSettings, explain, ThemeContext, ReplayContext, type Settings } from './api';
import { JournalPage } from './journal';
import { SettingsPage } from './settings';
import { LoginPage } from './login';
import { RecorderControl } from './recorder';
import { LossPopup } from './exits';
import { ReviewPage } from './review';
import { DiagonalPage } from './diagonal';
import { CockpitPage } from './cockpit';
import { CashPage } from './cash';
import { StrategyReplayPage } from './strategy-replay';
const TABS: [string, string][] = [['/cockpit', 'Cockpit'], ['/cash', 'Cash'], ['/review', 'Review'], ['/strategy-replay', 'Strategy Replay'], ['/journal', 'Journal'], ['/settings', 'Settings']];

function useTheme() {
  const read = () => { try { return localStorage.getItem('theme') || 'dark'; } catch { return 'dark'; } };
  const [theme, setTheme] = React.useState(read);
  React.useEffect(() => { document.documentElement.dataset.theme = theme; try { localStorage.setItem('theme', theme); } catch { /* private mode */ } }, [theme]);
  return [theme, setTheme] as const;
}

/** Paper / Real / Replay switch. Real needs the server checks and the typed confirmation REAL. */
function ModeSwitch() {
  const desk = useDesk().data; const settings = useSettings(); const client = useQueryClient();
  const replay = React.useContext(ReplayContext);
  const [open, setOpen] = React.useState(false); const [typed, setTyped] = React.useState(''); const [busy, setBusy] = React.useState(false); const [error, setError] = React.useState('');
  const live = desk?.mode === 'LIVE';
  async function switchTo(mode: 'PAPER' | 'LIVE') {
    setBusy(true); setError('');
    try { await act('execution/settings', 'PUT', { mode, confirm: mode === 'LIVE' ? typed : undefined }); setOpen(false); setTyped(''); replay.setActive(false); await invalidateAll(client); }
    catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }
  async function recheck() { setBusy(true); try { client.setQueryData(['exec-settings'], await get<Settings>('execution/settings?refresh=true')); } catch (e) { setError((e as Error).message); } finally { setBusy(false); } }
  const s = settings.data;
  return <>
    <div className="seg" role="group" aria-label="Execution mode">
      <button className={!live && !replay.active ? 'on' : ''} disabled={busy || !desk} onClick={() => { if (live) switchTo('PAPER'); replay.setActive(false); setOpen(false); }}>Paper</button>
      <button className={live && !replay.active ? 'on real' : ''} disabled={busy || !desk} onClick={() => { if (!live && !replay.active) { setOpen(o => !o); void settings.refetch(); } else if (replay.active) { replay.setActive(false); } }}>Real</button>
      <button className={replay.active ? 'on replay' : ''} disabled={busy || !desk} onClick={() => { if (!replay.active) { replay.setActive(true); setOpen(false); } }}>Replay</button>
    </div>
    {open && !live && !replay.active && <div className="pop" role="dialog" aria-label="Switch to Real">
      <div className="ph"><h2>Switch to Real money</h2><button className="btn sm" onClick={() => setOpen(false)}>Close</button></div>
      {!s ? <p className="muted" style={{ padding: 16 }}>Loading checks…</p> : <>
        <ul className="checklist">{s.checks.map(c => <li key={c.key} className={c.ok ? '' : 'bad'}><span className="mk">{c.ok ? '✓' : '✕'}</span><div><b>{c.label}</b>{c.detail && <span>{c.detail}</span>}</div></li>)}</ul>
        <div style={{ padding: '12px 16px', display: 'flex', flexDirection: 'column', gap: 8 }}>
          <span className="muted" style={{ fontSize: 12 }}>Orders go to Zerodha as LIMIT orders {s.broker.limit_buffer_pct}% through the touch, hedges first. Each entry needs the Kite basket margin plus a {s.broker.margin_buffer_pct}% buffer.</span>
          <label className="lbl">Type {s.confirm_text} to trade with real money<input value={typed} onChange={e => setTyped(e.target.value)} placeholder={s.confirm_text} autoComplete="off" /></label>
          {error && <div className="alert flat">{error}</div>}
          <div style={{ display: 'flex', gap: 8, justifyContent: 'flex-end' }}><button className="btn" disabled={busy} onClick={recheck}>Re-check</button>
            <button className="btn real" disabled={busy || !s.can_switch_to_live || typed.trim().toUpperCase() !== s.confirm_text} onClick={() => switchTo('LIVE')}>Switch to Real</button></div>
        </div></>}
    </div>}
  </>;
}

function TopBar() {
  const [params] = useSearchParams(); const q = useDesk(); const d = q.data;
  const live = d?.mode === 'LIVE';
  const replay = React.useContext(ReplayContext);
  const replayActive = replay.active || d?.replay?.active === true;
  const keep = new URLSearchParams(); if (params.get('index')) keep.set('index', params.get('index')!);
  const feedOk = d?.kite.authenticated && d.kite.stream_status === 'CONNECTED';
  return <header className={'top' + (live ? ' real' : '') + (replayActive ? ' replay-top' : '')}>
    <div className="brand2"><span className="logo2">OI</span><strong>Options Desk</strong>{replayActive && <span className="replay-badge">REPLAY</span>}</div>
    <nav className="tabs" aria-label="Main">{TABS.map(([to, label]) => <NavLink key={to} to={to + (keep.toString() ? '?' + keep : '')}>{label}</NavLink>)}</nav>
    <div className="right">
      {(['NIFTY', 'BANKNIFTY'] as const).map(i => { const x = d?.indices[i]; return <div className="kv" key={i}><span className="lbl">{i}</span>
        <span className="num">{num(x?.spot, 2)} <span className={tone(x?.change_pct)}>{x?.change_pct == null ? '' : pts(x.change_pct) + '%'}</span></span></div>; })}
      <div className="kv"><span className="lbl">INDIA VIX</span><span className="num">{num(d?.vix.value, 2)} <span className={tone(d?.vix.change_pct)}>{d?.vix.change_pct == null ? '' : pts(d.vix.change_pct, 1) + '%'}</span></span></div>
      <div className="kv"><span className="lbl">MARKET · KITE</span><span style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
        <span className={'dot ' + (!d ? '' : feedOk ? 'ok' : d.kite.authenticated ? 'warn' : 'bad')} />
        {!d ? '…' : (d.market.open ? 'Open' : 'Closed') + ' · ' + (!d.kite.authenticated ? 'Kite logged out' : feedOk ? 'Live' : 'Feed ' + d.kite.stream_status.toLowerCase())}</span></div>
      <RecorderControl />
      <ModeSwitch />
      <div className="kv"><span className="lbl">{d?.funds.label || 'FUNDS'}</span><span className="num">{d?.funds.status === 'OK' ? rs(d.funds.available_rupees) : d ? explain(d.funds.status) : '—'}</span></div>
    </div>
  </header>;
}

function Desk() {
  const desk = useDesk(); const loc = useLocation(); const nav = useNavigate();
  const viewOnly = (() => { try { return sessionStorage.getItem('view-only') === '1'; } catch { return false; } })();
  React.useEffect(() => {
    // Without a Kite session the desk opens on the sign-in page (unless the user chose to look around without one).
    if (desk.data && desk.data.kite.configured && !desk.data.kite.authenticated && !viewOnly && !['/login', '/strategy-replay'].includes(loc.pathname)) nav('/login', { replace: true });
  }, [desk.data, viewOnly, loc.pathname, nav]);
  return <div className="desk"><TopBar /><LossPopup />
    {!!desk.data?.square_off_pending && <div className="page2" style={{ paddingBottom: 0 }}>
      <div className="alert w flat" role="alert">15:15 IST square-off pending for {desk.data.square_off_pending} intraday {desk.data.square_off_pending === 1 ? 'position' : 'positions'}.
        {desk.data.kite.authenticated && desk.data.kite.stream_status === 'CONNECTED' && desk.data.market.open ? ' Automatic retries are active.' : ' Square-off needs an open market and usable quotes from Kite.'}</div>
    </div>}
    {desk.data?.mode !== 'LIVE' && (desk.data?.open_live_runs || 0) > 0 && <div className="page2" style={{ paddingBottom: 0 }}><div className="alert w flat">You still hold {desk.data!.open_live_runs} Real position{desk.data!.open_live_runs === 1 ? '' : 's'}. Switch to Real in the top bar to see and manage {desk.data!.open_live_runs === 1 ? 'it' : 'them'}.</div></div>}
    <Routes>
      <Route path="/cockpit" element={<CockpitPage />} />
      <Route path="/cash" element={<CashPage />} />
      <Route path="/journal" element={<JournalPage />} />
      <Route path="/review" element={<ReviewPage />} />
      <Route path="/strategy-replay" element={<StrategyReplayPage />} />
      <Route path="/diagonal" element={<DiagonalPage />} />
      <Route path="/settings" element={<SettingsPage />} />
      <Route path="*" element={<Navigate to="/cockpit" replace />} />
    </Routes>
  </div>;
}

function App() {
  const theme = useTheme();
  const [replayActive, setReplayActive] = React.useState(false);
  const replayCtx = React.useMemo(() => ({ active: replayActive, setActive: setReplayActive }), [replayActive]);
  return <ReplayContext.Provider value={replayCtx}><ThemeContext.Provider value={theme}><MarketConnection />
    <Routes><Route path="/login" element={<div className="desk"><LoginPage /></div>} /><Route path="*" element={<Desk />} /></Routes>
  </ThemeContext.Provider></ReplayContext.Provider>;
}

class ErrorBoundary extends React.Component<{ children: React.ReactNode }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  render() { return this.state.failed ? <div className="desk"><div className="page2"><div className="panel pad"><h2>Unable to show the desk</h2><button className="btn" onClick={() => location.reload()}>Reload</button></div></div></div> : this.props.children; }
}

createRoot(document.getElementById('root')!).render(<ErrorBoundary><QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: 1, staleTime: 5000 } } })}><BrowserRouter><App /></BrowserRouter></QueryClientProvider></ErrorBoundary>);
