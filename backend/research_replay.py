"""Offline scenario comparison using ExecutionService, never the cockpit replay loop.

Run: python -m backend.research_replay --output output/strategy-comparison
No production DB, environment credentials, server, or broker connection is used.
"""
import argparse
import csv
import hashlib
import json
import math
import os
import socket
import threading
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import sqlalchemy as sa

from backend import execution_service as execution_module
from backend.db import metadata
from backend.execution_service import ExecutionService
from backend.execution_storage import marks
from backend.indicator_service import IndicatorService
from backend.live_broker import LiveBroker
from backend.market_calendar import Calendar, IST
from backend.straddle_engine import PATTERNS
from backend.synth.pbs_replay import FEEDS_DIR, load_feed

STRATEGIES = ['PLAIN_STRADDLE', 'PROGRESSIVE_BOUNDARY_STRADDLE', 'DYNAMIC_LEG_CUTTING', 'IRON_CONDOR']
ROOT = Path(__file__).resolve().parents[1]


def normal_call(forward, strike, sd):
    x = (forward - strike) / sd
    return (forward - strike) * .5 * (1 + math.erf(x / math.sqrt(2))) + sd * math.exp(-x*x/2) / math.sqrt(2*math.pi)


def surface(row):
    """Fit one normal-price surface to BOTH existing anchor options, without future data.

    Forward is inferred from CE-PE parity, not assumed equal to cash spot. These
    generated feeds do not necessarily obey cash/option parity. This discrepancy
    is explicitly reported; the surface preserves the input option observations.
    """
    assert row['call_strike'] == row['put_strike']
    k = row['call_strike']
    f = k + row['call_ltp'] - row['put_ltp']
    lo, hi = .0001, max(100., 10 * (row['call_ltp'] + row['put_ltp']))
    for _ in range(36):
        mid = (lo + hi) / 2
        if normal_call(f, k, mid) > row['call_ltp']:
            hi = mid
        else:
            lo = mid
    return f, (lo + hi) / 2


class OfflineBroker(LiveBroker):
    def paper_affordability(self, orders, available):
        # Historical exchange margins are absent: exclude capital constraints,
        # never present this placeholder as measured margin or return on margin.
        return dict(status='OK', margin=dict(status='OK', required_rupees=0), available_rupees=available)

    def place(self, *args, **kwargs):
        raise RuntimeError('Offline replay cannot place broker orders')


class OfflineAdapter:
    def historical(self, *args, **kwargs):
        raise RuntimeError('No historical API in offline replay')


class ReplayMarket:
    def __init__(self, entry, manifest, spread):
        self.now = entry['timestamp'].replace(tzinfo=IST).astimezone(timezone.utc)
        self.lock = threading.RLock()
        self.calendar = Calendar()
        self.authenticated, self.stream_status = True, 'CONNECTED'
        self.extensions, self.futures = {}, {}
        self.adapter = OfflineAdapter()
        self.spots = {'BANKNIFTY': 1}
        self.expiry = manifest['expiry_date']
        self.spread = spread
        self.quotes, self.contracts, self.strikes = {}, {}, {}
        anchor = int(entry['call_strike'])
        for strike in range(anchor - 3000, anchor + 3001, 100):
            self.strikes[strike] = {}
            for kind in ('CE', 'PE'):
                token = len(self.contracts) + 100
                self.strikes[strike][kind] = token
                self.contracts[token] = dict(tradingsymbol=f'BN{self.expiry}{strike}{kind}', strike=strike,
                    instrument_type=kind, lot_size=entry['call_qty'], tick_size=.05, expiry=self.expiry, name='BANKNIFTY')
        self.info = dict(expiry=self.expiry, trading_dte=self.calendar.dte(self.now.astimezone(IST).date(), date.fromisoformat(self.expiry)),
                         roles=['NEAREST_AFTER_TODAY'], expiry_family='SYNTHETIC')
        self.update(entry)

    def clock(self):
        return self.now

    def quote_status(self, q):
        return 'LIVE' if q and q['received_at'] == self.now.isoformat() else 'STALE'

    def expiries(self, index):
        return [self.info] if index == 'BANKNIFTY' else []

    def vix(self):
        return dict(value=None, data_status='NOT_AVAILABLE')

    def update(self, row):
        self.now = row['timestamp'].replace(tzinfo=IST).astimezone(timezone.utc)
        ts = self.now.isoformat()
        self.quotes[1] = dict(ltp=row['spot'], received_at=ts)
        forward, sd = surface(row)
        self.forward_gap = forward - row['spot']
        for strike, pair in self.strikes.items():
            ce = normal_call(forward, strike, sd)
            pe = ce - forward + strike
            for kind, value in (('CE', ce), ('PE', pe)):
                if strike == row['call_strike']:
                    value = row['call_ltp'] if kind == 'CE' else row['put_ltp']
                value = round(max(.05, value), 2)
                self.quotes[pair[kind]] = dict(ltp=value, bid=round(max(.05, value-self.spread), 2),
                    ask=round(value+self.spread, 2), received_at=ts)


class ReplayPremium:
    def __init__(self, market):
        self.market, self.history = market, []

    def strike_map(self, index, expiry):
        return self.market.strikes if index == 'BANKNIFTY' and expiry == self.market.expiry else {}

    def tracked(self, index):
        return self.market.expiries(index)

    def rows(self, *args):
        return self.history

    def sample(self):
        m = self.market
        spot = m.quotes[1]['ltp']
        strike = min(m.strikes, key=lambda k: abs(k-spot))
        pair = m.strikes[strike]
        ce, pe = (m.quotes[pair[k]]['ltp'] for k in ('CE', 'PE'))
        self.history.append(dict(minute=m.now.isoformat(), status='VALID', basis='ROLLING_ATM', spot=spot,
                                 strike=strike, ce_ltp=ce, pe_ltp=pe, straddle_points=ce+pe, straddle_pct_spot=100*(ce+pe)/spot))


class ReplayContext:
    def __init__(self):
        self.lock, self.latest, self.path = threading.RLock(), {}, []

    def spot_path(self, *args):
        return self.path

    def live_window_oi(self, *args):
        return None


def validate_rows(rows, strict_cadence=True):
    assert rows, 'Empty feed'
    assert all(r['call_qty'] == r['put_qty'] == rows[0]['call_qty'] for r in rows), 'Unequal quantities'
    assert len({(r['call_strike'], r['put_strike']) for r in rows}) == 1, 'Changing anchors'
    if strict_cadence:
        assert all(b['timestamp'] > a['timestamp'] and (b['timestamp']-a['timestamp']).total_seconds() == 1 for a,b in zip(rows, rows[1:])), 'Feed cadence must be one second'
    else:
        assert all(b['timestamp'] > a['timestamp'] for a,b in zip(rows, rows[1:])), 'Feed timestamps must be monotonically increasing'
    assert all(math.isfinite(r[k]) and r[k] > 0 for r in rows for k in ('spot', 'call_ltp', 'put_ltp')), 'Invalid price'


def run_case(manifest, strategy, spread=.5, max_loss=5000, max_rows=None, feeds_dir=None):
    started = time.perf_counter()
    fdir = Path(feeds_dir) if feeds_dir else FEEDS_DIR
    rows = load_feed(fdir / manifest['filename'])
    strict = manifest.get('source_type', 'SYNTHETIC') == 'SYNTHETIC'
    validate_rows(rows, strict_cadence=strict)
    if max_rows:
        rows = rows[:max_rows]
    market = ReplayMarket(rows[0], manifest, spread)
    premium, context = ReplayPremium(market), ReplayContext()
    indicators = IndicatorService(market, context).attach()
    db = sa.create_engine('sqlite:///:memory:')
    metadata.create_all(db)
    ex = ExecutionService(market, premium, context, db, env={}, broker=OfflineBroker(market, {})).attach()
    # Only the execution module's cooldown clock is replaced. This runs in an
    # isolated worker, never in the app process; host/thread clocks stay real.
    original_time = execution_module.time
    execution_module.time = SimpleNamespace(monotonic=lambda: market.now.timestamp())
    cfg = dict(adjust_mode='AUTO' if strategy == 'DYNAMIC_LEG_CUTTING' else 'MANUAL', max_loss=max_loss,
               max_adjustments=3, cooldown_minutes=30, patterns=list(PATTERNS))
    path, errors, peak, trough, drawdown, gaps = [], [], 0., 0., 0., []
    try:
        # Preserve the original immediate-entry PBS case for historical comparisons.
        start = ex._execute if strategy == 'PROGRESSIVE_BOUNDARY_STRADDLE' else ex.execute
        run = start(strategy, 'BANKNIFTY', market.expiry, 1, cfg)
        rid = run['id']
        for i, row in enumerate(rows):
            # cycle has no decision work on odd seconds: retain identical 2s
            # fast and wall-minute schedules, at entry-aligned even seconds.
            if i % 2:
                continue
            market.update(row)
            gaps.append(abs(market.forward_gap))
            if row['timestamp'].second == 0:
                context.path.append((market.now, row['spot']))
                premium.sample()
                indicators.refresh('BANKNIFTY')
            ex.cycle()
            if ex.error_code:
                errors.append(dict(at=market.now.isoformat(), code=ex.error_code))
                raise RuntimeError(f'Execution cycle error: {ex.error_code}')
            run = ex.run(rid)
            v = ex.view(run)
            net = v['totals']['net_pnl_rupees']
            assert net is not None
            peak, trough = max(peak, net), min(trough, net)
            drawdown = max(drawdown, peak-net)
            if i % 30 == 0 or run['status'] == 'CLOSED':
                path.append(dict(time=market.now.astimezone(IST).strftime('%H:%M:%S'), second=i, spot=row['spot'], net=net,
                                 gross=v['totals']['pnl_rupees'], open_legs=v['totals']['open_legs'],
                                 pbs=run['config'].get('pbs_state')))
            if run['status'] == 'CLOSED':
                break
        forced = run['status'] != 'CLOSED'
        if forced:
            ex.close(rid, 'RESEARCH_END_OF_FEED')
            run = ex.run(rid)
        v = ex.view(run)
        evs = sorted(ex.events_for(rid, limit=100000), key=lambda e: e['at'])
        final = v['totals']['net_pnl_rupees']
        assert abs(final - (run['realized_pnl']-run['charges_rupees'])) < .02, 'P&L reconciliation'
        assert all(l['status'] == 'CLOSED' for l in run['legs'])
        assert not ex.open_tokens
        with db.connect() as con:
            decision_marks = [dict(r.record, minute=str(r.minute)) for r in con.execute(sa.select(marks).where(marks.c.run_id == rid).order_by(marks.c.minute))]
        return dict(feed=manifest['filename'].removesuffix('.csv'), dte_bucket=manifest['dte_bucket'], dte=market.info['trading_dte'],
            regime=manifest['regime'], strategy=strategy, net=final, gross=run['realized_pnl'], charges=run['charges_rupees'],
            worst=min(trough, final), peak=max(peak, final), drawdown=max(drawdown, peak-final),
            risk_units=round(final/max_loss, 4), exit_reason=next((e.get('source') for e in evs if e['kind']=='CLOSED'), None),
            end=run['closed_at'], elapsed_seconds=round(time.perf_counter()-started, 2), forced=forced, errors=errors,
            fills=2*len(run['legs']), cuts=sum(e['kind']=='LEG_CUT' for e in evs),
            reentries=sum(e['kind']=='LEG_REENTRY' for e in evs),
            pending_loss_requests=sum(bool(e.get('confirm_loss')) for e in evs),
            max_forward_cash_gap=round(max(gaps), 2), mean_forward_cash_gap=round(sum(gaps)/len(gaps), 2),
            run=run, events=evs, path=path, decisions=decision_marks)
    finally:
        execution_module.time = original_time
        db.dispose()


def offline_worker(args):
    # Fail closed if a future engine change attempts network access.
    def denied(*a, **k):
        raise RuntimeError('Network disabled in research replay worker')
    socket.socket.connect = denied
    socket.create_connection = denied
    return run_case(*args)


def save_json(path, payload):
    """Replace atomically; transient Windows sharing errors cannot truncate results."""
    path = Path(path).resolve()
    temp = path.with_suffix(path.suffix + '.tmp')
    body = json.dumps(payload, default=str)
    for attempt in range(5):
        try:
            temp.write_text(body, encoding='utf-8')
            os.replace(temp, path)
            return
        except OSError:
            if attempt == 4:
                raise
            time.sleep(.5 * (attempt+1))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', default='output/strategy-comparison')
    parser.add_argument('--workers', type=int, default=4)
    parser.add_argument('--feeds', type=int, default=20)
    parser.add_argument('--strategies', nargs='+', choices=STRATEGIES, default=STRATEGIES)
    parser.add_argument('--max-rows', type=int)
    parser.add_argument('--spread', type=float, default=.5)
    parser.add_argument('--resume', action='store_true')
    parser.add_argument('--feeds-dir', type=str, help='Override feed directory (default: synth/feeds)')
    args = parser.parse_args()
    dest = Path(args.output).resolve()
    dest.mkdir(parents=True, exist_ok=True)
    fdir = Path(args.feeds_dir) if args.feeds_dir else FEEDS_DIR
    manifest = json.loads((fdir/'manifest.json').read_text())[:args.feeds]
    tasks = [(m, s, args.spread, 5000, args.max_rows, str(fdir)) for m in manifest for s in args.strategies]
    results, failures = [], []
    case_dir = dest/'cases'
    case_dir.mkdir(exist_ok=True)
    if args.resume:
        # Legacy checkpoint was produced with the default full-session settings.
        if (dest/'checkpoint.json').exists():
            if args.spread != .5 or args.max_rows:
                raise ValueError('Legacy resume requires the original default settings')
            results = json.loads((dest/'checkpoint.json').read_text(encoding='utf-8'))['results']
        by_key = {(r['feed'], r['strategy']): r for r in results}
        for p in case_dir.glob('*.json'):
            r = json.loads(p.read_text(encoding='utf-8'))
            by_key[(r['feed'], r['strategy'])] = r
        wanted = {(m['filename'].removesuffix('.csv'), s) for m,s,*_ in tasks}
        results = [r for k,r in by_key.items() if k in wanted]
        assert not any(r['forced'] for r in results), 'Cannot resume truncated cases'
        for r in results:
            save_json(case_dir/(r['feed']+'__'+r['strategy']+'.json'), r)
    completed = {(r['feed'], r['strategy']) for r in results}
    remaining = [t for t in tasks if (t[0]['filename'].removesuffix('.csv'), t[1]) not in completed]
    print(f'Resuming {len(results)} complete; running {len(remaining)} remaining.', flush=True)
    started = time.perf_counter()
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        pending = {pool.submit(offline_worker, t): t for t in remaining}
        for future in as_completed(pending):
            task = pending[future]
            try:
                result = future.result()
                save_json(case_dir/(result['feed']+'__'+result['strategy']+'.json'), result)
                results.append(result)
                print(f"{len(results)+len(failures)}/{len(tasks)} {result['feed']} {result['strategy']}: {result['net']:.2f} ({result['exit_reason']}) {result['elapsed_seconds']}s", flush=True)
            except Exception as exc:
                import traceback
                failure = dict(feed=task[0]['filename'], strategy=task[1], error=str(exc), traceback=traceback.format_exc())
                failures.append(failure)
                print(json.dumps(failure), flush=True)
            save_json(dest/'progress.json', dict(completed=len(results), expected=len(tasks), failures=failures))
    results.sort(key=lambda r: (r['feed'], STRATEGIES.index(r['strategy'])))
    sources = ['backend/execution_service.py', 'backend/exit_supervisor.py', 'backend/exit_engine.py', 'backend/pbs_engine.py',
               'backend/strategy_engine.py', 'backend/straddle_engine.py', 'backend/indicator_service.py', 'backend/charges.py', 'backend/research_replay.py']
    provenance = {p: hashlib.sha256((ROOT/p).read_bytes()).hexdigest() for p in sources}
    provenance.update({m['filename']: hashlib.sha256((fdir/m['filename']).read_bytes()).hexdigest() for m in manifest})
    payload = dict(results=results, failures=failures, expected=len(tasks), runtime_seconds=round(time.perf_counter()-started, 2),
                   total_worker_seconds=round(sum(r['elapsed_seconds'] for r in results), 2), resumed=len(completed),
                   config=dict(spread=args.spread, max_loss=5000, lots=1, lot_size=25, max_rows=args.max_rows), provenance=provenance)
    save_json(dest/'results.json', payload)
    columns = ['feed','dte_bucket','dte','regime','strategy','net','gross','charges','worst','peak','drawdown','risk_units','exit_reason','fills','cuts','reentries','pending_loss_requests','forced']
    with (dest/'summary.csv').open('w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=columns, extrasaction='ignore'); writer.writeheader(); writer.writerows(results)
    from backend.research_report import render_report
    render_report(payload, dest/'report.html')
    print(f'DONE: {len(results)} results, {len(failures)} failures, {payload["runtime_seconds"]}s. {dest.resolve()}', flush=True)
    if failures:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
