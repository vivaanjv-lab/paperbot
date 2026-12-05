"""LLM adapters for the daily run: proposal adapter (V1 validator downstream), research wrapper with budget, structured evidence states.
NOTHING here calls a provider unless the caller passes a complete LLMConfig AND a client factory / key. Unset config refuses real calls.
Tested with fakes only; no real call has ever been made by this code."""
import json, re, time, hashlib
from dataclasses import dataclass, fields
from typing import Optional
PROPOSAL_PROMPT_VERSION = "v1-proposal-1 (adapted from V0 step4-v1.1; V0 script executes at import so it is not importable)"

class BudgetRefused(RuntimeError): pass

import math, threading
UNLIMITED = "unlimited"   # explicit sentinel: no artificial call/token budget. Provider rate limit (min_interval_s) and per-request output limit (max_output_tokens) are separate and stay.
def _unl(v): return v == UNLIMITED
def _isint(v): return isinstance(v, int) and not isinstance(v, bool)
def _isnum(v): return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
@dataclass(frozen=True)
class LLMConfig:
    """All fields unset by default => every real call is refused. The user must supply provider/model/backend and the budget.
    max_calls_per_run counts PROVIDER REQUESTS (every nested model request inside a research run counts, via the callback guard)."""
    provider: Optional[str] = None; model: Optional[str] = None; backend: Optional[str] = None
    max_calls_per_run: Optional[int] = None
    max_total_tokens: Optional[int] = None         # includes a worst-case reservation (estimated input + max_output_tokens) for every request
    max_output_tokens: Optional[int] = None
    timeout_s: Optional[float] = None
    min_interval_s: Optional[float] = None         # rate limit between provider requests, >= 0
    def missing(self): return [f.name for f in fields(self) if getattr(self, f.name) is None]
    def problems(self):
        p = [f"unset: {n}" for n in self.missing()]
        for n in ("provider", "model", "backend"):
            v = getattr(self, n)
            if v is not None and (not isinstance(v, str) or not v.strip()): p.append(f"{n} must be a non-empty string")
        for n in ("max_calls_per_run", "max_total_tokens", "max_output_tokens"):
            v = getattr(self, n)
            if v is not None and not _unl(v) and (n != "max_output_tokens" or True) and (not _isint(v) or v <= 0): p.append(f"{n} must be a positive integer or 'unlimited' (got {v!r})")
            if n == "max_output_tokens" and _unl(v): p.append("max_output_tokens is a per-request provider limit and cannot be 'unlimited'")
        if self.timeout_s is not None and (not _isnum(self.timeout_s) or self.timeout_s <= 0): p.append(f"timeout_s must be a finite positive number (got {self.timeout_s!r})")
        if self.min_interval_s is not None and (not _isnum(self.min_interval_s) or self.min_interval_s < 0): p.append(f"min_interval_s must be a finite number >= 0 (got {self.min_interval_s!r})")
        if _isint(self.max_output_tokens) and _isint(self.max_total_tokens) and not _unl(self.max_total_tokens) and self.max_output_tokens > self.max_total_tokens: p.append("max_output_tokens exceeds max_total_tokens")
        return p
    def complete(self): return not self.problems()
    def as_record(self): return {f.name: getattr(self, f.name) for f in fields(self)}

def est_tokens(text): return max(1, len(str(text)) // 2)   # deliberately pessimistic (real ratio is about 3-4 chars/token)

class BudgetGuard:
    """Provider-request guard. begin() reserves (estimated input + max output) tokens and one request BEFORE the provider is reached; end() settles with real usage.
    Missing/invalid usage settles at the full reservation (fail closed). Thread-safe."""
    def __init__(self, cfg: LLMConfig, clock=time.monotonic, sleeper=time.sleep):
        self.cfg, self.clock, self.sleep = cfg, clock, sleeper; self.requests = 0; self.tokens = 0; self.last = None; self.open = {}; self._n = 0; self.lock = threading.Lock()
    def begin(self, input_tokens_est):
        with self.lock:
            pr = self.cfg.problems()
            if pr: raise BudgetRefused("LLM config not usable, real calls refused: " + "; ".join(pr))
            if not _isint(input_tokens_est) or input_tokens_est < 0: raise BudgetRefused("input token estimate invalid")
            need = input_tokens_est + self.cfg.max_output_tokens
            if not _unl(self.cfg.max_calls_per_run) and self.requests + 1 > self.cfg.max_calls_per_run: raise BudgetRefused(f"request budget exhausted ({self.requests}+1 > {self.cfg.max_calls_per_run})")
            if not _unl(self.cfg.max_total_tokens) and self.tokens + need > self.cfg.max_total_tokens: raise BudgetRefused(f"token budget would be exceeded: used/reserved {self.tokens} + worst case {need} > {self.cfg.max_total_tokens}")
            now = self.clock()
            if self.last is not None and now - self.last < self.cfg.min_interval_s: self.sleep(self.cfg.min_interval_s - (now - self.last)); now = self.clock()
            self.last = now; self.requests += 1; self.tokens += need; self._n += 1; self.open[self._n] = need; return self._n
    def end(self, rid, usage_tokens):
        with self.lock:
            need = self.open.pop(rid, None)
            if need is None: return
            if _isint(usage_tokens) and 0 <= usage_tokens <= need: self.tokens += usage_tokens - need   # real usage known and within reservation
            elif _isint(usage_tokens) and usage_tokens > need: self.tokens += usage_tokens - need      # overshoot is recorded, next begin() will refuse
            # missing/invalid usage: keep the full worst-case reservation (fail closed)

def make_callback_handler(guard, cfg):
    """LangChain handler that guards EVERY chat-model request made inside a research run (nested calls included). raise_error=True so a refusal aborts the request instead of being swallowed."""
    from langchain_core.callbacks import BaseCallbackHandler
    class H(BaseCallbackHandler):
        raise_error = True
        def __init__(self): self.ids = {}
        def on_chat_model_start(self, serialized, messages, *, run_id, **kw):
            est = sum(est_tokens(getattr(m, "content", m)) for ms in messages for m in ms)
            self.ids[run_id] = guard.begin(est)
        def on_llm_start(self, serialized, prompts, *, run_id, **kw): self.ids[run_id] = guard.begin(sum(est_tokens(p) for p in prompts))
        def on_llm_end(self, response, *, run_id, **kw):
            u = None
            try: u = ((response.llm_output or {}).get("token_usage") or {}).get("total_tokens")
            except Exception: pass
            guard.end(self.ids.pop(run_id, None), u)
        def on_llm_error(self, error, *, run_id, **kw): guard.end(self.ids.pop(run_id, None), None)
    return H()

SOURCES = ("fundamentals_report", "news_report", "sentiment_report")
_WITHHELD = re.compile(r"withheld|redacted|restricted|not permitted|paywall", re.I)
_UNAVAIL = re.compile(r"unavailable|not available|no data|no news|no results|could not (?:be )?(?:retriev|fetch)|failed to|error retriev|n/a|not provided|not found|returned nothing|zero (?:company )?news", re.I)
MIN_EVIDENCE_CHARS = 200
def evidence_state(text):
    """Heuristic classification of one report's text. Not proof the content is true or complete."""
    if text is None: return "MISSING"
    if not isinstance(text, str): text = str(text)
    t = text.strip()
    if not t: return "EMPTY"
    if _WITHHELD.search(t) and len(t) < 1500: return "WITHHELD"
    if _UNAVAIL.search(t) and len(t) < 600: return "UNAVAILABLE"
    if len(t) < MIN_EVIDENCE_CHARS: return "INSUFFICIENT"
    return "AVAILABLE"
def evidence_states(state):
    s = state or {}; return {k: evidence_state(s.get(k)) for k in SOURCES}
def missing_sources(state): return [f"{k}:{v}" for k, v in evidence_states(state).items() if v != "AVAILABLE"]

def make_research_fn(cfg, guard, runner, **runner_kw):
    """Real research runs many nested provider requests. It is allowed ONLY through a runner that accepts the provider-level `handler` (every nested request is guarded);
    a runner without it is refused. A refusal never reaches the provider."""
    handler = make_callback_handler(guard, cfg)
    def research(symbol, as_of):
        pr = cfg.problems()
        if pr: raise BudgetRefused("LLM config not usable, research refused: " + "; ".join(pr))
        return runner(symbol, as_of, handler=handler, cfg=cfg, guard=guard, **runner_kw)
    return research

SYSTEM = """You choose a parameterised template for a historical backtest. You cannot write code. Allowed templates and integer bounds (long-only, no shorting):
1. sma_crossover: params fast (10-50), slow (100-250), fast < slow. Long when fast SMA > slow SMA.
2. rsi_mean_reversion: params rsi_window (2-14), trend_sma (100-250). Fixed rules: enter long when close > trend SMA and RSI < 30; exit when RSI > 70.
Rules: the research's Sell/Underweight label is NOT a trade signal and must not be translated directly. Pick the template and parameters that best match the research's technical view, or answer template "ABSTAIN" (no params) if the research is insufficient or its evidence is missing/withheld. Never invent numbers or facts not in the research. Do not tune parameters to past returns.
Answer with ONE JSON object only: {"template": "...", "params": {...}, "rationale": "<=80 words, cite only research content, state uncertainty", "source_research": "<the research_id given>"}"""

REQUIRED_EVIDENCE = ("market_report", "investment_plan", "final_trade_decision")
def abstain(rid, why): return {"template": "ABSTAIN", "rationale": why[:300], "source_research": rid}

def make_proposal_fn(cfg, guard, client_factory, excerpt_chars=3500, required=REQUIRED_EVIDENCE):
    """Returns proposal_fn(symbol, as_of, rec) -> raw proposal dict (validated downstream by strategy.validate_v1; never executed).
    DETERMINISTIC ABSTAIN (no provider call) if the research record is not OK, its report is unreadable, or any required evidence is not AVAILABLE."""
    def proposal(symbol, as_of, rec):
        rid = f"daily-{as_of}:{symbol}"
        if (rec or {}).get("status") not in (None, "OK"): return abstain(rid, "research record status is not OK; no proposal call made")
        try:
            doc = json.load(open(rec.get("report_path"))); st = doc.get("final_state") or {}
            if not isinstance(st, dict) or not st: raise ValueError("empty final_state")
        except Exception as e: return abstain(rid, f"research report unreadable ({type(e).__name__}); no proposal call made")
        av = doc.get("source_availability")   # supervisor-derived from actual data-tool outcomes; absent (old/forged record) fails closed
        if not isinstance(av, dict): return abstain(rid, "no supervisor-derived source availability on the research record (fail closed); no proposal call made")
        miss = [k for k in ("market", "news", "fundamentals") if av.get(k) != "OK"]
        if miss: return abstain(rid, f"required sources unavailable per supervisor data outcomes: {miss}; no proposal call made")
        if any("verified close" in f for f in (doc.get("price_flags") or [])): return abstain(rid, "market report contradicts the verified snapshot close; no proposal call made")
        ev = evidence_states(st); ev.update({k: evidence_state(st.get(k)) for k in required})
        bad = {k: ev[k] for k in required if ev[k] != "AVAILABLE"}
        if bad: return abstain(rid, f"required evidence not available {bad}; no proposal call made")
        body = "\n".join(f"--- {k} ---\n{str(st.get(k) or '')[:excerpt_chars]}" for k in required)
        ctx = f"research_id: {rid}\nsymbol: {symbol}\nanalysis date: {as_of}\nrecommendation label: {rec.get('recommendation')}\nevidence states (heuristic): {json.dumps(ev)}\nmissing sources: {rec.get('missing_sources')}\n{body}"
        rq = guard.begin(est_tokens(SYSTEM) + est_tokens(ctx))   # reserves input + max output; refuses before the provider
        try:
            resp = client_factory().chat.completions.create(model=cfg.model, temperature=0, max_tokens=int(cfg.max_output_tokens), timeout=cfg.timeout_s,
                    messages=[{"role": "system", "content": SYSTEM}, {"role": "user", "content": ctx}])
        except BaseException: guard.end(rq, None); raise
        u = getattr(resp, "usage", None); guard.end(rq, getattr(u, "total_tokens", None))
        raw = resp.choices[0].message.content or ""
        m = re.search(r"\{.*\}", raw, re.S)
        if not m: raise ValueError("response was not parseable JSON")
        return json.loads(m.group(0))
    return proposal
