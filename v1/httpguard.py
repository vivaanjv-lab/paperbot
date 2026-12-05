"""Transport-level provider guard: every HTTP request to the configured LLM backend host, from ANY client built on httpx or httpx2 (sync or async, including SDK-internal retries),
passes BudgetGuard.begin() before it is sent and end() after. Requests to other hosts (market-data fetches) are not counted. A refusal raises BudgetRefused from send()."""
import contextlib, json, urllib.parse
from .llm import BudgetGuard, BudgetRefused

def _host(url): return urllib.parse.urlsplit(str(url)).netloc.lower()

@contextlib.contextmanager
def provider_http_guard(guard: BudgetGuard, backend_url):
    import httpx
    mods = [httpx]
    try:
        import httpx2; mods.append(httpx2)
    except ImportError: pass
    bh = _host(backend_url); restores = []
    def usage_of(resp):
        try: return int(resp.json()["usage"]["total_tokens"])
        except Exception: return None   # missing/streaming/non-JSON => fail closed (full reservation kept)
    for m in mods:
        for cls, is_async in ((m.Client, False), (m.AsyncClient, True)):
            orig = cls.send
            if is_async:
                def make(orig):
                    async def send(self, request, *a, **k):
                        if _host(request.url) != bh: return await orig(self, request, *a, **k)
                        rid = guard.begin(max(1, len(request.content or b"") // 2))
                        try: resp = await orig(self, request, *a, **k)
                        except BaseException: guard.end(rid, None); raise
                        guard.end(rid, usage_of(resp) if not k.get("stream") else None); return resp
                    return send
            else:
                def make(orig):
                    def send(self, request, *a, **k):
                        if _host(request.url) != bh: return orig(self, request, *a, **k)
                        rid = guard.begin(max(1, len(request.content or b"") // 2))
                        try: resp = orig(self, request, *a, **k)
                        except BaseException: guard.end(rid, None); raise
                        guard.end(rid, usage_of(resp) if not k.get("stream") else None); return resp
                    return send
            cls.send = make(orig); restores.append((cls, orig))
    try: yield guard
    finally:
        for cls, orig in restores: cls.send = orig
