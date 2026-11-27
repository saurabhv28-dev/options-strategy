"""Bounded downloader for explicitly permitted HTTPS feeds."""
import csv
import json
import shutil
import tempfile
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from .pilot import DATA_ERRORS, names
from .sources import digest, provenance, read_options, read_spot


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def download(config, manifest, raw, spot_dir, interval=2, opener=None):
    allowed = {}
    for c in config["cycles"]:
        for d in c["sessions"]:
            for kind, name in zip(("FO", "SPOT"), names(d, c["format"])):
                allowed[d,kind] = name
    with manifest.open(encoding="utf-8-sig", newline="") as f:
        requests = list(csv.DictReader(f))
    seen = set()
    for r in requests:
        key = r["trade_date"], r["dataset"]
        if key not in allowed or key in seen or urlparse(r["url"]).scheme != "https":
            raise ValueError("Manifest must contain unique pilot date/dataset keys and permitted HTTPS URLs")
        seen.add(key)
    opener = opener or urllib.request.build_opener(NoRedirect)
    failures = 0
    for r in requests:
        d, kind, url = r["trade_date"], r["dataset"], r["url"]
        folder = raw if kind == "FO" else spot_dir
        folder.mkdir(parents=True, exist_ok=True)
        dst = folder / allowed[d,kind]
        status = folder / "download_status.json"
        log = json.loads(status.read_text()) if status.exists() else {}
        inspect = read_options if kind == "FO" else read_spot
        try:
            if dst.exists():
                provenance(dst, {})
                inspect(dst, d, {})
            else:
                with tempfile.TemporaryDirectory(dir=folder) as scratch:
                    tmp = Path(scratch)/dst.name
                    with opener.open(url, timeout=30) as response, tmp.open("wb") as f:
                        shutil.copyfileobj(response, f)
                    inspect(tmp, d, {})
                    meta = {"url":url, "sha256":digest(tmp), "acquisition":"https",
                            "retrieved_utc":datetime.now(timezone.utc).isoformat()}
                    receipt = Path(str(tmp)+".provenance.json")
                    receipt.write_text(json.dumps(meta,indent=2))
                    receipt.replace(str(dst)+".provenance.json")
                    tmp.replace(dst)
            log[dst.name] = "OK"
        except DATA_ERRORS as exc:
            log[dst.name] = f"{type(exc).__name__}: {exc}"
            failures += 1
        status.write_text(json.dumps(log,indent=2))
        print(json.dumps({"file":dst.name,"status":log[dst.name]}))
        if log[dst.name].startswith("HTTPError: HTTP Error ") and any(
                f"HTTP Error {code}" in log[dst.name] for code in (401,403,429)):
            break
        time.sleep(interval)
    return failures
