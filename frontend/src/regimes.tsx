import React from 'react';
import { useQuery } from '@tanstack/react-query';

type Votes = { weight: number; votes: Record<string, number> | null; contribution?: Record<string, number> };
type Evidence = { key: string; category: string; label: string; status: 'AVAILABLE'|'NOT_AVAILABLE'; reason: string|null; display: string|null; source: string|null; reliability: string; as_of: string|null; explanation: string; historically_validated: boolean; direction: Votes; volatility: Votes; level_percentile: number|null; role: string|null };
type Outcome = { status: string; realized_return?: number|null; realized_direction?: string|null; direction_hit?: boolean|null; realized_vol_annualized?: number|null; realized_vol_level?: string|null; realized_vol_trend?: string|null; vol_level_hit?: boolean|null; vol_trend_hit?: boolean|null; reasons?: string[]; resolved_at?: string };
type Horizon = { horizon: string; horizon_label: string; status: 'CURRENT'|'STALE'|'NO_ASSESSMENT'; reason?: string; id?: string; direction?: string; conviction?: string|null; scores?: Record<string, number>|null; direction_coverage?: number|null; volatility_level?: string; volatility_level_percentile?: number|null; volatility_trend?: string; volatility_trend_scores?: Record<string, number>|null; expected_daily_vol?: number|null; reliability?: string; assessed_at?: string; age_seconds?: number; target?: any; reference?: any; outcome_rule?: any; evidence?: Evidence[]; insufficient_reasons?: string[]; outcome?: Outcome|null; rule_version?: string; inputs?: any };
type Overview = { index: string; server_time: string; rule_version: string; engine_version: string; market: {state: string; date: string}; feed: Record<string, any>; horizons: Horizon[]; history: Record<string, any>; engine: Record<string, any>; learning: Record<string, Record<string, any>>; notes: string[] };
type ClassMetrics = { n: number; hits: number; accuracy: number|null; accuracy_ci95: number[]|null; realized_base_rates: Record<string, number|null>; predicted_rates?: Record<string, number|null>; confusion?: Record<string, Record<string, number>>; baseline_majority?: {label: string; accuracy: number}; p_value_vs_majority?: number|null; [k: string]: any };
type HorizonPerf = { first_session: string; last_session: string; direction: ClassMetrics & { directional_sign: any; non_overlapping?: any; by_conviction: Record<string, {n: number; accuracy: number|null}>; calibration: Record<string, {score_from: number; score_to: number; n: number; realized_frequency: number|null; mean_score: number|null}[]>; by_year: Record<string, {n: number; accuracy: number|null}>; full_evidence_period?: any; assessments: number; insufficient: number; resolved: number; evidence_diagnostics?: Record<string, any> }; volatility: { level: ClassMetrics; trend: ClassMetrics } };
type Performance = { index: string; status: string; run_id?: string; created_at?: string; parameters?: Record<string, any>; historical: Record<string, HorizonPerf>|null; live: Record<string, any>|null; intraday_history?: string; validation?: any };
type Row = { id: string; horizon: string; assessed_at: string; direction: string; conviction: string|null; scores: Record<string, number>|null; volatility_level: string; volatility_trend: string; reliability: string; target: any; outcome: Outcome|null };

async function get<T>(path: string): Promise<T> { const r = await fetch('/api/v1/' + path); if (!r.ok) throw new Error('Regime service unavailable (' + r.status + ')'); return r.json(); }
const num = (n: number|null|undefined, d = 2) => n == null ? '—' : n.toLocaleString('en-IN', {minimumFractionDigits: d, maximumFractionDigits: d});
const pct = (n: number|null|undefined, d = 1) => n == null ? '—' : num(100 * n, d) + '%';
const words = (s: string|null|undefined) => !s ? '—' : s.replace(/_/g, ' ').toLowerCase().replace(/^./, c => c.toUpperCase());
const ist = (v: string|null|undefined, withDate = false) => v ? new Date(v).toLocaleString('en-IN', {timeZone: 'Asia/Kolkata', hour12: false, hour: '2-digit', minute: '2-digit', ...(withDate ? {day: '2-digit', month: 'short'} : {})}) + ' IST' : '—';
const day = (v: string|null|undefined) => v ? new Date(v + 'T00:00:00+05:30').toLocaleDateString('en-IN', {timeZone: 'Asia/Kolkata', weekday: 'short', day: '2-digit', month: 'short'}) : '—';
const HORIZON_ORDER = ['INTRADAY_2_4H', 'NEXT_SESSION', 'MULTI_SESSION_3_5'];
const HLABEL: Record<string, string> = {INTRADAY_2_4H: 'Next 2–4 hours', NEXT_SESSION: 'Next session', MULTI_SESSION_3_5: 'Next 3–5 sessions'};
const CLASS_COLOR: Record<string, string> = {BULLISH: 'var(--bull)', SIDEWAYS: 'var(--side)', BEARISH: 'var(--bear)'};
function Badge({children, tone}: {children: React.ReactNode; tone?: 'good'|'warn'|'bad'}) { return <span className={'badge' + (tone ? ' tone-' + tone : '')}>{children}</span>; }

export function MarketRegimes({index}: {index: string}) {
  const o = useQuery({queryKey: ['regimes', index], queryFn: () => get<Overview>('regimes/overview?index=' + index), refetchInterval: 15000});
  const perf = useQuery({queryKey: ['regime-performance', index], queryFn: () => get<Performance>('regimes/performance?index=' + index), staleTime: 300000, refetchInterval: 300000});
  const [chosen, setChosen] = React.useState('NEXT_SESSION');
  if (o.isPending) return <section className="panel"><p role="status">Loading market regimes…</p></section>;
  if (o.isError) return <section className="panel"><div role="alert">{o.error.message} <button onClick={() => o.refetch()}>Retry</button></div></section>;
  const data = o.data;
  const horizons = HORIZON_ORDER.map(h => data.horizons.find(x => x.horizon === h)!).filter(Boolean);
  const selected = horizons.find(h => h.horizon === chosen) || horizons[0];
  return <div className="regimes">
    <RegimeStatus data={data}/>
    <div className="notice regime-note" role="note"><strong>Evidence scores, not probabilities</strong><span>Each score is the share of the available evidence weight pointing that way. The scores have not been statistically calibrated; see historical performance below.</span></div>
    <section aria-label="Regime assessments by horizon" className="horizon-grid">{horizons.map(h => <HorizonCard key={h.horizon} h={h} active={h.horizon === selected?.horizon} onSelect={() => setChosen(h.horizon)}/>)}</section>
    {selected && <EvidencePanel horizons={horizons} selected={selected} onSelect={setChosen}/>}
    <PerformancePanel index={index} perf={perf.data} loading={perf.isPending} error={perf.isError ? perf.error.message : null} learning={data.learning}/>
    <LearningPanel index={index}/>
    <details className="panel method"><summary>Methodology &amp; limitations</summary><Method data={data}/></details>
  </div>;
}

function RegimeStatus({data}: {data: Overview}) {
  const f = data.feed; const h = data.history; const e = data.engine;
  const v = h.verified || {};
  return <section className="panel freshness" aria-label="Regime data reliability"><div className="kv">
    <div><span>Live feed</span><strong><Badge tone={f.spot_status === 'LIVE' ? 'good' : 'warn'}>{f.spot_status}</Badge></strong><small>{f.stream_status} · {f.authenticated ? 'logged in' : 'not logged in'}</small></div>
    <div><span>Market</span><strong>{words(data.market.state)}</strong><small>{day(data.market.date)} · Asia/Kolkata</small></div>
    <div><span>Verified history</span><strong>{h.status === 'VERIFIED' ? `To ${day(h.last_close_session)}` : 'Not available'}</strong><small>{h.status === 'VERIFIED' ? `${(v.closes ?? 0).toLocaleString('en-IN')} closes from ${v.first_close} · SHA-256 checked` : h.error}{h.live_sessions?.length ? ` · ${h.live_sessions.length} live session${h.live_sessions.length > 1 ? 's' : ''}` : ''}</small></div>
    <div><span>Engine</span><strong>{e.error_code || e.storage_error ? <Badge tone="bad">{e.error_code || e.storage_error}</Badge> : <Badge tone="good">RUNNING</Badge>}</strong><small>Last cycle {ist(e.last_cycle_at)} · {data.rule_version}</small></div>
    <div><span>Historical validation</span><strong>{words(e.validation?.status)}</strong><small>{e.validation?.run_id ? 'Run ' + String(e.validation.run_id).slice(0, 8) : e.validation?.reason || e.validation?.error || ''}</small></div>
  </div>{h.conflicts?.length ? <p className="warning">Live previous close differs from verified history for {h.conflicts.map((c: any) => c.session).join(', ')}; verified history is used.</p> : null}</section>;
}

function targetText(h: Horizon) {
  const t = h.target;
  if (!t) return 'Target window not verifiable from the exchange calendar';
  if (h.horizon === 'INTRADAY_2_4H') return `${ist(t.start)} → ${ist(t.end, true)} (240 trading min, checkpoint ${ist(t.checkpoint)})`;
  if (h.horizon === 'NEXT_SESSION') return `${day(t.sessions[0])} close vs ${day(t.reference_session)} close`;
  return `${day(t.sessions[0])} → ${day(t.sessions[t.sessions.length - 1])} (${t.sessions.length} sessions, checkpoint ${day(t.sessions[2])})`;
}

function ScoreBars({scores}: {scores: Record<string, number>|null|undefined}) {
  if (!scores) return null;
  return <div className="score-bars" role="list" aria-label="Direction evidence scores (not probabilities)">{['BULLISH', 'SIDEWAYS', 'BEARISH'].map(c => <div key={c} role="listitem" className="score-row"><span>{words(c)}</span><div className="bar" aria-hidden="true"><i style={{width: `${Math.max(0, Math.min(100, scores[c]))}%`, background: CLASS_COLOR[c]}}/></div><strong>{num(scores[c], 0)}</strong></div>)}</div>;
}

function HorizonCard({h, active, onSelect}: {h: Horizon; active: boolean; onSelect: () => void}) {
  const insufficient = h.direction === 'INSUFFICIENT_EVIDENCE';
  return <article className={'panel horizon-card' + (active ? ' selected' : '')} aria-label={h.horizon_label}>
    <div className="section-heading"><div><p className="eyebrow">{h.horizon_label.toUpperCase()}</p>
      {h.status === 'NO_ASSESSMENT' ? <h2>Not assessed</h2> : <h2 className={'regime-label ' + (h.direction || '').toLowerCase()}>{insufficient ? 'Insufficient evidence' : words(h.direction)}</h2>}</div>
      {h.status !== 'NO_ASSESSMENT' && <Badge tone={h.status === 'STALE' ? 'warn' : undefined}>{h.status === 'STALE' ? 'LAST SESSION' : 'CURRENT'}</Badge>}</div>
    {h.status === 'NO_ASSESSMENT' ? <p className="muted">{h.reason}</p> : <>
      <div className="chips">{h.conviction && <Badge>{h.conviction} conviction</Badge>}<Badge tone={h.reliability === 'HIGH' ? 'good' : h.reliability === 'INSUFFICIENT' ? 'bad' : 'warn'}>{h.reliability} reliability</Badge><Badge>{pct(h.direction_coverage, 0)} evidence weight</Badge></div>
      {insufficient ? <p className="invalid-reasons">{(h.insufficient_reasons || []).map(words).join(' · ')}</p> : <ScoreBars scores={h.scores}/>}
      <dl className="vol-line"><div><dt>Volatility</dt><dd>{words(h.volatility_level)}{h.volatility_level_percentile != null ? ` · ${num(h.volatility_level_percentile, 0)}th pct` : ''}</dd></div><div><dt>Trend</dt><dd>{words(h.volatility_trend)}</dd></div><div><dt>Typical daily move</dt><dd>{h.expected_daily_vol != null ? '±' + pct(h.expected_daily_vol, 2) : '—'}</dd></div></dl>
      <p className="target"><strong>Window</strong> {targetText(h)}</p>
      <small>Assessed {ist(h.assessed_at, true)}{h.status === 'STALE' ? ' · not live: intraday assessments run only while the market is open' : ''}</small>
      <OutcomeLine outcome={h.outcome}/>
      <button className="explain" onClick={onSelect} aria-pressed={active}>{active ? 'Showing evidence' : 'Explain this assessment'}</button></>}
  </article>;
}

function OutcomeLine({outcome}: {outcome: Outcome|null|undefined}) {
  if (!outcome) return <p className="muted outcome">Outcome pending: recorded once the window closes and real data are available.</p>;
  if (outcome.status !== 'RESOLVED') return <p className="muted outcome">Outcome unavailable: {(outcome.reasons || []).map(words).join(', ')}</p>;
  return <p className="outcome">Actual: {words(outcome.realized_direction)} ({outcome.realized_return != null ? (outcome.realized_return > 0 ? '+' : '') + pct(outcome.realized_return, 2) : '—'}){outcome.direction_hit != null && <> · <Badge tone={outcome.direction_hit ? 'good' : 'warn'}>{outcome.direction_hit ? 'MATCHED' : 'MISSED'}</Badge></>} · volatility {words(outcome.realized_vol_level)}</p>;
}

function VoteBar({votes}: {votes: Record<string, number>|null}) {
  if (!votes) return null;
  return <span className="vote" aria-label={'Votes: ' + Object.entries(votes).map(([k, v]) => `${words(k)} ${Math.round(100 * v)}%`).join(', ')}>{['BULLISH', 'SIDEWAYS', 'BEARISH'].map(c => <i key={c} style={{width: `${100 * (votes[c] || 0)}%`, background: CLASS_COLOR[c]}}/>)}</span>;
}

function EvidenceItem({e, part = 'direction'}: {e: Evidence; part?: 'direction'|'volatility'}) {
  const v = part === 'direction' ? e.direction : e.volatility;
  return <li className="evidence-item"><div className="evidence-top"><strong>{e.label}</strong>{part === 'direction' ? <VoteBar votes={v.votes}/> : <span className="vol-votes">{[...(v.votes ? Object.entries(v.votes).filter(([, x]) => x > 0.05).map(([k, x]) => `${words(k)} ${Math.round(100 * x)}%`) : []), ...(e.level_percentile != null ? [`level ${Math.round(e.level_percentile)}th pct`] : [])].join(' · ')}</span>}</div>
    <div>{e.display}</div>
    <small>{e.source || '—'} · {words(e.reliability)}{e.as_of ? ' · ' + (e.as_of.length > 10 ? ist(e.as_of, true) : day(e.as_of)) : ''} · weight {num(v.weight, 2)}{!e.historically_validated ? ' · live-only input (not in the historical backtest)' : ''}</small>
    <details><summary>Why it counts</summary><p>{e.explanation}</p></details></li>;
}

function EvidencePanel({horizons, selected, onSelect}: {horizons: Horizon[]; selected: Horizon; onSelect: (h: string) => void}) {
  const ev = selected.evidence || [];
  const used = ev.filter(e => e.status === 'AVAILABLE' && e.direction.votes && e.direction.weight);
  const groups: [string, Evidence[]][] = [['Supporting', used.filter(e => e.role === 'SUPPORTING')], ['Conflicting', used.filter(e => e.role === 'CONFLICTING')], ['Neutral', used.filter(e => e.role === 'NEUTRAL' || e.role == null)]];
  const vol = ev.filter(e => e.status === 'AVAILABLE' && ((e.volatility.votes && e.volatility.weight) || e.level_percentile != null));
  const missing = ev.filter(e => e.status === 'NOT_AVAILABLE');
  return <section className="panel" aria-label="Evidence"><div className="section-heading"><div><p className="eyebrow">EXPLAINABILITY</p><h2>Evidence · {selected.horizon_label}</h2></div><Badge>{selected.rule_version || ''}</Badge></div>
    <div className="expiry-tabs" role="tablist" aria-label="Horizon">{horizons.map(h => <button key={h.horizon} role="tab" aria-selected={h.horizon === selected.horizon} className={'expiry-tab' + (h.horizon === selected.horizon ? ' selected' : '')} onClick={() => onSelect(h.horizon)}><strong>{h.horizon_label}</strong><span>{h.direction ? words(h.direction) : 'Not assessed'}</span></button>)}</div>
    {selected.status === 'NO_ASSESSMENT' ? <p className="muted">{selected.reason}</p> : <>
      {selected.direction === 'INSUFFICIENT_EVIDENCE' && <p className="warning">No direction is called: {(selected.insufficient_reasons || []).map(words).join(' · ')}. The available evidence is still shown.</p>}
      <div className="evidence-grid">{groups.map(([name, items]) => <div key={name}><h3>{name} <small>({items.length})</small></h3>{items.length ? <ul>{items.map(e => <EvidenceItem key={e.key} e={e}/>)}</ul> : <p className="muted">None.</p>}</div>)}</div>
      <h3>Volatility evidence</h3>{vol.length ? <ul className="evidence-list">{vol.map(e => <EvidenceItem key={e.key} e={e} part="volatility"/>)}</ul> : <p className="muted">No volatility evidence available.</p>}
      <h3>Unavailable inputs</h3>{missing.length ? <ul className="missing-list">{missing.map(e => <li key={e.key}><strong>{e.label}</strong> — {words(e.reason)}{e.source ? ` (${e.source})` : ''}</li>)}</ul> : <p className="muted">Every configured input was available.</p>}
      <p className="muted">Nothing missing is estimated or carried forward. Coverage {pct(selected.direction_coverage, 0)} of the configured direction weight; outcome threshold ±{pct(selected.outcome_rule?.direction_threshold_log_return, 2)} (0.5σ·√h, fixed at the cutoff).</p></>}
  </section>;
}

function Acc({m}: {m?: {accuracy: number|null; accuracy_ci95?: number[]|null; n?: number}|null}) {
  if (!m || m.accuracy == null) return <>—</>;
  return <>{pct(m.accuracy)}{m.accuracy_ci95 ? <><br/><small>{pct(m.accuracy_ci95[0], 0)}–{pct(m.accuracy_ci95[1], 0)}</small></> : null}</>;
}

function PerformancePanel({perf, loading, error, learning}: {index: string; perf?: Performance; loading: boolean; error: string|null; learning: Overview['learning']}) {
  const [hz, setHz] = React.useState('NEXT_SESSION');
  const [cls, setCls] = React.useState('BULLISH');
  const hist = perf?.historical;
  const sel = hist?.[hz];
  const live = learning?.LIVE || {};
  return <section className="panel" aria-label="Historical performance"><div className="section-heading"><div><p className="eyebrow">VALIDATION · NO LOOK-AHEAD</p><h2>Historical predictive performance</h2></div><Badge>{perf?.status || 'LOADING'}</Badge></div>
    {loading ? <p role="status">Loading validation…</p> : error ? <p role="alert">{error}</p> : !hist ? <div className="empty compact"><h3>Validation not ready</h3><p>{words(perf?.validation?.status || perf?.status)} {perf?.validation?.error || ''}</p></div> : <>
      <p className="muted">Walk-forward: each session is assessed at its close using only data up to that close, then scored against what actually happened. No rule parameter was fitted to these data. Baselines use the same information.</p>
      <div className="table-scroll"><table><caption>Direction accuracy (3 classes) with 95% intervals. Majority = always calling the most frequent realized class (uses hindsight). Persistence = calling the last window's realized class.</caption>
        <thead><tr><th>Horizon</th><th>Sample</th><th>Engine</th><th>Majority</th><th>Persistence</th><th>Sign of bull/bear calls</th><th>Vol level</th><th>Vol level persistence</th><th>Vol trend</th><th>Vol trend persistence</th></tr></thead>
        <tbody>{['NEXT_SESSION', 'MULTI_SESSION_3_5'].map(k => { const p = hist[k]; if (!p) return null; const d = p.direction; const v = p.volatility; return <tr key={k} className={k === hz ? 'selected-row' : ''} onClick={() => setHz(k)}>
          <th>{HLABEL[k]}</th><td>{d.n.toLocaleString('en-IN')}<br/><small>{p.first_session} → {p.last_session}</small></td><td><Acc m={d}/></td><td>{pct(d.baseline_majority?.accuracy)}<br/><small>{words(d.baseline_majority?.label)}</small></td>
          <td>{pct(d.baseline_direction_persistence?.accuracy)}</td><td><Acc m={d.directional_sign}/><br/><small>n={d.directional_sign?.n} · p={num(d.directional_sign?.p_value_vs_half, 3)}</small></td>
          <td><Acc m={v.level}/></td><td>{pct(v.level.baseline_vol_level_persistence?.accuracy)}</td><td><Acc m={v.trend}/></td><td>{pct(v.trend.baseline_vol_trend_persistence?.accuracy)}</td></tr>; })}
          <tr><th>Next 2–4 hours</th><td colSpan={9} className="notes">Not available historically: no verified intraday index history exists before the live feed began on 23 Nov 2026. Live intraday assessments: {live.INTRADAY_2_4H?.assessments ?? 0} recorded, {live.INTRADAY_2_4H?.resolved ?? 0} resolved.</td></tr></tbody></table></div>
      {sel && <div className="perf-detail">
        <div><h3>Calibration · {HLABEL[hz]}</h3><div className="filters compact-filters"><label>Class<select value={cls} onChange={e => setCls(e.target.value)}>{['BULLISH', 'SIDEWAYS', 'BEARISH'].map(c => <option key={c} value={c}>{words(c)}</option>)}</select></label></div>
          <div className="table-scroll"><table><caption>How often the class actually happened for each band of its evidence score. Calibrated probabilities would match the band; these scores are not calibrated.</caption><thead><tr><th>Score band</th><th>Assessments</th><th>Mean score</th><th>Actually {words(cls).toLowerCase()}</th></tr></thead>
            <tbody>{sel.direction.calibration[cls].map(b => <tr key={b.score_from}><th>{b.score_from}–{Math.round(b.score_to)}</th><td>{b.n}</td><td>{num(b.mean_score, 1)}</td><td>{pct(b.realized_frequency)}</td></tr>)}</tbody></table></div></div>
        <div><h3>Confusion matrix</h3><div className="table-scroll"><table><caption>Rows: engine call. Columns: actual outcome.</caption><thead><tr><th>Call \ Actual</th>{['BULLISH', 'SIDEWAYS', 'BEARISH'].map(c => <th key={c}>{words(c)}</th>)}</tr></thead>
          <tbody>{['BULLISH', 'SIDEWAYS', 'BEARISH'].map(r => <tr key={r}><th>{words(r)}</th>{['BULLISH', 'SIDEWAYS', 'BEARISH'].map(c => <td key={c} className={r === c ? 'diag' : ''}>{sel.direction.confusion?.[r]?.[c] ?? 0}</td>)}</tr>)}</tbody></table></div>
          <p className="muted">Actual base rates: {Object.entries(sel.direction.realized_base_rates).map(([k, v]) => `${words(k)} ${pct(v)}`).join(' · ')}. By conviction: {Object.entries(sel.direction.by_conviction).map(([k, v]) => `${words(k)} ${pct(v.accuracy)} (n=${v.n})`).join(' · ')}.</p></div>
      </div>}
      <p className="muted">Run {perf?.run_id?.slice(0, 12)} · {perf?.parameters?.rule_version} · history {String(perf?.parameters?.history_artifact_sha256 || '').slice(0, 12)} · fitted parameters: {perf?.parameters?.fitted_parameters}.</p></>}
  </section>;
}

function LearningPanel({index}: {index: string}) {
  const q = useQuery({queryKey: ['regime-assessments', index], queryFn: () => get<{total: number; rows: Row[]}>('regimes/assessments?mode=LIVE&limit=30&index=' + index), refetchInterval: 60000});
  return <section className="panel" aria-label="Learning dataset"><div className="section-heading"><div><p className="eyebrow">LEARNING DATASET</p><h2>Recorded live assessments</h2></div><a className="button" href={'/api/v1/regimes/export?mode=LIVE&index=' + index}>Export CSV</a></div>
    <p className="muted">Every assessment is stored with its cutoff time, inputs, evidence, rule version and the outcome rule fixed at that time. Outcomes are added when the window closes and real data exist.</p>
    {q.isError ? <p role="alert">{q.error.message}</p> : !q.data?.rows.length ? <p className="muted">No live assessments recorded yet.</p> : <div className="table-scroll"><table><caption>{q.data.total.toLocaleString('en-IN')} live assessments for {index === 'NIFTY' ? 'NIFTY 50' : 'BANK NIFTY'}; latest 30 shown.</caption>
      <thead><tr><th>Assessed</th><th>Horizon</th><th>Call</th><th>Bull / Side / Bear</th><th>Volatility</th><th>Reliability</th><th>Outcome</th></tr></thead>
      <tbody>{q.data.rows.map(r => <tr key={r.id}><th>{ist(r.assessed_at, true)}</th><td>{HLABEL[r.horizon] || r.horizon}</td><td>{words(r.direction)}{r.conviction ? <><br/><small>{r.conviction}</small></> : null}</td><td>{r.scores ? ['BULLISH', 'SIDEWAYS', 'BEARISH'].map(c => num(r.scores![c], 0)).join(' / ') : '—'}</td><td>{words(r.volatility_level)} · {words(r.volatility_trend)}</td><td>{r.reliability}</td>
        <td>{!r.outcome ? <small>Pending</small> : r.outcome.status !== 'RESOLVED' ? <small>Unavailable</small> : <>{words(r.outcome.realized_direction)} {r.outcome.direction_hit != null && <Badge tone={r.outcome.direction_hit ? 'good' : 'warn'}>{r.outcome.direction_hit ? 'HIT' : 'MISS'}</Badge>}</>}</td></tr>)}</tbody></table></div>}
  </section>;
}

function Method({data}: {data: Overview}) {
  const m = useQuery({queryKey: ['regime-method'], queryFn: () => get<{definitions: Record<string, string>; rules: Record<string, any>}>('regimes/method'), staleTime: Infinity});
  return <><ul>{Object.entries(m.data?.definitions || {}).map(([k, v]) => <li key={k}><strong>{words(k)}:</strong> {v}</li>)}{data.notes.map(n => <li key={n}>{n}</li>)}
    <li><strong>Inputs:</strong> index prices (verified NSE history; live M2 feed), M3 premium intelligence (ATM straddle vs validated history, intraday premium trend), front-expiry OI/PCR (NSE bhavcopies; live ATM ± 10 strikes) and material events from the exchange calendar and observed price shocks.</li>
    <li><strong>Read-only:</strong> no orders, strategies or recommendations are produced.</li></ul></>;
}
