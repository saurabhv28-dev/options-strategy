"""Convert real Bank Nifty SQL dumps from data.zip into replay-ready CSV feeds.

Reads the 47 market_data_banknifty SQL files, extracts second-by-second
spot + CE/PE prices, identifies ATM strike, computes correct DTE from actual
Thursday expiry dates, and outputs feeds in the same CSV format the replay
engine consumes.

Feeds are grouped by expiry week. Each day becomes one feed file.
"""
import csv, json, math, re, statistics, zipfile
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from pathlib import Path

ZIP_PATH = Path(r"C:\pandrive\data.zip")
OUT_DIR = Path(r"C:\options-strategy\backend\synth\real_feeds")
LOT_SIZE = 25
SLIPPAGE_PER_SIDE = 0.5

MARKET_OPEN = time(9, 15, 0)
MARKET_CLOSE = time(15, 30, 0)

# BN weekly expiry is every Thursday
# These are the actual Thursday expiries covering Jul-Oct 2023
BN_EXPIRY_THURSDAYS = [
    date(2023, 7, 6), date(2023, 7, 13), date(2023, 7, 20), date(2023, 7, 27),
    date(2023, 8, 3), date(2023, 8, 10), date(2023, 8, 17), date(2023, 8, 24),
    date(2023, 8, 31),
    date(2023, 9, 7), date(2023, 9, 14), date(2023, 9, 21), date(2023, 9, 28),
    date(2023, 10, 5), date(2023, 10, 12),
]


def find_expiry_for_date(trade_date: date) -> date:
    """Find the next Thursday expiry on or after trade_date."""
    for exp in BN_EXPIRY_THURSDAYS:
        if exp >= trade_date:
            return exp
    raise ValueError(f"No expiry found for {trade_date}")


def compute_dte_bucket(trade_date: date, expiry: date) -> str:
    """Compute DTE bucket from actual calendar days to expiry.

    DTE5=Friday (5 calendar days to Thu), DTE4=Monday, DTE3=Tuesday,
    DTE2=Wednesday, DTE1=Thursday (expiry day).
    """
    cal_days = (expiry - trade_date).days
    # Map weekday to expected DTE
    weekday = trade_date.weekday()  # 0=Mon ... 6=Sun
    day_to_dte = {4: "DTE5", 0: "DTE4", 1: "DTE3", 2: "DTE2", 3: "DTE1"}
    if weekday in day_to_dte:
        return day_to_dte[weekday]
    # Fallback: map by calendar days
    if cal_days >= 5:
        return "DTE5"
    elif cal_days >= 4:
        return "DTE4"
    elif cal_days >= 3:
        return "DTE3"
    elif cal_days >= 2:
        return "DTE2"
    else:
        return "DTE1"


def parse_sql_file(sql_text: str) -> tuple[list[str], list[list[str]]]:
    """Parse a MySQL dump to extract column names and data rows."""
    # Extract column names from CREATE TABLE
    ct_match = re.search(r'CREATE TABLE.*?\((.*?)\)\s*ENGINE', sql_text, re.DOTALL)
    if not ct_match:
        raise ValueError("No CREATE TABLE found")
    cols = re.findall(r'`([^`]+)`', ct_match.group(1))

    # Extract data rows from INSERT statements
    all_rows = []
    for ins_match in re.finditer(r'VALUES\s*(.*?);', sql_text, re.DOTALL):
        values_block = ins_match.group(1)
        for row_match in re.finditer(r'\(([^)]+)\)', values_block):
            vals = []
            for v in row_match.group(1).split(','):
                v = v.strip().strip("'")
                vals.append(v)
            all_rows.append(vals)

    return cols, all_rows


def extract_strikes(cols: list[str]) -> tuple[dict[int, int], dict[int, int]]:
    """Extract CE and PE strike -> column index mappings from column names."""
    ce_strikes = {}
    pe_strikes = {}
    for i, col in enumerate(cols):
        if col.startswith('C') and col[1:].isdigit():
            ce_strikes[int(col[1:])] = i
        elif col.startswith('P') and col[1:].isdigit():
            pe_strikes[int(col[1:])] = i
    return ce_strikes, pe_strikes


def find_spot_col(cols: list[str]) -> int:
    """Find the BANKNIFTY spot column index."""
    for i, col in enumerate(cols):
        if col == 'BANKNIFTY':
            return i
    raise ValueError("No BANKNIFTY column found")


def find_atm_strike(spot: float, ce_strikes: dict[int, int], pe_strikes: dict[int, int]) -> int | None:
    """Find ATM strike: closest to spot where both CE and PE exist."""
    common = set(ce_strikes.keys()) & set(pe_strikes.keys())
    if not common:
        return None
    return min(common, key=lambda s: abs(s - spot))


def convert_one_file(sql_text: str, filename: str) -> dict | None:
    """Convert one SQL file into a feed dict with rows and metadata."""
    cols, raw_rows = parse_sql_file(sql_text)
    if not raw_rows:
        return None

    ce_strikes, pe_strikes = extract_strikes(cols)
    spot_col = find_spot_col(cols)
    date_col = 0  # Always first column

    # Parse date from filename: MM-DD-YYYY
    dm = re.search(r'(\d{2})-(\d{2})-(\d{4})', filename)
    if not dm:
        return None
    trade_date = date(int(dm.group(3)), int(dm.group(1)), int(dm.group(2)))

    # Find expiry and DTE
    try:
        expiry = find_expiry_for_date(trade_date)
    except ValueError:
        return None
    dte_bucket = compute_dte_bucket(trade_date, expiry)

    # Parse all rows, filter to valid timestamps
    parsed = []
    for raw in raw_rows:
        try:
            ts_str = raw[date_col].strip()
            # Format: MM-DD-YYYY HH:MM:SS
            ts = datetime.strptime(ts_str, "%m-%d-%Y %H:%M:%S")
            spot = float(raw[spot_col])
            if spot <= 0:
                continue
            parsed.append((ts, spot, raw))
        except (ValueError, IndexError):
            continue

    if not parsed:
        return None

    # Sort by timestamp
    parsed.sort(key=lambda x: x[0])

    # Determine ATM strike from opening spot
    open_spot = parsed[0][1]
    atm_strike = find_atm_strike(open_spot, ce_strikes, pe_strikes)
    if atm_strike is None:
        return None

    ce_col = ce_strikes[atm_strike]
    pe_col = pe_strikes[atm_strike]

    # Build feed rows
    feed_rows = []
    first_ce = None
    first_pe = None
    prev_ts = None
    skipped = 0

    for ts, spot, raw in parsed:
        try:
            ce = float(raw[ce_col])
            pe = float(raw[pe_col])
        except (ValueError, IndexError):
            skipped += 1
            continue

        if ce <= 0 or pe <= 0:
            skipped += 1
            continue

        # Deduplicate: skip if same second as previous
        if prev_ts and ts == prev_ts:
            continue
        prev_ts = ts

        if first_ce is None:
            first_ce = ce
            first_pe = pe

        entry_prem = first_ce + first_pe
        current_prem = ce + pe
        pnl = (entry_prem - current_prem) * LOT_SIZE

        feed_rows.append(dict(
            timestamp=ts.strftime("%Y-%m-%d %H:%M:%S"),
            spot=round(spot, 2),
            call_strike=atm_strike,
            call_ltp=round(ce, 2),
            call_qty=LOT_SIZE,
            put_strike=atm_strike,
            put_ltp=round(pe, 2),
            put_qty=LOT_SIZE,
            pnl=round(pnl, 2),
            spot_change=round(spot - parsed[0][1], 2),
        ))

    if len(feed_rows) < 100:
        return None

    # Compute stats
    entry_prem = feed_rows[0]["call_ltp"] + feed_rows[0]["put_ltp"]
    exit_prem = feed_rows[-1]["call_ltp"] + feed_rows[-1]["put_ltp"]
    decay = (entry_prem - exit_prem) / entry_prem * 100 if entry_prem > 0 else 0

    spots = [r["spot"] for r in feed_rows]
    spot_range = max(spots) - min(spots)

    # Parity residuals
    parity_residuals = []
    for r in feed_rows:
        gap = abs((r["call_ltp"] - r["put_ltp"]) - (r["spot"] - r["call_strike"]))
        parity_residuals.append(gap)

    return dict(
        trade_date=trade_date,
        expiry=expiry,
        dte_bucket=dte_bucket,
        atm_strike=atm_strike,
        rows=feed_rows,
        n_rows=len(feed_rows),
        skipped=skipped,
        spot_open=spots[0],
        spot_close=spots[-1],
        spot_range=round(spot_range, 2),
        entry_premium=round(entry_prem, 2),
        exit_premium=round(exit_prem, 2),
        decay_pct=round(decay, 2),
        max_parity_gap=round(max(parity_residuals), 2),
        median_parity_gap=round(statistics.median(parity_residuals), 2),
        filename=filename,
        all_ce_strikes=sorted(ce_strikes.keys()),
        all_pe_strikes=sorted(pe_strikes.keys()),
    )


def classify_regime(feed: dict) -> str:
    """Classify the intraday regime from real data characteristics."""
    spots = [r["spot"] for r in feed["rows"]]
    n = len(spots)
    if n < 100:
        return "calm"

    # Spot range as pct of opening spot
    range_pct = feed["spot_range"] / spots[0] * 100

    # Directional drift: net move as pct of range
    net_move = abs(spots[-1] - spots[0])
    directional_ratio = net_move / feed["spot_range"] if feed["spot_range"] > 0 else 0

    # Count reversals (sign changes in 5-min returns)
    window = 300  # 5 minutes
    returns = []
    for i in range(window, n, window):
        returns.append(spots[i] - spots[i - window])
    reversals = sum(1 for i in range(1, len(returns)) if returns[i] * returns[i-1] < 0)
    reversal_rate = reversals / max(len(returns) - 1, 1)

    if range_pct > 1.5:
        return "volatile"
    elif reversal_rate > 0.55:
        return "whipsaw"
    elif directional_ratio > 0.6:
        return "trending"
    else:
        return "calm"


def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    print(f"Reading BN files from {ZIP_PATH}...")
    with zipfile.ZipFile(ZIP_PATH) as zf:
        bn_files = sorted([n for n in zf.namelist() if 'market_data_banknifty' in n])
        print(f"Found {len(bn_files)} BN files")

        feeds = []
        for fname in bn_files:
            print(f"  Processing {fname}...", end=" ")
            sql_text = zf.read(fname).decode('utf-8', errors='replace')
            result = convert_one_file(sql_text, fname)
            if result is None:
                print("SKIP (insufficient data)")
                continue
            result["regime"] = classify_regime(result)
            feeds.append(result)
            print(f"OK: {result['n_rows']} rows, {result['dte_bucket']}, "
                  f"{result['regime']}, strike={result['atm_strike']}, "
                  f"premium={result['entry_premium']:.0f}->{result['exit_premium']:.0f} "
                  f"({result['decay_pct']:.1f}% decay)")

    # Sort by date
    feeds.sort(key=lambda f: f["trade_date"])

    # Deduplicate: if two files for the same date, keep the one with more rows
    deduped = {}
    for f in feeds:
        key = f["trade_date"]
        if key not in deduped or f["n_rows"] > deduped[key]["n_rows"]:
            if key in deduped:
                print(f"  Dedup: {f['trade_date']} — keeping {f['n_rows']} rows over {deduped[key]['n_rows']}")
            deduped[key] = f
    feeds = sorted(deduped.values(), key=lambda f: f["trade_date"])

    # Group by expiry week
    by_expiry = defaultdict(list)
    for f in feeds:
        by_expiry[f["expiry"]].append(f)

    # Identify complete expiry weeks (all 5 trading days present)
    complete_weeks = {}
    for exp, week_feeds in sorted(by_expiry.items()):
        dtes = {f["dte_bucket"] for f in week_feeds}
        is_complete = dtes == {"DTE5", "DTE4", "DTE3", "DTE2", "DTE1"}
        print(f"\nExpiry {exp}: {len(week_feeds)} days, DTEs={sorted(dtes)}, "
              f"complete={'YES' if is_complete else 'NO'}")
        if is_complete:
            complete_weeks[exp] = week_feeds

    # Write all feeds as CSVs + manifest
    feed_id = 0
    manifest = []

    # First: complete expiry weeks (numbered from 21 to avoid clash with synthetic 1-20)
    for exp in sorted(complete_weeks.keys()):
        week_feeds = complete_weeks[exp]
        week_feeds.sort(key=lambda f: f["trade_date"])
        for f in week_feeds:
            feed_id += 1
            fname = f"real_{feed_id:02d}_{f['dte_bucket']}_{f['regime']}_{exp.isoformat()}.csv"
            fpath = OUT_DIR / fname
            with open(fpath, "w", newline="") as csvf:
                writer = csv.DictWriter(csvf, fieldnames=f["rows"][0].keys())
                writer.writeheader()
                writer.writerows(f["rows"])

            entry = dict(
                feed_id=feed_id,
                filename=fname,
                source_type="REAL",
                dte_bucket=f["dte_bucket"],
                regime=f["regime"],
                n_rows=f["n_rows"],
                trade_date=f["trade_date"].isoformat(),
                expiry_date=exp.isoformat(),
                spot_open=f["spot_open"],
                spot_close=f["spot_close"],
                spot_range=f["spot_range"],
                call_strike=f["atm_strike"],
                entry_premium=f["entry_premium"],
                exit_premium=f["exit_premium"],
                decay_pct=f["decay_pct"],
                max_parity_gap=f["max_parity_gap"],
                median_parity_gap=f["median_parity_gap"],
                lot_size=LOT_SIZE,
                slippage_per_side=SLIPPAGE_PER_SIDE,
                all_ce_strikes=f["all_ce_strikes"],
                all_pe_strikes=f["all_pe_strikes"],
                source_file=f["filename"],
            )
            manifest.append(entry)
            print(f"  Feed {feed_id:02d}: {fname}")

    # Also write remaining feeds (non-complete weeks)
    for exp in sorted(by_expiry.keys()):
        if exp in complete_weeks:
            continue
        for f in sorted(by_expiry[exp], key=lambda x: x["trade_date"]):
            feed_id += 1
            fname = f"real_{feed_id:02d}_{f['dte_bucket']}_{f['regime']}_{exp.isoformat()}.csv"
            fpath = OUT_DIR / fname
            with open(fpath, "w", newline="") as csvf:
                writer = csv.DictWriter(csvf, fieldnames=f["rows"][0].keys())
                writer.writeheader()
                writer.writerows(f["rows"])

            entry = dict(
                feed_id=feed_id,
                filename=fname,
                source_type="REAL",
                dte_bucket=f["dte_bucket"],
                regime=f["regime"],
                n_rows=f["n_rows"],
                trade_date=f["trade_date"].isoformat(),
                expiry_date=exp.isoformat(),
                spot_open=f["spot_open"],
                spot_close=f["spot_close"],
                spot_range=f["spot_range"],
                call_strike=f["atm_strike"],
                entry_premium=f["entry_premium"],
                exit_premium=f["exit_premium"],
                decay_pct=f["decay_pct"],
                max_parity_gap=f["max_parity_gap"],
                median_parity_gap=f["median_parity_gap"],
                lot_size=LOT_SIZE,
                slippage_per_side=SLIPPAGE_PER_SIDE,
                all_ce_strikes=f["all_ce_strikes"],
                all_pe_strikes=f["all_pe_strikes"],
                source_file=f["filename"],
            )
            manifest.append(entry)
            print(f"  Feed {feed_id:02d}: {fname} (partial week)")

    # Write manifest
    manifest_path = OUT_DIR / "manifest.json"
    with open(manifest_path, "w") as f:
        json.dump(manifest, f, indent=2)

    # Summary
    print(f"\n{'='*60}")
    print(f"REAL FEED CONVERSION COMPLETE")
    print(f"{'='*60}")
    print(f"Total feeds: {len(manifest)}")
    print(f"Complete expiry weeks: {len(complete_weeks)}")
    print(f"Complete week feeds: {sum(len(w) for w in complete_weeks.values())}")
    n_complete = sum(len(w) for w in complete_weeks.values())
    print(f"Partial week feeds: {len(manifest) - n_complete}")
    print(f"Output: {OUT_DIR}")

    # Print summary table
    print(f"\n{'Feed':<50} {'DTE':<6} {'Regime':<10} {'Rows':>6} {'Premium':>12} {'Decay%':>8} {'Parity':>8}")
    print("-" * 100)
    for e in manifest[:25]:  # First 25 (complete weeks)
        print(f"{e['filename']:<50} {e['dte_bucket']:<6} {e['regime']:<10} "
              f"{e['n_rows']:>6} {e['entry_premium']:>5.0f}->{e['exit_premium']:>5.0f} "
              f"{e['decay_pct']:>7.1f}% {e['median_parity_gap']:>7.2f}")


if __name__ == "__main__":
    main()
