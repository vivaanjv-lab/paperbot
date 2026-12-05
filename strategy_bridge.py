"""Whitelisted strategy proposal validator. Never generates or executes code.
Hypothetical personal research only."""
import json, sys
TEMPLATES = {
 "sma_crossover": {"fast": (10, 50), "slow": (100, 250)},
 "rsi_mean_reversion": {"rsi_window": (2, 14), "trend_sma": (100, 250)},
}
FIXED = {"rsi_mean_reversion": {"entry_rsi_below": 30, "exit_rsi_above": 70}}
def _int(v):
    return isinstance(v, int) and not isinstance(v, bool)
def validate(p):
    """Return (ok, reasons). Unknown keys, wrong types, out-of-range values are rejected."""
    r = []
    if not isinstance(p, dict): return False, ["proposal is not an object"]
    allowed_top = {"template", "params", "rationale", "source_research"}
    for k in p:
        if k not in allowed_top: r.append(f"unknown top-level key: {k}")
    t = p.get("template")
    if t not in TEMPLATES: return False, r + [f"template not whitelisted: {t!r}"]
    params = p.get("params")
    if not isinstance(params, dict): return False, r + ["params missing or not an object"]
    spec = TEMPLATES[t]
    for k in params:
        if k not in spec: r.append(f"unknown param: {k}")
    for k, (lo, hi) in spec.items():
        v = params.get(k)
        if v is None: r.append(f"missing param: {k}")
        elif not _int(v): r.append(f"{k} must be an integer")
        elif not lo <= v <= hi: r.append(f"{k}={v} outside {lo}-{hi}")
    if t == "sma_crossover" and not r and not params["fast"] < params["slow"]:
        r.append("fast must be less than slow")
    if not isinstance(p.get("rationale", ""), str): r.append("rationale must be text")
    return (not r), r
if __name__ == "__main__":
    ok, why = validate(json.load(open(sys.argv[1])))
    print("ACCEPTED" if ok else "REJECTED", why)
