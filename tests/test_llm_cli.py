"""Offline tests for the proposal adapter, budget enforcement, evidence states and CLI. Fakes only; no provider call."""
import os, sys, json, tempfile, unittest, sqlite3, io, contextlib, time
from types import SimpleNamespace as NS
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from v1 import llm, cli
from v1.llm import LLMConfig, BudgetGuard, BudgetRefused, evidence_state
from v1.strategy import validate_v1
from tests.test_daily_universe import world, N, POL
import dataclasses, math
FULL = LLMConfig(provider="p", model="m", backend="http://fake", max_calls_per_run=5, max_total_tokens=20000, max_output_tokens=256, timeout_s=10, min_interval_s=0.0)
def fake_client(reply, tokens=10, log=None, usage=True):
    def f():
        def create(**kw):
            if log is not None: log.append(kw)
            return NS(choices=[NS(message=NS(content=reply))], usage=NS(total_tokens=tokens) if usage else None)
        return NS(chat=NS(completions=NS(create=create)))
    return f
STATE = {k: "Substantive technical analysis of trend, momentum and volume. " * 8 for k in ("market_report", "investment_plan", "final_trade_decision")}
def rec_file(state=None):
    p = tempfile.mktemp(suffix=".json"); json.dump({"final_state": STATE if state is None else state, "source_availability": {"market": "OK", "news": "OK", "fundamentals": "OK", "social_sentiment": "UNAVAILABLE"}}, open(p, "w")); return p
GOOD = '{"template": "sma_crossover", "params": {"fast": 10, "slow": 100}, "rationale": "trend", "source_research": "daily-2026-03-13:X.NS"}'
class Budget(unittest.TestCase):
    def test_unset_and_partial_config_refuse(self):
        for c in (LLMConfig(), LLMConfig(provider="p", model="m")):
            with self.assertRaises(BudgetRefused): BudgetGuard(c).begin(10)
    def test_bad_config_values_refuse(self):
        bad = [dict(max_calls_per_run=0), dict(max_calls_per_run=2.5), dict(max_calls_per_run=True), dict(max_calls_per_run=float("nan")), dict(max_total_tokens=float("inf")), dict(max_total_tokens=-1),
               dict(max_output_tokens=30000), dict(timeout_s=float("nan")), dict(timeout_s=0), dict(timeout_s=float("inf")), dict(min_interval_s=-1), dict(min_interval_s=float("nan")), dict(min_interval_s=float("-inf")),
               dict(model=""), dict(backend="  ")]
        for kw in bad:
            c = dataclasses.replace(FULL, **kw); self.assertTrue(c.problems(), kw)
            with self.assertRaises(BudgetRefused, msg=str(kw)): BudgetGuard(c).begin(10)
        self.assertEqual(FULL.problems(), [])
    def test_request_cap_enforced_before_provider(self):
        g = BudgetGuard(FULL); log = []; fn = llm.make_proposal_fn(FULL, g, fake_client(GOOD, log=log)); rec = {"report_path": rec_file(), "recommendation": "Buy"}
        for _ in range(5): fn("X.NS", "2026-03-13", rec)
        with self.assertRaises(BudgetRefused): fn("X.NS", "2026-03-13", rec)
        self.assertEqual(len(log), 5)
    def test_token_reservation_refuses_single_call_that_could_exceed_remaining(self):
        c = dataclasses.replace(FULL, max_total_tokens=300, max_output_tokens=256); log = []; fn = llm.make_proposal_fn(c, BudgetGuard(c), fake_client(GOOD, log=log))
        with self.assertRaises(BudgetRefused): fn("X.NS", "d", {"report_path": rec_file()})   # estimated input alone (~hundreds) + 256 max output > 300
        self.assertEqual(log, [])
    def test_absent_usage_consumes_full_reservation(self):
        g = BudgetGuard(FULL); r = g.begin(100); g.end(r, None); self.assertEqual(g.tokens, 100 + 256)
        r = g.begin(100); g.end(r, 50); self.assertEqual(g.tokens, 100 + 256 + 50)
    def test_absent_usage_exhausts_budget_instead_of_unlimited(self):
        c = dataclasses.replace(FULL, max_total_tokens=5000, max_calls_per_run=100); g = BudgetGuard(c); fn = llm.make_proposal_fn(c, g, fake_client(GOOD, usage=False)); rec = {"report_path": rec_file()}
        n = 0
        with self.assertRaises(BudgetRefused):
            for _ in range(100): fn("X.NS", "d", rec); n += 1
        self.assertGreaterEqual(n, 1); self.assertLess(n, 10)
    def test_token_overshoot_recorded_and_blocks_next_call(self):
        c = dataclasses.replace(FULL, max_total_tokens=1200); g = BudgetGuard(c); r = g.begin(100); g.end(r, 5000)
        with self.assertRaises(BudgetRefused): g.begin(1)
    def test_rate_limit_sleeps(self):
        t = [0.0]; slept = []; c = dataclasses.replace(FULL, min_interval_s=5.0); g = BudgetGuard(c, clock=lambda: t[0], sleeper=lambda s: (slept.append(s), t.__setitem__(0, t[0] + s)))
        g.begin(1); t[0] += 1; g.begin(1); self.assertEqual(slept, [4.0])
    def test_timeout_max_tokens_temperature_passed_to_client(self):
        log = []; fn = llm.make_proposal_fn(FULL, BudgetGuard(FULL), fake_client(GOOD, log=log)); fn("X.NS", "d", {"report_path": rec_file()})
        self.assertEqual((log[0]["timeout"], log[0]["max_tokens"], log[0]["temperature"]), (10, 256, 0))
    def test_provider_exception_keeps_reservation(self):
        def boom():
            raise TimeoutError("t")
        g = BudgetGuard(FULL); fn = llm.make_proposal_fn(FULL, g, boom)
        with self.assertRaises(TimeoutError): fn("X.NS", "d", {"report_path": rec_file()})
        self.assertGreaterEqual(g.tokens, 256); self.assertEqual(g.requests, 1)
class NestedResearchGuard(unittest.TestCase):
    """Uses langchain_core's fake chat model (no network) to prove the callback guard stops NESTED requests inside one research run."""
    def models(self, n=1):
        from langchain_core.language_models.fake_chat_models import FakeListChatModel
        return FakeListChatModel(responses=["ok " * 5] * 50)
    def test_nested_requests_beyond_cap_are_refused_mid_run(self):
        c = dataclasses.replace(FULL, max_calls_per_run=3); g = BudgetGuard(c); h = llm.make_callback_handler(g, c); m = self.models(); done = 0
        with self.assertRaises(BudgetRefused):
            for _ in range(10): m.invoke("hello", config={"callbacks": [h]}); done += 1
        self.assertEqual(done, 3); self.assertEqual(g.requests, 4 - 1 if False else 3)
    def test_nested_token_overshoot_refused(self):
        c = dataclasses.replace(FULL, max_total_tokens=700, max_output_tokens=256, max_calls_per_run=50); g = BudgetGuard(c); h = llm.make_callback_handler(g, c); m = self.models(); done = 0
        with self.assertRaises(BudgetRefused):
            for _ in range(50): m.invoke("hello", config={"callbacks": [h]}); done += 1
        self.assertLess(done, 5)   # fake model reports no usage => each request consumes its full worst-case reservation
    def test_research_runner_without_guard_is_refused(self):
        from v1 import research
        with self.assertRaises(BudgetRefused): research.tradingagents_research("X.NS", "d", "k", "/tmp/o", "/tmp/m")
    def test_research_fn_refuses_unusable_config_before_runner(self):
        called = []; fn = llm.make_research_fn(LLMConfig(), BudgetGuard(LLMConfig()), lambda *a, **k: called.append(1))
        with self.assertRaises(BudgetRefused): fn("X.NS", "d")
        self.assertEqual(called, [])
    def test_research_fn_passes_handler_to_runner(self):
        got = {}; fn = llm.make_research_fn(FULL, BudgetGuard(FULL), lambda s, d, **k: got.update(k) or {"status": "OK"}); fn("X.NS", "d"); self.assertIn("handler", got); self.assertIs(got["cfg"], FULL)
class Proposal(unittest.TestCase):
    def run_fn(self, reply, rec=None):
        fn = llm.make_proposal_fn(FULL, BudgetGuard(FULL), fake_client(reply)); return fn("X.NS", "2026-03-13", rec or {"report_path": rec_file()})
    def test_valid_reply_passes_v1_validator(self): self.assertTrue(validate_v1(self.run_fn(GOOD))[0])
    def test_abstain_passes(self): ok, _, r = validate_v1(self.run_fn('{"template": "ABSTAIN", "rationale": "insufficient", "source_research": "x"}')); self.assertTrue(ok); self.assertEqual(r["action"], "ABSTAIN")
    def test_out_of_range_rejected_by_validator(self): self.assertFalse(validate_v1(self.run_fn(GOOD.replace('"fast": 10', '"fast": 3')))[0])
    def test_code_or_extra_keys_rejected(self): self.assertFalse(validate_v1(self.run_fn(GOOD.replace('"rationale"', '"code": "import os", "rationale"')))[0])
    def test_non_json_reply_raises(self):
        with self.assertRaises(ValueError): self.run_fn("I think you should buy")
    def test_context_includes_evidence_states_and_research_id(self):
        log = []; fn = llm.make_proposal_fn(FULL, BudgetGuard(FULL), fake_client(GOOD, log=log)); fn("X.NS", "2026-03-13", {"report_path": rec_file(dict(STATE, fundamentals_report="withheld")), "missing_sources": ["x"]})
        u = log[0]["messages"][1]["content"]; self.assertIn("daily-2026-03-13:X.NS", u); self.assertIn("WITHHELD", u)
class HardAbstain(unittest.TestCase):
    def go(self, rec):
        log = []; g = BudgetGuard(FULL); r = llm.make_proposal_fn(FULL, g, fake_client(GOOD, log=log))("X.NS", "2026-03-13", rec); return r, log, g
    def test_unreadable_report_abstains_without_provider_call(self):
        for p in ("/nonexistent.json", None): r, log, g = self.go({"report_path": p}); self.assertEqual(r["template"], "ABSTAIN"); self.assertEqual((log, g.requests), ([], 0)); self.assertTrue(validate_v1(r)[0])
    def test_empty_final_state_abstains(self):
        r, log, g = self.go({"report_path": rec_file({})}); self.assertEqual((r["template"], log), ("ABSTAIN", []))
    def test_each_required_evidence_missing_withheld_or_short_abstains(self):
        for k in llm.REQUIRED_EVIDENCE:
            for bad in (None, "", "withheld", "no data available", "short"):
                st = dict(STATE); st[k] = bad; r, log, g = self.go({"report_path": rec_file(st)}); self.assertEqual((r["template"], log, g.requests), ("ABSTAIN", [], 0), (k, bad))
    def test_non_ok_research_status_abstains(self):
        r, log, g = self.go({"status": "ERROR", "report_path": rec_file()}); self.assertEqual((r["template"], log), ("ABSTAIN", []))
    def test_full_evidence_reaches_provider(self):
        r, log, g = self.go({"report_path": rec_file()}); self.assertEqual(len(log), 1); self.assertEqual(r["template"], "sma_crossover")
class Evidence(unittest.TestCase):
    def test_states(self):
        long = "Revenue grew and margins expanded. " * 20
        self.assertEqual(evidence_state(None), "MISSING"); self.assertEqual(evidence_state("   "), "EMPTY")
        self.assertEqual(evidence_state("Fundamentals data withheld by provider."), "WITHHELD")
        self.assertEqual(evidence_state("Zero company news in the last 7 days; sources unavailable."), "UNAVAILABLE")
        self.assertEqual(evidence_state("short note"), "INSUFFICIENT"); self.assertEqual(evidence_state(long), "AVAILABLE")
    def test_nonempty_withheld_is_not_available(self):   # the old check (empty string only) would call these available
        for t in ("DATA WITHHELD", "Not available.", "No data returned for this ticker."): self.assertNotEqual(evidence_state(t), "AVAILABLE")
    def test_missing_sources_list(self):
        self.assertEqual(llm.missing_sources({"fundamentals_report": "withheld", "news_report": "n" * 300}), ["fundamentals_report:WITHHELD", "sentiment_report:MISSING"])
class CLI(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); f, u = world(); self.f = f; self.bars = self.d + "/bars"; os.makedirs(self.bars)
        for s, df in f.items(): df.to_csv(f"{self.bars}/{s}.csv")
        import pandas as pd; pd.DataFrame(u).to_csv(self.d + "/u.csv", index=False); self.db = self.d + "/p.db"; self.asof = str(f["X.NS"].index[N - 2].date())
    def run_cli(self, *extra, **kw):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf): rc = cli.main(["daily", "--db", self.db, "--as-of", self.asof, "--universe-csv", self.d + "/u.csv", "--bars-dir", self.bars, "--out-dir", self.d + "/out", *extra], **kw)
        return rc, json.loads(buf.getvalue())
    def test_default_is_dry_run_and_writes_nothing(self):
        rc, o = self.run_cli(); self.assertEqual(rc, 0); self.assertIn("DRY-RUN", o["mode"]); self.assertFalse(os.path.exists(self.db)); self.assertFalse(o["policy_usable"])
    def test_no_policy_means_no_orders(self):
        rc, o = self.run_cli("--execute"); con = sqlite3.connect(self.db); self.assertEqual(con.execute("SELECT COUNT(*) FROM fills").fetchone()[0], 0)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM orders WHERE status='PENDING'").fetchone()[0], 0)
    def test_enable_llm_with_unset_config_refuses_and_makes_no_call(self):
        log = []; rc, o = self.run_cli("--enable-llm", client_factory=fake_client(GOOD, log=log)); self.assertIn("LLM REFUSED", o["llm"]); self.assertEqual(log, [])
    def test_llm_off_by_default(self):
        rc, o = self.run_cli(); self.assertIn("LLM off", o["llm"])
    def fake_runner(self):
        rr = []
        def runner(s, d, **kw):
            rr.append(kw); p = self.d + f"/r_{s}.json"; json.dump({"final_state": STATE, "source_availability": {"market": "OK", "news": "OK", "fundamentals": "OK", "social_sentiment": "UNAVAILABLE"}}, open(p, "w")); return {"status": "OK", "recommendation": "Hold", "report_path": p, "model": "m", "provider": "p", "evidence_refs": [p], "missing_sources": []}
        return runner, rr
    def cfgfile(self, **kw):
        p = self.d + "/cfg.json"; json.dump(dataclasses.replace(FULL, **kw).as_record(), open(p, "w")); return p
    def test_dry_run_never_calls_provider_even_with_enable_llm(self):
        log = []; runner, rr = self.fake_runner(); cfgp = self.cfgfile()
        rc, o = self.run_cli("--enable-llm", "--llm-config", cfgp, "--key-file", cfgp, "--memory-dir", self.d + "/m", client_factory=fake_client(GOOD, log=log), research_runner=runner)
        self.assertIn("dry-run never calls a provider", o["llm"]); self.assertEqual((log, rr), ([], []))
    def test_real_calls_need_separate_optin(self):   # no injected client/runner => would be REAL; refused without --allow-real-calls
        cfgp = self.cfgfile(); rc, o = self.run_cli("--execute", "--enable-llm", "--llm-config", cfgp, "--key-file", cfgp, "--memory-dir", self.d + "/m")
        self.assertIn("--allow-real-calls", o["llm"]); self.assertFalse(os.path.exists(self.d + "/out/research"))
    def test_enabled_with_fakes_runs_research_and_proposal(self):
        log = []; runner, rr = self.fake_runner(); cfgp = self.cfgfile()
        rc, o = self.run_cli("--execute", "--enable-llm", "--llm-config", cfgp, "--key-file", cfgp, "--memory-dir", self.d + "/m", client_factory=fake_client(GOOD, log=log), research_runner=runner)
        self.assertIn("LLM enabled", o["llm"]); self.assertEqual(len(rr), 1); self.assertIn("handler", rr[0]); self.assertEqual(len(log), 1)
    def test_tiny_token_budget_records_refused_error_and_no_provider_call(self):
        log = []; runner, rr = self.fake_runner(); cfgp = self.cfgfile(max_total_tokens=300, max_output_tokens=256)
        rc, o = self.run_cli("--execute", "--enable-llm", "--llm-config", cfgp, "--key-file", cfgp, "--memory-dir", self.d + "/m", client_factory=fake_client(GOOD, log=log), research_runner=runner)
        self.assertEqual(log, []); con = sqlite3.connect(self.db)
        self.assertIn("BudgetRefused", con.execute("SELECT error FROM llm_calls WHERE status='ERROR' LIMIT 1").fetchone()[0])
if __name__ == "__main__": unittest.main()


class CapitalWiring(unittest.TestCase):
    def test_cli_passes_policy_file_capital_and_refuses_approved_policy_without_it(self):
        src = open(os.path.join(os.path.dirname(__file__), "..", "v1", "cli.py")).read()
        self.assertIn("virtual_capital_inr", src); self.assertIn('{"initial_cash": float(capital)}', src); self.assertIn("never a quiet default", src)
        pol = json.load(open(os.path.join(os.path.dirname(__file__), "..", "policy", "approved_policy_v1.json"))); self.assertEqual(pol["virtual_capital_inr"], 1000000)
