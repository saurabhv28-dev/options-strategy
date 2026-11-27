import React from 'react';
import { useQuery } from '@tanstack/react-query';
import { ResponsiveContainer, LineChart, Line, XAxis, YAxis, CartesianGrid, Tooltip, Legend, BarChart, Bar, Cell, ReferenceLine } from 'recharts';

type Leg = { instrument_token?: number|null; tradingsymbol?: string|null; ltp?: number|null; bid?: number|null; ask?: number|null; exchange_ts?: string|null; last_trade_ts?: string|null; status: string; age_seconds?: number|null };
type Observation = { index: string; expiry: string; basis: 'ROLLING_ATM'|'FIXED_STRIKE'; strike: number|null; status: 'VALID'|'INVALID'; reasons: string[]; warnings: string[]; sampled_at: string; spot: number|null; spot_status: string; spot_exchange_ts: string|null; atm_distance_points: number|null; quote_skew_seconds: number|null; ce: Leg; pe: Leg; straddle_points: number|null; ce_pct_spot: number|null; pe_pct_spot: number|null; straddle_pct_spot: number|null };
type Row = { minute: string; strike: number|null; spot: number|null; ce_ltp: number|null; pe_ltp: number|null; straddle_points: number|null; ce_pct_spot: number|null; pe_pct_spot: number|null; straddle_pct_spot: number|null; status: 'VALID'|'INVALID'; reasons: string[]; trading_dte: number|null };
type Change = { from_value: number; to_value: number; change: number; change_pct: number|null; from_minute: string; to_minute: string } | null;
type Metrics = { basis: string; status: string; primary_metric?: string; since_first?: Record<string,Change>; lookbacks?: {minutes:number;status:string;changes:Record<string,Change>}[]; direction?: string|null; high?: {value:number;minute:string;strike:number}; low?: {value:number;minute:string;strike:number}; strike_changes?: {minute:string;from_strike:number;to_strike:number}[]; coverage: {rows:number;valid:number;invalid:number;expected_minutes?:number;missing_minutes?:number;first_minute?:string|null;last_minute?:string|null}; note?: string };
type CellT = { window: string; family: string; metric: string; trading_dte: number; current_pct: number; status: string; n_valid?: number|null; mean?: number|null; median?: number|null; stddev?: number|null; minimum?: number|null; maximum?: number|null; p10?: number|null; p25?: number|null; p50?: number|null; p75?: number|null; p90?: number|null; p95?: number|null; quality?: string|null; coverage_quality?: string|null; deviation_from_mean_pct?: number|null; difference_from_mean_pp?: number|null; percentile_rank?: number|null; percentile_bracket?: string|null; range_position?: string|null; suppressed_reasons: string[]; reconciliation?: string|null; earliest?: string|null; latest?: string|null };
type Comparison = { status: string; reason: string|null; label: string; comparability: string; comparability_text: string; source: 'LIVE'|'LAST_RECORDED'; observed_at: string|null; families: string[]; cells: CellT[]; benchmark_version: string|null; as_of: string|null; algorithm_version: string|null; reconciliation: string|null };
type Expiry = { expiry: string; expiry_family: string|null; trading_dte: number|null; calendar_status: string|null; roles: string[]; comparability: string; anchor: {strike:number;set_at:string}|null; rolling: Observation; fixed: Observation; last_valid: {rolling: Row|null; fixed: Row|null}; comparison: Comparison; intraday: {rolling: Metrics; fixed: Metrics} };
type Overview = { index: string; session_date: string; server_time: string; engine_version: string; feed: Record<string, any>; default_expiry: string|null; expiries: Expiry[]; history: Record<string, any>; recorder: Record<string, any>; method: Record<string,string> };
type Intraday = { index: string; session_date: string; expiry: string|null; status: string; anchor: {strike:number;set_at:string}|null; series: {basis:string;rows:Row[];metrics:Metrics}[] };
type Distribution = { status: string; reason?: string|null; observations: {trade_date:string;value:number;family:string}[]; stats: CellT|null; reconciled: boolean|null };
type StrikesResponse = { index: string; expiry: string; spot: number|null; atm_strike: number|null; strikes: number[] };

async function get<T>(path:string):Promise<T>{const r=await fetch('/api/v1/'+path);if(!r.ok)throw new Error('Premium service unavailable ('+r.status+')');return r.json()}
const num=(n:number|null|undefined,d=2)=>n==null?'—':n.toLocaleString('en-IN',{minimumFractionDigits:d,maximumFractionDigits:d});
const pct=(n:number|null|undefined,d=3)=>n==null?'—':num(n,d)+'%';
const signed=(n:number|null|undefined,d=2,unit='')=>n==null?'—':(n>0?'+':'')+num(n,d)+unit;
const ist=(v:string|null|undefined,seconds=true)=>v?new Date(v).toLocaleTimeString('en-IN',{timeZone:'Asia/Kolkata',hour12:false,hour:'2-digit',minute:'2-digit',...(seconds?{second:'2-digit'}:{})})+' IST':'—';
const label:Record<string,string>={straddle_pct_spot:'Straddle',ce_pct_spot:'Call (CE)',pe_pct_spot:'Put (PE)',all_nearest:'All nearest',weekly:'Weekly',monthly:'Monthly',NEAREST_LISTED:'Nearest listed',NEAREST_AFTER_TODAY:'Nearest after today',SELECTED:'Selected',OPEN_POSITION:'Open position'};
const words=(s:string)=>s.replace(/_/g,' ').toLowerCase().replace(/^./,c=>c.toUpperCase());
const NOTES:Record<string,string>={LTP_OUTSIDE_BID_ASK:'last trade outside current bid/ask',DEPTH_UNAVAILABLE:'no bid/ask depth',LAST_TRADE_OLDER_THAN_60S:'last trade over 60 s old'};
const quoteNote=(code:string)=>{const leg=code.slice(0,2);const text=NOTES[code.slice(3)];return text?`${leg} ${text}`:words(code)};
function Badge({children,tone}:{children:React.ReactNode;tone?:'good'|'warn'|'bad'}){return <span className={'badge'+(tone?' tone-'+tone:'')}>{children}</span>}
function Signed({value,d=2,unit=''}:{value:number|null|undefined;d?:number;unit?:string}){return <span className={value==null||value===0?'':value>0?'up':'down'}>{signed(value,d,unit)}</span>}

export function PremiumIntelligence({index}:{index:string}){
 const o=useQuery({queryKey:['premiums',index],queryFn:()=>get<Overview>('premiums/overview?index='+index),refetchInterval:2000});
 const [chosen,setChosen]=React.useState<string|null>(null);
 const [explorerStrike,setExplorerStrike]=React.useState<number|null>(null);
 React.useEffect(()=>{setChosen(null);setExplorerStrike(null)},[index]);
 if(o.isPending)return <section className="panel"><p role="status">Loading premium intelligence…</p></section>;
 if(o.isError)return <section className="panel"><div role="alert">{o.error.message} <button onClick={()=>o.refetch()}>Retry</button></div></section>;
 const data=o.data;const expiry=data.expiries.find(e=>e.expiry===chosen)||data.expiries.find(e=>e.expiry===data.default_expiry)||data.expiries[0];
 return <div className="premiums">
  <Freshness data={data}/>
  {!expiry?<section className="panel empty"><Badge>NOT_AVAILABLE</Badge><h2>No listed expiry</h2><p>Connect Kite in Settings so the instrument master and quotes are available.</p></section>:<>
  <section className="panel"><div className="section-heading"><div><p className="eyebrow">EXPIRY &amp; TRADING DTE</p><h2>Tracked contracts · {index==='NIFTY'?'NIFTY 50':'BANK NIFTY'}</h2></div></div>
   <div className="expiry-tabs" role="tablist" aria-label="Tracked expiries">{data.expiries.map(e=><button key={e.expiry} role="tab" aria-selected={e.expiry===expiry.expiry} className={'expiry-tab'+(e.expiry===expiry.expiry?' selected':'')} onClick={()=>setChosen(e.expiry)}>
    <strong>{e.expiry}</strong><span>{e.trading_dte==null?'DTE unverified':`${e.trading_dte} trading DTE`} · {e.expiry_family?label[e.expiry_family]:'family unverified'}</span><small>{e.roles.map(r=>label[r]||r).join(' · ')}</small>
    <Badge tone={e.comparability==='COMPARABLE'?'good':'warn'}>{e.comparability==='COMPARABLE'?'HISTORY MATCH':words(e.comparability).toUpperCase()}</Badge></button>)}</div>
   <p className="muted">{expiry.comparison.comparability_text}</p></section>
  <div className="premium-grid"><PremiumCard title="Rolling ATM" note="Follows the current at-the-money strike" obs={expiry.rolling} last={expiry.last_valid.rolling}/><ConfigurableStrikeCard index={index} expiry={expiry} selectedStrike={explorerStrike} onStrikeChange={setExplorerStrike}/></div>
  <ComparisonPanel index={index} expiry={expiry}/>
  <IntradayPanel index={index} expiry={expiry} selectedStrike={explorerStrike}/>
  <details className="panel method"><summary>Methodology &amp; limitations</summary><ul>{Object.entries(data.method).map(([k,v])=><li key={k}><strong>{words(k)}:</strong> {v}</li>)}<li><strong>History:</strong> NSE EOD closing premiums, validated Gate B archive as of {data.history.as_of||'—'} ({data.history.algorithm_version||'—'}). Windows exclude the as-of session. Percentile rank = share of historical EOD observations ≤ current; shown only with ≥20 samples and qualified coverage.</li><li><strong>Indicative:</strong> intraday LTP is not an exchange closing price, and premiums decay through the day. Treat comparisons as context, not signals.</li><li><strong>0 DTE</strong> has no history and is never compared with 1 DTE. BANK NIFTY history is not validated.</li></ul></details></>}
 </div>
}

function Freshness({data}:{data:Overview}){
 const f=data.feed;const r=data.recorder;const h=data.history;
 const live=f.spot_status==='LIVE';
 return <section className="panel freshness" aria-label="Market data freshness"><div className="kv">
  <div><span>Feed</span><strong><Badge tone={live?'good':'warn'}>{f.spot_status}</Badge></strong><small>{f.stream_status} · {f.session_status}</small></div>
  <div><span>Spot</span><strong>{num(f.spot)}</strong><small>Exchange {ist(f.spot_exchange_ts)} · {f.spot_age_seconds==null?'age unknown':Math.round(f.spot_age_seconds)+'s old'}</small></div>
  <div><span>Session</span><strong>{f.is_market_open?'Market open':'Market closed'}</strong><small>{f.session_type} · {data.session_date}</small></div>
  <div><span>Minute recorder</span><strong>{r.recorded_today??0} rows today</strong><small>Last minute {ist(r.last_recorded_minute,false)}{r.error_code?' · '+r.error_code:''}{r.storage_error?' · '+r.storage_error:''}</small></div>
  <div><span>History</span><strong>{h.status==='HISTORICAL'?`As of ${h.as_of}`:'Not available'}</strong><small>{h.status==='HISTORICAL'?`Reconciled ${h.matched}/${h.keys} keys · ${h.validated_pairs?.toLocaleString()} pairs`:h.reason}</small></div>
 </div>{!live&&<p className="warning">Live values are withheld until spot, call and put quotes are fresh (exchange time ≤ 10 s, ≤ 3 s apart). Last valid minute observations are labelled with their time.</p>}</section>
}

function PremiumCard({title,note,obs,last}:{title:string;note:string;obs:Observation;last:Row|null}){
 const valid=obs.status==='VALID';
 return <section className="panel premium-card" aria-label={title}><div className="section-heading"><div><p className="eyebrow">{title.toUpperCase()}</p><h3>{obs.strike==null?'Strike unavailable':`Strike ${num(obs.strike,0)}`}</h3><small>{note}</small></div><Badge tone={valid?'good':'warn'}>{valid?'LIVE':'NOT LIVE'}</Badge></div>
  {valid?<div className="headline"><div><span>Straddle</span><strong>{num(obs.straddle_points)}</strong><small>points</small></div><div><span>Normalized</span><strong>{pct(obs.straddle_pct_spot,4)}</strong><small>of spot {num(obs.spot)}</small></div></div>
  :<div className="invalid"><p><strong>No live value.</strong> {obs.reasons.map(words).join(' · ')}</p>{last?<p className="muted">Last valid minute {ist(last.minute,false)}: straddle {num(last.straddle_points)} pts · {pct(last.straddle_pct_spot,4)} of spot (strike {num(last.strike,0)}) — not live.</p>:<p className="muted">No valid observation recorded this session.</p>}</div>}
  <div className="table-scroll"><table><caption>LTP premiums; normalized by the contemporaneous index LTP.</caption><thead><tr><th>Leg</th><th>LTP</th><th>Bid / Ask</th><th>% of spot</th><th>Exch. time (IST)</th></tr></thead><tbody>
   {(['ce','pe'] as const).map(k=>{const l=obs[k];return <tr key={k}><th>{k==='ce'?'CE':'PE'}</th><td>{num(l.ltp)}</td><td>{num(l.bid)} / {num(l.ask)}</td><td>{pct(k==='ce'?obs.ce_pct_spot:obs.pe_pct_spot,4)}</td><td>{ist(l.exchange_ts).replace(' IST','')}<br/><small>{l.age_seconds!=null?Math.round(l.age_seconds)+'s · ':''}{l.status}</small></td></tr>})}
   <tr><th>Straddle</th><td>{num(obs.straddle_points)}</td><td>—</td><td>{pct(obs.straddle_pct_spot,4)}</td><td>Skew {obs.quote_skew_seconds==null?'—':obs.quote_skew_seconds+'s'}<br/><small>{obs.status}</small></td></tr></tbody></table></div>
  <small>ATM distance {signed(obs.atm_distance_points)} pts{obs.warnings.length?' · Quote notes (informational, value still valid): '+obs.warnings.map(quoteNote).join(', '):''}</small></section>
}

function ConfigurableStrikeCard({index,expiry,selectedStrike,onStrikeChange}:{index:string;expiry:Expiry;selectedStrike:number|null;onStrikeChange:(s:number|null)=>void}){
 const strikesQ=useQuery({queryKey:['strikes',index,expiry.expiry],queryFn:()=>get<StrikesResponse>(`premiums/strikes?index=${index}&expiry=${expiry.expiry}`),refetchInterval:10000});
 const setSelectedStrike=onStrikeChange;
 const strikes=strikesQ.data?.strikes||[];
 const atmStrike=strikesQ.data?.atm_strike;
 const activeStrike=selectedStrike??expiry.anchor?.strike??atmStrike??null;
 const obsQ=useQuery({queryKey:['strike_obs',index,expiry.expiry,activeStrike],queryFn:()=>get<Observation>(`premiums/strike_observation?index=${index}&expiry=${expiry.expiry}&strike=${activeStrike}`),enabled:activeStrike!=null,refetchInterval:2000});
 const obs=obsQ.data||expiry.fixed;
 const valid=obs.status==='VALID';
 const isCustom=selectedStrike!=null&&selectedStrike!==expiry.anchor?.strike;
 return <section className="panel premium-card" aria-label="Configurable strike"><div className="section-heading"><div><p className="eyebrow">STRIKE EXPLORER</p><div style={{display:'flex',alignItems:'center',gap:'0.75rem',flexWrap:'wrap'}}><h3>Strike</h3>
  <select value={activeStrike??''} onChange={e=>{const v=Number(e.target.value);setSelectedStrike(v||null)}} style={{fontSize:'1rem',padding:'0.25rem 0.5rem',borderRadius:'4px',border:'1px solid var(--border, #444)',background:'var(--bg-input, #1a1a2e)',color:'inherit',minWidth:'120px'}}>
   {!strikes.length&&activeStrike!=null&&<option value={activeStrike}>{num(activeStrike,0)}</option>}
   {strikes.map(s=><option key={s} value={s}>{num(s,0)}{s===atmStrike?' (ATM)':''}{expiry.anchor&&s===expiry.anchor.strike?' (anchor)':''}</option>)}
  </select></div>
  <small>{isCustom?'User-selected strike':(expiry.anchor?`Session anchor from ${ist(expiry.anchor.set_at,false)}`:'Select a strike to view premiums')}</small></div><Badge tone={valid?'good':'warn'}>{valid?'LIVE':'NOT LIVE'}</Badge></div>
  {valid?<div className="headline"><div><span>Straddle</span><strong>{num(obs.straddle_points)}</strong><small>points</small></div><div><span>Normalized</span><strong>{pct(obs.straddle_pct_spot,4)}</strong><small>of spot {num(obs.spot)}</small></div></div>
  :<div className="invalid"><p><strong>No live value.</strong> {obs.reasons.map(words).join(' · ')}</p></div>}
  <div className="table-scroll"><table><caption>LTP premiums; normalized by the contemporaneous index LTP.</caption><thead><tr><th>Leg</th><th>LTP</th><th>Bid / Ask</th><th>% of spot</th><th>Exch. time (IST)</th></tr></thead><tbody>
   {(['ce','pe'] as const).map(k=>{const l=obs[k];return <tr key={k}><th>{k==='ce'?'CE':'PE'}</th><td>{num(l.ltp)}</td><td>{num(l.bid)} / {num(l.ask)}</td><td>{pct(k==='ce'?obs.ce_pct_spot:obs.pe_pct_spot,4)}</td><td>{ist(l.exchange_ts).replace(' IST','')}<br/><small>{l.age_seconds!=null?Math.round(l.age_seconds)+'s · ':''}{l.status}</small></td></tr>})}
   <tr><th>Straddle</th><td>{num(obs.straddle_points)}</td><td>—</td><td>{pct(obs.straddle_pct_spot,4)}</td><td>Skew {obs.quote_skew_seconds==null?'—':obs.quote_skew_seconds+'s'}<br/><small>{obs.status}</small></td></tr></tbody></table></div>
  <small>ATM distance {signed(obs.atm_distance_points)} pts{obs.warnings?.length?' · Quote notes: '+obs.warnings.map(quoteNote).join(', '):''}</small></section>
}

function ComparisonPanel({index,expiry}:{index:string;expiry:Expiry}){
 const c=expiry.comparison;const [family,setFamily]=React.useState<string>('');const [metric,setMetric]=React.useState('straddle_pct_spot');const [windowKey,setWindow]=React.useState('5Y');
 const fam=c.families.includes(family)?family:c.families[0]||'all_nearest';
 const cells=c.cells.filter(x=>x.family===fam&&x.metric===metric);
 const dist=useQuery({queryKey:['distribution',index,windowKey,expiry.trading_dte,fam,metric],queryFn:()=>get<Distribution>(`premiums/distribution?index=${index}&window=${windowKey}&dte=${expiry.trading_dte}&family=${fam}&metric=${metric}`),enabled:c.status==='INDICATIVE_INTRADAY_VS_EOD'&&expiry.trading_dte!=null,staleTime:600000});
 const current=cells.find(x=>x.window===windowKey)?.current_pct;
 return <section className="panel"><div className="section-heading"><div><p className="eyebrow">HISTORICAL COMPARISON</p><h2>Premium vs 5Y / 1Y / 3M / 4W history</h2></div><Badge tone={c.status==='INDICATIVE_INTRADAY_VS_EOD'?'warn':undefined}>{c.status==='INDICATIVE_INTRADAY_VS_EOD'?'INDICATIVE · INTRADAY vs EOD':c.status}</Badge></div>
  {c.status!=='INDICATIVE_INTRADAY_VS_EOD'?<div className="empty compact"><h3>{c.status==='NOT_COMPARABLE'?'No matching historical benchmark':'Comparison unavailable'}</h3><p>{c.comparability_text}{c.reason&&c.status!=='NOT_COMPARABLE'?' · '+words(c.reason):''}</p></div>:<>
  <p className="warning">{c.label} {c.source==='LAST_RECORDED'?`Using the last valid minute observation (${ist(c.observed_at,false)}), not a live quote.`:''}</p>
  <p className="muted">Rolling-ATM premiums only: fixed-strike contracts stop being at the money once spot moves, so they are not compared with ATM history.</p>
  <div className="filters"><label>Expiry family<select value={fam} onChange={e=>setFamily(e.target.value)}>{c.families.map(f=><option key={f} value={f}>{label[f]||f}</option>)}</select></label>
   <label>Premium metric<select value={metric} onChange={e=>setMetric(e.target.value)}>{['straddle_pct_spot','ce_pct_spot','pe_pct_spot'].map(m=><option key={m} value={m}>{label[m]}</option>)}</select></label>
   <label>Distribution window<select value={windowKey} onChange={e=>setWindow(e.target.value)}>{['5Y','1Y','3M','4W'].map(w=><option key={w}>{w}</option>)}</select></label></div>
  <div className="table-scroll"><table><caption>{label[metric]} at {expiry.trading_dte} trading DTE, {label[fam]||fam} expiries; values in % of spot. Benchmark {c.as_of} · reconciliation {c.reconciliation}.</caption><thead><tr>{['Window','Current','Mean','Median','vs mean','Percentile rank','Quantile band','Samples','Quality · coverage','Notes'].map(h=><th key={h}>{h}</th>)}</tr></thead>
   <tbody>{cells.map(x=><tr key={x.window} className={x.window===windowKey?'selected-row':''} onClick={()=>setWindow(x.window)}><th>{x.window}</th><td>{pct(x.current_pct)}</td><td>{pct(x.mean)}</td><td>{pct(x.median)}</td><td><Signed value={x.deviation_from_mean_pct} d={1} unit="%"/></td><td>{x.percentile_rank==null?'—':num(x.percentile_rank,1)}</td><td>{x.percentile_bracket||'—'}</td><td>{x.n_valid??'—'}</td><td><Badge>{x.quality||'—'}</Badge><br/><small>{x.coverage_quality||'—'}</small></td><td className="notes"><small>{x.suppressed_reasons.length?x.suppressed_reasons.map(words).join(', '):x.range_position?words(x.range_position):''}</small></td></tr>)}</tbody></table></div>
  <DistributionChart dist={dist.data} loading={dist.isPending} current={current} windowKey={windowKey}/></>}
 </section>
}

function DistributionChart({dist,loading,current,windowKey}:{dist?:Distribution;loading:boolean;current?:number;windowKey:string}){
 if(loading)return <p role="status">Loading historical distribution…</p>;
 if(!dist||dist.status!=='HISTORICAL'||!dist.observations.length)return <p className="muted">Historical distribution unavailable{dist?.reason?': '+dist.reason:''}.</p>;
 const values=dist.observations.map(o=>o.value);const lo=Math.min(...values,current??Infinity);const hi=Math.max(...values,current??-Infinity);
 const bins=Math.min(24,Math.max(6,Math.ceil(Math.sqrt(values.length))));const width=(hi-lo)/bins||1;
 const data=Array.from({length:bins},(_,i)=>({from:lo+i*width,to:lo+(i+1)*width,count:0,current:false}));
 for(const v of values)data[Math.min(bins-1,Math.floor((v-lo)/width))].count++;
 if(current!=null)data[Math.min(bins-1,Math.floor((current-lo)/width))].current=true;
 const rows=data.map(d=>({...d,label:`${d.from.toFixed(2)}–${d.to.toFixed(2)}`}));
 return <div><h3>{windowKey} historical EOD distribution · n={values.length}</h3><p className="muted">Bars count validated EOD observations per % of spot band; the highlighted band contains the current value{dist.reconciled===false?' (sample failed reconciliation: rank withheld)':''}.</p>
  <div className="chart" role="img" aria-label={`Histogram of ${values.length} historical observations with the current value highlighted`}><ResponsiveContainer width="100%" height="100%"><BarChart data={rows} margin={{left:0,right:16,top:16,bottom:8}}><CartesianGrid strokeDasharray="3 5" vertical={false}/><XAxis dataKey="label" interval="preserveStartEnd" tick={{fontSize:11}}/><YAxis allowDecimals={false} width={40}/><Tooltip formatter={v=>[`${v} sessions`,'Observations']} labelFormatter={l=>`${l}% of spot`}/><Bar dataKey="count" isAnimationActive={false}>{rows.map((r,i)=><Cell key={i} fill={r.current?'#e3b552':'#39bdaa'}/>)}</Bar></BarChart></ResponsiveContainer></div></div>
}

function IntradayPanel({index,expiry,selectedStrike}:{index:string;expiry:Expiry;selectedStrike?:number|null}){
 const q=useQuery({queryKey:['intraday',index,expiry.expiry],queryFn:()=>get<Intraday>(`premiums/intraday?index=${index}&expiry=${expiry.expiry}`),refetchInterval:20000});
 const isCustomStrike=selectedStrike!=null&&selectedStrike!==expiry.anchor?.strike;
 const strikeQ=useQuery({queryKey:['strike_intraday',index,expiry.expiry,selectedStrike],queryFn:()=>get<{rows:Row[]}>(`premiums/strike_intraday?index=${index}&expiry=${expiry.expiry}&strike=${selectedStrike}`),enabled:isCustomStrike,refetchInterval:20000});
 const rolling=q.data?.series.find(s=>s.basis==='ROLLING_ATM');const fixed=q.data?.series.find(s=>s.basis==='FIXED_STRIKE');
 const customRows=isCustomStrike?strikeQ.data?.rows:null;
 const byMinute=new Map<string,{minute:string;rolling:number|null;fixed:number|null;fixedPoints:number|null;strike:number|null}>();
 for(const r of rolling?.rows||[])byMinute.set(r.minute,{minute:r.minute,rolling:r.status==='VALID'?r.straddle_pct_spot:null,fixed:null,fixedPoints:null,strike:r.strike});
 if(customRows){for(const r of customRows){const e=byMinute.get(r.minute)||{minute:r.minute,rolling:null,fixed:null,fixedPoints:null,strike:null};e.fixed=r.status==='VALID'?r.straddle_pct_spot:null;e.fixedPoints=r.status==='VALID'?r.straddle_points:null;byMinute.set(r.minute,e)}}
 else{for(const r of fixed?.rows||[]){const e=byMinute.get(r.minute)||{minute:r.minute,rolling:null,fixed:null,fixedPoints:null,strike:null};e.fixed=r.status==='VALID'?r.straddle_pct_spot:null;e.fixedPoints=r.status==='VALID'?r.straddle_points:null;byMinute.set(r.minute,e)}}
 const chart=[...byMinute.values()].sort((a,b)=>a.minute.localeCompare(b.minute)).map(r=>({...r,time:ist(r.minute,false).replace(' IST','')}));
 const m=expiry.intraday;
 return <section className="panel"><div className="section-heading"><div><p className="eyebrow">INTRADAY · ONE-MINUTE OBSERVATIONS</p><h2>Premium expansion &amp; contraction</h2></div><Badge>{q.data?.status||'LOADING'}</Badge></div>
  {q.isError&&<p role="alert">{q.error.message}</p>}
  {chart.length?<div className="chart" role="img" aria-label="Rolling ATM and fixed-strike straddle as percent of spot by minute; gaps are missing or invalid minutes"><ResponsiveContainer width="100%" height="100%"><LineChart data={chart} margin={{left:0,right:24,top:16,bottom:8}}><CartesianGrid strokeDasharray="3 5" vertical={false}/><XAxis dataKey="time" minTickGap={24}/><YAxis domain={['auto','auto']} tickFormatter={v=>`${Number(v).toFixed(3)}%`} width={70}/><Tooltip formatter={(v,n)=>[v==null?'—':`${Number(v).toFixed(4)}%`,n]}/><Legend/><Line isAnimationActive={false} name="Rolling ATM straddle % of spot" dataKey="rolling" stroke="#39bdaa" strokeWidth={2} dot={false} connectNulls={false}/><Line isAnimationActive={false} name={isCustomStrike?`Strike ${num(selectedStrike!,0)} straddle % of spot`:'Fixed-strike straddle % of spot'} dataKey="fixed" stroke="#8d9eeb" strokeWidth={2} strokeDasharray="5 4" dot={false} connectNulls={false}/></LineChart></ResponsiveContainer></div>:<p className="muted">No minute observations yet for this expiry today. Observations start once quotes are live during market hours.</p>}
  <div className="table-scroll"><table><caption>Changes use valid minute observations only (gaps are never filled). Lookbacks need an observation within 2 minutes of the target time.</caption><thead><tr><th>Series</th><th>Since first</th>{[5,15,30,60].map(x=><th key={x}>{x} min</th>)}<th>High</th><th>Coverage</th><th>ATM changes</th></tr></thead>
   <tbody>{([['Rolling ATM',m.rolling,'straddle_pct_spot','pp'],['Fixed strike',m.fixed,'straddle_points',' pts']] as const).map(([name,s,f,unit])=><tr key={name}><th>{name}<br/><small>{unit==='pp'?'straddle % of spot':'straddle points'}{s.direction?' · '+words(s.direction):''}</small></th>
    <td>{fmtChange(s.since_first?.[f],unit)}</td>{[5,15,30,60].map(x=>{const l=s.lookbacks?.find(l=>l.minutes===x);return <td key={x}>{l?.status==='OK'?fmtChange(l.changes[f],unit):'—'}</td>})}
    <td>{s.high?<>{unit==='pp'?pct(s.high.value,3):num(s.high.value)}<br/><small>low {unit==='pp'?pct(s.low!.value,3):num(s.low!.value)}</small></>:'—'}</td><td>{s.coverage.valid}/{s.coverage.rows} valid{s.coverage.missing_minutes?<><br/><small>{s.coverage.missing_minutes} min missing</small></>:null}</td><td>{s.basis==='ROLLING_ATM'?(s.strike_changes?.length??0):'n/a (fixed)'}</td></tr>)}</tbody></table></div>
  {!!m.rolling.strike_changes?.length&&<p className="muted">ATM strike changes: {m.rolling.strike_changes.slice(-6).map(c=>`${ist(c.minute,false)} ${num(c.from_strike,0)}→${num(c.to_strike,0)}`).join(' · ')}</p>}
  <p className="muted">Rolling ATM follows the at-the-money strike, so compare it in % of spot. Fixed strike keeps the same contracts all session, so its points change also reflects spot movement and time decay.</p></section>
}

function fmtChange(c:Change|undefined,unit:string){
 if(!c)return '—';
 return <><Signed value={c.change} d={unit==='pp'?3:2} unit={unit}/>{c.change_pct!=null&&<><br/><small>{signed(c.change_pct,1,'%')}</small></>}</>;
}
