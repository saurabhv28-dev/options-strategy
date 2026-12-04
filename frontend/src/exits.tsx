import React from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { act, get, invalidateAll, ist, num, rs, shortExpiry, stratName, tone, words, type Confirmation, type ExitView, type Leg, type RunDetail } from './api';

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
  if (x.stop_loss_rupees != null) return <DynamicExitPanel x={x} run={run} />;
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
      <p className="muted" style={{ fontSize: 11, lineHeight: 1.5 }}>Profit exits run automatically. Soft signals {run.config.adjust_mode === 'AUTO' ? 'execute automatically' : 'appear as suggestions or ask for confirmation'}. Max loss and the 3:15 PM square-off close on their own.
        Achievable decay from {x.achievable_basis ? x.achievable_basis.split('+').map(b => b === 'BLACK_SCHOLES_IV' ? 'each leg\'s implied volatility' : b === 'SQRT_TIME' ? 'the square-root-of-time rule' : words(b)).join(' and ') : 'not yet computed'}.</p>
    </div>
  </section>;
}

function DynamicExitPanel({ x, run }: { x: ExitView; run: RunDetail }) {
  const advisory = x.leg_advisory;
  const armedAt = advisory && Math.max(advisory.min_profit, advisory.charge_multiple * run.totals.est_exit_charges_rupees);
  const net = run.totals.net_pnl_rupees;
  const stale = advisory?.as_of != null && Date.now() - Date.parse(advisory.as_of) >= 120_000;
  return <section className="panel" aria-label="Exit plan">
    <div className="ph"><h2>Exit plan</h2><span className="lbl">Square-off {x.times.square_off} IST</span></div>
    <div className="xp">
      <dl className="kvgrid">
        <div><dt className="lbl">Position loss stop</dt><dd className="num">{rs(x.stop_loss_rupees)}</dd></div>
        <div><dt className="lbl">Net now</dt><dd className={'num ' + tone(net)}>{rs(net, true)}</dd></div>
        <div><dt className="lbl">Peak net profit</dt><dd className="num">{rs(x.peak)}</dd></div>
        <div><dt className="lbl">Profit booking floor</dt><dd className="num">{x.floor != null ? rs(x.floor) : 'Waiting to arm'}</dd></div>
      </dl>
      <p className="muted">Books the position on a drop of more than {pct(x.giveback)} from peak while net profit is positive.
        {x.floor == null && armedAt != null && ` Arms at ${rs(armedAt)} net profit.`}</p>
      {advisory && run.status === 'OPEN' && <>
        <div className="xp-row"><h3>Leg signals</h3><span className="lbl">Advisory · {advisory.as_of ? `${ist(advisory.as_of)} IST${stale ? ' · stale' : ''}` : 'waiting for a minute check'}</span></div>
        {advisory.flattening ? <p className="warn-t">Closing remaining exposure. Re-entry is unavailable.</p> : <div className="xp-legs">
          {(['CE', 'PE'] as const).map(kind => {
            const leg = x.legs?.[kind];
            const openLeg = run.legs.find(item => item.status === 'OPEN' && item.side === 'SELL' && item.option_type === kind);
            const out = leg?.state === 'OUT';
            const threshold = out ? advisory.reentry_score : advisory.cut_score;
            const required = out ? advisory.reentry_checks : advisory.cut_checks;
            const count = out ? leg.closes : leg?.reads;
            const score = out ? leg.reversal : leg?.threat;
            const items = out ? leg.reversal_items : leg?.threat_items;
            const ready = !stale && (count ?? 0) >= required && score != null && score >= threshold;
            const label = out ? 'Re-entry' : 'Cut';
            return <div className="xp-leg" key={kind}>
              <div className="xp-row"><b>{kind} {leg || openLeg ? num(leg?.strike ?? openLeg?.strike, 0) : ''}</b>
                <span className="tag">{out ? 'Out · watching' : openLeg ? 'Held' : 'No short leg'}</span></div>
              {leg || openLeg ? <>
                <div className="xp-row"><span className="lbl">{label} score <b className="num">{score ?? '—'}</b> / {threshold}</span>
                  <span className="lbl">{Math.min(count ?? 0, required)} / {required} minute checks</span></div>
                {stale ? <span className="lbl">Waiting for a fresh check</span> : out && leg.reentry_blocked ? <span className="warn-t">{leg.reentry_blocked}</span> :
                  <strong className={ready ? 'warn-t' : 'lbl'}>{signalDistance(label, score, count, threshold, required)}</strong>}
                {!!items?.length && <div className="xp-items">{items.map(item => <span key={item.key} className="c">{item.label} <b className="num">{item.points > 0 ? '+' : ''}{item.points}</b></span>)}</div>}
              </> : <span className="lbl">Waiting for a recorded contract on this side.</span>}
            </div>;
          })}
        </div>}
      </>}
    </div>
  </section>;
}

function signalDistance(label: string, score: number | null | undefined, count: number | null | undefined, threshold: number, required: number) {
  if (score == null) return 'Waiting for live prices';
  if (score < threshold) return `${threshold - score} score points away`;
  const checksLeft = Math.max(0, required - (count ?? 0));
  return checksLeft ? `${checksLeft} more qualifying ${checksLeft === 1 ? 'check' : 'checks'}` : `${label} signal met`;
}

export function LegCutDistance({ leg, exit }: { leg: Leg; exit: ExitView }) {
  const advisory = exit.leg_advisory;
  const state = exit.legs[leg.option_type];
  if (leg.status !== 'OPEN' || leg.side !== 'SELL' || !advisory) return <span className="muted">—</span>;
  if (advisory.flattening) return <span className="warn-t">Closing remaining exposure</span>;
  if (!advisory.as_of || Date.now() - Date.parse(advisory.as_of) >= 120_000 || leg.quote_status !== 'LIVE' || state?.state !== 'HELD' || state.strike !== leg.strike) {
    return <span className="muted">Waiting for live check</span>;
  }
  const { cut_score: threshold, cut_checks: required } = advisory;
  const reads = state.threat != null && state.threat >= threshold ? Math.min(required, state.reads ?? 0) : 0;
  return <>
    <span className={reads === required ? 'warn-t' : ''}>{signalDistance('Cut', state.threat, reads, threshold, required)}</span>
    <small>{state.threat ?? '—'} / {threshold} score · {reads} / {required} minute checks</small>
  </>;
}
