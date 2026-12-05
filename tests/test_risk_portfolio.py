import os, sys, tempfile, unittest, json
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from v1.policy import RiskPolicy
from v1.risk import Intent, State, authorize
from v1.portfolio import ShadowPortfolio

# SYNTHETIC fixture values for tests only. These are NOT user-approved activation values.
SYN = RiskPolicy(max_positions=2, max_per_stock_pct=40, max_total_exposure_pct=70, max_sector_pct=50, cash_reserve_pct=10,
                 max_drawdown_halt_pct=20, stale_price_max_sessions=1, fee_pct_per_side=0.05, slippage_pct_per_side=0.05, gap_buffer_pct=2.0,
                 authorized_strategy_versions=("sma_crossover@v1",), synthetic=True)
IDX = {"2026-01-01": 0, "2026-01-02": 1, "2026-01-05": 2}
def I(key="k1", sym="AAA", side="BUY", q=10, px=100.0, sv="sma_crossover@v1", d="2026-01-02", sec="S1"):
    return Intent(key, sym, side, q, px, sv, d, sec)
def S(cash=100000.0, pos=None, peak=100000.0, seen=(), idx=1):
    return State(cash, pos or {}, peak, set(seen), idx, IDX)
def A(i, s, p=SYN): return authorize(i, s, p, allow_synthetic_policy=True)

class Governor(unittest.TestCase):
    def test_unset_policy_rejects(self):
        d = authorize(I(), S(), RiskPolicy(), True); self.assertEqual(d.result, "REJECT"); self.assertIn("policy_inactive", d.reasons[0])
    def test_synthetic_policy_not_usable_without_flag(self):
        self.assertEqual(authorize(I(), S(), SYN).result, "REJECT")
    def test_accept_ok(self): self.assertEqual(A(I(), S()).result, "ACCEPT")
    def test_zero_share(self): self.assertEqual(A(I(q=0), S()).result, "REJECT")
    def test_fractional(self): self.assertEqual(A(I(q=1.5), S()).result, "REJECT")
    def test_bool_qty(self): self.assertEqual(A(I(q=True), S()).result, "REJECT")
    def test_duplicate(self): self.assertEqual(A(I(), S(seen=["k1"])).result, "REJECT")
    def test_cash_insufficient(self): self.assertEqual(A(I(q=100), S(cash=5000)).result, "REJECT")
    def test_cash_reserve(self): self.assertEqual(A(I(q=350), S(cash=36000)).result, "REJECT")
    def test_per_stock_cap(self): self.assertEqual(A(I(q=500), S()).result, "REJECT")  # 50k of 100k > 40%
    def test_total_exposure(self):
        pos = {"B": {"qty": 350, "sector": "S2", "last_price": 100.0, "mark_date": "2026-01-02"}}
        self.assertEqual(A(I(q=380), S(cash=65000, pos=pos)).result, "REJECT")
        self.assertIn("total exposure cap", A(I(q=380), S(cash=65000, pos=pos)).reasons)
    def test_sector_cap(self):
        pos = {"B": {"qty": 300, "sector": "S1", "last_price": 100.0, "mark_date": "2026-01-02"}}
        self.assertEqual(A(I(q=300, sec="S1"), S(cash=70000, pos=pos)).result, "REJECT")
    def test_max_positions(self):
        pos = {"B": {"qty": 1, "sector": "S2", "last_price": 100.0, "mark_date": "2026-01-02"}, "C": {"qty": 1, "sector": "S3", "last_price": 100.0, "mark_date": "2026-01-02"}}
        self.assertEqual(A(I(), S(cash=99800, pos=pos)).result, "REJECT")
    def test_drawdown_halt(self): self.assertEqual(A(I(), S(cash=70000, peak=100000)).result, "REJECT")
    def test_stale_price(self): self.assertEqual(A(I(d="2026-01-01"), S(idx=2)).result, "REJECT")
    def test_unknown_price_date(self): self.assertEqual(A(I(d="2025-12-31"), S()).result, "REJECT")
    def test_missing_price(self): self.assertEqual(A(I(px=float("nan")), S()).result, "REJECT")
    def test_unauthorized_strategy(self): self.assertEqual(A(I(sv="other@v9"), S()).result, "REJECT")
    def test_short_blocked(self): self.assertEqual(A(I(side="SELL"), S()).result, "REJECT")
    def test_sell_held_ok(self):
        pos = {"AAA": {"qty": 10, "sector": "S1", "last_price": 100.0, "mark_date": "2026-01-02"}}
        self.assertEqual(A(I(side="SELL", q=10), S(pos=pos)).result, "ACCEPT")

class Shadow(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.p = os.path.join(self.d, "s.db"); self.sp = ShadowPortfolio(self.p, 100000)
    def sub(self, i): return self.sp.submit("r1", i, SYN, IDX, 1, allow_synthetic_policy=True)
    def test_buy_fill_cash_and_pos(self):
        self.assertEqual(self.sub(I(q=100)).result, "ACCEPT")
        self.assertEqual(self.sp.fill("k1", "2026-01-05", 100.0, 0.05, 0.05), "FILLED")
        px = 100 * 1.0005; cost = px * 100 * 1.0005
        self.assertAlmostEqual(self.sp.cash(), 100000 - cost, 4); self.assertEqual(self.sp.positions()["AAA"]["qty"], 100)
        self.assertEqual(self.sp.con.execute("SELECT hypothetical FROM fills").fetchone()[0], 1)
    def test_duplicate_submit_and_fill_idempotent(self):
        self.sub(I(q=100)); self.sp.fill("k1", "2026-01-05", 100.0, 0.05, 0.05); c = self.sp.cash()
        self.assertEqual(self.sub(I(q=100)).result, "ACCEPT")  # same key returns stored decision
        self.assertEqual(self.sp.fill("k1", "2026-01-05", 100.0, 0.05, 0.05), "FILLED")
        self.assertEqual(self.sp.cash(), c); self.assertEqual(self.sp.con.execute("SELECT COUNT(*) FROM fills").fetchone()[0], 1)
        self.assertEqual(self.sp.con.execute("SELECT COUNT(*) FROM intents").fetchone()[0], 1)
    def test_restart_keeps_state(self):
        self.sub(I(q=100)); self.sp.fill("k1", "2026-01-05", 100.0, 0.05, 0.05)
        c, pos = self.sp.cash(), self.sp.positions(); self.sp.con.close()
        sp2 = ShadowPortfolio(self.p); self.assertEqual(sp2.cash(), c); self.assertEqual(sp2.positions(), pos)
        self.assertEqual(sp2.fill("k1", "2026-01-05", 100.0, 0.05, 0.05), "FILLED"); self.assertEqual(sp2.cash(), c)
        with self.assertRaises(ValueError): ShadowPortfolio(self.p, 5)
    def test_zero_share_logged_as_rejection(self):
        self.assertEqual(self.sub(I(q=0)).result, "REJECT")
        n = self.sp.con.execute("SELECT COUNT(*) FROM rejections WHERE intent_key='k1'").fetchone()[0]; self.assertGreaterEqual(n, 1)
        self.assertEqual(self.sp.con.execute("SELECT status FROM orders").fetchone()[0], "REJECTED"); self.assertEqual(self.sp.cash(), 100000)
    def test_cash_short_at_fill_rejects_without_cash_change(self):
        self.sub(I(q=350, px=100.0))  # accepted at decision price 100 (cash reserve ok? 35k of 100k)
        self.assertEqual(self.sp.fill("k1", "2026-01-05", 300.0, 0.05, 0.05), "REJECTED")
        self.assertEqual(self.sp.cash(), 100000); self.assertEqual(self.sp.positions(), {})
        self.assertGreaterEqual(self.sp.con.execute("SELECT COUNT(*) FROM rejections WHERE stage='fill'").fetchone()[0], 1)
    def test_missing_open_rejects(self):
        self.sub(I(q=10)); self.assertEqual(self.sp.fill("k1", "2026-01-05", float("nan"), .05, .05), "REJECTED"); self.assertEqual(self.sp.cash(), 100000)
    def test_sell_realizes_pnl(self):
        self.sub(I(key="b", q=100)); self.sp.fill("b", "2026-01-05", 100.0, 0.05, 0.05)
        self.sp.submit("r1", I(key="s", side="SELL", q=100), SYN, IDX, 1, allow_synthetic_policy=True)
        self.assertEqual(self.sp.fill("s", "2026-01-05", 110.0, 0.05, 0.05), "FILLED")
        self.assertGreater(self.sp.realized(), 0); self.assertEqual(self.sp.positions(), {})
    def test_inactive_policy_blocks_everything(self):
        d = self.sp.submit("r1", I(), RiskPolicy(), IDX, 1); self.assertEqual(d.result, "REJECT")
        self.assertEqual(self.sp.cash(), 100000)
    def test_valuation_and_stale_marking(self):
        self.sub(I(q=100)); self.sp.fill("k1", "2026-01-05", 100.0, 0.05, 0.05)
        v = self.sp.value("2026-01-05", {}); self.assertEqual(v["stale_symbols"], ["AAA"])
        v = self.sp.value("2026-01-05", {"AAA": 120.0}); self.assertAlmostEqual(v["positions_value"], 12000)
        self.assertEqual(self.sp.con.execute("SELECT COUNT(*) FROM valuations").fetchone()[0], 1)
    def test_run_frozen_inputs(self):
        self.sp.start_run("r1", "2026-01-02", "h1"); self.sp.start_run("r1", "2026-01-02", "h1")
        with self.assertRaises(ValueError): self.sp.start_run("r1", "2026-01-02", "h2")
    def test_hypothetical_constraint(self):
        import sqlite3
        self.sub(I())
        with self.assertRaises(sqlite3.IntegrityError): self.sp.con.execute("UPDATE orders SET hypothetical=0")
if __name__ == "__main__": unittest.main()
