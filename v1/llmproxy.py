"""Supervisor-side provider proxy. The untrusted side never sees the key, the network or the provider; it can only submit a chat-completion body, which this proxy restricts and forwards.
$0 guarantee comes from: ONE allowlisted ':free' model id whose live OpenRouter pricing is zero in every field (re-checked before use), no fallback model, no routing fields, a key with zero credits
(checked separately). Bounds enforced HERE: per-run request cap, per-day request cap (persisted), forced max_tokens ceiling, non-streaming. The TOTAL TOKEN bound is NOT proven (input size is not
capped by a proven universal rule and hidden reasoning tokens are provider-side); usage is recorded from provider responses and reported."""
import json, math, os, sqlite3, threading, time, urllib.request, urllib.error, datetime as dt
HOST = "https://openrouter.ai/api/v1"
NVIDIA_HOST = "https://integrate.api.nvidia.com/v1"   # NVIDIA hosted free tier (build.nvidia.com FAQ: free to prototype, up to 40 RPM, no per-token billing); the V0 research route
ALLOWED_BODY_KEYS = {"model", "messages", "temperature", "max_tokens", "top_p", "tools", "tool_choice", "response_format", "seed", "stop", "n", "max_completion_tokens", "stream", "stream_options", "parallel_tool_calls"}
class ProxyRefused(RuntimeError): pass

class FreeModelProxy:
    def __init__(self, keyfile, model, max_requests_per_run, max_output_tokens, daily_request_cap, ledger_path, timeout_s=120, opener=None, max_prompt_chars=120000, price_ttl_s=0, rawlog_path=None, mode="openrouter", min_interval_s=0.0, throttle_retries=0, throttle_backoff_s=(5, 15, 45, 90), throttle_cooldown_s=300, sleep=time.sleep):
        if mode not in ("openrouter", "nvidia"): raise ProxyRefused("unknown mode")
        self.throttle_retries, self.throttle_backoff, self.throttle_cooldown, self._sleep, self._blocked_until, self.throttle_log = int(throttle_retries), tuple(throttle_backoff_s), float(throttle_cooldown_s), sleep, 0.0, []   # provider throttle compliance: bounded, Retry-After honoured, then a cooldown with NO requests sent
        self.mode, self.min_interval = mode, float(min_interval_s); self.host = HOST if mode == "openrouter" else NVIDIA_HOST; self._last_t = 0.0
        if mode == "openrouter" and not model.endswith(":free"): raise ProxyRefused("model id must end with ':free'")
        self.model, self.max_req, self.max_out, self.daily_cap, self.ledger, self.timeout = model, (None if max_requests_per_run in (None, 'unlimited') else self._posint(max_requests_per_run, 'max_requests_per_run', 10**6)), self._posint(max_output_tokens, 'max_output_tokens', 10**7), (None if daily_request_cap in (None, 'unlimited') else self._posint(daily_request_cap, 'daily_request_cap', 10**6)), ledger_path, timeout_s
        self.max_prompt_chars = max_prompt_chars; self.price_ttl_s = price_ttl_s; self.rawlog = rawlog_path; self._key = open(keyfile).read().strip(); self.n = 0; self.lock = threading.Lock(); self.checked_at = 0.0; self.opener = opener or urllib.request.urlopen
        self.usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    def _get(self, path, auth=False):
        req = urllib.request.Request(self.host + path, headers={"Authorization": "Bearer " + self._key} if auth else {})
        with self.opener(req, timeout=30) as r: return json.load(r)
    def verify_free(self):
        if self.mode == "nvidia":   # no pricing field on this API: the route is the fixed free hosted endpoint; we only verify the exact model id is currently served there
            if any(m["id"] == self.model for m in self._get("/models", auth=True)["data"]): self.checked_at = time.time(); return True
            raise ProxyRefused("allowlisted model not served by the NVIDIA endpoint")
        for m in self._get("/models")["data"]:
            if m["id"] == self.model:
                bad = {k: v for k, v in m.get("pricing", {}).items() if str(v).strip() not in ("0", "0.0", "0.00", "0.000")}
                if bad or not m.get("pricing"): raise ProxyRefused(f"model is not zero-price live: {bad or 'no pricing'}")
                self.checked_at = time.time(); return True
        raise ProxyRefused("allowlisted model not in the live model list")
    def credits(self): return self._get("/credits", auth=True)["data"]
    def _db(self):
        c = sqlite3.connect(self.ledger, timeout=30, isolation_level=None); c.execute("CREATE TABLE IF NOT EXISTS attempts(id INTEGER PRIMARY KEY, utc_date TEXT NOT NULL, t REAL NOT NULL, state TEXT NOT NULL, status INTEGER, usage TEXT)"); return c
    @staticmethod
    def _utc_today(): return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    def _reserve(self):
        """Durable, process-shared reservation BEFORE the network: counts every attempt of the UTC day (in flight, failed, crashed) and refuses over the daily cap."""
        c = self._db()
        try:
            c.execute("BEGIN IMMEDIATE")
            n = c.execute("SELECT COUNT(*) FROM attempts WHERE utc_date=?", (self._utc_today(),)).fetchone()[0]
            if self.daily_cap is not None and n + 1 > self.daily_cap: c.execute("ROLLBACK"); raise ProxyRefused(f"daily request cap reached ({n}/{self.daily_cap}, UTC date {self._utc_today()})")
            cur = c.execute("INSERT INTO attempts(utc_date,t,state) VALUES(?,?,'inflight')", (self._utc_today(), time.time())); rid = cur.lastrowid; c.execute("COMMIT"); return rid
        finally: c.close()
    def _settle(self, rid, status, usage):
        c = self._db()
        try: c.execute("UPDATE attempts SET state='done', status=?, usage=? WHERE id=?", (status, json.dumps(usage), rid))
        finally: c.close()
    @staticmethod
    def _posint(v, name, hi):
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v != int(v) or not (1 <= int(v) <= hi): raise ProxyRefused(f"{name} must be a finite positive integer <= {hi}")
        return int(v)
    def handle(self, args, _attempt=0):
        body = args.get("body")
        if not isinstance(body, dict): raise ProxyRefused("no body")
        extra = set(body) - ALLOWED_BODY_KEYS
        if extra: raise ProxyRefused("disallowed request fields: " + ",".join(sorted(extra)))
        if body.get("model") != self.model: raise ProxyRefused("model not allowlisted")
        if self.max_prompt_chars is not None and len(json.dumps(body)) > self.max_prompt_chars: raise ProxyRefused("request body too large for the configured cap (messages, tools and all other fields count)")
        if not isinstance(body.get("messages"), list) or not body["messages"]: raise ProxyRefused("messages must be a non-empty list")
        if body.get("tools") is not None and (not isinstance(body["tools"], list) or len(json.dumps(body["tools"])) > 60000): raise ProxyRefused("tools too large")
        for k in ("temperature", "top_p"):
            v = body.get(k)
            if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)): raise ProxyRefused(f"{k} must be a finite number")
        req_out = body.get("max_completion_tokens") if body.get("max_completion_tokens") is not None else (body.get("max_tokens") if body.get("max_tokens") is not None else self.max_out)
        req_out = self._posint(req_out, "max_tokens", 10**7)
        if time.time() < self._blocked_until: return {"status": 429, "body": {"error": {"message": "provider throttle cooldown: request not sent"}, "status": 429, "title": "Too Many Requests (cooldown, not sent)"}}
        with self.lock:
            if self.max_req is not None and self.n + 1 > self.max_req: raise ProxyRefused(f"per-run request cap reached ({self.n}/{self.max_req})")
            if time.time() - self.checked_at > self.price_ttl_s: self.verify_free()   # price freshness window disclosed in the record; the model id is also forced ':free'
            rid = self._reserve(); self.n += 1
            wait = self.min_interval - (time.time() - self._last_t)
            if wait > 0: time.sleep(wait)   # stay under the provider's 40 RPM, held under the lock so concurrent callers serialize
            self._last_t = time.time()
        body = dict(body); body.pop("stream_options", None); body.pop("max_completion_tokens", None); body["stream"] = False; body["max_tokens"] = min(req_out, self.max_out); body["n"] = 1
        req = urllib.request.Request(self.host + "/chat/completions", data=json.dumps(body).encode(), method="POST", headers={"Authorization": "Bearer " + self._key, "Content-Type": "application/json"})
        status, out, retry_after = 0, {}, None
        try:
            with self.opener(req, timeout=self.timeout) as r: status, out = r.status, json.load(r)
        except urllib.error.HTTPError as e:
            status = e.code; retry_after = e.headers.get("Retry-After") if getattr(e, "headers", None) else None
            try: out = json.load(e)
            except Exception: out = {"error": {"message": "http error"}}
        except Exception as e: status, out = 599, {"error": {"message": type(e).__name__}}
        u = (out.get("usage") if isinstance(out, dict) else None) or {}
        with self.lock:
            for k in self.usage: self.usage[k] += int(u.get(k) or 0) if isinstance(u.get(k), (int, float)) and not isinstance(u.get(k), bool) else 0
        self._settle(rid, status, {k: u.get(k) for k in ("prompt_tokens", "completion_tokens", "total_tokens")})
        if self.rawlog:   # evidence log: request summary + raw response + finish reasons. No auth header, no key.
            try:
                ch = (out.get("choices") if isinstance(out, dict) else None) or []
                with open(self.rawlog, "a") as fh: fh.write(json.dumps({"utc": dt.datetime.now(dt.timezone.utc).isoformat(), "model": self.model, "status": status, "n_messages": len(body["messages"]), "tools_in_request": [t.get("function", {}).get("name") for t in (body.get("tools") or []) if isinstance(t, dict)],
                    "finish_reasons": [c.get("finish_reason") for c in ch if isinstance(c, dict)], "usage": u, "response": out}, default=str) + "\n")
            except Exception: pass
        if status in (429, 503) and self.throttle_retries:
            if _attempt < self.throttle_retries:
                try: d = float(retry_after) if retry_after is not None else None
                except ValueError: d = None
                if d is not None and d > 300.0:   # server window longer than the bounded budget: never retry earlier than the server says; defer, send nothing until it ends
                    self._blocked_until = time.time() + d; self.throttle_log.append({"utc": dt.datetime.now(dt.timezone.utc).isoformat(), "status": status, "attempt": _attempt + 1, "deferred": True, "retry_after": retry_after, "cooldown_s": d}); return {"status": status, "body": out}
                delay = min(max(d if d is not None else self.throttle_backoff[min(_attempt, len(self.throttle_backoff) - 1)], 1.0), 300.0)
                self.throttle_log.append({"utc": dt.datetime.now(dt.timezone.utc).isoformat(), "status": status, "attempt": _attempt + 1, "wait_s": delay, "retry_after": retry_after}); self._sleep(delay)
                return self.handle(args, _attempt + 1)
            self._blocked_until = time.time() + self.throttle_cooldown   # still throttled after the bounded retries: stop sending for the cooldown window
            self.throttle_log.append({"utc": dt.datetime.now(dt.timezone.utc).isoformat(), "status": status, "attempt": _attempt + 1, "gave_up": True, "cooldown_s": self.throttle_cooldown})
        return {"status": status, "body": out}
