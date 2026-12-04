"""Exit supervision for open runs (plan v2): a fast lane every few seconds and a minute lane.

Fast lane (every SETTINGS['fast_seconds'] of market clock):
  1. 15:15 IST square-off                      hard: closes on its own, profit or loss
  2. Max-loss stop on net P&L                  hard
  3. Trailing profit floor and position triggers for eligible strategies
Minute lane: exit risk score, profit target, half booking and danger exit for eligible strategies.
Dynamic Cutter uses a fixed position loss threshold, a whole-position profit trail and scheduled square-off.

A soft exit that would book a net loss is never sent on its own: it becomes a pending confirmation (the popup).
"""
import time
import sqlalchemy as sa
from collections import deque
from datetime import datetime, timedelta
from backend.exit_engine import (SETTINGS, achievable_rupees, breakeven_crossed, curves, cushion_used, exit_score, leg_reversal, leg_threat,
                                 settle_score, tape_signals, trail)
from backend.market_calendar import IST
from backend.market_data import stamp

STRADDLES = ('PLAIN_STRADDLE', 'DYNAMIC_LEG_CUTTING', 'POINT_TRACKER', 'PROGRESSIVE_BOUNDARY_STRADDLE')
DLC = 'DYNAMIC_LEG_CUTTING'
DLC_MAX_LOSS = 10_000
KINDS = ('CE', 'PE')
SPOT_KEEP = 900           # seconds of fast-lane samples kept per run
RETRY_SECONDS = 15        # a failed exit is retried after this
PBS_RETRY_SECONDS = 3     # PBS boundary breach retries faster
ENGINE_CUT_SOURCES = ('LEG:', 'AUTO:LEG_CUT')


def ts(dt):
    return dt.timestamp()


def dlc_unpaired_short(positions):
    """A lone net short must have a same-expiry long option of the same type."""
    by_expiry = {}
    for leg, quantity in positions:
        side = by_expiry.setdefault(leg['expiry'], {'BUY': dict(CE=0, PE=0), 'SELL': dict(CE=0, PE=0)})
        side[leg['side']][leg['option_type']] += quantity
    return any((shorts['CE'] == 0 and shorts['PE'] > longs['PE']) or
               (shorts['PE'] == 0 and shorts['CE'] > longs['CE'])
               for longs, shorts in ((s['BUY'], s['SELL']) for s in by_expiry.values()))


class ExitSupervisor:
    def _xinit(self):
        self.xstate = {}          # run_id -> persisted exit state (also saved in run config['exit'])
        self.samples = {}         # run_id -> deque[(ts, short premium sum, {leg_id: ltp}, spot)]
        self.tape = {}            # index -> {minute datetime: candle}
        self.tape_day = {}
        self.retry_at = {}
        self.last_fast = None
        self.watch_tokens = set()  # contracts of legs that were cut and may be sold again

    # ------------------------------------------------------------ helpers
    def _local(self, now=None):
        return (now or self.market.clock()).astimezone(IST)

    def session_open(self, now=None):
        try:
            return self.market.calendar.state(now or self.market.clock())[0]
        except Exception:
            return False

    def after(self, t, now=None):
        return self._local(now).time().replace(tzinfo=None) >= t

    def xs(self, run):
        st = self.xstate.get(run['id'])
        if st is None:
            st = dict(run['config'].get('exit') or {})
            st.setdefault('legs', {})
            self.xstate[run['id']] = st
        return st

    def save_xs(self, run_id):
        st = self.xstate.get(run_id)
        if st is None or self.db is None:
            return
        from backend.execution_storage import runs
        with self.db.begin() as con:
            row = con.execute(runs.select().where(runs.c.id == run_id)).first()
            if row is None:
                return
            con.execute(runs.update().where(runs.c.id == run_id).values(config=dict(row.config or {}, exit=st)))

    def _due(self, key, now):
        return ts(now) >= self.retry_at.get(key, 0)

    def _failed(self, key, now, retry_seconds=RETRY_SECONDS):
        self.retry_at[key] = ts(now) + retry_seconds

    def _alert_once(self, run_id, code, message, **extra):
        evs = self.events_for(run_id)
        if any(e['kind'] == 'ALERT' and e.get('code') == code for e in evs):
            return
        with self.db.begin() as con:
            self.event(con, run_id, 'ALERT', dict(code=code, message=message, **extra), 'OPEN')

    def _note(self, run_id, kind, message, **extra):
        with self.db.begin() as con:
            self.event(con, run_id, kind, dict(message=message, **extra), 'INFO')

    def credit_points(self, run):
        entry = [l for l in run['legs'] if l['opened_by'] == 'ENTRY']
        if not entry:
            return None
        q = min(l['quantity'] for l in entry) or 1
        return sum(l['entry_price'] * (l['quantity'] / q) * (1 if l['side'] == 'SELL' else -1) for l in entry)

    def info_for(self, run):
        return self.tracked_info(run['index_symbol'], run['expiry']) or self.listed_info(run['index_symbol'], run['expiry']) or {}

    def regime_now(self, index):
        if self.regime is None:
            return None
        try:
            with self.regime.lock:
                a = self.regime.latest.get((index, 'INTRADAY_2_4H'))
            return {k: a.get(k) for k in ('direction', 'conviction', 'volatility_trend')} if a else None
        except Exception:
            return None

    def ind_raw(self, index):
        ind = self.market.extensions.get('indicators')
        try:
            return ind.raw(index) if ind is not None else {}
        except Exception:
            return {}

    # ------------------------------------------------------------ one-minute index tape
    def _tape_sample(self, index, now):
        local = self._local(now)
        day = local.date()
        if self.tape_day.get(index) != day:
            self.tape[index], self.tape_day[index] = {}, day
            try:
                for t, price in (self.regime.spot_path(index, day) if self.regime is not None else []):
                    k = t.replace(second=0, microsecond=0)
                    self.tape[index][k] = dict(time=k, open=price, high=price, low=price, close=price)
            except Exception:
                pass
        with self.market.lock:
            q = self.quote(self.market.spots.get(index))
        if not q or q['data_status'] != 'LIVE':
            return
        k = now.replace(second=0, microsecond=0)
        c = self.tape[index].get(k)
        p = q['ltp']
        if c is None:
            self.tape[index][k] = dict(time=k, open=p, high=p, low=p, close=p)
        else:
            c['high'], c['low'], c['close'] = max(c['high'], p), min(c['low'], p), p

    def tape_now(self, index, now):
        cur = now.replace(second=0, microsecond=0)
        done = [c for k, c in sorted((self.tape.get(index) or {}).items()) if k < cur]
        return tape_signals(done)

    # ------------------------------------------------------------ daily square-off
    def square_off_due(self, run, now):
        if run['strategy'] == 'DOUBLE_DIAGONAL':
            return False
        return self.after(SETTINGS['square_off'], now) or stamp(run['opened_at']).astimezone(IST).date() < self._local(now).date()

    def square_off_cycle(self, now):
        if self.db is None or not self.session_open(now):
            return
        # Before the cutoff, only look for a missed square-off from a prior session.
        until = None if self.after(SETTINGS['square_off'], now) else datetime.combine(self._local(now).date(), datetime.min.time(), IST)
        with self.lock:
            for run in self.load_runs('OPEN', limit=None, until=until):
                if not self.square_off_due(run, now):
                    continue
                try:
                    if self.settle_if_expired(run):
                        continue
                    self.hard_close(run, 'SQUARE_OFF', now, 'Scheduled 15:15 IST square-off')
                    if self.after(SETTINGS['flat_by'], now) and self.run(run['id'])['status'] == 'OPEN':
                        self._alert_once(run['id'], 'NOT_FLAT_BY_1520', 'Still open after 15:20 IST. Square-off will keep retrying.')
                except Exception as exc:
                    self.error_code = 'EXIT_' + getattr(exc, 'code', type(exc).__name__.upper())

    # ------------------------------------------------------------ cycle entry points
    def fast_cycle(self, now):
        if self.last_fast is not None and (now - self.last_fast).total_seconds() < SETTINGS['fast_seconds']:
            return
        self.last_fast = now
        runs_open = self.load_runs('OPEN')
        for index in {r['index_symbol'] for r in runs_open}:
            self._tape_sample(index, now)
        session_live = self.session_open(now)
        # Keep checking the overnight strategy's expiry rules after the cutoff.
        square_off_due = self.after(SETTINGS['square_off'], now)
        if not session_live and not square_off_due:
            return
        for run in runs_open:
            try:
                self.fast(run, now)
            except Exception as exc:  # one run's failure never stops the others
                self.error_code = 'EXIT_' + getattr(exc, 'code', type(exc).__name__.upper())

    def fast(self, run, now):
        if run['status'] != 'OPEN' or self.square_off_due(run, now) or not any(l['status'] == 'OPEN' for l in run['legs']):
            return
        if run['strategy'] == DLC:
            pending = run['config'].get('dlc_flatten_source')
            if pending or dlc_unpaired_short((l, l['quantity']) for l in run['legs'] if l['status'] == 'OPEN'):
                self.hard_close(run, pending or 'DLC_UNPAIRED_SHORT', now, 'Dynamic Cutter closing remaining exposure')
            else:
                view = self.view(run)
                net = view['totals']['net_pnl_rupees']
                if net is not None and net < -DLC_MAX_LOSS:
                    self.hard_close(run, 'STOP_LOSS', now, f'Net loss ₹{-net:,.2f} exceeded ₹{DLC_MAX_LOSS:,}')
                elif net is not None and net > 0 and all(leg['quote_status'] == 'LIVE' for leg in view['legs'] if leg['status'] == 'OPEN'):
                    self.dlc_profit_trail(run, now, net, view['totals']['est_exit_charges_rupees'])
            return
        rid, cfg, st = run['id'], run['config'], self.xs(run)
        v = self.view(run)
        net = v['totals']['net_pnl_rupees']
        local = self._local(now)
        self._sample(run, v, now)
        if run['strategy'] == 'DOUBLE_DIAGONAL':      # held overnight: its own hard rules (expiring legs, stops, overnight limit)
            self.dd_fast(run, v, now)
            return
        # 2. max loss
        if cfg.get('max_loss') and net is not None and net <= -float(cfg['max_loss']):
            self.hard_close(run, 'STOP_LOSS', now, 'Net P&L %.0f reached the max loss %.0f' % (net, float(cfg['max_loss'])))
            return
        if run['strategy'] == 'POINT_TRACKER':
            return
        # PBS: boundary breach hard exit
        if run['strategy'] == 'PROGRESSIVE_BOUNDARY_STRADDLE':
            pbs = cfg.get('pbs_state')
            if pbs and v.get('spot'):
                from backend.pbs_engine import boundary_breach as pbs_breach
                breach = pbs_breach(pbs, v['spot'])
                if breach:
                    self.hard_close(run, 'PBS_BOUNDARY_BREACH', now,
                                    '%s boundary breached: spot %.1f vs %s limit %.1f' % (breach, v['spot'], breach.lower(), pbs[breach.lower()]),
                                    retry_seconds=PBS_RETRY_SECONDS)
            return
        # pending loss confirmation that has turned profitable closes on its own
        pend = self.pending_confirm(rid)
        if pend and net is not None and net >= 0:
            self._resolve_pending(pend, 'SUPERSEDED')
            self.soft_exit(run, v, now, pend.get('code', 'RISK'), pend.get('reason', 'Exit signal') + ' (now in profit)')
            return
        # Trailing floor
        buffer = max(SETTINGS['floor_buffer_min'], SETTINGS['floor_buffer_mult'] * (v['totals']['est_exit_charges_rupees'] or 0))
        _, gb = curves(run['strategy'], st.get('score_eff') or 0)
        if trail(st, net, gb, buffer):
            self.soft_exit(run, v, now, 'TRAIL', 'Profit fell through the trailing floor ₹%.0f (peak ₹%.0f)' % (st['floor'], st['peak']))
            return
        # 6. instant position triggers
        if run['strategy'] in ('PLAIN_STRADDLE', 'IRON_CONDOR'):
            reason = self.position_trigger(run, v, now, st)
            if reason and (run['strategy'] == 'PLAIN_STRADDLE' or (net is not None and net > 0)):
                self.soft_exit(run, v, now, 'TRIGGER', reason)

    def _sample(self, run, v, now):
        shorts = [l for l in v['legs'] if l['status'] == 'OPEN' and l['side'] == 'SELL']
        d = self.samples.setdefault(run['id'], deque())
        if shorts and all(l['ltp'] is not None for l in shorts):
            d.append((ts(now), sum(l['ltp'] for l in shorts), {l['id']: l['ltp'] for l in v['legs'] if l['status'] == 'OPEN'}, v['spot'],
                      tuple(sorted(l['id'] for l in shorts))))
        while d and d[0][0] < ts(now) - SPOT_KEEP:
            d.popleft()

    def _window(self, run_id, now, seconds):
        return [s for s in self.samples.get(run_id, ()) if s[0] >= ts(now) - seconds]

    def premium_change(self, run_id, now, seconds):
        """% change of the short premium against `seconds` ago, only across samples of the same set of short legs."""
        d = list(self.samples.get(run_id, ()))
        if not d:
            return None
        cur = d[-1]
        old = next((s for s in d if s[0] >= ts(now) - seconds - 30 and s[4] == cur[4]), None)
        if old is None or old[0] > ts(now) - seconds + 60 or not old[1]:
            return None
        return 100 * (cur[1] / old[1] - 1)

    def leg_momentum(self, run_id, seconds=120):
        """Per-leg % movement relative to NIFTY over the last `seconds` of samples.

        Returns {leg_id: pct, ..., '_total': combined_pct, '_premium_change': pts} or {}.
        Sign is P&L-oriented: positive = making money, negative = losing money.
        For SELL legs: premium going down = positive (you sold high, it's cheaper now).
        """
        d = list(self.samples.get(run_id, ()))
        if len(d) < 2:
            return {}
        now_ts = d[-1][0]
        window = [s for s in d if s[0] >= now_ts - seconds]
        if len(window) < 2:
            return {}
        oldest, latest = window[0], window[-1]
        nifty_change = latest[3] - oldest[3]
        if abs(nifty_change) < 0.5:
            return {}
        result = {}
        total_leg_change = 0.0
        leg_count = 0
        old_prices, cur_prices = oldest[2], latest[2]
        for leg_id in cur_prices:
            if leg_id in old_prices and cur_prices[leg_id] is not None and old_prices[leg_id] is not None:
                leg_change = cur_prices[leg_id] - old_prices[leg_id]
                pct = round(100 * leg_change / abs(nifty_change), 1)
                result[leg_id] = pct
                total_leg_change += leg_change
                leg_count += 1
        if leg_count:
            result['_total'] = round(100 * total_leg_change / abs(nifty_change), 1)
            result['_nifty_change'] = round(nifty_change, 1)
            result['_premium_change'] = round(total_leg_change, 2)
            result['_samples'] = len(window)
            result['_old_prices'] = old_prices
            result['_cur_prices'] = cur_prices
        return result

    def position_trigger(self, run, v, now, st):
        win = [s for s in self._window(run['id'], now, SETTINGS['spike_seconds'])]
        if win and win[-1][1] and all(s[4] == win[-1][4] for s in win):
            low = min(s[1] for s in win)
            if low and 100 * (win[-1][1] / low - 1) >= SETTINGS['spike_pct']:
                return 'Short premium jumped %.1f%% within 3 minutes' % (100 * (win[-1][1] / low - 1))
        shorts = {l['option_type']: l['strike'] for l in v['legs'] if l['status'] == 'OPEN' and l['side'] == 'SELL'}
        crossed, side = breakeven_crossed(v['spot'], shorts, self.credit_points(run))
        if crossed:
            return 'Spot crossed the %s-side breakeven' % ('upper' if side == 'CE' else 'lower')
        hot = st.get('hot') or {}
        if hot.get('SUDDEN_MOVE'):
            return 'Sudden move (%s)' % hot['SUDDEN_MOVE'].lower()
        if hot.get('GAMMA_SQUEEZE') == 'CRITICAL':
            return 'Gamma squeeze breaking with rising volatility'
        return None

    # ------------------------------------------------------------ exits
    def hard_close(self, run, source, now, reason, retry_seconds=RETRY_SECONDS):
        key = (run['id'], source)
        if not self._due(key, now):
            return
        try:
            with self.lock:
                current = self.run(run['id'])
                if current['status'] != 'OPEN':
                    return
                if run['strategy'] == 'DYNAMIC_LEG_CUTTING' and not current['config'].get('dlc_flatten_source'):
                    self._update_run_config(run['id'], dict(current['config'], dlc_flatten_source=source))
                closed = self.close(run['id'], source)
            if (source == 'SQUARE_OFF' or run['strategy'] == 'DYNAMIC_LEG_CUTTING') and closed['status'] != 'CLOSED':
                self._failed(key, now, retry_seconds)
                self._alert_once(run['id'], 'EXIT_PARTIAL_' + source, 'Only part of the exit filled. Checking the remaining quantity.')
                return
            self._note(run['id'], 'EXIT', reason, code=source, rule='HARD')
        except Exception as exc:
            self._failed(key, now, retry_seconds)
            self._alert_once(run['id'], 'EXIT_FAILED_' + source, '%s could not complete: %s. Retrying every %d s.' % (reason, getattr(exc, 'code', type(exc).__name__), retry_seconds))
            raise

    def pending_confirm(self, run_id):
        return next((e for e in self.events_for(run_id) if e['kind'] == 'ACTION' and e['status'] == 'PENDING' and e.get('confirm_loss')), None)

    def _resolve_pending(self, e, status):
        from backend.execution_storage import events
        with self.db.begin() as con:
            con.execute(events.update().where(events.c.id == e['id']).values(status=status))

    def soft_exit(self, run, v, now, code, reason):
        """Close the whole position: on its own when net >= 0, otherwise ask (popup) and wait."""
        rid, st = run['id'], self.xs(run)
        net = v['totals']['net_pnl_rupees']
        key = (rid, 'SOFT')
        if not self._due(key, now):
            return
        if net is not None and net >= 0:
            try:
                self.close(rid, 'EXIT:' + code)
                self._note(rid, 'EXIT', reason, code=code, rule='PROFIT' if net > 0 else 'FLAT', net_rupees=net, score=st.get('score_eff'))
            except Exception:
                self._failed(key, now)
                raise
            return
        if self.pending_confirm(rid):
            return
        hold = st.get('hold')
        if hold and hold.get('code') == code and ts(now) - hold['at'] < SETTINGS['hold_reask_seconds'] and \
                (net is None or hold.get('net') is None or net > hold['net'] * (1 + SETTINGS['hold_reask_worse'])):
            return
        record = dict(pattern='EXIT_' + code, code=code, confirm_loss=True, reason=reason, title='Close the whole position at a loss?',
                      message='%s · net %s' % (reason, 'unknown' if net is None else '₹%.0f' % net), net_rupees=net, score=st.get('score_eff'),
                      items=[dict(close_leg_id=l['id']) for l in run['legs'] if l['status'] == 'OPEN'], est_net_cash_rupees=None)
        with self.db.begin() as con:
            self.event(con, rid, 'ACTION', record, 'PENDING')

    # ------------------------------------------------------------ leg engine
    def dlc_profit_trail(self, run, now, net, exit_charges):
        """Book the whole position on a greater-than-40% giveback while net is positive."""
        with self.lock:
            state = self.xs(run)
            tracking = state.setdefault('dlc_trail', {})
            previous = tracking.get('peak'), tracking.get('floor')
            buffer = max(SETTINGS['dlc_floor_buffer_min'], SETTINGS['floor_buffer_mult'] * (exit_charges or 0))
            hit = trail(tracking, net, SETTINGS['dlc_giveback_min'], 0 if tracking.get('floor') else buffer)
            floor = tracking.get('floor')
            if floor and (tracking['peak'], floor) != previous:
                self.save_xs(run['id'])
            if hit and 0 < net < floor:
                self.hard_close(run, 'EXIT:TRAIL', now,
                                f'Net profit ₹{net:,.2f} fell more than 40% from peak ₹{tracking["peak"]:,.2f}')

    def dlc_observe(self, run, now, view):
        """Update one-minute leg advisories without submitting or preparing orders."""
        if run['config'].get('dlc_flatten_source') or dlc_unpaired_short(
                (leg, leg['quantity']) for leg in run['legs'] if leg['status'] == 'OPEN'):
            return
        index = run['index_symbol']
        tape, regime, vwap = self.tape_now(index, now), self.regime_now(index), self.ind_raw(index).get('vwap')
        patterns = self.analysis(run).get('patterns') or []
        pattern_names = [pattern['pattern'] for pattern in patterns]
        losing_leg = next(((pattern.get('signals') or {}).get('losing_leg') for pattern in patterns
                           if pattern['pattern'] == 'GRADUAL_DRIFT'), None)
        with self.lock:
            state = self.xs(run)
            observation = ts(now.replace(second=0, microsecond=0))
            previous = state.get('dlc_signal_minute')
            if previous == observation:
                return
            consecutive = previous is not None and observation - previous == 60
            state['dlc_signal_minute'] = observation
            self.leg_states(run, state, observe_closed=True)
            spot = view['spot'] if view['spot_status'] == 'LIVE' else None
            by_id = {leg['id']: leg for leg in view['legs']}
            for kind, leg in state['legs'].items():
                if leg['state'] == 'HELD':
                    quote = by_id.get(leg['leg_id']) or {}
                    live = spot is not None and quote.get('quote_status') == 'LIVE' and quote.get('ltp') is not None
                    score, items = leg_threat(kind, leg['strike'], leg['entry'], quote['ltp'], spot, vwap,
                                              tape.get('last_close'), tape, regime, pattern_names, losing_leg) if live else (None, [])
                    reads = (leg.get('reads', 0) if consecutive else 0) + 1 if score is not None and score >= SETTINGS['leg_cut_score'] else 0
                    leg.update(threat=score, threat_items=items, reads=reads, ltp=quote.get('ltp') if live else None,
                               last_spot=spot if spot is not None else leg.get('last_spot'))
                elif leg['state'] == 'OUT':
                    self._track_out(kind, leg, dict(spot=spot))
                    with self.market.lock:
                        quote = self.quote(leg.get('token')) or {}
                    live = spot is not None and quote.get('data_status') == 'LIVE' and quote.get('ltp') is not None
                    score, items = leg_reversal(kind, leg['strike'], leg.get('cut_spot'), leg.get('extreme'), spot,
                                                quote['ltp'], leg.get('ltp_high'), tape, regime) if live else (None, [])
                    closes = (leg.get('closes', 0) if consecutive else 0) + 1 if score is not None and score >= SETTINGS['reentry_score'] else 0
                    blocked = self.dlc_reentry_block(leg, now, view['totals']['net_pnl_rupees'], live)
                    leg.update(reversal=score, reversal_items=items, closes=closes, reentry_blocked=blocked)
            self.save_xs(run['id'])

    def dlc_reentry_block(self, leg, now, net, live):
        if self.after(SETTINGS['no_risk_after'], now):
            return 'Past the 14:45 IST entry cutoff'
        if leg.get('reentries', 0) >= SETTINGS['max_reentries']:
            return 'Two re-entries already recorded'
        if leg.get('no_reentry'):
            return 'Prior sudden-move stop blocked re-entry'
        if not live or net is None:
            return 'Waiting for live spot and leg prices'
        if net <= -SETTINGS['reentry_max_loss_frac'] * DLC_MAX_LOSS:
            return 'Position has lost ₹7,000 or more'
        return None

    def leg_states(self, run, st, *, observe_closed=False):
        """Bring per-leg state in line with the legs actually held (cuts and re-entries may come from confirmations)."""
        legs = st.setdefault('legs', {})
        changed = False
        for k in KINDS:
            held = [l for l in run['legs'] if l['status'] == 'OPEN' and l['side'] == 'SELL' and l['option_type'] == k]
            s = legs.get(k)
            if held:
                l = held[0]
                if s is None or s.get('state') != 'HELD' or s.get('leg_id') != l['id']:
                    re = s is not None and s.get('state') == 'OUT'
                    legs[k] = dict(state='HELD', leg_id=l['id'], strike=l['strike'], lots=l['lots'], entry=l['entry_price'],
                                   reentries=(s or {}).get('reentries', 0) + (1 if re else 0), reads=0, token=l['instrument_token'])
                    changed = True
            elif observe_closed and (s is None or s.get('state') != 'OUT'):
                closed = max((l for l in run['legs'] if l['status'] == 'CLOSED' and l['side'] == 'SELL' and l['option_type'] == k
                              and l.get('exit_at')), key=lambda l: stamp(l['exit_at']), default=None)
                if closed:
                    legs[k] = dict(s or {}, state='OUT', leg_id=closed['id'], token=closed['instrument_token'],
                                   strike=closed['strike'], lots=closed['lots'], entry=closed['entry_price'], closes=0,
                                   cut_price=closed['exit_price'], ltp_high=closed['exit_price'],
                                   cut_spot=(s or {}).get('last_spot'), extreme=(s or {}).get('last_spot'))
                    changed = True
            elif s is not None and s.get('state') == 'HELD':
                closed = next((l for l in run['legs'] if l['id'] == s.get('leg_id')), None)
                by = (closed or {}).get('closed_by') or ''
                if by.startswith(ENGINE_CUT_SOURCES):
                    legs[k] = dict(s, state='OUT', cut_price=(closed or {}).get('exit_price'), cut_at=ts(self.market.clock()), closes=0,
                                   cut_spot=s.get('last_spot'), extreme=s.get('last_spot'), ltp_high=(closed or {}).get('exit_price'))
                else:
                    legs[k] = dict(s, state='CLOSED')
                changed = True
        self.watch_tokens = {s['token'] for st2 in self.xstate.values() for s in (st2.get('legs') or {}).values() if s.get('state') == 'OUT' and s.get('token')}
        return changed

    def leg_fast(self, run, v, now):
        """Fixed stops, instant cuts and the threat score. Returns True when an order was sent."""
        st = self.xs(run)
        if self.leg_states(run, st):
            self.save_xs(run['id'])
        info = self.info_for(run)
        dte = info.get('trading_dte')
        by_id = {l['id']: l for l in v['legs']}
        mode = run['config'].get('adjust_mode', 'MANUAL')
        regime = self.regime_now(run['index_symbol'])
        tape = self.tape_now(run['index_symbol'], now)
        vwap = self.ind_raw(run['index_symbol']).get('vwap')
        hot = st.get('hot') or {}
        for k in KINDS:
            s = st['legs'].get(k)
            if not s:
                continue
            if s['state'] == 'OUT':
                self._track_out(k, s, v)
                continue
            if s['state'] != 'HELD':
                continue
            leg = by_id.get(s['leg_id'])
            if not leg or leg['ltp'] is None:
                continue
            s['last_spot'] = v['spot']
            stop_pct = SETTINGS['leg_stop_pct_0dte'] if dte == 0 else SETTINGS['leg_stop_pct']
            if leg['ltp'] >= leg['entry_price'] * (1 + stop_pct / 100):
                self.cut(run, k, leg, now, 'LEG_STOP', 'Fixed stop: %s premium %.1f is %.0f%% above the sell price %.1f' %
                         (k, leg['ltp'], 100 * (leg['ltp'] / leg['entry_price'] - 1), leg['entry_price']), hard=True,
                         no_reentry=bool(hot.get('SUDDEN_MOVE')))
                return True
            win = self._window(run['id'], now, SETTINGS['leg_jump_seconds'])
            lows = [x[2].get(leg['id']) for x in win if x[2].get(leg['id'])]
            if lows and 100 * (leg['ltp'] / min(lows) - 1) >= SETTINGS['leg_jump_pct']:
                if self.cut(run, k, leg, now, 'LEG_JUMP', '%s premium jumped %.0f%% within 3 minutes' % (k, 100 * (leg['ltp'] / min(lows) - 1)), mode=mode):
                    return True
                continue
            if hot.get('SUDDEN_MOVE') == ('BULLISH' if k == 'CE' else 'BEARISH'):
                if self.cut(run, k, leg, now, 'LEG_SUDDEN', 'Sudden move toward the %s leg' % k, mode=mode):
                    return True
                continue
            score, items = leg_threat(k, leg['strike'], leg['entry_price'], leg['ltp'], v['spot'], vwap, tape.get('last_close'), tape, regime,
                                      st.get('patterns'), hot.get('losing_leg'))
            s['threat'], s['threat_items'] = score, items
            s['reads'] = s.get('reads', 0) + 1 if score >= SETTINGS['leg_cut_score'] else 0
            if not s['reads'] and (s.get('suggest') or {}).get('code') == 'LEG_THREAT':
                s.pop('suggest', None)   # the threat has eased: withdraw the advice
            if s['reads'] >= SETTINGS['leg_cut_reads']:
                if self.cut(run, k, leg, now, 'LEG_THREAT', 'Threat score %d on the %s leg: %s' % (score, k, ', '.join(i['label'] for i in items if i['points'] > 0)), mode=mode):
                    return True
        return False

    def cut(self, run, kind, leg, now, code, reason, hard=False, mode=None, no_reentry=False):
        rid, st = run['id'], self.xs(run)
        s = st['legs'][kind]
        s['cut_reason'], s['cut_code'], s['no_reentry'] = reason, code, no_reentry or s.get('no_reentry', False)
        items = [dict(close_leg_id=l['id']) for l in run['legs'] if l['status'] == 'OPEN']
        if not hard and mode != 'AUTO':
            s['suggest'] = dict(action='CUT', code=code, reason=reason, at=ts(now))
            if mode == 'AUTO_CONFIRM' and not any(e['kind'] == 'ACTION' and e['status'] == 'PENDING' and e.get('pattern') == 'LEG_CUT' for e in self.events_for(rid)):
                with self.db.begin() as con:
                    self.event(con, rid, 'ACTION', dict(pattern='LEG_CUT', urgency='HIGH', title='Close the Dynamic Cutter position', message=reason, items=items,
                                                        est_net_cash_rupees=None), 'PENDING')
            self.save_xs(rid)
            return False
        if not self._due((rid, 'LEG:' + code), now):
            return False
        self.hard_close(run, 'LEG:' + code, now, reason)
        self._note(rid, 'LEG_CUT', reason, code=code, rule='HARD' if hard else 'AUTO', leg=leg['tradingsymbol'])
        return True

    def _track_out(self, k, s, v):
        spot = v['spot']
        if spot is None:
            return
        toward = 1 if k == 'CE' else -1
        if s.get('cut_spot') is None:
            s['cut_spot'] = s['extreme'] = spot
        if toward * (spot - s['extreme']) > 0:
            s['extreme'] = spot
        with self.market.lock:
            q = self.quote(s.get('token')) if s.get('token') else None
        if q and q.get('data_status') == 'LIVE' and q.get('ltp'):
            s['ltp'] = q['ltp']
            s['ltp_high'] = max(s.get('ltp_high') or 0, q['ltp'])

    def reentry_minute(self, run, now):
        """On each minute close: re-sell a cut leg once a reversal holds for two closes."""
        st = self.xs(run)
        if run['strategy'] != 'DYNAMIC_LEG_CUTTING':
            return
        self.leg_states(run, st)
        mode = run['config'].get('adjust_mode', 'MANUAL')
        regime = self.regime_now(run['index_symbol'])
        tape = self.tape_now(run['index_symbol'], now)
        vwap = self.ind_raw(run['index_symbol']).get('vwap')
        v = self.view(run)
        net = v['totals']['net_pnl_rupees']
        for k in KINDS:
            s = st['legs'].get(k)
            if not s or s.get('state') != 'OUT':
                continue
            score, items = leg_reversal(k, s.get('strike'), s.get('cut_spot'), s.get('extreme'), v['spot'], vwap, s.get('ltp'), s.get('ltp_high'), tape, regime)
            s['reversal'], s['reversal_items'] = score, items
            s['closes'] = s.get('closes', 0) + 1 if score >= SETTINGS['reentry_score'] else 0
            blocked = None
            if self.after(SETTINGS['no_risk_after'], now):
                blocked = 'after 2:45 PM'
            elif s.get('reentries', 0) >= SETTINGS['max_reentries']:
                blocked = 'two re-entries already today'
            elif s.get('no_reentry'):
                blocked = 'cut by the fixed stop during a sudden move'
            elif run['config'].get('max_loss') and net is not None and net <= -SETTINGS['reentry_max_loss_frac'] * float(run['config']['max_loss']):
                blocked = 'loss is 70% or more of max loss'
            s['reentry_blocked'] = blocked
            if s['closes'] < SETTINGS['reentry_closes'] or blocked:
                continue
            reason = 'Reversal score %d: %s' % (score, ', '.join(i['label'] for i in items))
            item = dict(action='SELL', option_type=k, strike=s['strike'], lots=s['lots'])
            if mode == 'AUTO':
                key = (run['id'], 'REENTRY', k)
                if not self._due(key, now):
                    continue
                try:
                    self.apply(run['id'], [item], 'LEG:REENTRY')
                    self._note(run['id'], 'LEG_REENTRY', reason, leg=k)
                except Exception:
                    self._failed(key, now)
                    raise
                run = self.run(run['id'])
                self.leg_states(run, st)
                return
            s['suggest'] = dict(action='REENTER', reason=reason, at=ts(now))
            if mode == 'AUTO_CONFIRM' and not any(e['kind'] == 'ACTION' and e['status'] == 'PENDING' and e.get('pattern') == 'LEG_REENTRY' for e in self.events_for(run['id'])):
                with self.db.begin() as con:
                    self.event(con, run['id'], 'ACTION', dict(pattern='LEG_REENTRY', urgency='MEDIUM', title='Take back the %s leg (sell %s %s again)' % (k, s['strike'], k),
                                                              message=reason, items=[item], est_net_cash_rupees=None), 'PENDING')

    # ------------------------------------------------------------ minute lane
    def exit_minute(self, run, now, analysis=None):
        """Risk score, profit target, half booking and the danger exit. Called once a minute after supervise()."""
        if run['status'] != 'OPEN' or run['strategy'] == DLC or not self.session_open(now) or self.after(SETTINGS['square_off'], now):
            return
        st = self.xs(run)
        v = self.view(run)
        t = v['totals']
        net = t['net_pnl_rupees']
        local = self._local(now)
        index = run['index_symbol']
        info = self.info_for(run)
        dte = info.get('trading_dte')
        if analysis is None and run['strategy'] in STRADDLES:
            try:
                analysis = self.analysis(run)
            except Exception:
                analysis = None
        pats = (analysis or {}).get('patterns') or []
        st['patterns'] = [p['pattern'] for p in pats]
        hot = {}
        for p in pats:
            sig = p.get('signals') or {}
            if p['pattern'] == 'SUDDEN_MOVE':
                hot['SUDDEN_MOVE'] = sig.get('move_direction')
            if p['pattern'] == 'GAMMA_SQUEEZE':
                hot['GAMMA_SQUEEZE'] = p['urgency']
            if p['pattern'] == 'GRADUAL_DRIFT':
                hot['losing_leg'] = sig.get('losing_leg')
        st['hot'] = hot
        # entry references, once
        vix = self.market.vix()
        vix_v = vix['value'] if vix.get('data_status') in ('LIVE', 'DELAYED') else None
        raw = self.ind_raw(index)
        if st.get('vix_entry') is None and vix_v:
            st['vix_entry'] = vix_v
        if st.get('pcr_entry') is None and raw.get('pcr') is not None:
            st['pcr_entry'] = raw['pcr']
        if raw.get('last_candle') and raw.get('last_candle') != st.get('adx_candle'):
            st['adx_prev'], st['adx_last'], st['adx_candle'] = st.get('adx_last'), raw.get('adx'), raw.get('last_candle')
        # achievable decay, frozen the first time every leg is priced
        if st.get('e0') is None:
            open_legs = [l for l in v['legs'] if l['status'] == 'OPEN']
            rem, basis = achievable_rupees(open_legs, v['spot'], dte, local)
            if rem is not None and t['pnl_rupees'] is not None:
                e0 = t['pnl_rupees'] + rem
                st['e0'], st['e0_basis'] = (round(e0, 2) if e0 > 0 else None), basis
        shorts = {l['option_type']: l['strike'] for l in v['legs'] if l['status'] == 'OPEN' and l['side'] == 'SELL'}
        used, side = cushion_used(v['spot'], shorts, self.credit_points(run))
        vwap = raw.get('vwap')
        ctx = dict(regime=self.regime_now(index), vix=vix_v, vix_entry=st.get('vix_entry'), prem_change_10m=self.premium_change(run['id'], now, 600),
                   adx=raw.get('adx'), adx_prev=st.get('adx_prev'), percent_b=raw.get('percent_b'), rsi=raw.get('rsi'), macd_hist=raw.get('macd_hist'),
                   cushion_used=used, toward_vwap=bool(vwap and v['spot'] and side and ((side == 'CE' and v['spot'] > vwap) or (side == 'PE' and v['spot'] < vwap))),
                   patterns=st['patterns'], pcr=raw.get('pcr'), pcr_entry=st.get('pcr_entry'), dte=dte, local=local)
        score, items, missing, have = exit_score(ctx)
        settle_score(st, score, ts(now))
        st['score_items'], st['score_at'] = items, ts(now)
        share, gb = curves(run['strategy'], st['score_eff'])
        st['target_share'], st['giveback'] = round(share, 3), round(gb, 3)
        st['target'] = round(share * st['e0'], 2) if st.get('e0') else None
        self.save_xs(run['id'])
        self._log_decision(run['id'], now, st, net)
        if net is None:
            return
        buffer = max(SETTINGS['floor_buffer_min'], SETTINGS['floor_buffer_mult'] * (t['est_exit_charges_rupees'] or 0))
        if st['target'] and net >= st['target']:
            self.soft_exit(run, v, now, 'TARGET', 'Profit target reached: net ₹%.0f vs target ₹%.0f (%.0f%% of achievable ₹%.0f, score %d)' %
                           (net, st['target'], 100 * share, st['e0'], st['score_eff']))
            return
        eff = st['score_eff']
        if eff >= SETTINGS['danger_score']:
            why = 'Risk score %d: %s' % (eff, ', '.join(i['label'] for i in items if i['points'] > 0))
            if run['strategy'] in STRADDLES:
                self.soft_exit(run, v, now, 'DANGER', why)
                return
            if net > 0:
                self.soft_exit(run, v, now, 'DANGER', why)
                return
        if run['strategy'] in STRADDLES and eff >= SETTINGS['half_book_score'] and not st.get('half_done') and net >= buffer:
            st['half_done'] = True
            part = [dict(close_leg_id=l['id'], lots=l['lots'] // 2) for l in run['legs'] if l['status'] == 'OPEN' and l['lots'] >= 2]
            self.save_xs(run['id'])
            if part:
                self.apply(run['id'], part, 'EXIT:HALF_BOOK')
                self._note(run['id'], 'EXIT', 'Booked half the lots at risk score %d (net ₹%.0f)' % (eff, net), code='HALF_BOOK', rule='PROFIT')

    def _log_decision(self, run_id, now, st, net):
        """Adds this minute's exit decision inputs to the run's minute mark, so the end-of-day review can check the scores
        against what the position did next. Never raises: a missing mark only means one less sample."""
        from backend.execution_storage import marks
        minute = now.replace(second=0, microsecond=0)
        legs = {k: dict(state=s.get('state'), threat=s.get('threat'), reversal=s.get('reversal')) for k, s in (st.get('legs') or {}).items()}
        log = dict(score=st.get('score_eff'), score_raw=st.get('score_raw'), items={i['key']: i['points'] for i in st.get('score_items') or [] if i.get('points')},
                   target=st.get('target'), floor=st.get('floor'), net=net, legs=legs or None)
        try:
            with self.db.begin() as con:
                row = con.execute(sa.select(marks.c.id, marks.c.record).where(marks.c.run_id == run_id, marks.c.minute == minute)).first()
                if row is not None:
                    con.execute(marks.update().where(marks.c.id == row.id).values(record=dict(row.record or {}, exit=log)))
        except sa.exc.SQLAlchemyError:
            pass

    # ------------------------------------------------------------ views
    def exit_view(self, run):
        dynamic = run['strategy'] == DLC
        st = self.xstate.get(run['id']) or run['config'].get('exit') or {}
        trail_state = (st.get('dlc_trail') or {}) if dynamic else st
        signal_at = st.get('dlc_signal_minute')
        leg_state = st.get('legs') if not dynamic or signal_at is not None else None
        flattening = dynamic and run['status'] == 'OPEN' and bool(run['config'].get('dlc_flatten_source') or dlc_unpaired_short(
            (leg, leg['quantity']) for leg in run['legs'] if leg['status'] == 'OPEN'))
        legs = {}
        for k, s in (leg_state or {}).items():
            legs[k] = {x: s.get(x) for x in ('state', 'strike', 'lots', 'entry', 'threat', 'threat_items', 'reads', 'reversal', 'reversal_items', 'closes',
                                             'reentries', 'cut_reason', 'cut_price', 'ltp', 'reentry_blocked', 'suggest', 'no_reentry')}
        return dict(score=st.get('score_eff'), score_raw=st.get('score_raw'), items=st.get('score_items') or [], target=st.get('target'),
                    target_share=st.get('target_share'), giveback=SETTINGS['dlc_giveback_min'] if dynamic else st.get('giveback'),
                    achievable=st.get('e0'), achievable_basis=st.get('e0_basis'),
                    peak=trail_state.get('peak'), floor=trail_state.get('floor'), half_done=bool(st.get('half_done')), legs=legs,
                    leg_stop_pct=None, stop_loss_rupees=DLC_MAX_LOSS if dynamic else None,
                    leg_advisory=dict(as_of=datetime.fromtimestamp(signal_at, IST).isoformat() if signal_at is not None else None,
                                      cut_score=SETTINGS['leg_cut_score'], cut_checks=SETTINGS['leg_cut_reads'],
                                      reentry_score=SETTINGS['reentry_score'], reentry_checks=SETTINGS['reentry_closes'],
                                      flattening=flattening, min_profit=SETTINGS['dlc_floor_buffer_min'],
                                      charge_multiple=SETTINGS['floor_buffer_mult']) if dynamic else None,
                    times=dict(no_risk_after='14:45', square_off='15:15', flat_by='15:20'))

    def leg_suggestions(self, run):
        """MANUAL / AUTO_CONFIRM: the leg engine's current advice as ready-to-apply suggestions."""
        st = self.xstate.get(run['id']) or {}
        out = []
        for k, s in (st.get('legs') or {}).items():
            sg = s.get('suggest')
            if not sg:
                continue
            if sg['action'] == 'CUT' and s.get('state') == 'HELD':
                out.append(dict(source='LEG_CUT', kind='PATTERN', urgency='HIGH', title='Close the Dynamic Cutter position', reason=sg['reason'],
                                risk='Closes the entire position.', items=[dict(close_leg_id=l['id'], action='BUY' if l['side'] == 'SELL' else 'SELL',
                                    option_type=l['option_type'], strike=l['strike'], lots=l['lots']) for l in run['legs'] if l['status'] == 'OPEN']))
            if sg['action'] == 'REENTER' and s.get('state') == 'OUT' and not s.get('reentry_blocked'):
                out.append(dict(source='LEG_REENTRY', kind='PATTERN', urgency='MEDIUM', title='Take back the %s leg' % k, reason=sg['reason'],
                                risk='Adds the short leg back; a fresh fixed stop applies.', items=[dict(action='SELL', option_type=k, strike=s['strike'], lots=s['lots'])]))
        return out
