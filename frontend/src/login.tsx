import React from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import { act, get, invalidateAll, rs, type SessionChecks } from './api';

const KITE_START = 'http://127.0.0.1:8765/api/v1/kite/auth/start';

export function LoginPage() {
  const nav = useNavigate(); const client = useQueryClient();
  const [refresh, setRefresh] = React.useState(false);
  const q = useQuery({ queryKey: ['session-checks', refresh], queryFn: () => get<SessionChecks>('session/checks' + (refresh ? '?refresh=true' : '')), refetchInterval: 5000 });
  const [pick, setPick] = React.useState<'PAPER' | 'LIVE'>('PAPER'); const [typed, setTyped] = React.useState('');
  const [busy, setBusy] = React.useState(false); const [error, setError] = React.useState('');
  const c = q.data; const authed = !!c?.authenticated;
  React.useEffect(() => { if (c?.mode === 'LIVE') setPick('LIVE'); }, [c?.mode]);
  const failed = c?.checks.filter(x => !x.ok && (pick === 'LIVE' ? x.real : x.paper)) || [];
  const ready = pick === 'PAPER' ? !!c?.paper_ready : !!c?.real_ready && typed.trim().toUpperCase() === (c?.confirm_text || 'REAL');
  async function enter() {
    setBusy(true); setError('');
    try {
      if (pick === 'LIVE') { if (c?.mode !== 'LIVE') await act('execution/settings', 'PUT', { mode: 'LIVE', confirm: typed }); }
      else if (c?.mode === 'LIVE') await act('execution/settings', 'PUT', { mode: 'PAPER' });
      try { sessionStorage.removeItem('view-only'); } catch { /* ignore */ }
      await invalidateAll(client); nav('/cockpit');
    } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }
  function viewOnly() { try { sessionStorage.setItem('view-only', '1'); } catch { /* ignore */ } nav('/cockpit'); }
  return <div className="login">
    <section className="hero">
      <div className="brand2"><span className="logo2" style={{ width: 36, height: 36, fontSize: 15, borderRadius: 8 }}>OI</span><strong style={{ fontSize: 17 }}>Options Desk</strong></div>
      <div><h1>NIFTY and BANK NIFTY straddles, sized, adjusted and journaled.</h1>
        <p className="muted">Sign in with Zerodha Kite. The desk checks your session, live feed, funds and static IP before any order can be placed.</p></div>
      <div className="muted" style={{ display: 'flex', gap: 18, flexWrap: 'wrap', fontSize: 12 }}><span>NSE F&amp;O · 09:15–15:30 IST</span><span>Kite session expires daily at 06:00</span></div>
    </section>
    <section className="form"><div className="stack">
      <div><div className="lbl step">STEP 1</div><h2>Connect Zerodha Kite</h2>
        {authed ? <span className="kite done">✓ Kite connected for today</span> : <a className="kite" href={KITE_START}><i />Login with Kite</a>}
        <p className="muted" style={{ fontSize: 12, marginTop: 8 }}>Opens Zerodha's login. Your password and TOTP never reach this app; the API key and secret stay in backend/.env.</p></div>

      <div className="panel"><div className="ph"><h2>STEP 2 · Checks</h2>
        <span style={{ display: 'flex', gap: 10, alignItems: 'center' }}><span className={failed.length ? 'warn-t' : 'up'} style={{ fontWeight: 600 }}>{!c ? '…' : failed.length ? `${failed.length} to fix for ${pick === 'LIVE' ? 'Real' : 'Paper'}` : 'All passed'}</span>
          <button className="btn sm" onClick={() => { setRefresh(true); void q.refetch(); }}>Re-check</button></span></div>
        <ul className="checklist">{(c?.checks || []).map(x => { const needed = pick === 'LIVE' ? x.real : x.paper; return <li key={x.key} className={x.ok ? '' : needed ? 'bad' : 'info'}>
          <span className="mk">{x.ok ? '✓' : needed ? '✕' : 'i'}</span><div><b>{x.label}{!needed && !x.ok && <span className="lbl"> · {pick === 'PAPER' && x.real ? 'needed for Real only' : 'information'}</span>}</b><span>{x.detail}</span></div></li>; })}</ul>
        {q.isError && <div className="alert">{q.error.message}</div>}
      </div>

      <div><div className="lbl step">STEP 3</div><h2>Choose account</h2>
        <div className="acct" role="radiogroup" aria-label="Account">
          <button role="radio" aria-checked={pick === 'PAPER'} className={pick === 'PAPER' ? 'on' : ''} onClick={() => setPick('PAPER')}><b style={{ fontSize: 14 }}>Paper</b>
            <span className="num" style={{ fontSize: 18, fontWeight: 600 }}>{rs(c?.paper_account?.available_rupees ?? 1000000)}</span><span className="muted" style={{ fontSize: 12 }}>Virtual funds · real Kite margin and Zerodha charges</span></button>
          <button role="radio" aria-checked={pick === 'LIVE'} className={pick === 'LIVE' ? 'on real' : ''} onClick={() => setPick('LIVE')}><b style={{ fontSize: 14 }}>Real</b>
            <span className="num" style={{ fontSize: 18, fontWeight: 600 }}>{c?.funds.status === 'OK' ? rs(c.funds.available_rupees) : '—'}</span><span className="muted" style={{ fontSize: 12 }}>Zerodha funds · orders go to the exchange</span></button>
        </div>
        {pick === 'LIVE' && <div style={{ marginTop: 12, display: 'flex', flexDirection: 'column', gap: 6 }}><label className="lbl" htmlFor="cfm">Type {c?.confirm_text || 'REAL'} to trade with real money</label>
          <input id="cfm" value={typed} onChange={e => setTyped(e.target.value)} placeholder={c?.confirm_text || 'REAL'} autoComplete="off" /></div>}
      </div>
      {error && <div className="alert flat">{error}</div>}
      <button className={'btn wide ' + (pick === 'LIVE' ? 'real' : 'pri')} disabled={busy || !ready} onClick={enter}>{busy ? 'Opening…' : pick === 'LIVE' ? 'Enter desk · Real money' : 'Enter desk · Paper'}</button>
      <p className="muted" style={{ fontSize: 12, margin: '-10px 0 0', textAlign: 'center' }}>You can switch between Paper and Real from the top bar at any time. <a href="#" onClick={e => { e.preventDefault(); viewOnly(); }}>Look around without Kite</a></p>
    </div></section>
  </div>;
}
