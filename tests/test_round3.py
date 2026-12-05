"""Round-3 adversarial synthetic tests: policy validation, fill qualification (basis/calendar/first-eligible-session), frozen RSI window, per-stock LLM error records and crash-resume without re-issuing calls."""
import os, sys, tempfile, unittest, sqlite3, json, math
from unittest import mock
import numpy as np, pandas as pd
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from v1.policy import RiskPolicy
from v1.risk import Intent, authorize
from v1.portfolio import ShadowPortfolio
from v1.indicators import rsi_wilder
from v1.screening import screen
from v1 import dataquality as dq, daily as D, records
from tests.test_risk_portfolio import SYN, I, S, A
from tests.test_daily_universe import N, POL, RES, PROP, crafted
from tests.test_findings2 import Daily
from tests.test_screening_strategy import frame, AS_OF

class PolicyValidation(unittest.TestCase):
    def pol(self, **k): return RiskPolicy(**{**SYN.__dict__, **k})
    def test_each_adversarial_value_is_rejected_by_activation_and_governor(self):
        bad = [dict(fee_pct_per_side=-0.1), dict(slippage_pct_per_side=-1), dict(gap_buffer_pct=float("nan")), dict(max_per_stock_pct=float("inf")), dict(max_per_stock_pct=float("nan")),
               dict(max_positions=True), dict(max_positions=2.5), dict(max_positions=0), dict(max_per_stock_pct=0), dict(max_per_stock_pct=150), dict(max_total_exposure_pct=-5), dict(cash_reserve_pct=-1),
               dict(cash_reserve_pct=50, max_total_exposure_pct=70), dict(max_per_stock_pct=60, max_total_exposure_pct=50, max_sector_pct=100), dict(max_per_stock_pct=45, max_sector_pct=40),
               dict(max_drawdown_halt_pct=0), dict(max_drawdown_halt_pct=float("nan")), dict(stale_price_max_sessions=-1), dict(stale_price_max_sessions=True), dict(stale_price_max_sessions=1.5),
               dict(authorized_strategy_versions=["sma_crossover@v1"]), dict(authorized_strategy_versions=("not a version",)), dict(authorized_strategy_versions=(5,)), dict(fee_pct_per_side="0.05"), dict(fee_pct_per_side=99)]
        for b in bad:
            p = self.pol(**b); ok, why = p.activation_state(allow_synthetic=True); self.assertFalse(ok, b); self.assertIn("invalid", why, b)
            self.assertEqual(authorize(I(), S(), p, True).result, "REJECT", b)
    def test_consistent_values_still_valid(self): self.assertEqual(SYN.invalid(), []); self.assertTrue(SYN.activation_state(allow_synthetic=True)[0])
    def test_synthetic_not_usable_without_test_fixture_guard(self):
        with mock.patch.dict(os.environ, {"V1_TEST_FIXTURES": "0"}): self.assertFalse(SYN.activation_state(allow_synthetic=True)[0]); self.assertEqual(authorize(I(), S(), SYN, True).result, "REJECT")

class FillQualification(Daily):
    def pending_from(self, k_decision, **kw):
        """Insert a legitimately ACCEPTED pending BUY decided on session k_decision, as an earlier run would have."""
        sp = ShadowPortfolio(self.db, 100000); records.init(sp.con); idxmap = {str(d.date()): i for i, d in enumerate(self.idx)}
        for s in self.f: sp.con.execute("INSERT OR REPLACE INTO screening_results(run_id,symbol,dq_state) VALUES(?,?,?)", (f"daily-{self.idx[k_decision].date()}", s, "OK"))   # frozen decision-time verdict a real decision run would have stored
        d = sp.submit("r0", Intent("seed:X:BUY", "X.NS", "BUY", 10, 100.0, "sma_crossover@v1", str(self.idx[k_decision].date()), "S"), POL, idxmap, k_decision, allow_synthetic_policy=True)
        self.assertEqual(d.result, "ACCEPT"); return sp
    def assert_blocked(self, sp, text):
        con = sqlite3.connect(self.db); self.assertEqual(con.execute("SELECT COUNT(*) FROM fills").fetchone()[0], 0)
        st, note = con.execute("SELECT status, note FROM orders WHERE order_id='seed:X:BUY'").fetchone(); self.assertEqual(st, "REJECTED"); self.assertIn(text, note)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM rejections WHERE stage='fill_blocked'").fetchone()[0], 1); self.assertEqual(sp.cash(), 100000)
    def test_qualified_next_session_fills(self):
        sp = self.pending_from(N - 3); self.run_day(N - 2); self.assertEqual(sqlite3.connect(self.db).execute("SELECT COUNT(*) FROM fills").fetchone()[0], 1)
    def test_unresolved_split_on_fill_day_blocks_fill(self):
        sp = self.pending_from(N - 3); x = self.f["X.NS"].copy(); x["Stock Splits"] = 0.0; x.iloc[N - 2, x.columns.get_loc("Stock Splits")] = 2.0; self.f["X.NS"] = x
        self.run_day(N - 2); self.assert_blocked(sp, "not qualified")
    def test_big_unverified_price_break_blocks_fill(self):
        sp = self.pending_from(N - 3); x = self.f["X.NS"].copy(); x.iloc[N - 2:] = x.iloc[N - 2:] * 0.5; self.f["X.NS"] = x
        self.run_day(N - 2); self.assert_blocked(sp, "open gap")
    def test_missing_first_eligible_bar_not_filled_at_later_open(self):
        sp = self.pending_from(N - 4); self.run_day(N - 2)   # decided N-4, first eligible session N-3 was never run/available; N-2 is later
        self.assert_blocked(sp, "missed fill")
    def test_fill_day_volume_does_not_affect_open_fill(self):
        sp = self.pending_from(N - 3); x = self.f["X.NS"].copy(); x.iloc[N - 2, x.columns.get_loc("Volume")] = 0; self.f["X.NS"] = x
        self.run_day(N - 2); self.assertEqual(sqlite3.connect(self.db).execute("SELECT COUNT(*) FROM fills").fetchone()[0], 1)   # fill-day volume is not known at the open: must NOT affect an open fill
    def test_price_bar_on_holiday_does_not_affect_open_fill(self):
        sp = self.pending_from(N - 3); hol = pd.Timestamp("2026-01-15")
        for k, df in list(self.f.items()):
            row = df.iloc[[100]].copy(); row.index = [hol]; self.f[k] = pd.concat([df, row]).sort_index()
        if hol > self.idx[N - 2]: self.skipTest("fixture does not span holiday")
        self.run_day(N - 2); self.assertEqual(sqlite3.connect(self.db).execute("SELECT COUNT(*) FROM fills").fetchone()[0], 1)   # sessions come from the official calendar, never from price bars
    def test_synthetic_flag_cannot_bypass_when_guard_off(self):
        with mock.patch.dict(os.environ, {"V1_TEST_FIXTURES": "0"}):
            r = self.run_day(N - 2, research_fn=RES, proposal_fn=PROP); self.assertTrue(all(d[1] == "REJECT" for d in r["decisions"])); self.assertEqual(sqlite3.connect(self.db).execute("SELECT COUNT(*) FROM fills").fetchone()[0], 0)

class FrozenRSIWindow(unittest.TestCase):
    def fr(self): return {f"S{i}": frame(n=300, seed=300 + i, drift=0.001) for i in range(5)}
    def test_screening_invariant_to_bars_before_the_window(self):
        fr = self.fr(); o1 = screen(fr, AS_OF); w0 = o1.attrs["canonical"].index[0]
        fr2 = {k: v.copy() for k, v in fr.items()}
        for k, v in fr2.items(): v.loc[v.index < w0, ["Open", "High", "Low", "Close"]] *= 1.37   # change history OUTSIDE the window
        o2 = screen(fr2, AS_OF); cols = ["symbol", "rsi14", "sma50", "sma200", "ret63", "rank", "dq_state"]
        pd.testing.assert_frame_equal(o1[cols].reset_index(drop=True), o2[cols].reset_index(drop=True))
    def test_rsi_equals_wilder_on_the_window_only(self):
        fr = self.fr(); o = screen(fr, AS_OF); c = o.attrs["canonical"]
        for s in fr: self.assertAlmostEqual(o.set_index("symbol").loc[s, "rsi14"], float(rsi_wilder(c.frames[s]["Close"], 14).iloc[-1]), 12)
    def test_difference_from_full_history_wilder_is_documented_and_small(self):
        fr = self.fr(); o = screen(fr, AS_OF).set_index("symbol")
        for s, df in fr.items():
            full = float(rsi_wilder(df["Close"], 14).iloc[-1]); self.assertLess(abs(o.loc[s, "rsi14"] - full), 1e-3)   # (13/14)^236 seed decay, so identical to ~1e-3 RSI points

class LlmResilience(Daily):
    def setUp(self):
        super().setUp(); self.f = {f"U{i}.NS": frame(n=N, seed=400 + i, drift=0.002) for i in range(4)}
        self.u = [{"yahoo_symbol": s, "sector": "SEC", "symbol": s[:-3]} for s in self.f]; self.idx = self.f["U0.NS"].index
        self.rcalls, self.pcalls = [], []
    def res(self, fail=()):
        def f(s, d):
            self.rcalls.append(s)
            if s in fail: raise RuntimeError("provider 500")
            return RES(s, d)
        return f
    def prop(self, crash_on=None):
        class Crash(BaseException): pass
        def f(s, d, r):
            self.pcalls.append(s)
            if s == crash_on: raise Crash("process died mid-response")
            return {"template": "ABSTAIN", "rationale": "x", "source_research": f"daily-{d}:{s}"}
        return f, Crash
    def test_one_research_failure_does_not_lose_other_stocks(self):
        sl = D.run_daily  # shortlist from a dry screen
        r0 = self.run_day(N - 2); short = r0["shortlist"]; self.assertGreaterEqual(len(short), 3)
        d2 = tempfile.mkdtemp(); self.db = d2 + "/b.db"
        r = self.run_day(N - 2, research_fn=self.res(fail=(short[1],)), proposal_fn=self.prop()[0]); con = sqlite3.connect(self.db)
        st = dict(con.execute("SELECT symbol, status FROM research_runs").fetchall()); self.assertEqual(st[short[1]], "ERROR"); self.assertTrue(all(st[s] == "OK" for s in short if s != short[1]))
        self.assertEqual(r["status"], "DONE"); self.assertIn("provider 500", con.execute("SELECT error FROM research_runs WHERE symbol=?", (short[1],)).fetchone()[0])
        self.assertEqual(con.execute("SELECT status FROM llm_calls WHERE call_id LIKE ? ", (f"%{short[1]}:research",)).fetchone()[0], "ERROR")
    def test_crash_mid_proposal_resume_never_reissues_completed_or_ambiguous_calls(self):
        r0 = self.run_day(N - 2); short = r0["shortlist"]; self.assertGreaterEqual(len(short), 3)
        d2 = tempfile.mkdtemp(); self.db = d2 + "/c.db"; self.rcalls.clear(); self.pcalls.clear()
        pf, Crash = self.prop(crash_on=short[1])
        with self.assertRaises(Crash): self.run_day(N - 2, research_fn=self.res(), proposal_fn=pf)
        con = sqlite3.connect(self.db)
        self.assertEqual(con.execute("SELECT status FROM llm_calls WHERE call_id=?", (f"daily-{self.idx[N-2].date()}:{short[1]}:proposal",)).fetchone()[0], "STARTED")   # crashed mid-response: ambiguous
        self.assertEqual(con.execute("SELECT status FROM llm_calls WHERE call_id=?", (f"daily-{self.idx[N-2].date()}:{short[0]}:proposal",)).fetchone()[0], "DONE")
        self.rcalls.clear(); self.pcalls.clear(); pf2, _ = self.prop()
        r = self.run_day(N - 2, research_fn=self.res(), proposal_fn=pf2); self.assertEqual(r["status"], "DONE")
        self.assertEqual(self.rcalls, short[2:])                 # stocks 0 and 1 research NOT repeated
        self.assertEqual(self.pcalls, short[2:])                 # stock 0 proposal stored, stock 1 ambiguous, neither re-issued
        self.assertTrue(any("ambiguous" in n for n in r["notes"]))
        self.assertIn("ambiguous", con.execute("SELECT reasons FROM strategy_proposals WHERE symbol=?", (short[1],)).fetchone()[0])
    def test_crash_mid_research_resume_does_not_reissue_that_call(self):
        r0 = self.run_day(N - 2); short = r0["shortlist"]; d2 = tempfile.mkdtemp(); self.db = d2 + "/f.db"
        class Crash(BaseException): pass
        def rf(s, d):
            self.rcalls.append(s)
            if s == short[1]: raise Crash("died")
            return RES(s, d)
        pf, _ = self.prop()
        with self.assertRaises(Crash): self.run_day(N - 2, research_fn=rf, proposal_fn=pf)
        self.rcalls.clear(); self.pcalls.clear(); r = self.run_day(N - 2, research_fn=self.res(), proposal_fn=self.prop()[0])
        self.assertEqual(self.rcalls, short[2:]); self.assertEqual(sqlite3.connect(self.db).execute("SELECT status FROM research_runs WHERE symbol=?", (short[1],)).fetchone()[0], "AMBIGUOUS_INTERRUPTED")
    def test_research_persisted_before_any_portfolio_effect(self):
        r0 = self.run_day(N - 2); short = r0["shortlist"]; d2 = tempfile.mkdtemp(); self.db = d2 + "/e.db"
        pf, Crash = self.prop(crash_on=short[0])
        with self.assertRaises(Crash): self.run_day(N - 2, research_fn=self.res(), proposal_fn=pf)
        con = sqlite3.connect(self.db); self.assertEqual(con.execute("SELECT COUNT(*) FROM research_runs WHERE status='OK'").fetchone()[0], 1); self.assertEqual(con.execute("SELECT COUNT(*) FROM intents").fetchone()[0], 0)
if __name__ == "__main__": unittest.main()
