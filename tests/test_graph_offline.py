"""Runs the REAL installed TradingAgents graph offline against a fake transport that intercepts and counts every outbound attempt (httpx and httpx2, sync and async), with sockets blocked.
No network and no provider call. Proves the transport guard counts every LLM request the graph makes. Does NOT prove anything about a real provider's behaviour."""
import os, sys, json, socket, tempfile, unittest, dataclasses, collections
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import httpx, httpx2
from v1 import research
from v1.llm import LLMConfig, BudgetGuard, BudgetRefused, make_research_fn
CFG = LLMConfig(provider="p", model="m", backend="http://fake.local/v1", max_calls_per_run=10000, max_total_tokens=50_000_000, max_output_tokens=256, timeout_s=30, min_interval_s=0.0)
def body(status_usage=True):
    d = {"id": "x", "object": "chat.completion", "created": 1, "model": "m", "choices": [{"index": 0, "message": {"role": "assistant", "content": "HOLD. Fake analysis text. " * 20}, "finish_reason": "stop"}]}
    if status_usage: d["usage"] = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
    return d
class Offline:
    def __enter__(self):
        self.reqs = []; self.sock = []; self.saved = []
        def fake(mod):
            def f(request):
                self.reqs.append((str(request.url), len(request.content or b"")))
                return mod.Response(self.status, request=request, json=body(self.usage) if self.status == 200 else {"error": {"message": "boom"}})
            return f
        self.status, self.usage = 200, True
        for mod in (httpx, httpx2):
            h = fake(mod)
            async def ah(self_, request, h=h): return h(request)
            for cls, name, fn in ((mod.HTTPTransport, "handle_request", lambda s, r, h=h: h(r)), (mod.AsyncHTTPTransport, "handle_async_request", ah)):
                self.saved.append((cls, name, getattr(cls, name))); setattr(cls, name, fn)
        def deny(*a, **k): self.sock.append(str(a)[:80]); raise OSError("network blocked")
        for n in ("connect", "connect_ex"): self.saved.append((socket.socket, n, getattr(socket.socket, n))); setattr(socket.socket, n, deny)
        self.saved.append((socket, "getaddrinfo", socket.getaddrinfo)); socket.getaddrinfo = deny
        return self
    def __exit__(self, *a):
        for o, n, v in self.saved: setattr(o, n, v)
def run_research(cfg, offline, tmp):
    g = BudgetGuard(cfg); kf = tmp + "/key"; open(kf, "w").write("dummy")
    os.environ["HOME"] = tmp
    rec = make_research_fn(cfg, g, research.tradingagents_research, keyfile=kf, out_dir=tmp + "/out", memory_dir=tmp + "/mem")("RELIANCE.NS", "2026-11-27")
    return g, rec
class GraphCoverage(unittest.TestCase):
    def test_every_graph_llm_request_is_counted_by_the_transport_guard(self):
        tmp = tempfile.mkdtemp()
        with Offline() as o: g, rec = run_research(CFG, o, tmp)
        self.assertGreater(len(o.reqs), 8, "graph should make many multi-step requests")
        print("UNCAPPED_REQUESTS", len(o.reqs), file=sys.stderr)
        self.assertEqual(g.requests, len(o.reqs), "guard count must equal the transport-level attempts")
        self.assertTrue(all(u.startswith("http://fake.local/v1/") for u, _ in o.reqs)); self.assertEqual(rec["status"], "OK", rec["error"])
    def test_cap_bounds_actual_outbound_attempts_mid_graph(self):
        tmp = tempfile.mkdtemp(); c = dataclasses.replace(CFG, max_calls_per_run=5)
        with Offline() as o: g, rec = run_research(c, o, tmp)
        print('CAPPED', len(o.reqs), g.requests, rec['status'], file=sys.stderr); self.assertEqual(len(o.reqs), 5); self.assertEqual(g.requests, 5)
    def test_http_errors_and_sdk_retries_are_counted_too(self):
        tmp = tempfile.mkdtemp()
        class O2(Offline): pass
        o = O2().__enter__(); o.status = 500
        try: g, rec = run_research(CFG, o, tmp)
        finally: o.__exit__()
        self.assertEqual(g.requests, len(o.reqs)); self.assertGreater(len(o.reqs), 0)
    def test_token_budget_bounds_attempts_when_usage_absent(self):
        tmp = tempfile.mkdtemp(); c = dataclasses.replace(CFG, max_total_tokens=20000)
        with Offline() as o:
            o.usage = False; g, rec = run_research(c, o, tmp)
        self.assertLessEqual(g.tokens, 20000 + 100000); self.assertEqual(g.requests, len(o.reqs)); self.assertLess(len(o.reqs), 40)
    def test_graph_data_fetches_are_non_llm_and_blocked_here(self):
        tmp = tempfile.mkdtemp()
        with Offline() as o: run_research(CFG, o, tmp)
        self.assertGreater(len(o.sock), 0)   # the graph tries yfinance/Reddit/StockTwits fetches; they are NOT LLM calls, blocked by this test's socket guard
if __name__ == "__main__": unittest.main()
