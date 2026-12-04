import React from 'react';
import { useQuery, type UseQueryResult } from '@tanstack/react-query';
import { CartesianGrid, Legend, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import { get, ist, num, pts, rs, shortExpiry, stratName, tone, useDesk, words, type Run } from './api';
import { PBS } from './pbs-entry';

const CUTTER = 'DYNAMIC_LEG_CUTTING';
const STRADDLES = [PBS, CUTTER, 'PLAIN_STRADDLE'];
const BOOKS = { PAPER: 'Paper', LIVE: 'Real' } as const;
type Book = keyof typeof BOOKS;
type PremiumSession = { session_date: string; expiry: string; basis: string; valid: number };
type FeedBar = { minute: string; kind: string; name: string; strike: number | null; close: number | null; ticks: number };
type PricePoint = { time: number; premium: number | null; call: number | null; put: number | null; spot: number | null };
type Execution = Run & { events: { kind: string; record: { source?: string } }[] };
type ReviewReport = { status: string; record: { runs: { id: string; hold_to_close_net: number | null }[]; parameters?: { exit?: { square_off?: string } } } };
type Rise = { from: number; to: number; points: number; percent: number; call: number | null; put: number | null; spot: number | null };
type ThetaSignal = { name: string; label: string; fired: boolean; ready: boolean; value: number | null; display: string; threshold: string; detail: string };
type ThetaPremiumMove = { window: string; start_premium: number; end_premium: number; premium_rise: number; rise_pct: number; call_delta: number | null; put_delta: number | null };
type ThetaStallData = { status: string; reason?: string; signals: ThetaSignal[]; verdict: string; count: number; total: number;
  premium_moves: ThetaPremiumMove[]; strike: number | null; strikes: number[]; data_through: string | null;
  first_minute: string | null; expected_minutes: number; valid_minutes: number };

function sessionDate(value: Date) {
  return value.toLocaleDateString('en-CA', { timeZone: 'Asia/Kolkata' });
}

function entryPair(run: Execution) {
  const legs = run.legs.filter(l => l.opened_by === 'ENTRY');
  const call = legs.find(l => l.side === 'SELL' && l.option_type === 'CE');
  const put = legs.find(l => l.side === 'SELL' && l.option_type === 'PE');
  if (legs.length !== 2 || !call || !put || call.strike !== put.strike || call.quantity !== put.quantity || call.quantity <= 0) return null;
  return { strike: call.strike, quantity: call.quantity };
}

function premiumPath(rows: FeedBar[], index: string, strike: number, from: string, through: string): PricePoint[] {
  const byMinute = new Map<number, PricePoint>();
  const start = Date.parse(from), end = Date.parse(through);
  for (let time = start; time <= end; time += 60_000) {
    byMinute.set(time, { time, premium: null, call: null, put: null, spot: null });
  }
  for (const row of rows) {
    const point = byMinute.get(Date.parse(row.minute));
    if (!point || row.name !== index || row.close == null || row.close <= 0 || row.ticks <= 0) continue;
    if (row.kind === 'INDEX') point.spot = row.close;
    if (row.strike === strike && row.kind === 'CE') point.call = row.close;
    if (row.strike === strike && row.kind === 'PE') point.put = row.close;
  }
  for (const point of byMinute.values()) {
    if (point.call != null && point.put != null) point.premium = point.call + point.put;
  }
  return [...byMinute.values()];
}

const change = (from: number | null, to: number | null) => from == null || to == null ? null : to - from;

function largestRises(path: PricePoint[], minutes: number) {
  const candidates: Rise[] = [];
  let consecutive = 0;
  for (let i = 0; i < path.length; i++) {
    const end = path[i];
    consecutive = end.premium == null ? 0 : consecutive + 1;
    if (consecutive <= minutes || end.premium == null) continue;
    const start = path[i - minutes];
    if (start.premium == null || start.premium <= 0 || end.premium <= start.premium) continue;
    const points = end.premium - start.premium;
    candidates.push({ from: start.time, to: end.time, points, percent: 100 * points / start.premium,
      call: change(start.call, end.call), put: change(start.put, end.put), spot: change(start.spot, end.spot) });
  }
  const selected: Rise[] = [];
  for (const item of candidates.sort((a, b) => b.points - a.points || a.from - b.from)) {
    if (selected.every(r => item.to <= r.from || item.from >= r.to)) selected.push(item);
    if (selected.length === 5) break;
  }
  return selected;
}

const clock = (time: number) => ist(new Date(time).toISOString());

function ThetaStallPanel({ expiry, live, stall, chosenStrike, setStrike }: { expiry: string; live: boolean;
  stall: UseQueryResult<ThetaStallData>; chosenStrike?: number; setStrike: (strike: number | undefined) => void }) {
  const d = stall.data;
  const waiting = stall.isPending || stall.isPlaceholderData;
  const loaded = !waiting && !stall.isError && d;
  const vc = d?.verdict === 'STALL' ? 'r' : d?.verdict === 'CLEAR' ? 'g' : 'w';
  const strikeLabel = loaded && loaded.status === 'OK' ? `${num(loaded.strike, 0)} CE+PE` : '';
  return <section className="ts-panel" aria-label="Theta stall detection">
    <div className="ts-header">
      <span className="ts-title">Theta stall {strikeLabel && <span className="muted"> {strikeLabel}</span>}</span>
      <div className="ts-header-right">
        <select aria-label="Straddle strike" className="ts-strike-sel" value={chosenStrike ?? ''} onChange={e => setStrike(e.target.value ? Number(e.target.value) : undefined)}>
          <option value="">ATM at latest recorded spot</option>
          {(d?.strikes ?? []).map(s => <option key={s} value={s}>{num(s, 0)}</option>)}
        </select>
        {loaded && loaded.status === 'OK' && <span className={`ts-verdict ${vc}`}>{loaded.verdict} {loaded.count}/{loaded.total}</span>}
      </div>
    </div>
    {waiting ? <p className="ts-row muted" role="status">Loading recorded strike data…</p> :
      stall.isError ? <p className="ts-row" role="alert">Recorded strike data could not be loaded. <button className="btn sm" onClick={() => stall.refetch()}>Retry</button></p> :
      loaded && loaded.status !== 'OK' ? <p className="ts-row muted">{loaded.reason}</p> : null}
    {loaded && loaded.status === 'OK' && <>
      <p className="ts-row muted">
        {shortExpiry(expiry)} expiry · {loaded.valid_minutes} / {loaded.expected_minutes} session minutes with both legs · {ist(loaded.first_minute)}–{ist(loaded.data_through)} IST
        {live && ' · Refreshes every minute'}
      </p>
      {loaded.signals.map(s => <div key={s.name} className="ts-row">
      <span className={`ts-dot ${s.fired ? 'r' : s.ready ? 'g' : 'off'}`} />
      <span className="ts-rname">{s.label} <small className="muted">· {s.detail}</small></span>
      <span className="ts-rval">{s.display}</span>
      <span className="ts-rthresh">{s.ready ? s.threshold : 'waiting'}</span>
      </div>)}
      <div className="ts-moves">
        <div className="ts-row ts-moves-head">
          <span className="ts-rname">Largest 5-minute rises (IST)</span><span className="ts-rval">Points</span><span className="ts-rthresh">%</span>
        </div>
        <p className="ts-row muted">Each row compares CE + PE minute closes for the same strike. Windows with missing minutes are skipped.</p>
        {loaded.premium_moves.length === 0 && <p className="ts-row muted">No rise found across consecutive five-minute windows.</p>}
        {loaded.premium_moves.map(m => <div key={m.window} className="ts-row">
          <span className="ts-rname">{m.window} <small className="muted">· {num(m.start_premium, 2)} → {num(m.end_premium, 2)} · CE {pts(m.call_delta)} · PE {pts(m.put_delta)}</small></span>
          <span className="ts-rval dn">+{num(m.premium_rise, 2)}</span>
          <span className="ts-rthresh dn">+{num(m.rise_pct, 2)}%</span>
        </div>)}
      </div>
    </>}
  </section>;
}

export function ReviewPage() {
  const desk = useDesk().data;
  const today = sessionDate(desk?.server_time ? new Date(desk.server_time) : new Date());
  const [selectedDate, setDate] = React.useState('');
  const [index, setIndex] = React.useState('NIFTY');
  const [chosenExpiry, setExpiry] = React.useState('');
  const [chosenBook, setBook] = React.useState<Book>();
  const [strikeChoice, setStrikeChoice] = React.useState<{ scope: string; strike?: number }>();
  const session = selectedDate || today;
  const book = chosenBook ?? (desk?.mode === 'LIVE' ? 'LIVE' : 'PAPER');
  const recorded = useQuery({ queryKey: ['review-premium-sessions', index], refetchInterval: 60_000,
    queryFn: () => get<{ sessions: PremiumSession[] }>(`premiums/sessions?index=${index}&limit=200`) });
  const reports = useQuery({ queryKey: ['review-list'], refetchInterval: 60_000,
    queryFn: () => get<{ reports: { session_date: string }[] }>('review/reports') });
  const reportExists = !!reports.data?.reports.some(r => r.session_date === session);
  const report = useQuery({ queryKey: ['review', session], enabled: reportExists,
    queryFn: () => get<ReviewReport>('review/reports/' + session) });
  const executions = useQuery({ queryKey: ['runs', 'session-review', session, book], refetchInterval: session === today ? 60_000 : false,
    queryFn: () => get<{ runs: Execution[] }>(`execution/export?start=${session}&end=${session}&book=${book}`) });

  const validPremium = (recorded.data?.sessions ?? []).filter(r => r.basis === 'FIXED_STRIKE' && r.valid > 0);
  const dates = [...new Set([today, session, ...validPremium.map(r => r.session_date), ...(reports.data?.reports.map(r => r.session_date) ?? [])])].sort().reverse();
  const straddles = (executions.data?.runs ?? []).filter(r => r.index_symbol === index && STRADDLES.includes(r.strategy));
  const expiries = [...new Set([...validPremium.filter(r => r.session_date === session).map(r => r.expiry), ...straddles.map(r => r.expiry)])].sort();
  const expiry = expiries.includes(chosenExpiry) ? chosenExpiry : straddles.at(-1)?.expiry ?? expiries.find(e => e > session) ?? expiries[0];
  const positions = straddles.filter(r => r.expiry === expiry);
  const scope = `${index}/${session}/${expiry ?? ''}`;
  const strike = strikeChoice?.scope === scope ? strikeChoice.strike : undefined;
  const strikeParam = strike != null ? `&strike=${strike}` : '';
  const theta = useQuery({ queryKey: ['theta-stall', scope, strike], enabled: !!expiry, refetchInterval: session === today ? 60_000 : false,
    placeholderData: (previous, previousQuery) => previousQuery?.queryKey[1] === scope ? previous : undefined,
    queryFn: () => get<ThetaStallData>(`premiums/theta-stall?index=${index}&session=${session}&expiry=${expiry}${strikeParam}`) });
  const setSession = (value: string) => { setDate(value); setExpiry(''); };

  return <div className="page2" style={{ paddingTop: 0 }}>
    <div className="mhead">
      <h1 className="rv-h">Straddle session review</h1>
      <div className="ctl">
        <select aria-label="Session" value={session} onChange={e => setSession(e.target.value)}>
          {dates.map(d => <option key={d} value={d}>{d === today ? `Today · ${d}` : d}</option>)}
        </select>
        <select aria-label="Index" value={index} onChange={e => { setIndex(e.target.value); setExpiry(''); }}>
          <option value="NIFTY">NIFTY</option><option value="BANKNIFTY">BANKNIFTY</option>
        </select>
        <select aria-label="Expiry" value={expiry ?? ''} onChange={e => setExpiry(e.target.value)} disabled={!expiry}>
          {expiries.length ? expiries.map(e => <option key={e} value={e}>{shortExpiry(e)} · {e.slice(0, 4)}</option>) : <option value="">No recorded expiry</option>}
        </select>
        <select aria-label="Book" value={book} onChange={e => setBook(e.target.value as Book)}>
          <option value="PAPER">Paper</option><option value="LIVE">Real</option>
        </select>
      </div>
    </div>
    {expiry && <ThetaStallPanel expiry={expiry} live={session === today} stall={theta} chosenStrike={strike}
      setStrike={value => setStrikeChoice({ scope, strike: value })} />}
    <StrategyResults positions={positions} loading={executions.isPending} error={executions.error?.message} />
    {recorded.isError ? <div className="panel pad" role="alert">Premium sessions unavailable. {recorded.error.message}</div> :
      <PremiumReview index={index} session={session} expiry={expiry} theta={theta} waiting={recorded.isPending} />}
    <TradeReview positions={positions} report={report.data?.status === 'OK' ? report.data : undefined} loading={executions.isPending} />
  </div>;
}

function StrategyResults({ positions, loading, error }: { positions: Execution[]; loading: boolean; error?: string }) {
  const closed = positions.filter(r => r.status === 'CLOSED' && r.net_pnl != null);
  const stats = STRADDLES.map(strategy => {
    const runs = closed.filter(r => r.strategy === strategy);
    const measured = runs.flatMap(r => {
      const pair = entryPair(r);
      return pair ? [r.net_pnl! / pair.quantity] : [];
    });
    return { strategy, closed: runs.length, open: positions.filter(r => r.status === 'OPEN' && r.strategy === strategy).length,
      net: runs.length ? runs.reduce((sum, r) => sum + r.net_pnl!, 0) : null,
      average: measured.length && measured.length === runs.length ? measured.reduce((sum, n) => sum + n, 0) / measured.length : null };
  });
  const [pbs, cutter] = stats;
  const delta = cutter.average != null && pbs.average != null ? cutter.average - pbs.average : null;
  return <section className="panel" aria-label="Strategy outcomes">
    <div className="ph"><h2>Strategy outcomes</h2><span className="lbl">Executed trades · net after charges</span></div>
    {error ? <p className="pad" role="alert">{error}</p> : loading ? <p className="pad muted" role="status">Loading fills…</p> : <>
      <div className="tscroll"><table className="t">
        <thead><tr><th className="l">Strategy</th><th>Closed</th><th>Open</th><th>Total net P&amp;L</th>
          <th title="Net rupees divided by the original quantity of one straddle leg, averaged across closed trades.">Avg net points per trade</th></tr></thead>
        <tbody>{stats.map(s => <tr key={s.strategy}>
          <td className="l">{stratName(s.strategy)}</td><td className="num">{s.closed}</td><td className="num">{s.open}</td>
          <td className={'num ' + tone(s.net)}>{rs(s.net, true)}</td><td className={'num ' + tone(s.average)}>{pts(s.average)}</td>
        </tr>)}</tbody>
      </table></div>
      <p className="pad muted">{delta == null ? 'PBS vs Dynamic Leg Cutting needs closed trades with a measurable entry pair for both strategies.' : <>
        Dynamic Leg Cutting averaged <strong className={tone(delta)}>{pts(delta)} pts vs PBS</strong> on executed entries. Entry timing and fills can differ.
      </>}</p>
    </>}
  </section>;
}

function PremiumReview({ index, session, expiry, theta, waiting }: { index: string; session: string; expiry?: string;
  theta: UseQueryResult<ThetaStallData>; waiting: boolean }) {
  const [window, setWindow] = React.useState(15);
  const selected = !theta.isPlaceholderData && !theta.isError && theta.data?.status === 'OK' ? theta.data : undefined;
  const strike = selected?.strike;
  const from = selected?.first_minute, through = selected?.data_through;
  const hasSelection = !!expiry && strike != null && !!from && !!through;
  const bars = useQuery({ queryKey: ['review-straddle-bars', session, index, expiry, strike, from, through, selected?.valid_minutes], enabled: hasSelection,
    queryFn: () => get<{ rows: FeedBar[] }>(`feed/bars?session=${session}&index=${index}&expiry=${expiry}&strike=${strike}`) });
  const path = hasSelection ? premiumPath(bars.data?.rows ?? [], index, strike, from, through) : [];
  const paired = path.filter(p => p.premium != null);
  const matched = paired.filter(p => p.spot != null);
  const compare = matched.length >= 2 ? matched : paired;
  const first = compare[0], last = compare.at(-1);
  const rises = largestRises(path, window);
  const series = [
    { key: 'premium', delta: 'premiumDelta', label: 'CE + PE', stroke: 'var(--accent)', width: 2.5 },
    { key: 'call', delta: 'callDelta', label: 'Call (CE)', stroke: 'var(--warn)', width: 1.5 },
    { key: 'put', delta: 'putDelta', label: 'Put (PE)', stroke: 'var(--dn)', width: 1.5 },
    { key: 'spot', delta: 'spotDelta', label: `${index} spot`, stroke: '#848ee4', width: 2, dash: '5 3' },
  ] as const;
  const chart = first && last ? path.filter(p => p.time >= first.time && p.time <= last.time).map(p => ({ ...p,
    premiumDelta: change(first.premium, p.premium), callDelta: change(first.call, p.call), putDelta: change(first.put, p.put),
    spotDelta: matched.length >= 2 ? change(first.spot, p.spot) : null,
  })) : [];

  return <section className="panel" aria-label="Intraday premium pattern">
    <div className="ph"><h2>Intraday premium pattern</h2>{strike != null && <span className="lbl">{num(strike, 0)} CE + PE · fixed strike</span>}</div>
    {theta.isError || bars.isError ? <p className="pad" role="alert">{theta.error?.message ?? bars.error?.message}</p> :
      waiting || (!!expiry && (theta.isPending || theta.isPlaceholderData)) || (hasSelection && bars.isPending) ?
        <p className="pad muted" role="status">Loading the selected strike’s recorded prices…</p> : !first || !last ?
        <p className="pad muted">{theta.data?.reason ?? 'No paired call and put prices for this selection.'}</p> : <>
          <div className="strip rv-premium-stats">
            {series.map(({key, label, stroke}) => {
              const delta = key === 'spot' && matched.length < 2 ? null : change(first[key], last[key]);
              return <div key={key} className="stat" aria-label={`${label} summary`}>
                <span className="lbl"><span className="rv-price-swatch" style={{ background: stroke }} />{label}</span>
                <span className="num mid">{delta == null ? '—' : `${pts(delta)} pts`}</span>
                <span className="lbl num">{num(first[key])} → {num(last[key])}</span>
              </div>;
            })}
          </div>
          <p className="pad rv-chart-caption muted">Recorded minute closes · {clock(first.time)}–{clock(last.time)} IST · change from the first plotted minute.
            {matched.length < 2 && ` ${index} spot has insufficient matching minutes for comparison.`}</p>
          {chart.length > 1 && <div className="rv-chart" role="img" aria-label={`Change in ${index} spot, call, put and combined premium in points by time in IST`}>
            <ResponsiveContainer width="100%" height="100%"><LineChart data={chart} margin={{ top: 8, right: 22, bottom: 4, left: 4 }}>
              <CartesianGrid strokeDasharray="3 5" vertical={false} stroke="var(--border)" />
              <XAxis dataKey="time" tickFormatter={clock} minTickGap={40} stroke="var(--muted)" />
              <YAxis domain={['auto', 'auto']} tickFormatter={v => pts(Number(v), 0)} width={52} stroke="var(--muted)" />
              <ReferenceLine y={0} stroke="var(--muted)" />
              <Tooltip labelFormatter={v => `${clock(Number(v))} IST`} formatter={(v, name, item) => {
                const price = series.find(line => line.delta === item.dataKey)?.key;
                const level = price ? item.payload[price] : null;
                return [`${pts(Number(v))} pts · ${num(level)}`, name];
              }}
                contentStyle={{ background: 'var(--surface)', borderColor: 'var(--border)' }} />
              <Legend />
              {series.map(line => <Line key={line.key} dataKey={line.delta} name={line.label} type="linear" stroke={line.stroke}
                strokeWidth={line.width} strokeDasharray={'dash' in line ? line.dash : undefined} dot={false} connectNulls={false} isAnimationActive={false} />)}
            </LineChart></ResponsiveContainer>
          </div>}
          <div className="ph"><h3>Largest premium rises</h3>
            <label className="lbl">Window <select value={window} onChange={e => setWindow(Number(e.target.value))}>
              {[5, 15, 30].map(n => <option key={n} value={n}>{n} min</option>)}</select></label></div>
          {!rises.length ? <p className="pad muted">No {window}-minute rise with continuous recorded quotes.</p> : <div className="tscroll"><table className="t">
            <thead><tr><th className="l">Window (IST)</th><th>{index} Δ (pts)</th><th>Call Δ (pts)</th><th>Put Δ (pts)</th><th>Premium rise</th><th>Rise %</th></tr></thead>
            <tbody>{rises.map(r => <tr key={r.from}><td className="l num">{clock(r.from)}–{clock(r.to)}</td>
              <td className="num">{pts(r.spot)}</td><td className="num">{pts(r.call)}</td><td className="num">{pts(r.put)}</td>
              <td className="num dn">{pts(r.points)} pts</td><td className="num dn">{pts(r.percent, 1)}%</td></tr>)}</tbody>
          </table></div>}
        </>}
  </section>;
}

function TradeReview({ positions, report, loading }: { positions: Execution[]; report?: ReviewReport; loading: boolean }) {
  const holdByRun = new Map(report?.record.runs.map(r => [r.id, r.hold_to_close_net]));
  const squareOff = report?.record.parameters?.exit?.square_off?.slice(0, 5);
  const hasHold = !!squareOff && positions.some(r => holdByRun.get(r.id) != null);
  return <section className="panel" aria-label="Straddle trades">
    <div className="ph"><h2>Straddle trades</h2><span className="lbl">Entry and exit in IST</span></div>
    {loading ? <p className="pad muted" role="status">Loading trades…</p> : !positions.length ? <p className="pad muted">No straddles opened for this selection.</p> :
      <div className="tscroll"><table className="t">
        <thead><tr><th className="l">Strategy</th><th>Strike</th><th>Entry</th><th>Exit</th><th className="l">Exit reason</th>
          <th>Net points</th><th>Net P&amp;L</th>{hasHold && <th>Vs holding to {squareOff}</th>}</tr></thead>
        <tbody>{positions.map(r => {
          const pair = entryPair(r);
          const hold = holdByRun.get(r.id);
          const difference = hold != null && r.net_pnl != null ? r.net_pnl - hold : null;
          const reason = r.events.find(e => e.kind === 'CLOSED')?.record.source;
          return <tr key={r.id}>
            <td className="l">{stratName(r.strategy)}</td><td className="num">{num(pair?.strike, 0)}</td><td className="num">{ist(r.opened_at)}</td>
            <td className="num">{r.closed_at ? ist(r.closed_at) : 'Open'}</td><td className="l">{words(reason)}</td>
            <td className={'num ' + tone(r.net_pnl)}>{pts(pair && r.net_pnl != null ? r.net_pnl / pair.quantity : null)}</td>
            <td className={'num ' + tone(r.net_pnl)}>{rs(r.net_pnl, true)}</td>
            {hasHold && <td className={'num ' + tone(difference)}>{rs(difference, true)}</td>}
          </tr>;
        })}</tbody>
      </table></div>}
  </section>;
}
