import React, { useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import { act, get, num, pts, rs2, tone } from './api';
import './strategy-replay.css';

const strategies = {
  PROGRESSIVE_BOUNDARY_STRADDLE: 'PBS',
  DYNAMIC_LEG_CUTTING: 'Dynamic Cutter',
  PLAIN_STRADDLE: 'Plain Straddle',
  IRON_CONDOR: 'Iron Condor',
  POINT_TRACKER: 'Point Tracker',
  DOUBLE_DIAGONAL: 'Double Diagonal',
} as const;
type Strategy = keyof typeof strategies;
type Session = { date: string; expiries: string[] };
type Settings = { session: string; expiry: string; strategies: Strategy[]; entries: string[]; entry_mode: 'MATCHED' | 'NATIVE'; lots: number; max_loss: number; weekly_expiry?: string; hedge_expiry?: string };
type QuoteCoverage = { symbol: string; expiry: string | null; packets: number; usable_packets: number; first: string | null; last: string | null; gap_count: number; at_square_off?: { status: string; usable: boolean; received_age_seconds: number | null } };
type Coverage = {
  readiness: 'READY' | 'PARTIAL' | 'BLOCKED'; reasons: string[]; packets: number; first_tick: string | null; last_tick: string | null; bar_last: string | null;
  gap_count: number; material_threshold_seconds: number; gaps: { symbol: string; start: string; end: string; seconds: number }[];
  feeds: QuoteCoverage[]; cases: { strategy: Strategy; entry: string; reason: string | null; instruments: string[]; management_gaps?: string[]; square_off_unavailable?: string[] }[];
};
type FillQuote = { packet_id: number; received_age_seconds: number };
type Leg = { id: string; side: string; strike: number; option_type: string; expiry: string; quantity: number; entry_at: string; entry_price: number; exit_at: string | null; exit_price: number | null; entry_basis: string; exit_basis: string | null; closed_by: string | null; entry_quote?: FillQuote | null; exit_quote?: FillQuote | null };
type Case = {
  strategy: Strategy; scenario?: string; status: string; reason?: string | null; net?: number | null; mark?: number | null;
  opened_at?: string; closed_at?: string | null; exit_rule?: string | null; points?: number | null; charges?: number;
  legs?: Leg[]; events?: { id: string; at: string; kind: string; message?: string; source?: string; code?: string }[];
  path?: { at: string; net: number | null; spot: number | null; buyback_points: number | null }[];
  errors?: string[]; gaps?: Record<string, { at: string; last_observed: string | null }>;
};
type Result = {
  engine_version: string; fill_model: string; comparable_entries: string[];
  ranking: { strategy: Strategy; rank: number; samples: number; net: number; points: number; wins: number; drawdown: number; charges: number }[];
  cases: Case[];
};
type JobHeader = { id: string; status: string; settings: Settings; created_at: string; error?: string | null };
type Job = JobHeader & { coverage?: Coverage | null; result?: Result | null; progress?: string | null };

const timeFormat = new Intl.DateTimeFormat('en-GB', { timeZone: 'Asia/Kolkata', hour: '2-digit', minute: '2-digit', second: '2-digit' });
const ist = (value?: string | null) => value ? timeFormat.format(new Date(value)) : '—';
const phrase = (text: string) => text.toLowerCase().replaceAll('_', ' ').replace(/^./, c => c.toUpperCase());
const statusLabel: Record<string, string> = {
  CHECKING: 'Checking data', READY: 'Coverage checked', RUNNING: 'Replaying recorded ticks', BLOCKED: 'Coverage blocked',
  COMPLETED: 'Completed', DATA_GAP: 'Data gap', NO_ENTRY: 'Entry unavailable', ENGINE_ERROR: 'Engine error',
  OPEN_AT_END: 'Open at end', NO_SIGNAL: 'No entry signal', MANUAL_ENTRY: 'Manual entry required',
};
const status = (value: string) => statusLabel[value] ?? phrase(value);
const isWorking = (value?: string) => value === 'CHECKING' || value === 'RUNNING';

function CoveragePanel({ coverage, onRun, canRun, busy }: { coverage: Coverage; onRun: () => void; canRun: boolean; busy: boolean }) {
  return <section className="panel sr-panel" aria-labelledby="sr-quality">
    <div className="ph"><h2 id="sr-quality">Data quality</h2><strong className={coverage.readiness === 'READY' ? 'up' : 'warn-t'}>
      {{ READY: 'Coverage ready', PARTIAL: 'Coverage has gaps', BLOCKED: 'Replay blocked' }[coverage.readiness]}
    </strong></div>
    <div className="sr-body">
      <div className="sr-facts">
        <div><span>Raw packets</span><b className="num">{num(coverage.packets, 0)}</b></div>
        <div><span>Usable tick range · IST</span><b className="num">{ist(coverage.first_tick)} – {ist(coverage.last_tick)}</b></div>
        <div><span>Last minute bar · IST</span><b className="num">{ist(coverage.bar_last)}</b></div>
        <div><span>Feed gaps over {coverage.material_threshold_seconds}s</span><b className="num">{num(coverage.gap_count, 0)}</b></div>
      </div>
      {!!coverage.reasons.length && <p className="warn-t">{coverage.reasons.map(phrase).join(' · ')}</p>}
      {!!coverage.cases.length && <details open={coverage.cases.some(c => !!c.reason || !!c.management_gaps?.length || !!c.square_off_unavailable?.length)}><summary>Selected entries and required legs</summary>
        <div className="sr-scroll"><table><thead><tr><th>Entry · IST</th><th>Strategy</th><th>Required legs</th><th>Readiness</th></tr></thead><tbody>
          {coverage.cases.map(c => <tr key={c.strategy + c.entry}><td className="num">{ist(c.entry)}</td><td>{strategies[c.strategy]}</td>
            <td>{c.instruments.join(' · ') || '—'}</td><td>
              <span className={c.reason ? 'warn-t' : 'up'}>{c.reason ? phrase(c.reason) : 'Entry quotes ready'}</span>
              {!!c.management_gaps?.length && <div className="warn-t">Later gaps · {c.management_gaps.join(', ')}</div>}
              {!!c.square_off_unavailable?.length && <div className="warn-t">15:15 quote unavailable · {c.square_off_unavailable.join(', ')}</div>}
            </td></tr>)}
        </tbody></table></div>
      </details>}
      {!!coverage.gaps.length && <details><summary>Recorded gaps{coverage.gap_count > coverage.gaps.length ? ' · longest ' + coverage.gaps.length : ''}</summary>
        <div className="sr-scroll"><table><thead><tr><th>Feed</th><th>From · IST</th><th>To · IST</th><th>Duration</th></tr></thead><tbody>
          {coverage.gaps.map(g => <tr key={g.symbol + g.start}><td>{g.symbol}</td><td className="num">{ist(g.start)}</td>
            <td className="num">{ist(g.end)}</td><td className="num">{num(g.seconds, 1)}s</td></tr>)}
        </tbody></table></div>
      </details>}
      {!!coverage.feeds.length && <details><summary>Feed coverage and 15:15 quote checks</summary>
        <div className="sr-scroll"><table><thead><tr><th>Instrument</th><th>Usable packets</th><th>First · IST</th><th>Last · IST</th><th>15:15 status</th></tr></thead><tbody>
          {coverage.feeds.map(f => <tr key={f.symbol}><td>{f.symbol}</td><td className="num">{num(f.usable_packets, 0)} / {num(f.packets, 0)}</td>
            <td className="num">{ist(f.first)}</td><td className="num">{ist(f.last)}</td>
            <td>{f.at_square_off ? phrase(f.at_square_off.status) + (f.expiry && !f.at_square_off.usable ? ' · quote unavailable' : '') : '—'}</td></tr>)}
        </tbody></table></div>
      </details>}
      <div className="sr-actions"><button className="btn pri" disabled={!canRun || busy} onClick={onRun}>Run recorded ticks</button>
        {coverage.readiness === 'PARTIAL' && <span className="muted">Cases affected by material gaps stay outside the ranking.</span>}</div>
    </div>
  </section>;
}

function ReplayResults({ data, jobId, native }: { data: Result; jobId: string; native: boolean }) {
  const [selected, setSelected] = useState(0);
  const [metric, setMetric] = useState<'net' | 'spot' | 'buyback_points'>('net');
  const current = data.cases[selected];
  const best = data.ranking[0];
  const plot = current?.path?.map(p => ({ ...p, seconds: Date.parse(p.at) }));
  return <section className="panel sr-panel" aria-labelledby="sr-results">
    <div className="ph"><h2 id="sr-results">Strategy ranking</h2><a className="btn sm" href={'/api/v1/strategy-replay/jobs/' + jobId + '/export'}>Export replay</a></div>
    <div className="sr-body">
      <p className="muted">{native ? 'Native PBS entry · completed cases only' : data.comparable_entries.length + ' common entries · net P&L after charges · lower drawdown breaks ties'}</p>
      {data.ranking.length ? <div className="sr-scroll"><table><thead><tr><th>Rank</th><th>Strategy</th><th>Net P&amp;L</th><th>Net points</th><th>Behind leader</th><th>Wins / cases</th><th>Max drawdown</th></tr></thead><tbody>
        {data.ranking.map(row => <tr key={row.strategy}><td className="num">{row.rank}</td><td><button className="btn sm" onClick={() => setSelected(data.cases.findIndex(c => c.strategy === row.strategy && c.status === 'COMPLETED'))}>{strategies[row.strategy]}</button></td>
          <td className={'num ' + tone(row.net)}>{rs2(row.net)}</td><td className="num">{pts(row.points)}</td><td className="num">{row.rank === 1 ? '—' : rs2(best.net - row.net)}</td><td className="num">{row.wins} / {row.samples}</td><td className="num">{rs2(-row.drawdown)}</td></tr>)}
      </tbody></table></div> : <p className="muted">There are no comparable completed cases for this replay.</p>}
      <label className="sr-case lbl">Replay case
        <select value={selected} onChange={e => setSelected(Number(e.target.value))}>
          {data.cases.map((c, i) => <option key={i} value={i}>{strategies[c.strategy]} · {ist(c.scenario)} · {status(c.status)}</option>)}
        </select>
      </label>
      {current && <div className="sr-detail">
        <div className="sr-facts">
          <div><span>Case status</span><b>{status(current.status)}</b></div>
          <div><span>{current.net == null ? 'Last available mark' : 'Net P&L'}</span><b className={'num ' + tone(current.net ?? current.mark)}>{rs2(current.net ?? current.mark)}</b></div>
          <div><span>Entry → exit · IST</span><b className="num">{ist(current.opened_at)} → {ist(current.closed_at)}</b></div>
          <div><span>Exit rule</span><b>{current.exit_rule ? phrase(current.exit_rule) : '—'}</b></div>
        </div>
        {current.reason && <p className="warn-t">{phrase(current.reason)}</p>}
        {!!current.errors?.length && <p className="warn-t">{current.errors.map(phrase).join(' · ')}</p>}
        {current.gaps && Object.keys(current.gaps).length > 0 && <p className="warn-t">Open-position gaps · {Object.entries(current.gaps).map(([feed, g]) => feed + ' at ' + ist(g.at)).join(' · ')}</p>}
        {!!plot?.length && <div className="sr-chart">
          <label className="lbl">Series<select value={metric} onChange={e => setMetric(e.target.value as typeof metric)}>
            <option value="net">Net P&amp;L (₹)</option><option value="spot">NIFTY spot (points)</option><option value="buyback_points">Held straddle ask (points)</option></select></label>
          <ResponsiveContainer width="100%" height={220}>
            <LineChart data={plot}><CartesianGrid stroke="var(--border)" vertical={false} /><XAxis dataKey="seconds" type="number" domain={['dataMin','dataMax']} tickFormatter={v => ist(new Date(v).toISOString()).slice(0, 5)} tick={{ fill: 'var(--muted)', fontSize: 11 }} />
              <YAxis width={70} domain={metric === 'net' ? ['auto','auto'] : ['dataMin','dataMax']} tickFormatter={v => num(v)} tick={{ fill: 'var(--muted)', fontSize: 11 }} />
              <Tooltip labelFormatter={v => ist(new Date(Number(v)).toISOString())} formatter={v => metric === 'net' ? rs2(Number(v)) : num(Number(v), 2)} contentStyle={{ background: 'var(--surface)', borderColor: 'var(--border)' }} />
              <Line type="linear" dataKey={metric} stroke="var(--accent)" strokeWidth={2} dot={false} connectNulls={false} isAnimationActive={false} />
            </LineChart>
          </ResponsiveContainer>
        </div>}
        {!!current.legs?.length && <details open><summary>Leg fills</summary><div className="sr-scroll"><table>
          <thead><tr><th>Contract</th><th>Qty</th><th>Entry</th><th>Exit</th><th>Quote basis</th><th>Exit quote age</th></tr></thead><tbody>
            {current.legs.map(l => <tr key={l.id}><td>{l.side} {l.strike} {l.option_type} · {l.expiry}</td><td className="num">{l.quantity}</td>
              <td className="num">{num(l.entry_price, 2)} · {ist(l.entry_at)}</td><td className="num">{num(l.exit_price, 2)} · {ist(l.exit_at)}</td>
              <td>{l.entry_basis} → {l.exit_basis || 'Open'}</td><td>{l.exit_quote ? num(l.exit_quote.received_age_seconds, 2) + 's' : '—'}</td></tr>)}
          </tbody></table></div></details>}
        {!!current.events?.length && <details><summary>Engine decisions</summary><ol className="sr-events">
          {current.events.map(e => <li key={e.id}><span className="num">{ist(e.at)}</span> {e.message || e.code || e.source || phrase(e.kind)}</li>)}
        </ol></details>}
      </div>}
      <p className="muted">{data.fill_model}</p>
    </div>
  </section>;
}

export function StrategyReplayPage() {
  const client = useQueryClient();
  const sessions = useQuery({ queryKey: ['strategy-replay-sessions'], queryFn: () => get<{ sessions: Session[] }>('strategy-replay/sessions') });
  const history = useQuery({ queryKey: ['strategy-replay-history'], queryFn: () => get<{ jobs: JobHeader[] }>('strategy-replay/jobs'), refetchInterval: 10000 });
  const [day, setDay] = useState('');
  const [chosenExpiry, setExpiry] = useState('');
  const [chosenWeekly, setWeekly] = useState('');
  const [chosenHedge, setHedge] = useState('');
  const [selected, select] = useState<Strategy[]>(['PROGRESSIVE_BOUNDARY_STRADDLE', 'DYNAMIC_LEG_CUTTING', 'PLAIN_STRADDLE']);
  const [entryMode, setEntryMode] = useState<Settings['entry_mode']>('MATCHED');
  const [entryTimes, setEntryTimes] = useState('09:35, 11:00, 13:18:10, 14:08:41');
  const [lots, setLots] = useState('1');
  const [risk, setRisk] = useState('5000');
  const [jobId, setJobId] = useState<string | null>(null);
  const [version, setVersion] = useState(0);
  const [checkedVersion, setCheckedVersion] = useState(-1);
  const [acting, setActing] = useState(false);
  const [error, setError] = useState('');
  const jobQuery = useQuery({ queryKey: ['strategy-replay-job', jobId], enabled: !!jobId,
    queryFn: () => get<Job>('strategy-replay/jobs/' + jobId),
    refetchInterval: query => !query.state.data || isWorking(query.state.data.status) ? 1500 : false });
  const job = jobQuery.data;
  const busy = acting || (!!jobId && jobQuery.isPending) || isWorking(job?.status);
  const session = sessions.data?.sessions.find(s => s.date === day) || sessions.data?.sessions[0];
  const expiries = session?.expiries.filter(e => e >= session.date) || [];
  const expiry = expiries.includes(chosenExpiry) ? chosenExpiry : expiries[0];
  const later = expiries.filter(e => session && e > session.date);
  const weekly = later.includes(chosenWeekly) ? chosenWeekly : later[0];
  const hedges = later.filter(e => !!weekly && e > weekly);
  const hedge = hedges.includes(chosenHedge) ? chosenHedge : hedges[hedges.length - 1];
  const diagonal = entryMode === 'MATCHED' && selected.includes('DOUBLE_DIAGONAL');
  const entries = entryTimes.split(',').map(v => v.trim()).filter(Boolean);
  const entriesValid = entries.length > 0 && entries.length <= 8 && entries.every(v => /^([01]\d|2[0-3]):[0-5]\d(:[0-5]\d)?$/.test(v));
  const valid = !!expiry && selected.length > 0 && (!diagonal || (!!weekly && !!hedge))
    && (entryMode === 'NATIVE' ? selected.includes('PROGRESSIVE_BOUNDARY_STRADDLE') : entriesValid)
    && Number.isInteger(Number(lots)) && Number(lots) >= 1 && Number(lots) <= 20 && Number(risk) > 0 && Number(risk) <= 1000000;
  const edit = () => { setVersion(v => v+1); setError(''); };
  const dateChanged = (date: string) => { setDay(date); setExpiry(''); setWeekly(''); setHedge(''); edit(); };

  async function action(path: string, body?: Settings) {
    setActing(true); setError('');
    try {
      const response = await act<{ id?: string; status: string }>(path, 'POST', body);
      if (response.id) {
        setJobId(response.id);
        if (body) setCheckedVersion(version);
        await client.invalidateQueries({ queryKey: ['strategy-replay-job', response.id] });
      }
      await client.invalidateQueries({ queryKey: ['strategy-replay-history'] });
    } catch (e) { setError((e as Error).message); }
    finally { setActing(false); }
  }

  function check() {
    if (!session || !expiry || !valid) return;
    void action('strategy-replay/jobs', {
      session: session.date, expiry, strategies: selected, entries: entryMode === 'MATCHED' ? entries : [],
      entry_mode: entryMode, lots: Number(lots), max_loss: Number(risk),
      weekly_expiry: diagonal ? weekly : undefined, hedge_expiry: diagonal ? hedge : undefined,
    });
  }

  const ready = job?.status === 'READY';
  return <main className="page2 strategy-replay-page">
    <div className="sr-title"><div><h1>Strategy Replay</h1><p className="muted">NIFTY · Recorded ticks · Research runs</p></div></div>
    <section className="panel sr-panel" aria-labelledby="sr-setup">
      <div className="ph"><h2 id="sr-setup">Replay setup</h2><button className="btn pri" disabled={!valid || busy} onClick={check}>Check data quality</button></div>
      <div className="sr-body">
        {sessions.isPending && <p className="muted">Loading recorded sessions…</p>}
        {sessions.error && <div className="alert flat" role="alert">{sessions.error.message}</div>}
        {sessions.data && !sessions.data.sessions.length && <p className="warn-t">No recorded NIFTY sessions are available.</p>}
        <fieldset className="sr-fields" disabled={busy}>
          <label className="lbl">Trading session<select value={session?.date || ''} onChange={e => dateChanged(e.target.value)}>
            {sessions.data?.sessions.map(s => <option key={s.date}>{s.date}</option>)}</select></label>
          <label className="lbl">Option expiry<select value={expiry || ''} onChange={e => { setExpiry(e.target.value); edit(); }}>
            {expiries.map(e => <option key={e}>{e}</option>)}</select></label>
          <label className="lbl">Entry mode<select value={entryMode} onChange={e => { setEntryMode(e.target.value as Settings['entry_mode']); edit(); }}>
            <option value="MATCHED">Matched entries</option><option value="NATIVE">Native PBS entry</option>
          </select></label>
          {entryMode === 'MATCHED' && <label className="lbl sr-entry">Entry times · IST<input value={entryTimes} onChange={e => { setEntryTimes(e.target.value); edit(); }} /></label>}
          <label className="lbl">Lots<input type="number" min={1} max={20} value={lots} onChange={e => { setLots(e.target.value); edit(); }} /></label>
          <label className="lbl">Max loss · ₹<input type="number" min={1} value={risk} onChange={e => { setRisk(e.target.value); edit(); }} /></label>
          {diagonal && <>
            <label className="lbl">Weekly shorts<select value={weekly || ''} onChange={e => { setWeekly(e.target.value); edit(); }}>{later.map(e => <option key={e}>{e}</option>)}</select></label>
            <label className="lbl">Monthly hedges<select value={hedge || ''} onChange={e => { setHedge(e.target.value); edit(); }}>{hedges.map(e => <option key={e}>{e}</option>)}</select></label>
          </>}
        </fieldset>
        <fieldset className="sr-strategies" disabled={busy}><legend className="lbl">Strategies</legend>
          {(Object.keys(strategies) as Strategy[]).map(s => <label className="btn sm" key={s}>
            <input type="checkbox" checked={selected.includes(s)} onChange={() => { select(prev => prev.includes(s) ? prev.filter(x => x !== s) : [...prev, s]); edit(); }} />{strategies[s]}
          </label>)}
        </fieldset>
        {selected.includes('DYNAMIC_LEG_CUTTING') && <p className="muted">Dynamic Cutter uses the fixed ₹10,000 position loss stop.</p>}
        {entryMode === 'MATCHED' && !entriesValid && <p className="warn-t">Enter up to eight times in HH:MM or HH:MM:SS format, separated by commas.</p>}
        {diagonal && !hedge && <p className="warn-t">This session needs two later expiries for Double Diagonal.</p>}
        {entryMode === 'NATIVE' && <p className="muted">PBS applies its automatic entry checks. The other strategies require a chosen entry time.</p>}
        {(error || job?.error || jobQuery.error) && <div className="alert flat" role="alert">{error || job?.error || jobQuery.error?.message}</div>}
        {job && <div className="sr-actions" aria-live="polite"><b>{status(job.status)} · {job.settings.session}</b>{job.progress && <span className="num">Through {ist(job.progress)} IST</span>}
          {isWorking(job.status) && <button className="btn sm" disabled={acting} onClick={() => void action('strategy-replay/jobs/' + job.id + '/cancel')}>Cancel</button>}
          {ready && checkedVersion !== version && <span className="muted">Check data quality for the current setup.</span>}
        </div>}
      </div>
    </section>
    {job?.coverage && <CoveragePanel coverage={job.coverage} busy={busy} canRun={ready && checkedVersion === version}
      onRun={() => void action('strategy-replay/jobs/' + job.id + '/run')} />}
    {job?.result && <ReplayResults key={job.id} data={job.result} native={job.settings.entry_mode === 'NATIVE'} jobId={job.id} />}
    {!!history.data?.jobs.length && <section className="panel sr-panel" aria-label="Replay history">
      <div className="ph"><h2>Replay history</h2></div><div className="sr-scroll"><table><thead><tr><th>Session</th><th>Expiry</th><th>Entry mode</th><th>Status</th><th>Saved · IST</th></tr></thead><tbody>
        {history.data.jobs.map(item => <tr key={item.id}><td><button className="btn sm" disabled={busy} onClick={() => { setJobId(item.id); setCheckedVersion(-1); setError(''); }}>{item.settings.session}</button></td>
          <td className="num">{item.settings.expiry}</td><td>{item.settings.entry_mode === 'NATIVE' ? 'Native PBS' : 'Matched'}</td><td>{status(item.status)}</td><td className="num">{ist(item.created_at)}</td></tr>)}
      </tbody></table></div>
    </section>}
  </main>;
}
