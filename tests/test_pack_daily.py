"""Integration: real run_daily wiring (screening -> sandboxed research via realwire -> evidence-pack proposal -> validator -> governor) with fake provider and synthetic supervisor data. Legit proposal, rejected claims, ABSTAIN."""
import os, sys, tempfile, sqlite3, json, re, unittest
from types import SimpleNamespace as NS
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from v1.daily import run_daily
from v1 import realwire, packprop, stance
from v1.indicators import sma
from tests.test_stance import snap_text
from tests.test_daily_vs_evaluator import world4
from tests.test_daily_universe import POL, N
class NoProxy:
    usage = {"total_tokens": 0}
    def handle(self, a): raise AssertionError("provider must not be reached by research in this test")
class G:
    def begin(self, n): return 1
    def end(self, *a): pass
GOODA = [{"field": "ind.close_50_sma", "op": ">", "other": "ind.close_200_sma"}]
FR = {}
def data(a):
    m, args = a["method"], a["args"]; s, d = args[0], args[1]
    if m == "get_verified_market_snapshot":
        c = FR["f"][s]["Close"]; return {"text": snap_text(c[c.index <= d], sym=s, d=str(c[c.index <= d].index[-1].date()))}
    if False:
        return {"text": f"## Verified market data snapshot for {s}\n\n- Requested analysis date: {d}\n- Latest trading row used: {d}\n\n### Latest verified OHLCV row\n\n| Field | Value |\n|---|---:|\n| Open | 100.00 |\n| High | 103.00 |\n| Low | 99.00 |\n| Close | 101.00 |\n| Volume | 100000 |\n\n### Verified technical indicators (latest row)\n\n| Indicator | Value |\n|---|---:|\n| close_50_sma | 95.50 |\n| close_200_sma | 90.25 |\n| rsi | 55.10 |\n"}
    return {"text": "NO DATA: not available"}   # fundamentals/news explicitly unavailable: recorded as missing, must NOT block (brief)
class PackDaily(unittest.TestCase):
    def test_daily_wiring_legit_rejected_and_abstain(self):
        f, u = world4(); d = tempfile.mkdtemp(); db = d + "/p.db"; idx = f["X0.NS"].index
        rf = realwire.make_sandboxed_research_fn(NoProxy(), d + "/rep", "fake:free", worker_fn="v1.workers.fakeresearch:research", sandbox_timeout=60, data_service=data)
        FR["f"] = f; Q = "Detailed report content. Detailed report content."
        up = lambda sym: float(sma(f[sym]["Close"], 50).iloc[N - 2]) > float(sma(f[sym]["Close"], 200).iloc[N - 2])
        ref = [{"section": "final_trade_decision", "quote": Q}]
        replies = {s_: {"stance": "bullish_trend", "refs": ref, "assertions": [{"field": "bar.sma_50", "op": ">" if up(s_) else "<", "other": "bar.sma_200"}]} for s_ in ("X0.NS", "X2.NS", "X3.NS")}
        replies["X2.NS"]["refs"] = [{"section": "final_trade_decision", "quote": "This sentence is not in the original report at all."}]
        replies["X3.NS"] = {"stance": "bearish"}
        def mk():
            def create(**kw):
                sym = re.search(r"research_id: daily-[\d-]+:(\S+)", kw["messages"][1]["content"]).group(1)
                return NS(choices=[NS(message=NS(content=json.dumps(replies.get(sym, {"template": "ABSTAIN", "rationale": "none"}))))], usage=NS(total_tokens=50))
            return NS(chat=NS(completions=NS(create=create)))
        pf = stance.make_stance_proposal_fn(NS(model="m", max_output_tokens=500, timeout_s=10), G(), mk, bars_fn=lambda s_, d_: f[s_]["Close"][f[s_]["Close"].index <= d_])
        POLV = POL
        run_daily(db, str(idx[N - 2].date()), dict(f), u, POL, d, allow_synthetic_policy=True, research_fn=rf, proposal_fn=pf, research_config={"provider": "t", "model": "fake"})
        con = sqlite3.connect(db); rows = {r[0]: r[1:] for r in con.execute("SELECT symbol, valid, action, strategy_version, params, reasons, raw FROM strategy_proposals")}
        rs = {r[0]: r[1] for r in con.execute("SELECT symbol, status FROM research_runs")}
        self.assertTrue(rows, rs)
        for sym, (valid, action, ver, params, reasons, raw) in rows.items():
            if sym == "X0.NS": self.assertEqual((valid, action, ver), (1, "PROPOSE", "sma_crossover@v1"), (reasons, raw))
            else: self.assertEqual(action, "ABSTAIN", (sym, rows[sym]))
        self.assertIn("X0.NS", rows, rs)   # legitimate proposal reached the validator and the record
        self.assertEqual(con.execute("SELECT COUNT(*) FROM fills").fetchone()[0], 0)   # no fills on the research day itself

    def test_daily_claims_unsupported_still_reaches_bridge(self):
        f, u = world4(); d = tempfile.mkdtemp(); db = d + "/p.db"; idx = f["X0.NS"].index
        _rf0 = realwire.make_sandboxed_research_fn(NoProxy(), d + "/rep", "fake:free", worker_fn="v1.workers.fakeresearch:research", sandbox_timeout=60, data_service=data)
        rf = lambda s_, d_: {**_rf0(s_, d_), "status": "CLAIMS_UNSUPPORTED"}   # daily must not drop unsupported-number research before the bridge
        FR["f"] = f; Q = "Detailed report content. Detailed report content."
        up = lambda sym: float(sma(f[sym]["Close"], 50).iloc[N - 2]) > float(sma(f[sym]["Close"], 200).iloc[N - 2])
        ref = [{"section": "final_trade_decision", "quote": Q}]
        replies = {s_: {"stance": "bullish_trend", "refs": ref, "assertions": [{"field": "bar.sma_50", "op": ">" if up(s_) else "<", "other": "bar.sma_200"}]} for s_ in ("X0.NS", "X2.NS", "X3.NS")}
        replies["X2.NS"]["refs"] = [{"section": "final_trade_decision", "quote": "This sentence is not in the original report at all."}]
        replies["X3.NS"] = {"stance": "bearish"}
        def mk():
            def create(**kw):
                sym = re.search(r"research_id: daily-[\d-]+:(\S+)", kw["messages"][1]["content"]).group(1)
                return NS(choices=[NS(message=NS(content=json.dumps(replies.get(sym, {"template": "ABSTAIN", "rationale": "none"}))))], usage=NS(total_tokens=50))
            return NS(chat=NS(completions=NS(create=create)))
        pf = stance.make_stance_proposal_fn(NS(model="m", max_output_tokens=500, timeout_s=10), G(), mk, bars_fn=lambda s_, d_: f[s_]["Close"][f[s_]["Close"].index <= d_])
        POLV = POL
        run_daily(db, str(idx[N - 2].date()), dict(f), u, POL, d, allow_synthetic_policy=True, research_fn=rf, proposal_fn=pf, research_config={"provider": "t", "model": "fake"})
        con = sqlite3.connect(db); rows = {r[0]: r[1:] for r in con.execute("SELECT symbol, valid, action, strategy_version, params, reasons, raw FROM strategy_proposals")}
        rs = {r[0]: r[1] for r in con.execute("SELECT symbol, status FROM research_runs")}
        self.assertTrue(rows, rs)
        for sym, (valid, action, ver, params, reasons, raw) in rows.items():
            if sym == "X0.NS": self.assertEqual((valid, action, ver), (1, "PROPOSE", "sma_crossover@v1"), (reasons, raw))
            else: self.assertEqual(action, "ABSTAIN", (sym, rows[sym]))
        self.assertIn("X0.NS", rows, rs)   # legitimate proposal reached the validator and the record
        self.assertEqual(con.execute("SELECT COUNT(*) FROM fills").fetchone()[0], 0)   # no fills on the research day itself
