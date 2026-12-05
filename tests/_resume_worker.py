"""Subprocess worker for test_resume: one run_daily on the synthetic world against a qualification DB. KILL=research:N|proposal:N|commit makes the process SIGKILL itself at that point (a real process kill)."""
import os, sys, signal, json; sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from v1.daily import run_daily
from tests.test_daily_vs_evaluator import world4; from tests.test_daily_universe import POL, RES, PROP, N
db, outd, log, kill, reissue = sys.argv[1:6]; f, u = world4(); idx = f["X0.NS"].index; as_of = str(idx[N - 2].date()); cnt = {"research": 0, "proposal": 0}
def die(): os.kill(os.getpid(), signal.SIGKILL)
def wrap(kind, fn):
    def g(*a):
        cnt[kind] += 1; open(log, "a").write(json.dumps([kind, a[0]]) + "\n")
        if kill == f"{kind}:{cnt[kind]}": die()
        return fn(*a)
    return g
fault = (lambda ph: die() if (kill == "commit" and ph == "before_commit_tx") else None)
r = run_daily(db, as_of, dict(f), u, POL, outd, allow_synthetic_policy=True, research_fn=wrap("research", RES), proposal_fn=wrap("proposal", PROP), research_config={"provider": "t"},
              _fault=fault, reissue_interrupted=reissue == "1", take_over_dead_lock=reissue == "1")
print(json.dumps({"status": r["status"], "notes": r.get("notes")}, default=str))
