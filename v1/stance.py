"""Research-to-strategy bridge v1 (versioned). One extraction call reads the ORIGINAL research sections and returns a typed stance with (a) section references: section name + verbatim quote, and (b) typed assertions on pack fields.
The supervisor: verifies each quote occurs verbatim in the named original section; evaluates the assertions on the evidence pack (saved bars + verified snapshot); checks the stance is consistent with the true assertions (deterministic rule);
ABSTAINs when the report's own rating conflicts with the stance, when quotes are missing/not verbatim, or when assertions fail. The template is then MAPPED by the supervisor from the stance (the model does not pick it).
LIMITS (stated, not hidden): a verbatim quote plus true assertions does not establish that the quoted conclusion follows from them. No semantic validation is claimed. The mapping is a bridge rule, not a risk policy and not a fact."""
import json, os, re
from . import evpack
from .llm import est_tokens, abstain
BRIDGE_VERSION = "stance_bridge@v1"
SECTIONS = ("final_trade_decision", "market_report", "investment_plan")
STANCES = ("bullish_trend", "mean_reversion_setup", "bearish", "neutral", "none")
MAP = {"bullish_trend": ("sma_crossover", {"fast": 50, "slow": 200}), "mean_reversion_setup": ("rsi_mean_reversion", {"rsi_window": 14, "trend_sma": 200})}   # long-only: bearish/neutral/none -> ABSTAIN
LONG_STANCES = ("bullish_trend", "mean_reversion_setup"); BEARISH_RATINGS = ("Sell", "Underweight"); BULLISH_RATINGS = ("Buy", "Overweight")
SYSTEM = """You read a research report's technical conclusion and express it as a typed stance. Output ONE JSON object only:
{"stance": "bullish_trend|mean_reversion_setup|bearish|neutral|none",
 "refs": [{"section": "final_trade_decision|market_report|investment_plan", "quote": "<verbatim text copied from that section, 20-300 chars>"}],
 "assertions": [{"field": "<pack id>", "op": ">|<|>=|<=", "value": <number>} or {"field": "<pack id>", "op": ">|<|>=|<=", "other": "<pack id>"}],
 "note": "<=40 words"}
bullish_trend: the report's technical view is an uptrend; assert a true relation among SMA items (bar.sma_50 vs bar.sma_200, or bar.close vs bar.sma_200).
mean_reversion_setup: the report describes an oversold pullback inside an uptrend; assert bar.rsi_14 < 40 and bar.close > bar.sma_200 (only if true).
bearish: the report's technical view is a downtrend. neutral: balanced or no clear direction. none: the report gives no technical stance.
Quotes must be copied exactly from the report text given. Do not use facts that are not in the pack. If the report contradicts itself or is ambiguous, answer stance "neutral" or "none"."""
def _norm(t): return re.sub(r"\s+", " ", (t or "").replace("**", "").replace("*", "")).strip().lower()

def decide(pack, rating, sections, out):
    """Pure supervisor logic. out = parsed model object. Returns (decision_dict, reasons[])."""
    r = []; st = out.get("stance")
    if st not in STANCES: return None, [f"stance {st!r} not in enum"]
    refs = out.get("refs")
    if st in ("bearish", "neutral", "none"):
        return {"stance": st, "template": "ABSTAIN", "refs": refs, "facts": []}, []
    if not isinstance(refs, list) or not (1 <= len(refs) <= 3): return None, ["1-3 section refs required"]
    for x in refs:
        if not isinstance(x, dict) or set(x) != {"section", "quote"} or x["section"] not in SECTIONS or not isinstance(x["quote"], str) or not (20 <= len(x["quote"]) <= 300): r.append("malformed ref"); continue
        if _norm(x["quote"]) not in _norm(sections.get(x["section"])): r.append(f"quote not found verbatim in {x['section']}")
    if st in LONG_STANCES and rating in BEARISH_RATINGS: r.append(f"report rating {rating} conflicts with long stance {st}")
    if r: return None, r
    tmpl, params = MAP[st]; it = pack["items"]
    ok, why, facts = evpack.validate_assertions(pack, tmpl, params, out.get("assertions"))
    if not ok: return None, why
    asserted = {(a.get("field"), a.get("op"), a.get("other", a.get("value"))) for a in out["assertions"]}
    if st == "mean_reversion_setup":   # deterministic stance/assertion rule
        if not any(a[0] == "bar.rsi_14" and a[1] in ("<", "<=") and isinstance(a[2], (int, float)) and a[2] <= 40 for a in asserted) or not any(a[0] == "bar.close" and a[1] in (">", ">=") and a[2] == "bar.sma_200" for a in asserted):
            return None, ["mean_reversion_setup requires true assertions bar.rsi_14 < 40 and bar.close > bar.sma_200"]
    else:
        up = any((a[0], a[1], a[2]) in (("bar.sma_50", ">", "bar.sma_200"), ("ind.close_50_sma", ">", "ind.close_200_sma"), ("bar.close", ">", "bar.sma_200"), ("bar.sma_50", ">=", "bar.sma_200")) for a in asserted)
        if not up: return None, ["bullish_trend requires a true assertion sma_50 > sma_200 or close > sma_200"]
    return {"stance": st, "template": tmpl, "params": params, "refs": refs, "facts": facts}, []

def make_stance_proposal_fn(cfg, guard, client_factory, bars_fn=None, extra_sources=None, bars_prov_fn=None):
    from .packprop import load_sources
    def proposal(symbol, as_of, rec):
        rid = f"daily-{as_of}:{symbol}"; rec = dict(rec or {})
        if rec.get("status") not in ("OK", "CLAIMS_UNSUPPORTED"): return abstain(rid, f"research record status {rec.get('status')}; no proposal call made")
        rp = rec.get("report_path") or (rec.get("evidence_refs") or [None])[0]
        try: doc = json.load(open(rp)); fs = doc.get("final_state") or {}
        except Exception as e: return abstain(rid, f"research report unreadable ({type(e).__name__})")
        sections = {k: str(fs.get(k) or "") for k in SECTIONS}
        if not any(sections.values()): return abstain(rid, "research report has no technical sections")
        bars = bars_fn(symbol, as_of) if bars_fn else None
        pack = evpack.build(symbol, as_of, (extra_sources or []) + load_sources(rp, symbol, as_of), bars=bars, bars_fetched_utc=(bars_prov_fn(symbol) if bars_prov_fn else None))
        if "market" in pack["missing"]: return abstain(rid, "evidence pack lacks valid market data: " + pack["missing"]["market"])
        rating = rec.get("recommendation") if rec.get("recommendation") in BEARISH_RATINGS + BULLISH_RATINGS + ("Hold",) else "unknown"
        ctx = f"research_id: {rid}\nanalysis date: {as_of}\nresearch rating (from the report): {rating}\n\nEVIDENCE PACK:\n{json.dumps({'items': {k: {'value': v['value'], 'formula': v.get('formula'), 'field': v.get('field')} for k, v in pack['items'].items()}, 'missing': pack['missing']}, default=str)}\n\nORIGINAL REPORT SECTIONS:\n" + "\n".join(f"--- {k} ---\n{v[:6000]}" for k, v in sections.items())
        rq = guard.begin(est_tokens(SYSTEM) + est_tokens(ctx))
        try: resp = client_factory().chat.completions.create(model=cfg.model, temperature=0, max_tokens=int(cfg.max_output_tokens), timeout=cfg.timeout_s, messages=[{"role": "system", "content": SYSTEM}, {"role": "user", "content": ctx}])
        except BaseException: guard.end(rq, None); raise
        u = getattr(resp, "usage", None); guard.end(rq, getattr(u, "total_tokens", None))
        m = re.search(r"\{.*\}", resp.choices[0].message.content or "", re.S); out = None
        try: out = json.loads(m.group(0)) if m else None
        except ValueError: out = None
        if not isinstance(out, dict): dec, why = None, ["model reply was not a JSON object (fail closed)"]
        else: dec, why = decide(pack, rating, sections, out)
        side = {"bridge": BRIDGE_VERSION, "research_id": rid, "rating": rating, "pack_sha256": pack["sha256"], "model_output": out, "decision": dec, "reasons": why, "pack_missing": pack["missing"], "report_path": rp,
                "limits": "verbatim quote + true assertions do not prove the conclusion follows; no semantic validation claimed"}
        json.dump({"pack": pack, "lineage": side}, open(os.path.join(os.path.dirname(rp), f"stancecheck_{symbol}_{as_of}.json"), "w"), indent=1, default=str)
        tag = f"[{BRIDGE_VERSION} pack {pack['sha256'][:12]}] "
        if dec is None: return abstain(rid, tag + "stance check failed: " + "; ".join(why)[:230])
        if dec["template"] == "ABSTAIN": return {"template": "ABSTAIN", "rationale": tag + f"report stance {dec['stance']} maps to no long-only template", "source_research": rid}
        q = " | ".join(f"{x['section']}: \"{x['quote'][:120]}\"" for x in dec["refs"])
        return {"template": dec["template"], "params": dec["params"], "rationale": (tag + f"Stance {dec['stance']} (report rating {rating}) mapped by bridge rule. Report refs: {q}. Verified facts: " + "; ".join(dec["facts"]) + ". Quote-to-fact linkage unverified.")[:900], "source_research": rid}
    return proposal
