"""USAGE (from app/):  ../.venv/bin/python -W ignore real_cycle.py AS_OF [--replay SAVED_RESEARCH_DIR]
  live:   real research via NVIDIA + stance_bridge@v1 proposal call through run_daily (needs the vault key; costs requests)
  replay: NO LLM, NO network. Replays ONE saved research report (+ its saved extractor output) through the SAME run_daily + stance factory; other shortlisted names get an explicit SOURCE_UNAVAILABLE record.
          Writes only a new qualification DB. Replay is labelled in research_config and is not a fresh decision.
ONE qualification daily cycle on real saved data: approved policy, Rs 10 lakh, approved NSE supplement, real sandboxed TradingAgents (NVIDIA direct) + real proposal adapter, run_daily governor loop.
RETROSPECTIVE as of the last session (2026-11-27): news/fundamentals reflect run time, so this is NOT a prospective forward decision. Writes ONLY to a new qualification DB, never the real shadow DB."""
import sys, os, json, pickle, time; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); from v1.keyconfig import nvidia_keyfile
from v1 import supplement as SUP, realwire, llm
from v1.daily import run_daily; from v1.policy import RiskPolicy; from v1.llmproxy import FreeModelProxy
import datetime as _dt
A = "v1_runs/"; AS_OF = sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("--") else "2026-11-27"; REPLAY = sys.argv[sys.argv.index("--replay") + 1] if "--replay" in sys.argv else None; MODEL = "nvidia/nemotron-3-ultra-550b-a55b"
import pandas as pd   # standalone data bundle (no pickles): data/bundle/*, data/supplement_bundle.json
rows = json.load(open("data/bundle/universe_rows.json")); frames = {r["yahoo_symbol"]: pd.read_csv(f"data/bundle/bars/{r['yahoo_symbol']}.csv", index_col=0, parse_dates=True) for r in rows}
d = {"prov": json.load(open("data/bundle/bars_provenance.json"))}
_b = json.load(open("data/supplement_bundle.json")); sup_df = pd.DataFrame(_b["supplement_rows"])
ov = {(k.split(":")[0], k.split(":")[1]): "NSE bhavcopy verify_split (data/supplement_bundle.json)" for k, v in _b["split_verification"].items() if v["ok"]}
pj = json.load(open("policy/approved_policy_v1.json")); capital = pj.pop("virtual_capital_inr"); pj.pop("supplement"); pj["authorized_strategy_versions"] = tuple(pj["authorized_strategy_versions"])
pol = RiskPolicy(**pj)
from v1 import stance
from types import SimpleNamespace as NS
import shutil
cfg = llm.LLMConfig(provider="nvidia", model=MODEL, backend="openai_compatible", max_calls_per_run="unlimited", max_total_tokens="unlimited", max_output_tokens=4096, timeout_s=300, min_interval_s=0)
bars_fn = lambda s_, d_: frames[s_]["Close"][frames[s_]["Close"].index <= d_]
_prov = {p["symbol"]: p for p in d.get("prov", [])}
bars_prov_fn = lambda s_: (_prov.get(s_) or {}).get("retrieval_finished_utc")   # original saved-bar retrieval time (v1_runs/real_50.pkl provenance); None -> "unknown"
if REPLAY:
    TAG = "replay_"; OUT = A + f"replay_cycle_out_{AS_OF}"; os.makedirs(OUT + "/replay_inputs", exist_ok=True)
    res = json.load(open(REPLAY + "/result.json")); sym = res["symbol"]; sd = os.path.join(REPLAY, "research")
    lin = json.load(open(os.path.join(sd, f"stancecheck_{sym}_{res['as_of']}.json")))["lineage"]; saved_out = lin["model_output"]
    ri = OUT + "/replay_inputs/research"; os.makedirs(ri, exist_ok=True)   # COPIES: the original artifacts stay immutable
    shutil.copy(os.path.join(sd, f"research_{sym}_{res['as_of']}.json"), os.path.join(ri, f"research_{sym}_{AS_OF}.json"))
    shutil.copy(os.path.join(sd, f"outcomes_{sym}_{res['as_of']}.jsonl"), os.path.join(ri, f"outcomes_{sym}_{AS_OF}.jsonl"))
    def rf(s_, d_):
        if s_ != sym: return {"status": "SOURCE_UNAVAILABLE", "recommendation": None, "error": "replay: no saved research for this symbol; no LLM call made", "missing_sources": ["research"]}
        return {"status": res["research_status"], "recommendation": res["recommendation"], "report_path": os.path.join(ri, f"research_{sym}_{AS_OF}.json"), "model": MODEL, "provider": "replay-of-saved-nvidia-run", "tokens": res.get("tokens"), "missing_sources": res.get("missing_sources"), "unsupported_numbers": res.get("unsupported_numbers"), "evidence_refs": [], "started_utc": res["cutoff_utc"], "finished_utc": res["cutoff_utc"]}
    _create = lambda model=None, messages=None, **kw: NS(choices=[NS(message=NS(content=json.dumps(saved_out)))], usage=NS(total_tokens=0))
    cf = lambda: NS(chat=NS(completions=NS(create=_create)))
    rcfg = {"provider": "replay", "model": MODEL, "prompt": "ta+sandbox-v1", "replay_of": REPLAY, "replay_note": "saved research cutoff " + res["cutoff_utc"] + " replayed at run_daily as_of " + AS_OF + "; saved extractor output returned instead of a new LLM call", "retrospective": True}
    pf = stance.make_stance_proposal_fn(cfg, llm.BudgetGuard(cfg), cf, bars_fn=bars_fn, bars_prov_fn=bars_prov_fn)
    OUTD = OUT
else:
    TAG = ""; OUTD = A + f"qual_cycle_out_{AS_OF}"
    proxy = FreeModelProxy(nvidia_keyfile(), MODEL, "unlimited", 4096, "unlimited", A + "llm_attempts_nvidia.db", timeout_s=300, rawlog_path=A + "nv_raw_cycle.jsonl", mode="nvidia", min_interval_s=1.6, max_prompt_chars=None)
    proxy.verify_free()
    rf = realwire.make_sandboxed_research_fn(proxy, OUTD + "/research", MODEL, provider="nvidia", max_output_tokens=4096, timeout_s=300, sandbox_timeout=1800, scratch_root=A + "scratch")
    pf = stance.make_stance_proposal_fn(cfg, llm.BudgetGuard(cfg), realwire.proxy_client_factory(proxy), bars_fn=bars_fn, bars_prov_fn=bars_prov_fn)
    rcfg = {"provider": "nvidia", "model": MODEL, "prompt": "ta+sandbox-v1", "retrospective": AS_OF < _dt.date.today().isoformat()}
db = A + f"{TAG}qual_cycle_{AS_OF}.db"
r = run_daily(db, AS_OF, frames, rows, pol, OUTD, research_fn=rf, proposal_fn=pf, research_config=rcfg,
              initial_cash=float(capital), supplement_df=sup_df, verified_overrides=ov, allow_synthetic_policy=False)
print(json.dumps({k: (v if k != "report" else "...") for k, v in r.items()}, default=str)[:3000])
