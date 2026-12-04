"""M6 execution: strategy runs filled against live Kite quotes, marked every minute, adjusted by M5 patterns.

Two modes, chosen on the dashboard. PAPER (the default, and the mode after every restart) fills at the touch: sell at
bid, buy at ask, LTP only when depth is missing, and refuses quotes that are not LIVE. LIVE sends marketable LIMIT
orders through backend/live_broker.py after the server switch, Kite login, static-IP and margin checks pass. A run
keeps the mode it was opened in, so adjustments and stops on a LIVE run always go to Kite, even after switching back.
"""
import os
import threading
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4
import sqlalchemy as sa
from backend.charges import basket_charges, order_charges, rates_from, schedule
from backend.exit_engine import SETTINGS as EXIT_SETTINGS
from backend.exit_supervisor import DLC, DLC_MAX_LOSS, ExitSupervisor, dlc_unpaired_short
from backend.diagonal_supervisor import DiagonalManager
from backend.diagonal_engine import KEY as DIAGONAL
from backend.execution_storage import runs, legs, events, marks, broker_orders, mode_log, paper_accounts, execution_prefs
from backend.live_broker import LiveBroker, TERMINAL
from backend.market_calendar import IST
from backend.market_data import iso, stamp
from backend.straddle_engine import PATTERNS, detect_patterns
from backend.strategy_engine import (ENGINE_VERSION, STRATEGIES, DEFAULTS, condor_check, fill_price, leg_plan, leg_pnl, preview, snap,
                                     suggestions)
from backend.pbs_engine import initial_boundaries as pbs_initial, check_milestones as pbs_milestones, boundary_breach as pbs_breach, pbs_view
from backend.pbs_entry import AdaptiveEntry, PBS

STRADDLE_TYPES = ('PLAIN_STRADDLE', 'DYNAMIC_LEG_CUTTING', 'POINT_TRACKER', 'PROGRESSIVE_BOUNDARY_STRADDLE')
ADJUST_MODES = ('MANUAL', 'AUTO_CONFIRM', 'AUTO')
EXEC_MODES = ('PAPER', 'LIVE')
LIVE_CONFIRM = 'REAL'
EXIT_QUOTE_MAX_AGE = 120  # seconds: an exit may use a quote this old (a quiet contract must not block a stop)
PAPER_FIRST_START = datetime(2000, 1, 1, tzinfo=timezone.utc)  # the first paper account also holds every paper run made before M8


class ExecutionError(Exception):
    def __init__(self, code, status=409, detail=None):
        super().__init__(code)
        self.code, self.status, self.detail = code, status, detail


def db_ts(v):
    """Stored timestamps are UTC; SQLite returns them naive, PostgreSQL aware."""
    if v is None:
        return None
    return v.replace(tzinfo=timezone.utc) if v.tzinfo is None else v.astimezone(timezone.utc)


def num(v):
    return None if v is None else float(v)


class ExecutionService(DiagonalManager, ExitSupervisor):
    def __init__(self, market, premium, regime, db, env=None, broker=None):
        env = os.environ if env is None else env
        self.market, self.premium, self.regime, self.db = market, premium, regime, db
        self.daily_loss_limit = float(env.get('EXEC_DAILY_LOSS_LIMIT', '5000'))
        self.max_open_runs = int(env.get('EXEC_MAX_OPEN_RUNS', '2'))
        self.lock = threading.RLock()
        self.open_tokens = set()
        self.open_expiries = set()  # (index, expiry) of open legs: the premium engine keeps these tracked
        self.preview_tokens = set()
        self.last_minute = None
        self.error_code = None
        self.loaded = False
        self.square_off_stop = threading.Event()
        self.square_off_worker = None
        self.broker = broker or LiveBroker(market, env)
        self.mode = 'PAPER'  # never restored: every restart comes back in Paper
        self.mode_since = None
        self.rates = rates_from(env)
        self.paper_start_capital = float(env.get('PAPER_START_CAPITAL', '1000000'))
        self.pbs_entry = AdaptiveEntry(self)
        self._xinit()

    # ------------------------------------------------------------ wiring
    def attach(self):
        self.market.extensions['execution'] = self
        self.load_prefs()
        return self

    def start_square_off(self):
        if self.db is None or (self.square_off_worker and self.square_off_worker.is_alive()):
            return
        self.square_off_stop.clear()
        self.square_off_worker = threading.Thread(target=self.run_square_off, name='execution-square-off', daemon=True)
        self.square_off_worker.start()

    def stop_square_off(self):
        if self.square_off_worker:
            self.square_off_stop.set()
            self.square_off_worker.join()

    def run_square_off(self):
        while not self.square_off_stop.is_set():
            try:
                self.square_off_cycle(self.market.clock())
            except Exception as exc:
                self.error_code = 'SQUARE_OFF_' + type(exc).__name__.upper()
            self.square_off_stop.wait(1)

    # ------------------------------------------------------------ saved risk limits
    PREF_KEYS = ('daily_loss_limit', 'max_open_runs', 'margin_buffer_pct')

    def load_prefs(self):
        if self.db is None:
            return
        try:
            with self.db.connect() as con:
                rows = {r.key: r.value for r in con.execute(sa.select(execution_prefs))}
        except sa.exc.SQLAlchemyError:
            return
        self._apply_prefs(rows)

    def _apply_prefs(self, p):
        if p.get('daily_loss_limit') is not None:
            self.daily_loss_limit = float(p['daily_loss_limit'])
        if p.get('max_open_runs') is not None:
            self.max_open_runs = int(p['max_open_runs'])
        if p.get('margin_buffer_pct') is not None:
            self.broker.margin_buffer_pct = float(p['margin_buffer_pct'])

    def limits(self):
        return dict(daily_loss_limit=self.daily_loss_limit, max_open_runs=self.max_open_runs, margin_buffer_pct=self.broker.margin_buffer_pct)

    def set_limits(self, **values):
        values = {k: v for k, v in values.items() if k in self.PREF_KEYS and v is not None}
        if not values:
            return self.limits()
        if self.db is None:
            raise ExecutionError('EXECUTION_STORAGE_UNAVAILABLE', 503)
        now = self.market.clock()
        with self.db.begin() as con:
            for k, v in values.items():
                con.execute(execution_prefs.delete().where(execution_prefs.c.key == k))
                con.execute(execution_prefs.insert().values(key=k, value=v, updated_at=now))
        self._apply_prefs(values)
        return self.limits()

    def desired_tokens(self):
        """Open legs plus the wings of a preview iron condor on the front expiry (called with market.lock held)."""
        tokens = set(self.open_tokens) | set(self.watch_tokens) | self.dd_watched()
        m = self.market
        for index in DEFAULTS:
            info = next((e for e in self.premium.tracked(index) if 'NEAREST_AFTER_TODAY' in e['roles']), None)
            spot = (m.quotes.get(m.spots.get(index)) or {}).get('ltp')
            if not info or not spot:
                continue
            strikes = self.premium.strike_map(index, info['expiry'])
            atm = snap(sorted(strikes), spot)
            for _, kind, strike in leg_plan('IRON_CONDOR', atm, sorted(strikes), DEFAULTS[index]):
                if strike in strikes:
                    tokens.add(strikes[strike][kind])
        self.preview_tokens = tokens - self.open_tokens
        return tokens

    def pt_minute(self, run):
        """Point-tracker minute: evaluate and act on simple threshold signals."""
        from backend.point_tracker import evaluate, EntryState, PointTrackerConfig

        run_id = run['id']
        strat = run.get('strategy', '')
        if strat != 'POINT_TRACKER':
            return

        cfg_mode = (run.get('config') or {}).get('adjust_mode', 'MANUAL')
        if cfg_mode != 'AUTO':
            return

        v = self.view(run)
        if not v:
            return

        spot = v.get('spot', 0)
        if not spot:
            return

        legs = v.get('legs', [])
        ce_premium = 0.0
        pe_premium = 0.0
        ce_leg_id = None
        pe_leg_id = None
        ce_open = False
        pe_open = False

        for leg in legs:
            otype = leg.get('option_type', '')
            status = leg.get('status', '')
            if otype == 'CE':
                if status == 'OPEN':
                    ce_premium = float(leg.get('ltp') or leg.get('mark') or 0)
                    ce_leg_id = leg.get('id')
                    ce_open = True
                elif not ce_leg_id:
                    ce_leg_id = leg.get('id')
            elif otype == 'PE':
                if status == 'OPEN':
                    pe_premium = float(leg.get('ltp') or leg.get('mark') or 0)
                    pe_leg_id = leg.get('id')
                    pe_open = True
                elif not pe_leg_id:
                    pe_leg_id = leg.get('id')

        cfg = run.get('config') or {}
        pt = cfg.get('pt_state') or {}

        if not pt.get('entry_spot'):
            entry_ce = 0.0
            entry_pe = 0.0
            for leg in legs:
                otype = leg.get('option_type', '')
                ep = float(leg.get('entry_price') or leg.get('avg_price') or 0)
                if otype == 'CE':
                    entry_ce = ep
                elif otype == 'PE':
                    entry_pe = ep
            pt['entry_spot'] = spot
            pt['entry_ce'] = entry_ce
            pt['entry_pe'] = entry_pe
            pt['cut_leg'] = None
            cfg['pt_state'] = pt
            self._update_run_config(run_id, cfg)
            return

        entry = EntryState(
            spot=pt['entry_spot'],
            call_premium=pt['entry_ce'],
            put_premium=pt['entry_pe'],
        )

        pt_cfg = PointTrackerConfig(
            nifty_move_threshold=float(cfg.get('nifty_move_threshold', 30.0)),
            straddle_increase_threshold=float(cfg.get('straddle_increase_threshold', 10.0)),
            cut_distance_min=float(cfg.get('cut_distance_min', 50.0)),
            profit_target_per_lot=float(cfg.get('profit_target_per_lot', 1400.0)),
            lot_size=int(cfg.get('lot_size', 75)),
            num_lots=int(cfg.get('lots', cfg.get('num_lots', 1))),
            re_entry_band=float(cfg.get('re_entry_band', 10.0)),
        )

        cut_leg = pt.get('cut_leg')

        if cut_leg == 'CE':
            ce_premium = 0.0
        elif cut_leg == 'PE':
            pe_premium = 0.0

        signal = evaluate(entry, spot, ce_premium, pe_premium, pt_cfg, cut_leg)

        import logging
        log = logging.getLogger('pt')
        log.info(f"PT run={run_id} spot={spot} ce={ce_premium} pe={pe_premium} signal={signal.action} reason={signal.reason}")

        if signal.action == 'HOLD':
            return

        if signal.action == 'BOOK_PROFIT':
            log.info(f"PT BOOK_PROFIT run={run_id} pnl={signal.pnl_rupees}")
            self.close(run_id)
            return

        if signal.action == 'CUT_CALL' and ce_open and ce_leg_id:
            log.info(f"PT CUT_CALL run={run_id}")
            self.apply(run_id, [{'close_leg_id': ce_leg_id}])
            pt['cut_leg'] = 'CE'
            cfg['pt_state'] = pt
            self._update_run_config(run_id, cfg)
            return

        if signal.action == 'CUT_PUT' and pe_open and pe_leg_id:
            log.info(f"PT CUT_PUT run={run_id}")
            self.apply(run_id, [{'close_leg_id': pe_leg_id}])
            pt['cut_leg'] = 'PE'
            cfg['pt_state'] = pt
            self._update_run_config(run_id, cfg)
            return

        if signal.action == 'RE_ADD_CALL' and not ce_open:
            log.info(f"PT RE_ADD_CALL run={run_id}")
            strike = self._atm_strike(spot, run.get('index_symbol', 'NIFTY'))
            lots = int((run.get('config') or {}).get('lots', 1))
            self.apply(run_id, [{
                'action': 'SELL',
                'option_type': 'CE',
                'strike': strike,
                'lots': lots,
            }])
            pt['cut_leg'] = None
            pt['entry_ce'] = ce_premium if ce_premium else pt.get('entry_ce', 0)
            cfg['pt_state'] = pt
            self._update_run_config(run_id, cfg)
            return

        if signal.action == 'RE_ADD_PUT' and not pe_open:
            log.info(f"PT RE_ADD_PUT run={run_id}")
            strike = self._atm_strike(spot, run.get('index_symbol', 'NIFTY'))
            lots = int((run.get('config') or {}).get('lots', 1))
            self.apply(run_id, [{
                'action': 'SELL',
                'option_type': 'PE',
                'strike': strike,
                'lots': lots,
            }])
            pt['cut_leg'] = None
            pt['entry_pe'] = pe_premium if pe_premium else pt.get('entry_pe', 0)
            cfg['pt_state'] = pt
            self._update_run_config(run_id, cfg)
            return

    def pbs_minute(self, run):
        """PBS minute: check milestones and boundary breach."""
        if run.get('strategy') != 'PROGRESSIVE_BOUNDARY_STRADDLE' or run['status'] != 'OPEN':
            return
        cfg = run.get('config') or {}
        pbs = cfg.get('pbs_state')
        if not pbs:
            return
        v = self.view(run)
        spot = v.get('spot')
        if not spot:
            return
        qty = min((l['quantity'] for l in v['legs'] if l['status'] == 'OPEN'), default=1) or 1
        net_pts = (v['totals']['pnl_rupees'] or 0) / qty
        updated = pbs_milestones(pbs, spot, net_pts)
        if updated.get('milestones_hit') != pbs.get('milestones_hit'):
            import logging
            log = logging.getLogger('pbs')
            log.info(f"PBS milestones updated run={run['id']} stage={updated['stage']} lower={updated['lower']} upper={updated['upper']}")
            cfg['pbs_state'] = updated
            self._update_run_config(run['id'], cfg)
            with self.db.begin() as con:
                self.event(con, run['id'], 'NOTE', dict(
                    message='PBS boundary tightened to stage %s: lower=%.1f upper=%.1f distance=%.1f' % (updated['stage'], updated['lower'], updated['upper'], updated['distance']),
                    stage=updated['stage'], lower=updated['lower'], upper=updated['upper'], distance=updated['distance'],
                ), 'INFO')

    def _update_run_config(self, run_id, config):
        """Persist updated config (including pt_state) to the run's DB row."""
        with self.db.begin() as con:
            con.execute(runs.update().where(runs.c.id == run_id).values(config=config))

    def _atm_strike(self, spot, index='NIFTY'):
        """Round spot to nearest ATM strike."""
        step = 50 if index == 'NIFTY' else 100
        return round(spot / step) * step

    def cycle(self):
        if self.db is None:
            return
        now = self.market.clock()
        if not (self.square_off_worker and self.square_off_worker.is_alive()):
            self.square_off_cycle(now)
        minute = now.replace(second=0, microsecond=0)
        if not self.loaded:
            self.refresh_tokens()
        if self.open_tokens:
            try:
                self.fast_cycle(now)
            except sa.exc.SQLAlchemyError:
                self.error_code = 'EXECUTION_STORAGE_UNAVAILABLE'
        if minute == self.last_minute or not self.open_tokens:
            return
        self.last_minute = minute
        try:
            error = None
            for run in self.load_runs('OPEN'):
                try:  # one run's failed stop or adjustment (for example a Kite rejection) must not skip the others
                    if self.square_off_due(run, now) and self.session_open(now):
                        continue
                    if self.settle_if_expired(run):
                        continue
                    view = self.mark(run, minute)
                    if run['strategy'] == DLC:
                        if self.session_open(now):
                            self.dlc_observe(run, now, view)
                        continue
                    self.supervise(run['id'])
                    after = self.run(run['id'])
                    if after['status'] == 'OPEN' and after['strategy'] == 'POINT_TRACKER':
                        self.pt_minute(after)
                    elif after['status'] == 'OPEN' and after['strategy'] == 'PROGRESSIVE_BOUNDARY_STRADDLE':
                        self.pbs_minute(after)
                    elif after['status'] == 'OPEN' and after['strategy'] == DIAGONAL:
                        self.dd_minute(after, now)
                    elif after['status'] == 'OPEN':
                        self.exit_minute(after, now)
                except ExecutionError as exc:
                    error = 'EXECUTION_' + exc.code
                except Exception as exc:  # an unexpected error on one run is recorded, never stops the others
                    error = 'EXECUTION_' + type(exc).__name__.upper()
            self.error_code = error
        except sa.exc.SQLAlchemyError:
            self.error_code = 'EXECUTION_STORAGE_UNAVAILABLE'

    # ------------------------------------------------------------ reads
    @staticmethod
    def leg_row(r):
        d = dict(r._mapping)
        for k in ('strike', 'entry_price', 'exit_price', 'entry_charges', 'exit_charges'):
            d[k] = num(d.get(k))
        for k in ('entry_at', 'exit_at'):
            d[k] = iso(db_ts(d[k]))
        d['expiry'] = str(d['expiry']) if d.get('expiry') else None
        return d

    def load_runs(self, status=None, limit=50, run_id=None, mode=None, since=None, until=None, *, closed_on=None):
        """Runs newest first by open time, or by close time on the requested IST date."""
        q = sa.select(runs)
        if run_id:
            q = q.where(runs.c.id == run_id)
        elif status in ('OPEN', 'CLOSED'):
            q = q.where(runs.c.status == status)
        if not run_id and mode in EXEC_MODES:
            q = q.where(runs.c.mode == mode)
        if not run_id and since is not None:
            q = q.where(runs.c.opened_at >= since)
        if not run_id and until is not None:
            q = q.where(runs.c.opened_at < until)
        order = (runs.c.opened_at.desc(),)
        if closed_on is not None:
            midnight = datetime.combine(closed_on, datetime.min.time(), IST).astimezone(timezone.utc)
            q = q.where(runs.c.closed_at >= midnight, runs.c.closed_at < midnight + timedelta(days=1))
            order = (runs.c.closed_at.desc(), runs.c.id)
        with self.db.connect() as con:
            rows = con.execute(q.order_by(*order).limit(limit)).all()
            ids = [r.id for r in rows]
            all_legs = con.execute(sa.select(legs).where(legs.c.run_id.in_(ids)).order_by(legs.c.entry_at, legs.c.option_type, legs.c.strike, legs.c.id)).all() if ids else []
        out = []
        for r in rows:
            d = dict(r._mapping)
            run_legs = [self.leg_row(l) for l in all_legs if l.run_id == r.id]
            paid = round(sum((l['entry_charges'] or 0) + (l['exit_charges'] or 0) for l in run_legs), 2)
            gross = num(d['realized_pnl'])
            for l in run_legs:
                l['expiry'] = l['expiry'] or str(d['expiry'])
            d.update(expiry=str(d['expiry']), opened_at=iso(db_ts(d['opened_at'])), closed_at=iso(db_ts(d['closed_at'])),
                     realized_pnl=gross, charges_rupees=paid, net_pnl=round(gross - paid, 2) if gross is not None else None, legs=run_legs)
            out.append(d)
        return out

    def run(self, run_id):
        found = self.load_runs(run_id=run_id)
        if not found:
            raise ExecutionError('UNKNOWN_RUN', 404)
        return found[0]

    def refresh_tokens(self):
        if self.db is None:
            return
        with self.db.connect() as con:
            rows = con.execute(sa.select(legs.c.instrument_token, runs.c.index_symbol, sa.func.coalesce(legs.c.expiry, runs.c.expiry).label('expiry'))
                               .select_from(legs.join(runs, legs.c.run_id == runs.c.id))
                               .where(legs.c.status == 'OPEN')).all()
        self.open_tokens = {int(r.instrument_token) for r in rows}
        self.open_expiries = {(r.index_symbol, str(r.expiry)) for r in rows}
        self.loaded = True

    def events_for(self, run_id, limit=100):
        with self.db.connect() as con:
            rows = con.execute(sa.select(events).where(events.c.run_id == run_id).order_by(events.c.at.desc()).limit(limit)).all()
        return [dict(id=r.id, at=iso(db_ts(r.at)), kind=r.kind, status=r.status, **r.record) for r in rows]

    def quote(self, token):
        """Call with market.lock held."""
        q = self.market.quotes.get(token)
        return dict(q, data_status=self.market.quote_status(q)) if q else None

    def chain(self, index, expiry):
        """(strikes {strike: {CE, PE}}, atm, spot quote) with market.lock held."""
        m = self.market
        strikes = self.premium.strike_map(index, expiry)
        spot_q = self.quote(m.spots.get(index))
        atm = snap(sorted(strikes), spot_q['ltp']) if spot_q and strikes else None
        return strikes, atm, spot_q

    def tracked_info(self, index, expiry):
        with self.market.lock:
            return next((e for e in self.premium.tracked(index) if e['expiry'] == expiry), None)

    def listed_info(self, index, expiry):
        with self.market.lock:
            return next((e for e in self.market.expiries(index) if e['expiry'] == expiry), None)

    def exit_quote(self, token):
        """Quote for an exit (market.lock held): LIVE, or DELAYED/STALE but received within EXIT_QUOTE_MAX_AGE while the
        session is open with a connected feed. An exit must not wait for a quiet contract to tick again."""
        q = self.quote(token)
        if not q or q['data_status'] not in ('LIVE', 'DELAYED', 'STALE') or not q.get('received_at'):
            return None
        if q['data_status'] != 'LIVE' and (self.market.clock() - stamp(q['received_at'])).total_seconds() > EXIT_QUOTE_MAX_AGE:
            return None
        return q

    # ------------------------------------------------------------ valuation
    def view(self, run):
        """Run with per-leg live marks and totals in points and rupees."""
        m = self.market
        with m.lock:
            spot_q = self.quote(m.spots.get(run['index_symbol']))
            quotes = {l['id']: self.quote(l['instrument_token']) for l in run['legs'] if l['status'] == 'OPEN'}
        out_legs, total, complete = [], 0.0, True
        for l in run['legs']:
            q = quotes.get(l['id'])
            pts, rupees = leg_pnl(l, q['ltp'] if q else None)
            if rupees is None:
                complete = False
            else:
                total += rupees
            out_legs.append(dict(l, ltp=q['ltp'] if q else None, quote_status=q['data_status'] if q else ('CLOSED' if l['status'] == 'CLOSED' else 'NOT_AVAILABLE'),
                                 pnl_points=pts, pnl_rupees=rupees,
                                 pnl_pct_of_premium=round(100 * pts / l['entry_price'], 2) if pts is not None and l['side'] == 'SELL' and l['entry_price'] else None))
        entry = [l for l in run['legs'] if l['opened_by'] == 'ENTRY']
        credit = sum(l['entry_price'] * l['quantity'] * (1 if l['side'] == 'SELL' else -1) for l in entry)
        open_legs = [l for l in out_legs if l['status'] == 'OPEN']
        paid = run.get('charges_rupees') or 0.0
        est_exit = 0.0
        for l in open_legs:  # what closing every open leg at its LTP would cost on top
            if l['ltp'] is not None:
                est_exit += order_charges('BUY' if l['side'] == 'SELL' else 'SELL', l['ltp'], l['quantity'], self._orders(run['index_symbol'], l['quantity'], l['lot_size']), self.rates)['total']
        net = total - paid - est_exit
        mom = self.leg_momentum(run['id'])
        for l in out_legs:
            raw_pct = mom.get(l['id'])
            if raw_pct is not None:
                sign = -1 if l['side'] == 'SELL' else 1
                l['momentum_pct'] = round(-raw_pct * sign, 1)
            else:
                l['momentum_pct'] = None
            # Per-leg premium delta in points (profit-oriented: falling premium = positive for SELL)
            old_prices = mom.get('_old_prices', {})
            cur_prices = mom.get('_cur_prices', {})
            if l['id'] in old_prices and l['id'] in cur_prices and old_prices[l['id']] is not None and cur_prices[l['id']] is not None:
                raw_delta = cur_prices[l['id']] - old_prices[l['id']]
                l['premium_delta'] = round((-raw_delta if l['side'] == 'SELL' else raw_delta) * l['quantity'], 2)
            else:
                l['premium_delta'] = None
        return dict(run, legs=out_legs, spot=spot_q['ltp'] if spot_q else None, spot_status=spot_q['data_status'] if spot_q else 'NOT_AVAILABLE',
                    totals=dict(pnl_rupees=round(total, 2) if complete else None, partial_pnl_rupees=round(total, 2),
                                charges_paid_rupees=round(paid, 2), est_exit_charges_rupees=round(est_exit, 2),
                                net_pnl_rupees=round(net, 2) if complete else None, partial_net_pnl_rupees=round(net, 2),
                                complete=complete, entry_credit_rupees=round(credit, 2),
                                pnl_pct_of_credit=round(100 * total / credit, 2) if complete and credit > 0 else None,
                                open_legs=len(open_legs), closed_legs=len(out_legs) - len(open_legs),
                                adjustments=len({(l['opened_by'], l['entry_at']) for l in run['legs'] if l['opened_by'] != 'ENTRY'}),
                                momentum_pct=-mom['_total'] if mom.get('_total') is not None else None, nifty_change_pts=mom.get('_nifty_change'),
                                premium_change_pts=round(sum(l['premium_delta'] for l in out_legs if l['premium_delta'] is not None), 2) if any(l['premium_delta'] is not None for l in out_legs) else None, momentum_samples=mom.get('_samples')))

    def analysis(self, run):
        """M5 patterns on this run's own short straddle (current segment) against the market rolling-ATM series."""
        if run['strategy'] not in STRADDLE_TYPES or run['status'] != 'OPEN':
            return dict(status='NOT_APPLICABLE', patterns=[])
        seg = max((l['segment'] for l in run['legs'] if l['status'] == 'OPEN'), default=None)
        with self.db.connect() as con:
            rows = con.execute(sa.select(marks.c.minute, marks.c.record).where(marks.c.run_id == run['id'], marks.c.segment == seg).order_by(marks.c.minute)).all()
        fixed = [dict(r.record, minute=iso(db_ts(r.minute))) for r in rows]
        if not fixed:
            return dict(status='WARMING_UP', patterns=[], marks=0)
        now = self.market.clock()
        session = now.astimezone(IST).date()
        start = stamp(fixed[0]['minute'])
        rolling = [r for r in self.premium.rows(session, run['index_symbol'], run['expiry'], 'ROLLING_ATM') if stamp(r['minute']) >= start]
        info = self.tracked_info(run['index_symbol'], run['expiry']) or self.listed_info(run['index_symbol'], run['expiry']) or {}
        regime = None
        with self.regime.lock:
            a = self.regime.latest.get((run['index_symbol'], 'INTRADAY_2_4H'))
            if a:
                regime = {k: a.get(k) for k in ('direction', 'conviction', 'scores', 'volatility_level', 'volatility_trend')}
        anchor = fixed[-1].get('strike')
        patterns = detect_patterns(rolling, fixed, anchor, info.get('trading_dte'), regime)
        return dict(status='OK', patterns=patterns, marks=len(fixed), rolling=len(rolling), anchor_strike=anchor, trading_dte=info.get('trading_dte'),
                    regime=regime, segment=seg)

    def suggestions_for(self, run, analysis):
        if run['status'] != 'OPEN' or run['strategy'] == DLC:
            return []
        if run['strategy'] == DIAGONAL:
            return self.dd_suggestions(run)
        with self.market.lock:
            strikes, atm, spot_q = self.chain(run['index_symbol'], run['expiry'])
        params = dict(DEFAULTS[run['index_symbol']], **{k: run['config'][k] for k in ('short_offset', 'wing_width') if run['config'].get(k)})
        items = suggestions(analysis.get('patterns', []), run['legs'], atm, spot_q['ltp'] if spot_q else None, sorted(strikes), params, run['config']['lots'])
        with self.market.lock:
            for s in items:
                for it in s['items']:
                    token = (strikes.get(it['strike']) or {}).get(it['option_type'])
                    q = self.quote(token) if token else None
                    price, basis = fill_price(it['action'], q)
                    lot = self.lot_size(token) if token else None
                    it.update(tradingsymbol=self.market.contracts.get(token, {}).get('tradingsymbol') if token else None, est_price=price, price_basis=basis,
                              quantity=it['lots'] * lot if lot else None, quote_status=q['data_status'] if q else 'NOT_AVAILABLE',
                              est_cash_rupees=round((price if it['action'] == 'SELL' else -price) * it['lots'] * lot, 2) if price is not None and lot else None)
                cash = [it['est_cash_rupees'] for it in s['items']]
                s['net_cash_rupees'] = round(sum(cash), 2) if all(c is not None for c in cash) else None
        return items

    def lot_size(self, token):
        return int(self.market.contracts.get(token, {}).get('lot_size') or 0) or None

    # ------------------------------------------------------------ risk
    def day_pnl(self, now=None, mode=None):
        """Today's P&L for one book (default: the current mode) after Zerodha charges. Open runs count as if closed now."""
        now = now or self.market.clock()
        mode = mode or self.mode
        today = now.astimezone(IST).date()
        realized, unrealized, gross, charges, complete = 0.0, 0.0, 0.0, 0.0, True
        for r in self.load_runs('ALL', limit=200, mode=mode):
            base = self.day_base(r, today) if r['strategy'] == DIAGONAL else 0.0   # a multi-day run counts only today's change
            if r['status'] == 'CLOSED' and r['closed_at'] and stamp(r['closed_at']).astimezone(IST).date() == today:
                realized += (r['net_pnl'] or 0) - base
                gross += r['realized_pnl'] or 0
                charges += r['charges_rupees'] or 0
            elif r['status'] == 'OPEN':
                t = self.view(r)['totals']
                unrealized += t['partial_net_pnl_rupees'] - base
                gross += t['partial_pnl_rupees']
                charges += t['charges_paid_rupees'] + t['est_exit_charges_rupees']
                complete = complete and t['complete']
        total = realized + unrealized
        return dict(book=mode, realized_rupees=round(realized, 2), unrealized_rupees=round(unrealized, 2), total_rupees=round(total, 2),
                    gross_rupees=round(gross, 2), charges_rupees=round(charges, 2), complete=complete, basis='NET_OF_CHARGES',
                    daily_loss_limit=self.daily_loss_limit, limit_used_pct=round(100 * max(0.0, -total) / self.daily_loss_limit, 1) if self.daily_loss_limit else None,
                    breached=total <= -self.daily_loss_limit)

    def day_base(self, run, today):
        """Net P&L of a run at the end of the previous session (its last minute mark before today), 0 if opened today."""
        start = datetime.combine(today, datetime.min.time(), IST).astimezone(timezone.utc)
        if stamp(run['opened_at']) >= start:
            return 0.0
        with self.db.connect() as con:
            row = con.execute(sa.select(marks.c.record).where(marks.c.run_id == run['id'], marks.c.minute < start).order_by(marks.c.minute.desc()).limit(1)).first()
        return float((row.record or {}).get('net_rupees') or 0.0) if row else 0.0

    def stats(self, mode=None, closed=None):
        """Per-strategy record for one book (default: the current mode), net of charges."""
        blank = lambda: dict(closed=0, wins=0, realized_rupees=0.0, gross_rupees=0.0, charges_rupees=0.0, adjustments=0)
        out = {k: blank() for k in STRATEGIES}
        for r in (closed if closed is not None else self.load_runs('CLOSED', limit=500, mode=mode or self.mode)):
            s = out.setdefault(r['strategy'], blank())
            s['closed'] += 1
            s['wins'] += 1 if (r['net_pnl'] or 0) > 0 else 0
            s['realized_rupees'] = round(s['realized_rupees'] + (r['net_pnl'] or 0), 2)
            s['gross_rupees'] = round(s['gross_rupees'] + (r['realized_pnl'] or 0), 2)
            s['charges_rupees'] = round(s['charges_rupees'] + (r['charges_rupees'] or 0), 2)
            s['adjustments'] += len({(l['opened_by'], l['entry_at']) for l in r['legs'] if l['opened_by'] != 'ENTRY'})
        for s in out.values():
            s['win_rate_pct'] = round(100 * s['wins'] / s['closed'], 1) if s['closed'] else None
            s['avg_adjustments'] = round(s['adjustments'] / s['closed'], 2) if s['closed'] else None
        return out

    def blockers(self, *, require_complete_pnl=False):
        m = self.market
        out = []
        if self.db is None:
            out.append('EXECUTION_STORAGE_UNAVAILABLE')
        if not m.authenticated or m.stream_status != 'CONNECTED':
            out.append('LIVE_FEED_NOT_CONNECTED')
        opened, _ = m.calendar.state(m.clock())
        if not opened:
            out.append('MARKET_CLOSED')
        elif self.after(EXIT_SETTINGS['no_risk_after']):
            out.append('ENTRY_CUTOFF')
        if self.db is not None:
            if len(self.load_runs('OPEN', mode=self.mode)) >= self.max_open_runs:
                out.append('MAX_OPEN_RUNS_REACHED')
            day = self.day_pnl()
            if day['breached']:
                out.append('DAILY_LOSS_LIMIT_REACHED')
            if require_complete_pnl and not day['complete']:
                out.append('DAILY_PNL_UNAVAILABLE')
        if self.mode == 'LIVE':
            out += [b for b in self.live_blockers() if b not in out]
        return out

    def live_blockers(self):
        """Hard stops for any real order (entry, adjustment or close of a LIVE run)."""
        out = []
        if not self.broker.enabled:
            out.append('LIVE_ORDERS_DISABLED_ON_SERVER')
        if not self.market.authenticated:
            out.append('KITE_NOT_AUTHENTICATED')
        ip = self.broker.ip_status()['status']
        if ip != 'MATCH':
            out.append('STATIC_IP_' + ip)
        return out

    # ------------------------------------------------------------ charges
    def _orders(self, index, quantity, lot):
        """Executed orders for one fill: freeze-quantity slices, each charged brokerage (same rule for Paper and Real)."""
        return len(self.broker.slices(index, int(quantity), int(lot or 0))) if quantity else 1

    def fill_charges(self, index, side, price, quantity, lot):
        return order_charges(side, price, quantity, self._orders(index, quantity, lot), self.rates)

    def charges_estimate(self, index, rows, lot):
        """Entry charges for a ticket plus the charges of closing it at the same prices (a round trip)."""
        fills = [dict(side=r['action'], price=r.get('price'), quantity=r.get('quantity'), orders=self._orders(index, r.get('quantity') or 0, lot)) for r in rows]
        entry = basket_charges(fills, self.rates)
        exit_ = basket_charges([dict(f, side='BUY' if f['side'] == 'SELL' else 'SELL') for f in fills], self.rates)
        return dict(entry=entry, exit_estimate=exit_, round_trip_rupees=round(entry['total'] + exit_['total'], 2) if entry and exit_ else None,
                    schedule=schedule(self.rates))

    # ------------------------------------------------------------ paper account (virtual funds)
    def _account_row(self, create=True):
        with self.db.connect() as con:
            row = con.execute(sa.select(paper_accounts).where(paper_accounts.c.ended_at.is_(None)).order_by(paper_accounts.c.started_at.desc())).first()
        if row or not create:
            return row
        with self.db.begin() as con:
            con.execute(paper_accounts.insert().values(id=str(uuid4()), started_at=PAPER_FIRST_START, capital=self.paper_start_capital,
                                                       note='First paper account (includes paper runs made before charges were added)'))
        return self._account_row(create=False)

    def paper_account(self):
        """Virtual funds: capital + net realized P&L since the last reset; blocked = Kite margin of open paper runs."""
        if self.db is None:
            return dict(status='EXECUTION_STORAGE_UNAVAILABLE', available_rupees=0.0)
        a = self._account_row()
        since = db_ts(a.started_at)
        rs = self.load_runs('ALL', limit=2000, mode='PAPER', since=since)
        closed = [r for r in rs if r['status'] == 'CLOSED']
        realized = sum(r['net_pnl'] or 0 for r in closed)
        gross = sum(r['realized_pnl'] or 0 for r in closed)
        charges = sum(r['charges_rupees'] or 0 for r in closed)
        unrealized, blocked = 0.0, 0.0
        for r in rs:
            if r['status'] == 'OPEN':
                unrealized += self.view(r)['totals']['partial_net_pnl_rupees']
                blocked += float((r['config'] or {}).get('margin_blocked') or 0)
        capital = float(a.capital)
        return dict(status='OK', id=a.id, started_at=iso(since) if since != PAPER_FIRST_START else None, capital_rupees=capital,
                    realized_net_rupees=round(realized, 2), realized_gross_rupees=round(gross, 2), charges_rupees=round(charges, 2),
                    unrealized_net_rupees=round(unrealized, 2), equity_rupees=round(capital + realized + unrealized, 2),
                    margin_blocked_rupees=round(blocked, 2), available_rupees=round(capital + realized + min(0.0, unrealized) - blocked, 2),
                    open_runs=sum(1 for r in rs if r['status'] == 'OPEN'), closed_runs=len(closed),
                    margin_model='Kite basket margin for the same orders a Real trade would send (hedge benefit counted, real positions ignored)')

    def reset_paper(self, capital=None):
        if self.db is None:
            raise ExecutionError('EXECUTION_STORAGE_UNAVAILABLE', 503)
        if self.load_runs('OPEN', mode='PAPER'):
            raise ExecutionError('PAPER_RUNS_OPEN', 409, dict(hint='Close every open paper position before resetting the paper account'))
        capital = float(capital or self.paper_start_capital)
        old = self._account_row()
        now = self.market.clock()
        with self.db.begin() as con:
            con.execute(paper_accounts.update().where(paper_accounts.c.id == old.id).values(ended_at=now))
            con.execute(paper_accounts.insert().values(id=str(uuid4()), started_at=now, capital=capital, note='Reset from Settings'))
        return self.paper_account()

    def paper_accounts_list(self):
        if self.db is None:
            return []
        self._account_row()
        with self.db.connect() as con:
            rows = con.execute(sa.select(paper_accounts).order_by(paper_accounts.c.started_at.desc()).limit(20)).all()
        return [dict(id=r.id, started_at=iso(db_ts(r.started_at)) if db_ts(r.started_at) != PAPER_FIRST_START else None,
                     ended_at=iso(db_ts(r.ended_at)) if r.ended_at else None, capital_rupees=float(r.capital), note=r.note) for r in rows]

    def journal(self, book, account_id=None, limit=200):
        """One book's closed positions with gross, charges and net, plus results by strategy. Paper: the current account
        (or `account_id`); Real: every LIVE run."""
        if self.db is None:
            return dict(status='EXECUTION_STORAGE_UNAVAILABLE', book=book)
        since = until = None
        account = None
        if book == 'PAPER':
            accts = self.paper_accounts_list()
            a = next((x for x in accts if x['id'] == account_id), None) if account_id else next((x for x in accts if not x['ended_at']), None)
            if a is None:
                raise ExecutionError('UNKNOWN_ACCOUNT', 404)
            since = stamp(a['started_at']) if a['started_at'] else PAPER_FIRST_START
            until = stamp(a['ended_at']) if a['ended_at'] else None
            account = self.paper_account() if not a['ended_at'] else dict(a, status='ENDED')
        rs = self.load_runs('ALL', limit=limit, mode=book, since=since, until=until)
        closed = [r for r in rs if r['status'] == 'CLOSED']
        rows = [dict(id=r['id'], strategy=r['strategy'], index_symbol=r['index_symbol'], expiry=r['expiry'], opened_at=r['opened_at'], closed_at=r['closed_at'],
                     lots=(r['config'] or {}).get('lots'), legs=len(r['legs']),
                     adjustments=len({(l['opened_by'], l['entry_at']) for l in r['legs'] if l['opened_by'] != 'ENTRY'}),
                     gross_rupees=r['realized_pnl'], charges_rupees=r['charges_rupees'], net_rupees=r['net_pnl'],
                     charges_complete=all(l['entry_charges'] is not None and (l['status'] == 'OPEN' or l['exit_charges'] is not None) for l in r['legs']))
                for r in closed]
        totals = dict(closed=len(closed), wins=sum(1 for r in closed if (r['net_pnl'] or 0) > 0), open=sum(1 for r in rs if r['status'] == 'OPEN'),
                      gross_rupees=round(sum(r['realized_pnl'] or 0 for r in closed), 2), charges_rupees=round(sum(r['charges_rupees'] or 0 for r in closed), 2),
                      net_rupees=round(sum(r['net_pnl'] or 0 for r in closed), 2))
        totals['win_rate_pct'] = round(100 * totals['wins'] / totals['closed'], 1) if totals['closed'] else None
        return dict(status='OK', book=book, account=account, funds=self.broker.funds() if book == 'LIVE' and self.market.authenticated else None,
                    totals=totals, runs=rows, by_strategy=self.stats(closed=closed), accounts=self.paper_accounts_list() if book == 'PAPER' else None)

    # ------------------------------------------------------------ Paper / Real switch
    def settings(self, force=False):
        live = self.broker.live_checks(force)
        open_live = [r['id'] for r in self.load_runs('OPEN') if r['mode'] == 'LIVE'] if self.db is not None else []
        return dict(mode=self.mode, default_mode='PAPER', since=iso(self.mode_since) if self.mode_since else None, modes=list(EXEC_MODES),
                    confirm_text=LIVE_CONFIRM, can_switch_to_live=live['ok'] and self.db is not None, checks=live['checks'], static_ip=live['ip'],
                    funds=live['funds'], broker=self.broker.status(), open_live_runs=len(open_live),
                    notes=['Real mode resets to Paper whenever the API restarts.',
                           'A run keeps its own mode: closing or adjusting a Real run always sends real orders.',
                           'Orders are LIMIT orders priced through the touch by the buffer; unfilled remainders are cancelled.'])

    def set_execution_mode(self, mode, confirm=None):
        if mode not in EXEC_MODES:
            raise ExecutionError('INVALID_MODE', 422)
        record = dict(previous=self.mode)
        if mode == 'LIVE':
            if self.db is None:
                raise ExecutionError('EXECUTION_STORAGE_UNAVAILABLE', 503)
            if (confirm or '').strip().upper() != LIVE_CONFIRM:
                raise ExecutionError('CONFIRMATION_REQUIRED', 422, dict(type=LIVE_CONFIRM))
            live = self.broker.live_checks(force=True)
            if not live['ok']:
                failed = [c for c in live['checks'] if not c['ok']]
                raise ExecutionError('LIVE_CHECKS_FAILED', 409, dict(failed=failed))
            record.update(ip=live['ip']['current_ip'], available_rupees=live['funds'].get('available_rupees'))
        with self.lock:
            if mode != self.mode:
                if self.db is not None:
                    with self.db.begin() as con:
                        con.execute(mode_log.insert().values(id=str(uuid4()), at=self.market.clock(), mode=mode, record=record))
                self.mode, self.mode_since = mode, self.market.clock()
                self.pbs_entry.proposals.clear()
        return self.settings()

    def mode_history(self, limit=20):
        if self.db is None:
            return []
        with self.db.connect() as con:
            rows = con.execute(sa.select(mode_log).order_by(mode_log.c.at.desc()).limit(limit)).all()
        return [dict(at=iso(db_ts(r.at)), mode=r.mode, **r.record) for r in rows]

    def margin_preview(self, legs_rows, quantity, key, available=None):
        """Kite basket margin for a preview (only while Kite is logged in). legs_rows carry tradingsymbol/action/limit."""
        if not self.market.authenticated:
            return dict(status='KITE_NOT_AUTHENTICATED')
        if any(not r.get('tradingsymbol') or not r.get('limit') for r in legs_rows):
            return dict(status='QUOTES_INCOMPLETE')
        orders = [dict(tradingsymbol=r['tradingsymbol'], side=r['action'], quantity=quantity, price=r['limit']) for r in legs_rows]
        ck = (key, tuple((o['tradingsymbol'], o['side']) for o in orders), quantity)
        if self.mode == 'PAPER':
            acct = available if available is not None else self.paper_account()['available_rupees']
            return self.broker.paper_affordability(orders, acct, cache_key=ck)
        return dict(self.broker.affordability(orders, cache_key=ck), book='LIVE')

    def reconcile(self):
        """Broker NFO net positions next to what the app's open LIVE legs expect."""
        p = self.broker.positions()
        expected = {}
        if self.db is not None:
            for r in self.load_runs('OPEN', limit=200):
                if r['mode'] != 'LIVE':
                    continue
                for l in r['legs']:
                    if l['status'] == 'OPEN':
                        expected[l['tradingsymbol']] = expected.get(l['tradingsymbol'], 0) + (l['quantity'] if l['side'] == 'BUY' else -l['quantity'])
        held = {}
        for row in p['positions']:
            held[row['tradingsymbol']] = held.get(row['tradingsymbol'], 0) + row['quantity']
        rows = [dict(row, app_quantity=expected.get(row['tradingsymbol'], 0), tracked=row['tradingsymbol'] in expected) for row in p['positions']]
        rows += [dict(tradingsymbol=t, exchange='NFO', quantity=0, app_quantity=q, tracked=True) for t, q in expected.items() if t not in held]
        mismatches = [t for t, q in expected.items() if held.get(t, 0) != q]
        return dict(p, positions=rows, mismatches=mismatches, in_sync=not mismatches if p['status'] == 'OK' else None)

    # ------------------------------------------------------------ writes
    def _fill(self, index, expiry, action, kind, strike, lots):
        """Price one paper fill (market.lock held). Raises unless the contract quote is LIVE."""
        strikes, _, _ = self.chain(index, expiry)
        token = (strikes.get(float(strike)) or {}).get(kind)
        if token is None:
            raise ExecutionError('STRIKE_NOT_LISTED', 422, dict(strike=strike, option_type=kind))
        q = self.quote(token)
        if not q or q['data_status'] != 'LIVE':
            raise ExecutionError('QUOTE_NOT_LIVE', 409, dict(strike=strike, option_type=kind, status=q['data_status'] if q else 'NOT_AVAILABLE'))
        price, basis = fill_price(action, q)
        if not price or price <= 0:
            raise ExecutionError('NONPOSITIVE_PRICE', 409, dict(strike=strike, option_type=kind))
        lot = self.lot_size(token)
        if not lot:
            raise ExecutionError('LOT_SIZE_UNKNOWN', 409, dict(strike=strike, option_type=kind))
        c = self.market.contracts[token]
        return dict(index=index, expiry=expiry, instrument_token=token, tradingsymbol=c['tradingsymbol'], strike=float(strike), option_type=kind, side=action, lots=lots, lot_size=lot,
                    quantity=lots * lot, price=price, basis=basis, limit=self.broker.limit_price(action, q, float(c.get('tick_size') or 0.05)))

    def event(self, con, run_id, kind, record, status=None, at=None):
        con.execute(events.insert().values(id=str(uuid4()), run_id=run_id, at=at or self.market.clock(), kind=kind, status=status, record=record))

    def execute(self, strategy, index, expiry, lots, config, score=None, *, pbs_approval=None):
        if strategy != PBS:
            return self._execute(strategy, index, expiry, lots, config, score)
        if index != 'NIFTY':
            raise ExecutionError('PBS_NIFTY_ONLY', 422)
        if config.get('adjust_mode', 'MANUAL') != 'MANUAL':
            raise ExecutionError('PBS_MANUAL_ONLY', 422)
        with self.lock:
            approved = self.pbs_entry.proposals.pop(pbs_approval, None)
            _, fills = self.pbs_entry.validate(approved, index, expiry, lots, config.get('max_loss'))
            return self._execute(strategy, index, expiry, lots, config, score, adaptive=(approved, fills))

    def _execute(self, strategy, index, expiry, lots, config, score=None, *, adaptive=None):
        if self.db is None:
            raise ExecutionError('EXECUTION_STORAGE_UNAVAILABLE', 503)
        if strategy not in STRATEGIES:
            raise ExecutionError('UNKNOWN_STRATEGY', 422)
        if self.tracked_info(index, expiry) is None:
            raise ExecutionError('EXPIRY_NOT_TRACKED', 422)
        mode = self.mode
        if strategy == DLC:
            config = dict(config, adjust_mode='MANUAL', patterns=[], max_loss=DLC_MAX_LOSS)
        if mode == 'LIVE' and config.get('adjust_mode') == 'AUTO' and not self.broker.full_auto:
            raise ExecutionError('LIVE_FULL_AUTO_DISABLED', 422, dict(hint='Use AUTO_CONFIRM, or set EXEC_LIVE_FULL_AUTO=true on the server'))
        blocked = self.blockers()
        if blocked:
            raise ExecutionError(blocked[0], 409, dict(blockers=blocked))
        params = dict(DEFAULTS[index], **{k: config[k] for k in ('short_offset', 'wing_width') if config.get(k)})
        with self.lock:
            if adaptive:
                _, fills = adaptive
            else:
                with self.market.lock:
                    strikes, atm, spot_q = self.chain(index, expiry)
                    if atm is None or not spot_q or spot_q['data_status'] != 'LIVE':
                        raise ExecutionError('SPOT_NOT_LIVE', 409)
                    plan = leg_plan(strategy, atm, sorted(strikes), params)
                    if strategy == 'IRON_CONDOR' and config.get('strikes'):
                        plan, bad = condor_check(config['strikes'], strikes)
                        if bad:
                            raise ExecutionError(bad, 422, dict(strikes=config['strikes']))
                    fills = [self._fill(index, expiry, a, k, s, lots) for a, k, s in plan]
                    spot = spot_q['ltp']
            run_id = str(uuid4())
            cfg = dict(config, lots=lots, short_offset=params['short_offset'], wing_width=params['wing_width'])
            status, alert = 'FILLED', None
            if mode == 'PAPER':  # the same Kite margin a real order needs, against the paper account
                aff = self.broker.paper_affordability([dict(tradingsymbol=f['tradingsymbol'], side=f['side'], quantity=f['quantity'], price=f['limit'] or f['price'])
                                                       for f in fills], self.paper_account()['available_rupees'])
                if aff['status'] != 'OK':
                    raise ExecutionError(aff['status'], 409, aff)
                cfg['margin_at_entry'] = dict(required_rupees=aff['margin']['required_rupees'], available_rupees=aff['available_rupees'], book='PAPER')
                cfg['margin_blocked'] = aff['margin']['required_rupees']
            if mode == 'LIVE':
                aff = self.broker.affordability([dict(tradingsymbol=f['tradingsymbol'], side=f['side'], quantity=f['quantity'], price=f['limit']) for f in fills])
                if aff['status'] != 'OK':
                    raise ExecutionError(aff['status'], 409, aff)
                cfg['margin_at_entry'] = dict(required_rupees=aff['margin']['required_rupees'], available_rupees=aff['available_rupees'])
            if adaptive:
                approval, _ = adaptive
                assessment, refreshed = self.pbs_entry.validate(approval, index, expiry, lots, cfg.get('max_loss'), final=True)
                proposed = assessment['proposal']
                spot, atm = proposed['entry_spot'], proposed['strike']
                if mode == 'PAPER':
                    fills = refreshed
                else:
                    # Keep the preflight limit as a minimum selling price.
                    for original, fresh in zip(fills, refreshed):
                        fresh['limit'] = max(original['limit'], fresh['limit'])
                    fills = refreshed
                cfg['pbs_entry_assessment'] = assessment
            if mode == 'LIVE':
                done = self._live(run_id, 'ENTRY', index, fills)
                fills = [self._filled(f, r) for f, r in done if r and r['filled_quantity'] > 0]
                if not fills:
                    raise ExecutionError('LIVE_ENTRY_NOT_FILLED', 502, dict(orders=[self._brief(f, r) for f, r in done]))
                if any(not r or r['status'] != 'COMPLETE' for _, r in done):
                    status = 'INCOMPLETE'
                    alert = dict(code='LIVE_ENTRY_INCOMPLETE', message='Only part of the entry filled at Kite. Review the open legs and close or complete them.',
                                 orders=[self._brief(f, r) for f, r in done])
            now = self.market.clock()
            if strategy == 'PROGRESSIVE_BOUNDARY_STRADDLE':
                combined = sum(f['price'] for f in fills if f['side'] == 'SELL')
                cfg['pbs_state'] = pbs_initial(spot, combined)
            with self.db.begin() as con:
                con.execute(runs.insert().values(id=run_id, strategy=strategy, index_symbol=index, expiry=date.fromisoformat(expiry), mode=mode, status='OPEN',
                                                 config=cfg, entry_score=score, opened_at=now, engine_version=ENGINE_VERSION))
                for f in fills:
                    self._insert_leg(con, run_id, f, now, 0, 'ENTRY')
                self.event(con, run_id, 'ENTRY', dict(message=('Real position opened at Kite' if mode == 'LIVE' else 'Paper position opened'), spot=spot, atm=atm, mode=mode,
                                                      fills=[dict(side=f['side'], tradingsymbol=f['tradingsymbol'], quantity=f['quantity'], price=f['price'], basis=f['basis']) for f in fills]),
                           status, now)
                if adaptive:
                    self.event(con, run_id, 'PBS_ENTRY_DECISION',
                               dict(assessment=cfg['pbs_entry_assessment'], message='PBS entry approved and revalidated'), 'APPROVED', now)
                if alert:
                    self.event(con, run_id, 'ALERT', alert, 'OPEN', now)
            self.refresh_tokens()
        return self.run(run_id)

    # ------------------------------------------------------------ real orders
    @staticmethod
    def _brief(f, r):
        return dict(tradingsymbol=f['tradingsymbol'], side=f['side'], quantity=f['quantity'], limit=f.get('limit'),
                    status=r['status'] if r else 'SKIPPED', filled_quantity=r['filled_quantity'] if r else 0,
                    average_price=r['average_price'] if r else None, message=r['message'] if r else 'Not sent: an earlier leg did not fill')

    @staticmethod
    def _filled(f, r):
        qty = r['filled_quantity']
        return dict(f, quantity=qty, lots=qty // f['lot_size'], price=r['average_price'], basis='KITE')

    def _live(self, run_id, purpose, index, fills, closes=0):
        """Send fills to Kite. The first `closes` fills are exits: all of them are tried (each one reduces risk), BUY-backs
        first. Then new legs, BUYs first (hedges before shorts); they are sent only if every exit filled, and stop at the
        first one that does not fully fill. Returns [(fill, result | None for not sent)] in the original order."""
        blocked = self.live_blockers()
        if blocked:
            raise ExecutionError(blocked[0], 409, dict(blockers=blocked))
        tag = ('M6' + run_id.replace('-', ''))[:12].upper()
        buy_first = lambda i: 0 if fills[i]['side'] == 'BUY' else 1
        order = sorted(range(closes), key=buy_first) + sorted(range(closes, len(fills)), key=buy_first)
        results, stop = [None] * len(fills), False
        for i in order:
            f = fills[i]
            if stop and i >= closes:
                continue
            if not f.get('limit'):
                raise ExecutionError('NO_LIMIT_PRICE', 409, dict(tradingsymbol=f['tradingsymbol']))
            r = self.broker.place(dict(tradingsymbol=f['tradingsymbol'], side=f['side'], quantity=f['quantity'], limit=f['limit']), tag, index,
                                  f['lot_size'], lambda row: self._record_order(run_id, purpose, row))
            results[i] = r
            stop = stop or r['status'] != 'COMPLETE'
        return list(zip(fills, results))

    def _record_order(self, run_id, purpose, row):
        now = self.market.clock()
        values = dict(broker_order_id=row['broker_order_id'], status=row['status'][:24], filled_quantity=row['filled_quantity'],
                      average_price=row['average_price'], message=(row['message'] or None) and row['message'][:300], updated_at=now)
        with self.db.begin() as con:
            if row.get('_id'):
                con.execute(broker_orders.update().where(broker_orders.c.id == row['_id']).values(**values))
            else:
                row['_id'] = str(uuid4())
                con.execute(broker_orders.insert().values(id=row['_id'], run_id=run_id, purpose=purpose[:40], tag=row['tag'], tradingsymbol=row['tradingsymbol'],
                                                          side=row['side'], product=row['product'], quantity=row['quantity'], limit_price=row['limit_price'],
                                                          placed_at=now, **values))

    def export(self, start, end, book=None):
        """Every run opened between two IST dates (inclusive), with legs, events, minute marks and broker orders: the
        decision record a backtest replays against the stored feed."""
        lo = datetime.combine(start, datetime.min.time(), IST).astimezone(timezone.utc)
        hi = datetime.combine(end, datetime.min.time(), IST).astimezone(timezone.utc) + timedelta(days=1)
        with self.db.connect() as con:
            q = sa.select(runs.c.id).where(runs.c.opened_at >= lo, runs.c.opened_at < hi)
            if book in EXEC_MODES:
                q = q.where(runs.c.mode == book)
            ids = [r.id for r in con.execute(q.order_by(runs.c.opened_at))]
            mk = con.execute(sa.select(marks).where(marks.c.run_id.in_(ids)).order_by(marks.c.minute)).all() if ids else []
            ev = con.execute(sa.select(events).where(events.c.run_id.in_(ids)).order_by(events.c.at)).all() if ids else []
        out = []
        for run_id in ids:
            r = self.run(run_id)
            r['events'] = [dict(id=e.id, at=iso(db_ts(e.at)), kind=e.kind, status=e.status, record=e.record) for e in ev if e.run_id == run_id]
            r['marks'] = [dict(minute=iso(db_ts(x.minute)), segment=x.segment, **x.record) for x in mk if x.run_id == run_id]
            r['broker_orders'] = [{k: v for k, v in o.items() if k != 'run_id'} for o in self.broker_orders_for(run_id, limit=1000)]
            out.append(r)
        return out

    def broker_orders_for(self, run_id=None, limit=50):
        if self.db is None:
            return []
        q = sa.select(broker_orders)
        if run_id:
            q = q.where(broker_orders.c.run_id == run_id)
        with self.db.connect() as con:
            rows = con.execute(q.order_by(broker_orders.c.placed_at.desc()).limit(limit)).all()
        return [dict(r._mapping, limit_price=num(r.limit_price), average_price=num(r.average_price), placed_at=iso(db_ts(r.placed_at)),
                     updated_at=iso(db_ts(r.updated_at))) for r in rows]

    def _insert_leg(self, con, run_id, f, now, segment, opened_by):
        con.execute(legs.insert().values(id=str(uuid4()), run_id=run_id, instrument_token=f['instrument_token'], tradingsymbol=f['tradingsymbol'],
                                         strike=f['strike'], option_type=f['option_type'], side=f['side'], lots=f['lots'], lot_size=f['lot_size'],
                                         quantity=f['quantity'], entry_price=f['price'], entry_basis=f['basis'], entry_at=now, status='OPEN',
                                         segment=segment, opened_by=opened_by, expiry=date.fromisoformat(f['expiry']) if f.get('expiry') else None,
                                         entry_charges=self.fill_charges(f['index'], f['side'], f['price'], f['quantity'], f['lot_size'])['total']))

    def apply(self, run_id, items, source='MANUAL'):
        """Close and/or open legs. Paper: every price is checked before anything is written, then one transaction.
        Real (the run's own mode): Kite orders BUY-first, and only what Kite actually filled is written."""
        if self.db is None:
            raise ExecutionError('EXECUTION_STORAGE_UNAVAILABLE', 503)
        if not items:
            raise ExecutionError('NO_ITEMS', 422)
        with self.lock:
            run = self.run(run_id)
            if run['status'] != 'OPEN':
                raise ExecutionError('RUN_CLOSED', 409)
            live = run['mode'] == 'LIVE'
            dynamic = run['strategy'] == 'DYNAMIC_LEG_CUTTING'
            if dynamic and live:
                with self.db.connect() as con:
                    unresolved = con.scalar(sa.select(broker_orders.c.id).where(
                        broker_orders.c.run_id == run_id, broker_orders.c.broker_order_id.is_not(None),
                        broker_orders.c.status.not_in(TERMINAL)).limit(1))
                if unresolved:
                    raise ExecutionError('DLC_BROKER_ORDER_UNRESOLVED', 409)
            by_id = {l['id']: l for l in run['legs']}
            closes, opens = [], []
            with self.market.lock:
                for it in items:
                    if it.get('close_leg_id'):
                        l = by_id.get(it['close_leg_id'])
                        if not l or l['status'] != 'OPEN':
                            raise ExecutionError('LEG_NOT_OPEN', 409, dict(leg_id=it['close_leg_id']))
                        q = self.exit_quote(l['instrument_token'])
                        if not q:
                            raw = self.quote(l['instrument_token'])
                            raise ExecutionError('QUOTE_NOT_LIVE', 409, dict(leg_id=l['id'], status=raw['data_status'] if raw else 'NOT_AVAILABLE'))
                        side = 'BUY' if l['side'] == 'SELL' else 'SELL'
                        part = int(it.get('lots') or 0)
                        qty = part * l['lot_size'] if 0 < part < l['lots'] else l['quantity']
                        price, basis = fill_price(side, q)
                        if q['data_status'] != 'LIVE':
                            basis = basis + '_' + q['data_status']
                        tick = float(self.market.contracts.get(l['instrument_token'], {}).get('tick_size') or 0.05)
                        closes.append(dict(leg=l, side=side, tradingsymbol=l['tradingsymbol'], quantity=qty, lot_size=l['lot_size'],
                                           price=price, basis=basis, limit=self.broker.limit_price(side, q, tick)))
                    else:
                        if it.get('action') not in ('BUY', 'SELL') or it.get('option_type') not in ('CE', 'PE'):
                            raise ExecutionError('INVALID_ITEM', 422)
                        exp = it.get('expiry') or run['expiry']
                        if exp != run['expiry'] and run['strategy'] != DIAGONAL:
                            raise ExecutionError('EXPIRY_MISMATCH', 422, dict(expiry=exp))
                        if run['strategy'] == DIAGONAL:
                            self.dd_check_open(run, it, exp)
                        opens.append(self._fill(run['index_symbol'], exp, it['action'], it['option_type'], it['strike'], int(it.get('lots') or run['config']['lots'])))
            if len({c['leg']['id'] for c in closes}) != len(closes):
                raise ExecutionError('DUPLICATE_LEG', 422)
            hedge_only = run['strategy'] == DIAGONAL and all(f['side'] == 'BUY' for f in opens)   # buying protection is always allowed
            if opens and not hedge_only and self.after(EXIT_SETTINGS['no_risk_after']):
                raise ExecutionError('RISK_CUTOFF', 409, dict(hint='Nothing that adds risk after 2:45 PM; closing legs is still allowed'))
            if dynamic:
                reductions = {c['leg']['id']: c['quantity'] for c in closes}
                remaining = [(l, l['quantity'] - reductions.get(l['id'], 0)) for l in run['legs']
                             if l['status'] == 'OPEN' and l['quantity'] > reductions.get(l['id'], 0)]
                flattening = not remaining and not opens
                if run['config'].get('dlc_flatten_source') and not flattening:
                    raise ExecutionError('DLC_EXIT_PENDING', 409)
                if dlc_unpaired_short(remaining + [(f, f['quantity']) for f in opens]):
                    if source.startswith('AUTO:') and not opens:
                        return self.close(run_id, source)
                    raise ExecutionError('DLC_UNPAIRED_SHORT', 409)
                if live and flattening and not run['config'].get('dlc_flatten_source'):
                    run['config']['dlc_flatten_source'] = source
                    self._update_run_config(run_id, run['config'])
            status, alert = 'FILLED', None
            margin_after = None
            if not live:
                margin_after = self._paper_margin_after(run, closes, opens)
            if live:
                if any(f['side'] == 'SELL' for f in opens):
                    aff = self.broker.affordability([dict(tradingsymbol=x['tradingsymbol'], side=x['side'], quantity=x['quantity'], price=x['limit']) for x in closes + opens])
                    if aff['status'] != 'OK':
                        raise ExecutionError(aff['status'], 409, aff)
                done = self._live(run_id, source, run['index_symbol'], closes + opens, len(closes))
                results, n = [r for _, r in done], len(closes)
                closes = [(c, r) for c, r in zip(closes, results[:n]) if r and r['filled_quantity'] > 0]
                opens = [self._filled(f, r) for f, r in zip(opens, results[n:]) if r and r['filled_quantity'] > 0]
                if not closes and not opens:
                    with self.db.begin() as con:
                        self.event(con, run_id, 'ALERT', dict(code='LIVE_NOT_FILLED', source=source, message='Kite did not fill any of the orders; nothing changed.',
                                                              orders=[self._brief(f, r) for f, r in done]), 'OPEN')
                    raise ExecutionError('LIVE_NOT_FILLED', 502, dict(orders=[self._brief(f, r) for f, r in done]))
                if any(not r or r['status'] != 'COMPLETE' for r in results):
                    status = 'INCOMPLETE'
                    alert = dict(code='LIVE_ADJUSTMENT_INCOMPLETE', source=source, message='Only part of this change filled at Kite. The table shows what is actually held.',
                                 orders=[self._brief(f, r) for f, r in done])
                closes = [(dict(c, price=r['average_price'], basis='KITE'), r['filled_quantity']) for c, r in closes]
            else:
                closes = [(c, c['quantity']) for c in closes]
            now = self.market.clock()
            segment = max(l['segment'] for l in run['legs']) + 1
            with self.db.begin() as con:
                for c, qty in closes:
                    l = c['leg']
                    exit_ch = self.fill_charges(run['index_symbol'], c['side'], c['price'], qty, l['lot_size'])['total']
                    if qty >= l['quantity']:
                        con.execute(legs.update().where(legs.c.id == l['id']).values(exit_price=c['price'], exit_basis=c['basis'], exit_at=now, status='CLOSED', closed_by=source,
                                                                                    exit_charges=exit_ch))
                    else:  # partial real close: the closed part becomes its own CLOSED leg (with its share of the entry charges), the rest stays open
                        left = l['quantity'] - qty
                        share = round((l['entry_charges'] or 0) * qty / l['quantity'], 2) if l['entry_charges'] is not None else None
                        con.execute(legs.update().where(legs.c.id == l['id']).values(quantity=left, lots=left // l['lot_size'],
                                                                                    entry_charges=None if share is None else round(l['entry_charges'] - share, 2)))
                        con.execute(legs.insert().values(id=str(uuid4()), run_id=run_id, instrument_token=l['instrument_token'], tradingsymbol=l['tradingsymbol'],
                                                         strike=l['strike'], option_type=l['option_type'], side=l['side'], lots=qty // l['lot_size'], lot_size=l['lot_size'],
                                                         quantity=qty, entry_price=l['entry_price'], entry_basis=l['entry_basis'], entry_at=stamp(l['entry_at']),
                                                         exit_price=c['price'], exit_basis=c['basis'], exit_at=now, status='CLOSED', segment=l['segment'],
                                                         opened_by=l['opened_by'], closed_by=source, entry_charges=share, exit_charges=exit_ch,
                                                         expiry=date.fromisoformat(l['expiry']) if l.get('expiry') else None))
                for f in opens:
                    self._insert_leg(con, run_id, f, now, segment, source)
                if opens or any(c['leg']['side'] == 'SELL' for c, _ in closes):
                    con.execute(legs.update().where(legs.c.run_id == run_id, legs.c.status == 'OPEN').values(segment=segment))
                kind = 'ADJUSTMENT' if opens or source.startswith(('AUTO:', 'SUGGESTION:')) else 'CLOSE_LEGS'
                self.event(con, run_id, kind, dict(
                    message='%s%s: %d closed, %d opened' % ('Real · ' if live else '', source, len(closes), len(opens)), source=source, mode=run['mode'],
                    closed=[dict(tradingsymbol=c['tradingsymbol'], side=c['leg']['side'], quantity=q, price=c['price'], basis=c['basis']) for c, q in closes],
                    opened=[dict(tradingsymbol=f['tradingsymbol'], side=f['side'], quantity=f['quantity'], price=f['price'], basis=f['basis']) for f in opens]),
                    status, now)
                if alert:
                    self.event(con, run_id, 'ALERT', alert, 'OPEN', now)
                if margin_after is not None:
                    con.execute(runs.update().where(runs.c.id == run_id).values(config=dict(run['config'], margin_blocked=margin_after)))
            self._close_if_done(run_id, now, source)
            self.refresh_tokens()
        return self.run(run_id)

    def _close_if_done(self, run_id, now, source):
        run = self.run(run_id)
        if not all(l['status'] == 'CLOSED' for l in run['legs']):
            return
        realized = sum(leg_pnl(l, None)[1] for l in run['legs'])
        paid = run['charges_rupees']
        with self.db.begin() as con:
            con.execute(runs.update().where(runs.c.id == run_id).values(status='CLOSED', closed_at=now, realized_pnl=realized,
                                                                        config=dict(run['config'], margin_blocked=0)))
            self.event(con, run_id, 'CLOSED', dict(message='Position closed', realized_rupees=round(realized, 2), charges_rupees=paid,
                                                   net_rupees=round(realized - paid, 2), source=source), 'FILLED', now)
        with self.db.begin() as con:  # a question about a position that no longer exists is withdrawn
            con.execute(events.update().where(events.c.run_id == run_id, events.c.kind == 'ACTION', events.c.status == 'PENDING').values(status='EXPIRED'))
        self.samples.pop(run_id, None)
        st = self.xstate.pop(run_id, None)
        if st is not None:
            self.watch_tokens = {s['token'] for x in self.xstate.values() for s in (x.get('legs') or {}).values() if s.get('state') == 'OUT' and s.get('token')}

    # ------------------------------------------------------------ expiry
    def expiry_close(self, index, day):
        """Official index close of `day` (the cash-settlement reference): stored session bar, else verified history."""
        reg = self.regime
        if reg is None:
            return None
        try:
            for b in reg.bars():
                if b['index_symbol'] == index and str(b['session_date']) == str(day) and b.get('close_status') == 'OFFICIAL' and b.get('close'):
                    return float(b['close']), 'SESSION_BAR_OFFICIAL'
            v = reg.verified_close(index, str(day)) if hasattr(reg, 'verified_close') else None
            return (float(v), 'VERIFIED_HISTORY') if v is not None else None
        except Exception:
            return None

    def settle_if_expired(self, run):
        """Legs still open after their expiry day are cash-settled at intrinsic value against the official index close of
        that day. A run can hold legs of two expiries (double diagonal): the weekly legs settle and the run goes on.
        Returns True when the run closed, or when every open leg is expired and waits for its official close."""
        today = self.market.clock().astimezone(IST).date()
        due = {}
        for l in run['legs']:
            if l['status'] == 'OPEN' and date.fromisoformat(str(l['expiry'] or run['expiry'])) < today:
                due.setdefault(date.fromisoformat(str(l['expiry'] or run['expiry'])), []).append(l)
        if not due:
            return False
        waiting, last = False, None
        with self.lock:
            for expiry, ls in sorted(due.items()):
                close = self.expiry_close(run['index_symbol'], expiry)
                if close is None:
                    waiting = True
                    code = 'EXPIRY_UNSETTLED' if expiry == date.fromisoformat(str(run['expiry'])) else 'EXPIRY_UNSETTLED_%s' % expiry
                    if not any(e['kind'] == 'ALERT' and e.get('code') == code for e in self.events_for(run['id'])):
                        with self.db.begin() as con:
                            self.event(con, run['id'], 'ALERT', dict(code=code, message='Legs expired on %s; waiting for the official index close to settle them.' % expiry), 'OPEN')
                    continue
                spot, source = close
                at = datetime.combine(expiry, datetime.min.time(), IST).replace(hour=15, minute=30).astimezone(timezone.utc)
                last = at
                with self.db.begin() as con:
                    for l in ls:
                        intrinsic = max(0.0, spot - l['strike']) if l['option_type'] == 'CE' else max(0.0, l['strike'] - spot)
                        # Exercise of an in-the-money long option pays STT on the intrinsic value; no brokerage on settlement.
                        stt = round(self.rates.get('stt_exercise_pct', 0.125) / 100 * intrinsic * l['quantity'], 2) if l['side'] == 'BUY' and intrinsic > 0 else 0.0
                        con.execute(legs.update().where(legs.c.id == l['id']).values(exit_price=round(intrinsic, 2), exit_basis='EXPIRY_SETTLEMENT', exit_at=at,
                                                                                    status='CLOSED', closed_by='EXPIRY', exit_charges=stt))
                    self.event(con, run['id'], 'ADJUSTMENT', dict(message='Settled at expiry %s: index close %.2f (%s)' % (expiry, spot, source.replace('_', ' ').lower()),
                                                                 source='EXPIRY', index_close=spot, close_source=source, expiry=str(expiry)), 'FILLED', at)
            if last is not None:
                self._close_if_done(run['id'], last, 'EXPIRY')
                self.refresh_tokens()
        after = self.run(run['id'])
        if after['status'] == 'CLOSED':
            return True
        return waiting and all(date.fromisoformat(str(l['expiry'])) < today for l in after['legs'] if l['status'] == 'OPEN')

    def _paper_margin_after(self, run, closes, opens):
        """Kite margin of the legs a paper run would hold after this change. Adding a short must fit the paper account
        (this run's own blocked margin is freed first); exits are never blocked, and keep the old figure if Kite is down."""
        closing = {c['leg']['id'] for c in closes}
        held = [dict(tradingsymbol=l['tradingsymbol'], side=l['side'], quantity=l['quantity'], price=l['entry_price'])
                for l in run['legs'] if l['status'] == 'OPEN' and l['id'] not in closing]
        held += [dict(tradingsymbol=f['tradingsymbol'], side=f['side'], quantity=f['quantity'], price=f['limit'] or f['price']) for f in opens]
        before = float((run['config'] or {}).get('margin_blocked') or 0)
        if not held:
            return 0.0
        adds_short = any(f['side'] == 'SELL' for f in opens)
        available = self.paper_account()['available_rupees'] + before
        aff = self.broker.paper_affordability(held, available)
        if aff['status'] == 'OK':
            return aff['margin']['required_rupees']
        if adds_short:
            raise ExecutionError(aff['status'], 409, aff)
        m = aff.get('margin') or {}
        return m.get('required_rupees') if m.get('status') == 'OK' else before

    def close(self, run_id, source='MANUAL_CLOSE_ALL'):
        run = self.run(run_id)
        if run['status'] != 'OPEN':
            raise ExecutionError('RUN_CLOSED', 409)
        return self.apply(run_id, [dict(close_leg_id=l['id']) for l in run['legs'] if l['status'] == 'OPEN'], source)

    def set_mode(self, run_id, adjust_mode, patterns=None, max_loss=None):
        if adjust_mode not in ADJUST_MODES:
            raise ExecutionError('INVALID_MODE', 422)
        with self.lock:
            run = self.run(run_id)
            if run['strategy'] == DLC:
                adjust_mode, patterns, max_loss = 'MANUAL', [], DLC_MAX_LOSS
            if adjust_mode != 'MANUAL' and run['strategy'] != 'POINT_TRACKER':
                raise ExecutionError('AUTO_ONLY_FOR_DYNAMIC_LEG_CUTTING', 422)
            if adjust_mode == 'AUTO' and run['mode'] == 'LIVE' and not self.broker.full_auto:
                raise ExecutionError('LIVE_FULL_AUTO_DISABLED', 422, dict(hint='Use AUTO_CONFIRM, or set EXEC_LIVE_FULL_AUTO=true on the server'))
            cfg = dict(run['config'], adjust_mode=adjust_mode)
            if patterns is not None:
                cfg['patterns'] = [p for p in patterns if p in PATTERNS]
            if max_loss is not None:
                cfg['max_loss'] = float(max_loss)
            with self.db.begin() as con:
                con.execute(runs.update().where(runs.c.id == run_id).values(config=cfg))
                self.event(con, run_id, 'MODE', dict(message='Adjustment mode %s' % adjust_mode, adjust_mode=adjust_mode, patterns=cfg.get('patterns'),
                                                     max_loss=cfg.get('max_loss')), 'SET')
        return self.run(run_id)

    def resolve_action(self, run_id, action_id, accept):
        with self.lock:
            with self.db.connect() as con:
                row = con.execute(sa.select(events).where(events.c.id == action_id, events.c.run_id == run_id, events.c.kind == 'ACTION')).first()
            if not row or row.status != 'PENDING':
                raise ExecutionError('ACTION_NOT_PENDING', 409)
            if self.run(run_id)['strategy'] == DLC:
                raise ExecutionError('ACTION_NOT_PENDING', 409)
            status = 'REJECTED'
            if row.record.get('confirm_loss'):
                run = self.run(run_id)
                if accept:
                    with self.db.begin() as con:
                        con.execute(events.update().where(events.c.id == action_id).values(status='APPLIED'))
                    if run['status'] == 'OPEN':
                        self.close(run_id, 'EXIT:' + row.record.get('code', 'RISK') + '_CONFIRMED')
                    return self.run(run_id)
                st = self.xs(run)
                st['hold'] = dict(code=row.record.get('code'), at=self.market.clock().timestamp(), net=row.record.get('net_rupees'))
                self.save_xs(run_id)
                with self.db.begin() as con:
                    con.execute(events.update().where(events.c.id == action_id).values(status='REJECTED'))
                    self.event(con, run_id, 'NOTE', dict(message='You chose Hold: %s' % row.record.get('reason', ''), hold=True, code=row.record.get('code'),
                                                            net_rupees=row.record.get('net_rupees')), 'INFO')
                return self.run(run_id)
            if accept:
                self.apply(run_id, row.record['items'], 'AUTO:' + row.record['pattern'])
                status = 'APPLIED'
            with self.db.begin() as con:
                con.execute(events.update().where(events.c.id == action_id).values(status=status))
        return self.run(run_id)

    # ------------------------------------------------------------ minute supervision
    def mark(self, run, minute):
        v = self.view(run)
        shorts = {l['option_type']: l for l in v['legs'] if l['status'] == 'OPEN' and l['side'] == 'SELL'}
        ce, pe = shorts.get('CE'), shorts.get('PE')
        live = ce and pe and ce['quote_status'] == 'LIVE' and pe['quote_status'] == 'LIVE' and v['spot_status'] == 'LIVE'
        seg = max((l['segment'] for l in v['legs'] if l['status'] == 'OPEN'), default=0)
        record = dict(spot=v['spot'], pnl_rupees=v['totals']['pnl_rupees'], net_rupees=v['totals']['net_pnl_rupees'], status='VALID' if live else 'INVALID', basis='FIXED_STRIKE')
        if ce and pe:
            strike = ce['strike'] if ce['strike'] == pe['strike'] else (ce['strike'] + pe['strike']) / 2
            record.update(strike=strike, ce_ltp=ce['ltp'], pe_ltp=pe['ltp'])
            if live:
                record.update(straddle_points=ce['ltp'] + pe['ltp'], straddle_pct_spot=100 * (ce['ltp'] + pe['ltp']) / v['spot'])
        try:
            with self.db.begin() as con:
                con.execute(marks.insert().values(id=str(uuid4()), run_id=run['id'], minute=minute, segment=seg, record=record))
        except sa.exc.IntegrityError:
            pass
        return v

    def supervise(self, run_id):
        """Run the configured max-loss stop for strategies with a configurable stop."""
        run = self.run(run_id)
        if run['status'] != 'OPEN' or run['strategy'] == DLC:
            return
        cfg, now = run['config'], self.market.clock()
        pnl = self.view(run)['totals']['net_pnl_rupees']  # after charges paid and estimated exit charges
        if cfg.get('max_loss') and pnl is not None and pnl <= -float(cfg['max_loss']):
            # hard exit in every mode, even at a loss (plan v2)
            self.hard_close(run, 'STOP_LOSS', now, 'Net P&L %.0f reached the max loss %.0f' % (pnl, float(cfg['max_loss'])))

    def status(self):
        return dict(engine_version=ENGINE_VERSION, mode=self.mode, live_orders='ENABLED_ON_SERVER' if self.broker.enabled else 'DISABLED_ON_SERVER', open_tokens=len(self.open_tokens),
                    last_minute=iso(self.last_minute) if self.last_minute else None, error_code=self.error_code,
                    daily_loss_limit=self.daily_loss_limit, max_open_runs=self.max_open_runs,
                    square_off_worker_running=bool(self.square_off_worker and self.square_off_worker.is_alive()))
