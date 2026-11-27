import React from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { act, get, invalidateAll, num, rs, shortExpiry, stratName, tone, words, type Confirmation, type ExitView, type RunDetail } from './api';

/** A short two-tone alert, started only after the page has had a user gesture (browsers block audio before that). */
function beep() {
  try {
    const Ctx = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
    const ctx = new Ctx();
    [880, 660].forEach((f, i) => {
      const o = ctx.createOscillator(), g = ctx.createGain();
      o.frequency.value = f; g.gain.value = 0.08; o.connect(g); g.connect(ctx.destination);
      o.start(ctx.currentTime + i * 0.22); o.stop(ctx.currentTime + i * 0.22 + 0.18);
    });
  } catch { /* no audio available */ }
}

function notify(c: Confirmation) {
  try {
    if (!('Notification' in window)) return;
    const show = () => new Notification('Options Desk: close at a loss?', { body: `${stratName(c.strategy)} ${c.index_symbol} · ${c.reason || ''}`, tag: c.id });
    if (Notification.permission === 'granted') show();
    else if (Notification.permission === 'default') void Notification.requestPermission().then(p => { if (p === 'granted') show(); });
  } catch { /* notifications blocked */ }
}

/** Global popup: a soft exit that would book a loss waits here for Confirm close or Hold. Hard exits never come here. */
export function LossPopup() {
  const client = useQueryClient();
  const q = useQuery({ queryKey: ['confirmations'], queryFn: () => get<{ items: Confirmation[] }>('execution/confirmations'), refetchInterval: 3000 });
  const [busy, setBusy] = React.useState(false); const [error, setError] = React.useState('');
  const seen = React.useRef<Set<string>>(new Set());
  const items = q.data?.items || [];
  const c = items[0];
  React.useEffect(() => {
    for (const it of items) if (!seen.current.has(it.id)) { seen.current.add(it.id); beep(); notify(it); }
  }, [items]);
  if (!c) return null;
  async function decide(confirm: boolean) {
    setBusy(true); setError('');
    try { await act(`execution/runs/${c.run_id}/actions/${c.id}/${confirm ? 'confirm' : 'reject'}`, 'POST'); await Promise.all([q.refetch(), invalidateAll(client)]); }
    catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }
  const real = c.mode === 'LIVE';
  return <div className="xmodal-bg" role="presentation">
    <div className={'xmodal' + (real ? ' realb' : '')} role="alertdialog" aria-modal="true" aria-labelledby="xm-h" aria-describedby="xm-d">
      <div className="ph"><h2 id="xm-h">Close at a loss?</h2><span className={'tag' + (real ? ' real' : '')}>{real ? 'REAL · ZERODHA' : 'PAPER'}</span></div>
      <div className="xm-body">
        <div className="xm-pos">{stratName(c.strategy)} · {c.index_symbol} {shortExpiry(c.expiry)}{items.length > 1 && <span className="muted"> · {items.length - 1} more waiting</span>}</div>
        <p id="xm-d" className="xm-reason">{c.reason}</p>
        <div className="xm-net"><span className="lbl">Net P&amp;L if closed now (live)</span><span className={'num ' + tone(c.live_net_rupees)}>{rs(c.live_net_rupees, true)}</span></div>
        <table className="t"><thead><tr><th className="l">Leg to close</th><th>Qty</th><th>LTP</th></tr></thead>
          <tbody>{c.legs.map(l => <tr key={l.tradingsymbol}><td className="l"><span className={'tag ' + (l.side === 'SELL' ? 's' : 'b')}>{l.side}</span> {l.tradingsymbol}</td><td className="num">{l.quantity}</td><td className="num">{num(l.ltp)}</td></tr>)}</tbody></table>
        <p className="muted" style={{ fontSize: 12 }}>Hold keeps the position. It asks again in 5 minutes, or sooner if the loss grows by a quarter. If the position turns profitable, it closes on its own. The max-loss stop and the 3:15 PM square-off never ask.</p>
        {error && <div className="alert">{error}</div>}
      </div>
      <div className="foot"><button className="btn" disabled={busy} onClick={() => decide(false)}>Hold</button>
        <button className={'btn ' + (real ? 'real' : 'danger')} disabled={busy} onClick={() => decide(true)}>{busy ? 'Closing…' : real ? 'Confirm close at Kite' : 'Confirm close'}</button></div>
    </div>
  </div>;
}

const pct = (v: number | null | undefined) => v == null ? '—' : Math.round(100 * v) + '%';

function ScoreBar({ v }: { v: number | null }) {
  const c = v == null ? 'var(--muted)' : v >= 80 ? 'var(--dn)' : v >= 40 ? 'var(--warn)' : 'var(--up)';
  return <span className="bar2"><i style={{ width: Math.min(100, v || 0) + '%', background: c }} /></span>;
}

/** Exit state of one position: risk score, target, trailing floor and, for leg cutting, each short leg. */
export function ExitPanel({ run }: { run: RunDetail }) {
  const x: ExitView | undefined = run.exit;
  if (!x) return null;
  const net = run.totals.net_pnl_rupees;
  const legs = Object.entries(x.legs || {});
  return <section className="panel" aria-label="Exit plan">
    <div className="ph"><h2>Exit plan</h2><span className="lbl">square-off {x.times.square_off} · flat by {x.times.flat_by}</span></div>
    <div className="xp">
      <div className="xp-row"><span className="lbl">Risk score</span><span style={{ display: 'flex', gap: 8, alignItems: 'center' }}><ScoreBar v={x.score} /><b className="num">{x.score ?? '—'}</b>
        {x.score_raw != null && x.score != null && x.score_raw < x.score && <span className="lbl">easing to {x.score_raw}</span>}</span></div>
      {x.items.filter(i => i.points !== 0).length > 0 && <div className="xp-items">{x.items.filter(i => i.points !== 0).map(i => <span key={i.key} className="c">{i.label} <b className="num">{i.points > 0 ? '+' : ''}{i.points}</b></span>)}</div>}
      <dl className="kvgrid">
        <div><dt className="lbl">Profit target</dt><dd className="num">{rs(x.target)}</dd><span className="lbl">{pct(x.target_share)} of achievable {rs(x.achievable)}</span></div>
        <div><dt className="lbl">Net now</dt><dd className={'num ' + tone(net)}>{rs(net, true)}</dd></div>
        <div><dt className="lbl">Trailing floor</dt><dd className="num">{x.floor ? rs(x.floor) : 'not started'}</dd><span className="lbl">peak {rs(x.peak)} · give-back {pct(x.giveback)}</span></div>
        {x.leg_stop_pct != null && <div><dt className="lbl">Fixed leg stop</dt><dd className="num">+{x.leg_stop_pct}%</dd><span className="lbl">over each leg's sell price</span></div>}
      </dl>
      {legs.length > 0 && <div className="xp-legs">{legs.map(([k, s]) => <div key={k} className={'xp-leg ' + s.state.toLowerCase()}>
        <div className="xp-row"><b>{num(s.strike, 0)} {k}</b><span className={'tag' + (s.state === 'OUT' ? ' warn' : s.state === 'HELD' ? ' b' : '')}>{s.state === 'HELD' ? 'Held' : s.state === 'OUT' ? 'Cut · watching' : 'Closed'}</span></div>
        {s.state === 'HELD' && <div className="xp-row"><span className="lbl">Threat (cut at 50, two reads)</span><span style={{ display: 'flex', gap: 8, alignItems: 'center' }}><ScoreBar v={s.threat} /><b className="num">{s.threat ?? '—'}</b></span></div>}
        {s.state === 'HELD' && (s.threat_items || []).length > 0 && <div className="xp-items">{s.threat_items!.map(i => <span key={i.key} className="c">{i.label} <b className="num">{i.points > 0 ? '+' : ''}{i.points}</b></span>)}</div>}
        {s.state === 'OUT' && <>
          <div className="muted" style={{ fontSize: 12 }}>{s.cut_reason}{s.cut_price != null && <> · bought back {num(s.cut_price)}</>}{s.ltp != null && <> · now {num(s.ltp)}</>}</div>
          <div className="xp-row"><span className="lbl">Reversal (take back at 60, two closes)</span><span style={{ display: 'flex', gap: 8, alignItems: 'center' }}><ScoreBar v={s.reversal} /><b className="num">{s.reversal ?? '—'}</b></span></div>
          {(s.reversal_items || []).length > 0 && <div className="xp-items">{s.reversal_items!.map(i => <span key={i.key} className="c">{i.label} <b className="num">+{i.points}</b></span>)}</div>}
          {s.reentry_blocked && <div className="lbl warn-t">No re-entry: {s.reentry_blocked}</div>}
        </>}
        <div className="lbl">Re-entries today {s.reentries} / 2</div>
      </div>)}</div>}
      {x.half_done && <div className="lbl">Half the lots already booked.</div>}
      <p className="muted" style={{ fontSize: 11, lineHeight: 1.5 }}>Profit exits and leg cuts {run.config.adjust_mode === 'AUTO' ? 'run on their own' : 'run on their own for profit; leg cuts are suggested or asked'}. Max loss, the fixed leg stop and the 3:15 PM square-off always close on their own. A loss from any other rule asks first.
        Achievable decay from {x.achievable_basis ? x.achievable_basis.split('+').map(b => b === 'BLACK_SCHOLES_IV' ? 'each leg\'s implied volatility' : b === 'SQRT_TIME' ? 'the square-root-of-time rule' : words(b)).join(' and ') : 'not yet computed'}.</p>
    </div>
  </section>;
}
