"""Bounded causal comparison: run_daily (temp fixture DB) vs evaluator on IDENTICAL saved decision-time inputs. Synthetic frames, fake research/proposal functions, no network, no AI."""
import os, sys, tempfile, sqlite3, unittest
import numpy as np, pandas as pd
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from v1.daily import run_daily
from v1.evaluator import evaluate
from v1.signals import make_signals
from tests.test_daily_universe import crafted, POL, RES, PROP, N
from tests.test_screening_strategy import frame

def world4(fill_open_mult=None, split=None):
    f = {}
    for i, sc in enumerate((1.0, 0.5, 2.0, 1.3)):
        x = crafted().copy()
        for col in ("Open", "High", "Low", "Close"): x[col] = x[col] * sc
        f[f"X{i}.NS"] = x
    f["N0.NS"] = frame(n=N, seed=50, drift=-0.0005, start="2025-01-01")
    for s, m in (fill_open_mult or {}).items(): f[s].iloc[-1, f[s].columns.get_loc("Open")] = f[s]["Close"].iloc[-2] * m   # gap at the fill-day open
    for s in (split or ()): f[s].iloc[-1, f[s].columns.get_loc("Stock Splits")] = 2.0
    uni = [{"yahoo_symbol": s, "sector": "SEC" + str(i % 2), "symbol": s[:-3]} for i, s in enumerate(f)]
    return f, uni

class DailyVsEvaluator(unittest.TestCase):
    def both(self, **kw):
        f, u = world4(**kw); d = tempfile.mkdtemp(); db = os.path.join(d, "p.db"); idx = f["X0.NS"].index
        cfg = {"provider": "test", "model": "fake", "budget": 0}
        r1 = run_daily(db, str(idx[N - 2].date()), dict(f), u, POL, d, allow_synthetic_policy=True, research_fn=RES, proposal_fn=PROP, research_config=cfg)
        r2 = run_daily(db, str(idx[N - 1].date()), dict(f), u, POL, d, allow_synthetic_policy=True)
        con = sqlite3.connect(db); fills = {s: q for s, q in con.execute("SELECT symbol, quantity FROM fills")}
        cash = con.execute("SELECT SUM(amount) FROM cash_ledger").fetchone()[0]
        decided = [x for x in r1["decisions"]]; sl = list(r1["shortlist"]); sectors = {r["yahoo_symbol"]: r["sector"] for r in u}
        syms = [s for s in sl if s in f]
        o = pd.DataFrame({s: f[s]["Open"] for s in syms}); c = pd.DataFrame({s: f[s]["Close"] for s in syms})
        en = pd.DataFrame(False, index=idx, columns=syms); ex = en.copy()
        for s in syms: en[s], ex[s] = make_signals(f[s], "sma_crossover", {"fast": 10, "slow": 100})
        ev = evaluate(o, c, en, ex, POL, 100000, sectors=sectors, priority={s: i for i, s in enumerate(sl)}, allow_synthetic_policy=True, first_signal_idx=N - 2, frames=f)
        return fills, cash, r1, r2, ev, decided
    def test_baseline(self):
        fills, cash, r1, r2, ev, dec = self.both(); print("\nBASE daily", fills, round(cash, 2), [(d[0][-8:], d[1]) for d in dec], "| eval", ev["open_positions"], round(ev["final_cash_prepass"], 2), [(a[-8:], b) for a, b, _ in ev["rejections"]])
        self.assertEqual(fills, {k: int(v) for k, v in ev["open_positions"].items()}); self.assertAlmostEqual(cash, ev["final_cash_prepass"], 2)
    def test_gap_up(self):
        fills, cash, r1, r2, ev, dec = self.both(fill_open_mult={"X0.NS": 1.15}); print("\nGAP daily", fills, round(cash, 2), r2["settled"], "| eval", ev["open_positions"], round(ev["final_cash_prepass"], 2), [(a[-8:], b) for a, b, _ in ev["rejections"]])
        self.assertEqual(fills, {k: int(v) for k, v in ev["open_positions"].items()}); self.assertAlmostEqual(cash, ev["final_cash_prepass"], 2)
    def test_split(self):
        fills, cash, r1, r2, ev, dec = self.both(split=("X2.NS",)); print("\nSPLIT daily", fills, round(cash, 2), r2["settled"], "| eval", ev["open_positions"], round(ev["final_cash_prepass"], 2))
        self.assertNotIn("X2.NS", fills)
        self.assertEqual(fills, {k: int(v) for k, v in ev["open_positions"].items()}); self.assertAlmostEqual(cash, ev["final_cash_prepass"], 2)
if __name__ == "__main__": unittest.main()
