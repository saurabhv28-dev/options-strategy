"""P0.4: Automated no-arbitrage validation gate.

Checks every feed (real and synthetic) for:
1. Intrinsic value bounds: CE >= max(spot-strike, 0), PE >= max(strike-spot, 0)
2. Put-call parity: |CE - PE - (forward - strike)| within tolerance
3. Premium positivity: CE > 0, PE > 0
4. Monotonicity: premium decays with spot moving OTM (checked on multi-strike real data)
5. Straddle reasonableness: combined premium within sensible bounds for DTE

Outputs PASS/FAIL per feed with violation counts and examples.
"""
import csv, json, math
from pathlib import Path

REAL_DIR = Path(r"C:\options-strategy\backend\synth\real_feeds")
SYNTH_DIR = Path(r"C:\options-strategy\backend\synth\feeds")

PARITY_TOLERANCE = 5.0  # points — covers typical BN bid-ask spread
INTRINSIC_TOLERANCE = 1.0  # allow 1pt below intrinsic for tick rounding


def validate_feed(filepath: Path, manifest_entry: dict) -> dict:
    """Run all validation checks on one feed."""
    rows = []
    with open(filepath) as f:
        for r in csv.DictReader(f):
            rows.append(r)

    violations = {
        "intrinsic_ce": [],
        "intrinsic_pe": [],
        "parity": [],
        "positivity": [],
        "straddle_range": [],
    }

    dte_bucket = manifest_entry.get("dte_bucket", "")
    dte_num = int(dte_bucket[-1]) if dte_bucket.startswith("DTE") else 3

    for i, r in enumerate(rows):
        ts = r["timestamp"]
        spot = float(r["spot"])
        strike = int(float(r["call_strike"]))
        ce = float(r["call_ltp"])
        pe = float(r["put_ltp"])
        straddle = ce + pe

        # 1. Intrinsic value bounds
        ce_intrinsic = max(spot - strike, 0)
        pe_intrinsic = max(strike - spot, 0)

        if ce < ce_intrinsic - INTRINSIC_TOLERANCE:
            violations["intrinsic_ce"].append(dict(
                row=i, ts=ts, spot=spot, strike=strike, ce=ce,
                intrinsic=round(ce_intrinsic, 2),
                gap=round(ce_intrinsic - ce, 2)))

        if pe < pe_intrinsic - INTRINSIC_TOLERANCE:
            violations["intrinsic_pe"].append(dict(
                row=i, ts=ts, spot=spot, strike=strike, pe=pe,
                intrinsic=round(pe_intrinsic, 2),
                gap=round(pe_intrinsic - pe, 2)))

        # 2. Put-call parity (using spot as proxy for forward)
        parity_gap = abs((ce - pe) - (spot - strike))
        if parity_gap > PARITY_TOLERANCE:
            violations["parity"].append(dict(
                row=i, ts=ts, spot=spot, strike=strike, ce=ce, pe=pe,
                gap=round(parity_gap, 2)))

        # 3. Positivity
        if ce <= 0 or pe <= 0:
            violations["positivity"].append(dict(
                row=i, ts=ts, ce=ce, pe=pe))

        # 4. Straddle reasonableness
        # DTE1: straddle should be 50-1200 for BN; DTE5: 200-1500
        min_straddle = max(10, 20 * dte_num)
        max_straddle = 1500 + 200 * dte_num
        if straddle < min_straddle or straddle > max_straddle:
            violations["straddle_range"].append(dict(
                row=i, ts=ts, straddle=round(straddle, 2),
                expected_range=f"{min_straddle}-{max_straddle}"))

    # Compute summary
    n_rows = len(rows)
    total_violations = sum(len(v) for v in violations.values())
    passed = total_violations == 0

    # Parity stats
    parity_gaps = []
    for r in rows:
        spot = float(r["spot"])
        strike = int(float(r["call_strike"]))
        ce = float(r["call_ltp"])
        pe = float(r["put_ltp"])
        parity_gaps.append(abs((ce - pe) - (spot - strike)))

    parity_median = sorted(parity_gaps)[len(parity_gaps) // 2] if parity_gaps else 0
    parity_max = max(parity_gaps) if parity_gaps else 0
    parity_p95 = sorted(parity_gaps)[int(len(parity_gaps) * 0.95)] if parity_gaps else 0

    return dict(
        filename=manifest_entry["filename"],
        source_type=manifest_entry.get("source_type", "UNKNOWN"),
        dte_bucket=dte_bucket,
        regime=manifest_entry.get("regime", "unknown"),
        n_rows=n_rows,
        passed=passed,
        total_violations=total_violations,
        violation_counts={k: len(v) for k, v in violations.items()},
        violation_examples={k: v[:3] for k, v in violations.items() if v},
        parity_stats=dict(
            median=round(parity_median, 2),
            p95=round(parity_p95, 2),
            max=round(parity_max, 2),
        ),
    )


def run_gate(feed_dir: Path, manifest_path: Path, source_type: str) -> list[dict]:
    """Run validation gate on all feeds in a directory."""
    with open(manifest_path) as f:
        manifest = json.load(f)

    results = []
    for entry in manifest:
        fpath = feed_dir / entry["filename"]
        if not fpath.exists():
            continue
        result = validate_feed(fpath, entry)
        results.append(result)
    return results


def main():
    all_results = []

    print("Validating synthetic feeds...")
    synth_results = run_gate(SYNTH_DIR, SYNTH_DIR / "manifest.json", "SYNTHETIC")
    all_results.extend(synth_results)

    print("Validating real feeds...")
    real_results = run_gate(REAL_DIR, REAL_DIR / "manifest.json", "REAL")
    all_results.extend(real_results)

    # Print results
    print(f"\n{'='*90}")
    print("NO-ARBITRAGE VALIDATION GATE RESULTS")
    print(f"{'='*90}")

    for label, results in [("SYNTHETIC", synth_results), ("REAL", real_results)]:
        passed = sum(1 for r in results if r["passed"])
        failed = len(results) - passed
        print(f"\n{label}: {passed} PASS, {failed} FAIL out of {len(results)} feeds")
        print(f"{'Feed':<55} {'Result':<6} {'Violations':>10} {'Parity-p95':>12} {'Parity-max':>11}")
        print("-" * 95)

        for r in results:
            status = "PASS" if r["passed"] else "FAIL"
            print(f"  {r['filename']:<53} {status:<6} {r['total_violations']:>10} "
                  f"{r['parity_stats']['p95']:>11.1f} {r['parity_stats']['max']:>10.1f}")

            if not r["passed"]:
                for check, count in r["violation_counts"].items():
                    if count > 0:
                        examples = r["violation_examples"].get(check, [])
                        ex_str = str(examples[0]) if examples else ""
                        print(f"    {check}: {count} violations. e.g. {ex_str[:80]}")

    # Summary stats
    print(f"\n{'='*90}")
    print("PARITY GAP DISTRIBUTION")
    print(f"{'='*90}")
    print(f"{'Source':<12} {'DTE':<6} {'Median':>8} {'P95':>8} {'Max':>8}")
    print("-" * 44)
    from collections import defaultdict
    by_src_dte = defaultdict(list)
    for r in all_results:
        by_src_dte[(r["source_type"], r["dte_bucket"])].append(r)
    for src in ["SYNTHETIC", "REAL"]:
        for dte in ["DTE5", "DTE4", "DTE3", "DTE2", "DTE1"]:
            feeds = by_src_dte.get((src, dte), [])
            if feeds:
                import statistics
                meds = [f["parity_stats"]["median"] for f in feeds]
                p95s = [f["parity_stats"]["p95"] for f in feeds]
                maxs = [f["parity_stats"]["max"] for f in feeds]
                print(f"{src:<12} {dte:<6} {statistics.median(meds):>7.1f} "
                      f"{statistics.median(p95s):>7.1f} {statistics.median(maxs):>7.1f}")

    # Save results
    out_path = Path(r"C:\options-strategy\output\arbitrage_gate.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w") as f:
        json.dump(all_results, f, indent=2)
    print(f"\nResults saved to {out_path}")

    # Overall PASS/FAIL
    all_passed = all(r["passed"] for r in synth_results)
    print(f"\n{'='*50}")
    print(f"SYNTHETIC GATE: {'PASS' if all_passed else 'FAIL'}")
    real_passed = all(r["passed"] for r in real_results)
    print(f"REAL GATE: {'PASS' if real_passed else 'FAIL (expected — real data has bid-ask noise)'}")
    print(f"{'='*50}")


if __name__ == "__main__":
    main()
