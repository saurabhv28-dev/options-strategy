import csv
import tempfile
import unittest
from pathlib import Path

from app.backfill import catalog

class SpotImportTests(unittest.TestCase):
    def test_annual_import_checks_dates_hash_and_overlaps(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            config={key:temp for key in ("annual_spot","history","q1","archive","supplement")}
            daily=root/"indices"/"2024-01-02.csv"
            daily.parent.mkdir()
            daily.write_text("Index Name,Index Date,Closing Index Value\nNifty 50,02-01-2024,22000\n")
            annual=root/"NIFTY 50_Historical_PR_sample.csv"
            annual.write_text("Index Name,Date,Close\nNIFTY 50,02 Jan 2024,22000\nNIFTY 50,03 Jan 2024,22001\n")
            files,_,values,receipts,history=catalog(config)
            self.assertEqual(files["2024-01-02","SPOT"][0],daily)
            self.assertEqual(files["2024-01-03","SPOT"][0],annual)
            self.assertEqual(receipts[0]["matched"],1)
            self.assertEqual(history[1]["spot_row"],3)
            self.assertEqual(str(values["2024-01-03"][0]),"22001")
            daily.write_text("Index Name,Index Date,Closing Index Value\nNifty 50,02-01-2024,21000\n")
            with self.assertRaisesRegex(ValueError,"Spot disagreement"):
                catalog(config)
            daily.write_text("Index Name,Index Date,Closing Index Value\nNifty 50,01-02-2024,22000\n")
            self.assertEqual(catalog(config)[0]["2024-01-02","SPOT"][1]["replacement_reason"],"BAD_SPOT_DATE_OR_CLOSE")
