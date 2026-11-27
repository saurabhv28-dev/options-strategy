"""Read original exchange bytes and preserve their record coordinates."""
import csv
import hashlib
import io
import json
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from zipfile import ZipFile

VERSION = "pilot-1.0"
LEGACY = "TIMESTAMP INSTRUMENT SYMBOL EXPIRY_DT STRIKE_PR OPTION_TYP CLOSE SETTLE_PR CONTRACTS OPEN_INT".split()
UDIFF = "TradDt FinInstrmTp TckrSymb FininstrmActlXpryDt StrkPric OptnTp ClsPric SttlmPric TtlTradgVol OpnIntrst".split()


@lru_cache(maxsize=2048)
def iso(value):
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        return datetime.strptime(value, "%d-%b-%Y").date().isoformat()


def number(value):
    try:
        result = Decimal(value)
        return result if result.is_finite() else None
    except (TypeError, InvalidOperation):
        return None


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def provenance(path, manifest):
    manifest.update(file_name=path.name, local_origin=str(path.resolve()), size_bytes=path.stat().st_size,
                    sha256=digest(path), acquisition="local")
    sidecar = Path(str(path) + ".provenance.json")
    if sidecar.exists():
        meta = json.loads(sidecar.read_text(encoding="utf-8"))
        manifest.update(source=meta.get("url"), local_origin=meta.get("local_origin", manifest["local_origin"]),
                        retrieved_utc=meta.get("retrieved_utc"), acquisition=meta.get("acquisition", "local"))
        if meta.get("sha256") != manifest["sha256"]:
            raise ValueError("CHECKSUM_MISMATCH")


@contextmanager
def csv_member(path):
    if path.suffix.lower() == ".zip":
        with ZipFile(path) as archive:
            members = [p for p in archive.infolist() if not p.is_dir() and p.filename.lower().endswith(".csv")]
            if len(members) != 1:
                raise ValueError("EXPECTED_ONE_CSV_MEMBER")
            with archive.open(members[0]) as binary, io.TextIOWrapper(binary, encoding="utf-8-sig", newline="") as f:
                yield members[0].filename, f
    else:
        with path.open(encoding="utf-8-sig", newline="") as f:
            yield path.name, f


@dataclass(frozen=True)
class Leg:
    expiry: str
    strike: Decimal
    side: str
    close: Decimal | None
    settlement: Decimal | None
    volume: Decimal | None
    oi: Decimal | None
    row: int
    listed_expiry: str


def read_options(path, day, manifest):
    legs = []
    with csv_member(path) as (member, f):
        reader = csv.DictReader(f, strict=True)
        fields = reader.fieldnames or []
        if set(LEGACY) <= set(fields):
            fmt, keys, instrument = "legacy", LEGACY, "OPTIDX"
        elif set(UDIFF + ["XpryDt", "Sgmt", "Src"]) <= set(fields):
            fmt, keys, instrument = "udiff", UDIFF, "IDO"
        else:
            raise ValueError("UNKNOWN_FO_HEADERS")
        manifest.update(format=fmt, member=member, total_rows=0, nifty_option_rows=0)
        for i, row in enumerate(reader, 2):
            manifest["total_rows"] += 1
            trade = iso(row[keys[0]])
            manifest["parsed_date"] = trade
            if trade != day:
                raise ValueError(f"TRADE_DATE_MISMATCH expected {day}, observed {trade} at record {i}")
            if row[keys[1]] != instrument or row[keys[2]] != "NIFTY":
                continue
            if fmt == "udiff" and (row["Sgmt"], row["Src"]) != ("FO", "NSE"):
                raise ValueError("UNEXPECTED_SEGMENT_OR_SOURCE")
            expiry, strike, side, close, settle, volume, oi = (row[k] for k in keys[3:])
            k = number(strike)
            if k is None or k <= 0 or side not in ("CE", "PE"):
                raise ValueError(f"BAD_CONTRACT_ID at record {i}")
            legs.append(Leg(iso(expiry), k, side, number(close), number(settle), number(volume),
                            number(oi), i, iso(row.get("XpryDt", expiry))))
        manifest["nifty_option_rows"] = len(legs)
        if not legs:
            raise ValueError("NO_NIFTY_INDEX_OPTIONS")
    return legs


def read_spot(path, day, manifest):
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f, strict=True)
        hits = [(i, r) for i, r in enumerate(reader, 2) if r["Index Name"].strip().upper() == "NIFTY 50"]
    if len(hits) != 1:
        raise ValueError("EXPECTED_ONE_NIFTY_50_CLOSE")
    i, r = hits[0]
    seen = datetime.strptime(r["Index Date"], "%d-%m-%Y").date().isoformat()
    manifest.update(parsed_date=seen, member=path.name, format="NSE index close", selected_rows=1)
    v = number(r["Closing Index Value"])
    if seen != day or v is None or v <= 0:
        raise ValueError("BAD_SPOT_DATE_OR_CLOSE")
    return v, i
