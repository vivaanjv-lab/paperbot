"""429/503 throttle compliance: bounded retry, Retry-After honoured, cooldown with no requests, 429 preserved. Fake opener, no network, no key."""
import os, sys, json, tempfile, unittest, io, urllib.error, time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from tests.test_llmproxy import M, Resp, B
from v1.llmproxy import FreeModelProxy
def build(seq, **kw):
    t = tempfile.mkdtemp(); kf = os.path.join(t, "k"); open(kf, "w").write("TESTKEY"); calls = []; it = iter(seq)
    def op(req, timeout=0):
        if req.full_url.endswith("/models"): return Resp({"data": [{"id": M, "pricing": {"prompt": "0", "completion": "0", "request": "0"}}]})
        calls.append(1); s = next(it)
        if s == 200: return Resp({"choices": [{"message": {"content": "ok"}}], "usage": {}})
        h = {"Retry-After": "7"} if isinstance(s, tuple) else {}
        raise urllib.error.HTTPError(req.full_url, s[0] if isinstance(s, tuple) else s, "x", h, io.BytesIO(b'{"status":429,"title":"Too Many Requests"}'))
    sl = []; p = FreeModelProxy(kf, M, 50, 100, 100, os.path.join(t, "l.db"), opener=op, sleep=sl.append, **kw); p.verify_free(); return p, calls, sl
class Throttle(unittest.TestCase):
    def test_default_is_no_retry(self):
        p, c, sl = build([429]); self.assertEqual(p.handle(B())["status"], 429); self.assertEqual(len(c), 1); self.assertEqual(sl, [])
    def test_recovers_after_backoff(self):
        p, c, sl = build([429, 503, 200], throttle_retries=3); self.assertEqual(p.handle(B())["status"], 200); self.assertEqual(sl, [5, 15]); self.assertEqual(len(p.throttle_log), 2)
    def test_retry_after_honoured(self):
        p, c, sl = build([(429,), 200], throttle_retries=3); self.assertEqual(p.handle(B())["status"], 200); self.assertEqual(sl, [7.0])
    def test_persistent_429_stops_and_cooldown_sends_nothing(self):
        p, c, sl = build([429] * 10, throttle_retries=2, throttle_cooldown_s=300)
        r = p.handle(B()); self.assertEqual(r["status"], 429); self.assertEqual(len(c), 3); self.assertTrue(p.throttle_log[-1]["gave_up"])
        r2 = p.handle(B()); self.assertEqual(r2["status"], 429); self.assertEqual(len(c), 3); self.assertIn("not sent", json.dumps(r2))
    def test_long_retry_after_defers_without_sleeping_or_early_retry(self):
        p, c, sl = build([(429,)] * 5, throttle_retries=3); p.handle(B())   # Retry-After 7 -> retried; now simulate 900 s
        q, c2, sl2 = build([429, 200], throttle_retries=3)
        orig = q.opener
        def op(req, timeout=0):
            try: return orig(req, timeout)
            except Exception as e:
                if hasattr(e, "headers"): e.headers["Retry-After"] = "900"
                raise
        q.opener = op; r = q.handle(B()); self.assertEqual(r["status"], 429); self.assertEqual(sl2, []); self.assertEqual(len(c2), 1)
        self.assertTrue(q.throttle_log[-1]["deferred"]); self.assertGreaterEqual(q._blocked_until - __import__("time").time(), 890)
        self.assertIn("not sent", json.dumps(q.handle(B()))); self.assertEqual(len(c2), 1)
    def test_non_throttle_error_not_retried(self):
        p, c, sl = build([500], throttle_retries=3); self.assertEqual(p.handle(B())["status"], 500); self.assertEqual(len(c), 1)
    def test_every_retry_is_ledgered(self):
        p, c, sl = build([429, 200], throttle_retries=3); p.handle(B()); self.assertEqual(p.n, 2)
if __name__ == "__main__": unittest.main()
