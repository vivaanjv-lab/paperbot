import json, os, unittest, tempfile
from types import SimpleNamespace as NS
from v1 import evpack, packprop
from v1.strategy import validate_v1
FX = json.load(open(os.path.join(os.path.dirname(__file__), "fixtures", "icici_payloads_checkpoint_recovered.json")))
SRC = [{"method": p["tool_name"], "text": p["text"]} for p in FX]   # checkpoint-recovered: fetch time unknown
S = "ICICIBANK.NS"

class Pack(unittest.TestCase):
    def test_items_have_provenance_and_unknown_time_stays_unknown(self):
        pk = evpack.build(S, "2026-11-28", SRC); it = pk["items"]
        self.assertAlmostEqual(it["snap.close"]["value"], 1593.4); self.assertTrue(all(v["source_sha256"] and v["fetched_utc"] == "unknown" for v in it.values()))
        self.assertEqual(it["drv.sma50_minus_sma200"]["formula"], "ind.close_50_sma - ind.close_200_sma")
        self.assertAlmostEqual(it["drv.sma50_minus_sma200"]["value"], it["ind.close_50_sma"]["value"] - it["ind.close_200_sma"]["value"], 3)
        self.assertIn("fund.vintage", it); self.assertIn("get_macro_indicators", pk["missing"]); self.assertIn("social_sentiment", pk["missing"])
    def test_missing_market_is_explicit(self):
        self.assertIn("market", evpack.build(S, "d", [s for s in SRC if s["method"] != "get_verified_market_snapshot"])["missing"])
    def test_wrong_symbol_fundamentals_not_used(self):
        self.assertIn("fundamentals", evpack.build("HDFCBANK.NS", "d", SRC)["missing"])

class Assertions(unittest.TestCase):
    pk = evpack.build(S, "2026-11-28", SRC)
    P = {"fast": 50, "slow": 200}
    def good(self): return [{"field": "ind.close_50_sma", "op": ">", "other": "ind.close_200_sma"}, {"field": "snap.close", "op": ">", "value": 1500}]
    def test_true_assertions_pass_and_prose_is_generated(self):
        ok, why, facts = evpack.validate_assertions(self.pk, "sma_crossover", self.P, self.good()); self.assertTrue(ok, why); self.assertIn("ind.close_50_sma (1429.71) > ind.close_200_sma (1364.01)", facts[0])
    def test_bearish_claim_on_bullish_values_fails(self):
        self.assertFalse(evpack.validate_assertions(self.pk, "sma_crossover", self.P, [{"field": "ind.close_50_sma", "op": "<", "other": "ind.close_200_sma"}])[0])
    def test_sign_inversion_and_wrong_field_fail(self):
        self.assertFalse(evpack.validate_assertions(self.pk, "sma_crossover", self.P, [{"field": "drv.sma50_minus_sma200", "op": "<", "value": -65.7}] + self.good())[0])
        self.assertFalse(evpack.validate_assertions(self.pk, "sma_crossover", self.P, [{"field": "nope", "op": ">", "value": 1}])[0])
        self.assertFalse(evpack.validate_assertions(self.pk, "sma_crossover", self.P, [{"field": "fund.vintage", "op": ">", "value": 1}])[0])   # non-numeric item
    def test_params_must_match_grounded_periods(self):
        ok, why, _ = evpack.validate_assertions(self.pk, "sma_crossover", {"fast": 10, "slow": 250}, self.good()); self.assertFalse(ok); self.assertIn("grounded", " ".join(why))
    def test_template_coverage_required(self):
        self.assertFalse(evpack.validate_assertions(self.pk, "rsi_mean_reversion", {"rsi_window": 14, "trend_sma": 200}, self.good())[0])   # no ind.rsi assertion
        self.assertFalse(evpack.validate_assertions(self.pk, "rsi_mean_reversion", {"rsi_window": 14, "trend_sma": 200}, [{"field": "ind.rsi", "op": "<", "value": 70}, {"field": "snap.close", "op": ">", "other": "ind.close_200_sma"}])[0])   # RSI template needs saved-bar Wilder RSI14, never the vendor value
    def test_free_text_and_extra_keys_rejected(self):
        self.assertFalse(evpack.validate_assertions(self.pk, "sma_crossover", self.P, [{"field": "ind.close_50_sma", "op": ">", "value": 1, "claim": "CASA 45%"}] + self.good())[0])
    def test_stale_or_incomplete_market_is_missing(self):
        self.assertIn("market", evpack.build(S, "2026-12-30", SRC)["missing"])   # last row 11-27 is >7 days before as_of
        self.assertIn("market", evpack.build(S, "2026-11-20", SRC)["missing"])   # last row after as_of

def client(reply):
    create = lambda **kw: NS(choices=[NS(message=NS(content=json.dumps(reply)))], usage=NS(total_tokens=100))
    return lambda: NS(chat=NS(completions=NS(create=create)))
class G:
    def begin(self, n): return 1
    def end(self, *a): pass
CFG = NS(model="m", max_output_tokens=500, timeout_s=10)

class Proposal(unittest.TestCase):
    def rec(self, st="OK"):
        d = tempfile.mkdtemp(); p = d + f"/research_{S}_2026-11-28.json"; json.dump({"final_state": {"final_trade_decision": "Hold with options straddles, CASA 45%, target 1650"}}, open(p, "w"))
        with open(d + f"/outcomes_{S}_2026-11-28.jsonl", "w") as f:
            for s_ in SRC: f.write(json.dumps({"outcome": {"method": s_["method"], "symbol": S}, "text": s_["text"], "fetched_utc": "2026-11-28T18:00:00+00:00"}) + "\n")
        return {"status": st, "report_path": p, "recommendation": "Hold"}
    def run_(self, reply, st="OK"):
        seen = []; mk = lambda: NS(chat=NS(completions=NS(create=lambda **kw: (seen.append(kw["messages"][1]["content"]), NS(choices=[NS(message=NS(content=json.dumps(reply)))], usage=NS(total_tokens=100)))[1])))
        return packprop.make_pack_proposal_fn(CFG, G(), mk)(S, "2026-11-28", self.rec(st)), seen
    GOOD = {"template": "sma_crossover", "params": {"fast": 50, "slow": 200}, "rationale": "trend; CASA 45% too", "assertions": Assertions().good()}
    def test_good_proposal_validates_and_commentary_never_reaches_model(self):
        out, seen = self.run_(self.GOOD); ok, why, rec = validate_v1(out); self.assertTrue(ok, why)
        self.assertEqual(out["source_research"], f"daily-2026-11-28:{S}"); self.assertIn("Research rating Hold", out["rationale"]); self.assertIn("[pack ", out["rationale"]); self.assertIn("Verified facts:", out["rationale"]); self.assertIn("unverified, no authority", out["rationale"])
        self.assertNotIn("straddles", seen[0]); self.assertNotIn("CASA", seen[0])   # research free text is not in the prompt
    def test_claims_unsupported_research_status_only_label_used(self):
        out, seen = self.run_(self.GOOD, "CLAIMS_UNSUPPORTED"); self.assertEqual(out["template"], "sma_crossover")
    def test_false_assertion_bad_params_unknown_template_abstain(self):
        bad = dict(self.GOOD, assertions=[{"field": "ind.close_50_sma", "op": "<", "other": "ind.close_200_sma"}]); self.assertEqual(self.run_(bad)[0]["template"], "ABSTAIN")
        self.assertEqual(self.run_(dict(self.GOOD, params={"fast": 10, "slow": 250}))[0]["template"], "ABSTAIN")
        self.assertEqual(self.run_({"template": "straddle", "params": {}, "assertions": []})[0]["template"], "ABSTAIN")
    def test_non_ok_research_abstains_without_provider_call(self):
        def boom(): raise AssertionError("provider called")
        self.assertEqual(packprop.make_pack_proposal_fn(CFG, G(), boom)(S, "2026-11-28", self.rec("SOURCE_UNAVAILABLE"))["template"], "ABSTAIN")
