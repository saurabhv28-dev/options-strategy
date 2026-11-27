"""Parse Bank Nifty SQL dumps, classify each trading day into DTE × regime buckets, report coverage.

Bank Nifty weekly expiry was Thursday during the data period (Jul 2021 – May 2023).
DTE buckets (trading days to expiry inclusive):
  DTE5 = Friday (5 trading days), DTE4 = Monday (4), DTE3 = Tuesday (3), DTE2 = Wednesday (2), DTE1 = Thursday/expiry (1)

Regime classification uses intraday spot metrics:
  volatile:  realized_vol (annualised from 1-sec returns) > P75 of all days
  whipsaw:   efficiency < P25 AND sign_flips > P75
  trending:  efficiency > P75
  calm:      realized_vol < P25
  (remaining days go to nearest bucket by composite score)
"""
import re, os, sys, json, math, statistics
from datetime import datetime, date, timedelta
from pathlib import Path
from collections import defaultdict

DB_DIR = Path(r"C:\pandrive\DB")
OUT_DIR = Path(r"C:\options-strategy\backend\synth")

# Bank Nifty weekly expiry: Thursday (during 2021-2023)
EXPIRY_DOW = 3  # Thursday = 3 in weekday()


def next_thursday(d: date) -> date:
    days_ahead = (EXPIRY_DOW - d.weekday()) % 7
    if days_ahead == 0:
        return d  # it's already Thursday
    return d + timedelta(days=days_ahead)


def trading_dte(d: date) -> int:
    """Trading days from d to next expiry Thursday, inclusive of d."""
    exp = next_thursday(d)
    # Count business days from d to exp inclusive
    count = 0
    cur = d
    while cur <= exp:
        if cur.weekday() < 5:  # Mon-Fri
            count += 1
        cur += timedelta(days=1)
    return count


def dte_bucket(dte: int) -> str:
    if dte <= 1:
        return "DTE1"
    elif dte == 2:
        return "DTE2"
    elif dte == 3:
        return "DTE3"
    elif dte == 4:
        return "DTE4"
    else:
        return "DTE5"


def parse_bank_nifty_sql(filepath: Path) -> list[dict]:
    """Extract rows from a Bank Nifty SQL dump. Returns list of dicts with parsed fields."""
    text = filepath.read_text(encoding="utf-8", errors="replace")
    # Find VALUES(...),(...) blocks
    values_match = re.search(r"INSERT INTO .+? VALUES\s*(.+?);\s*$", text, re.DOTALL | re.MULTILINE)
    if not values_match:
        return []
    values_str = values_match.group(1)
    rows = []
    for m in re.finditer(r"\(([^)]+)\)", values_str):
        parts = m.group(1).split(",")
        # Clean quotes
        parts = [p.strip().strip("'\"") for p in parts]
        if len(parts) == 12:
            # Bank Nifty format
            try:
                ts = datetime.strptime(parts[0], "%m-%d-%Y %H:%M:%S")
                rows.append(dict(
                    timestamp=ts,
                    spot=float(parts[1]),
                    call_strike=float(parts[2]),
                    call_ltp=float(parts[3]),
                    call_qty=float(parts[4]),
                    put_strike=float(parts[5]),
                    put_ltp=float(parts[6]),
                    put_qty=float(parts[7]),
                    pnl=float(parts[8]),
                    spot_change=float(parts[9]),
                    adj_count=float(parts[10]),
                    adj=float(parts[11]),
                ))
            except (ValueError, IndexError):
                continue
        elif len(parts) == 8:
            # Nifty format (skip for this analysis — we want Bank Nifty)
            continue
    return rows


def intraday_metrics(spots: list[float]) -> dict:
    """Compute regime classification metrics from second-by-second spot prices."""
    n = len(spots)
    if n < 100:
        return None

    # 1. Realized volatility (annualised from 1-sec log returns)
    log_returns = [math.log(spots[i] / spots[i - 1]) for i in range(1, n) if spots[i - 1] > 0 and spots[i] > 0]
    if len(log_returns) < 50:
        return None
    rv_1s = statistics.stdev(log_returns)
    # Annualise: ~22500 seconds in a 6h15m session, ~252 trading days
    rv_annual = rv_1s * math.sqrt(22500 * 252)

    # 2. Efficiency ratio = abs(net move) / sum(abs(tick moves))
    net_move = spots[-1] - spots[0]
    path_length = sum(abs(spots[i] - spots[i - 1]) for i in range(1, n))
    efficiency = abs(net_move) / path_length if path_length > 0 else 0

    # 3. Sign flips in 1-minute returns
    # Resample to 1-minute
    minute_spots = spots[::60]
    if len(minute_spots) < 10:
        minute_spots = spots[::30]
    minute_returns = [minute_spots[i] - minute_spots[i - 1] for i in range(1, len(minute_spots))]
    sign_flips = sum(
        1 for i in range(1, len(minute_returns))
        if minute_returns[i] * minute_returns[i - 1] < 0
    )
    sign_flip_rate = sign_flips / len(minute_returns) if minute_returns else 0

    # 4. Max drawdown and max runup (in points)
    peak = spots[0]
    max_dd = 0
    trough = spots[0]
    max_ru = 0
    for s in spots:
        if s > peak:
            peak = s
        dd = peak - s
        if dd > max_dd:
            max_dd = dd
        if s < trough:
            trough = s
        ru = s - trough
        if ru > max_ru:
            max_ru = ru

    return dict(
        rv_annual=rv_annual,
        efficiency=efficiency,
        sign_flip_rate=sign_flip_rate,
        sign_flips=sign_flips,
        net_move=net_move,
        path_length=path_length,
        max_dd=max_dd,
        max_ru=max_ru,
        n_ticks=n,
        open_spot=spots[0],
        close_spot=spots[-1],
        high_spot=max(spots),
        low_spot=min(spots),
        range_pct=100 * (max(spots) - min(spots)) / spots[0] if spots[0] > 0 else 0,
    )


def classify_regime(metrics: dict, thresholds: dict) -> str:
    """Classify a day into one of: volatile, whipsaw, trending, calm."""
    rv = metrics["rv_annual"]
    eff = metrics["efficiency"]
    sfr = metrics["sign_flip_rate"]

    if rv > thresholds["rv_p75"]:
        return "volatile"
    if eff < thresholds["eff_p25"] and sfr > thresholds["sfr_p75"]:
        return "whipsaw"
    if eff > thresholds["eff_p75"]:
        return "trending"
    if rv < thresholds["rv_p25"]:
        return "calm"
    # Tie-breaker: assign to nearest archetype by normalised distance
    scores = {}
    rv_range = thresholds["rv_p75"] - thresholds["rv_p25"] or 1
    eff_range = thresholds["eff_p75"] - thresholds["eff_p25"] or 1
    sfr_range = thresholds["sfr_p75"] - thresholds["sfr_p25"] or 1

    scores["volatile"] = (rv - thresholds["rv_p75"]) / rv_range
    scores["calm"] = (thresholds["rv_p25"] - rv) / rv_range
    scores["trending"] = (eff - thresholds["eff_p75"]) / eff_range
    scores["whipsaw"] = (thresholds["eff_p25"] - eff) / eff_range + (sfr - thresholds["sfr_p75"]) / sfr_range
    return max(scores, key=scores.get)


def main():
    print("Scanning Bank Nifty SQL files...")
    sql_files = sorted(DB_DIR.glob("kite_connect_daily_pnl bank*.sql"))
    print(f"Found {len(sql_files)} Bank Nifty files")

    # Also count Nifty files
    nifty_files = [f for f in DB_DIR.glob("kite_connect_daily_pnl*.sql") if "bank" not in f.name.lower() and "instrument" not in f.name.lower() and "market" not in f.name.lower()]
    print(f"Found {len(nifty_files)} Nifty files (not used for this analysis)")

    # Parse all Bank Nifty files, group by date
    days_data = defaultdict(list)  # date -> list of rows
    file_count = 0
    row_count = 0
    errors = []

    for f in sql_files:
        file_count += 1
        if file_count % 20 == 0:
            print(f"  Parsed {file_count}/{len(sql_files)} files, {row_count} rows so far...")
        try:
            rows = parse_bank_nifty_sql(f)
            if not rows:
                errors.append(f"  No parseable rows in {f.name}")
                continue
            for r in rows:
                days_data[r["timestamp"].date()].append(r)
                row_count += 1
        except Exception as e:
            errors.append(f"  Error parsing {f.name}: {e}")

    print(f"\nParsed {row_count} rows across {len(days_data)} unique trading days from {file_count} files")
    if errors:
        print(f"Errors ({len(errors)}):")
        for e in errors[:10]:
            print(e)

    # For each day: sort by timestamp, extract spot series, compute metrics
    day_records = []
    for d in sorted(days_data):
        rows = sorted(days_data[d], key=lambda r: r["timestamp"])
        spots = [r["spot"] for r in rows]
        call_ltps = [r["call_ltp"] for r in rows]
        put_ltps = [r["put_ltp"] for r in rows]
        m = intraday_metrics(spots)
        if m is None:
            continue

        dte = trading_dte(d)
        bucket = dte_bucket(dte)

        # Premium info
        entry_call = call_ltps[0]
        entry_put = put_ltps[0]
        combined_prem = entry_call + entry_put
        # Premium decay = entry premium - exit premium
        exit_call = call_ltps[-1]
        exit_put = put_ltps[-1]
        decay_pct = 100 * (combined_prem - (exit_call + exit_put)) / combined_prem if combined_prem > 0 else 0

        day_records.append(dict(
            date=d.isoformat(),
            weekday=d.strftime("%A"),
            dte=dte,
            dte_bucket=bucket,
            n_rows=len(rows),
            call_strike=rows[0]["call_strike"],
            put_strike=rows[0]["put_strike"],
            entry_call=entry_call,
            entry_put=entry_put,
            combined_premium=combined_prem,
            exit_call=exit_call,
            exit_put=exit_put,
            decay_pct=round(decay_pct, 2),
            spot_open=m["open_spot"],
            spot_close=m["close_spot"],
            call_qty=rows[0]["call_qty"],
            **m,
        ))

    print(f"\n{len(day_records)} days with valid metrics")

    # Compute thresholds from all days
    rvs = [d["rv_annual"] for d in day_records]
    effs = [d["efficiency"] for d in day_records]
    sfrs = [d["sign_flip_rate"] for d in day_records]

    def percentile(vals, p):
        s = sorted(vals)
        k = (len(s) - 1) * p / 100
        f = math.floor(k)
        c = math.ceil(k)
        if f == c:
            return s[int(k)]
        return s[f] * (c - k) + s[c] * (k - f)

    thresholds = dict(
        rv_p25=percentile(rvs, 25),
        rv_p50=percentile(rvs, 50),
        rv_p75=percentile(rvs, 75),
        eff_p25=percentile(effs, 25),
        eff_p50=percentile(effs, 50),
        eff_p75=percentile(effs, 75),
        sfr_p25=percentile(sfrs, 25),
        sfr_p50=percentile(sfrs, 50),
        sfr_p75=percentile(sfrs, 75),
    )

    print("\n=== REGIME CLASSIFICATION THRESHOLDS ===")
    for k, v in thresholds.items():
        print(f"  {k}: {v:.4f}")

    # Classify each day
    regime_counts = defaultdict(int)
    for d in day_records:
        regime = classify_regime(d, thresholds)
        d["regime"] = regime
        regime_counts[regime] += 1

    print("\n=== REGIME DISTRIBUTION ===")
    for r in ["volatile", "whipsaw", "trending", "calm"]:
        print(f"  {r}: {regime_counts[r]} days ({100 * regime_counts[r] / len(day_records):.1f}%)")

    # Build coverage matrix: DTE bucket × regime
    matrix = defaultdict(list)
    for d in day_records:
        key = (d["dte_bucket"], d["regime"])
        matrix[key].append(d["date"])

    print("\n=== COVERAGE MATRIX (DTE × Regime) ===")
    print(f"{'':>8}", end="")
    for regime in ["volatile", "whipsaw", "trending", "calm"]:
        print(f" {regime:>10}", end="")
    print(f" {'TOTAL':>8}")
    print("-" * 60)

    grand_total = 0
    for dte in ["DTE5", "DTE4", "DTE3", "DTE2", "DTE1"]:
        print(f"{dte:>8}", end="")
        row_total = 0
        for regime in ["volatile", "whipsaw", "trending", "calm"]:
            count = len(matrix.get((dte, regime), []))
            row_total += count
            print(f" {count:>10}", end="")
        print(f" {row_total:>8}")
        grand_total += row_total
    print("-" * 60)
    print(f"{'TOTAL':>8}", end="")
    for regime in ["volatile", "whipsaw", "trending", "calm"]:
        total = sum(len(matrix.get((dte, regime), [])) for dte in ["DTE5", "DTE4", "DTE3", "DTE2", "DTE1"])
        print(f" {total:>10}", end="")
    print(f" {grand_total:>8}")

    # Save detailed results
    results = dict(
        thresholds=thresholds,
        matrix={f"{dte}_{regime}": matrix.get((dte, regime), []) for dte in ["DTE5", "DTE4", "DTE3", "DTE2", "DTE1"] for regime in ["volatile", "whipsaw", "trending", "calm"]},
        day_records=day_records,
        summary=dict(
            total_days=len(day_records),
            total_rows=row_count,
            total_files=file_count,
            date_range=[day_records[0]["date"], day_records[-1]["date"]] if day_records else [],
        ),
    )

    out_path = OUT_DIR / "analysis_results.json"
    with open(out_path, "w") as f:
        json.dump(results, f, indent=2, default=str)
    print(f"\nFull results saved to {out_path}")

    # Print premium statistics by DTE bucket
    print("\n=== PREMIUM STATISTICS BY DTE BUCKET ===")
    for dte in ["DTE5", "DTE4", "DTE3", "DTE2", "DTE1"]:
        bucket_days = [d for d in day_records if d["dte_bucket"] == dte]
        if not bucket_days:
            continue
        prems = [d["combined_premium"] for d in bucket_days]
        decays = [d["decay_pct"] for d in bucket_days]
        print(f"\n  {dte} ({len(bucket_days)} days):")
        print(f"    Premium: mean={statistics.mean(prems):.1f}, median={statistics.median(prems):.1f}, "
              f"min={min(prems):.1f}, max={max(prems):.1f}")
        print(f"    Decay%:  mean={statistics.mean(decays):.1f}%, median={statistics.median(decays):.1f}%")

    # Print per-regime spot movement stats
    print("\n=== SPOT MOVEMENT BY REGIME ===")
    for regime in ["volatile", "whipsaw", "trending", "calm"]:
        regime_days = [d for d in day_records if d["regime"] == regime]
        if not regime_days:
            continue
        ranges = [d["range_pct"] for d in regime_days]
        rvs_r = [d["rv_annual"] for d in regime_days]
        effs_r = [d["efficiency"] for d in regime_days]
        print(f"\n  {regime} ({len(regime_days)} days):")
        print(f"    Range%: mean={statistics.mean(ranges):.2f}%, median={statistics.median(ranges):.2f}%")
        print(f"    RV:     mean={statistics.mean(rvs_r):.2f}, median={statistics.median(rvs_r):.2f}")
        print(f"    Efficiency: mean={statistics.mean(effs_r):.4f}, median={statistics.median(effs_r):.4f}")


if __name__ == "__main__":
    main()
