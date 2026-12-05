import unittest, tempfile, os, sys, json, sqlite3, shutil, hashlib, subprocess
from v1 import forward as F, records
APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
def sha(p): return hashlib.sha256(open(p, "rb").read()).hexdigest()
def worker(db, outd, log, kill="none", reissue="1"):
    return subprocess.run([sys.executable, "-W", "ignore", os.path.join(APP, "tests", "_resume_worker.py"), db, outd, log, kill, reissue], cwd=APP, capture_output=True, text=True, timeout=600)
def calls(log): return [tuple(json.loads(l)) for l in open(log)] if os.path.exists(log) else []
def q(db, sql): return sqlite3.connect(db).execute(sql).fetchall()
class RealKillResume(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.db = self.d + "/qual.db"; self.log = self.d + "/calls.log"; self.out = self.d + "/out"
        self.ctrl = tempfile.mkdtemp(); c = worker(self.ctrl + "/c.db", self.ctrl + "/o", self.ctrl + "/l", "none", "0"); self.assertEqual(c.returncode, 0, c.stderr[-800:])
        self.c_calls = calls(self.ctrl + "/l"); self.assertGreaterEqual(len([c for c in self.c_calls if c[0] == "research"]), 2)
        self.c_orders = q(self.ctrl + "/c.db", "select count(*) from orders")[0][0]; self.c_fills = q(self.ctrl + "/c.db", "select count(*) from fills")[0][0]
    def _check_final(self):
        self.assertEqual(q(self.db, "select status from runs"), [("DONE",)])
        self.assertEqual(q(self.db, "select count(*) from cash_ledger where kind='INITIAL_SIMULATED_CAPITAL'")[0][0], 1)
        self.assertEqual((q(self.db, "select count(*) from orders")[0][0], q(self.db, "select count(*) from fills")[0][0]), (self.c_orders, self.c_fills))   # same simulated orders as an uninterrupted run, none duplicated
    def test_kill_during_second_research_reissues_only_that_call(self):
        r = worker(self.db, self.out, self.log, "research:2"); self.assertEqual(r.returncode, -9)
        self.assertEqual(q(self.db, "select status from llm_calls where call_id like '%:research' order by started_utc"), [("DONE",), ("STARTED",)])
        n1 = len(calls(self.log)); r = worker(self.db, self.out, self.log, "none"); self.assertEqual(r.returncode, 0, r.stderr[-800:])
        after = calls(self.log)[n1:]; first = self.c_calls[0]
        self.assertNotIn(first, after)   # the completed first research was NOT repeated
        self.assertEqual(sum(1 for c in after if c[0] == "research"), len([c for c in self.c_calls if c[0] == "research"]) - 1)   # only the interrupted one and the rest
        a = q(self.db, "select call_id, attempt, status, started_utc from llm_call_attempts"); self.assertEqual(len(a), 1); self.assertEqual(a[0][2], "INTERRUPTED"); self.assertIn("re-issued as attempt 2", r.stdout)
        self._check_final()
    def test_kill_between_research_and_proposal_keeps_research_reissues_proposal(self):
        r = worker(self.db, self.out, self.log, "proposal:1"); self.assertEqual(r.returncode, -9); n1 = len(calls(self.log))
        r = worker(self.db, self.out, self.log, "none"); self.assertEqual(r.returncode, 0, r.stderr[-800:]); after = calls(self.log)[n1:]
        self.assertNotIn(self.c_calls[0], after)   # first research (stored) not repeated
        self.assertEqual(after[0][0], "proposal")   # the interrupted proposal is the first thing re-issued
        self.assertTrue(q(self.db, "select call_id from llm_call_attempts")[0][0].endswith(":proposal"))
        self.assertEqual(len(q(self.db, "select * from llm_call_attempts")), 1); self._check_final()
    def test_kill_before_commit_rerun_makes_no_model_calls_and_no_duplicate_orders(self):
        r = worker(self.db, self.out, self.log, "commit"); self.assertEqual(r.returncode, -9); n1 = len(calls(self.log))
        self.assertEqual(q(self.db, "select count(*) from orders")[0][0], 0)   # nothing committed before the kill
        r = worker(self.db, self.out, self.log, "none"); self.assertEqual(r.returncode, 0, r.stderr[-800:]); self.assertEqual(calls(self.log)[n1:], [])   # zero repeated research/proposal calls
        self.assertEqual(q(self.db, "select count(*) from llm_call_attempts")[0][0], 0); self._check_final()
    def test_default_mode_still_skips_interrupted_call_as_ambiguous(self):
        r = worker(self.db, self.out, self.log, "research:2", "0"); self.assertEqual(r.returncode, -9)
        con = sqlite3.connect(self.db); con.execute("DELETE FROM run_locks"); con.commit(); con.close()   # (lease is live; default mode never takes over a lock)
        r = worker(self.db, self.out, self.log, "none", "0"); self.assertEqual(r.returncode, 0, r.stderr[-800:]); self.assertIn("ambiguous after interruption", r.stdout)
        self.assertEqual(q(self.db, "select count(*) from llm_call_attempts")[0][0], 0)
    def test_default_mode_refuses_live_lease_of_dead_owner_but_opt_in_takes_over(self):
        worker(self.db, self.out, self.log, "research:2", "0")
        r = worker(self.db, self.out, self.log, "none", "0"); self.assertNotEqual(r.returncode, 0); self.assertIn("RunInProgress", r.stderr)   # unchanged default
        r = worker(self.db, self.out, self.log, "none", "1"); self.assertEqual(r.returncode, 0, r.stderr[-800:])
class Binding(unittest.TestCase):
    def test_binding_mismatch_fails_closed_and_portfolio_db_untouched(self):
        d = tempfile.mkdtemp(); port = d + "/portfolio.db"; c = sqlite3.connect(port); c.execute("create table t(x)"); c.execute("insert into t values(1)"); c.commit(); c.close(); h0 = sha(port)
        b = F.qual_binding({"m": 1}, {"p": 1}, "model-a", "prompt-1", "prospective", "2026-11-27")
        qdb, resumed = F.qual_prepare(d + "/qual", port, b); self.assertFalse(resumed); self.assertTrue(os.path.exists(qdb))
        qdb2, resumed2 = F.qual_prepare(d + "/qual", port, b); self.assertTrue(resumed2); self.assertEqual(qdb, qdb2)
        for bad in (F.qual_binding({"m": 2}, {"p": 1}, "model-a", "prompt-1", "prospective", "2026-11-27"), F.qual_binding({"m": 1}, {"p": 2}, "model-a", "prompt-1", "prospective", "2026-11-27"),
                    F.qual_binding({"m": 1}, {"p": 1}, "model-b", "prompt-1", "prospective", "2026-11-27"), F.qual_binding({"m": 1}, {"p": 1}, "model-a", "prompt-2", "prospective", "2026-11-27")):
            with self.assertRaises(F.ForwardRefused): F.qual_prepare(d + "/qual", port, bad)
        self.assertEqual(sha(port), h0)   # the authoritative portfolio DB was only read
        os.remove(d + "/qual/binding.json")
        with self.assertRaises(F.ForwardRefused): F.qual_prepare(d + "/qual", port, b)
    def test_absent_portfolio_gives_fresh_qualification_db_and_attempt_log_keeps_original_times(self):
        d = tempfile.mkdtemp(); qdb, _ = F.qual_prepare(d + "/q", d + "/none.db", F.qual_binding({}, {}, "m", "p", "prospective", "2026-11-27")); self.assertFalse(os.path.exists(d + "/none.db"))
        con = sqlite3.connect(qdb); records.init(con); con.execute("INSERT INTO llm_calls VALUES('c','r','S','research','STARTED','T0',NULL,NULL)")
        self.assertEqual(records.start_call(con, "c", "r", "S", "research"), 2); self.assertEqual(records.start_call(con, "c", "r", "S", "research"), 3)
        self.assertEqual(con.execute("select attempt, started_utc, status from llm_call_attempts order by attempt").fetchone(), (1, "T0", "INTERRUPTED"))   # original start preserved
    def test_capture_attempts_append_and_keep_first_start(self):
        import datetime as dt; d = tempfile.mkdtemp(); p = d + "/c.json"; t = dt.datetime(2026, 11, 28, tzinfo=dt.timezone.utc)
        F._cap(p, "call_started_utc", t); F.capture_attempt(p, t, 1); F.capture_attempt(p, t + dt.timedelta(hours=1), 2); c = json.load(open(p))
        self.assertEqual(c["first_call_started_utc"], t.isoformat()); self.assertEqual([a["pid"] for a in c["attempts"]], [1, 2])
class CompletionManifestRecovery(unittest.TestCase):
    def _w(self, db, out, log, kill="none", model="fake:free"):
        return subprocess.run([sys.executable, "-W", "ignore", os.path.join(APP, "tests", "_resume_worker2.py"), db, out, log, kill, model], cwd=APP, capture_output=True, text=True, timeout=600)
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.db = self.d + "/q.db"; self.out = self.d + "/o"; self.log = self.d + "/l"
        c = tempfile.mkdtemp(); r = self._w(c + "/c.db", c + "/o", c + "/l"); self.assertEqual(r.returncode, 0, r.stderr[-600:]); self.c_orders = q(c + "/c.db", "select count(*) from orders")[0][0]
    def _kill_in_gap(self):
        r = self._w(self.db, self.out, self.log, "afterresearch:1"); self.assertEqual(r.returncode, -9)
        self.assertEqual(q(self.db, "select count(*) from research_runs")[0][0], 0)   # the DB row was never written: the observed gap
        first = json.loads(open(self.log).readline()); sym = first[0]; return sym, first[2]
    def test_completed_report_is_recovered_not_redone_and_keeps_original_times(self):
        sym, fin = self._kill_in_gap(); self.assertTrue(any(f.startswith(f"completion_{sym}_") for f in os.listdir(self.out + "/rep")))
        r = self._w(self.db, self.out, self.log); self.assertEqual(r.returncode, 0, r.stderr[-600:])
        second = [json.loads(l) for l in open(self.log)][1]; self.assertEqual(second[0], sym); self.assertTrue(second[1]); self.assertEqual(second[2], fin)   # recovered, original finish time
        self.assertEqual(q(self.db, f"select finished_utc from research_runs where symbol='{sym}'")[0][0], fin)
        self.assertIn("RECOVERED from a verified completion manifest", r.stdout); self.assertEqual(q(self.db, "select count(*) from llm_call_attempts")[0][0], 1)   # the interrupted attempt is still recorded
        self.assertEqual(q(self.db, "select status from runs"), [("DONE",)]); self.assertEqual(q(self.db, "select count(*) from orders")[0][0], self.c_orders)
    def test_tampered_report_is_not_adopted_and_is_kept_aside(self):
        sym, fin = self._kill_in_gap(); rp = [f for f in os.listdir(self.out + "/rep") if f.startswith(f"research_{sym}_")][0]
        with open(self.out + "/rep/" + rp, "a") as f: f.write(" ")
        r = self._w(self.db, self.out, self.log); self.assertEqual(r.returncode, 0, r.stderr[-600:]); second = [json.loads(l) for l in open(self.log)][1]; self.assertFalse(second[1])   # re-run, not recovered
        self.assertTrue(any(".rejected_" in f for f in os.listdir(self.out + "/rep")))
    def test_identity_mismatch_model_changed_is_not_adopted(self):
        self._kill_in_gap(); r = self._w(self.db, self.out, self.log, "none", "other:model"); self.assertEqual(r.returncode, 0, r.stderr[-600:])
        second = [json.loads(l) for l in open(self.log)]; self.assertTrue(all(not x[1] for x in second[1:]))   # nothing recovered under a different model
        self.assertTrue(any(".rejected_" in f for f in os.listdir(self.out + "/rep")))
if __name__ == "__main__": unittest.main()
