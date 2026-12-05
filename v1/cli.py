"""Runnable CLI for ONE daily run: python -m v1.cli daily ...
DEFAULT IS DRY-RUN: the portfolio DB is copied to a temp file, the day is run there and discarded. --execute is required to write the real DB.
No network and no provider call by default: bars/universe come from local files; LLM is off unless --enable-llm AND a complete --llm-config AND --key-file are given.
Policy comes from --policy-json only; without it the risk policy is unset and the governor rejects every order. No broker code exists here."""
import os, argparse, json, os, shutil, sys, tempfile
import pandas as pd
from .policy import RiskPolicy
from .llm import LLMConfig, BudgetGuard, make_proposal_fn, make_research_fn
from . import daily as D

def load_inputs(universe_csv, bars_dir):
    u = pd.read_csv(universe_csv); rows = u.to_dict("records")
    frames, unavailable = {}, []
    for r in rows:
        p = os.path.join(bars_dir, r["yahoo_symbol"] + ".csv")
        if os.path.exists(p): frames[r["yahoo_symbol"]] = pd.read_csv(p, index_col=0, parse_dates=True)
        else: unavailable.append(r["yahoo_symbol"])
    return rows, frames, unavailable

def main(argv=None, client_factory=None, research_runner=None):
    ap = argparse.ArgumentParser(prog="v1.cli"); sub = ap.add_subparsers(dest="cmd", required=True); d = sub.add_parser("daily")
    d.add_argument("--db", required=True); d.add_argument("--as-of", required=True); d.add_argument("--universe-csv", required=True); d.add_argument("--bars-dir", required=True)
    d.add_argument("--out-dir", required=True); d.add_argument("--policy-json"); d.add_argument("--llm-config"); d.add_argument("--key-file"); d.add_argument("--memory-dir")
    d.add_argument("--enable-llm", action="store_true"); d.add_argument("--allow-real-calls", action="store_true", help="separate opt-in needed for any REAL provider call (in addition to --execute and --enable-llm)"); d.add_argument("--execute", action="store_true", help="write the real DB (default: dry-run on a temp copy)")
    a = ap.parse_args(argv)
    rows, frames, unavailable = load_inputs(a.universe_csv, a.bars_dir)
    _pj = json.load(open(a.policy_json)) if a.policy_json else {}
    capital = _pj.pop("virtual_capital_inr", None); _pj.pop("supplement", None)   # capital is explicit per run: never a quiet default
    pol = RiskPolicy(**{k: (tuple(v) if k == "authorized_strategy_versions" else v) for k, v in _pj.items() if k != "synthetic"}) if a.policy_json else RiskPolicy()
    if pol.approved_by_user_at and capital is None: raise SystemExit("approved policy must carry virtual_capital_inr: capital is never a quiet default")
    usable, why = pol.activation_state()
    research_fn = proposal_fn = None; rcfg = None; llm_note = "LLM off (default)"
    if a.enable_llm and not a.execute: llm_note = "LLM REFUSED: dry-run never calls a provider; real calls need --execute --enable-llm --allow-real-calls"
    elif a.enable_llm and (client_factory is None or research_runner is None) and not a.allow_real_calls: llm_note = "LLM REFUSED: real provider calls need the separate --allow-real-calls opt-in"
    elif a.enable_llm:
        cfg = LLMConfig(**json.load(open(a.llm_config))) if a.llm_config else LLMConfig()
        if cfg.problems() or not (a.key_file or client_factory) or not a.memory_dir:
            llm_note = f"LLM REFUSED: config problems {cfg.problems()}, key_file={'set' if a.key_file else 'unset'}, memory_dir={'set' if a.memory_dir else 'unset'}; research/proposals not run"
        else:
            guard = BudgetGuard(cfg); rcfg = {"provider": cfg.provider, "model": cfg.model, "budget": cfg.as_record()}
            def cf():
                if client_factory: return client_factory()
                from openai import OpenAI
                return OpenAI(api_key=open(a.key_file).read().strip(), base_url=cfg.backend, timeout=cfg.timeout_s, max_retries=0)
            if research_runner is None:
                from .research import tradingagents_research as research_runner
            research_fn = make_research_fn(cfg, guard, research_runner, keyfile=a.key_file, out_dir=a.out_dir + "/research", memory_dir=a.memory_dir)
            proposal_fn = make_proposal_fn(cfg, guard, cf); llm_note = "LLM enabled with budget " + json.dumps(cfg.as_record())
    db, tmp = a.db, None
    if not a.execute:
        tmp = tempfile.mkdtemp(); db = tmp + "/dry.db"
        if os.path.exists(a.db): shutil.copy(a.db, db)
    try:
        r = D.run_daily(db, a.as_of, frames, rows, pol, a.out_dir, research_fn=research_fn, proposal_fn=proposal_fn, unavailable=unavailable, research_config=rcfg, **({"initial_cash": float(capital)} if capital is not None else {}))
    finally:
        if tmp: shutil.rmtree(tmp, ignore_errors=True)
    out = {"mode": "EXECUTE" if a.execute else "DRY-RUN (nothing written to the real DB)", "run_id": r["run_id"], "status": r["status"], "policy_usable": usable, "policy_note": why, "llm": llm_note,
           "shortlist": r.get("shortlist"), "decisions": r.get("decisions"), "notes": r.get("notes")}
    print(json.dumps(out, indent=2, default=str)); return 0
if __name__ == "__main__": sys.exit(main())
