"""Synthetic, offline cases. No production market files are read."""
import csv
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from unittest.mock import Mock
from urllib.error import HTTPError
from zipfile import ZipFile

from app.download import download
from app.pilot import load_config, load_day, names, run, select, summarize, trading_dte
from app.sources import LEGACY, UDIFF, Leg, digest, read_options, read_spot


CONFIG = Path(__file__).resolve().parents[1] / "configs/pilot_cycles.yaml"
DAY = "2024-06-12"
CYCLE = load_config(CONFIG)["cycles"][0]
EXP = CYCLE["expiry"]


def leg(side, strike=100, close=5, expiry=EXP, row=2):
    return Leg(expiry, D(strike), side, D(close), D(90), D(3), D(12), row, expiry)


def fixture(path, fmt="legacy", day=DAY, expiry=EXP, bad_date=False):
    buf = io.StringIO()
    fields = LEGACY if fmt == "legacy" else UDIFF + ["Sgmt", "Src", "XpryDt"]
    w = csv.writer(buf)
    w.writerow(fields)
    for side, symbol, inst in [("CE","NIFTY","option"),("PE","NIFTY","option"),("CE","BANKNIFTY","option"),("CE","NIFTY","future")]:
        code = ("OPTIDX" if fmt=="legacy" else "IDO") if inst=="option" else "FUTIDX"
        w.writerow(["2000-01-01" if bad_date and inst=="future" else day, code, symbol, expiry, 100, side, 5, 90, 3, 12]
                   + ([] if fmt=="legacy" else ["FO","NSE",expiry]))
    if path.suffix==".zip":
        with ZipFile(path, "w") as z:
            z.writestr("contracts.csv",buf.getvalue())
    else:
        path.write_text(buf.getvalue())


class PilotTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_both_formats_and_exact_filter(self):
        results = []
        for fmt, name in (("legacy","old.csv"),("udiff","new.zip")):
            p = self.root/name
            fixture(p, fmt)
            m = {}
            results.append(read_options(p, DAY, m))
            self.assertEqual((m["format"],m["total_rows"],m["nifty_option_rows"]), (fmt,4,2))
        self.assertEqual(results[0],results[1])

    def test_all_internal_dates_checked(self):
        p=self.root/"bad.zip"
        fixture(p,bad_date=True)
        with self.assertRaisesRegex(ValueError,"TRADE_DATE_MISMATCH"):
            read_options(p,DAY,{})

    def test_calendar_counts_holiday_weekend_and_shift(self):
        days = ["2024-06-14","2024-06-18","2024-06-19","2024-06-20"]
        self.assertEqual(trading_dte(days[0],days[-1],days),3)
        tuesday = load_config(CONFIG)["cycles"][2]["sessions"]
        self.assertEqual(trading_dte(tuesday[0],tuesday[-1],tuesday),5)
        self.assertEqual(trading_dte(tuesday[-1],tuesday[-1],tuesday),0)
        with self.assertRaises(ValueError):
            trading_dte("2024-06-17",days[-1],days)

    def test_expiry_and_tie(self):
        legs = [leg(s,k,expiry=e) for s in ("CE","PE") for k in (100,110) for e in (DAY,EXP,"2024-06-20")]
        r,_ = select(legs,DAY,CYCLE,D(105),1)
        self.assertEqual((r["expiry_date"],r["atm_strike"]),(EXP,100))
        with self.assertRaisesRegex(ValueError,"NOT_NEAREST"):
            select(legs,"2024-06-11",CYCLE,D(105),1)

    def test_never_mix_legs(self):
        with self.assertRaisesRegex(ValueError,"NO_VALID_COMMON_STRIKE"):
            select([leg("CE"),leg("PE",110),leg("PE",expiry="2024-06-20")],DAY,CYCLE,D(100),1)

    def test_invalid_close_and_settlement(self):
        with self.assertRaisesRegex(ValueError,"INVALID_CLOSE"):
            select([leg("CE",close=0),leg("PE")],DAY,CYCLE,D(100),1)
        r,_=select([leg("CE",close=0),leg("PE"),leg("CE",110),leg("PE",110)],DAY,CYCLE,D(100),1)
        self.assertEqual(r["atm_strike"],110)
        self.assertIn("INVALID_CLOSE",r["quality_flags"])

    def test_activity_exclusions(self):
        for field,value in (("volume",D(0)),("volume",None),("oi",None)):
            r,_=select([replace(leg("CE"),**{field:value}),leg("PE")],DAY,CYCLE,D(100),1)
            self.assertEqual(r["quality_status"],"EXCLUDED")
            self.assertEqual(summarize([r])[0]["n"],0)
            self.assertEqual(r["ce_close"],5)

    def test_normalization(self):
        for spot, price in ((100,5),(25000,1250)):
            r,_=select([leg("CE",close=price),leg("PE",close=price)],DAY,CYCLE,D(spot),1)
            self.assertEqual((r["ce_pct_spot"],r["pe_pct_spot"],r["straddle_pct_spot"],r["call_put_premium_ratio"]),(5,5,10,1))

    def test_gap_corruption_hash_and_recovery(self):
        p=self.root/"sample.zip"
        def status():
            return load_day(self.root,p.name,DAY,"FO",[])[1]["status"]
        self.assertEqual(status(),"MISSING")
        p.write_bytes(b"<html>please log in</html>")
        self.assertEqual(status(),"INVALID")
        fixture(p)
        self.assertEqual(status(),"OK")
        Path(str(p)+".provenance.json").write_text('{"sha256":"wrong"}')
        self.assertEqual(status(),"INVALID")

    def test_failed_fetch_recoverable(self):
        fo,_=names(DAY,"legacy")
        manifest=self.root/"requests.csv"
        manifest.write_text("trade_date,dataset,url\n"+DAY+",FO,https://example.invalid/report\n")
        config=load_config(CONFIG)
        opener=Mock()
        opener.open.side_effect=HTTPError("url",403,"Forbidden",{},None)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(download(config,manifest,self.root,self.root,0,opener),1)
        self.assertFalse((self.root/fo).exists())
        self.assertIn("403",load_day(self.root,fo,DAY,"FO",[])[1]["detail"])
        p=self.root/"fixture.zip"
        fixture(p)
        opener.open.side_effect=None
        opener.open.return_value=io.BytesIO(p.read_bytes())
        with redirect_stdout(io.StringIO()):
            self.assertEqual(download(config,manifest,self.root,self.root,0,opener),0)
        self.assertEqual(digest(self.root/fo),digest(p))

    def test_spot_rejects_duplicates_zero_and_wrong_date(self):
        p=self.root/"spot.csv"
        for lines in ("Nifty 50,12-06-2024,100\n"*2,"Nifty 50,12-06-2024,0\n","Nifty 50,11-06-2024,100\n"):
            p.write_text("Index Name,Index Date,Closing Index Value\n"+lines)
            with self.assertRaises(ValueError):
                read_spot(p,DAY,{})

    def test_pipeline_idempotency_controls_and_provenance(self):
        for day in (DAY,EXP):
            fo,spot=names(day,"legacy")
            fixture(self.root/fo,day=day)
            self.root.joinpath(spot).write_text("Index Name,Index Date,Closing Index Value\nNifty 50,"+day[-2:]+"-06-2024,100\n")
        checks=self.root/"checks.csv"
        checks.write_text("trade_date,expiry_date,dte,nifty_close,atm_strike,ce_row,pe_row,ce_close,pe_close,straddle_points\n")
        out=self.root/"out"
        def execute():
            with redirect_stdout(io.StringIO()):
                self.assertEqual(run(CONFIG,self.root,self.root,out,checks,{"passed":True,"description":"fixture"}),"BLOCKED")
            return {p.name:p.read_bytes() for p in out.iterdir()}
        self.assertEqual(execute(),execute())
        def read(name):
            with (out/f"pilot_{name}.csv").open() as f:
                return list(csv.DictReader(f))
        pair,=read("selected_pairs")
        control,=read("controls")
        self.assertEqual((pair["dte"],control["dte"]),("1","0"))
        self.assertEqual(len(read("coverage")),18)
        self.assertEqual(len(read("source_trace")),6)
        self.assertEqual(read("dte_summary")[0]["n"],"1")
        self.assertEqual(pair["option_sha256"],digest(self.root/names(DAY,"legacy")[0]))
        self.assertTrue(all(r["algorithm_version"]==pair["algorithm_version"] for r in read("source_trace")))
