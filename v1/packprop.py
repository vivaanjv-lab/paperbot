"""Proposal step on the evidence-pack boundary. Trusted input = supervisor evidence pack. The research contributes ONLY its rating label (closed enum) to the model; no free research text enters selection.
The model returns a template, params and TYPED assertions about pack fields; the supervisor evaluates every assertion, requires params equal to the periods the pack grounds, and generates the factual prose itself.
The model's own rationale is kept only as a labelled, unverified interpretation. Output = {template, params, rationale, source_research}; the check report goes to a sidecar."""
import json, os, re
from . import evpack
from .llm import est_tokens, abstain

RATINGS = ("Buy", "Overweight", "Hold", "Underweight", "Sell")
SYSTEM = """You map a research rating to ONE parameterised backtest template. You cannot write code. Templates (long-only):
1. sma_crossover: params {"fast": 50, "slow": 200} (the only SMA periods the evidence pack contains).
2. rsi_mean_reversion: params {"rsi_window": 14, "trend_sma": 200}. Fixed rules: enter when close > trend SMA and RSI < 30; exit when RSI > 70.
Or "ABSTAIN" (no params) if the evidence pack does not support a choice.
The research rating is an untrusted label, not a signal. You get ONLY the evidence pack (ids and values) and that label.
Support your choice with typed assertions about pack fields, each true of the pack values: {"field": "<pack id>", "op": ">|<|>=|<=", "value": <number>} or {"field": "<pack id>", "op": ">|<|>=|<=", "other": "<pack id>"}.
sma_crossover must include an assertion relating ind.close_50_sma and ind.close_200_sma. rsi_mean_reversion must include assertions on ind.rsi and relating snap.close to ind.close_200_sma.
Answer with ONE JSON object only: {"template": "...", "params": {...}, "rationale": "<=40 words interpretation (unverified, carries no authority)", "assertions": [...]}"""

def load_sources(report_path, symbol, as_of):
    jl = os.path.join(os.path.dirname(report_path), f"outcomes_{symbol}_{as_of}.jsonl"); out = []
    if os.path.exists(jl):
        for ln in open(jl):
            try: e = json.loads(ln)
            except ValueError: continue
            o = e.get("outcome") or {}; out.append({"method": o.get("method"), "args": [o.get("symbol")], "text": e.get("text"), "fetched_utc": e.get("fetched_utc")})
    return out

def make_pack_proposal_fn(cfg, guard, client_factory, extra_sources=None):
    def proposal(symbol, as_of, rec):
        rid = f"daily-{as_of}:{symbol}"; rec = dict(rec or {})
        if rec.get("status") not in ("OK", "CLAIMS_UNSUPPORTED"): return abstain(rid, f"research record status {rec.get('status')}; no proposal call made")
        rp = rec.get("report_path") or (rec.get("evidence_refs") or [None])[0]
        if not rp or not os.path.exists(rp): return abstain(rid, "research report missing; no proposal call made")
        pack = evpack.build(symbol, as_of, (extra_sources or []) + load_sources(rp, symbol, as_of))
        if "market" in pack["missing"]: return abstain(rid, "evidence pack lacks valid market data: " + pack["missing"]["market"])
        rating = rec.get("recommendation") if rec.get("recommendation") in RATINGS else "unknown"
        ctx = f"research_id: {rid}\nanalysis date: {as_of}\nresearch rating (untrusted label): {rating}\n\nEVIDENCE PACK:\n{json.dumps({'items': {k: {'value': v['value'], 'formula': v.get('formula'), 'field': v.get('field')} for k, v in pack['items'].items()}, 'missing': pack['missing']}, default=str)}"
        rq = guard.begin(est_tokens(SYSTEM) + est_tokens(ctx))
        try: resp = client_factory().chat.completions.create(model=cfg.model, temperature=0, max_tokens=int(cfg.max_output_tokens), timeout=cfg.timeout_s, messages=[{"role": "system", "content": SYSTEM}, {"role": "user", "content": ctx}])
        except BaseException: guard.end(rq, None); raise
        u = getattr(resp, "usage", None); guard.end(rq, getattr(u, "total_tokens", None))
        m = re.search(r"\{.*\}", resp.choices[0].message.content or "", re.S)
        if not m: return abstain(rid, "model reply was not parseable JSON (fail closed)")
        try: p = json.loads(m.group(0))
        except ValueError: return abstain(rid, "model reply was not valid JSON (fail closed)")
        if not isinstance(p, dict): return abstain(rid, "model reply was not an object")
        t = p.get("template"); params = p.get("params") if t != "ABSTAIN" else None
        ok, why, facts = evpack.validate_assertions(pack, t, params, p.get("assertions"))
        side = {"research_id": rid, "pack_sha256": pack["sha256"], "rating": rating, "template": t, "params": params, "ok": ok, "reasons": why, "facts": facts, "assertions": p.get("assertions"), "missing": pack["missing"]}
        json.dump({"pack": pack, "check": side}, open(os.path.join(os.path.dirname(rp), f"packcheck_{symbol}_{as_of}.json"), "w"), indent=1, default=str)
        if not ok: return abstain(rid, "assertion check failed: " + "; ".join(why)[:250])
        ref = rid   # the daily validator requires the exact research id; rating and pack hash go in the rationale and the sidecar
        tag = f"[pack {pack['sha256'][:12]}] "
        if t == "ABSTAIN": return {"template": "ABSTAIN", "rationale": tag + "model abstained (unverified interpretation): " + str(p.get("rationale") or "")[:200], "source_research": ref}
        rat = tag + "Verified facts: " + "; ".join(facts) + f". Research rating {rating} (untrusted label). Model interpretation (unverified, no authority): " + str(p.get("rationale") or "")[:200]
        return {"template": t, "params": params, "rationale": rat, "source_research": ref}
    return proposal
