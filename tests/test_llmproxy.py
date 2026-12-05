"""Provider proxy: durable pre-network reservation, concurrency, restart, crash, body bounds, zero-price check. Fake opener only: NO network, NO real key."""
import os, sys, json, tempfile, threading, unittest, io
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from v1.llmproxy import FreeModelProxy, ProxyRefused
M = "x/free-model:free"
class Resp(io.BytesIO):
    def __init__(self, d, status=200): super().__init__(json.dumps(d).encode()); self.status = status
    def __enter__(self): return self
    def __exit__(self, *a): return False
def opener_factory(calls, price="0", fail=False):
    def op(req, timeout=0):
        calls.append(req.full_url)
        if req.full_url.endswith("/models"): return Resp({"data": [{"id": M, "pricing": {"prompt": price, "completion": "0", "request": "0"}}]})
        if fail: raise RuntimeError("boom")
        return Resp({"choices": [{"message": {"content": "ok"}}], "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8}})
    return op
def mk(tmp, calls, maxreq=5, daily=10, price="0", fail=False, **kw):
    kf = os.path.join(tmp, "k"); open(kf, "w").write("TESTKEY")
    return FreeModelProxy(kf, M, maxreq, 100, daily, os.path.join(tmp, "l.db"), opener=opener_factory(calls, price, fail), **kw)
B = lambda **kw: {"body": {"model": M, "messages": [{"role": "user", "content": "hi"}], **kw}}
class Proxy(unittest.TestCase):
    def setUp(self): self.t = tempfile.mkdtemp(); self.calls = []
    def test_normal_call_and_forced_bounds(self):
        p = mk(self.t, self.calls); p.verify_free(); r = p.handle(B(max_completion_tokens=99999, stream=True, stream_options={"x": 1}))
        self.assertEqual(r["status"], 200); self.assertEqual(p.usage["total_tokens"], 8)
    def test_non_zero_price_refused(self):
        p = mk(self.t, self.calls, price="0.001")
        with self.assertRaises(ProxyRefused): p.verify_free()
        with self.assertRaises(ProxyRefused): p.handle(B())
        self.assertFalse([c for c in self.calls if "chat" in c])
    def test_model_and_fields_allowlist(self):
        p = mk(self.t, self.calls); p.verify_free()
        for bad in ({"model": "other:free"}, {"provider": {"order": ["x"]}}, {"models": ["a", "b"]}, {"route": "fallback"}, {"transforms": []}):
            with self.assertRaises(ProxyRefused): p.handle({"body": {"model": M, "messages": [{"role": "user", "content": "x"}], **bad} if "model" not in bad else {"body": {**bad, "messages": [{"role": "user", "content": "x"}]}}})
        self.assertFalse([c for c in self.calls if "chat" in c])
    def test_body_bounds_validated_before_counting(self):
        p = mk(self.t, self.calls, maxreq=2); p.verify_free()
        for bad in (dict(max_tokens=0), dict(max_tokens=-5), dict(max_tokens=float("nan")), dict(max_tokens=1.5), dict(max_tokens=True), dict(temperature=float("inf")), dict(tools="x"), dict(tools=[{"a": "b" * 70000}])):
            with self.assertRaises(ProxyRefused): p.handle(B(**bad))
        with self.assertRaises(ProxyRefused): p.handle({"body": {"model": M, "messages": [{"role": "user", "content": "x" * 200000}]}})
        self.assertEqual(p.n, 0); self.assertEqual(p._db().execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 0)
        p.handle(B()); p.handle(B())
        with self.assertRaises(ProxyRefused): p.handle(B())   # per-run cap 2
    def test_invalid_constructor_caps_rejected(self):
        for bad in (0, -1, float("nan"), True):
            with self.assertRaises(ProxyRefused): mk(self.t, self.calls, maxreq=bad)
    def test_daily_cap_survives_restart_and_counts_failed_and_crashed_attempts(self):
        p1 = mk(self.t, self.calls, maxreq=9, daily=3); p1.verify_free(); p1.handle(B())
        p1._reserve()   # simulated crash after reservation, before any settle: stays counted as in flight
        p2 = mk(self.t, self.calls, maxreq=9, daily=3, fail=True); p2.verify_free(); p2.handle(B())   # network failure is also counted
        p3 = mk(self.t, self.calls, maxreq=9, daily=3); p3.verify_free()
        with self.assertRaises(ProxyRefused): p3.handle(B())
        self.assertEqual(p3._db().execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 3)
    def test_concurrent_proxies_cannot_overshoot_daily_cap(self):
        ps = [mk(self.t, self.calls, maxreq=50, daily=7) for _ in range(4)]
        for p in ps: p.verify_free()
        ok, ref = [], []
        def work(p):
            for _ in range(6):
                try: p.handle(B()); ok.append(1)
                except ProxyRefused: ref.append(1)
        th = [threading.Thread(target=work, args=(p,)) for p in ps]; [x.start() for x in th]; [x.join() for x in th]
        self.assertEqual(len(ok), 7); self.assertEqual(len([c for c in self.calls if "chat" in c]), 7); self.assertEqual(len(ref), 24 - 7)
    def test_reservation_happens_before_network(self):
        order = []
        p = mk(self.t, self.calls, maxreq=3, daily=3); p.verify_free(); orig = p.opener
        def op(req, timeout=0):
            if "chat" in req.full_url: order.append(p._db().execute("SELECT COUNT(*) FROM attempts WHERE state='inflight'").fetchone()[0])
            return orig(req, timeout)
        p.opener = op; p.handle(B()); self.assertEqual(order, [1])   # the attempt was already durably recorded while the request was in flight
    def test_stale_price_window_rechecked(self):
        p = mk(self.t, self.calls, price_ttl_s=0); p.verify_free(); p.handle(B()); self.assertGreaterEqual(len([c for c in self.calls if c.endswith("/models")]), 2)
if __name__ == "__main__": unittest.main()
