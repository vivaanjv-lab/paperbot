"""Step 4 proposal: ONE finite model call. Output is validated by strategy_bridge; never executed as code.
Hypothetical personal research; pipeline demo, not evidence of AI skill."""
import json, sys, glob, datetime as dt, hashlib
from openai import OpenAI
from strategy_bridge import validate, TEMPLATES
PROMPT_VERSION = "step4-v1.1-maxtok4096"
MODEL, BACKEND = "nvidia/nemotron-3-ultra-550b-a55b", "https://integrate.api.nvidia.com/v1"
rf = sorted(glob.glob("runs/research_*.json"))[-1]
R = json.load(open(rf)); S = R["final_state"]
ctx = f"""RESEARCH OUTPUT (ticker {R['ticker']}, analysis date {R['analysis_date']}; produced by a multi-agent research pipeline):
--- Technical report (excerpt) ---\n{S['market_report'][:3500]}
--- Research manager decision ---\n{S['investment_plan'][:2400]}
--- Final decision ---\n{S['final_trade_decision'][:1800]}
KNOWN DATA GAPS (stated in the research itself): all fundamentals returned withheld; zero company news in the last 7 days; sentiment sources unavailable (low confidence); macro data unavailable. Specific price levels and figures in the text are unverified model output. News/fundamentals are not point-in-time.
"""
system = f"""You choose a parameterised template for a historical backtest. You cannot write code. Allowed templates and integer bounds (long-only, no shorting):
1. sma_crossover: params fast (10-50), slow (100-250), fast < slow. Long when fast SMA > slow SMA.
2. rsi_mean_reversion: params rsi_window (2-14), trend_sma (100-250). Fixed rules: enter long when close > trend SMA and RSI < 30; exit when RSI > 70.
Rules: the research's Sell/Underweight label is NOT a trade signal and must not be translated directly. Pick the template and parameters that best match the research's technical view (trend, momentum), or answer template "none" if the research is insufficient for any allowed template. Do not invent numbers or facts not in the research. Answer with ONE JSON object only: {{"template": "...", "params": {{...}}, "rationale": "<=80 words, cite only research content, state uncertainty", "source_research": "<ticker/date>"}}"""
key = open(sys.argv[1]).read().strip()
c = OpenAI(api_key=key, base_url=BACKEND, timeout=120, max_retries=0)
t0 = dt.datetime.now(dt.timezone.utc)
resp = c.chat.completions.create(model=MODEL, temperature=0, max_tokens=4096,
        messages=[{"role": "system", "content": system}, {"role": "user", "content": ctx}])
raw = resp.choices[0].message.content or ""
import re
m = re.search(r"\{.*\}", raw, re.S)
try: prop = json.loads(m.group(0)) if m else None
except Exception as e: prop = None
ok, why = validate(prop) if prop is not None else (False, ["response was not parseable JSON"])
out = {"prompt_version": PROMPT_VERSION, "model": MODEL, "created_utc": t0.isoformat(), "research_file": rf,
       "system_prompt": system, "context_sha256": hashlib.sha256(ctx.encode()).hexdigest(), "context_chars": len(ctx),
       "raw_response": raw, "proposal": prop, "validation_ok": ok, "validation_reasons": why,
       "usage": getattr(resp, "usage", None) and resp.usage.model_dump(),
       "label": "hypothetical personal research; pipeline demo, not evidence of AI skill"}
fn = f"runs/proposal_{t0.strftime('%Y%m%dT%H%M%SZ')}.json"
json.dump(out, open(fn, "w"), indent=2, default=str)
print(fn, "ACCEPTED" if ok else "REJECTED", why); print(json.dumps(prop)[:700])
