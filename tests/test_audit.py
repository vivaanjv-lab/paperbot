"""Integration-boundary audit tests (synthetic): forgery, pending reservations, fill-time recheck, concurrency, crash rollback, calendar, evaluator/daily parity."""
import os, sys, tempfile, threading, unittest, sqlite3
from unittest import mock
import numpy as np, pandas as pd
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from v1.policy import RiskPolicy
from v1.risk import Intent
from v1.portfolio import ShadowPortfolio
from v1.evaluator import evaluate
from v1.signals import make_signals
from v1.screening import screen
from v1 import nse_calendar as cal, dataquality as dq
from v1 import daily as D
from tests.test_risk_portfolio import SYN, IDX, I
import tests.test_daily_universe as TDU
from tests.test_daily_universe import world, N, POL, RES, PROP
def _D(): return TDU.Daily()
from tests.test_screening_strategy import frame

class Forgery(unittest.TestCase):
    def setUp(self): self.d = tempfile.mkdtemp(); self.sp = ShadowPortfolio(self.d + "/s.db", 100000)
    def test_cannot_fill_order_without_accept_decision(self):
        sp = self.sp; sp.con.execute("INSERT INTO intents VALUES('f','r','2026-01-02','AAA','BUY',10,100.0,'sma_crossover@v1','S1','','', 't', NULL)")
        sp.con.execute("INSERT INTO orders(order_id,status,note) VALUES('f','PENDING','forged')")
        self.assertEqual(sp.fill("f", "2026-01-05", 100.0, .05, .05), "REJECTED"); self.assertEqual(sp.cash(), 100000); self.assertEqual(sp.positions(), {})
    def test_cannot_fill_rejected_decision(self):
        d = sp = self.sp; r = sp.submit("r", I(q=0), SYN, IDX, 1, allow_synthetic_policy=True); self.assertEqual(r.result, "REJECT")
        sp.con.execute("UPDATE orders SET status='PENDING'")   # tamper: flip order back to pending
        self.assertEqual(sp.fill("k1", "2026-01-05", 100.0, .05, .05), "REJECTED"); self.assertEqual(sp.cash(), 100000)
    def test_caller_string_cannot_activate_synthetic_or_unset_policy(self):
        fake = RiskPolicy(**{**SYN.__dict__, "synthetic": False, "approved_by_user_at": "wamid.FAKE"})   # still 'ok' by string: documented limitation, see below
        self.assertTrue(fake.activation_state()[0])   # NOTE: a string cannot prove user approval; this is a KNOWN LIMITATION, asserted so it stays visible
        self.assertFalse(RiskPolicy(approved_by_user_at="x").activation_state()[0])   # approval string alone never activates unset values

class Reservations(unittest.TestCase):
    def setUp(self): self.d = tempfile.mkdtemp(); self.sp = ShadowPortfolio(self.d + "/s.db", 100000)
    def sub(self, i): return self.sp.submit("r", i, SYN, IDX, 1, allow_synthetic_policy=True)
    def test_pending_buys_count_against_caps_cash_and_positions(self):
        self.assertEqual(self.sub(I(key="a", sym="A", q=300, sec="S1")).result, "ACCEPT")   # 30k pending
        d = self.sub(I(key="b", sym="B", q=300, sec="S2")); self.assertEqual(d.result, "ACCEPT")   # 60k pending total, under 70% cap
        d = self.sub(I(key="c", sym="C", q=300, sec="S3")); self.assertEqual(d.result, "REJECT"); self.assertTrue(any("total exposure" in r or "cash reserve" in r or "max positions" in r for r in d.reasons))
    def test_pending_same_symbol_counts_toward_stock_cap(self):
        self.assertEqual(self.sub(I(key="a", q=300)).result, "ACCEPT"); self.assertIn("per-stock exposure cap", self.sub(I(key="b", q=300)).reasons)
    def test_pending_counts_toward_max_positions(self):
        self.sub(I(key="a", sym="A", q=10, sec="S1")); self.sub(I(key="b", sym="B", q=10, sec="S2")); self.assertIn("max positions reached", self.sub(I(key="c", sym="C", q=10, sec="S3")).reasons)
    def test_fee_slippage_gap_in_cash_check(self):
        # cost incl. 0.05+0.05+2.0 = 2.1% -> 97,000 shares value fits cash only if 2.1% added
        self.assertEqual(self.sub(I(q=48000 // 100)).result, "REJECT")   # per-stock cap, sanity
        s2 = ShadowPortfolio(self.d + "/t.db", 1000); d = s2.submit("r", I(q=10, px=98.0), RiskPolicy(**{**SYN.__dict__, "cash_reserve_pct": 0.0, "max_per_stock_pct": 100, "max_total_exposure_pct": 100, "max_sector_pct": 100}), IDX, 1, allow_synthetic_policy=True)
        self.assertEqual(d.result, "REJECT"); self.assertTrue(any("insufficient cash" in r for r in d.reasons))   # 980*1.021=1000.6 > 1000
    def test_pending_sell_blocks_second_sell(self):
        self.sub(I(key="b", q=100)); self.sp.fill("b", "2026-01-05", 100.0, .05, .05)
        self.assertEqual(self.sub(I(key="s1", side="SELL", q=100)).result, "ACCEPT"); self.assertEqual(self.sub(I(key="s2", side="SELL", q=100)).result, "REJECT")
    def test_fill_time_recheck_rejects_gap_up_breach(self):
        self.assertEqual(self.sub(I(key="a", q=390, px=100.0)).result, "ACCEPT")   # 39% + 2% buffer ok at decision
        st = (SYN, IDX, 2, True)   # next session index 2
        self.assertEqual(self.sp.fill("a", "2026-01-05", 120.0, .05, .05, recheck=st), "REJECTED")   # open +20%: 47% > 40% cap
        self.assertEqual(self.sp.cash(), 100000); self.assertTrue(self.sp.con.execute("SELECT 1 FROM rejections WHERE stage='fill_risk'").fetchone())
    def test_fill_time_recheck_passes_when_within_cap(self):
        self.assertEqual(self.sub(I(key="a", q=390, px=100.0)).result, "ACCEPT"); self.assertEqual(self.sp.fill("a", "2026-01-05", 101.0, .05, .05, recheck=(SYN, IDX, 2, True)), "FILLED")

class Atomicity(unittest.TestCase):
    def setUp(self): self.d = tempfile.mkdtemp(); self.p = self.d + "/s.db"; self.sp = ShadowPortfolio(self.p, 100000)
    def test_crash_mid_submit_rolls_back_everything(self):
        import v1.portfolio as P
        with mock.patch.object(P.json, "dumps", side_effect=RuntimeError("crash")):
            with self.assertRaises(RuntimeError): self.sp.submit("r", I(), SYN, IDX, 1, allow_synthetic_policy=True)
        for t in ("intents", "risk_decisions", "orders", "rejections"): self.assertEqual(self.sp.con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0], 0, t)
        self.assertEqual(self.sp.submit("r", I(), SYN, IDX, 1, allow_synthetic_policy=True).result, "ACCEPT")   # retry works
    def test_crash_mid_fill_rolls_back_cash_and_position(self):
        import v1.portfolio as P
        self.sp.submit("r", I(q=100), SYN, IDX, 1, allow_synthetic_policy=True)
        with mock.patch.object(P, "_now", side_effect=RuntimeError("crash")):
            with self.assertRaises(RuntimeError): self.sp.fill("k1", "2026-01-05", 100.0, .05, .05)
        self.assertEqual(self.sp.cash(), 100000); self.assertEqual(self.sp.positions(), {}); self.assertEqual(self.sp.con.execute("SELECT status FROM orders").fetchone()[0], "PENDING")
        self.assertEqual(self.sp.fill("k1", "2026-01-05", 100.0, .05, .05), "FILLED")
    def test_concurrent_submits_respect_total_cap(self):
        pol = RiskPolicy(**{**SYN.__dict__, "max_per_stock_pct": 60, "max_positions": 5, "max_sector_pct": 100, "max_total_exposure_pct": 70})
        res = []; barrier = threading.Barrier(6)
        def go(i):
            sp = ShadowPortfolio(self.p); barrier.wait()
            res.append(sp.submit("r", I(key=f"k{i}", sym=f"S{i}", q=550, sec=f"X{i}"), pol, IDX, 1, allow_synthetic_policy=True).result)
        ts = [threading.Thread(target=go, args=(i,)) for i in range(6)]; [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual(res.count("ACCEPT"), 1, res)   # 55k each: second would breach total 70% -> exactly one accepted
    def test_concurrent_same_intent_key_single_record(self):
        res = []; barrier = threading.Barrier(5)
        def go():
            sp = ShadowPortfolio(self.p); barrier.wait(); res.append(sp.submit("r", I(), SYN, IDX, 1, allow_synthetic_policy=True).result)
        ts = [threading.Thread(target=go) for _ in range(5)]; [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual(set(res), {"ACCEPT"}); self.assertEqual(self.sp.con.execute("SELECT COUNT(*) FROM intents").fetchone()[0], 1)
    def test_concurrent_fills_single_fill(self):
        self.sp.submit("r", I(q=100), SYN, IDX, 1, allow_synthetic_policy=True); res = []; barrier = threading.Barrier(5)
        def go():
            sp = ShadowPortfolio(self.p); barrier.wait(); res.append(sp.fill("k1", "2026-01-05", 100.0, .05, .05))
        ts = [threading.Thread(target=go) for _ in range(5)]; [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual(self.sp.con.execute("SELECT COUNT(*) FROM fills").fetchone()[0], 1); self.assertEqual(self.sp.positions()["AAA"]["qty"], 100)
    def test_crash_mid_daily_run_resume_equals_clean_run(self):
        t = _D(); t.setUp()
        with mock.patch("v1.daily.ShadowPortfolio.value", side_effect=RuntimeError("crash before valuation")):
            with self.assertRaises(RuntimeError): t.run_day(N - 2, research_fn=RES, proposal_fn=PROP)
        r = t.run_day(N - 2, research_fn=RES, proposal_fn=PROP); self.assertEqual(r["status"], "DONE")
        t2 = _D(); t2.setUp(); t2.run_day(N - 2, research_fn=RES, proposal_fn=PROP)
        q = lambda db, sql: sqlite3.connect(db).execute(sql).fetchall()
        for sql in ("SELECT intent_key,result FROM risk_decisions", "SELECT COUNT(*) FROM intents", "SELECT status FROM orders"): self.assertEqual(q(t.db, sql), q(t2.db, sql))

class Calendar(unittest.TestCase):
    def fr(self, n=260, k=6, seed=70):
        return {f"S{i}": frame(n=n, seed=seed + i, start="2025-01-01") for i in range(k)}, None
    def test_official_calendar_facts_from_circulars(self):
        self.assertTrue(cal.is_session("2025-03-18"))      # normal session (not in NSE/CMTR/65587)
        self.assertFalse(cal.is_session("2026-01-15"))     # NSE/CMTR/72260
        self.assertTrue(cal.is_session("2025-02-01")); self.assertTrue(cal.is_session("2025-10-21")); self.assertFalse(cal.is_session("2025-10-22"))
        self.assertTrue(cal.is_session("2026-02-01")); self.assertTrue(cal.is_session("2026-11-08")); self.assertFalse(cal.is_session("2026-11-24"))
    def test_outside_coverage_fails_closed(self):
        with self.assertRaises(cal.CalendarUnverified): cal.is_session("2027-01-04")
        with self.assertRaises(cal.CalendarUnverified): cal.window("2025-03-01", 250)   # not enough official sessions inside coverage
    def test_all_symbols_bad_on_official_session_is_not_deleted_or_certified_ok(self):
        """The Mar-18-2025 pattern: every symbol has a flat zero-volume Yahoo row on a REAL session. It must stay an explicit gap and fail every symbol, not be dropped."""
        fr, _ = self.fr(); d = pd.Timestamp("2025-03-18"); self.assertIn(d, fr["S0"].index)
        for k, df in fr.items():
            df = df.copy(); df.loc[d, ["Open", "High", "Low"]] = df.loc[d, "Close"]; df.loc[d, "Volume"] = 0; fr[k] = df
        as_of = str(fr["S0"].index[-1].date()); out = screen(fr, as_of); c = out.attrs["canonical"]
        self.assertIn("2025-03-18", c.gaps); self.assertEqual(set(out.dq_state), {"INVALID"}); self.assertFalse(out.eligible.any())
        self.assertTrue(all("2025-03-18" in r for r in out.dq_reasons))
    def test_calendar_conflict_fails_closed(self):
        """Valid bars on a date the official calendar calls a holiday => calendar unverified => nothing eligible."""
        fr, _ = self.fr(); hol = pd.Timestamp("2026-01-15")
        for k, df in fr.items():
            row = df.iloc[[100]].copy(); row.index = [hol]; fr[k] = pd.concat([df, row]).sort_index()
        as_of = str(fr["S0"].index[-1].date())
        if pd.Timestamp(as_of) < hol or hol < cal.window(as_of, 250)[0]: self.skipTest("fixture does not span the holiday")
        out = screen(fr, as_of); self.assertFalse(out.attrs["canonical"].calendar_ok); self.assertEqual(set(out.reject_reason), {"calendar_unverified"}); self.assertFalse(out.eligible.any())
    def test_flat_row_on_official_holiday_is_ignored_not_a_session(self):
        fr, _ = self.fr(n=300); hol = pd.Timestamp("2026-01-15"); as_of = str(fr["S0"].index[-1].date())
        for k, df in fr.items():
            row = df.iloc[[100]].copy(); row.index = [hol]; row[["Open", "High", "Low"]] = row["Close"].iloc[0]; row["Volume"] = 0; fr[k] = pd.concat([df, row]).sort_index()
        out = screen(fr, as_of); self.assertTrue(out.attrs["canonical"].calendar_ok); self.assertNotIn(hol, out.attrs["canonical"].index)
    def test_missing_special_session_bar_is_explicit_and_needs_sourced_acceptance(self):
        fr, _ = self.fr(n=260); sat = pd.Timestamp("2025-02-01"); self.assertIn(sat, fr["S0"].index)
        fr = {k: df.drop(sat) for k, df in fr.items()}; as_of = str(fr["S0"].index[-1].date())
        o = screen(fr, as_of); self.assertEqual(set(o.dq_state), {"INCOMPLETE"}); self.assertFalse(o.eligible.any())
        o2 = screen(fr, as_of, accepted_gaps={"2025-02-01": "test: explicit, sourced acceptance"})
        self.assertEqual(set(o2.dq_state), {"OK"}); self.assertEqual(o2.attrs["canonical"].accepted_gaps, {"2025-02-01": "test: explicit, sourced acceptance"})
    def test_dq_window_is_exactly_the_indicator_window(self):
        fr, _ = self.fr(n=300); as_of = str(fr["S0"].index[-1].date()); c = dq.build(fr, as_of)
        self.assertEqual(len(c.index), 250); self.assertTrue(all(len(w) == 250 and w.index.equals(c.index) for w in c.frames.values()))
    def test_price_break_just_outside_window_not_flagged_inside_flagged(self):
        fr, _ = self.fr(n=300); as_of = str(fr["S0"].index[-1].date()); w0 = dq.build(fr, as_of).index[0]
        out_i = fr["S0"].index.get_loc(w0) - 5; ins_i = fr["S0"].index.get_loc(w0) + 5
        a = fr["S0"].copy(); a.iloc[out_i:] *= 0.5; b = fr["S1"].copy(); b.iloc[ins_i:] *= 0.5
        o = screen({**fr, "S0": a, "S1": b}, as_of).set_index("symbol")
        self.assertEqual(o.loc["S0", "dq_state"], "OK"); self.assertEqual(o.loc["S1", "dq_state"], "INVALID"); self.assertIn("close move", o.loc["S1", "dq_reasons"])
    def test_split_event_in_window_invalid_unless_explicit_override(self):
        fr, _ = self.fr(n=300); as_of = str(fr["S0"].index[-1].date()); w = dq.build(fr, as_of).index; d = w[50]
        x = fr["S0"].copy(); x["Stock Splits"] = 0.0; x.loc[d, "Stock Splits"] = 5.0; fr["S0"] = x
        self.assertEqual(screen(fr, as_of).set_index("symbol").loc["S0", "dq_state"], "INVALID")
        o = screen(fr, as_of, verified_overrides={("S0", str(d.date())): "test source ref"}).set_index("symbol"); self.assertEqual(o.loc["S0", "dq_state"], "OK")
    def test_run_daily_refuses_non_session_and_out_of_coverage_as_of(self):
        t = _D(); t.setUp()
        with self.assertRaises(cal.CalendarUnverified): D.run_daily(t.db, "2025-01-04", t.f, t.u, POL, t.d, allow_synthetic_policy=True)   # Saturday, no special session
        with self.assertRaises(cal.CalendarUnverified): D.run_daily(t.db, "2027-01-04", t.f, t.u, POL, t.d, allow_synthetic_policy=True)
    def test_single_canonical_frame_feeds_screening_and_signals(self):
        t = _D(); t.setUp(); r = t.run_day(N - 2, research_fn=RES, proposal_fn=PROP)
        c = r["screening"].attrs["canonical"]; self.assertEqual(len(c.index), 250); self.assertTrue(all(w.index.equals(c.index) for w in c.frames.values()))

class Parity(unittest.TestCase):
    def test_evaluator_and_daily_agree_on_size_fill_cash(self):
        t = _D(); t.setUp(); X = t.f["X.NS"]
        t.run_day(N - 2, research_fn=RES, proposal_fn=PROP); r2 = t.run_day(N - 1)
        con = sqlite3.connect(t.db); q_daily, fill_px = con.execute("SELECT quantity, fill_price FROM fills").fetchone(); cash_daily = r2["valuation"]["cash"]
        en, ex = make_signals(X, "sma_crossover", {"fast": 10, "slow": 100}); en.iloc[: N - 2] = False; ex[:] = False
        e = pd.DataFrame({"X.NS": en}); x = pd.DataFrame({"X.NS": ex})
        ev = evaluate(X[["Open"]].rename(columns={"Open": "X.NS"}), X[["Close"]].rename(columns={"Close": "X.NS"}), e, x, POL, 100000, allow_synthetic_policy=True)
        self.assertEqual(ev["open_positions"], {"X.NS": q_daily}); self.assertAlmostEqual(ev["final_cash_prepass"], cash_daily, 4); self.assertAlmostEqual(ev["final_cash_vbt"], cash_daily, 2)
if __name__ == "__main__": unittest.main()
