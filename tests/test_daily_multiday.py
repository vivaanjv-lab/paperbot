"""Bounded existing-verification holes, through the REAL run_daily on temp fixture DBs (synthetic frames, fake research/proposal, no AI/network): multi-day exit, DQ INVALID/INCOMPLETE
at decision time, and future-price perturbation cannot change a decision. Expected outcomes are asserted explicitly, not only daily-vs-evaluator agreement."""
import os, sys, tempfile, sqlite3, unittest
import numpy as np, pandas as pd
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from v1.daily import run_daily
from v1.evaluator import evaluate
from v1.signals import make_signals
from tests.test_daily_universe import POL, RES, PROP, N
from tests.test_daily_vs_evaluator import world4
from tests.test_screening_strategy import frame
CFG = {"provider": "test", "model": "fake", "budget": 0}

def extend_crash(f, extra=25, pct=-0.05):
    idx = frame(n=N + extra).index; out = {}
    for s, df in f.items():
        c = list(df["Close"])
        for _ in range(extra): c.append(c[-1] * (1 + (pct if s.startswith("X") else 0.0005)))
        c = np.array(c); out[s] = pd.DataFrame({"Open": c * 0.999, "High": c * 1.002, "Low": c * 0.997, "Close": c, "Volume": 1e6, "Stock Splits": 0.0}, index=idx)
        out[s].iloc[:N, :4] = df[["Open", "High", "Low", "Close"]].values
    return out

def run(db, d, f, u, k, first=False):
    idx = f["X0.NS"].index; kw = dict(research_fn=RES, proposal_fn=PROP, research_config=CFG) if first else {}
    return run_daily(db, str(idx[k].date()), dict(f), u, POL, d, allow_synthetic_policy=True, **kw)

class MultiDayExit(unittest.TestCase):
    def test_exit_decided_then_filled_next_open_matches_evaluator(self):
        f, u = world4(); f = extend_crash(f); idx = f["X0.NS"].index; d = tempfile.mkdtemp(); db = os.path.join(d, "p.db")
        ex = make_signals(f["X0.NS"], "sma_crossover", {"fast": 10, "slow": 100})[1]; k = next(i for i in range(N, len(idx)) if bool(ex.iloc[i])); self.assertLess(k + 1, len(idx))
        run(db, d, f, u, N - 2, first=True)
        for i in range(N - 1, k + 2): r = run(db, d, f, u, i)
        con = sqlite3.connect(db)
        sells = {s: q for s, q in con.execute("SELECT symbol, quantity FROM fills WHERE side='SELL'")}; buys = {s: q for s, q in con.execute("SELECT symbol, quantity FROM fills WHERE side='BUY'")}
        # expected, stated independently of the evaluator: three BUYs (X0, X2, X3; X1 rejected by the governor), and each held stock is SOLD in full after its first exit signal
        self.assertEqual(set(buys), {"X0.NS", "X2.NS", "X3.NS"}); self.assertTrue(sells and set(sells) <= set(buys)); 
        for s, q in sells.items(): self.assertEqual(q, buys[s])
        sd = {s: sqlite3.connect(db).execute("SELECT fill_date FROM fills WHERE side='SELL' AND symbol=?", (s,)).fetchone()[0] for s in sells}
        for s in sells:   # sell filled strictly after its decision close (next session open): fill date = a session after the exit-signal day
            exs = make_signals(f[s], "sma_crossover", {"fast": 10, "slow": 100})[1]; first_exit = next(i for i in range(N, len(idx)) if bool(exs.iloc[i])); self.assertEqual(sd[s], str(idx[first_exit + 1].date()))
        # evaluator on the same frames, shortlist and policy, entries only on the decision day
        syms = ["X0.NS", "X2.NS", "X3.NS"]; o = pd.DataFrame({s: f[s]["Open"] for s in syms}).iloc[:k + 2]; c = pd.DataFrame({s: f[s]["Close"] for s in syms}).iloc[:k + 2]
        en = pd.DataFrame(False, index=o.index, columns=syms); ex2 = en.copy()
        for s in syms: a, b = make_signals(f[s], "sma_crossover", {"fast": 10, "slow": 100}); en.iloc[N - 2, en.columns.get_loc(s)] = bool(a.iloc[N - 2]); ex2[s] = b.iloc[:k + 2].values
        sec = {r["yahoo_symbol"]: r["sector"] for r in u}
        ev = evaluate(o, c, en, ex2, POL, 100000, sectors=sec, priority={s: i for i, s in enumerate(["X2.NS", "X3.NS", "X0.NS"])}, allow_synthetic_policy=True, first_signal_idx=N - 2, frames=f)
        daily_open = {s: q for s, q in sqlite3.connect(db).execute("SELECT symbol, qty FROM positions") if q}
        self.assertEqual(daily_open, {k_: int(v) for k_, v in ev["open_positions"].items()})
        cash = con.execute("SELECT SUM(amount) FROM cash_ledger").fetchone()[0]; self.assertAlmostEqual(cash, ev["final_cash_prepass"], 2)

class DQAtDecision(unittest.TestCase):
    def go(self, mutate):
        f, u = world4(); mutate(f); d = tempfile.mkdtemp(); db = os.path.join(d, "p.db")
        r1 = run(db, d, f, u, N - 2, first=True); r2 = run(db, d, f, u, N - 1); con = sqlite3.connect(db)
        return r1, r2, {s: q for s, q in con.execute("SELECT symbol, quantity FROM fills")}
    def test_invalid_symbol_never_traded(self):
        def m(f): f["X0.NS"] = f["X0.NS"].copy(); f["X0.NS"].iloc[N - 5:N - 1, f["X0.NS"].columns.get_loc("Volume")] = 0   # bad bars inside the decision window
        r1, r2, fills = self.go(m); st = r1["screening"].set_index("symbol")["dq_state"]
        self.assertEqual(st["X0.NS"], "INVALID"); self.assertNotIn("X0.NS", r1["shortlist"]); self.assertNotIn("X0.NS", fills); self.assertEqual(set(fills), {"X1.NS", "X2.NS", "X3.NS"})   # X1, rejected by the exposure cap when X0 competed, now fits
    def test_incomplete_symbol_never_traded(self):
        def m(f): f["X2.NS"] = f["X2.NS"].drop(index=f["X2.NS"].index[200])   # a missing official session
        r1, r2, fills = self.go(m); st = r1["screening"].set_index("symbol")["dq_state"]
        self.assertEqual(st["X2.NS"], "INCOMPLETE"); self.assertNotIn("X2.NS", r1["shortlist"]); self.assertNotIn("X2.NS", fills); self.assertTrue(fills)

class FutureCannotChangeDecision(unittest.TestCase):
    def snap(self, f, u):
        d = tempfile.mkdtemp(); db = os.path.join(d, "p.db"); r = run(db, d, f, u, N - 2, first=True); con = sqlite3.connect(db)
        return (r["shortlist"], r["decisions"], con.execute("SELECT intent_key, symbol, side, quantity, ref_price FROM intents ORDER BY intent_key").fetchall(),
                con.execute("SELECT symbol, dq_state FROM screening_results ORDER BY symbol").fetchall(), con.execute("SELECT order_id, status FROM orders ORDER BY order_id").fetchall())
    def test_perturbing_bars_after_decision_day_changes_nothing(self):
        f, u = world4(); base = self.snap(f, u); self.assertTrue(base[2])   # non-vacuous: orders exist
        g = {s: df.copy() for s, df in f.items()}
        for s in g:
            g[s].iloc[N - 1:, :4] = g[s].iloc[N - 1:, :4].values * 7.3; g[s].iloc[N - 1:, g[s].columns.get_loc("Volume")] = 0; g[s].iloc[N - 1:, g[s].columns.get_loc("Stock Splits")] = 5.0
        self.assertEqual(self.snap(g, u), base)
    def test_perturbing_a_bar_at_or_before_decision_day_does_change_it(self):   # control: the test can detect change
        f, u = world4(); base = self.snap(f, u); g = {s: df.copy() for s, df in f.items()}; g["X0.NS"].iloc[N - 2, 3] *= 0.5
        self.assertNotEqual(self.snap(g, u), base)
if __name__ == "__main__": unittest.main()
