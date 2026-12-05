import os, sys, unittest
import numpy as np, pandas as pd
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from v1.indicators import rsi_wilder, sma
from v1.strategy import validate_v1
from v1.screening import screen, SCREEN_RULES
from v1 import nse_calendar as cal

def frame(n=300, drift=0.001, vol=1e6, seed=0, start="2025-01-01"):
    rng = np.random.default_rng(seed); idx = cal.sessions(start, "2026-12-31")[:n]   # OFFICIAL NSE sessions, never inferred
    c = 100 * np.cumprod(1 + drift + rng.normal(0, 0.005, n)); o = c * (1 + rng.normal(0, 0.001, n))
    h = np.maximum(o, c) * 1.002; l = np.minimum(o, c) * 0.998
    return pd.DataFrame({"Open": o, "High": h, "Low": l, "Close": c, "Volume": np.full(n, vol), "Stock Splits": np.zeros(n)}, index=idx)

AS_OF = str(frame().index[-1].date())
def rsi_ref(c, n):
    out = [np.nan] * len(c)
    gains = [max(c[i] - c[i-1], 0) for i in range(1, len(c))]; losses = [max(c[i-1] - c[i], 0) for i in range(1, len(c))]
    ag = sum(gains[:n]) / n; al = sum(losses[:n]) / n
    out[n] = 100 - 100 / (1 + ag / al)
    for i in range(n, len(gains)):
        ag = (ag * (n - 1) + gains[i]) / n; al = (al * (n - 1) + losses[i]) / n; out[i + 1] = 100 - 100 / (1 + ag / al)
    return out

class Indicators(unittest.TestCase):
    def test_wilder_known_value(self):  # hand-checkable: 14 alternating then one more
        c = pd.Series([44.34,44.09,44.15,43.61,44.33,44.83,45.10,45.42,45.84,46.08,45.89,46.03,45.61,46.28,46.28,46.00,46.03,46.41,46.22,45.64])
        r = rsi_wilder(c, 14)
        self.assertTrue(np.isnan(r.iloc[13])); self.assertAlmostEqual(r.iloc[14], 70.46, delta=0.1)  # StockCharts published first RSI ~70.53; independent loop below is the strict check
        ref = rsi_ref(list(c), 14)
        for a, b in zip(r.dropna(), [x for x in ref if x == x]): self.assertAlmostEqual(a, b, 9)
    def test_rsi_flat_is_50_not_nan(self): self.assertEqual(rsi_wilder(pd.Series([5.0] * 30), 14).iloc[-1], 50.0)
    def test_rsi_bounds(self):
        r = rsi_wilder(frame()["Close"], 14).dropna(); self.assertTrue(((r >= 0) & (r <= 100)).all())

class Strategy(unittest.TestCase):
    base = {"template": "sma_crossover", "params": {"fast": 50, "slow": 200}, "rationale": "x", "source_research": "research_2026.json"}
    def test_accept_versioned(self):
        ok, why, rec = validate_v1(self.base); self.assertTrue(ok, why); self.assertEqual(rec["strategy_version"], "sma_crossover@v1"); self.assertTrue(rec["cohort_id"].startswith("sma_crossover@v1:"))
    def test_cohort_changes_with_params(self):
        b = dict(self.base, params={"fast": 20, "slow": 200}); self.assertNotEqual(validate_v1(b)[2]["cohort_id"], validate_v1(self.base)[2]["cohort_id"])
    def test_abstain(self):
        ok, why, rec = validate_v1({"template": "ABSTAIN", "rationale": "evidence missing", "source_research": "r.json"}); self.assertTrue(ok); self.assertEqual(rec["action"], "ABSTAIN")
    def test_abstain_needs_rationale_and_ref(self):
        self.assertFalse(validate_v1({"template": "ABSTAIN"})[0])
    def test_abstain_no_params(self): self.assertFalse(validate_v1({"template": "ABSTAIN", "params": {"fast": 1}, "rationale": "r", "source_research": "s"})[0])
    def test_missing_rationale(self): self.assertFalse(validate_v1({k: v for k, v in self.base.items() if k != "rationale"})[0])
    def test_missing_ref(self): self.assertFalse(validate_v1({k: v for k, v in self.base.items() if k != "source_research"})[0])
    def test_range_and_type(self):
        self.assertFalse(validate_v1(dict(self.base, params={"fast": 5, "slow": 200}))[0])
        self.assertFalse(validate_v1(dict(self.base, params={"fast": 50.5, "slow": 200}))[0])
        self.assertFalse(validate_v1(dict(self.base, params={"fast": 50, "slow": 60}))[0])
    def test_code_injection_rejected(self):
        self.assertFalse(validate_v1(dict(self.base, code="import os"))[0]); self.assertFalse(validate_v1(dict(self.base, template="__import__('os')"))[0])
    def test_not_object(self): self.assertFalse(validate_v1("sma")[0])

class Screening(unittest.TestCase):
    def setUp(self):
        self.f = {"UP": frame(seed=1, drift=0.002), "FLAT": frame(seed=2, drift=-0.0005), "ILLIQ": frame(seed=3, drift=0.002, vol=10),
                  "SHORT": frame(n=100, seed=4), "BAD": frame(seed=5)}
        b = self.f["BAD"].copy(); b.iloc[-5:, b.columns.get_loc("Volume")] = 0; self.f["BAD"] = b
        for k in ("UP", "FLAT", "ILLIQ"): self.f[k] = self.f[k]
    def test_every_symbol_recorded(self):
        out = screen(self.f, AS_OF, unavailable=["NODATA"]); self.assertEqual(set(out.symbol), set(self.f) | {"NODATA"})
        self.assertEqual(out.set_index("symbol").loc["NODATA", "dq_state"], "UNAVAILABLE")
    def test_reasons_present_for_all_rejected(self):
        out = screen(self.f, AS_OF, unavailable=["NODATA"]); rej = out[~out.eligible]; self.assertTrue(rej.reject_reason.notna().all())
    def test_dq_states(self):
        o = screen(self.f, AS_OF).set_index("symbol"); self.assertEqual(o.loc["BAD", "dq_state"], "INVALID"); self.assertEqual(o.loc["SHORT", "dq_state"], "INCOMPLETE")
        self.assertFalse(o.loc["BAD", "eligible"]); self.assertFalse(o.loc["SHORT", "eligible"])
    def test_illiquid_rejected(self): self.assertEqual(screen(self.f, AS_OF).set_index("symbol").loc["ILLIQ", "reject_reason"], "illiquid")
    def test_uptrend_eligible_and_ranked(self):
        o = screen(self.f, AS_OF).set_index("symbol"); self.assertTrue(o.loc["UP", "eligible"]); self.assertEqual(o.loc["UP", "rank"], 1)
    def test_shortlist_cap_and_determinism(self):
        fr = {f"S{i}": frame(seed=10 + i, drift=0.002 + i * 1e-4) for i in range(8)}
        a, b = screen(fr, AS_OF), screen(fr, AS_OF); self.assertLessEqual(int(a.shortlisted.sum()), 5); self.assertTrue(a.equals(b))
    def test_missing_session_marks_incomplete(self):
        fr = {f"S{i}": frame(seed=20 + i, drift=0.002) for i in range(4)}; fr["S0"] = fr["S0"].drop(fr["S0"].index[-30:-20])
        self.assertEqual(screen(fr, AS_OF).set_index("symbol").loc["S0", "dq_state"], "INCOMPLETE")
    def test_large_unverified_jump_marks_invalid(self):
        fr = {f"S{i}": frame(n=300, seed=40 + i) for i in range(4)}; b = fr["S2"].copy(); b.iloc[-60:] = b.iloc[-60:] * 0.6; fr["S2"] = b
        o = screen(fr, AS_OF).set_index("symbol"); self.assertEqual(o.loc["S2", "dq_state"], "INVALID"); self.assertIn("close move", o.loc["S2", "dq_reasons"]); self.assertFalse(o.loc["S2", "eligible"])
    def test_stale_last_bar_incomplete(self):
        fr = {f"S{i}": frame(seed=30 + i) for i in range(4)}; fr["S1"] = fr["S1"].iloc[:-2]
        self.assertEqual(screen(fr, AS_OF).set_index("symbol").loc["S1", "dq_state"], "INCOMPLETE")
if __name__ == "__main__": unittest.main()
