"""Point-in-time replay of the intraday horizon on a real session (read-only; writes JSON evidence only).

For each 5-minute mark of the session, the intraday context is rebuilt from data stored at or before that time:
M2 one-minute snapshots (index path), M3 premium_observations (rolling ATM straddle) and the verified daily history.
OI evidence is not replayed because the front-expiry window contracts were only subscribed once M4 was deployed.
Outcomes use the same session's later snapshots. One session is a smoke test of the pipeline on real data, not
evidence of predictive skill (assessments within one session overlap and are strongly correlated).

Usage: .venv\\Scripts\\python reports/m4/replay_intraday.py 2026-11-23 [--database-url URL]
"""
import argparse
import json
import math
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import sqlalchemy as sa  # noqa: E402
from backend.market_calendar import Calendar, IST  # noqa: E402
from backend.premium_engine import ROLLING, PremiumEngine, series_metrics  # noqa: E402
from backend.premium_history import HistoryStore  # noqa: E402
from backend.premium_storage import observations  # noqa: E402
from backend.regime_engine import ANNUAL, INTRADAY, RULES, daily_features, intraday_outcome, trailing  # noqa: E402
from backend.regime_history import build_history, load_artifact, trading_calendar  # noqa: E402
from backend.regime_service import RegimeService, as_utc  # noqa: E402
from backend.regime_storage import session_bars  # noqa: E402
from backend.regime_validation import direction_metrics, volatility_metrics  # noqa: E402

UTC = timezone.utc
FRONT = {'NIFTY': None, 'BANKNIFTY': None}


class Stub:
    """Minimal market stand-in: the replay never touches the live feed."""
    def __init__(self, calendar):
        self.calendar = calendar
        self.lock = __import__('threading').RLock()
        self.quotes, self.spots, self.contracts, self.selected, self.extensions = {}, {}, {}, {}, {}
        self.authenticated, self.stream_status, self.session_status = False, 'DISCONNECTED', 'REPLAY'
        self.master_at = None

    def clock(self):
        return datetime.now(UTC)

    def quote_status(self, q):
        return 'REPLAY'


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('session')
    parser.add_argument('--database-url', default=os.getenv('DATABASE_URL', 'postgresql+psycopg://options:local-research-only@127.0.0.1:5433/intelligence'))
    parser.add_argument('--output', default=None)
    args = parser.parse_args()
    db = sa.create_engine(args.database_url)
    calendar = Calendar()
    manifest, rows = load_artifact()
    cal = trading_calendar(calendar, rows)
    stub = Stub(calendar)
    premium = PremiumEngine(stub, db, HistoryStore(db))
    service = RegimeService(stub, premium, db, validate_on_start=False)
    with db.connect() as con:
        bars = [dict(r) for r in con.execute(sa.select(session_bars)).mappings()]
    h, _ = build_history(calendar, rows, [b for b in bars if str(b['session_date']) < args.session])
    snapshot = premium.history.current()
    day = args.session
    start, end = cal.bounds(day)
    prev = cal.prev_open(day)
    out = dict(session=day, method=__doc__.strip().split('\n')[0], indices={})
    pairs_all = []
    for index in ('NIFTY', 'BANKNIFTY'):
        path = service.spot_path(index, day)
        fp = daily_features(h, index, prev)
        rv_hist = [v * math.sqrt(ANNUAL) for v in trailing(h.series[index]['rv20'], h.pos[prev], RULES['percentile_lookback_sessions'])]
        with db.connect() as con:
            prem_rows = con.execute(sa.select(observations).where(observations.c.session_date == date.fromisoformat(day), observations.c.index_symbol == index,
                                                                  observations.c.basis == ROLLING).order_by(observations.c.minute)).mappings().all()
        # Front expiry = nearest expiry strictly after the session date with recorded rolling-ATM rows.
        expiries = sorted({str(r['expiry']) for r in prem_rows if str(r['expiry']) > day})
        front = expiries[0] if expiries else None
        series = [PremiumEngine.api_row(dict(r)) for r in prem_rows if str(r['expiry']) == front]
        prev_close = float(h.series[index]['close'][h.pos[prev]]) if h.series[index]['close'][h.pos[prev]] else None
        # Official day open (exchange OHLC captured from Kite): known from 09:15, so using it at t >= 09:15 is point-in-time.
        open_px = next((float(b['open']) for b in bars if b['index_symbol'] == index and str(b['session_date']) == day and b.get('open')), None)
        results = []
        t = start + timedelta(minutes=15)
        while t < end:
            seen = [(m, v) for m, v in path if m <= t]
            spot = seen[-1][1] if seen and t - seen[-1][0] <= timedelta(minutes=2) else None
            rows_t = [r for r in series if as_utc(r['minute']) <= t]
            metrics = series_metrics(rows_t, ROLLING) if rows_t else None
            prem = dict(reason='NO_60_MINUTE_PREMIUM_LOOKBACK', expiry=front)
            if metrics and metrics.get('status') == 'OK':
                look = next((l for l in metrics['lookbacks'] if l['minutes'] == 60), None)
                if look and look['status'] == 'OK' and look['changes'].get('straddle_pct_spot'):
                    ch = look['changes']['straddle_pct_spot']
                    a = next((v for m, v in reversed(seen) if m <= as_utc(ch['from_minute'])), None)
                    b = next((v for m, v in reversed(seen) if m <= as_utc(ch['to_minute'])), None)
                    prem.update(change_pct=ch['change_pct'], as_of=ch['to_minute'], reason=None, dte=rows_t[-1]['trading_dte'],
                                spot_change_pct=100 * (b / a - 1) if a and b else None)
                last = next((r for r in reversed(rows_t) if r['status'] == 'VALID'), None)
                if index == 'NIFTY' and snapshot is not None and last and last['trading_dte'] in range(1, 6):
                    cell = next((c for c in snapshot.compare(last['trading_dte'], 'all_nearest', 'straddle_pct_spot', last['straddle_pct_spot']) if c['window'] == '1Y'), None)
                    if cell and cell.get('percentile_rank') is not None:
                        prem['percentile'] = cell['percentile_rank']
            hi = max((v for _, v in seen), default=None)
            lo = min((v for _, v in seen), default=None)
            ctx = dict(now=t, spot=spot, spot_status='REPLAY', path=seen, prev_close=prev_close, day_high=hi, day_low=lo, ohlc_source='M2_MINUTE_PATH',
                       sigma=fp.get('sigma'), rv_percentile=fp.get('rv_percentile'), vol_edges=fp.get('vol_edges'), rv_history=rv_hist, rv_ratio=fp.get('rv_ratio'),
                       outcome_vol=(fp.get('outcome_vol') or {}).get(INTRADAY), daily_z20=fp.get('z20'), history_session=prev, history_source=fp.get('price_source'),
                       premium=prem, oi=dict(reason='WINDOW_CONTRACTS_NOT_SUBSCRIBED_BEFORE_M4_DEPLOYMENT'), minutes_left=cal.trading_minutes_left(t),
                       gap_z=math.log(open_px / prev_close) / fp['sigma'] if open_px and prev_close and fp.get('sigma') else None, state='OPEN', today=day)
            a = service.intraday_assessment(index, t, ctx)
            a['mode'] = 'REPLAY'
            o = intraday_outcome(a, path, datetime.now(UTC)) if a.get('target') else None
            results.append((a, o))
            pairs_all.append((a, o))
            t += timedelta(minutes=5)
        resolved = [(a, o) for a, o in results if o and o['status'] == 'RESOLVED']
        out['indices'][index] = dict(
            valid_minutes=len(path), first_minute=path[0][0].isoformat() if path else None, last_minute=path[-1][0].isoformat() if path else None,
            premium_front_expiry=front, premium_rows=len(series), assessments=len(results),
            called=sum(a['direction'] != 'INSUFFICIENT_EVIDENCE' for a, _ in results), resolved=len(resolved),
            unavailable=sum(1 for _, o in results if o and o['status'] == 'UNAVAILABLE'), pending=sum(1 for _, o in results if o is None),
            direction=direction_metrics(results, INTRADAY), volatility=volatility_metrics(results),
            rows=[dict(assessed_at=a['assessed_at'], direction=a['direction'], scores=a['scores'], conviction=a['conviction'],
                       volatility_level=a['volatility_level'], volatility_trend=a['volatility_trend'], coverage=a['direction_coverage'],
                       insufficient=a['insufficient_reasons'], reference=a['reference']['price'], target_end=(a.get('target') or {}).get('end'),
                       outcome=None if not o else {k: o.get(k) for k in ('status', 'realized_return', 'realized_direction', 'direction_hit', 'realized_vol_annualized',
                                                                           'realized_vol_level', 'vol_level_hit', 'realized_vol_trend', 'vol_trend_hit', 'reasons')})
                  for a, o in results])
    target = Path(args.output or ROOT / ('reports/m4/replay-%s.json' % day))
    target.write_text(json.dumps(out, indent=1, default=str), encoding='utf-8')
    for index, r in out['indices'].items():
        d = r['direction']
        print(index, 'minutes', r['valid_minutes'], r['first_minute'], r['last_minute'], 'premium rows', r['premium_rows'], 'assessments', r['assessments'],
              'called', r['called'], 'resolved', r['resolved'], 'unavailable', r['unavailable'], 'pending', r['pending'], 'accuracy', d.get('accuracy'), 'n', d.get('n'))


if __name__ == '__main__':
    main()
