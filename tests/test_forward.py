import unittest, tempfile, os, json, sqlite3, datetime as dt
import pandas as pd
from v1 import forward as F
UTC = dt.timezone.utc; IST = F.IST
CSV = "Company Name,Industry,Symbol,Series,ISIN Code\n" + "".join(f"Co{i} Ltd.,Finance,S{i:02d}AA,EQ,INE{i:09d}\n" for i in range(50))
def bars(syms, as_of):
    idx = pd.bdate_range(end=as_of, periods=5); fr = {s: pd.DataFrame({"Open": 1.0, "High": 2.0, "Low": 0.5, "Close": 1.5, "Volume": 10.0}, index=idx) for s in syms}
    return fr, [{"symbol": s, "retrieval_finished_utc": "2026-11-29T00:00:00+00:00"} for s in syms]
def now_ist(s): return dt.datetime.fromisoformat(s).replace(tzinfo=IST).astimezone(UTC)
class Mode(unittest.TestCase):
    def test_weekend_default_is_friday_and_next_fill_is_monday(self):
        m, a = F.resolve_mode(None, False, now_ist("2026-11-29T01:00:00")); self.assertEqual((m, a), ("prospective", "2026-11-27"))
        self.assertEqual(F.chronology(a, "2026-11-28T19:30:00+00:00", m)["next_eligible_fill_session"], "2026-11-30")
        self.assertIn("NOT a research cutoff", F.chronology(a, "x", m)["note"]); self.assertEqual(F.chronology(a, "x", m)["next_session_open_utc"], "2026-11-30T03:45:00+00:00")
    def test_prospective_refuses_past_future_and_open_session(self):
        n = now_ist("2026-11-29T01:00:00")
        for bad in ("2026-11-26", "2026-11-30", "2026-11-29"):
            with self.assertRaises(F.ForwardRefused, msg=bad): F.resolve_mode(bad, False, n)
        n2 = now_ist("2026-11-27T11:00:00")   # session still open: latest CLOSED is Thursday
        self.assertEqual(F.resolve_mode(None, False, n2)[1], "2026-11-26")
        with self.assertRaises(F.ForwardRefused): F.resolve_mode("2026-11-27", False, n2)
    def test_historical_is_labelled_and_past_only(self):
        n = now_ist("2026-11-29T01:00:00"); m, a = F.resolve_mode("2026-11-26", True, n); self.assertEqual(m, "historical")
        self.assertIn("no forward commitment", F.chronology(a, "x", m)["note"])
        with self.assertRaises(F.ForwardRefused): F.resolve_mode("2026-11-30", True, n)
        with self.assertRaises(F.ForwardRefused): F.resolve_mode(None, True, n)
class Freeze(unittest.TestCase):
    def test_freeze_then_reuse_without_refetch_and_never_overwrite(self):
        r = tempfile.mkdtemp(); calls = []
        fu = lambda: CSV
        def fb(s, a): calls.append(1); return bars(s, a)
        f1, rows, prov, m, reused = F.freeze_inputs(r, "2026-11-27", "prospective", fu, fb, "2026-11-28T19:00:00+00:00"); self.assertFalse(reused); self.assertEqual(len(calls), 1)
        def boom(): raise AssertionError("must not refetch")
        f2, rows2, _, m2, reused2 = F.freeze_inputs(r, "2026-11-27", "prospective", boom, boom, "2026-11-29T05:00:00+00:00"); self.assertTrue(reused2)
        self.assertEqual(m2["price_inputs_frozen_utc"], "2026-11-28T19:00:00+00:00"); self.assertTrue(f1["S00AA.NS"].equals(f2["S00AA.NS"])); self.assertEqual(rows, rows2)
    def test_tamper_or_mismatch_fails_closed(self):
        r = tempfile.mkdtemp(); F.freeze_inputs(r, "2026-11-27", "prospective", lambda: CSV, bars, "2026-11-28T19:00:00+00:00")
        with self.assertRaises(F.ForwardRefused): F.freeze_inputs(r, "2026-11-26", "prospective", lambda: CSV, bars, "x")
        with self.assertRaises(F.ForwardRefused): F.freeze_inputs(r, "2026-11-27", "historical", lambda: CSV, bars, "x")
        p = r + "/inputs/bars/S00AA.NS.csv"; open(p, "a").write("tamper\n")
        with self.assertRaises(F.ForwardRefused): F.freeze_inputs(r, "2026-11-27", "prospective", lambda: CSV, bars, "x")
    def test_prospective_fails_closed_without_live_membership_historical_labels_old_list(self):
        def down(): raise OSError("net")
        with self.assertRaises(F.ForwardRefused): F.freeze_inputs(tempfile.mkdtemp(), "2026-11-27", "prospective", down, bars, "2026-11-28T19:00:00+00:00", bundled_universe=(CSV, "2026-11-28T00:00:00+00:00"))
        _, rows, _, m, _ = F.freeze_inputs(tempfile.mkdtemp(), "2026-11-26", "historical", down, bars, "2026-11-28T19:00:00+00:00", bundled_universe=(CSV, "2026-11-28T00:00:00+00:00"))
        self.assertIn("NOT validated", m["universe_note"]); self.assertEqual(rows[0]["snapshot_date"], "2026-11-28")   # dated by its own date, never the session date
class DryCopy(unittest.TestCase):
    def test_backup_copy_of_wal_db_leaves_source_untouched(self):
        d = tempfile.mkdtemp(); src = d + "/s.db"; c = sqlite3.connect(src); c.execute("PRAGMA journal_mode=WAL"); c.execute("create table t(x)"); c.execute("insert into t values(1)"); c.commit()
        dst = d + "/d.db"; self.assertTrue(F.dry_copy(src, dst)); k = sqlite3.connect(dst); k.execute("insert into t values(2)"); k.commit()
        self.assertEqual(c.execute("select count(*) from t").fetchone()[0], 1); self.assertEqual(k.execute("select count(*) from t").fetchone()[0], 2); self.assertFalse(F.dry_copy(d + "/none.db", d + "/x.db"))
class Window(unittest.TestCase):
    def test_monday_before_and_after_open(self):
        F.check_window(now_ist("2026-11-30T09:00:00"), "2026-11-27", "prospective")   # 09:00 < 09:10 deadline: allowed
        for t in ("2026-11-30T09:10:00", "2026-11-30T10:00:00"):
            with self.assertRaises(F.ForwardRefused, msg=t): F.check_window(now_ist(t), "2026-11-27", "prospective")
        F.check_window(now_ist("2026-11-30T10:00:00"), "2026-11-27", "historical")   # historical carries no forward commitment
    def test_long_run_crossing_the_open_discards_the_result(self):
        t = [now_ist("2026-11-30T09:00:00")]; d = tempfile.mkdtemp(); cap = d + "/c.json"
        def slow(*a): t[0] = now_ist("2026-11-30T09:20:00"); return {"status": "OK"}   # call starts before, finishes after the open
        g = F.guard(slow, "2026-11-27", lambda: t[0], cap)
        with self.assertRaises(F.ForwardRefused): g("X", "d")
        c = json.load(open(cap)); self.assertIn("first_call_started_utc", c); self.assertIn("last_call_finished_utc", c)   # actual start/finish recorded
        with self.assertRaises(F.ForwardRefused): g("X", "d")   # and any later call is refused before it starts
        ok = F.guard(lambda *a: 1, "2026-11-27", lambda: now_ist("2026-11-29T20:00:00")); self.assertEqual(ok(), 1)
    def test_finished_capture_is_never_recaptured_and_interrupted_one_resumes(self):
        d = tempfile.mkdtemp(); cap = d + "/c.json"; n = now_ist("2026-11-29T20:00:00")
        self.assertIsNone(F.capture_gate(cap, n)); c = F.capture_gate(cap, n); self.assertEqual(c["status"], "started")   # interrupted: resume, original start kept
        F.capture_finish(cap, now_ist("2026-11-29T20:30:00"))
        with self.assertRaises(F.ForwardRefused): F.capture_gate(cap, now_ist("2026-11-29T22:00:00"))   # later research cannot be labelled under the earlier freeze
    def test_chronology_binds_eligibility_to_deadline_not_invocation(self):
        c = F.chronology("2026-11-27", "2026-11-28T19:00:00+00:00", "prospective"); self.assertEqual(c["decision_deadline_utc"], "2026-11-30T03:40:00+00:00"); self.assertIsNone(c["research_finished_utc"])
class PrecommitAndPortfolio(unittest.TestCase):
    def _world(self):
        from tests.test_daily_vs_evaluator import world4; from tests.test_daily_universe import POL, RES, PROP, N
        f, u = world4(); return f, u, POL, RES, PROP, N
    def test_deadline_passing_after_last_model_call_before_commit_creates_no_new_decision(self):
        from v1.daily import run_daily
        f, u, POL, RES, PROP, N = self._world(); idx = f["X0.NS"].index; as_of = str(idx[N - 2].date()); clock = [now_ist("2026-11-29T20:00:00")]
        dl = lambda: F.decision_deadline("2026-11-27")
        def prop(*a): out = PROP(*a); clock[0] = now_ist("2026-11-30T09:30:00"); return out   # paused/resumed process: time advances past the open after the last model call
        d = tempfile.mkdtemp(); r = run_daily(d + "/a.db", as_of, dict(f), u, POL, d, allow_synthetic_policy=True, research_fn=RES, proposal_fn=prop, research_config={"provider": "t"}, precommit=lambda: clock[0] < dl())
        con = sqlite3.connect(d + "/a.db"); self.assertEqual(r["decisions"], []); self.assertEqual(con.execute("select count(*) from orders").fetchone()[0], 0); self.assertEqual(con.execute("select count(*) from intents").fetchone()[0], 0)
        self.assertTrue(any("withheld" in n for n in r["notes"]), r["notes"]); self.assertEqual(r["status"], "DONE")
        d2 = tempfile.mkdtemp(); clock[0] = now_ist("2026-11-29T20:00:00")   # control: deadline not reached at commit -> decisions are made
        r2 = run_daily(d2 + "/b.db", as_of, dict(f), u, POL, d2, allow_synthetic_policy=True, research_fn=RES, proposal_fn=PROP, research_config={"provider": "t"}, precommit=lambda: clock[0] < dl()); self.assertTrue(r2["decisions"])
    def test_two_sessions_share_one_default_portfolio_db_cash_and_holdings_carry_over(self):
        from v1.daily import run_daily
        r1, r2 = "v1_runs/forward/2026-11-27", "v1_runs/forward/2026-12-01"
        a, b = F.resolve_db(None, "prospective", r1), F.resolve_db(None, "prospective", r2); self.assertEqual(a, b)   # same authoritative DB across sessions
        self.assertNotEqual(F.resolve_db(None, "historical", "v1_runs/historical/x"), a); self.assertEqual(F.resolve_db("/q.db", "prospective", r1), "/q.db")
        f, u, POL, RES, PROP, N = self._world(); idx = f["X0.NS"].index; d = tempfile.mkdtemp(); db = os.path.join(d, os.path.basename(a))
        run_daily(db, str(idx[N - 2].date()), dict(f), u, POL, d + "/s1", allow_synthetic_policy=True, research_fn=RES, proposal_fn=PROP, research_config={"provider": "t"}, precommit=lambda: True)
        run_daily(db, str(idx[N - 1].date()), dict(f), u, POL, d + "/s2", allow_synthetic_policy=True)
        con = sqlite3.connect(db); led = con.execute("select kind, amount from cash_ledger").fetchall()
        self.assertEqual(sum(1 for k, _ in led if k == "INITIAL_SIMULATED_CAPITAL"), 1)   # capital initialised once, not reset per session
        pos = con.execute("select count(*) from positions").fetchone()[0]; self.assertGreater(pos, 0); self.assertEqual(con.execute("select count(*) from runs").fetchone()[0], 2)
        self.assertLess(sum(a_ for _, a_ in led), 1000000.0 + 1)   # cash spent on the fills of session 1 stays spent in session 2
if __name__ == "__main__": unittest.main()
