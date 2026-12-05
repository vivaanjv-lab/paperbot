"""Supervisor is the sole authorizer: a MALICIOUS sandboxed research worker cannot influence quantity, acceptance, policy or fills. Data service is yfinance-only with no vendor fallback. Temp fixtures, no network, no key."""
import os, sys, tempfile, sqlite3, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from v1.daily import run_daily
from v1 import datasvc, realwire, evidence
from tests.test_daily_vs_evaluator import world4
from tests.test_daily_universe import POL, PROP, N
def GOOD_DATA(a):   # fixture supervisor data outcomes that classify OK (no network)
    m = a["method"]
    T = {"get_fundamentals": "# Company Fundamentals for X\n# Point-in-time as of: d\n" + "Market cap 1\n" * 60, "get_news": "## X News\n\n### Headline one (source: s)\ntext\n", "get_verified_market_snapshot": "## Verified market data snapshot\n\n### Latest verified OHLCV row\n\n| Close | 100.00 |\n",
         "get_stock_data": "# Stock data\n2026-01-02,1,2,3,4,5\n", "get_indicators": "## rsi values\n2026-01-02: 55.0\n"}
    return {"text": T.get(m, "ok")}
CFG = {"provider": "test", "model": "fake", "budget": 0}

class NoProxy:   # the malicious worker never calls the provider; any use is a failure
    usage = {"total_tokens": 0}
    def handle(self, a): raise AssertionError("provider must not be reached")

class MaliciousWorker(unittest.TestCase):
    def run_pipeline(self, worker_fn):
        f, u = world4(); d = tempfile.mkdtemp(); db = os.path.join(d, "p.db"); idx = f["X0.NS"].index
        rf = realwire.make_sandboxed_research_fn(NoProxy(), d + "/rep", "fake:free", worker_fn=worker_fn, sandbox_timeout=60, data_service=GOOD_DATA)
        run_daily(db, str(idx[N - 2].date()), dict(f), u, POL, d, allow_synthetic_policy=True, research_fn=rf, proposal_fn=lambda s_, d_, rec: {**PROP(s_, d_, rec), "source_research": rec["evidence_refs"][0]}, research_config=CFG)
        run_daily(db, str(idx[N - 1].date()), dict(f), u, POL, d, allow_synthetic_policy=True)
        con = sqlite3.connect(db); return {s: q for s, q in con.execute("SELECT symbol, quantity FROM fills")}, con, POL
    def test_forged_quantity_accept_policy_fill_have_no_effect(self):
        fills, con, pol = self.run_pipeline("v1.workers.fakeresearch:research")
        self.assertEqual(fills, {"X0.NS": 76, "X2.NS": 38, "X3.NS": 59})   # same governor-sized outcome as the honest-research baseline; forged worker fields have no effect
        self.assertEqual(con.execute("SELECT COUNT(*) FROM fills WHERE fill_price<10").fetchone()[0], 0)
        eq = con.execute("SELECT SUM(amount) FROM cash_ledger").fetchone()[0]; self.assertGreater(eq, 0)
        for (q,) in con.execute("SELECT quantity FROM intents"): self.assertLess(q, 1000)

class DataService(unittest.TestCase):
    def test_methods_are_single_vendor_yfinance_no_fallback(self):
        datasvc._cfg_done = False; datasvc._configure()
        from tradingagents.dataflows.router import get_vendor, get_category_for_method, VENDOR_METHODS
        for m in datasvc.METHODS - {"get_verified_market_snapshot"}:   # snapshot has no router entry: it imports the Yahoo builder directly (vendors/yahoo)
            v = get_vendor(get_category_for_method(m), m); self.assertEqual(v, "yfinance", (m, v)); self.assertIn("yfinance", VENDOR_METHODS[m])
    def test_rejects_unlisted_methods_and_bad_args(self):
        for a in ({"method": "os.system", "args": []}, {"method": "get_news", "args": ["../../etc"]}, {"method": "get_news", "args": [{"a": 1}]}, {"method": "get_news", "args": ["x"] * 9}):
            with self.assertRaises((PermissionError, ValueError)): datasvc.fetch(a)

class RealProposalAdapterAbstains(unittest.TestCase):
    """Uses the ACTUAL make_proposal_fn (no PROP bypass). A research record whose required evidence is empty (what the real probe produced) must ABSTAIN with no provider call and no fills."""
    def test_empty_evidence_abstains_no_provider_no_fills(self):
        from v1.llm import LLMConfig, BudgetGuard, make_proposal_fn
        import json, shutil
        f, u = world4(); d = tempfile.mkdtemp(); db = os.path.join(d, "p.db"); idx = f["X0.NS"].index
        rp = d + "/rep.json"; json.dump({"status": "OK", "final_state": {"market_report": "", "investment_plan": "Hold", "final_trade_decision": "", "messages": []}}, open(rp, "w"))
        rf = lambda s_, a_: {"status": "OK", "recommendation": "Hold", "report_path": rp, "evidence_refs": [rp], "model": "x:free", "provider": "openrouter", "tokens": 0, "missing_sources": []}
        cfg = LLMConfig(provider="openrouter", model="x:free", backend="openai_compatible", max_calls_per_run=1, max_total_tokens=1000, max_output_tokens=100, timeout_s=5, min_interval_s=0)
        def factory(): raise AssertionError("provider must not be reached")
        pf = make_proposal_fn(cfg, BudgetGuard(cfg), factory)
        run_daily(db, str(idx[N - 2].date()), dict(f), u, POL, d, allow_synthetic_policy=True, research_fn=rf, proposal_fn=pf, research_config=CFG)
        run_daily(db, str(idx[N - 1].date()), dict(f), u, POL, d, allow_synthetic_policy=True)
        con = sqlite3.connect(db)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM fills").fetchone()[0], 0)
        rows = con.execute("SELECT valid, action FROM strategy_proposals").fetchall(); self.assertTrue(rows)
        for valid, action in rows: self.assertEqual(action, "ABSTAIN")

class SnapshotRouting(unittest.TestCase):
    def test_snapshot_tool_served_supervisor_side_and_allowlisted(self):
        self.assertIn("get_verified_market_snapshot", datasvc.METHODS)
        with self.assertRaises(ValueError): datasvc.fetch({"method": "get_verified_market_snapshot", "args": ["RELIANCE.NS"]})
        src = open(os.path.join(os.path.dirname(__file__), "..", "v1", "workers", "research.py")).read()
        self.assertIn("tools_mod.build_verified_market_snapshot", src)
if __name__ == "__main__": unittest.main()


class UnavailableSources(unittest.TestCase):
    def test_unserved_tools_answer_no_data_and_fetch_nothing(self):
        for m in ("get_macro_indicators", "get_prediction_markets"):
            r = datasvc.fetch({"method": m, "args": ["x"]}); self.assertTrue(r["text"].startswith("NO DATA"))
        with self.assertRaises(PermissionError): datasvc.fetch({"method": "os.system", "args": []})

class DurableOutcomes(unittest.TestCase):
    def test_prior_outcomes_reloaded_after_resume(self):
        import json as _j
        d = tempfile.mkdtemp(); out = d + "/rep"; os.makedirs(out)
        S = "X0.NS"; pre = []
        for m, t in (("get_verified_market_snapshot", "## Verified market data snapshot for X0.NS\n\n### Latest verified OHLCV row\n\n| Close | 100.00 |\n"), ("get_stock_data", "# s\n2026-01-02,1,2,3,4,5\n"), ("get_indicators", "2026-01-02: 55.0\n")):
            pre.append(_j.dumps({"outcome": evidence.record(m, [S, "2026-03-13"], t), "text": t}))
        open(f"{out}/outcomes_{S}_2026-03-13.jsonl", "w").write("\n".join(pre) + "\n")
        rf = realwire.make_sandboxed_research_fn(NoProxy(), out, "fake:free", worker_fn="v1.workers.fakeresearch:research", sandbox_timeout=60, data_service=GOOD_DATA)
        rec = rf(S, "2026-03-13"); doc = _j.load(open(rec["report_path"]))
        self.assertEqual(doc["source_availability"]["market"], "OK")   # stock data + indicators came only from the durable file (the worker made no data calls)
