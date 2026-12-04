import React from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { act, get, num, rs, rs2, tone, explain, useDesk } from './api';

type Holding = {
  tradingsymbol: string; exchange: string; isin: string; quantity: number; t1_quantity: number;
  average_price: number; last_price: number; close_price: number; invested_value: number;
  current_value: number; pnl: number; pnl_pct: number; day_change: number; day_change_pct: number;
  product: string; collateral_quantity: number; collateral_type: string | null;
};
type Holdings = {
  status: string; holdings: Holding[]; count: number; total_invested: number; total_current: number;
  total_pnl: number; total_pnl_pct: number; total_day_change: number; as_of: string;
};
type CashFunds = {
  status: string; net: number; cash: number; live_balance: number; collateral: number;
  opening_balance: number; used_debits: number; used_exposure: number; used_span: number;
  used_holding_sales: number; used_turnover: number; as_of: string;
};
type Order = {
  order_id: string; tradingsymbol: string; exchange: string; side: string; order_type: string;
  product: string; quantity: number; filled_quantity: number; pending_quantity: number;
  price: number; trigger_price: number; average_price: number; status: string;
  status_message: string | null; placed_at: string; tag: string;
};
type Position = {
  tradingsymbol: string; exchange: string; product: string; quantity: number;
  buy_quantity: number; sell_quantity: number; average_price: number; last_price: number;
  pnl: number; m2m: number; buy_value: number; sell_value: number; bucket: string;
};

type Tab = 'holdings' | 'orders' | 'positions';
type SortKey = 'tradingsymbol' | 'current_value' | 'pnl' | 'pnl_pct' | 'day_change_pct' | 'quantity';

function useCashHoldings() {
  return useQuery({ queryKey: ['cash-holdings'], queryFn: () => get<Holdings>('cash/holdings'), refetchInterval: 15000 });
}
function useCashFunds() {
  return useQuery({ queryKey: ['cash-funds'], queryFn: () => get<CashFunds>('cash/funds'), refetchInterval: 30000 });
}
function useCashOrders() {
  return useQuery({ queryKey: ['cash-orders'], queryFn: () => get<{ status: string; orders: Order[] }>('cash/orders'), refetchInterval: 10000 });
}
function useCashPositions() {
  return useQuery({ queryKey: ['cash-positions'], queryFn: () => get<{ status: string; positions: Position[] }>('cash/positions'), refetchInterval: 10000 });
}

function FundsBar({ funds }: { funds: CashFunds | undefined }) {
  if (!funds) return null;
  return <div className="panel strip" style={{ display: 'flex', gap: 24, padding: '10px 16px', flexWrap: 'wrap' }}>
    <div className="kv"><span className="lbl">Available</span><span className="num">{rs(funds.net)}</span></div>
    <div className="kv"><span className="lbl">Cash</span><span className="num">{rs(funds.cash)}</span></div>
    <div className="kv"><span className="lbl">Opening Balance</span><span className="num">{rs(funds.opening_balance)}</span></div>
    <div className="kv"><span className="lbl">Collateral</span><span className="num">{rs(funds.collateral)}</span></div>
    <div className="kv"><span className="lbl">Used (Debits)</span><span className="num">{rs(funds.used_debits)}</span></div>
    <div className="kv"><span className="lbl">Holding Sales</span><span className="num">{rs(funds.used_holding_sales)}</span></div>
  </div>;
}

function HoldingsSummary({ data }: { data: Holdings }) {
  return <div className="panel strip" style={{ display: 'flex', gap: 24, padding: '10px 16px', flexWrap: 'wrap' }}>
    <div className="kv"><span className="lbl">Invested</span><span className="num">{rs(data.total_invested)}</span></div>
    <div className="kv"><span className="lbl">Current</span><span className="num">{rs(data.total_current)}</span></div>
    <div className="kv"><span className="lbl">Total P&L</span><span className={'num ' + tone(data.total_pnl)}>{rs(data.total_pnl, true)} ({num(data.total_pnl_pct, 2)}%)</span></div>
    <div className="kv"><span className="lbl">Day Change</span><span className={'num ' + tone(data.total_day_change)}>{rs(data.total_day_change, true)}</span></div>
    <div className="kv"><span className="lbl">Stocks</span><span className="num">{data.count}</span></div>
  </div>;
}

function HoldingsTable({ holdings, sort, setSort }: { holdings: Holding[]; sort: { key: SortKey; asc: boolean }; setSort: (s: { key: SortKey; asc: boolean }) => void }) {
  const sorted = [...holdings].sort((a, b) => {
    const av = a[sort.key] as number | string, bv = b[sort.key] as number | string;
    const cmp = typeof av === 'string' ? (av as string).localeCompare(bv as string) : (av as number) - (bv as number);
    return sort.asc ? cmp : -cmp;
  });
  const toggle = (k: SortKey) => setSort({ key: k, asc: sort.key === k ? !sort.asc : k === 'tradingsymbol' });
  const arrow = (k: SortKey) => sort.key === k ? (sort.asc ? ' ▲' : ' ▼') : '';
  return <div className="tbl-wrap"><table className="tbl">
    <thead><tr>
      <th style={{ cursor: 'pointer' }} onClick={() => toggle('tradingsymbol')}>Stock{arrow('tradingsymbol')}</th>
      <th className="r" style={{ cursor: 'pointer' }} onClick={() => toggle('quantity')}>Qty{arrow('quantity')}</th>
      <th className="r">Avg Cost</th>
      <th className="r">LTP</th>
      <th className="r" style={{ cursor: 'pointer' }} onClick={() => toggle('current_value')}>Current{arrow('current_value')}</th>
      <th className="r" style={{ cursor: 'pointer' }} onClick={() => toggle('pnl')}>P&L{arrow('pnl')}</th>
      <th className="r" style={{ cursor: 'pointer' }} onClick={() => toggle('pnl_pct')}>P&L %{arrow('pnl_pct')}</th>
      <th className="r" style={{ cursor: 'pointer' }} onClick={() => toggle('day_change_pct')}>Day %{arrow('day_change_pct')}</th>
    </tr></thead>
    <tbody>{sorted.map(h => <tr key={h.tradingsymbol + h.exchange}>
      <td><strong>{h.tradingsymbol}</strong><span className="muted" style={{ marginLeft: 6, fontSize: 11 }}>{h.exchange}</span>
        {h.t1_quantity > 0 && <span className="muted" style={{ marginLeft: 6, fontSize: 11 }}>T1: {h.t1_quantity}</span>}
        {h.collateral_quantity > 0 && <span className="muted" style={{ marginLeft: 6, fontSize: 11 }}>Pledge: {h.collateral_quantity}</span>}
      </td>
      <td className="r">{h.quantity}</td>
      <td className="r">{rs2(h.average_price)}</td>
      <td className="r">{rs2(h.last_price)}</td>
      <td className="r">{rs(h.current_value)}</td>
      <td className={'r ' + tone(h.pnl)}>{rs(h.pnl, true)}</td>
      <td className={'r ' + tone(h.pnl_pct)}>{num(h.pnl_pct, 2)}%</td>
      <td className={'r ' + tone(h.day_change_pct)}>{num(h.day_change_pct, 2)}%</td>
    </tr>)}</tbody>
  </table></div>;
}

function OrdersTable({ orders, onCancel }: { orders: Order[]; onCancel: (id: string) => void }) {
  const open = orders.filter(o => ['OPEN', 'PENDING', 'TRIGGER PENDING', 'VALIDATION PENDING', 'PUT ORDER REQ RECEIVED', 'MODIFY VALIDATION PENDING', 'MODIFY PENDING', 'OPEN PENDING'].includes(o.status));
  const completed = orders.filter(o => !['OPEN', 'PENDING', 'TRIGGER PENDING', 'VALIDATION PENDING', 'PUT ORDER REQ RECEIVED', 'MODIFY VALIDATION PENDING', 'MODIFY PENDING', 'OPEN PENDING'].includes(o.status));
  const renderRows = (list: Order[], showCancel: boolean) => list.map(o => <tr key={o.order_id}>
    <td><strong>{o.tradingsymbol}</strong><span className="muted" style={{ marginLeft: 6, fontSize: 11 }}>{o.exchange}</span></td>
    <td><span className={o.side === 'BUY' ? 'up' : 'dn'}>{o.side}</span></td>
    <td className="r">{o.quantity}</td>
    <td>{o.order_type}</td>
    <td>{o.product}</td>
    <td className="r">{o.price > 0 ? rs2(o.price) : '—'}</td>
    <td className="r">{o.filled_quantity > 0 ? `${o.filled_quantity} @ ${rs2(o.average_price)}` : '—'}</td>
    <td><span className={o.status === 'COMPLETE' ? 'up' : o.status === 'REJECTED' || o.status === 'CANCELLED' ? 'dn' : ''}>{o.status}</span>
      {o.status_message && <span className="muted" style={{ marginLeft: 6, fontSize: 11 }}>{o.status_message}</span>}
    </td>
    <td className="r" style={{ fontSize: 12 }}>{o.placed_at ? new Date(o.placed_at).toLocaleTimeString('en-IN', { timeZone: 'Asia/Kolkata', hour12: false }) : '—'}</td>
    {showCancel && <td>{showCancel && <button className="btn sm" onClick={() => onCancel(o.order_id)}>Cancel</button>}</td>}
  </tr>);
  return <div className="tbl-wrap"><table className="tbl">
    <thead><tr><th>Stock</th><th>Side</th><th className="r">Qty</th><th>Type</th><th>Product</th><th className="r">Price</th><th className="r">Filled</th><th>Status</th><th className="r">Time</th>{open.length > 0 && <th></th>}</tr></thead>
    <tbody>
      {open.length > 0 && <><tr><td colSpan={10} style={{ fontWeight: 600, fontSize: 12, padding: '8px 12px', background: 'var(--bg-raised)' }}>Open ({open.length})</td></tr>{renderRows(open, true)}</>}
      {completed.length > 0 && <><tr><td colSpan={10} style={{ fontWeight: 600, fontSize: 12, padding: '8px 12px', background: 'var(--bg-raised)' }}>Completed ({completed.length})</td></tr>{renderRows(completed, false)}</>}
      {orders.length === 0 && <tr><td colSpan={10} className="muted" style={{ padding: 20, textAlign: 'center' }}>No equity orders today</td></tr>}
    </tbody>
  </table></div>;
}

function PositionsTable({ positions }: { positions: Position[] }) {
  const day = positions.filter(p => p.bucket === 'day');
  const net = positions.filter(p => p.bucket === 'net');
  const render = (list: Position[]) => list.map((p, i) => <tr key={p.tradingsymbol + p.product + p.bucket + i}>
    <td><strong>{p.tradingsymbol}</strong><span className="muted" style={{ marginLeft: 6, fontSize: 11 }}>{p.exchange}</span></td>
    <td>{p.product}</td>
    <td className="r">{p.quantity}</td>
    <td className="r">{p.buy_quantity}</td>
    <td className="r">{p.sell_quantity}</td>
    <td className="r">{rs2(p.average_price)}</td>
    <td className="r">{rs2(p.last_price)}</td>
    <td className={'r ' + tone(p.pnl)}>{rs(p.pnl, true)}</td>
    <td className={'r ' + tone(p.m2m)}>{rs(p.m2m, true)}</td>
  </tr>);
  return <div className="tbl-wrap"><table className="tbl">
    <thead><tr><th>Stock</th><th>Product</th><th className="r">Net Qty</th><th className="r">Buy Qty</th><th className="r">Sell Qty</th><th className="r">Avg Price</th><th className="r">LTP</th><th className="r">P&L</th><th className="r">M2M</th></tr></thead>
    <tbody>
      {day.length > 0 && <><tr><td colSpan={9} style={{ fontWeight: 600, fontSize: 12, padding: '8px 12px', background: 'var(--bg-raised)' }}>Day</td></tr>{render(day)}</>}
      {net.length > 0 && <><tr><td colSpan={9} style={{ fontWeight: 600, fontSize: 12, padding: '8px 12px', background: 'var(--bg-raised)' }}>Net</td></tr>{render(net)}</>}
      {positions.length === 0 && <tr><td colSpan={9} className="muted" style={{ padding: 20, textAlign: 'center' }}>No equity positions today</td></tr>}
    </tbody>
  </table></div>;
}

type Instrument = { tradingsymbol: string; name: string; exchange: string; lot_size: number; tick_size: number };

function SymbolSearch({ value, onChange, exchange }: { value: string; onChange: (sym: string, exch?: string) => void; exchange: string }) {
  const [query, setQuery] = React.useState(value);
  const [results, setResults] = React.useState<Instrument[]>([]);
  const [open, setOpen] = React.useState(false);
  const [loading, setLoading] = React.useState(false);
  const ref = React.useRef<HTMLDivElement>(null);
  const timer = React.useRef<ReturnType<typeof setTimeout>>(undefined);

  React.useEffect(() => { setQuery(value); }, [value]);

  React.useEffect(() => {
    function handleClick(e: MouseEvent) { if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false); }
    document.addEventListener('mousedown', handleClick);
    return () => document.removeEventListener('mousedown', handleClick);
  }, []);

  function search(q: string) {
    setQuery(q);
    onChange(q);
    if (q.trim().length < 1) { setResults([]); setOpen(false); return; }
    clearTimeout(timer.current);
    timer.current = setTimeout(async () => {
      setLoading(true);
      try {
        const r = await get<{ results: Instrument[] }>(`cash/instruments?q=${encodeURIComponent(q.trim())}&limit=12`);
        setResults(r.results);
        setOpen(r.results.length > 0);
      } catch { setResults([]); }
      finally { setLoading(false); }
    }, 200);
  }

  function pick(inst: Instrument) {
    setQuery(inst.tradingsymbol);
    onChange(inst.tradingsymbol, inst.exchange);
    setOpen(false);
  }

  return <div ref={ref} style={{ flex: 1, position: 'relative' }}>
    <label className="lbl">Symbol
      <input value={query} onChange={e => search(e.target.value)} onFocus={() => { if (results.length) setOpen(true); }}
        placeholder="Type to search\u2026" autoComplete="off" required />
    </label>
    {open && <div style={{ position: 'absolute', top: '100%', left: 0, right: 0, zIndex: 100, background: 'var(--bg-panel)', border: '1px solid var(--border)', borderRadius: 6, maxHeight: 260, overflowY: 'auto', boxShadow: '0 4px 16px rgba(0,0,0,.3)' }}>
      {results.map(r => <div key={r.tradingsymbol} onClick={() => pick(r)} style={{ padding: '6px 12px', cursor: 'pointer', display: 'flex', justifyContent: 'space-between', alignItems: 'center', borderBottom: '1px solid var(--border)' }}
        onMouseEnter={e => (e.currentTarget.style.background = 'var(--bg-raised)')} onMouseLeave={e => (e.currentTarget.style.background = 'transparent')}>
        <span><strong>{r.tradingsymbol}</strong>{r.name && r.name !== r.tradingsymbol && <span className="muted" style={{ marginLeft: 8, fontSize: 12 }}>{r.name}</span>}</span>
        <span className="muted" style={{ fontSize: 11 }}>{r.exchange}</span>
      </div>)}
      {loading && <div className="muted" style={{ padding: '6px 12px', fontSize: 12 }}>Searching\u2026</div>}
    </div>}
  </div>;
}

function OrderForm({ onDone }: { onDone: () => void }) {
  const [symbol, setSymbol] = React.useState('');
  const [side, setSide] = React.useState<'BUY' | 'SELL'>('BUY');
  const [qty, setQty] = React.useState('1');
  const [orderType, setOrderType] = React.useState<'LIMIT' | 'MARKET' | 'SL' | 'SL-M'>('LIMIT');
  const [product, setProduct] = React.useState<'CNC' | 'MIS'>('CNC');
  const [price, setPrice] = React.useState('');
  const [triggerPrice, setTriggerPrice] = React.useState('');
  const [exchange, setExchange] = React.useState<'NSE' | 'BSE'>('NSE');
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState('');
  const [success, setSuccess] = React.useState('');

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true); setError(''); setSuccess('');
    try {
      const body: any = { tradingsymbol: symbol.toUpperCase().trim(), side, quantity: Number(qty), order_type: orderType, product, exchange };
      if (orderType === 'LIMIT' || orderType === 'SL') body.price = Number(price);
      if (orderType === 'SL' || orderType === 'SL-M') body.trigger_price = Number(triggerPrice);
      const res = await act<{ order_id: string }>('cash/order', 'POST', body);
      setSuccess(`Order placed: ${res.order_id}`);
      onDone();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return <form className="panel pad" onSubmit={submit} style={{ display: 'flex', flexDirection: 'column', gap: 10, maxWidth: 420 }}>
    <h3 style={{ margin: 0 }}>Place Equity Order</h3>
    <div style={{ display: 'flex', gap: 8 }}>
      <SymbolSearch value={symbol} onChange={(sym, exch) => { setSymbol(sym); if (exch) setExchange(exch as 'NSE' | 'BSE'); }} exchange={exchange} />
      <label className="lbl" style={{ width: 80 }}>Exchange
        <select value={exchange} onChange={e => setExchange(e.target.value as 'NSE' | 'BSE')}><option>NSE</option><option>BSE</option></select>
      </label>
    </div>
    <div style={{ display: 'flex', gap: 8 }}>
      <div className="seg" role="group" style={{ flex: 1 }}>
        <button type="button" className={side === 'BUY' ? 'on' : ''} onClick={() => setSide('BUY')}>BUY</button>
        <button type="button" className={side === 'SELL' ? 'on' : ''} onClick={() => setSide('SELL')}>SELL</button>
      </div>
      <label className="lbl" style={{ width: 80 }}>Qty<input type="number" min={1} value={qty} onChange={e => setQty(e.target.value)} required /></label>
    </div>
    <div style={{ display: 'flex', gap: 8 }}>
      <label className="lbl" style={{ flex: 1 }}>Product
        <select value={product} onChange={e => setProduct(e.target.value as 'CNC' | 'MIS')}><option value="CNC">CNC (Delivery)</option><option value="MIS">MIS (Intraday)</option></select>
      </label>
      <label className="lbl" style={{ flex: 1 }}>Order Type
        <select value={orderType} onChange={e => setOrderType(e.target.value as any)}><option value="LIMIT">Limit</option><option value="MARKET">Market</option><option value="SL">SL</option><option value="SL-M">SL-M</option></select>
      </label>
    </div>
    {(orderType === 'LIMIT' || orderType === 'SL') && <label className="lbl">Price<input type="number" step="0.05" value={price} onChange={e => setPrice(e.target.value)} required /></label>}
    {(orderType === 'SL' || orderType === 'SL-M') && <label className="lbl">Trigger Price<input type="number" step="0.05" value={triggerPrice} onChange={e => setTriggerPrice(e.target.value)} required /></label>}
    {error && <div className="alert flat">{error}</div>}
    {success && <div className="alert flat" style={{ color: 'var(--up)' }}>{success}</div>}
    <button type="submit" className={'btn' + (side === 'BUY' ? '' : ' real')} disabled={busy || !symbol.trim()}>{busy ? 'Placing…' : `${side} ${symbol.toUpperCase() || 'Stock'}`}</button>
  </form>;
}

export function CashPage() {
  const desk = useDesk().data;
  const authenticated = desk?.kite.authenticated;
  const [tab, setTab] = React.useState<Tab>('holdings');
  const [sort, setSort] = React.useState<{ key: SortKey; asc: boolean }>({ key: 'current_value', asc: false });
  const [showOrder, setShowOrder] = React.useState(false);
  const client = useQueryClient();

  const holdings = useCashHoldings();
  const funds = useCashFunds();
  const orders = useCashOrders();
  const positions = useCashPositions();

  async function cancelOrder(id: string) {
    try {
      await act('cash/order/' + id, 'DELETE');
      client.invalidateQueries({ queryKey: ['cash-orders'] });
    } catch (err) {
      alert((err as Error).message);
    }
  }

  function refresh() {
    client.invalidateQueries({ queryKey: ['cash-holdings'] });
    client.invalidateQueries({ queryKey: ['cash-funds'] });
    client.invalidateQueries({ queryKey: ['cash-orders'] });
    client.invalidateQueries({ queryKey: ['cash-positions'] });
  }

  if (!authenticated) {
    return <div className="page2"><div className="panel pad">
      <h2>Cash Portfolio</h2>
      <p className="muted">Log in with Kite to view your equity portfolio and trade in the cash segment.</p>
    </div></div>;
  }

  return <div className="page2 cash">
    <div style={{ display: 'flex', gap: 12, alignItems: 'center', marginBottom: 12 }}>
      <h2 style={{ margin: 0, flex: 1 }}>Cash Segment</h2>
      <div className="seg" role="group">
        <button className={tab === 'holdings' ? 'on' : ''} onClick={() => setTab('holdings')}>Holdings{holdings.data ? ` (${holdings.data.count})` : ''}</button>
        <button className={tab === 'orders' ? 'on' : ''} onClick={() => setTab('orders')}>Orders{orders.data ? ` (${orders.data.orders.length})` : ''}</button>
        <button className={tab === 'positions' ? 'on' : ''} onClick={() => setTab('positions')}>Positions</button>
      </div>
      <button className="btn sm" onClick={() => setShowOrder(o => !o)}>{showOrder ? 'Close' : 'New Order'}</button>
      <button className="btn sm" onClick={refresh}>Refresh</button>
    </div>

    <FundsBar funds={funds.data} />

    {showOrder && <OrderForm onDone={() => { client.invalidateQueries({ queryKey: ['cash-orders'] }); }} />}

    {tab === 'holdings' && <>
      {holdings.isPending && <div className="panel pad muted">Loading holdings…</div>}
      {holdings.isError && <div className="panel pad"><div className="alert flat">{holdings.error.message}</div><button className="btn sm" onClick={() => holdings.refetch()}>Retry</button></div>}
      {holdings.data && <>
        <HoldingsSummary data={holdings.data} />
        <HoldingsTable holdings={holdings.data.holdings} sort={sort} setSort={setSort} />
      </>}
    </>}

    {tab === 'orders' && <>
      {orders.isPending && <div className="panel pad muted">Loading orders…</div>}
      {orders.isError && <div className="panel pad"><div className="alert flat">{orders.error.message}</div></div>}
      {orders.data && <OrdersTable orders={orders.data.orders} onCancel={cancelOrder} />}
    </>}

    {tab === 'positions' && <>
      {positions.isPending && <div className="panel pad muted">Loading positions…</div>}
      {positions.isError && <div className="panel pad"><div className="alert flat">{positions.error.message}</div></div>}
      {positions.data && <PositionsTable positions={positions.data.positions} />}
    </>}
  </div>;
}
