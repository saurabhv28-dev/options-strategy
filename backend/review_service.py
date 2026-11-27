"""M9 performance reviewer: gathers the day's record, runs the hindsight checks in review_engine, stores the report and
its findings, and tracks findings that keep repeating. It runs on its own thread after the close (REVIEW_AUTO_AT, default
16:15 IST) on every session day, catches up a missed session within the last week, and can be run by hand.

It reads only stored data (regime assessments and outcomes, M3 minute premiums, runs, legs, events, minute marks, the
1-minute feed and the quote snapshots). It never places an order and never changes a parameter.
"""
import bisect
import os
import threading
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from uuid import uuid4

import sqlalchemy as sa

from backend.exit_engine import SETTINGS as EXIT_SETTINGS
from backend.execution_storage import marks
from backend.feed_storage import feed_bars
from backend.market_calendar import IST
from backend.premium_storage import observations
from backend.regime_engine import RULE_VERSION, RULES
from backend.regime_storage import assessments, outcomes
from backend.review_engine import (ENGINE_VERSION, REVIEW, calibration_section, data_section, entry_section, markdown, pattern_section,
                                   recurrence, regime_section, run_section, runs_findings, score_samples, stamp)
from backend.review_storage import decisions, findings, reports
from backend.straddle_engine import ENGINE_VERSION as PATTERN_VERSION

UTC = timezone.utc
INDICES = ('NIFTY', 'BANKNIFTY')


class ReviewError(Exception):
    def __init__(self, code, status=409):
        super().__init__(code)
        self.code, self.status = code, status


def _t(v):
    return v if isinstance(v, time) else time.fromisoformat(str(v))


def iso(v):
    return stamp(v).isoformat().replace('+00:00', 'Z') if v is not None else None


class PriceBook:
    """Last traded price of a contract at any minute of one session: the recorded 1-minute feed first, quote snapshots
    as the fallback. A bar's close counts from the end of its minute, so nothing is read before it was known."""

    def __init__(self):
        self.series = {}

    def add(self, token, t, price):
        self.series.setdefault(int(token), []).append((t, float(price)))

    def done(self):
        for k in self.series:
            self.series[k].sort()

    def at(self, token, t):
        s = self.series.get(int(token))
        if not s:
            return None
        i = bisect.bisect_right(s, (t, float('inf'))) - 1
        return s[i][1] if i >= 0 else None

    def path(self, token, a, b):
        s = self.series.get(int(token)) or []
        return [(t, p) for t, p in s if a < t <= b]


class ReviewService:
    def __init__(self, market, premium, regime, execution, db, env=None, interval=60.0):
        env = os.environ if env is None else env
        self.market, self.premium, self.regime, self.execution, self.db = market, premium, regime, execution, db
        self.auto = env.get('REVIEW_AUTO', 'true').strip().lower() == 'true' and db is not None
        hh, mm = (env.get('REVIEW_AUTO_AT', '16:15').strip() + ':00').split(':')[:2]
        self.auto_at = time(int(hh), int(mm))
        self.interval = interval
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.worker = None
        self.attempted = set()
        self.last_run_at = self.last_session = self.error_code = None

    # ------------------------------------------------------------ scheduler
    def start(self):
        if not self.auto or (self.worker and self.worker.is_alive()):
            return
        self.stop_event.clear()
        self.worker = threading.Thread(target=self.run, name='m9-review', daemon=True)
        self.worker.start()

    def stop(self):
        self.stop_event.set()
        if self.worker:
            self.worker.join(timeout=10)

    def run(self):
        while not self.stop_event.wait(self.interval):
            self.tick()

    def sessions(self, upto, n):
        days = [d for d in self.regime.cal.open_days if d <= str(upto)]
        return days[-n:]

    def due(self, now=None):
        """Sessions within the last week that closed, have something recorded and have no report yet."""
        now = (now or self.market.clock()).astimezone(IST)
        out = []
        for d in self.sessions(now.date(), 5):
            if d == str(now.date()) and now.time() < self.auto_at:
                continue
            if d in self.attempted or self.report_row(d) is not None or not self.has_data(d):
                continue
            out.append(d)
        return out

    def tick(self, now=None):
        try:
            for d in self.due(now):
                self.attempted.add(d)
                self.review(date.fromisoformat(d), 'AUTO')
            self.error_code = None
        except Exception as exc:        # surfaced on the status endpoint; the desk is unaffected
            self.error_code = 'REVIEW_' + getattr(exc, 'code', type(exc).__name__.upper())

    def has_data(self, d):
        day = date.fromisoformat(d)
        lo, hi = self.day_range(day)
        with self.db.connect() as con:
            from backend.execution_storage import runs
            if con.execute(sa.select(runs.c.id).where(runs.c.opened_at >= lo, runs.c.opened_at < hi).limit(1)).first():
                return True
            if con.execute(sa.select(assessments.c.id).where(assessments.c.mode == 'LIVE', assessments.c.session_date == day).limit(1)).first():
                return True
            return con.execute(sa.select(observations.c.id).where(observations.c.session_date == day).limit(1)).first() is not None

    @staticmethod
    def day_range(day):
        lo = datetime.combine(day, time(0, 0), IST).astimezone(UTC)
        return lo, lo + timedelta(days=1)

    # ------------------------------------------------------------ gathering
    def regime_pairs(self, days):
        a, o = assessments, outcomes
        with self.db.connect() as con:
            rows = con.execute(sa.select(a.c.id, a.c.record, a.c.session_date, o.c.record.label('outcome'), o.c.status)
                               .select_from(a.outerjoin(o, o.c.assessment_id == a.c.id))
                               .where(a.c.mode == 'LIVE', a.c.session_date.in_([date.fromisoformat(d) for d in days]))).all()
        return [dict(a=dict(r.record, id=r.id), o=dict(r.outcome, status=r.status) if r.outcome else None, session=str(r.session_date)) for r in rows]

    def intraday_lookup(self, pairs, index):
        seq = sorted(((stamp(p['a']['assessed_at']), p['a']) for p in pairs if p['a'].get('horizon') == 'INTRADAY_2_4H' and p['a'].get('index') == index),
                     key=lambda x: x[0])
        times = [t for t, _ in seq]

        def at(t):
            i = bisect.bisect_right(times, t) - 1
            if i < 0:
                return None
            a = seq[i][1]
            return {k: a.get(k) for k in ('direction', 'conviction', 'scores', 'volatility_level', 'volatility_trend')}
        return at

    def front_series(self, day, index):
        """(expiry, rolling, fixed) of the front expiry with a usable fixed-strike series that session."""
        with self.db.connect() as con:
            exps = [r[0] for r in con.execute(sa.select(observations.c.expiry).where(observations.c.session_date == day, observations.c.index_symbol == index,
                                                                                    observations.c.basis == 'FIXED_STRIKE', observations.c.status == 'VALID')
                                              .group_by(observations.c.expiry).having(sa.func.count() >= 10).order_by(observations.c.expiry))]
        # the live desk reads the nearest expiry after the session first (an expiry-day series is used only when it is the only one)
        for e in sorted(exps, key=lambda e: (e <= day, e)):
            ex = str(e)
            fixed = self.premium.rows(day, index, ex, 'FIXED_STRIKE')
            rolling = self.premium.rows(day, index, ex, 'ROLLING_ATM')
            if fixed:
                return ex, rolling, fixed
        return None, [], []

    def prices(self, day, tokens, lo, hi):
        book = PriceBook()
        tokens = {int(t) for t in tokens}
        if not tokens:
            return book
        with self.db.connect() as con:
            rows = con.execute(sa.select(feed_bars.c.instrument_token, feed_bars.c.minute, feed_bars.c.close)
                               .where(feed_bars.c.session_date == day, feed_bars.c.instrument_token.in_(tokens))).all()
        for r in rows:
            book.add(r.instrument_token, stamp(r.minute) + timedelta(minutes=1), r.close)
        missing = tokens - set(book.series)
        if missing:
            from backend.live_storage import snapshots
            with self.db.connect() as con:
                snaps = con.execute(sa.select(snapshots.c.observed_at, snapshots.c.observed).where(snapshots.c.observed_at >= lo, snapshots.c.observed_at <= hi)).all()
            for s in snaps:
                for q in s.observed or []:
                    tok = q.get('instrument_token')
                    if tok is not None and int(tok) in missing and q.get('ltp') is not None:
                        book.add(tok, stamp(s.observed_at), q['ltp'])
        book.done()
        return book

    def marks_for(self, run_ids):
        if not run_ids:
            return {}
        with self.db.connect() as con:
            rows = con.execute(sa.select(marks.c.run_id, marks.c.minute, marks.c.record).where(marks.c.run_id.in_(run_ids)).order_by(marks.c.minute)).all()
        out = defaultdict(list)
        for r in rows:
            out[r.run_id].append(dict(r.record or {}, minute=iso(r.minute)))
        return out

    # ------------------------------------------------------------ the review
    def review(self, day, trigger='MANUAL'):
        if self.db is None:
            raise ReviewError('REVIEW_STORAGE_UNAVAILABLE', 503)
        d = str(day)
        bounds = self.regime.cal.bounds(d)
        if not bounds:
            raise ReviewError('NOT_A_SESSION', 422)
        with self.lock:
            now = self.market.clock()
            end_minute = datetime.combine(day, _t(EXIT_SETTINGS['square_off']), IST).astimezone(UTC)
            partial = now < bounds[1]
            window_days = self.sessions(day, REVIEW['window_sessions'])
            lo, hi = self.day_range(day)

            # regime
            pairs = self.regime_pairs(window_days)
            today_pairs = [p for p in pairs if p['session'] == d]
            regime, found = regime_section(today_pairs, pairs)

            # straddle patterns, per index with a usable series
            patterns, quality = {}, dict(premium_minutes=0, premium_valid=0)
            for index in INDICES:
                expiry, rolling, fixed = self.front_series(day, index)
                if not fixed:
                    continue
                quality['premium_minutes'] += len(fixed) + len(rolling)
                quality['premium_valid'] += sum(1 for r in fixed + rolling if r.get('status') == 'VALID')
                first = next((r for r in fixed if r.get('status') == 'VALID'), None)
                sec, f = pattern_section(rolling, fixed, first.get('strike') if first else None, first.get('trading_dte') if first else None,
                                         self.intraday_lookup(today_pairs, index), end_minute)
                sec['expiry'] = expiry
                patterns[index] = sec
                for x in f:
                    x['key'] = x['key'] + ('' if index == 'NIFTY' else '_' + index)
                    x['title'] = x['title'] + ('' if index == 'NIFTY' else ' (%s)' % index)
                found += f

            # runs opened this session, both books
            runs_today = self.execution.load_runs(since=lo, until=hi, limit=500)
            mk = self.marks_for([r['id'] for r in runs_today])
            book = self.prices(day, {l['instrument_token'] for r in runs_today for l in r['legs']}, bounds[0], bounds[1])
            run_secs = []
            for r in sorted(runs_today, key=lambda x: x['opened_at']):
                evs = list(reversed(self.execution.events_for(r['id'], limit=2000)))
                run_secs.append(run_section(r, evs, mk.get(r['id'], []), book.at, book.path, end_minute))
            found += runs_findings(run_secs)

            # exit-score calibration and entry fit over the window
            w_lo = self.day_range(date.fromisoformat(window_days[0]))[0] if window_days else lo
            runs_window = self.execution.load_runs(since=w_lo, until=hi, limit=2000)
            wmk = self.marks_for([r['id'] for r in runs_window])
            samples = [s for r in runs_window for s in score_samples(wmk.get(r['id'], []))]
            calibration, f = calibration_section(samples)
            found += f
            entry, f = entry_section([dict(fit_score=(r.get('entry_score') or {}).get('score'), realized_net=r.get('net_pnl'))
                                      for r in runs_window if r['status'] == 'CLOSED'])
            found += f

            # data quality
            with self.db.connect() as con:
                fb = con.execute(sa.select(sa.func.count()).select_from(feed_bars).where(feed_bars.c.session_date == day)).scalar() or 0
            ra = [p for p in today_pairs]
            quality.update(premium_valid_share=round(quality['premium_valid'] / quality['premium_minutes'], 4) if quality['premium_minutes'] else None,
                           feed_bars=fb, runs=len(runs_today), regime_assessments=len(ra),
                           regime_insufficient_share=round(sum(1 for p in ra if p['a'].get('direction') == 'INSUFFICIENT_EVIDENCE') / len(ra), 4) if ra else None,
                           decision_minutes=sum(1 for r in runs_today for m in mk.get(r['id'], []) if m.get('exit')),
                           priced_contracts=len(book.series))
            quality, f = data_section(quality)
            found += f

            # recurrence over the last reviewed sessions
            history, dec = self.history(day), self.decisions()
            found = recurrence(found, d, history, dec)

            net = [s['realized_net'] for s in run_secs if s['realized_net'] is not None]
            bench = (patterns.get('NIFTY') or {}).get('benchmark') or {}
            alarms = [p for sec in patterns.values() for p in (sec.get('patterns') or {}).values()]
            summary = dict(net_rupees=round(sum(net), 2) if net else 0.0, runs=len(run_secs), open_runs=sum(1 for s in run_secs if s['status'] == 'OPEN'),
                           paper_net=round(sum(s['realized_net'] or 0 for s in run_secs if s['mode'] == 'PAPER'), 2),
                           live_net=round(sum(s['realized_net'] or 0 for s in run_secs if s['mode'] == 'LIVE'), 2),
                           exits_vs_hold=round(sum(s['exits_vs_hold'] for s in run_secs if s['exits_vs_hold'] is not None), 2) if any(s['exits_vs_hold'] is not None for s in run_secs) else None,
                           decisions=sum(len(s['decisions']) for s in run_secs),
                           benchmark_points=bench.get('seller_points'),
                           regime_today='%d of %d right' % (sum(x['today']['hits'] for x in regime.values()), sum(x['today']['scored'] for x in regime.values())),
                           regime_hits=sum(x['today']['hits'] for x in regime.values()), regime_scored=sum(x['today']['scored'] for x in regime.values()),
                           regime_pending=sum(x['today']['pending'] for x in regime.values()),
                           pattern_alarms='%d / %d' % (sum(p['right'] for p in alarms), sum(p['false'] for p in alarms)),
                           alarms_right=sum(p['right'] for p in alarms), alarms_false=sum(p['false'] for p in alarms),
                           findings=len(found), ready=sum(1 for f in found if f['status'] == 'READY'), repeating=sum(1 for f in found if f['status'] == 'REPEATING'),
                           by_severity={s: sum(1 for f in found if f['severity'] == s) for s in ('ACTION', 'WATCH', 'INFO')})
            record = dict(regime=regime, patterns=patterns, runs=run_secs, calibration=calibration, entry=entry, data=quality,
                          window_sessions=window_days, parameters=dict(exit={k: (str(v) if isinstance(v, time) else v) for k, v in EXIT_SETTINGS.items()}, review=REVIEW, regime_rule_version=RULE_VERSION,
                                                                        conviction_margin=RULES['conviction_margin'], pattern_engine=PATTERN_VERSION),
                          notes=['Hindsight: each rule is compared with what the market did afterwards; it is not a forecast.',
                                 'A finding becomes ready to implement only when it shows up in %d of the last %d reviewed sessions.' % (REVIEW['recur_ready'], REVIEW['recur_window']),
                                 'Small samples are labelled; one session is never evidence on its own.'] +
                                (['Reviewed before the session closed: the numbers will change.'] if partial else []))
            rid = str(uuid4())
            with self.db.begin() as con:
                old = con.execute(sa.select(reports.c.id).where(reports.c.session_date == day)).first()
                if old:
                    con.execute(findings.delete().where(findings.c.report_id == old.id))
                    con.execute(reports.delete().where(reports.c.id == old.id))
                con.execute(reports.insert().values(id=rid, session_date=day, created_at=now, trigger=trigger, status='PARTIAL' if partial else 'OK',
                                                    engine_version=ENGINE_VERSION, summary=summary, record=record))
                if found:
                    con.execute(findings.insert(), [dict(id=str(uuid4()), report_id=rid, session_date=day, key=f['key'][:80], area=f['area'], severity=f['severity'],
                                                         title=f['title'][:200], record=f) for f in found])
            self.last_run_at, self.last_session = iso(now), d
        return self.report(d)

    # ------------------------------------------------------------ reads
    def report_row(self, d):
        with self.db.connect() as con:
            return con.execute(sa.select(reports).where(reports.c.session_date == date.fromisoformat(str(d)))).first()

    def report(self, d):
        row = self.report_row(d)
        if row is None:
            raise ReviewError('NO_REPORT', 404)
        with self.db.connect() as con:
            fs = [r.record for r in con.execute(sa.select(findings.c.record).where(findings.c.report_id == row.id))]
        order = dict(READY=0, BACK_AFTER_CHANGE=1, REPEATING=2, NEW=3, DISMISSED=4)
        sev = dict(ACTION=0, WATCH=1, INFO=2)
        dec = self.decisions()
        for f in fs:
            f['decision'] = dec.get(f['key'])
        fs.sort(key=lambda f: (order.get(f.get('status'), 9), sev.get(f['severity'], 9), f['key']))
        return dict(id=row.id, session_date=str(row.session_date), created_at=iso(row.created_at), trigger=row.trigger, status=row.status,
                    engine_version=row.engine_version, summary=row.summary, record=row.record, findings=fs)

    def list_reports(self, limit=60):
        with self.db.connect() as con:
            rows = con.execute(sa.select(reports.c.session_date, reports.c.created_at, reports.c.trigger, reports.c.status, reports.c.summary)
                               .order_by(reports.c.session_date.desc()).limit(limit)).all()
        return [dict(session_date=str(r.session_date), created_at=iso(r.created_at), trigger=r.trigger, status=r.status, summary=r.summary) for r in rows]

    def history(self, day):
        """{key: [dates]} over the reviewed sessions before `day` that fall in the recurrence window."""
        with self.db.connect() as con:
            dates = [r[0] for r in con.execute(sa.select(reports.c.session_date).where(reports.c.session_date < day)
                                                .order_by(reports.c.session_date.desc()).limit(REVIEW['recur_window'] - 1))]
            rows = con.execute(sa.select(findings.c.key, findings.c.session_date).where(findings.c.session_date.in_(dates))).all() if dates else []
        out = defaultdict(set)
        for r in rows:
            out[r.key].add(str(r.session_date))
        return {k: sorted(v) for k, v in out.items()}

    def recurring(self):
        """Every finding key seen in the last reviewed sessions, newest wording, with how often it came back."""
        with self.db.connect() as con:
            dates = [r[0] for r in con.execute(sa.select(reports.c.session_date).order_by(reports.c.session_date.desc()).limit(REVIEW['recur_window']))]
            rows = con.execute(sa.select(findings.c.key, findings.c.session_date, findings.c.record).where(findings.c.session_date.in_(dates))
                               .order_by(findings.c.session_date)).all() if dates else []
        dec = self.decisions()
        by = {}
        for r in rows:
            x = by.setdefault(r.key, dict(key=r.key, sessions=[]))
            x['sessions'].append(str(r.session_date))
            x.update({k: r.record.get(k) for k in ('area', 'severity', 'title', 'detail', 'recommendation', 'change')}, last=str(r.session_date))
        out = []
        for x in by.values():
            x['seen'] = len(set(x['sessions']))
            x['window'] = len(dates)
            x['decision'] = dec.get(x['key'])
            x['ready'] = x['seen'] >= REVIEW['recur_ready'] and x['severity'] != 'INFO' and not x['decision']
            out.append(x)
        out.sort(key=lambda x: (not x['ready'], -x['seen'], x['key']))
        return dict(window=[str(d) for d in dates], items=out, rule='Ready when seen in %d of the last %d reviewed sessions.' % (REVIEW['recur_ready'], REVIEW['recur_window']))

    def decisions(self):
        with self.db.connect() as con:
            rows = con.execute(sa.select(decisions)).all()
        return {r.key: dict(status=r.status, note=r.note, at=iso(r.at), session_date=str(r.session_date) if r.session_date else None) for r in rows}

    def decide(self, key, status, note=None, session_date=None):
        with self.db.begin() as con:
            con.execute(decisions.delete().where(decisions.c.key == key))
            if status in ('IMPLEMENTED', 'DISMISSED'):
                con.execute(decisions.insert().values(key=key, status=status, note=(note or '')[:500] or None, at=self.market.clock(),
                                                      session_date=date.fromisoformat(session_date) if session_date else None))
        return self.decisions().get(key)

    def markdown(self, d):
        return markdown(self.report(d))

    def status(self):
        return dict(engine_version=ENGINE_VERSION, auto=self.auto, auto_at=self.auto_at.strftime('%H:%M'), last_run_at=self.last_run_at,
                    last_session=self.last_session, error_code=self.error_code, running=bool(self.worker and self.worker.is_alive()),
                    settings=REVIEW)
