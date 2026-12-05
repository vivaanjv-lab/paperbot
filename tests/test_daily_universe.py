import os, sys, tempfile, unittest, sqlite3
import numpy as np, pandas as pd
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from v1.daily import run_daily
from v1.policy import RiskPolicy
from v1 import universe
from tests.test_risk_portfolio import SYN
from tests.test_screening_strategy import frame
POL = RiskPolicy(**{**SYN.__dict__, "max_per_stock_pct": 25, "max_total_exposure_pct": 90, "max_sector_pct": 90, "max_positions": 5, "stale_price_max_sessions": 3,
                    "authorized_strategy_versions": ("sma_crossover@v1",)})
N = 301
def crafted(n=N):
    idx = frame(n=n).index; dd, dp, up, jp = 12, -0.02, 3, 0.2
    nb = (n - 1) - dd - up; c = list(100 * 1.003 ** np.arange(nb))
    for _ in range(dd): c.append(c[-1] * (1 + dp))
    for _ in range(up): c.append(c[-1] * (1 + jp))
    c.append(c[-1] * 1.01); c = np.array(c)   # bar N-1 is the NEXT session (fill day)
    return pd.DataFrame({"Open": c * 0.999, "High": c * 1.002, "Low": c * 0.997, "Close": c, "Volume": 1e6, "Stock Splits": 0.0}, index=idx)
def world():
    f = {"X.NS": crafted()}
    for i in range(6): f[f"N{i}.NS"] = frame(n=N, seed=50 + i, drift=-0.0005, start="2025-01-01")
    uni = [{"yahoo_symbol": s, "sector": "SEC" + str(i % 2), "symbol": s[:-3]} for i, s in enumerate(f)]
    return f, uni
RES = lambda s, d: {"status": "OK", "recommendation": "Buy", "report_path": "r.json", "model": "fake-test-model", "provider": "test", "started_utc": "t0", "finished_utc": "t1",
                    "latency_s": 0.0, "tokens": 0, "missing_sources": ["fundamentals_report"], "evidence_refs": ["r.json"], "prompt_config_version": "test"}
PROP = lambda s, d, r: {"template": "sma_crossover", "params": {"fast": 10, "slow": 100}, "rationale": "test rationale", "source_research": "r.json"}

class Daily(unittest.TestCase):
    def setUp(self): self.d = tempfile.mkdtemp(); self.db = os.path.join(self.d, "p.db"); self.f, self.u = world(); self.idx = self.f["X.NS"].index
    def run_day(self, k, **kw):
        a = str(self.idx[k].date())
        if kw.get("research_fn") is not None or kw.get("proposal_fn") is not None: kw.setdefault("research_config", {"provider": "test", "model": "fake", "budget": 0})
        return run_daily(self.db, a, {s: df for s, df in self.f.items()}, self.u, kw.pop("policy", POL), self.d, allow_synthetic_policy=True, **kw)
    def test_end_to_end_buy_then_hypothetical_fill_next_session(self):
        r = self.run_day(N - 2, research_fn=RES, proposal_fn=PROP)
        self.assertEqual(r["status"], "DONE"); self.assertIn("X.NS", r["shortlist"]); self.assertEqual([d[1] for d in r["decisions"]], ["ACCEPT"])
        con = sqlite3.connect(self.db)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM screening_results").fetchone()[0], 7)   # every symbol recorded
        self.assertEqual(con.execute("SELECT status FROM orders").fetchone()[0], "PENDING"); self.assertEqual(con.execute("SELECT COUNT(*) FROM fills").fetchone()[0], 0)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM research_runs").fetchone()[0], len(r["shortlist"]))
        r2 = self.run_day(N - 1, research_fn=None)
        self.assertEqual(list(r2["settled"].values()), ["FILLED"])
        self.assertEqual(con.execute("SELECT hypothetical FROM fills").fetchone()[0], 1)
        fill = con.execute("SELECT fill_date, raw_open FROM fills").fetchone(); self.assertEqual(fill[0], str(self.idx[N - 1].date())); self.assertAlmostEqual(fill[1], self.f["X.NS"]["Open"].iloc[-1])
        self.assertLess(r2["valuation"]["cash"], 100000)
    def test_rerun_same_inputs_noop_and_changed_inputs_raise(self):
        self.run_day(N - 2, research_fn=RES, proposal_fn=PROP); con = sqlite3.connect(self.db); c0 = con.execute("SELECT COUNT(*) FROM intents").fetchone()[0]
        self.assertEqual(self.run_day(N - 2, research_fn=RES, proposal_fn=PROP)["status"], "ALREADY_DONE"); self.assertEqual(con.execute("SELECT COUNT(*) FROM intents").fetchone()[0], c0)
        self.f["X.NS"] = self.f["X.NS"].copy(); self.f["X.NS"].iloc[-3, 3] += 1
        with self.assertRaises(ValueError): self.run_day(N - 2, research_fn=RES, proposal_fn=PROP)
    def test_no_research_means_no_trades(self):
        r = self.run_day(N - 2); self.assertEqual(r["decisions"], []); self.assertTrue(any("research not run" in n for n in r["notes"]))
    def test_unset_policy_no_trades_even_with_proposals(self):
        r = self.run_day(N - 2, research_fn=RES, proposal_fn=PROP, policy=RiskPolicy())
        self.assertTrue(all(d[1] == "REJECT" for d in r["decisions"])); con = sqlite3.connect(self.db); self.assertEqual(con.execute("SELECT COUNT(*) FROM fills").fetchone()[0], 0)
        self.assertEqual(con.execute("SELECT status FROM orders").fetchone()[0], "REJECTED")
    def test_invalid_proposal_rejected_no_action(self):
        bad = lambda s, d, r: {"template": "sma_crossover", "params": {"fast": 3, "slow": 4}, "rationale": "x", "source_research": "r"}
        r = self.run_day(N - 2, research_fn=RES, proposal_fn=bad); con = sqlite3.connect(self.db)
        self.assertEqual(r["decisions"], []); self.assertEqual(con.execute("SELECT COUNT(*) FROM strategy_proposals WHERE valid=1").fetchone()[0], 0)
    def test_abstain_recorded_no_action(self):
        ab = lambda s, d, r: {"template": "ABSTAIN", "rationale": "missing evidence", "source_research": "r.json"}
        r = self.run_day(N - 2, research_fn=RES, proposal_fn=ab); con = sqlite3.connect(self.db)
        self.assertEqual(r["decisions"], []); self.assertGreaterEqual(con.execute("SELECT COUNT(*) FROM strategy_proposals WHERE action='ABSTAIN'").fetchone()[0], 1)
    def test_research_error_recorded_no_proposal(self):
        err = lambda s, d: dict(RES(s, d), status="ERROR", error="429 rate limited")
        r = self.run_day(N - 2, research_fn=err, proposal_fn=PROP); con = sqlite3.connect(self.db)
        self.assertEqual(r["decisions"], []); self.assertGreaterEqual(con.execute("SELECT COUNT(*) FROM research_runs WHERE status='ERROR'").fetchone()[0], 1)
    def test_unavailable_and_bad_data_never_trade(self):
        self.f["N0.NS"] = self.f["N0.NS"].copy(); self.f["N0.NS"].iloc[-4:, 4] = 0
        r = self.run_day(N - 2, unavailable=["GONE.NS"], research_fn=RES, proposal_fn=PROP); s = r["screening"].set_index("symbol")
        self.assertEqual(s.loc["GONE.NS", "dq_state"], "UNAVAILABLE"); self.assertEqual(s.loc["N0.NS", "dq_state"], "INVALID"); self.assertFalse(s.loc["N0.NS", "eligible"])
    def test_restart_between_runs_no_duplicate_fill(self):
        self.run_day(N - 2, research_fn=RES, proposal_fn=PROP); self.run_day(N - 1)
        con = sqlite3.connect(self.db); c = con.execute("SELECT SUM(amount) FROM cash_ledger").fetchone()[0]
        self.run_day(N - 1); self.assertEqual(con.execute("SELECT SUM(amount) FROM cash_ledger").fetchone()[0], c); self.assertEqual(con.execute("SELECT COUNT(*) FROM fills").fetchone()[0], 1)

CSV = "Company Name,Industry,Symbol,Series,ISIN Code\n" + "\n".join(f"Co{i},Sector{i%5},SYM{i},EQ,INE{i:06d}" for i in range(50)) + "\n"
class Universe(unittest.TestCase):
    def test_parse_and_store(self):
        rows = universe.parse_constituents_csv(CSV, "2026-11-28"); self.assertEqual(len(rows), 50); self.assertEqual(rows[0]["yahoo_symbol"], "SYM0.NS")
        con = sqlite3.connect(":memory:"); from v1 import records; records.init(con); universe.store_snapshot(con, rows)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM universe_snapshots").fetchone()[0], 50)
    def test_wrong_count_rejected(self):
        rows = universe.parse_constituents_csv(CSV, "2026-11-28")[:49]; con = sqlite3.connect(":memory:"); from v1 import records; records.init(con)
        with self.assertRaises(ValueError): universe.store_snapshot(con, rows)
    def test_membership_changes_dated(self):
        con = sqlite3.connect(":memory:"); from v1 import records; records.init(con)
        a = universe.parse_constituents_csv(CSV, "2026-11-28"); universe.store_snapshot(con, a)
        b = universe.parse_constituents_csv(CSV.replace("SYM49", "NEWCO"), "2026-12-30"); universe.store_snapshot(con, b)
        self.assertEqual(universe.membership_changes(con, "2026-11-28", "2026-12-30"), {"added": ["NEWCO"], "removed": ["SYM49"]})
if __name__ == "__main__": unittest.main()
