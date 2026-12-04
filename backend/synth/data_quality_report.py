"""Generate the data-quality report (Deliverable #1 from discrepancies doc).

Covers: quote timestamps, parity residuals, intrinsic/arbitrage violations,
DTE correctness, and sample coverage.
"""
import csv, json, statistics
from collections import defaultdict
from datetime import datetime
from pathlib import Path

REAL_DIR = Path(r"C:\options-strategy\backend\synth\real_feeds")
SYNTH_DIR = Path(r"C:\options-strategy\backend\synth\feeds")
OUT_DIR = Path(r"C:\options-strategy\output")


def analyze_timestamps(feed_path: Path) -> dict:
    """Check timestamp coverage and gaps."""
    timestamps = []
    with open(feed_path) as f:
        for r in csv.DictReader(f):
            ts = datetime.strptime(r["timestamp"], "%Y-%m-%d %H:%M:%S")
            timestamps.append(ts)

    if not timestamps:
        return {}

    gaps = []
    for i in range(1, len(timestamps)):
        gap = (timestamps[i] - timestamps[i-1]).total_seconds()
        gaps.append(gap)

    first = timestamps[0]
    last = timestamps[-1]
    session_minutes = (last - first).total_seconds() / 60

    return dict(
        first_ts=first.strftime("%H:%M:%S"),
        last_ts=last.strftime("%H:%M:%S"),
        n_rows=len(timestamps),
        session_minutes=round(session_minutes, 1),
        gap_mean=round(statistics.mean(gaps), 2) if gaps else 0,
        gap_max=round(max(gaps), 1) if gaps else 0,
        gap_p99=round(sorted(gaps)[int(len(gaps)*0.99)], 1) if gaps else 0,
        gaps_gt_5s=sum(1 for g in gaps if g > 5),
        gaps_gt_30s=sum(1 for g in gaps if g > 30),
    )


def build_report():
    """Build comprehensive data quality report."""
    report = {
        "generated": datetime.now().isoformat(),
        "synthetic": {"feeds": [], "summary": {}},
        "real": {"feeds": [], "summary": {}},
    }

    # Load manifests
    with open(SYNTH_DIR / "manifest.json") as f:
        synth_manifest = json.load(f)
    with open(REAL_DIR / "manifest.json") as f:
        real_manifest = json.load(f)

    # Load gate results
    with open(OUT_DIR / "arbitrage_gate.json") as f:
        gate = json.load(f)
    gate_by_file = {g["filename"]: g for g in gate}

    # Load calibration
    with open(OUT_DIR / "decay_calibration.json") as f:
        calib = json.load(f)

    # Analyze each feed
    for label, manifest, feed_dir in [
        ("synthetic", synth_manifest, SYNTH_DIR),
        ("real", real_manifest, REAL_DIR),
    ]:
        for entry in manifest:
            fpath = feed_dir / entry["filename"]
            if not fpath.exists():
                continue

            ts_info = analyze_timestamps(fpath)
            gate_info = gate_by_file.get(entry["filename"], {})

            feed_report = dict(
                filename=entry["filename"],
                source_type=entry.get("source_type", label.upper()),
                trade_date=entry.get("trade_date", ""),
                expiry_date=entry.get("expiry_date", ""),
                dte_bucket=entry.get("dte_bucket", ""),
                regime=entry.get("regime", ""),
                n_rows=entry.get("n_rows", 0),
                call_strike=entry.get("call_strike", 0),
                spot_open=entry.get("spot_open", 0),
                spot_close=entry.get("spot_close", 0),
                entry_premium=entry.get("entry_premium", 0),
                exit_premium=entry.get("exit_premium", 0),
                decay_pct=entry.get("decay_pct", 0),
                timestamps=ts_info,
                parity=gate_info.get("parity_stats", {}),
                gate_passed=gate_info.get("passed", None),
                violations=gate_info.get("violation_counts", {}),
            )
            report[label]["feeds"].append(feed_report)

        # Build summary
        feeds = report[label]["feeds"]
        if feeds:
            report[label]["summary"] = dict(
                total_feeds=len(feeds),
                dte_distribution={
                    dte: sum(1 for f in feeds if f["dte_bucket"]==dte)
                    for dte in ["DTE5","DTE4","DTE3","DTE2","DTE1"]
                },
                regime_distribution={
                    r: sum(1 for f in feeds if f["regime"]==r)
                    for r in ["calm","whipsaw","trending","volatile"]
                },
                gate_pass_count=sum(1 for f in feeds if f["gate_passed"]),
                gate_fail_count=sum(1 for f in feeds if not f["gate_passed"]),
                parity_median_range=[
                    round(min(f["parity"]["median"] for f in feeds if f["parity"]), 1),
                    round(max(f["parity"]["median"] for f in feeds if f["parity"]), 1),
                ],
                avg_rows=round(statistics.mean(f["n_rows"] for f in feeds)),
            )

    # Save
    out_path = OUT_DIR / "data_quality_report.json"
    with open(out_path, "w") as f:
        json.dump(report, f, indent=2)

    # Print summary
    print(f"{'='*70}")
    print("DATA QUALITY REPORT")
    print(f"{'='*70}")

    for label in ["synthetic", "real"]:
        s = report[label]["summary"]
        print(f"\n{label.upper()} FEEDS:")
        print(f"  Total: {s['total_feeds']}")
        print(f"  DTE distribution: {s['dte_distribution']}")
        print(f"  Regime distribution: {s['regime_distribution']}")
        print(f"  Gate: {s['gate_pass_count']} PASS, {s['gate_fail_count']} FAIL")
        print(f"  Parity median range: {s['parity_median_range']}")
        print(f"  Avg rows/feed: {s['avg_rows']}")

    # Timestamp coverage
    print(f"\nTIMESTAMP COVERAGE:")
    print(f"{'Feed':<55} {'Start':>8} {'End':>8} {'Rows':>6} {'MaxGap':>8} {'>5s':>5}")
    print("-" * 92)
    for label in ["synthetic", "real"]:
        for f in report[label]["feeds"][:10]:
            ts = f["timestamps"]
            if ts:
                print(f"  {f['filename']:<53} {ts['first_ts']:>8} {ts['last_ts']:>8} "
                      f"{ts['n_rows']:>6} {ts['gap_max']:>7.0f}s {ts['gaps_gt_5s']:>5}")
        if len(report[label]["feeds"]) > 10:
            print(f"  ... and {len(report[label]['feeds'])-10} more")
        print()

    # DTE correctness check
    print(f"DTE CORRECTNESS (real feeds):")
    for f in report["real"]["feeds"]:
        td = f["trade_date"]
        exp = f["expiry_date"]
        dte = f["dte_bucket"]
        if td and exp:
            from datetime import date as dt
            tp = dt.fromisoformat(td)
            ep = dt.fromisoformat(exp)
            cal_days = (ep - tp).days
            weekday = tp.weekday()
            day_names = {0:"Mon",1:"Tue",2:"Wed",3:"Thu",4:"Fri",5:"Sat",6:"Sun"}
            expected_dte = {4:"DTE5",0:"DTE4",1:"DTE3",2:"DTE2",3:"DTE1"}.get(weekday, "?")
            match = "OK" if dte == expected_dte else f"MISMATCH (expected {expected_dte})"
            if dte != expected_dte:
                print(f"  {f['filename']}: {td} ({day_names[weekday]}) -> exp {exp}, "
                      f"DTE={dte}, {match}")

    print(f"\nReport saved to {out_path}")


if __name__ == "__main__":
    build_report()
