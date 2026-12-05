import os, sys, unittest
import numpy as np, pandas as pd
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from v1.evaluator import evaluate
from v1.policy import RiskPolicy
from tests.test_risk_portfolio import SYN
POL = RiskPolicy(**{**SYN.__dict__, "stale_price_max_sessions": 3, "max_per_stock_pct": 25, "max_total_exposure_pct": 90, "max_sector_pct": 90, "max_positions": 3})
def mk(n=12, syms=("A", "B", "C", "D")):
    idx = pd.bdate_range("2026-01-01", periods=n); base = {"A": 100., "B": 50., "C": 200., "D": 25.}
    closes = pd.DataFrame({s: base[s] * (1 + 0.01 * np.arange(n)) for s in syms}, index=idx); opens = closes * 1.001
    return opens, closes, pd.DataFrame(False, index=idx, columns=syms), pd.DataFrame(False, index=idx, columns=syms)

class Eval(unittest.TestCase):
    def test_current_universe_warning_always_present(self):
        from v1.evaluator import CURRENT_UNIVERSE_WARNING
        o, c, e, x = mk(); e.iloc[1] = True
        for pol in (POL, RiskPolicy()):
            r = evaluate(o, c, e, x, pol, 100000, allow_synthetic_policy=True); self.assertIn(CURRENT_UNIVERSE_WARNING, r["warnings"]); self.assertIn("not point-in-time", CURRENT_UNIVERSE_WARNING)
        r = evaluate(*mk(), POL, 100000, allow_synthetic_policy=True, benchmark_close=c["A"]); self.assertIn(CURRENT_UNIVERSE_WARNING, r["warnings"])
    def test_shared_cash_and_cross_check(self):
        o, c, e, x = mk(); e.iloc[1] = True; x.iloc[6, :] = True
        r = evaluate(o, c, e, x, POL, 100000, allow_synthetic_policy=True)
        self.assertAlmostEqual(r["final_cash_prepass"], r["final_cash_vbt"], 3); self.assertEqual(r["open_positions"], {})
        self.assertGreaterEqual(r["n_fills"], 6)  # 3 buys (max positions) + 3 sells
    def test_max_positions_rejection_logged(self):
        o, c, e, x = mk(); e.iloc[1] = True
        r = evaluate(o, c, e, x, POL, 100000, allow_synthetic_policy=True)
        self.assertTrue(any("max positions" in m for _, _, m in r["rejections"])); self.assertEqual(len(r["open_positions"]), 3)
    def test_priority_decides_which_enter(self):
        o, c, e, x = mk(); e.iloc[1] = True
        r = evaluate(o, c, e, x, POL, 100000, priority={"D": 0, "C": 1, "B": 2, "A": 3}, allow_synthetic_policy=True)
        self.assertEqual(set(r["open_positions"]), {"D", "C", "B"})
    def test_zero_share_logged(self):
        o, c, e, x = mk(); e.iloc[1] = True
        r = evaluate(o, c, e, x, POL, 50, allow_synthetic_policy=True)   # tiny capital -> zero shares
        self.assertTrue(any("zero-share" in m for _, _, m in r["rejections"])); self.assertEqual(r["n_fills"], 0)
    def test_unset_policy_no_trades(self):
        o, c, e, x = mk(); e.iloc[1] = True
        r = evaluate(o, c, e, x, RiskPolicy(), 100000, allow_synthetic_policy=True)
        self.assertEqual(r["n_fills"], 0); self.assertTrue(any("policy_inactive" in m for _, _, m in r["rejections"])); self.assertEqual(r["final_cash_vbt"], 100000)
    def test_no_signals_no_trades_cash_flat(self):
        o, c, e, x = mk(); r = evaluate(o, c, e, x, POL, 100000, allow_synthetic_policy=True); self.assertEqual(r["final_cash_vbt"], 100000)
    def test_per_stock_cap_sizing(self):
        o, c, e, x = mk(); e.iloc[1, 0] = True
        r = evaluate(o, c, e, x, POL, 100000, allow_synthetic_policy=True)
        q = r["open_positions"]["A"]; self.assertLessEqual(q * c["A"].iloc[1], 0.25 * 100000 + 1); self.assertGreater(q * c["A"].iloc[1], 0.24 * 100000 - c["A"].iloc[1])
    def test_next_open_fill(self):
        o, c, e, x = mk(); e.iloc[2, 1] = True; x.iloc[5, 1] = True
        r = evaluate(o, c, e, x, POL, 100000, allow_synthetic_policy=True)
        tr = r["portfolio"].trades.records_readable; self.assertEqual(len(tr), 1)
        self.assertEqual(pd.Timestamp(tr["Entry Timestamp"].iloc[0]), c.index[3])
    def test_benchmark(self):
        o, c, e, x = mk(); r = evaluate(o, c, e, x, POL, 1000, allow_synthetic_policy=True, benchmark_close=c["A"]); self.assertGreater(r["benchmark_return"], 0)
if __name__ == "__main__": unittest.main()
