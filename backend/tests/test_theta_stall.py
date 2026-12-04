from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import sqlalchemy as sa

from backend.feed_storage import feed_bars, feed_instruments
from backend.market_calendar import Calendar, IST
from backend.theta_stall import archived_theta_stall


def test_archived_theta_stall_selects_pairs_and_skips_missing_minutes():
    session, expiry = date(2026, 12, 4), date(2026, 12, 8)
    start = datetime(2026, 12, 4, 9, 15, tzinfo=IST)
    market = SimpleNamespace(calendar=Calendar(), clock=lambda: start + timedelta(minutes=20))
    db = sa.create_engine('sqlite://')
    feed_instruments.create(db)
    feed_bars.create(db)
    contracts = {1: ('INDEX', None), 2: ('CE', 25750), 3: ('PE', 25750),
                 4: ('CE', 25800), 5: ('PE', 25800), 6: ('CE', 25850)}
    rows = []
    for token, (kind, strike) in contracts.items():
        for minute in range(18):
            if token == 5 and minute == 6:
                continue
            price = 25754 if token == 1 else 100 + minute
            timestamp = (start + timedelta(minutes=minute)).astimezone(timezone.utc)
            rows.append(dict(session_date=session, instrument_token=token, minute=timestamp,
                             open=price, close=price, low=price, high=price, ticks=1))
    with db.begin() as connection:
        connection.execute(feed_instruments.insert(), [
            dict(session_date=session, instrument_token=token, exchange='NSE' if strike is None else 'NFO',
                 name='NIFTY', tradingsymbol=f'fixture-{token}', kind=kind, strike=strike,
                 expiry=expiry if strike is not None else None)
            for token, (kind, strike) in contracts.items()
        ])
        connection.execute(feed_bars.insert(), rows)

    archive = SimpleNamespace(db=db)
    atm = archived_theta_stall(archive, market, 'NIFTY', session, expiry, None)
    selected = archived_theta_stall(archive, market, 'NIFTY', session, expiry, 25800)
    assert atm['strike'] == 25750 and atm['strikes'] == [25750, 25800]
    assert selected['valid_minutes'] == 17 and selected['expected_minutes'] == 20
    assert [move['window'] for move in selected['premium_moves']] == ['09:15–09:20', '09:22–09:27', '09:27–09:32']
    assert selected['premium_moves'][0]['start_premium'] == 200
    assert selected['premium_moves'][0]['end_premium'] == 210
    assert selected['premium_moves'][0]['rise_pct'] == 5
    assert selected['verdict'] == 'WAIT'
    assert archived_theta_stall(archive, market, 'NIFTY', session, expiry, 25850)['status'] == 'NO_DATA'
    db.dispose()
