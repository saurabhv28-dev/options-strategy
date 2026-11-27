import React from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { act, get, ist, istDate, num, rs, stratName, tone, words } from './api';

type Change = { where: string; param: string; current: unknown; proposed: unknown } | null;
type Decision = { status: 'IMPLEMENTED' | 'DISMISSED'; note: string | null; at: string; session_date: string | null } | null;
type Finding = { key: string; area: string; severity: 'ACTION' | 'WATCH' | 'INFO'; title: string; detail: string; recommendation: string; change: Change;
  sample: number | null; seen: number; sessions: string[]; status: 'READY' | 'BACK_AFTER_CHANGE' | 'REPEATING' | 'NEW' | 'DISMISSED'; decision?: Decision };
type DecisionRow = { category: string; confirmed: boolean; leg: string; side: string; at: string; exit_price: number; end_price: number | null; effect_rupees?: number; worst_avoided_rupees?: number | null; reversed?: boolean };
type RunReview = { id: string; strategy: string; index: string; mode: string; status: string; realized_net: number | null; hold_to_close_net: number | null; exits_vs_hold: number | null;
  peak_gross: number | null; fit_score: number | null; decisions: DecisionRow[]; reentries: { leg: string; result_rupees: number | null; cut_again: boolean }[];
  holds: { at: string; net_at_hold: number | null; final_net: number | null; effect_rupees: number | null }[]; loss_prompts: number };
type HorizonReview = { label: string; small_sample: boolean; today: { assessments: number; called: number; scored: number; hits: number; pending: number; high_conviction_misses: unknown[] };
  window: { scored: number; hits: number; accuracy: number | null; naive_class: string | null; naive_accuracy: number | null; by_conviction: Record<string, { n: number; accuracy: number | null }>;
    vol_trend: { n: number; accuracy: number | null }; items: Record<string, { weight: number; calls: number; accuracy: number | null }> } };
type PatternReview = { status: string; expiry?: string; minutes: number; patterns?: Record<string, { alarms: number; right: number; false: number; mixed: number; precision: number | null }>;
  spikes?: { at: string; rise_pct: number; caught: boolean }[]; benchmark?: { seller_points: number; worst_points: number; start_points: number; anchor_strike: number } };
type Report = { id: string; session_date: string; created_at: string; trigger: string; status: string; engine_version: string;
  summary: { net_rupees: number; runs: number; exits_vs_hold: number | null; decisions: number; benchmark_points: number | null; regime_hits: number; regime_scored: number; regime_pending: number;
    alarms_right: number; alarms_false: number; findings: number; ready: number; repeating: number };
  record: { regime: Record<string, HorizonReview>; patterns: Record<string, PatternReview>; runs: RunReview[]; data: Record<string, number | null>;
    calibration: { samples: number; buckets: { range: string; n: number; mean_forward_rupees: number | null }[] }; entry: { runs: number; high_fit: { n: number; mean_net: number | null }; low_fit: { n: number; mean_net: number | null } };
    notes: string[]; window_sessions: string[] };
  findings: Finding[] };
type ReportRow = { session_date: string; created_at: string; trigger: string; status: string; summary: Report['summary'] };
type Recurring = { window: string[]; rule: string; items: (Omit<Finding, 'status' | 'sessions'> & { sessions: string[]; seen: number; window: number; ready: boolean; decision: Decision })[] };

const fmt = (v: unknown) => Array.isArray(v) ? v.join(' / ') : String(v);
const pct = (v: number | null | undefined) => v == null ? '—' : Math.round(100 * v) + '%';
const day = (d: string) => istDate(d + 'T06:00:00Z');
const STATUS: Record<string, [string, string]> = { READY: ['Ready to implement', 'real'], BACK_AFTER_CHANGE: ['Back after a change', 'warn'], REPEATING: ['Repeating', 'warn'], NEW: ['New today', ''], DISMISSED: ['Dismissed', ''] };
const RULE: Record<string, string> = { TARGET: 'Profit target', TRAIL: 'Trailing floor', DANGER: 'Danger exit', TRIGGER: 'Instant trigger', HALF_BOOK: 'Half booking', MAX_LOSS: 'Max loss',
  LEG_STOP: 'Fixed leg stop', LEG_JUMP: 'Leg premium jump', LEG_SUDDEN: 'Sudden move', LEG_THREAT: 'Leg threat score', LEG_CUT: 'Leg cut', MANUAL: 'Your close' };
const ruleName = (c: string) => RULE[c] || (c.startsWith('PATTERN:') ? words(c.slice(8)) : words(c));

function FindingCard({ f, session, onDecide }: { f: Finding; session: string; onDecide: (key: string, status: string) => Promise<void> }) {
  const [busy, setBusy] = React.useState(false);
  const [label, cls] = STATUS[f.status] || [f.status, ''];
  const go = async (s: string) => { setBusy(true); try { await onDecide(f.key, s); } finally { setBusy(false); } };
  return <li className={'rv-f ' + f.severity.toLowerCase() + (f.status === 'DISMISSED' ? ' muted-f' : '')}>
    <div className="rv-fh"><span className="tag">{words(f.area)}</span><span className={'tag ' + (f.severity === 'ACTION' ? 'real' : f.severity === 'WATCH' ? 'warn' : '')}>{words(f.severity)}</span>
      <span className={'tag ' + cls}>{label}</span><span className="lbl">seen {f.seen} of last 5{f.sample != null ? ` · sample ${f.sample}` : ''}</span></div>
    <b className="rv-ft">{f.title}</b>
    <p>{f.detail}</p>
    <p className="rv-rec"><span className="lbl">Recommendation</span> {f.recommendation}</p>
    {f.change && <p className="rv-chg"><code>{f.change.param}</code> in <code>{f.change.where}</code>: {fmt(f.change.current)} → <b>{fmt(f.change.proposed)}</b></p>}
    <div className="rv-act">
      {f.decision ? <><span className="lbl">{words(f.decision.status)} {istDate(f.decision.at)}{f.decision.note ? ' · ' + f.decision.note : ''}</span><button className="btn sm" disabled={busy} onClick={() => go('CLEAR')}>Undo</button></>
        : <>{f.change && f.severity !== 'INFO' && <button className="btn sm" disabled={busy} onClick={() => go('IMPLEMENTED')}>Mark implemented</button>}
          <button className="btn sm" disabled={busy} onClick={() => go('DISMISSED')}>Dismiss</button></>}
      <span className="lbl" style={{ marginLeft: 'auto' }}>{f.key}</span>
    </div>
  </li>;
}

export function ReviewPage() {
  const client = useQueryClient();
  const list = useQuery({ queryKey: ['review-list'], queryFn: () => get<{ reports: ReportRow[] }>('review/reports'), refetchInterval: 60000 });
  const [pick, setPick] = React.useState('');
  const session = pick || list.data?.reports[0]?.session_date || '';
  const rep = useQuery({ queryKey: ['review', session], queryFn: () => get<Report>('review/reports/' + session), enabled: !!session });
  const rec = useQuery({ queryKey: ['review-recurring'], queryFn: () => get<Recurring>('review/recurring'), refetchInterval: 60000 });
  const repeats = (rec.data?.items || []).filter(x => x.seen >= 2);
  const status = useQuery({ queryKey: ['review-status'], queryFn: () => get<{ auto: boolean; auto_at: string; error_code: string | null }>('review/status'), refetchInterval: 60000 });
  const [busy, setBusy] = React.useState(false); const [error, setError] = React.useState('');
  const [filter, setFilter] = React.useState('ALL');
  const refresh = () => Promise.all(['review-list', 'review', 'review-recurring'].map(k => client.invalidateQueries({ queryKey: [k] })));
  async function runNow() {
    setBusy(true); setError('');
    try { const r = await act<Report>('review/run' + (session ? '?session=' + session : ''), 'POST'); setPick(r.session_date); await refresh(); }
    catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }
  async function decide(key: string, s: string) {
    try { await act('review/decisions', 'POST', { key, status: s, session_date: session || undefined }); await refresh(); } catch (e) { setError((e as Error).message); }
  }
  const r = rep.data; const s = r?.summary;
  const findings = (r?.findings || []).filter(f => filter === 'ALL' || (filter === 'READY' ? ['READY', 'BACK_AFTER_CHANGE'].includes(f.status) : f.area === filter));
  const areas = Array.from(new Set((r?.findings || []).map(f => f.area)));
  return <div className="page2" style={{ paddingTop: 0 }}>
    <div className="mhead">
      <div><h1 className="rv-h">Performance review</h1><span className="lbl">End-of-day hindsight check of every rule and decision{status.data?.auto ? ` · runs on its own at ${status.data.auto_at} IST` : ''}</span></div>
      <div className="ctl">
        {(list.data?.reports.length || 0) > 0 && <select aria-label="Session" value={session} onChange={e => setPick(e.target.value)}>
          {list.data!.reports.map(x => <option key={x.session_date} value={x.session_date}>{day(x.session_date)} · {x.summary.findings} findings{x.summary.ready ? ` · ${x.summary.ready} ready` : ''}</option>)}</select>}
        <button className="btn" disabled={busy} onClick={runNow}>{busy ? 'Reviewing…' : session ? 'Re-run review' : 'Run review now'}</button>
        {session && <a className="btn" href={`/api/v1/review/reports/${session}/markdown`}>Download report (.md)</a>}
      </div>
    </div>
    {error && <div className="alert flat" role="alert">{error}</div>}
    {status.data?.error_code && <div className="alert w flat">The last automatic review failed: {words(status.data.error_code)}.</div>}
    {!session ? <section className="panel"><div className="empty2"><b>No review yet</b><span>The first report is written after today's close. You can also run one now for the latest session.</span></div></section>
      : !r ? <section className="panel"><p className="muted" style={{ padding: 16 }}>{rep.isError ? rep.error.message : 'Loading…'}</p></section> : <>
      {r.status === 'PARTIAL' && <div className="alert w flat">This review ran before the session closed. Re-run it after 3:30 PM for the full day.</div>}
      <section className="panel strip" aria-label="Summary">
        <div className="stat"><span className="lbl">Net P&amp;L · {s!.runs} run{s!.runs === 1 ? '' : 's'}</span><span className={'num big ' + tone(s!.net_rupees)}>{rs(s!.net_rupees, true)}</span></div>
        <div className="stat"><span className="lbl">Exits &amp; adjustments vs holding to 3:15</span><span className={'num mid ' + tone(s!.exits_vs_hold)}>{s!.exits_vs_hold == null ? '—' : rs(s!.exits_vs_hold, true)}</span><span className="lbl">{s!.decisions} decision{s!.decisions === 1 ? '' : 's'} checked</span></div>
        <div className="stat"><span className="lbl">Plain ATM straddle (seller)</span><span className={'num mid ' + tone(s!.benchmark_points)}>{s!.benchmark_points == null ? '—' : (s!.benchmark_points > 0 ? '+' : '') + num(s!.benchmark_points, 1) + ' pts'}</span><span className="lbl">sold 9:20, bought 3:15</span></div>
        <div className="stat"><span className="lbl">Regime calls right today</span><span className="num mid">{s!.regime_hits} / {s!.regime_scored}</span><span className="lbl">{s!.regime_pending} still resolving</span></div>
        <div className="stat"><span className="lbl">Pattern alarms right / false</span><span className="num mid">{s!.alarms_right} / {s!.alarms_false}</span></div>
        <div className="stat"><span className="lbl">Findings</span><span className="num mid">{s!.findings}</span><span className="lbl">{s!.ready} ready · {s!.repeating} repeating</span></div>
      </section>
      <div className="cols">
        <div className="main" style={{ display: 'flex', flexDirection: 'column', gap: 16, minWidth: 0 }}>
          <section className="panel" aria-label="Findings">
            <div className="ph"><h2>Findings and recommendations</h2>
              <div className="seg sm" role="group" aria-label="Filter findings">{['ALL', 'READY', ...areas].map(a => <button key={a} className={filter === a ? 'on' : ''} onClick={() => setFilter(a)}>{a === 'ALL' ? 'All' : a === 'READY' ? 'Ready' : words(a)}</button>)}</div></div>
            {!findings.length ? <div className="empty2"><b>Nothing to flag</b><span>Every rule behaved within its limits for this session.</span></div> :
              <ul className="rv-list">{findings.map(f => <FindingCard key={f.key} f={f} session={session} onDecide={decide} />)}</ul>}
          </section>
          <section className="panel" aria-label="Decisions with hindsight">
            <div className="ph"><h2>Every exit and leg decision, with hindsight</h2><span className="lbl">Effect = what the rule did versus holding that leg to 3:15. Positive means the rule helped.</span></div>
            {!r.record.runs.length ? <p className="muted" style={{ padding: 16 }}>No positions this session.</p> : r.record.runs.map(x => <div key={x.id} className="rv-run">
              <div className="rv-runh"><b>{stratName(x.strategy)}</b> <span className="muted">{x.index} · {x.mode === 'LIVE' ? 'Real' : 'Paper'}{x.fit_score != null ? ` · fit ${x.fit_score}` : ''}</span>
                <span className="lbl" style={{ marginLeft: 'auto' }}>Net <b className={tone(x.realized_net)}>{rs(x.realized_net, true)}</b> · held to 3:15 <b className={tone(x.hold_to_close_net)}>{rs(x.hold_to_close_net, true)}</b>{x.peak_gross != null && x.peak_gross > 0 ? ` · peak ${rs(x.peak_gross)}` : ''}</span></div>
              {x.decisions.length > 0 && <div className="tscroll"><table className="t"><thead><tr><th className="l">Rule</th><th className="l">Leg</th><th>At</th><th>Closed</th><th>3:15</th><th>Effect</th><th>Worst avoided</th></tr></thead>
                <tbody>{x.decisions.map((d, i) => <tr key={i}><td className="l">{ruleName(d.category)}{d.confirmed ? ' (you confirmed)' : ''}{d.reversed && <span className="tag warn" style={{ marginLeft: 6 }}>reversed</span>}</td>
                  <td className="l"><span className={'tag ' + (d.side === 'SELL' ? 's' : 'b')}>{d.side}</span> {d.leg}</td><td className="num">{ist(d.at)}</td><td className="num">{num(d.exit_price)}</td><td className="num">{num(d.end_price)}</td>
                  <td className={'num ' + tone(d.effect_rupees)}>{rs(d.effect_rupees, true)}</td><td className="num muted">{d.worst_avoided_rupees == null ? '—' : rs(d.worst_avoided_rupees)}</td></tr>)}</tbody></table></div>}
              {(x.holds.length > 0 || x.reentries.length > 0) && <ul className="rv-notes">
                {x.holds.map((h, i) => <li key={'h' + i}>You chose Hold at {ist(h.at)} with net {rs(h.net_at_hold, true)}; it closed at {rs(h.final_net, true)} (<span className={tone(h.effect_rupees)}>{rs(h.effect_rupees, true)}</span>).</li>)}
                {x.reentries.map((e, i) => <li key={'e' + i}>Took back {e.leg}: {rs(e.result_rupees, true)}{e.cut_again ? ', then cut again' : ''}.</li>)}</ul>}
            </div>)}
          </section>
          <section className="panel" aria-label="Regime review">
            <div className="ph"><h2>Regime calls</h2><span className="lbl">Today, and the last {r.record.window_sessions.length} sessions against always calling the most common outcome</span></div>
            <div className="tscroll"><table className="t"><thead><tr><th className="l">Horizon</th><th>Today right</th><th>Window right</th><th>Naive</th><th>Low conv.</th><th>High conv.</th><th>Vol trend</th></tr></thead>
              <tbody>{Object.entries(r.record.regime).map(([h, x]) => <tr key={h}><td className="l">{words(x.label)}{x.small_sample && <span className="lbl"> · small sample</span>}</td>
                <td className="num">{x.today.hits} / {x.today.scored}{x.today.pending ? ` (+${x.today.pending})` : ''}</td><td className="num">{pct(x.window.accuracy)} <span className="muted">of {x.window.scored}</span></td>
                <td className="num">{pct(x.window.naive_accuracy)} <span className="muted">{x.window.naive_class ? words(x.window.naive_class) : ''}</span></td>
                <td className="num">{pct(x.window.by_conviction.LOW?.accuracy)}</td><td className="num">{pct(x.window.by_conviction.HIGH?.accuracy)}</td><td className="num">{pct(x.window.vol_trend.accuracy)}</td></tr>)}</tbody></table></div>
          </section>
        </div>
        <div className="side">
          <section className="panel" aria-label="Repeating findings">
            <div className="ph"><h2>Keeps coming back</h2><span className="lbl">{rec.data?.rule}</span></div>
            {!repeats.length ? <p className="muted" style={{ padding: 16, fontSize: 12 }}>Findings seen in two or more of the last five reviewed sessions collect here.</p> :
              <ul className="rv-rep">{repeats.slice(0, 12).map(x => <li key={x.key}><div className="rv-row"><b>{x.title}</b><span className={'tag ' + (x.ready ? 'real' : '')}>{x.seen}/{x.window}</span></div>
                <span className="lbl">{x.ready ? 'Ready to implement' : x.decision ? words(x.decision.status) : 'Watching'} · last {day(x.sessions[x.sessions.length - 1])}</span>
                {x.change && <span className="lbl"><code>{x.change.param}</code> {fmt(x.change.current)} → {fmt(x.change.proposed)}</span>}</li>)}</ul>}
          </section>
          <section className="panel" aria-label="Pattern alarms">
            <div className="ph"><h2>Loss-pattern alarms</h2><span className="lbl">Right = straddle rose 3%+ in 30 min</span></div>
            {Object.entries(r.record.patterns).map(([i, p]) => <div key={i} style={{ padding: '8px 16px' }}>
              <div className="lbl">{i}{p.expiry ? ' · ' + p.expiry : ''} · {p.minutes} minutes replayed</div>
              {p.status !== 'OK' ? <p className="muted" style={{ fontSize: 12 }}>{words(p.status)}</p> : <>
                <table className="t"><thead><tr><th className="l">Pattern</th><th>Alarms</th><th>Right</th><th>False</th></tr></thead>
                  <tbody>{Object.entries(p.patterns || {}).map(([k, v]) => <tr key={k}><td className="l">{words(k)}</td><td className="num">{v.alarms}</td><td className="num up">{v.right}</td><td className="num dn">{v.false}</td></tr>)}
                    {!Object.keys(p.patterns || {}).length && <tr><td className="l muted" colSpan={4}>No alarms</td></tr>}</tbody></table>
                {(p.spikes || []).map((x, k) => <div key={k} className="lbl" style={{ marginTop: 4 }}>Spike at {ist(x.at)}: +{num(x.rise_pct, 1)}% · {x.caught ? 'warned' : <span className="dn">no warning</span>}</div>)}</>}
            </div>)}
            {!Object.keys(r.record.patterns).length && <p className="muted" style={{ padding: 16, fontSize: 12 }}>No minute premiums were recorded for this session.</p>}
          </section>
          <section className="panel" aria-label="Exit score check">
            <div className="ph"><h2>Exit score check</h2><span className="lbl">P&amp;L change 30 min after each reading</span></div>
            <table className="t"><thead><tr><th className="l">Score</th><th>Readings</th><th>Next 30 min</th></tr></thead>
              <tbody>{r.record.calibration.buckets.map(b => <tr key={b.range}><td className="l">{b.range}</td><td className="num">{b.n}</td><td className={'num ' + tone(b.mean_forward_rupees)}>{rs(b.mean_forward_rupees, true)}</td></tr>)}</tbody></table>
            <p className="muted" style={{ padding: '8px 16px', fontSize: 11 }}>A useful score shows worse P&amp;L after higher readings. Needs {30}+ readings per band before it is judged.</p>
          </section>
          <section className="panel" aria-label="Data quality">
            <div className="ph"><h2>Data behind this review</h2></div>
            <dl className="kvgrid">
              <div><dt className="lbl">Valid minute premiums</dt><dd className="num">{pct(r.record.data.premium_valid_share as number | null)}</dd></div>
              <div><dt className="lbl">Feed bars recorded</dt><dd className="num">{(r.record.data.feed_bars || 0).toLocaleString('en-IN')}</dd></div>
              <div><dt className="lbl">Regime assessments</dt><dd className="num">{r.record.data.regime_assessments ?? 0}</dd></div>
              <div><dt className="lbl">Decision minutes logged</dt><dd className="num">{r.record.data.decision_minutes ?? 0}</dd></div>
            </dl>
            <ul className="rv-notes" style={{ padding: '0 16px 12px 32px' }}>{r.record.notes.map(n => <li key={n}>{n}</li>)}</ul>
            <p className="muted" style={{ padding: '0 16px 12px', fontSize: 11 }}>Written {istDate(r.created_at)} {ist(r.created_at)} · {words(r.trigger)} · {r.engine_version}</p>
          </section>
        </div>
      </div></>}
  </div>;
}
