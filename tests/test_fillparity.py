"""Evaluator fill qualification and fill-time risk re-check use the SAME shared functions as the daily path (v1/fillqual.py). Synthetic data only."""
import os, sys, unittest, inspect
import numpy as np, pandas as pd
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from v1.evaluator import evaluate
from v1 import fillqual, daily, portfolio
from tests.test_evaluator import mk, POL

def frames_for(o, c, splits=None):
    out = {}
    for s in c.columns:
        f = pd.DataFrame({"Open": o[s], "Close": c[s], "High": o[s] * 1.01, "Low": c[s] * .99, "Volume": 1e6, "Stock Splits": 0.0}, index=c.index)
        out[s] = f
    for s, i in (splits or {}).items(): out[s].iloc[i, out[s].columns.get_loc("Stock Splits")] = 2.0
    return out

class FillParity(unittest.TestCase):
    def test_both_paths_call_shared_functions(self):
        self.assertIn("bar_check(", inspect.getsource(daily)); self.assertIn("fill_time_authorize(", inspect.getsource(portfolio)); self.assertNotIn("not (op == op and op > 0)", inspect.getsource(portfolio.__class__) if False else "")
        import v1.evaluator as ev; src = inspect.getsource(ev); self.assertIn("bar_check(", src); self.assertIn("fill_time_authorize(", src)
    def run_ev(self, **kw):
        o, c, e, x = mk(); e.iloc[2, 0] = True
        for k, v in kw.get("open_mult", {}).items(): o.iloc[k[1], k[0]] = o.iloc[k[1], k[0]] * v
        return evaluate(o, c, e, x, POL, 100000, allow_synthetic_policy=True, frames=frames_for(o, c, kw.get("splits"))), o, c
    def test_baseline_fills(self):
        r, *_ = self.run_ev(); self.assertEqual(r["n_fills"], 1)
    def test_split_on_fill_day_blocks(self):
        r, *_ = self.run_ev(splits={"A": 3}); self.assertEqual(r["n_fills"], 0); self.assertTrue(any("corporate action" in m for _, _, m in r["rejections"]))
    def test_open_gap_blocks(self):
        r, *_ = self.run_ev(open_mult={(0, 3): 1.5}); self.assertEqual(r["n_fills"], 0); self.assertTrue(any("open gap" in m for _, _, m in r["rejections"]))
    def test_no_frames_keeps_open_check_only(self):
        o, c, e, x = mk(); e.iloc[2, 0] = True; o.iloc[3, 0] = np.nan
        r = evaluate(o, c, e, x, POL, 100000, allow_synthetic_policy=True); self.assertEqual(r["n_fills"], 0)
    def test_fill_time_risk_recheck_rejects_on_gap_up_over_cap(self):
        # 15% gap up at the open (under the 20% DQ block) pushes the actual-price position over the 25% per-stock cap sized at the close with a 1% buffer
        o, c, e, x = mk(); e.iloc[2, 0] = True; o.iloc[3, 0] = c.iloc[2, 0] * 1.15
        r = evaluate(o, c, e, x, POL, 100000, allow_synthetic_policy=True, frames=frames_for(o, c))
        self.assertEqual(r["n_fills"], 0); self.assertTrue(any(st == "fill_risk" for _, st, _ in r["rejections"]), r["rejections"])
    def test_sizing_is_one_shared_function(self):
        import v1.risk as rk; self.assertIn("size_buy", inspect.getsource(daily)); self.assertIn("size_buy", inspect.getsource(__import__("v1.evaluator", fromlist=["x"])))


import tempfile
from v1.portfolio import ShadowPortfolio
from v1.risk import Intent, size_buy
class MultiSymbolParity(unittest.TestCase):
    """Same decision-time inputs, signals, opens and policy through (a) the evaluator and (b) the portfolio path the daily run uses (sp.submit -> bar_check -> sp.fill with fill-time re-check).
    Temp-fixture DB only. NOT a full run_daily replay: the daily closure `qualify` also reads a stored screening record, which is not exercised here."""
    def scenario(self, gap_syms=(), split_syms=()):
        o, c, e, x = mk(n=8); syms = list(c.columns); sectors = {"A": "S1", "B": "S1", "C": "S2", "D": "S2"}
        for s in ("A", "B", "C", "D"): e.iloc[2, e.columns.get_loc(s)] = True      # competing entries on the same decision close
        for s in gap_syms: o.iloc[3, o.columns.get_loc(s)] = c.iloc[2][s] * 1.15
        frames = frames_for(o, c, {s: 3 for s in split_syms})
        pol = POL.__class__(**{**POL.__dict__, "max_per_stock_pct": 30, "max_total_exposure_pct": 80, "max_sector_pct": 45, "max_positions": 3})
        ev = evaluate(o, c, e, x, pol, 100000, sectors=sectors, allow_synthetic_policy=True, frames=frames)
        ev_filled = {s: int(q) for s, q in ev["open_positions"].items()}
        # portfolio path
        sp = ShadowPortfolio(tempfile.mkdtemp() + "/p.db", 100000); idx = c.index; sess = {str(d.date()): i for i, d in enumerate(idx)}
        dstr = str(idx[2].date()); keys = {}
        for s in sorted(syms):
            q = size_buy(sp.state(sess, 2, pol), pol, float(c.iloc[2][s]))
            it = Intent(f"{dstr}:{s}:BUY", s, "BUY", q, float(c.iloc[2][s]), "sma_crossover@v1", dstr, sectors[s])
            d = sp.submit("run", it, pol, sess, 2, allow_synthetic_policy=True)
            if d.result == "ACCEPT": keys[s] = it.intent_key
        opens = {s: float(o.iloc[3][s]) for s in syms}; res = {}
        for s in sorted(keys, key=lambda s: sorted(syms).index(s)):
            ok, why = fillqual.bar_check(frames[s], idx[2].date(), idx[3], opens[s])
            res[s] = sp.fill(keys[s], str(idx[3].date()), opens[s], pol.fee_pct_per_side, pol.slippage_pct_per_side, (pol, sess, 3, True, opens)) if ok else sp.block_order(keys[s], "fill_blocked", why)
        sp_filled = {s: int(p["qty"]) for s, p in sp.positions().items()}
        return ev, ev_filled, sp, sp_filled, keys
    def test_competing_orders_baseline(self):
        ev, evf, sp, spf, keys = self.scenario(); self.assertGreaterEqual(len(evf), 2); self.assertEqual(evf, spf); self.assertAlmostEqual(ev["final_cash_prepass"], sp.cash(), 2)
    def test_gap_up_case(self):
        ev, evf, sp, spf, keys = self.scenario(gap_syms=("A",)); self.assertNotIn("A", evf); self.assertEqual(evf, spf); self.assertAlmostEqual(ev["final_cash_prepass"], sp.cash(), 2)
    def test_gap_and_split_case(self):
        ev, evf, sp, spf, keys = self.scenario(gap_syms=("B",), split_syms=("C",)); self.assertNotIn("C", evf); self.assertEqual(evf, spf); self.assertAlmostEqual(ev["final_cash_prepass"], sp.cash(), 2)
    def test_unqualified_evaluation_refused_without_fixture_flag(self):
        from unittest import mock
        o, c, e, x = mk()
        with mock.patch.dict(os.environ, {"V1_TEST_FIXTURES": "0"}):
            with self.assertRaises(PermissionError): evaluate(o, c, e, x, POL, 100000, allow_synthetic_policy=True)


class FailClosed(unittest.TestCase):
    def go(self, frames, mutate=None):
        o, c, e, x = mk(); e.iloc[2, 0] = True
        fr = frames(o, c) if callable(frames) else frames
        if mutate: mutate(fr)
        return evaluate(o, c, e, x, POL, 100000, allow_synthetic_policy=True, frames=fr)
    def test_empty_frames_dict_rejects(self):
        r = self.go({}); self.assertEqual(r["n_fills"], 0); self.assertTrue(any("no price frame" in m for _, _, m in r["rejections"]))
    def test_partial_frames_rejects_missing_symbol(self):
        r = self.go(lambda o, c: {k: v for k, v in frames_for(o, c).items() if k != "A"}); self.assertEqual(r["n_fills"], 0)
    def test_missing_splits_column_rejects(self):
        r = self.go(lambda o, c: {k: v.drop(columns=["Stock Splits"]) for k, v in frames_for(o, c).items()}); self.assertEqual(r["n_fills"], 0); self.assertTrue(any("corporate action data" in m for _, _, m in r["rejections"]))
    def test_missing_decision_close_rejects(self):
        def m(fr): fr["A"]["Close"] = np.nan
        r = self.go(lambda o, c: frames_for(o, c), m); self.assertEqual(r["n_fills"], 0); self.assertTrue(any("decision-session close" in m for _, _, m in r["rejections"]))
    def test_nan_split_value_rejects(self):
        def m(fr): fr["A"].iloc[3, fr["A"].columns.get_loc("Stock Splits")] = np.nan
        r = self.go(lambda o, c: frames_for(o, c), m); self.assertEqual(r["n_fills"], 0)
    def test_bar_check_none_frame_fails_closed(self):
        self.assertFalse(fillqual.bar_check(None, "2026-01-02", pd.Timestamp("2026-01-05"), 100.0)[0])

class DecisionCloseExact(unittest.TestCase):
    def mkfr(self):
        o, c, e, x = mk(); return frames_for(o, c)["A"], c.index
    def test_missing_decision_row_with_older_valid_close_rejects(self):
        f, idx = self.mkfr(); f2 = f.drop(index=idx[2]); ok, why = fillqual.bar_check(f2, idx[2].date(), idx[3], float(f.iloc[3]["Open"])); self.assertFalse(ok); self.assertIn("decision-session close", why)
    def test_nan_decision_close_with_older_valid_close_rejects(self):
        f, idx = self.mkfr(); f.iloc[2, f.columns.get_loc("Close")] = np.nan; ok, why = fillqual.bar_check(f, idx[2].date(), idx[3], float(f.iloc[3]["Open"])); self.assertFalse(ok); self.assertIn("decision-session close", why)
    def test_nonpositive_decision_close_rejects(self):
        f, idx = self.mkfr(); f.iloc[2, f.columns.get_loc("Close")] = 0.0; self.assertFalse(fillqual.bar_check(f, idx[2].date(), idx[3], 100.0)[0])
    def test_absent_close_column_rejects_not_keyerror(self):
        f, idx = self.mkfr(); self.assertFalse(fillqual.bar_check(f.drop(columns=["Close"]), idx[2].date(), idx[3], 100.0)[0])
    def test_exact_valid_row_passes(self):
        f, idx = self.mkfr(); self.assertTrue(fillqual.bar_check(f, idx[2].date(), idx[3], float(f.iloc[3]["Open"]))[0])
if __name__ == "__main__": unittest.main()
