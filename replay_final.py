"""OFFLINE REPLAY (not live research, not a forward run). Replays the persisted stages of the live dry-run for 2026-11-27 from bundled frozen inputs and recorded model outputs: no network, no LLM, no key. Usage: python -W ignore replay_final.py --qualification
[derived from] FORWARD DAILY COMMAND (prepared, not scheduled). One V1 daily cycle from freshly acquired, then FROZEN, inputs.
  python -W ignore daily_forward.py [--db PATH] [--execute] [--live-research]                      # prospective: as_of = latest CLOSED official NSE session
  python -W ignore daily_forward.py --historical-qualification --as-of YYYY-MM-DD [...]            # past session, labelled qualification, NO forward commitment
Prospective mode refuses any --as-of that is not the latest closed session (past, still-open or future). Current Nifty 50 membership must be fetched live or the command fails closed.
Inputs are frozen once under v1_runs/forward/<as_of>/inputs (exclusive create, hash manifest). A rerun reuses the matching frozen snapshot or fails closed; frozen inputs are never overwritten.
Chronology: price inputs are frozen at price_inputs_frozen_utc (NOT a research cutoff). Live research records its own started/finished times in research_capture.json. Prospective research/decisions are refused once the next eligible session's open (09:15 IST) minus a 5 min staging margin is reached, before or during a run (a call finishing after it is discarded). A finished capture is never re-captured: reruns reuse the frozen artifacts or refuse new live research. Fills only at the next eligible open.
Default is DRY-RUN: a consistent SQLite-backup copy of the portfolio DB, outputs in a separate dryrun_<stamp> directory (the --execute output directory is never touched). Research is OFF unless --live-research (needs env NVIDIA_API_KEY_FILE; no artificial call/token budget).
--execute writes --db: default v1_runs/forward_portfolio.db, the single persistent simulated portfolio shared by every session (cash and holdings carry over; only inputs/outputs are per-session). Hypothetical simulated orders only; there is NO broker and no real or paper-broker order. Recurring activation is not set up."""
import sys, os, json, shutil, tempfile, datetime as dt; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pandas as pd
from v1 import universe, data, llm, realwire, stance, forward as F
from v1.daily import run_daily; from v1.policy import RiskPolicy
argv = sys.argv[1:]; opt = lambda k, d=None: argv[argv.index(k) + 1] if k in argv else d
now = dt.datetime.now(dt.timezone.utc); stamp = now.strftime("%Y%m%dT%H%M%SZ")
EXEC, LIVE, HIST = "--execute" in argv, "--live-research" in argv, "--historical-qualification" in argv
QUAL = "--qualification" in argv   # durable dry-run: persistent qualification dir under ROOT; reruns resume it
if True: QUAL = True
if QUAL and EXEC: sys.exit("REFUSED: --qualification is a dry-run mode and cannot be combined with --execute")
MODE, AS_OF = "prospective", "2026-11-27"   # REPLAY IDENTITY: pinned to the frozen session; never resolves "latest session" and never refreshes data
ROOT = "v1_runs/replay_run"; os.makedirs(ROOT, exist_ok=True)
if not os.path.exists(ROOT + "/inputs/manifest.json"): shutil.copytree("replay_inputs/frozen_inputs", ROOT + "/inputs")   # bundled frozen inputs (hash-verified by freeze_inputs); never fetched
DB = F.resolve_db(opt("--db"), MODE, ROOT)
def _no_net(*a, **k): raise RuntimeError("REPLAY is offline: no data fetch is allowed")
fetch_bars = _no_net
bundled = (open("data/nifty50_list_raw_2026-11-28.csv").read(), "2026-11-28T00:00:00+00:00")
try: frames, rows, prov, man, reused = F.freeze_inputs(ROOT, AS_OF, MODE, _no_net, fetch_bars, now.isoformat(), bundled_universe=bundled)
except F.ForwardRefused as e: sys.exit("REFUSED: " + str(e))
chron = F.chronology(AS_OF, man["price_inputs_frozen_utc"], MODE)
if MODE == "prospective" and (LIVE or EXEC):
    try: F.check_window(now, AS_OF, MODE)
    except F.ForwardRefused as e: sys.exit("REFUSED: " + str(e))
notes = [f"invocation {now.isoformat()} mode {MODE} {'EXECUTE' if EXEC else 'DRY-RUN'} research {'LIVE' if LIVE else 'OFF'}", "inputs " + ("REUSED from the frozen snapshot" if reused else "FROZEN now"), f"universe: {man['universe_source']}" + (f" ({man['universe_note']})" if man.get("universe_note") else ""), "chronology: " + json.dumps(chron) + ("; research OFF: this run makes no decisions and records no research timing" if not LIVE else "")]
syms = [r["yahoo_symbol"] for r in rows]; unavailable = [s for s in syms if s not in frames]; notes.append(f"bars {len(frames)}/{len(syms)}; unavailable {unavailable}")
bundle = json.load(open("data/supplement_bundle.json")); sup_df = pd.DataFrame(bundle["supplement_rows"])
ov = {(k.split(":")[0], k.split(":")[1]): "NSE bhavcopy verify_split (data/supplement_bundle.json)" for k, v in bundle["split_verification"].items() if v["ok"]}
pj = json.load(open("policy/approved_policy_v1.json")); pj_full = dict(pj); capital = pj.pop("virtual_capital_inr"); pj.pop("supplement"); pj["authorized_strategy_versions"] = tuple(pj["authorized_strategy_versions"]); pol = RiskPolicy(**pj)
PRE = (lambda: dt.datetime.now(dt.timezone.utc) < F.decision_deadline(AS_OF)) if MODE == "prospective" else None   # evaluated inside run_daily's commit transaction before any new intent is written
QDIR = "v1_runs/replay_qualification"
OUT = f"{ROOT}/out" if EXEC else (f"{QDIR}/out" if QUAL else f"{ROOT}/dryrun_{stamp}/out"); os.makedirs(OUT, exist_ok=True); CAP = None
research_fn = proposal_fn = None; rcfg = None
# ===== REPLAY (no network, no LLM, no key): research records and recorded model OUTPUTS are read from replay_inputs/replay_data.json (persisted stages of the live dry-run). NOT the observed live final state. =====
from types import SimpleNamespace as NS
RD = json.load(open("replay_inputs/replay_data.json")); MODEL = None
research_fn = lambda s_, d_: dict(RD["records"][s_])
def _create(model, messages, **kw):
    sym = [l for l in messages[1]["content"].splitlines() if l.startswith("research_id:")][0].split(":")[-1].strip()
    return NS(choices=[NS(message=NS(content=json.dumps(RD["model_outputs"][sym])))], usage=NS(total_tokens=0))
cfg = llm.LLMConfig(provider="nvidia", model="REPLAY-RECORDED-OUTPUT", backend="openai_compatible", max_calls_per_run="unlimited", max_total_tokens="unlimited", max_output_tokens=4096, timeout_s=300, min_interval_s=0)
_p = {p["symbol"]: p for p in prov}
proposal_fn = stance.make_stance_proposal_fn(cfg, llm.BudgetGuard(cfg), lambda: NS(chat=NS(completions=NS(create=_create))), bars_fn=lambda s_, d_: frames[s_]["Close"][frames[s_]["Close"].index <= d_], bars_prov_fn=lambda s_: (_p.get(s_) or {}).get("retrieval_finished_utc"))
rcfg = {"provider": "REPLAY", "model": "REPLAY-RECORDED-OUTPUT", "prompt": "ta+sandbox-v1", "retrospective": False, "chronology": chron}
db, tmp = DB, None
resumed = False
if QUAL:
    try: db, resumed = F.qual_prepare(QDIR, DB, F.qual_binding(man, pj_full, "REPLAY", (rcfg or {}).get("prompt"), MODE, AS_OF))
    except F.ForwardRefused as e: sys.exit("REFUSED: " + str(e))
    notes.append(f"qualification dir {QDIR}: " + ("RESUMED the persistent qualification DB (completed stages are not repeated; interrupted read-only calls are re-issued as new recorded attempts)" if resumed else "created"))
elif not EXEC:
    tmp = tempfile.mkdtemp(); db = tmp + "/dry.db"; F.dry_copy(DB, db)
try:
    r = run_daily(db, AS_OF, frames, rows, pol, OUT, research_fn=research_fn, proposal_fn=proposal_fn, research_config=rcfg, initial_cash=float(capital), supplement_df=sup_df if len(sup_df) else None, verified_overrides=ov, unavailable=unavailable, allow_synthetic_policy=False, precommit=PRE, reissue_interrupted=QUAL, take_over_dead_lock=QUAL)
finally:
    if tmp: shutil.rmtree(tmp, ignore_errors=True)   # qualification mode keeps its DB (db is QDIR/qual.db, tmp is None)
if False: F.capture_finish(CAP, dt.datetime.now(dt.timezone.utc))
print(json.dumps({"mode": MODE, "execution": "REPLAY (no LLM/network; recorded stage outputs; NOT the observed live final state)", "as_of": AS_OF, "run_id": r["run_id"], "status": r["status"], "shortlist": r.get("shortlist"), "decisions": r.get("decisions"), "notes": notes + list(r.get("notes") or [])}, indent=1, default=str)[:5000])
