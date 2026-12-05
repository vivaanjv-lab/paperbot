import os, sys, unittest
import pandas as pd
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from v1.data import fetch_daily
from tests.test_screening_strategy import frame
class FakeT:
    def __init__(self, s, calls): self.s, self.calls = s, calls
    def history(self, **kw):
        self.calls.append(self.s)
        if self.s == "BAD.NS": raise RuntimeError("boom")
        if self.s == "EMPTY.NS": return pd.DataFrame()
        df = frame(n=5); df.index = df.index.tz_localize("Asia/Kolkata"); return df
class Data(unittest.TestCase):
    def test_provenance_and_failures_recorded(self):
        calls = []; frames, prov = fetch_daily(["A.NS", "BAD.NS", "EMPTY.NS"], "2025-01-01", "2025-02-01", pause_s=0, retries=1, ticker_factory=lambda s: FakeT(s, calls))
        st = {p["symbol"]: p for p in prov}
        self.assertEqual(set(frames), {"A.NS"}); self.assertEqual(st["A.NS"]["status"], "OK"); self.assertEqual(st["BAD.NS"]["status"], "UNAVAILABLE"); self.assertIn("boom", st["BAD.NS"]["error"])
        self.assertEqual(st["EMPTY.NS"]["error"], "no rows returned"); self.assertEqual(calls.count("BAD.NS"), 2)   # one retry only
        self.assertTrue(frames["A.NS"].index.tz is None); self.assertTrue(st["A.NS"]["retrieval_started_utc"])
if __name__ == "__main__": unittest.main()
