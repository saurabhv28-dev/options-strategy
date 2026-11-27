import argparse
import io
import json
import shutil
import unittest
from pathlib import Path

from .download import download
from .pilot import load_config, names, run
from .sources import digest, provenance, read_spot


def main():
    parser = argparse.ArgumentParser(description="NSE NIFTY EOD three-cycle pilot")
    parser.add_argument("command", choices=["pilot-download", "ingest-spot", "pilot-run", "pilot-report"])
    parser.add_argument("--config", type=Path, default=Path("configs/pilot_cycles.yaml"))
    parser.add_argument("--raw-dir", "--out-dir", type=Path, default=Path("data/raw/pilot"))
    parser.add_argument("--spot-dir", type=Path, default=Path("data/spot"))
    parser.add_argument("--output", type=Path, default=Path("reports/pilot"))
    parser.add_argument("--checks", type=Path, default=Path("configs/source_checks.csv"))
    parser.add_argument("--authorized-manifest", type=Path)
    parser.add_argument("--path", type=Path, help="Folder of original NSE index CSVs")
    args = parser.parse_args()
    config = load_config(args.config)
    if args.command == "pilot-download":
        if args.authorized_manifest is None:
            parser.error("Supply --authorized-manifest for a feed permitting automated download, or run pilot-run on local files")
        return int(bool(download(config, args.authorized_manifest, args.raw_dir, args.spot_dir)))
    if args.command == "ingest-spot":
        if args.path is None or not args.path.is_dir():
            parser.error("--path must identify a directory of original ind_close_all_DDMMYYYY.csv files")
        args.spot_dir.mkdir(parents=True, exist_ok=True)
        for c in config["cycles"]:
            for d in c["sessions"]:
                name = names(d, c["format"])[1]
                path = args.path/name
                provenance(path, {})
                read_spot(path, d, {})
                if path.resolve() != (args.spot_dir/name).resolve():
                    dst = args.spot_dir/name
                    shutil.copyfile(path, dst)
                    receipt = Path(str(path)+".provenance.json")
                    meta = json.loads(receipt.read_text()) if receipt.exists() else {"sha256":digest(path)}
                    meta.setdefault("local_origin", str(path.resolve()))
                    Path(str(dst)+".provenance.json").write_text(json.dumps(meta,indent=2))
        return 0
    suite = unittest.defaultTestLoader.discover(str(Path(__file__).resolve().parents[1] / "tests"))
    output = io.StringIO()
    result = unittest.TextTestRunner(stream=output).run(suite)
    passed = result.wasSuccessful() and result.testsRun > 0
    if not passed:
        print(output.getvalue())
    tests = {"passed":passed, "description":f"{result.testsRun} run, {len(result.failures)} failures, {len(result.errors)} errors"}
    decision = run(args.config, args.raw_dir, args.spot_dir, args.output, args.checks, tests)
    print(f"{decision} | {args.output / 'pilot_validation.md'}")
    return 0 if decision == "GO" else 1


if __name__ == "__main__":
    raise SystemExit(main())
