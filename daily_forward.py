"""FORWARD DAILY COMMAND (prepared, not scheduled). One V1 daily cycle from freshly acquired, then FROZEN, inputs.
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
if QUAL and EXEC: sys.exit("REFUSED: --qualification is a dry-run mode and cannot be combined with --execute")
try: MODE, AS_OF = F.resolve_mode(opt("--as-of"), HIST, now)
except F.ForwardRefused as e: sys.exit("REFUSED: " + str(e))
ROOT = f"v1_runs/forward/{AS_OF}" if MODE == "prospective" else f"v1_runs/historical/{AS_OF}_{stamp}"; os.makedirs(ROOT, exist_ok=True)
DB = F.resolve_db(opt("--db"), MODE, ROOT)
fetch_bars = lambda syms, as_of: data.fetch_daily(syms, "2025-01-01", str((pd.Timestamp(as_of) + pd.Timedelta(days=1)).date()), pause_s=1.0, retries=1)
bundled = (open("data/nifty50_list_raw_2026-11-28.csv").read(), "2026-11-28T00:00:00+00:00")
try: frames, rows, prov, man, reused = F.freeze_inputs(ROOT, AS_OF, MODE, universe.fetch_list, fetch_bars, now.isoformat(), bundled_universe=bundled)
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
QDIR = f"{ROOT}/qualification"
OUT = f"{ROOT}/out" if EXEC else (f"{QDIR}/out" if QUAL else f"{ROOT}/dryrun_{stamp}/out"); os.makedirs(OUT, exist_ok=True); CAP = f"{ROOT}/research_capture.json" if EXEC else (f"{QDIR}/research_capture.json" if QUAL else f"{ROOT}/dryrun_{stamp}/research_capture.json")
research_fn = proposal_fn = None; rcfg = None
if LIVE:
    if EXEC and MODE == "prospective":
        try: F.capture_gate(CAP, now)
        except F.ForwardRefused as e: sys.exit("REFUSED: " + str(e))
    from v1.keyconfig import nvidia_keyfile; from v1.llmproxy import FreeModelProxy
    MODEL = "nvidia/nemotron-3-ultra-550b-a55b"
    proxy = FreeModelProxy(nvidia_keyfile(), MODEL, "unlimited", 4096, "unlimited", "v1_runs/llm_attempts_nvidia.db", timeout_s=300, rawlog_path=(f"{QDIR}/nv_raw_{stamp}.jsonl" if QUAL else f"{ROOT}/nv_raw_{stamp}.jsonl"), mode="nvidia", min_interval_s=1.6, max_prompt_chars=None, throttle_retries=4); proxy.verify_free()
    cfg = llm.LLMConfig(provider="nvidia", model=MODEL, backend="openai_compatible", max_calls_per_run="unlimited", max_total_tokens="unlimited", max_output_tokens=4096, timeout_s=300, min_interval_s=0)
    research_fn = realwire.make_sandboxed_research_fn(proxy, OUT + "/research", MODEL, provider="nvidia", max_output_tokens=4096, timeout_s=300, sandbox_timeout=1800, scratch_root="v1_runs/scratch")
    _p = {p["symbol"]: p for p in prov}
    proposal_fn = stance.make_stance_proposal_fn(cfg, llm.BudgetGuard(cfg), realwire.proxy_client_factory(proxy), bars_fn=lambda s_, d_: frames[s_]["Close"][frames[s_]["Close"].index <= d_], bars_prov_fn=lambda s_: (_p.get(s_) or {}).get("retrieval_finished_utc"))
    if MODE == "prospective":
        _clk = lambda: dt.datetime.now(dt.timezone.utc); research_fn = F.guard(research_fn, AS_OF, _clk, CAP); proposal_fn = F.guard(proposal_fn, AS_OF, _clk, CAP)
    rcfg = {"provider": "nvidia", "model": MODEL, "prompt": "ta+sandbox-v1", "retrospective": MODE == "historical", "chronology": chron}
db, tmp = DB, None
resumed = False
if QUAL:
    try: db, resumed = F.qual_prepare(QDIR, DB, F.qual_binding(man, pj_full, MODEL if LIVE else None, (rcfg or {}).get("prompt"), MODE, AS_OF))
    except F.ForwardRefused as e: sys.exit("REFUSED: " + str(e))
    if LIVE: F.capture_attempt(CAP, now, os.getpid())
    notes.append(f"qualification dir {QDIR}: " + ("RESUMED the persistent qualification DB (completed stages are not repeated; interrupted read-only calls are re-issued as new recorded attempts)" if resumed else "created"))
elif not EXEC:
    tmp = tempfile.mkdtemp(); db = tmp + "/dry.db"; F.dry_copy(DB, db)
try:
    r = run_daily(db, AS_OF, frames, rows, pol, OUT, research_fn=research_fn, proposal_fn=proposal_fn, research_config=rcfg, initial_cash=float(capital), supplement_df=sup_df if len(sup_df) else None, verified_overrides=ov, unavailable=unavailable, allow_synthetic_policy=False, precommit=PRE, reissue_interrupted=QUAL, take_over_dead_lock=QUAL)
finally:
    if tmp: shutil.rmtree(tmp, ignore_errors=True)   # qualification mode keeps its DB (db is QDIR/qual.db, tmp is None)
if LIVE and MODE == "prospective": F.capture_finish(CAP, dt.datetime.now(dt.timezone.utc))
print(json.dumps({"mode": MODE, "execution": "EXECUTE" if EXEC else "DRY-RUN (nothing written to --db)", "as_of": AS_OF, "run_id": r["run_id"], "status": r["status"], "shortlist": r.get("shortlist"), "decisions": r.get("decisions"), "notes": notes + list(r.get("notes") or [])}, indent=1, default=str)[:5000])
