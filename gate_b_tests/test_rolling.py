import unittest
from app.rolling import distribution,boundary

def row(d,points,spot,family="weekly"):
    return dict(trade_date=d,expiry_date="2024-01-10",dte=1,quality_status="VALID",family=family,straddle_pct_spot=100*points/spot)

def dist(rows,group="all_nearest",limits=(5,20,100)):
    return distribution(rows,"2024-01-10","5Y",1,group,"straddle_pct_spot",25000,limits,0.4,True)

class GateBTests(unittest.TestCase):
    def test_normalization(self):
        r=dist([row("2024-01-01",100,10000)],limits=(1,20,100))
        self.assertEqual((r["mean"],r["equivalent_mean_points"],r["deviation_pct"]),(1,250,-60))
    def test_mean_of_ratios(self):
        r=dist([row("2024-01-01",100,10000),row("2024-01-02",100,25000)])
        self.assertAlmostEqual(r["mean"],0.7)
        self.assertNotAlmostEqual(r["mean"],100*200/35000)
    def test_calendar(self):
        self.assertEqual(boundary("2024-02-29","1Y"),"2023-02-28")
        self.assertEqual(boundary("2024-05-31","3M"),"2024-02-29")
        self.assertEqual(boundary("2024-03-01","4W"),"2024-02-02")
    def test_family_and_leakage(self):
        rows=[row("2019-01-10",100,10000),row("2019-01-09",100,10000),row("2024-01-09",100,10000,"monthly"),row("2024-01-10",100,10000),row("2024-01-11",100,10000)]
        self.assertEqual(dist(rows)["n_valid"],2)
        self.assertEqual(dist(rows,"weekly")["n_valid"],1)
    def test_percentile_suppression(self):
        for n in (4,5,19,20,99,100):
            r=dist([row("2024-01-01",100,10000)]*n)
            self.assertEqual(r["percentile_rank"] is None,n<20)
            self.assertEqual(r["p95"] is None,n<100)
