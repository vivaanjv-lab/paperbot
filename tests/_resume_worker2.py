"""Subprocess worker: real realwire research fn (fake sandboxed worker) inside run_daily. KILL=afterresearch:N dies AFTER the report and completion manifest are written but BEFORE run_daily stores the record (the observed gap)."""
import os, sys, signal, json; sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from v1.daily import run_daily
from v1 import realwire
from tests.test_daily_vs_evaluator import world4; from tests.test_daily_universe import POL, PROP, N
from tests.test_realwire import GOOD_DATA, NoProxy
db, outd, log, kill, model = sys.argv[1:6]; f, u = world4(); idx = f["X0.NS"].index; as_of = str(idx[N - 2].date()); cnt = [0]
rf0 = realwire.make_sandboxed_research_fn(NoProxy(), outd + "/rep", model, worker_fn="v1.workers.fakeresearch:research", sandbox_timeout=60, data_service=GOOD_DATA)
def rf(s, d):
    cnt[0] += 1; rec = rf0(s, d); open(log, "a").write(json.dumps([s, bool(rec.get("recovered_from_completion_manifest")), rec.get("finished_utc")]) + "\n")
    if kill == f"afterresearch:{cnt[0]}": os.kill(os.getpid(), signal.SIGKILL)
    return rec
r = run_daily(db, as_of, dict(f), u, POL, outd, allow_synthetic_policy=True, research_fn=rf, proposal_fn=lambda s_, d_, rec: {**PROP(s_, d_, rec), "source_research": rec["evidence_refs"][0]}, research_config={"provider": "test", "model": "fake", "budget": 0},
              reissue_interrupted=True, take_over_dead_lock=True)
print(json.dumps({"status": r["status"], "notes": r.get("notes")}, default=str))
