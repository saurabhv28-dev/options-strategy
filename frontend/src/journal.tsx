import React from 'react';
import { useQuery } from '@tanstack/react-query';
import { get, istDate, rs, stratName, tone, num, useDesk, type PaperAccount, type Stats, type Funds } from './api';

type JRun = { id: string; strategy: string; index_symbol: string; expiry: string; opened_at: string; closed_at: string | null; lots: number | null; legs: number; adjustments: number;
  gross_rupees: number | null; charges_rupees: number; net_rupees: number | null; charges_complete: boolean };
type Journal = { status: string; book: 'PAPER' | 'LIVE'; account: (PaperAccount & { ended_at?: string | null }) | null; funds: Funds | null;
  totals: { closed: number; wins: number; open: number; gross_rupees: number; charges_rupees: number; net_rupees: number; win_rate_pct: number | null };
  runs: JRun[]; by_strategy: Record<string, Stats>; accounts: { id: string; started_at: string | null; ended_at: string | null; capital_rupees: number }[] | null };
type FeedStatus = { enabled: boolean; expiries: number; strike_radius: number; error_code: string | null; sessions: { session_date: string; bars: number; instruments: number }[] };

const held = (a: string, b: string | null) => { if (!b) return '—'; const m = Math.round((Date.parse(b) - Date.parse(a)) / 60000); return m >= 1440 ? Math.round(m / 1440) + 'd' : m >= 60 ? Math.floor(m / 60) + 'h ' + (m % 60) + 'm' : m + 'm'; };
const ymd = (d: Date) => d.toLocaleDateString('en-CA', { timeZone: 'Asia/Kolkata' });

export function JournalPage() {
  const desk = useDesk().data;
  const [book, setBook] = React.useState<'PAPER' | 'LIVE'>(desk?.mode === 'LIVE' ? 'LIVE' : 'PAPER');
  const [account, setAccount] = React.useState('');
  const [days, setDays] = React.useState(30); const [index, setIndex] = React.useState('ALL');
  const j = useQuery({ queryKey: ['journal', book, account], queryFn: () => get<Journal>(`journal?book=${book}${book === 'PAPER' && account ? '&account_id=' + account : ''}`), refetchInterval: 30000 });
  const feed = useQuery({ queryKey: ['feed-status'], queryFn: () => get<FeedStatus>('feed/status'), refetchInterval: 60000 });
  const d = j.data;
  const since = Date.now() - days * 864e5;
  const runs = (d?.runs || []).filter(r => (index === 'ALL' || r.index_symbol === index) && (!r.closed_at || Date.parse(r.closed_at) >= since));
  const t = runs.reduce((a, r) => ({ gross: a.gross + (r.gross_rupees || 0), charges: a.charges + (r.charges_rupees || 0), net: a.net + (r.net_rupees || 0), wins: a.wins + ((r.net_rupees || 0) > 0 ? 1 : 0) }), { gross: 0, charges: 0, net: 0, wins: 0 });
  const name = book === 'PAPER' ? 'Paper' : 'Real';
  const end = ymd(new Date()), start = ymd(new Date(Date.now() - Math.min(days, 366) * 864e5));
  return <div className="page2" style={{ paddingTop: 0 }}>
    <div className="mhead">
      <div className="subtabs flush" role="tablist" aria-label="Journal book" style={{ borderBottom: 0, gap: 26 }}>
        <button role="tab" aria-selected={book === 'PAPER'} className={'subtab' + (book === 'PAPER' ? ' on' : '')} onClick={() => { setBook('PAPER'); setAccount(''); }}>Paper journal</button>
        <button role="tab" aria-selected={book === 'LIVE'} className={'subtab' + (book === 'LIVE' ? ' on' : '')} onClick={() => setBook('LIVE')}>Real journal</button></div>
      <div className="ctl">
        {book === 'PAPER' && (d?.accounts?.length || 0) > 1 && <select aria-label="Paper account" value={account} onChange={e => setAccount(e.target.value)}>
          {d!.accounts!.map(a => <option key={a.id} value={a.ended_at ? a.id : ''}>{a.ended_at ? `Account until ${istDate(a.ended_at)}` : 'Current paper account'} · {rs(a.capital_rupees)}</option>)}</select>}
        <select aria-label="Period" value={days} onChange={e => setDays(Number(e.target.value))}>{[[7, 'Last 7 days'], [30, 'Last 30 days'], [90, 'Last 90 days'], [3650, 'All time']].map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select>
        <select aria-label="Index" value={index} onChange={e => setIndex(e.target.value)}><option value="ALL">All indices</option><option>NIFTY</option><option>BANKNIFTY</option></select>
        <a className="btn" href={`/api/v1/execution/export?start=${start}&end=${end}&book=${book}`}>Export {name.toLowerCase()} (JSON)</a>
      </div>
    </div>

    <section className="panel strip" aria-label="Summary">
      {book === 'PAPER' ? <div className="stat"><span className="lbl">Paper equity{d?.account?.ended_at ? ' (closed account)' : ''}</span><span className="num big">{rs(d?.account?.equity_rupees ?? d?.account?.capital_rupees)}</span>
        <span className="num muted" style={{ fontSize: 11 }}>started with {rs(d?.account?.capital_rupees)}{d?.account?.started_at ? ' on ' + istDate(d.account.started_at) : ''}</span></div>
        : <div className="stat"><span className="lbl">Zerodha funds available</span><span className="num big">{d?.funds?.status === 'OK' ? rs(d.funds.available_rupees) : '—'}</span><span className="num muted" style={{ fontSize: 11 }}>{d?.funds?.status === 'OK' ? 'live from Kite' : 'log in with Kite to read funds'}</span></div>}
      <div className="stat"><span className="lbl">Net P&amp;L after charges</span><span className={'num big ' + tone(t.net)}>{rs(t.net, true)}</span></div>
      <div className="stat"><span className="lbl">Gross · charges</span><span className="num mid"><span className={tone(t.gross)}>{rs(t.gross, true)}</span> · <span className="dn">−{rs(t.charges)}</span></span></div>
      <div className="stat"><span className="lbl">Closed · won</span><span className="num mid">{runs.length} · {t.wins}{runs.length ? ` (${num(100 * t.wins / runs.length, 0)}%)` : ''}</span>{(d?.totals.open || 0) > 0 && <span className="lbl">{d!.totals.open} still open</span>}</div>
    </section>

    <div className="cols">
      <section className="panel main" aria-label="Closed positions">
        <div className="ph"><h2>Closed positions · {name}</h2><span className="lbl">Gross P&amp;L minus Zerodha charges on every fill</span></div>
        {j.isPending ? <p className="muted" style={{ padding: 16 }}>Loading…</p> : j.isError ? <p className="muted" style={{ padding: 16 }} role="alert">{j.error.message}</p> : !runs.length ? <div className="empty2"><b>No closed {name.toLowerCase()} positions</b><span>Closed positions appear here with their charges.</span></div> :
          <div className="tscroll"><table className="t"><thead><tr><th>Date</th><th className="l">Strategy</th><th>Lots</th><th>Held</th><th>Adj.</th><th>Gross</th><th>Charges</th><th>Net</th></tr></thead>
            <tbody>{runs.map(r => <tr key={r.id}><td className="num">{istDate(r.closed_at)}</td><td className="l"><b>{stratName(r.strategy)}</b> <span className="muted">{r.index_symbol}</span></td><td className="num">{r.lots ?? '—'}</td>
              <td className="num">{held(r.opened_at, r.closed_at)}</td><td className="num">{r.adjustments}</td><td className={'num ' + tone(r.gross_rupees)}>{rs(r.gross_rupees, true)}</td>
              <td className="num muted" title={r.charges_complete ? '' : 'Some legs were filled before charges were recorded'}>−{rs(r.charges_rupees)}{!r.charges_complete && '*'}</td>
              <td className={'num ' + tone(r.net_rupees)} style={{ fontWeight: 600 }}>{rs(r.net_rupees, true)}</td></tr>)}</tbody></table>
            {runs.some(r => !r.charges_complete) && <p className="muted" style={{ padding: '8px 16px', fontSize: 12 }}>* Positions filled before charges were added show only the charges that were recorded.</p>}</div>}
      </section>
      <div className="side">
        <section className="panel" aria-label="By strategy"><div className="ph"><h2>By strategy · {name}</h2></div>
          <div className="tscroll"><table className="t"><thead><tr><th>Strategy</th><th>Closed</th><th>Win</th><th>Net</th></tr></thead>
            <tbody>{Object.entries(d?.by_strategy || {}).map(([k, s]) => <tr key={k}><td>{stratName(k)}</td><td className="num">{s.closed}</td><td className="num">{s.win_rate_pct == null ? '—' : num(s.win_rate_pct, 0) + '%'}</td>
              <td className={'num ' + tone(s.realized_rupees)}>{rs(s.realized_rupees, true)}</td></tr>)}</tbody></table></div></section>
        <section className="panel" aria-label="Recorded market data">
          <div className="ph"><h2>Recorded feed for backtests</h2><span className={'lbl ' + (!feed.data?.enabled ? '' : feed.data.error_code ? 'dn' : 'up')}>{!feed.data ? '…' : !feed.data.enabled ? 'Off' : feed.data.error_code || 'Recording'}</span></div>
          {!feed.data?.sessions.length ? <p className="muted" style={{ padding: 16, fontSize: 12 }}>No sessions recorded yet. Recording starts with the next live Kite session.</p> :
            <div className="tscroll"><table className="t"><thead><tr><th>Session</th><th>Bars</th><th>Download</th></tr></thead>
              <tbody>{feed.data.sessions.slice(0, 10).map(s => <tr key={s.session_date}><td className="num">{istDate(s.session_date + 'T06:00:00Z')}</td><td className="num">{s.bars.toLocaleString('en-IN')}</td>
                <td><a className="btn sm" href={`/api/v1/feed/bars?session=${s.session_date}&index=NIFTY&format=csv`}>NIFTY</a> <a className="btn sm" href={`/api/v1/feed/bars?session=${s.session_date}&index=BANKNIFTY&format=csv`}>BANKNIFTY</a></td></tr>)}</tbody></table></div>}
          <p className="muted" style={{ padding: '10px 16px', fontSize: 12 }}>Shared by both books · 1-minute bars of spot, VIX and {feed.data?.expiries ?? 2} expiries × ATM ±{feed.data?.strike_radius ?? 15}</p>
        </section>
      </div>
    </div>
  </div>;
}
