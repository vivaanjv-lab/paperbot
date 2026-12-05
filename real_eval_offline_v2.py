"""OFFLINE real-price evaluation of the V1 evaluator on saved public data (Yahoo bars + NSE bhavcopy supplement). No network, no model calls, no broker, no DB writes to the shadow portfolio.
POLICY IS A SYNTHETIC TEST POLICY (not approved, not an activation policy). Strategy parameters are fixed here BEFORE running and are not tuned. Universe = TODAY'S Nifty 50 snapshot (membership bias)."""
import os, sys, json, pickle
os.environ["V1_TEST_FIXTURES"] = "1"
import numpy as np, pandas as pd
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from v1 import dataquality as dq, supplement as SUP
from v1.signals import make_signals
from v1.evaluator import evaluate, CURRENT_UNIVERSE_WARNING
from v1.policy import RiskPolicy
AS_OF = "2026-11-27"
STRATS = {"sma_crossover@v1(fast=20,slow=100)": ("sma_crossover", {"fast": 20, "slow": 100}), "rsi_mean_reversion@v1(rsi_window=14,trend_sma=200)": ("rsi_mean_reversion", {"rsi_window": 14, "trend_sma": 200})}
TEST_POLICY = RiskPolicy(max_positions=10, max_per_stock_pct=10.0, max_total_exposure_pct=90.0, max_sector_pct=40.0, cash_reserve_pct=10.0, max_drawdown_halt_pct=30.0, stale_price_max_sessions=3,
                         fee_pct_per_side=0.1, slippage_pct_per_side=0.05, gap_buffer_pct=1.0, authorized_strategy_versions=tuple(k.split("(")[0] for k in STRATS), synthetic=True)
def main():
    d = pickle.load(open("v1_runs/real_50.pkl", "rb")); frames, rows = d["frames"], d["rows"]; bench = frames.pop("^NSEI")
    sup_df, _ = pickle.load(open("v1_runs/supp.pkl", "rb")); supp = SUP.as_frames(sup_df)
    audit = json.load(open("v1_runs/supplement_audit.json"))
    ov = {(k.split(":")[0], k.split(":")[1]): "NSE bhavcopy verify_split (v1_runs/supplement_audit.json)" for k, v in audit["split_verification"].items() if v["ok"]}
    canon = dq.build(frames, AS_OF, (), ov, None, supp)
    states = {s: a["state"] for s, a in canon.assessments.items()}; ok = sorted(s for s, v in states.items() if v == "OK")
    sectors = {r["yahoo_symbol"]: r["sector"] for r in rows}
    out = {"as_of": AS_OF, "window": [str(canon.index[0].date()), str(canon.index[-1].date()), len(canon.index)], "calendar_ok": canon.calendar_ok, "dq_states": states, "excluded": {s: (v, canon.assessments[s]["reasons"][:2]) for s, v in states.items() if v != "OK"},
           "warnings": [CURRENT_UNIVERSE_WARNING, "POLICY: synthetic test policy, not user-approved, not an activation policy.", "DATA-QUALITY BASIS IS NON-CAUSAL: DQ states come from the whole-window canonical build as of 2026-11-27 (look-ahead selection of symbols). Diagnostic only; no forward-parity claim.", "Single ~250-session window; SMA warm-up uses part of it; not a statistically meaningful test."], "stages": {}}
    for stage, syms in (("stage1_15_stocks", ok[:15]), ("stage2_all_dq_ok", ok)):
        res_stage = {"n_symbols": len(syms), "symbols": syms}
        for name, (tmpl, params) in STRATS.items():
            idx = canon.index; o = pd.DataFrame({s: canon.frames[s]["Open"] for s in syms}).reindex(idx); c = pd.DataFrame({s: canon.frames[s]["Close"] for s in syms}).reindex(idx)
            en = pd.DataFrame(False, index=idx, columns=syms); ex = en.copy()
            for s in syms: a, b = make_signals(canon.frames[s], tmpl, params); en[s] = a.reindex(idx).fillna(False).astype(bool); ex[s] = b.reindex(idx).fillna(False).astype(bool)
            r = evaluate(o, c, en, ex, TEST_POLICY, 1_000_000.0, sectors=sectors, strategy_version=name.split("(")[0], allow_synthetic_policy=True, benchmark_close=bench["Close"], frames=canon.frames)
            rej = pd.Series([m for _, _, m in r["rejections"]]).str.split(";").str[0].value_counts().head(8).to_dict() if r["rejections"] else {}
            res_stage[name] = {"n_fills": r["n_fills"], "portfolio_return": r["portfolio_return"], "benchmark_return_nifty": r.get("benchmark_return"), "open_positions": {k: v for k, v in r["open_positions"].items()} if r.get("open_positions") else {},
                               "cash_prepass_vs_vbt_abs_diff": abs(r["final_cash_prepass"] - r["final_cash_vbt"]), "n_rejections": len(r["rejections"]), "top_rejection_reasons": rej, "warnings": r["warnings"],
                               "signal_counts": {"entries": int(en.values.sum()), "exits": int(ex.values.sum())}}
        out["stages"][stage] = res_stage
    os.makedirs("v1_runs/real_eval", exist_ok=True); json.dump(out, open("v1_runs/real_eval/real_eval_offline_v2_fillparity.json", "w"), indent=1, default=str); print(json.dumps({k: v for k, v in out.items() if k != "dq_states"}, indent=1, default=str)[:6000])
if __name__ == "__main__": main()
