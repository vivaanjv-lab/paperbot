"""Atomic daily portfolio commit: crash injection at every phase boundary, retry-exactly-once, concurrent day guard, no LLM re-issue. SYNTHETIC data only."""
import os, sys, shutil, tempfile, unittest, sqlite3, threading
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from v1 import daily as D, records
from tests.test_daily_universe import world, N, POL, RES, PROP
LEDGER = ["cash_ledger", "positions", "intents", "risk_decisions", "orders", "fills", "valuations", "rejections", "portfolio_actions", "held_reviews", "run_reports"]
PHASES = ["before_commit_tx", "after_settle", "after_mark", "after_held", "after_entries", "after_valuation", "after_finish_before_commit"]
class Boom(Exception): pass
def snap(db):
    con = sqlite3.connect(db); out = {}
    if not os.path.exists(db) or not con.execute("SELECT 1 FROM sqlite_master WHERE name='runs'").fetchone(): return {}
    for t in LEDGER:
        cols = [c[1] for c in con.execute(f"PRAGMA table_info({t})") if not any(k in c[1] for k in ("ts", "utc", "created", "acquired"))]
        if not cols: continue
        out[t] = sorted(map(repr, con.execute(f"SELECT {','.join(cols)} FROM {t}").fetchall()))
    out["done_runs"] = sorted(r[0] for r in con.execute("SELECT run_id FROM runs WHERE status='DONE'"))
    con.close(); return out
def faulter(phase):
    def f(p):
        if p == phase: raise Boom(p)
    return f
class Base(unittest.TestCase):
    def setUp(self):
        self.f, self.u = world(); self.idx = self.f["X.NS"].index; self.calls = 0
        def res(s, d): self.calls += 1; return RES(s, d)
        self.res = res
    def day(self, db, d, k, **kw):
        a = str(self.idx[k].date())
        return D.run_daily(db, a, dict(self.f), self.u, POL, d, research_fn=self.res, proposal_fn=PROP, research_config={"provider": "test", "model": "fake", "budget": 0}, allow_synthetic_policy=True, **kw)
class CrashEveryPhase(Base):
    def check(self, prior_days, k):
        # clean reference
        dc = tempfile.mkdtemp(); dbc = dc + "/p.db"
        for kk in prior_days: self.day(dbc, dc, kk)
        self.day(dbc, dc, k); clean = snap(dbc); clean_calls = self.calls
        for ph in PHASES:
            self.calls = 0; d = tempfile.mkdtemp(); db = d + "/p.db"
            for kk in prior_days: self.day(db, d, kk)
            pre = snap(db); calls_pre = self.calls
            with self.assertRaises(Boom, msg=ph): self.day(db, d, k, _fault=faulter(ph))
            after = snap(db)
            if prior_days: self.assertEqual(after, pre, f"partial ledger day after crash at {ph}")
            else:
                for t in LEDGER[1:]: self.assertEqual(after[t], [], f"{t} not empty after crash at {ph}")
                self.assertEqual(after["done_runs"], []); self.assertEqual(len(after["cash_ledger"]), 1)
            self.day(db, d, k)                                   # retry
            self.assertEqual(snap(db), clean, f"retry after {ph} differs from clean run (effects not exactly once)")
            self.assertEqual(self.calls, clean_calls, f"LLM/research calls re-issued after crash at {ph}")
            r = self.day(db, d, k); self.assertEqual(r["status"], "ALREADY_DONE"); self.assertEqual(snap(db), clean)
    def test_entry_day(self): self.check([], N - 2)
    def test_settle_and_mark_day(self): self.check([N - 2], N - 1)
    def test_post_commit_crash_keeps_day_done_and_restores_report(self):
        d = tempfile.mkdtemp(); db = d + "/p.db"; self.day(db, d, N - 2)
        with self.assertRaises(Boom): self.day(db, d, N - 1, _fault=faulter("after_commit"))
        a = str(self.idx[N - 1].date()); rp = f"{d}/daily-{a}_report.md"
        self.assertTrue(snap(db)["done_runs"].count(f"daily-{a}") == 1)
        if os.path.exists(rp): os.remove(rp)
        r = self.day(db, d, N - 1); self.assertEqual(r["status"], "ALREADY_DONE"); self.assertTrue(os.path.exists(rp))
    def test_fills_and_cash_exactly_once(self):
        d = tempfile.mkdtemp(); db = d + "/p.db"; self.day(db, d, N - 2)
        with self.assertRaises(Boom): self.day(db, d, N - 1, _fault=faulter("after_valuation"))
        self.day(db, d, N - 1); self.day(db, d, N - 1)
        con = sqlite3.connect(db)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM fills").fetchone()[0], 1)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM cash_ledger WHERE kind='HYPOTHETICAL_BUY'").fetchone()[0], 1)
class Concurrency(Base):
    def test_live_lock_blocks_second_runner(self):
        d = tempfile.mkdtemp(); db = d + "/p.db"; a = str(self.idx[N - 2].date())
        entered, release = threading.Event(), threading.Event(); res = {}
        def slow(p):
            if p == "before_commit_tx": entered.set(); release.wait(10)
        t = threading.Thread(target=lambda: res.setdefault("a", self.day(db, d, N - 2, _fault=slow))); t.start(); entered.wait(10)
        with self.assertRaises(records.RunInProgress): self.day(db, d, N - 2)
        release.set(); t.join(); self.assertEqual(res["a"]["status"], "DONE")
        self.assertEqual(self.day(db, d, N - 2)["status"], "ALREADY_DONE")
        con = sqlite3.connect(db); self.assertEqual(con.execute("SELECT COUNT(*) FROM orders").fetchone()[0], con.execute("SELECT COUNT(DISTINCT order_id) FROM orders").fetchone()[0])
    def test_expired_lock_from_crashed_process_is_taken_over(self):
        d = tempfile.mkdtemp(); db = d + "/p.db"; a = str(self.idx[N - 2].date())
        self.day(db, d, N - 3)
        con = sqlite3.connect(db); records.init(con); con.execute("INSERT OR REPLACE INTO run_locks VALUES(?,?,?,?)", (f"daily-{a}", "dead:1", 1.0, 10)); con.commit(); con.close()
        self.assertEqual(self.day(db, d, N - 2)["status"], "DONE")
    def test_lock_lost_before_commit_aborts_without_effects(self):
        d = tempfile.mkdtemp(); db = d + "/p.db"; self.day(db, d, N - 3); pre = snap(db); a = str(self.idx[N - 2].date())
        def steal(p):
            if p == "before_commit_tx":
                c = sqlite3.connect(db); c.execute("UPDATE run_locks SET owner='thief' WHERE run_id=?", (f"daily-{a}",)); c.commit(); c.close()
        with self.assertRaises(records.RunInProgress): self.day(db, d, N - 2, _fault=steal)
        self.assertEqual(snap(db), pre)
    def test_two_threads_same_day_one_effect_set(self):
        d = tempfile.mkdtemp(); db = d + "/p.db"; self.day(db, d, N - 3); out = []
        def go():
            try: out.append(self.day(db, d, N - 2)["status"])
            except records.RunInProgress: out.append("BUSY")
        ts = [threading.Thread(target=go) for _ in range(2)]; [t.start() for t in ts]; [t.join() for t in ts]
        self.assertIn("DONE", out); self.assertEqual(self.day(db, d, N - 2)["status"], "ALREADY_DONE")
        con = sqlite3.connect(db); self.assertEqual(con.execute("SELECT COUNT(*) FROM intents WHERE intent_key LIKE '%BUY'").fetchone()[0], 1)
if __name__ == "__main__": unittest.main()

import numpy as np
from v1.portfolio import ShadowPortfolio
class NoLookahead(Base):
    def fills(self, mutate=None, k=N - 1):
        d = tempfile.mkdtemp(); db = d + "/p.db"; self.day(db, d, N - 2)
        if mutate:
            x = self.f["X.NS"].copy(); mutate(x); self.f["X.NS"] = x
        self.day(db, d, k)
        return sqlite3.connect(db).execute("SELECT order_id,fill_date,quantity,raw_open,fill_price,fee FROM fills").fetchall()
    def test_fill_day_close_high_low_volume_do_not_change_open_fill(self):
        base = self.fills(); self.assertEqual(len(base), 1)
        def m(x):
            i = N - 1; x.iloc[i, x.columns.get_loc("Close")] *= 1.9; x.iloc[i, x.columns.get_loc("High")] *= 2.5
            x.iloc[i, x.columns.get_loc("Low")] *= 0.2; x.iloc[i, x.columns.get_loc("Volume")] = 0     # even an internally invalid bar, same valid open
        self.assertEqual(self.fills(m), base)
    def test_missing_or_invalid_open_blocks_fill(self):
        for v in (float("nan"), 0.0, -5.0):
            self.assertEqual(self.fills(lambda x, v=v: x.iloc.__setitem__((N - 1, x.columns.get_loc("Open")), v)), [], v)
class Chronology(Base):
    def test_late_historical_day_after_later_committed_day_is_refused(self):
        d = tempfile.mkdtemp(); db = d + "/p.db"; self.day(db, d, N - 3); self.day(db, d, N - 1); pre = snap(db)
        with self.assertRaises(records.StaleDay): self.day(db, d, N - 2)
        self.assertEqual(snap(db), pre)
        self.assertEqual(self.day(db, d, N - 1)["status"], "ALREADY_DONE")   # same-day idempotent still fine
    def test_in_order_gap_days_allowed(self):
        d = tempfile.mkdtemp(); db = d + "/p.db"; self.day(db, d, N - 3); self.assertEqual(self.day(db, d, N - 1)["status"], "DONE")
    def test_concurrent_different_days_never_commit_out_of_order(self):
        d = tempfile.mkdtemp(); db = d + "/p.db"; self.day(db, d, N - 4); out = {}
        def go(k):
            try: out[k] = self.day(db, d, k)["status"]
            except records.StaleDay: out[k] = "STALE"
            except records.RunInProgress: out[k] = "BUSY"
        ts = [threading.Thread(target=go, args=(k,)) for k in (N - 3, N - 2, N - 1)]; [t.start() for t in ts]; [t.join() for t in ts]
        con = sqlite3.connect(db); done = [r[0] for r in con.execute("SELECT r.as_of FROM run_commits c JOIN runs r ON r.run_id=c.run_id ORDER BY c.seq")]
        self.assertEqual(done, sorted(done), "runs committed out of chronological order")
        self.assertEqual(len(done), len(set(done)))
        self.assertEqual(con.execute("SELECT COUNT(*) FROM cash_ledger WHERE kind='HYPOTHETICAL_BUY'").fetchone()[0], con.execute("SELECT COUNT(*) FROM fills WHERE side='BUY'").fetchone()[0])
class DirectFillBypass(Base):
    def test_direct_fill_without_qualified_context_refused_outside_test_mode(self):
        from unittest import mock
        d = tempfile.mkdtemp(); db = d + "/p.db"; self.day(db, d, N - 2); sp = ShadowPortfolio(db, 100000)
        key = sp.con.execute("SELECT order_id FROM orders WHERE status='PENDING'").fetchone()[0]
        with mock.patch.dict(os.environ, {"V1_TEST_FIXTURES": "0"}):
            with self.assertRaises(PermissionError): sp.fill(key, "2026-01-01", 100.0, 0, 0)
        self.assertEqual(sp.con.execute("SELECT status FROM orders WHERE order_id=?", (key,)).fetchone()[0], "PENDING")
