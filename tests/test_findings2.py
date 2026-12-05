"""Adversarial synthetic tests for the second audit round: frozen inputs, immutable cohorts/evidence, current marks, future dates, held-position management."""
import os, sys, tempfile, unittest, sqlite3, json
from unittest import mock
import numpy as np, pandas as pd
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from v1.policy import RiskPolicy
from v1.risk import Intent, State, authorize
from v1.portfolio import ShadowPortfolio
from v1.signals import make_signals
from v1 import daily as D, records, dataquality as dq
from v1.screening import screen
from tests.test_risk_portfolio import SYN, IDX, I, S, A
from tests.test_daily_universe import world, N, POL, RES, PROP, Daily as _DailyT
class Daily(unittest.TestCase):
    setUp = _DailyT.setUp; run_day = _DailyT.run_day
from tests.test_screening_strategy import frame

class FrozenInputs(Daily):
    def go(self): return self.run_day(N - 2, research_fn=RES, proposal_fn=PROP)
    def test_sector_change_cannot_silently_already_done(self):
        self.go(); self.u = [dict(u, sector="OTHER") if i == 0 else u for i, u in enumerate(self.u)]
        with self.assertRaises(ValueError): self.go()
    def test_membership_change_raises(self):
        self.go(); self.u = self.u[:-1]
        with self.assertRaises(ValueError): self.go()
    def test_provenance_change_raises(self):
        prov = [{"symbol": "X.NS", "source": "yfinance", "retrieval_started_utc": "2026-01-01T00:00:00+00:00", "retrieval_finished_utc": "2026-01-01T00:01:00+00:00", "rows": 1, "first_bar": "x", "last_bar": "y", "status": "OK", "error": None}]
        self.run_day(N - 2, provenance=prov); prov2 = [dict(prov[0], rows=2)]
        with self.assertRaises(ValueError): self.run_day(N - 2, provenance=prov2)
    def test_code_version_change_raises(self):
        self.go()
        with mock.patch("v1.daily.code_hash", return_value="different-code"):
            with self.assertRaises(ValueError): self.go()
    def test_research_config_change_raises_and_is_required(self):
        self.go()
        with self.assertRaises(ValueError): self.run_day(N - 2, research_fn=RES, proposal_fn=PROP, research_config={"provider": "other"})
        d2 = tempfile.mkdtemp()
        with self.assertRaises(ValueError): D.run_daily(d2 + "/x.db", str(self.idx[N - 2].date()), self.f, self.u, POL, d2, research_fn=RES, proposal_fn=PROP, allow_synthetic_policy=True)   # no research_config
    def test_override_and_accepted_gap_changes_raise(self):
        self.go()
        with self.assertRaises(ValueError): self.run_day(N - 2, research_fn=RES, proposal_fn=PROP, verified_overrides={("X.NS", "2025-06-02"): "ref"})

class CohortsAndEvidence(Daily):
    def test_same_cohort_id_different_params_rejected(self):
        con = sqlite3.connect(":memory:"); records.init(con)
        self.assertEqual(records.bind_cohort(con, "c1", "sma_crossover@v1", {"fast": 10, "slow": 100}, "r1"), "NEW")
        self.assertEqual(records.bind_cohort(con, "c1", "sma_crossover@v1", {"slow": 100, "fast": 10}, "r2"), "EXISTING")
        with self.assertRaises(records.CohortConflict): records.bind_cohort(con, "c1", "sma_crossover@v1", {"fast": 20, "slow": 100}, "r3")
        with self.assertRaises(records.CohortConflict): records.bind_cohort(con, "c1", "rsi_mean_reversion@v1", {"fast": 10, "slow": 100}, "r3")
    def test_evidence_must_match_actual_research_record(self):
        wrong = lambda s, d, r: dict(PROP(s, d, r), source_research="some_other_report.json")
        r = self.run_day(N - 2, research_fn=RES, proposal_fn=wrong); con = sqlite3.connect(self.db)
        self.assertEqual(r["decisions"], []); self.assertEqual(con.execute("SELECT COUNT(*) FROM strategy_proposals WHERE valid=1").fetchone()[0], 0)
        self.assertIn("does not match this research record", con.execute("SELECT reasons FROM strategy_proposals LIMIT 1").fetchone()[0])
    def test_research_record_for_other_symbol_or_date_rejected(self):
        other = lambda s, d: dict(RES(s, d), symbol="ZZZ.NS")
        r = self.run_day(N - 2, research_fn=other, proposal_fn=PROP); self.assertEqual(r["decisions"], [])
        stale = lambda s, d: dict(RES(s, d), as_of="2020-01-01")
        d2 = tempfile.mkdtemp(); self.db = d2 + "/q.db"; r = self.run_day(N - 2, research_fn=stale, proposal_fn=PROP); self.assertEqual(r["decisions"], [])
    def test_evidence_ref_from_research_refs_accepted(self):
        ok = lambda s, d, r: dict(PROP(s, d, r), source_research=f"daily-{d}:{s}")
        self.assertEqual([x[1] for x in self.run_day(N - 2, research_fn=RES, proposal_fn=ok)["decisions"]], ["ACCEPT"])
    def test_daily_cohort_conflict_marks_proposal_invalid(self):
        con = sqlite3.connect(self.db); sp = ShadowPortfolio(self.db, 100000); records.init(sp.con)
        from v1.strategy import validate_v1
        cid = validate_v1(PROP("", "", {}))[2]["cohort_id"]
        sp.con.execute("INSERT INTO strategy_cohorts VALUES(?,?,?,?,?)", (cid, "sma_crossover@v1", json.dumps({"fast": 99, "slow": 150}), "t", "x"))   # tampered pre-existing cohort
        r = self.run_day(N - 2, research_fn=RES, proposal_fn=PROP); self.assertEqual(r["decisions"], [])
        self.assertIn("already frozen", sp.con.execute("SELECT reasons FROM strategy_proposals LIMIT 1").fetchone()[0])

class Marks(unittest.TestCase):
    P = lambda self, **k: {"qty": 10, "sector": "S9", "last_price": 100.0, "mark_date": "2026-01-02", **k}
    def test_future_dated_price_rejected(self):
        d = A(I(d="2026-01-05"), S(idx=1)); self.assertEqual(d.result, "REJECT"); self.assertTrue(any("future-dated" in r for r in d.reasons))
        self.assertEqual(A(I(side="SELL", d="2026-01-05", q=1), S(idx=1, pos={"AAA": self.P()})).result, "REJECT")
    def test_current_marks_accepted(self): self.assertEqual(A(I(), S(pos={"B": self.P()})).result, "ACCEPT")
    def test_stale_held_mark_rejects_new_buy(self):
        d = A(I(), S(pos={"B": self.P(mark_date="2026-01-01")})); self.assertEqual(d.result, "REJECT"); self.assertTrue(any("not from the decision session" in r for r in d.reasons))
    def test_missing_unknown_nan_marks_reject(self):
        for bad in ({"mark_date": None}, {"mark_date": "1999-01-01"}, {"last_price": float("nan")}, {"last_price": 0.0}, {"last_price": None}):
            d = A(I(), S(pos={"B": self.P(**bad)})); self.assertEqual(d.result, "REJECT", bad)
    def test_non_inr_position_rejected(self): self.assertEqual(A(I(), S(pos={"B": self.P(currency="USD")})).result, "REJECT")
    def test_stale_equity_cannot_hide_drawdown_or_exposure(self):
        # a stale 100.0 mark would let the buy pass; the real price would breach caps. Governor refuses to decide on the stale mark at all.
        self.assertEqual(A(I(q=300), S(pos={"B": self.P(qty=300, mark_date="2026-01-01")})).result, "REJECT")
    def test_sell_does_not_need_marks(self): self.assertEqual(A(I(side="SELL", q=10), S(pos={"AAA": self.P(mark_date="2025-12-31")})).result, "ACCEPT")
    def test_fill_time_recheck_uses_opens_for_marks_and_fails_closed_without(self):
        d = tempfile.mkdtemp(); sp = ShadowPortfolio(d + "/s.db", 100000)
        sp.submit("r", I(key="h", sym="H", q=100, sec="S1"), SYN, IDX, 1, allow_synthetic_policy=True); sp.fill("h", "2026-01-02", 100.0, .05, .05)
        sp.submit("r", I(key="n", sym="N", q=100, sec="S2"), SYN, IDX, 1, allow_synthetic_policy=True)
        self.assertEqual(sp.fill("n", "2026-01-05", 100.0, .05, .05, recheck=(SYN, IDX, 2, True, {"H": 100.0, "N": 100.0})), "FILLED")
        sp.submit("r", I(key="m", sym="M", q=100, sec="S3"), SYN, IDX, 1, allow_synthetic_policy=True)
        self.assertEqual(sp.fill("m", "2026-01-05", 100.0, .05, .05, recheck=(SYN, IDX, 2, True, {"M": 100.0})), "REJECTED")   # held marks missing => fail closed

class HeldPositions(Daily):
    """Held positions get exit review every day, independent of shortlist/research."""
    def setUp(self):
        super().setUp()
        n = 300; c = np.concatenate([100 * 1.003 ** np.arange(252), 100 * 1.003 ** 251 * 0.97 ** np.arange(1, n - 251)])
        idx = frame(n=n).index; df = pd.DataFrame({"Open": c, "High": c * 1.001, "Low": c * 0.999, "Close": c, "Volume": 1e6}, index=idx)
        en, ex = make_signals(df, "sma_crossover", {"fast": 10, "slow": 100}); t = int(np.where(ex.to_numpy())[0][0]); self.t = t
        self.f = {"H.NS": df.iloc[:t + 1]}
        for i in range(6): self.f[f"N{i}.NS"] = frame(n=t + 1, seed=60 + i, drift=-0.0005)
        self.u = [{"yahoo_symbol": s, "sector": "SEC" + str(i % 2), "symbol": s[:-3]} for i, s in enumerate(self.f)]; self.idx = df.index[:t + 1]
        sp = ShadowPortfolio(self.db, 100000); records.init(sp.con)
        records.bind_cohort(sp.con, "coh1", "sma_crossover@v1", {"fast": 10, "slow": 100}, "r0")
        sp.con.execute("INSERT INTO positions VALUES('H.NS',100,100.0,'SEC0','sma_crossover@v1',100.0,?, 'INR','coh1')", (str(self.idx[t - 1].date()),))
        sp.con.execute("INSERT INTO cash_ledger(ts,kind,amount,ref) VALUES('t','HYPOTHETICAL_BUY',-10000,'seed')")
    def test_dropped_from_shortlist_without_research_still_exits(self):
        r = self.run_day(self.t)   # no research_fn at all
        self.assertNotIn("H.NS", r["shortlist"]); self.assertEqual([d[1] for d in r["decisions"]], ["ACCEPT"])
        con = sqlite3.connect(self.db); self.assertEqual(con.execute("SELECT side,quantity FROM intents").fetchone(), ("SELL", 100))
        self.assertEqual(con.execute("SELECT status FROM held_reviews WHERE symbol='H.NS'").fetchone()[0], "EXIT_ACCEPT")
    def test_hold_when_no_exit_signal(self):
        r = self.run_day(self.t - 3); self.assertEqual(r["decisions"], []); self.assertEqual(sqlite3.connect(self.db).execute("SELECT status FROM held_reviews").fetchone()[0], "HOLD")
    def test_bad_data_on_held_symbol_requires_review_not_silent(self):
        x = self.f["H.NS"].copy(); x.iloc[-1, x.columns.get_loc("Volume")] = 0; self.f["H.NS"] = x
        r = self.run_day(self.t); self.assertEqual(r["decisions"], []); self.assertTrue(any(n.startswith("HELD H.NS") for n in r["notes"]))
        self.assertEqual(sqlite3.connect(self.db).execute("SELECT status FROM held_reviews").fetchone()[0], "REVIEW_REQUIRED")
    def test_position_without_cohort_requires_review(self):
        sqlite3.connect(self.db, isolation_level=None).execute("UPDATE positions SET cohort_id=NULL")
        r = self.run_day(self.t); self.assertEqual(r["decisions"], []); self.assertTrue(any("no frozen strategy cohort" in n for n in r["notes"]))
    def test_exit_is_idempotent_on_rerun(self):
        self.run_day(self.t); self.assertEqual(self.run_day(self.t)["status"], "ALREADY_DONE")
        self.assertEqual(sqlite3.connect(self.db).execute("SELECT COUNT(*) FROM intents").fetchone()[0], 1)
if __name__ == "__main__": unittest.main()

class SupplementDaily(Daily):
    def test_supplement_change_raises_and_is_recorded(self):
        sat_df = pd.DataFrame([{"symbol": "X.NS", "date": "2025-02-01", "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 1.0, "reconciled": 0, "source": "t", "url": "u", "file_sha256": "h", "retrieved_utc": "t", "raw_open": 1.0, "raw_high": 1.0, "raw_low": 1.0, "raw_close": 1.0, "raw_volume": 1.0, "basis_factor": 1.0, "recon_prev_maxdiff": 0.0, "recon_next_maxdiff": 0.0}])
        self.run_day(N - 2, supplement_df=sat_df); self.assertEqual(sqlite3.connect(self.db).execute("SELECT COUNT(*) FROM supplement_bars").fetchone()[0], 1)
        with self.assertRaises(ValueError): self.run_day(N - 2)

class SupplementTests(unittest.TestCase):
    def world(self):
        fr = {f"S{i}": frame(n=260, seed=70 + i) for i in range(6)}; sat = pd.Timestamp("2025-02-01"); self.sat = sat; self.as_of = str(fr["S0"].index[-1].date())
        full = {k: v.copy() for k, v in fr.items()}; return {k: v.drop(sat) for k, v in fr.items()}, full
    def sup_df(self, full, reconciled=1):
        rows = [{"symbol": k, "date": "2025-02-01", "open": v.loc[self.sat, "Open"], "high": v.loc[self.sat, "High"], "low": v.loc[self.sat, "Low"], "close": v.loc[self.sat, "Close"], "volume": v.loc[self.sat, "Volume"],
                 "reconciled": reconciled} for k, v in full.items()]; return pd.DataFrame(rows)
    def test_reconciled_supplement_fills_only_missing_session_and_is_reported(self):
        from v1 import supplement as S
        fr, full = self.world(); fr2, _ = fr, None; sup = S.as_frames(self.sup_df(full)); self.assertEqual(len(sup), 6)
        o = screen(fr, self.as_of, supplement=sup); c = o.attrs["canonical"]
        self.assertEqual(set(o.dq_state), {"OK"}); self.assertEqual(set(c.supplemented), set(fr)); self.assertTrue(all(v == ["2025-02-01"] for v in c.supplemented.values()))
        self.assertEqual(len(fr["S0"]), 259)   # raw Yahoo frame untouched
    def test_unreconciled_supplement_ignored_still_incomplete(self):
        from v1 import supplement as S
        fr, full = self.world(); self.assertEqual(S.as_frames(self.sup_df(full, reconciled=0)), {})
        self.assertEqual(set(screen(fr, self.as_of).dq_state), {"INCOMPLETE"})
    def test_supplement_never_overwrites_a_yahoo_bar(self):
        from v1 import supplement as S
        fr, full = self.world(); sup = S.as_frames(self.sup_df(full)); d = fr["S0"].index[100]
        tamper = sup["S0"].copy(); tamper.index = [d]; tamper["Close"] = 1.0; fr_before = fr["S0"].loc[d, "Close"]
        c = dq.build(fr, self.as_of, supplement={"S0": tamper}); self.assertEqual(fr["S0"].loc[d, "Close"], fr_before); self.assertNotIn("S0", c.supplemented)
    def test_supplement_table_is_immutable(self):
        from v1 import supplement as S
        fr, full = self.world(); con = sqlite3.connect(":memory:"); df = self.sup_df(full)
        for c in ["source", "url", "file_sha256", "retrieved_utc"]: df[c] = "x"
        for c in ["raw_open", "raw_high", "raw_low", "raw_close", "raw_volume", "basis_factor", "recon_prev_maxdiff", "recon_next_maxdiff"]: df[c] = 1.0
        S.store(con, df); S.store(con, df); self.assertEqual(con.execute("SELECT COUNT(*) FROM supplement_bars").fetchone()[0], 6)
        with self.assertRaises(sqlite3.DatabaseError): con.execute("UPDATE supplement_bars SET close=1")
        with self.assertRaises(sqlite3.DatabaseError): con.execute("DELETE FROM supplement_bars")
    def test_basis_conversion_and_reconcile_math(self):
        from v1 import supplement as S
        y = pd.DataFrame({"Close": [100.0, 101.0, 102.0], "Stock Splits": [0, 0, 0.0]}, index=pd.to_datetime(["2026-01-01", "2026-01-02", "2026-01-05"]))
        y2 = y.copy(); y2.loc["2026-01-05", "Stock Splits"] = 5.0; y2["Close"] = [20.0, 20.2, 20.4]   # Yahoo back-adjusted for a 5:1 split on 01-05
        self.assertEqual(S.basis_factor(y2, "2026-01-02"), 5.0); self.assertEqual(S.basis_factor(y2, "2026-01-05"), 1.0)
        bh = pd.DataFrame({"Close": [101.0]}, index=["A"]); self.assertAlmostEqual(S.reconcile_close({"A": y2}, bh, "2026-01-02")["A"], 0.0, 9)
        self.assertGreater(S.reconcile_close({"A": y2}, pd.DataFrame({"Close": [110.0]}, index=["A"]), "2026-01-02")["A"], 0.05)
    def test_parse_maps_by_isin_with_ticker_fallback_and_checks_date(self):
        import io, zipfile
        from v1 import supplement as S
        csv = "TradDt,SctySrs,TckrSymb,ISIN,OpnPric,HghPric,LwPric,ClsPric,TtlTradgVol,PrvsClsgPric\n2026-02-01,EQ,NEWTK,INE1,10,11,9,10.5,100,10\n2026-02-01,EQ,OLD,INEOLD,20,21,19,20.5,200,20\n2026-02-01,GB,GOLD,INEG,1,1,1,1,1,1\n"
        p = tempfile.mkdtemp() + "/b.zip"; z = zipfile.ZipFile(p, "w"); z.writestr("b.csv", csv); z.close()
        uni = [{"isin": "INE1", "yahoo_symbol": "RENAMED.NS"}, {"isin": "INENEW", "yahoo_symbol": "OLD.NS"}]
        b = S.parse(p, uni, "2026-02-01"); self.assertEqual(set(b.index), {"RENAMED.NS", "OLD.NS"}); self.assertEqual(b.loc["RENAMED.NS", "Close"], 10.5)   # ISIN wins over ticker; ticker fallback only when ISIN absent
        with self.assertRaises(AssertionError): S.parse(p, uni, "2026-02-02")
if __name__ == "__main__": unittest.main()
