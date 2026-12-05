import unittest, os
from v1.llm import LLMConfig, BudgetGuard, BudgetRefused
from v1.llmproxy import FreeModelProxy
class T(unittest.TestCase):
    CFG = dict(provider="p", model="m", backend="b", max_output_tokens=4096, timeout_s=10, min_interval_s=0)
    def test_unlimited_calls_and_tokens_never_refuse(self):
        c = LLMConfig(max_calls_per_run="unlimited", max_total_tokens="unlimited", **self.CFG); self.assertEqual(c.problems(), [])
        g = BudgetGuard(c, sleeper=lambda s: None)
        for _ in range(500): g.end(g.begin(10**6), 5)
        self.assertEqual(g.requests, 500)   # still counted for accounting, never refused
    def test_explicit_numeric_caps_still_enforced_when_a_user_sets_them(self):
        g = BudgetGuard(LLMConfig(max_calls_per_run=2, max_total_tokens="unlimited", **self.CFG), sleeper=lambda s: None); g.begin(1); g.begin(1)
        with self.assertRaises(BudgetRefused): g.begin(1)
    def test_output_limit_is_a_provider_limit_not_unlimited(self):
        c = LLMConfig(max_calls_per_run="unlimited", max_total_tokens="unlimited", **{**self.CFG, "max_output_tokens": "unlimited"}); self.assertTrue(c.problems())
    def test_proxy_accepts_unlimited(self):
        import tempfile; d = tempfile.mkdtemp(); k = d + "/k"; open(k, "w").write("x")
        p = FreeModelProxy(k, "nvidia/m", "unlimited", 4096, "unlimited", d + "/l.db", mode="nvidia", max_prompt_chars=None)
        self.assertIsNone(p.max_req); self.assertIsNone(p.daily_cap)
if __name__ == "__main__": unittest.main()
