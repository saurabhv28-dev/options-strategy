"""Load compact CSV snapshots into migrated SQLite or PostgreSQL tables."""
import csv
import hashlib
import json
import os
from pathlib import Path

import sqlalchemy as sa
from alembic import command
from alembic.config import Config

def publish(out):
    url=os.environ.get("GATE_B_DATABASE_URL", "sqlite:///"+(out/"gate_b.sqlite").resolve().as_posix())
    config=Config("alembic.ini")
    config.set_main_option("sqlalchemy.url",url.replace("%","%%"))
    command.upgrade(config,"head")
    engine=sa.create_engine(url)
    with engine.begin() as con:
        meta=sa.MetaData()
        meta.reflect(bind=con)
        for name,filename in [("trading_session","coverage_by_date"),("index_eod","imported_spot_history"),
                              ("source_file_manifest","download_manifest"),("atm_pair_eod","atm_pairs_5y"),
                              ("benchmark_eod","dte_benchmarks"),("data_quality_issue","exceptions")]:
            table=meta.tables[name]
            with (out/(filename+".csv")).open(encoding="utf8",newline="") as source:
                for raw in csv.DictReader(source):
                    if name=="index_eod":
                        raw={k:raw[k] for k in ("trade_date","nifty_close","spot_sha256","spot_row")}
                    if name=="trading_session":
                        raw={k:raw[k] for k in ("trade_date","is_open","special","source")}
                    key={c.name:raw.get(c.name) for c in table.primary_key}
                    if "fingerprint" in key:
                        key["fingerprint"]=hashlib.sha256(json.dumps(raw,sort_keys=True).encode()).hexdigest()
                    condition=sa.and_(*(table.c[k]==v for k,v in key.items()))
                    if con.execute(sa.select(sa.literal(1)).where(condition)).first() is None:
                        con.execute(table.insert().values(**key,record=raw))

if __name__=="__main__":
    publish(Path("reports/backfill_5y"))
