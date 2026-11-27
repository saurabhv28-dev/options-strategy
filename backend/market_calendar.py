"""Explicit exchange calendar: uncovered dates fail closed."""
import csv
import json
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

IST = ZoneInfo('Asia/Kolkata')

class Calendar:
    def __init__(self, sessions=None):
        self.sessions = sessions or {}
        if sessions is None:
            root = Path(__file__).resolve().parents[1]
            history = root / 'reports/backfill_5y/coverage_by_date.csv'
            if not history.exists(): history = Path('/archive/coverage_by_date.csv')
            if history.exists():
                for r in csv.DictReader(history.open()):
                    self.sessions[r['trade_date']] = {'open': r['is_open'] == 'True', 'start': '09:15', 'end': '15:30', 'source': r['source'], 'special': r['special'] == 'True'}
            path = Path(__file__).parent / 'nse_calendar.json'
            if path.exists(): self.sessions.update(json.loads(path.read_text()))

    def dte(self, today, expiry):
        if expiry < today: return None
        days = [today + timedelta(days=i) for i in range((expiry-today).days+1)]
        if any(str(d) not in self.sessions for d in days): return None
        return sum(self.sessions[str(d)]['open'] for d in days[1:])

    def state(self, now):
        local = now.astimezone(IST)
        s = self.sessions.get(str(local.date()))
        if not s or (s.get('special') and not s.get('verified_hours')):
            return False, 'CALENDAR_UNVERIFIED'
        opened = s['open'] and time.fromisoformat(s['start']) <= local.time().replace(tzinfo=None) < time.fromisoformat(s['end'])
        return opened, 'SPECIAL' if s.get('special') else 'REGULAR' if s['open'] else 'HOLIDAY'
