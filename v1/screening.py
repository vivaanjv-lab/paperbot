"""Deterministic screening of every constituent. Rules are fixed here (SCREEN_RULES) BEFORE any performance evaluation.
These are engineering defaults for screening only (not risk limits) and are recorded with each run; changing them creates a new version."""
import numpy as np, pandas as pd
from .indicators import sma, rsi_wilder
from . import dataquality as dq
SCREEN_RULES = {"version": "screen-v2", "sma_fast": 50, "sma_slow": 200, "mom_days": 63, "rsi_n": 14, "liq_days": 20,
                "min_median_traded_value": 1.0e8,   # INR; engineering default, review needed
                "pullback_rsi_below": 35, "shortlist_size": 5,
                "setups": {"TREND": "close>sma50>sma200", "PULLBACK": "close>sma200 and rsi14<pullback_rsi_below"}}
def screen(frames, as_of, unavailable=(), verified_overrides=None, canon=None, accepted_gaps=None, supplement=None):
    """frames: symbol -> raw DataFrame. Builds (or reuses) the canonical official-calendar window; every indicator uses ONLY the window frame.
    Returns DataFrame (one row per symbol, all recorded); out.attrs['canonical'] is the Canonical used. Calendar not verified => nothing eligible."""
    canon = canon or dq.build(frames, as_of, unavailable, verified_overrides, accepted_gaps, supplement); rows = []
    for s in sorted(canon.assessments):
        df = canon.frames.get(s); d = canon.assessments[s]
        row = {"symbol": s, "dq_state": d["state"], "dq_reasons": "; ".join(d["reasons"]), "eligible": False, "reject_reason": None,
               "setup": None, "close": np.nan, "sma50": np.nan, "sma200": np.nan, "ret63": np.nan, "rsi14": np.nan, "median_traded_value": np.nan, "score": np.nan, "rank": np.nan}
        if not canon.calendar_ok: row["reject_reason"] = "calendar_unverified"; rows.append(row); continue
        if d["state"] != "OK": row["reject_reason"] = "data_quality_" + d["state"].lower(); rows.append(row); continue
        c = df["Close"]; f, sl = sma(c, SCREEN_RULES["sma_fast"]).iloc[-1], sma(c, SCREEN_RULES["sma_slow"]).iloc[-1]
        r = rsi_wilder(c, SCREEN_RULES["rsi_n"]).iloc[-1]; ret = c.iloc[-1] / c.iloc[-1 - SCREEN_RULES["mom_days"]] - 1
        mtv = (df["Close"] * df["Volume"]).iloc[-SCREEN_RULES["liq_days"]:].median()
        row.update(close=c.iloc[-1], sma50=f, sma200=sl, ret63=ret, rsi14=r, median_traded_value=mtv)
        if not np.isfinite([f, sl, r, ret, mtv]).all(): row["reject_reason"] = "indicator_not_computable"
        elif mtv < SCREEN_RULES["min_median_traded_value"]: row["reject_reason"] = "illiquid"
        elif c.iloc[-1] > f > sl: row["setup"] = "TREND"
        elif c.iloc[-1] > sl and r < SCREEN_RULES["pullback_rsi_below"]: row["setup"] = "PULLBACK"
        else: row["reject_reason"] = "no_setup"
        if row["setup"]: row["eligible"] = True
        rows.append(row)
    out = pd.DataFrame(rows)
    el = out["eligible"]
    if el.any():
        out.loc[el, "score"] = 0.5 * out.loc[el, "ret63"].rank(pct=True) + 0.5 * out.loc[el, "median_traded_value"].rank(pct=True)
        order = out[el].sort_values(["score", "symbol"], ascending=[False, True])
        out.loc[order.index, "rank"] = range(1, len(order) + 1)
    out["shortlisted"] = out["rank"].le(SCREEN_RULES["shortlist_size"]).fillna(False)
    out.attrs["canonical"] = canon; out.attrs["n_sessions"] = len(canon.index)
    return out
