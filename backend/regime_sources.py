"""M4 daily market history built from original exchange files (offline, read-only build step).

Nothing here is run by the API. `python -m backend.regime_sources --out backend/regime_data` reads:

- NIFTY 50 annual price files (niftyindices.com) whose SHA-256 must equal reports/backfill_5y/spot_import.csv,
  and whose closes must equal the validated archive's imported_spot_history.csv;
- NSE daily index close reports (ind_close_all) whose SHA-256 must equal their acquisition receipts;
- NSE F&O bhavcopies listed in reports/backfill_5y/download_manifest.csv, whose SHA-256 must equal the manifest.

It writes one row per index and session: index OHLC with its source, and front-expiry option open interest
(nearest expiry strictly after the trade date, ATM +/- 10 listed strikes and the whole expiry). Missing values
stay blank; nothing is interpolated, carried forward or estimated. All input files are opened read-only.
"""
import argparse
import csv
import hashlib
import io
import json
from bisect import bisect_left
from collections import defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / 'reports/backfill_5y'
INDEX_REPORTS = Path('C:/nifty-research/nifty_research/history-2023-20261103/raw/indices')
NIFTY_ANNUAL = ROOT / 'data/raw/nifty_spot'
BUILD_VERSION = 'm4-history-1.0'
INDICES = ('NIFTY', 'BANKNIFTY')
REPORT_NAMES = {'NIFTY': 'NIFTY 50', 'BANKNIFTY': 'NIFTY BANK'}
WINDOW = 10   # listed strikes either side of ATM
FIELDS = ['index_symbol', 'trade_date', 'open', 'high', 'low', 'close', 'price_source', 'price_file', 'price_sha256',
          'front_expiry', 'front_dte', 'atm_reference', 'atm_strike', 'atm_ce_oi', 'atm_pe_oi', 'window_strikes', 'window_ce_oi', 'window_pe_oi',
          'window_ce_oi_change', 'window_pe_oi_change', 'expiry_strikes', 'expiry_ce_oi', 'expiry_pe_oi', 'expiry_ce_oi_change',
          'expiry_pe_oi_change', 'fo_underlying', 'fo_format', 'fo_file', 'fo_sha256', 'build_version']


def digest(path):
    with open(path, 'rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def number(text):
    try:
        value = Decimal(str(text).strip().replace(',', ''))
        return value if value.is_finite() else None
    except (InvalidOperation, AttributeError):
        return None


def text(value):
    return '' if value is None else format(value, 'f') if isinstance(value, Decimal) else str(value)


def iso(value):
    value = value.strip()
    for fmt in ('%Y-%m-%d', '%d-%b-%Y', '%d %b %Y', '%d-%m-%Y'):
        try:
            return datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            continue
    raise ValueError('UNPARSEABLE_DATE ' + value)


def read_annual(path):
    """niftyindices annual file: Index Name, Date, Open, High, Low, Close."""
    rows = {}
    with open(path, encoding='utf-8-sig', newline='') as f:
        for i, r in enumerate(csv.DictReader(f), 2):
            if r['Index Name'].strip().upper() != 'NIFTY 50':
                raise ValueError('UNEXPECTED_INDEX in ' + path.name)
            day = iso(r['Date'])
            if day in rows:
                raise ValueError('DUPLICATE_DATE %s in %s' % (day, path.name))
            rows[day] = dict(open=number(r['Open']), high=number(r['High']), low=number(r['Low']), close=number(r['Close']), row=i)
    return rows


def read_index_report(path):
    """NSE ind_close_all report: returns {index_symbol: ohlc} for NIFTY 50 and NIFTY BANK on the report date."""
    found = {}
    with open(path, encoding='utf-8-sig', newline='') as f:
        for i, r in enumerate(csv.DictReader(f), 2):
            name = r['Index Name'].strip().upper()
            for index, wanted in REPORT_NAMES.items():
                if name != wanted:
                    continue
                values = dict(day=iso(r['Index Date']), raw_date=r['Index Date'].strip(), open=number(r['Open Index Value']), high=number(r['High Index Value']),
                              low=number(r['Low Index Value']), close=number(r['Closing Index Value']), row=i)
                previous = found.get(index)
                if previous and {k: previous[k] for k in ('day', 'open', 'high', 'low', 'close')} != {k: values[k] for k in ('day', 'open', 'high', 'low', 'close')}:
                    raise ValueError('CONFLICTING_DUPLICATE %s in %s' % (index, path.name))
                found.setdefault(index, values)   # exact duplicate rows occur in some NSE reports
    return found


def fo_member(path):
    archive = ZipFile(path)
    members = [m for m in archive.infolist() if not m.is_dir() and m.filename.lower().endswith('.csv')]
    if len(members) != 1:
        raise ValueError('EXPECTED_ONE_CSV_MEMBER ' + str(path))
    return archive, members[0]


def read_fo(path, day):
    """Index option rows for NIFTY and BANKNIFTY: {index: [(expiry, strike, side, oi, oi_change)]}, plus UDiFF underlying."""
    options, underlying = defaultdict(list), defaultdict(set)
    archive, member = fo_member(path)
    with archive, archive.open(member) as binary, io.TextIOWrapper(binary, encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        fields = set(reader.fieldnames or [])
        if {'INSTRUMENT', 'SYMBOL', 'EXPIRY_DT', 'STRIKE_PR', 'OPTION_TYP', 'OPEN_INT', 'CHG_IN_OI', 'TIMESTAMP'} <= fields:
            fmt = 'legacy'
        elif {'TradDt', 'FinInstrmTp', 'TckrSymb', 'FininstrmActlXpryDt', 'StrkPric', 'OptnTp', 'OpnIntrst', 'ChngInOpnIntrst', 'UndrlygPric', 'Sgmt', 'Src'} <= fields:
            fmt = 'udiff'
        else:
            raise ValueError('UNKNOWN_FO_HEADERS ' + str(path))
        for i, r in enumerate(reader, 2):
            if fmt == 'legacy':
                if r['INSTRUMENT'] != 'OPTIDX' or r['SYMBOL'] not in INDICES:
                    continue
                if iso(r['TIMESTAMP']) != day:
                    raise ValueError('TRADE_DATE_MISMATCH %s row %d' % (path, i))
                index, expiry, strike, side, oi, change = r['SYMBOL'], iso(r['EXPIRY_DT']), r['STRIKE_PR'], r['OPTION_TYP'], r['OPEN_INT'], r['CHG_IN_OI']
            else:
                if r['TckrSymb'] not in INDICES or r['FinInstrmTp'] not in ('IDO', 'IDF'):
                    continue
                if iso(r['TradDt']) != day:
                    raise ValueError('TRADE_DATE_MISMATCH %s row %d' % (path, i))
                if (r['Sgmt'], r['Src']) != ('FO', 'NSE'):
                    raise ValueError('UNEXPECTED_SEGMENT_OR_SOURCE %s row %d' % (path, i))
                value = number(r['UndrlygPric'])
                if value is not None:
                    underlying[r['TckrSymb']].add(value)
                if r['FinInstrmTp'] != 'IDO':
                    continue
                index, expiry, strike, side, oi, change = r['TckrSymb'], iso(r['FininstrmActlXpryDt']), r['StrkPric'], r['OptnTp'], r['OpnIntrst'], r['ChngInOpnIntrst']
            k = number(strike)
            if k is None or k <= 0 or side not in ('CE', 'PE'):
                raise ValueError('BAD_CONTRACT_ID %s row %d' % (path, i))
            options[index].append((expiry, k, side, number(oi), number(change)))
    for index, values in underlying.items():
        if len(values) != 1:
            raise ValueError('INCONSISTENT_UNDERLYING %s %s' % (index, path))
    return fmt, options, {i: next(iter(v)) for i, v in underlying.items()}


def front_expiry_oi(rows, day, reference):
    """Nearest expiry strictly after `day`; ATM +/- WINDOW listed strikes (both legs listed) and whole-expiry sums."""
    expiries = sorted({e for e, *_ in rows if e > day})
    if not expiries:
        return None
    front = expiries[0]
    legs = defaultdict(dict)
    for expiry, strike, side, oi, change in rows:
        if expiry == front:
            if side in legs[strike]:
                raise ValueError('DUPLICATE_CONTRACT %s %s %s' % (front, strike, side))
            legs[strike][side] = (oi, change)
    strikes = sorted(s for s, v in legs.items() if {'CE', 'PE'} <= v.keys())
    out = dict(front_expiry=front, expiry_strikes=len(strikes))

    def total(selected, side, item):
        values = [legs[s][side][item] for s in selected]
        return None if any(v is None for v in values) or not values else sum(values)
    for side in ('CE', 'PE'):
        out['expiry_%s_oi' % side.lower()] = total(strikes, side, 0)
        out['expiry_%s_oi_change' % side.lower()] = total(strikes, side, 1)
    if reference is None or not strikes:
        return out
    atm = min(strikes, key=lambda s: (abs(s - reference), s))   # exact tie -> lower strike
    n = strikes.index(atm)
    window = strikes[max(0, n - WINDOW):n + WINDOW + 1]
    out.update(atm_strike=atm, atm_ce_oi=legs[atm]['CE'][0], atm_pe_oi=legs[atm]['PE'][0], window_strikes=len(window))
    for side in ('CE', 'PE'):
        out['window_%s_oi' % side.lower()] = total(window, side, 0)
        out['window_%s_oi_change' % side.lower()] = total(window, side, 1)
    return out


def sessions_calendar():
    from backend.market_calendar import Calendar
    return Calendar()


def build(out_dir, index_reports=INDEX_REPORTS, annual_dir=NIFTY_ANNUAL, limit=None):
    checks = dict(build_version=BUILD_VERSION, started_utc=datetime.now(timezone.utc).isoformat(), failures=[])
    # 1. NIFTY annual OHLC: digests must match the validated archive's spot import record.
    expected = {r['file']: r['sha256'] for r in csv.DictReader(open(ARCHIVE / 'spot_import.csv', encoding='utf-8-sig'))}
    nifty = {}
    annual = []
    for name, sha in sorted(expected.items()):
        path = annual_dir / name
        actual = digest(path)
        annual.append(dict(file=name, sha256=actual, expected=sha, match=actual == sha))
        if actual != sha:
            raise ValueError('NIFTY_ANNUAL_CHECKSUM_MISMATCH ' + name)
        for day, r in read_annual(path).items():
            if day in nifty:
                raise ValueError('NIFTY_ANNUAL_DUPLICATE ' + day)
            nifty[day] = dict(r, file=name, sha256=actual)
    archive_close = {r['trade_date']: Decimal(r['nifty_close']) for r in csv.DictReader(open(ARCHIVE / 'imported_spot_history.csv', encoding='utf-8-sig'))}
    close_mismatch = [d for d, c in archive_close.items() if d not in nifty or nifty[d]['close'] != c]
    checks['nifty_annual'] = dict(files=annual, sessions=len(nifty), archive_sessions=len(archive_close), archive_close_mismatches=close_mismatch,
                                  missing_ohlc=[d for d, r in nifty.items() if None in (r['open'], r['high'], r['low'], r['close'])])
    if close_mismatch:
        raise ValueError('NIFTY_CLOSE_DOES_NOT_MATCH_ARCHIVE')
    # 2. NSE index close reports, each verified against its acquisition receipt.
    reports, report_checks = defaultdict(dict), dict(files=0, checksum_failures=[], date_mismatches=[], transposed_dates=[], nifty_close_mismatches=[])
    for path in sorted(index_reports.glob('*.csv')):
        receipt = json.loads(Path(str(path) + '.provenance.json').read_text(encoding='utf-8'))
        actual = digest(path)
        report_checks['files'] += 1
        if receipt.get('sha256') != actual:
            report_checks['checksum_failures'].append(path.name)
            continue
        stem = path.stem
        named = 'ind_close_all_%s%s%s.csv' % (stem[8:10], stem[5:7], stem[:4])
        if not (receipt.get('url') or '').endswith('/' + named):
            report_checks['date_mismatches'].append(dict(file=path.name, reason='RECEIPT_URL_DATE'))
            continue
        for index, r in read_index_report(path).items():
            if r['day'] != stem:
                # A few NSE reports print the date month-first; accept only the exact transposition of the
                # receipt's date, and only when the report's NIFTY 50 close equals the validated close.
                mm, dd, yyyy = r['raw_date'].split('-')
                if '%s-%s-%s' % (yyyy, mm, dd) != stem:
                    report_checks['date_mismatches'].append(dict(file=path.name, reason='INDEX_DATE', raw=r['raw_date']))
                    continue
                report_checks['transposed_dates'].append(dict(file=path.name, index=index, raw=r['raw_date']))
                r = dict(r, day=stem, date_note='MONTH_FIRST_IN_SOURCE')
            reports[index][stem] = dict(r, file=receipt.get('url') or path.name, sha256=actual)
    for day, r in reports['NIFTY'].items():
        if day in nifty and nifty[day]['close'] != r['close']:
            report_checks['nifty_close_mismatches'].append(dict(day=day, annual=text(nifty[day]['close']), report=text(r['close'])))
    transposed = {t['file'][:-4] for t in report_checks['transposed_dates']}
    if any(d in transposed for d in (m['day'] for m in report_checks['nifty_close_mismatches'])) or any(d not in nifty for d in transposed):
        raise ValueError('TRANSPOSED_REPORT_NOT_CONFIRMED_BY_VALIDATED_CLOSE')
    report_checks.update(sessions={i: len(v) for i, v in reports.items()}, first={i: min(v) for i, v in reports.items() if v}, last={i: max(v) for i, v in reports.items() if v})
    checks['index_reports'] = report_checks
    if report_checks['checksum_failures'] or report_checks['date_mismatches']:
        raise ValueError('INDEX_REPORT_VERIFICATION_FAILED')
    # 3. F&O bhavcopies from the validated archive manifest.
    manifest = [r for r in csv.DictReader(open(ARCHIVE / 'download_manifest.csv', encoding='utf-8-sig')) if r['dataset'] == 'FO' and r['status'] == 'VALIDATED']
    if limit:
        manifest = manifest[-limit:]
    calendar = sessions_calendar()
    pairs = {r['trade_date']: r for r in csv.DictReader(open(ARCHIVE / 'atm_pairs_5y.csv', encoding='utf-8-sig')) if r['quality_status'] == 'VALID'}
    fo_checks = dict(files=0, checksum_failures=[], atm_oi_compared=0, atm_oi_mismatches=[], strike_differs_from_gate_b=0,
                     underlying=dict(NIFTY=dict(compared=0, mismatches=[]), BANKNIFTY=dict(compared=0, mismatches=[])))
    derived = {}
    for m in manifest:
        day, path = m['trade_date'], Path(m['path'])
        actual = digest(path)
        fo_checks['files'] += 1
        if actual != m['sha256']:
            fo_checks['checksum_failures'].append(day)
            continue
        fmt, options, underlying = read_fo(path, day)
        for index in INDICES:
            official = nifty.get(day, {}).get('close') if index == 'NIFTY' else reports['BANKNIFTY'].get(day, {}).get('close')
            fo_u = underlying.get(index)
            if fo_u is not None and official is not None:
                fo_checks['underlying'][index]['compared'] += 1
                if fo_u != official:
                    fo_checks['underlying'][index]['mismatches'].append(dict(day=day, fo=text(fo_u), official=text(official)))
            result = front_expiry_oi(options.get(index, []), day, official if official is not None else fo_u)
            if result is None:
                continue
            if result.get('atm_strike') is not None:
                result['atm_reference'] = 'OFFICIAL_CLOSE' if official is not None else 'FO_UNDERLYING'
            result.update(fo_underlying=fo_u, fo_format=fmt, fo_file=Path(m['path']).name, fo_sha256=actual,
                          front_dte=calendar.dte(date.fromisoformat(day), date.fromisoformat(result['front_expiry'])))
            derived[(index, day)] = result
            pair = pairs.get(day)
            if index == 'NIFTY' and pair and pair['expiry_date'] == result['front_expiry'] and result.get('atm_strike') is not None:
                if Decimal(pair['atm_strike']) != result['atm_strike']:
                    fo_checks['strike_differs_from_gate_b'] += 1
                else:
                    fo_checks['atm_oi_compared'] += 1
                    if (Decimal(pair['ce_oi']), Decimal(pair['pe_oi'])) != (result['atm_ce_oi'], result['atm_pe_oi']):
                        fo_checks['atm_oi_mismatches'].append(day)
    checks['fo'] = fo_checks
    if fo_checks['checksum_failures'] or fo_checks['atm_oi_mismatches']:
        raise ValueError('FO_VERIFICATION_FAILED')
    bank_fo_ok = not fo_checks['underlying']['BANKNIFTY']['mismatches'] and fo_checks['underlying']['BANKNIFTY']['compared'] > 0
    # 4. Assemble one row per index/session. Price precedence is explicit; absent values stay blank.
    rows = []
    days = sorted(set(nifty) | {d for i, d in derived} | set(reports['BANKNIFTY']))
    for index in INDICES:
        for day in days:
            if index == 'NIFTY':
                price = nifty.get(day)
                source = 'NIFTY_INDICES_ANNUAL' if price else None
            else:
                price = reports['BANKNIFTY'].get(day)
                source = 'NSE_INDEX_CLOSE_REPORT' if price else None
                fo = derived.get((index, day), {})
                if price is None and bank_fo_ok and fo.get('fo_underlying') is not None:
                    price = dict(open=None, high=None, low=None, close=fo['fo_underlying'], file=fo['fo_file'], sha256=fo['fo_sha256'])
                    source = 'NSE_FO_UNDERLYING'
            oi = dict(derived.get((index, day), {}))
            if oi.get('atm_reference') == 'FO_UNDERLYING' and not bank_fo_ok:
                # The F&O underlying did not reconcile with official closes: no ATM window from it.
                for k in [k for k in oi if k.startswith('window_') or k.startswith('atm_')]:
                    oi.pop(k)
            if not price and not oi:
                continue
            row = dict(index_symbol=index, trade_date=day, price_source=source or 'NONE', build_version=BUILD_VERSION,
                       price_file=(price or {}).get('file', ''), price_sha256=(price or {}).get('sha256', ''))
            for k in ('open', 'high', 'low', 'close'):
                row[k] = (price or {}).get(k)
            for k in FIELDS:
                if k in oi:
                    row[k] = oi[k]
            rows.append({k: text(row.get(k)) for k in FIELDS})
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / 'daily_history.csv'
    with open(target, 'w', encoding='utf-8', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS, lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)
    summary = {}
    for index in INDICES:
        mine = [r for r in rows if r['index_symbol'] == index]
        closes = [r for r in mine if r['close']]
        summary[index] = dict(rows=len(mine), closes=len(closes), first_close=closes[0]['trade_date'] if closes else None,
                              last_close=closes[-1]['trade_date'] if closes else None, ohlc=sum(bool(r['high']) for r in mine),
                              window_oi=sum(bool(r['window_ce_oi']) for r in mine), expiry_oi=sum(bool(r['expiry_ce_oi']) for r in mine),
                              price_sources=dict(sorted({s: sum(r['price_source'] == s for r in mine) for s in {r['price_source'] for r in mine}}.items())))
    meta = dict(build_version=BUILD_VERSION, created_utc=datetime.now(timezone.utc).isoformat(), file='daily_history.csv',
                sha256=digest(target), rows=len(rows), window_strikes_each_side=WINDOW, summary=summary,
                bank_fo_underlying_used=bank_fo_ok,
                definitions=dict(front_expiry='Nearest listed expiry strictly after the trade date (same rule as Gate B and M3).',
                                 atm='Nearest listed strike with both CE and PE to the official index close; exact tie takes the lower strike.',
                                 window='ATM +/- %d listed strikes (both legs listed) on the front expiry.' % WINDOW,
                                 oi='Exchange-reported open interest and change in open interest (units as published).',
                                 prices='NIFTY: niftyindices annual files (closes equal the validated archive). BANK NIFTY: NSE index close reports; '
                                        'NSE F&O underlying price only for sessions without a report and only when it equals every overlapping report.'))
    (out_dir / 'manifest.json').write_text(json.dumps(meta, indent=2), encoding='utf-8')
    checks['finished_utc'] = datetime.now(timezone.utc).isoformat()
    checks['output'] = meta
    return checks


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--out', type=Path, default=ROOT / 'backend/regime_data')
    parser.add_argument('--evidence', type=Path, default=ROOT / 'reports/m4/history-build.json')
    parser.add_argument('--index-reports', type=Path, default=INDEX_REPORTS)
    parser.add_argument('--limit', type=int)
    args = parser.parse_args()
    result = build(args.out, args.index_reports, limit=args.limit)
    args.evidence.parent.mkdir(parents=True, exist_ok=True)
    args.evidence.write_text(json.dumps(result, indent=2, default=str), encoding='utf-8')
    print(json.dumps(result['output']['summary'], indent=2))
