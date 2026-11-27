"""Loads the verified M4 daily history artifact and builds point-in-time histories (no network, no writes)."""
import csv
import hashlib
import json
from datetime import date
from pathlib import Path

from backend.regime_engine import DailyHistory, TradingCalendar

DATA = Path(__file__).resolve().parent / 'regime_data'


class ArtifactError(Exception):
    pass


def load_artifact(folder=DATA):
    """Rows of daily_history.csv after checking its SHA-256 against manifest.json (fails closed)."""
    manifest_path = folder / 'manifest.json'
    if not manifest_path.exists():
        raise ArtifactError('HISTORY_ARTIFACT_MISSING')
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    path = folder / manifest['file']
    blob = path.read_bytes() if path.exists() else None
    if blob is None:
        raise ArtifactError('HISTORY_ARTIFACT_MISSING')
    actual = hashlib.sha256(blob).hexdigest()
    if actual != manifest['sha256']:
        raise ArtifactError('HISTORY_ARTIFACT_CHECKSUM_MISMATCH')
    rows = list(csv.DictReader(blob.decode('utf-8').splitlines()))
    if len(rows) != manifest['rows']:
        raise ArtifactError('HISTORY_ARTIFACT_ROW_COUNT_MISMATCH')
    for r in rows:
        r['source_kind'] = 'VERIFIED_ARTIFACT'
        r['close_status'] = 'OFFICIAL' if r.get('close') else None
    return manifest, rows


def master_sessions(calendar, rows):
    """NIFTY history sessions (every published trading day) plus open days of the verified exchange calendar."""
    days = {r['trade_date'] for r in rows if r['index_symbol'] == 'NIFTY' and r.get('close')}
    days |= {d for d, s in calendar.sessions.items() if s['open']}
    return sorted(days)


def trading_calendar(calendar, rows):
    nifty = sorted(r['trade_date'] for r in rows if r['index_symbol'] == 'NIFTY' and r.get('close'))
    return TradingCalendar(calendar, nifty)


def merge_live_bars(rows, bars, official_only=False):
    """Verified rows win. Live bars add sessions after (or missing from) the artifact. Conflicts are reported."""
    by_key = {(r['index_symbol'], r['trade_date']): dict(r) for r in rows}
    conflicts = []
    for b in bars:
        key = (b['index_symbol'], str(b['session_date']))
        live = dict(index_symbol=key[0], trade_date=key[1], open=b.get('open'), high=b.get('high'), low=b.get('low'),
                    close=b.get('close'), price_source=b.get('price_source'), close_status=b.get('close_status'),
                    front_expiry=str(b['front_expiry']) if b.get('front_expiry') else None, window_strikes=b.get('window_strikes'),
                    window_ce_oi=b.get('window_ce_oi'), window_pe_oi=b.get('window_pe_oi'), oi_source='KITE_LIVE_OI', source_kind='LIVE_SESSION_BAR')
        if official_only and live['close_status'] != 'OFFICIAL':
            live['close'] = None
            live['open'] = live['high'] = live['low'] = None
        current = by_key.get(key)
        if current and current.get('close'):
            if live.get('close') is not None and b.get('close_status') == 'OFFICIAL' and float(live['close']) != float(current['close']):
                conflicts.append(dict(index=key[0], session=key[1], verified=current['close'], live=str(live['close'])))
            continue
        if current:
            merged = dict(current)
            for k, v in live.items():
                if v not in (None, '') and merged.get(k) in (None, ''):
                    merged[k] = v
            by_key[key] = merged
        else:
            by_key[key] = live
    return list(by_key.values()), conflicts


def build_history(calendar, rows, bars=(), official_only=False, extra_sessions=()):
    merged, conflicts = merge_live_bars(rows, bars, official_only)
    sessions = sorted(set(master_sessions(calendar, rows)) | set(extra_sessions))
    return DailyHistory(merged, sessions), conflicts


def validated_pairs(snapshot):
    """Gate B validated NIFTY ATM pairs (trade_date as date) from the M3 HistoryStore snapshot."""
    if snapshot is None or not snapshot.raw_available:
        return []
    return sorted(snapshot.pairs, key=lambda p: p['trade_date'])


def pairs_from_csv(path):
    from backend.premium_history import parse_pair
    rows = [parse_pair(r) for r in csv.DictReader(open(path, encoding='utf-8-sig')) if r['quality_status'] == 'VALID']
    return sorted(rows, key=lambda p: p['trade_date'])


def pairs_digest(pairs):
    return hashlib.sha256(json.dumps([[str(p['trade_date']), p['dte'], p['straddle_pct_spot']] for p in pairs]).encode()).hexdigest()


def as_date(value):
    return value if isinstance(value, date) else date.fromisoformat(str(value))
