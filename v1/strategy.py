"""V1 strategy proposal validator. Wraps V0 whitelist (strategy_bridge.TEMPLATES/validate), adds ABSTAIN, required rationale and
research reference, versioning. Never executes or generates code. No tuning from returns: params only checked against fixed ranges."""
import hashlib, json, sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from strategy_bridge import validate as v0_validate, TEMPLATES
VERSION_TAG = "v1"
ALLOWED_TOP = {"template", "params", "rationale", "source_research"}
def validate_v1(p):
    """Returns (ok, reasons, record). record has action ABSTAIN|PROPOSE, strategy_version, cohort_id."""
    if not isinstance(p, dict): return False, ["proposal is not an object"], None
    r = [f"unknown top-level key: {k}" for k in p if k not in ALLOWED_TOP]
    rat, ref = p.get("rationale"), p.get("source_research")
    if not isinstance(rat, str) or not rat.strip(): r.append("rationale required (non-empty text)")
    if not isinstance(ref, str) or not ref.strip(): r.append("source_research reference required (non-empty text)")
    t = p.get("template")
    if t == "ABSTAIN":
        if p.get("params") not in (None, {}): r.append("ABSTAIN must not carry params")
        if r: return False, r, None
        return True, [], {"action": "ABSTAIN", "template": "ABSTAIN", "strategy_version": None, "cohort_id": None, "rationale": rat, "source_research": ref}
    if t not in TEMPLATES: return False, r + [f"template not whitelisted: {t!r}"], None
    base = {k: p[k] for k in ("template", "params", "rationale") if k in p}
    ok0, why = v0_validate(base)
    r += why
    if r: return False, r, None
    ver = f"{t}@{VERSION_TAG}"
    cohort = ver + ":" + hashlib.sha256(json.dumps(p["params"], sort_keys=True).encode()).hexdigest()[:10]
    return True, [], {"action": "PROPOSE", "template": t, "params": p["params"], "strategy_version": ver, "cohort_id": cohort,
                      "rationale": rat, "source_research": ref}
