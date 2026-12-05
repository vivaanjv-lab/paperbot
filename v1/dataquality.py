"""Data quality over ONE canonical window: the last WINDOW official NSE sessions ending at as_of (v1/nse_calendar.py, from NSE circulars).
The same window frame feeds screening, indicators and signals, so DQ covers every bar the indicators use. Missing/invalid bars stay explicit (NaN rows),
never deleted. The official calendar is never inferred from prices. Uncertain calendar => fail closed (no eligibility)."""
from dataclasses import dataclass, field
import pandas as pd, numpy as np
from . import nse_calendar as cal
RULES = {"version": "dq-v2", "window_sessions": 250, "max_missing_bars": 0, "max_invalid_bars": 0, "max_abs_daily_close_move": 0.20,
         "price_basis_policy": "fail_closed: any Yahoo split event or close move over the threshold inside the window makes the symbol INVALID unless an explicit verified override with a source ref is supplied",
         "calendar_conflict_fraction": 0.5, "calendar_version": cal.CALENDAR_VERSION}
CORE = ["Open", "High", "Low", "Close", "Volume"]

def bad_bar_mask(df):
    flat = (df.Open == df.High) & (df.High == df.Low) & (df.Low == df.Close) & (df.Volume == 0)
    return (df[CORE].isna().any(axis=1) | (df[["Open", "High", "Low", "Close"]] <= 0).any(axis=1) | (df.Volume == 0) | flat
            | (df.High < df[["Open", "Close", "Low"]].max(axis=1)) | (df.Low > df[["Open", "Close", "High"]].min(axis=1)))

@dataclass
class Canonical:
    as_of: str
    index: pd.DatetimeIndex                      # official sessions, the ONLY index used downstream
    frames: dict                                 # symbol -> DataFrame reindexed to `index` (NaN rows where bar missing)
    assessments: dict                            # symbol -> dict(state, reasons, ...)
    calendar_ok: bool
    calendar_notes: list = field(default_factory=list)
    gaps: list = field(default_factory=list)     # official sessions where <50% of symbols have a valid bar
    off_calendar_valid_dates: list = field(default_factory=list)
    accepted_gaps: dict = field(default_factory=dict)
    supplemented: dict = field(default_factory=dict)   # symbol -> dates filled from the sourced supplement

def build(frames, as_of, unavailable=(), verified_overrides=None, accepted_gaps=None, supplement=None):
    """Raises CalendarUnverified if as_of is not an official session or lies outside coverage. verified_overrides: {(symbol, 'YYYY-MM-DD'): 'source ref'}."""
    ov = verified_overrides or {}; accepted = {pd.Timestamp(k): v for k, v in (accepted_gaps or {}).items()}   # explicit, sourced, default EMPTY: official session whose bar is missing in the feed and knowingly left out of indicator frames
    idx = cal.window(as_of, RULES["window_sessions"]); asof_ts = pd.Timestamp(as_of)
    good = {s: df for s, df in frames.items() if df is not None and len(df)}
    supplemented = {}
    for s, sup in (supplement or {}).items():   # reconciled sourced supplement: ONLY fills official sessions with no Yahoo row; never overwrites a Yahoo bar
        if s not in good: continue
        add = sup[sup.index.isin(idx) & ~sup.index.isin(good[s].index)]
        if len(add):
            cols = [c for c in good[s].columns if c in add.columns]; add = add[cols]
            good[s] = pd.concat([good[s], add]).sort_index(); supplemented[s] = sorted(str(d.date()) for d in add.index)
    notes, ok = [], True
    # off-calendar dates inside the window span carrying VALID bars for >= half the symbols => calendar and data disagree => fail closed
    span_lo = idx[0]; off = {}
    for s, df in good.items():
        d = df[~df.index.duplicated()]; d = d[(d.index >= span_lo) & (d.index <= asof_ts) & ~d.index.isin(idx)]
        if len(d):
            v = d.index[~bad_bar_mask(d).to_numpy()]
            for x in v: off[x] = off.get(x, 0) + 1
    conf = sorted(str(x.date()) for x, n in off.items() if n >= RULES["calendar_conflict_fraction"] * max(len(good), 1))
    if conf: ok = False; notes.append(f"calendar_unverified: valid bars for >=50% of symbols on non-official dates {conf}")
    # official-session data gaps
    cnt = pd.Series(0, index=idx)
    wf = {}
    for s, df in good.items():
        d = df[~df.index.duplicated()]; w = d.reindex(idx); wf[s] = w
        v = d.index[~bad_bar_mask(d).to_numpy()]; cnt.loc[cnt.index.isin(v)] += 1
    gaps = [str(x.date()) for x, n in cnt.items() if n < 0.5 * max(len(good), 1)]
    if cnt.loc[asof_ts] < 0.5 * max(len(good), 1): ok = False; notes.append(f"as_of {as_of} is an official session but <50% of symbols have a valid bar (partial or missing data)")
    if gaps: notes.append(f"official sessions where <50% of symbols have a valid bar (data gap, not a calendar change): {gaps}")
    ass = {s: assess(s, wf[s], good[s], idx, ov, accepted) for s in wf}
    wf = {s: w.drop(index=[d for d in accepted if d in w.index and w.loc[d].isna().all()]) for s, w in wf.items()}
    for s in set(frames) | set(unavailable):
        if s not in ass: ass[s] = {"symbol": s, "state": "UNAVAILABLE", "reasons": ["no data returned"], "n_bars": 0}
    return Canonical(as_of=as_of, index=idx, frames=wf, assessments=ass, calendar_ok=ok, calendar_notes=notes, gaps=gaps, off_calendar_valid_dates=conf, accepted_gaps={str(k.date()): v for k, v in accepted.items()}, supplemented=supplemented)

def assess(symbol, w, raw, idx, overrides, accepted=None):
    """w: window frame (reindexed, NaN rows = missing). raw: the symbol's raw frame (for duplicates and corporate-action columns). state: OK | INCOMPLETE | INVALID"""
    reasons, state = [], "OK"
    def worse(new):
        nonlocal state
        if new == "INVALID" or state == "OK": state = new
    missing_cols = [c for c in CORE if c not in raw.columns]
    if missing_cols: return {"symbol": symbol, "state": "INVALID", "reasons": ["missing columns " + ",".join(missing_cols)], "n_bars": len(raw)}
    if raw.index.duplicated().any(): reasons.append("duplicate dates"); worse("INVALID")
    if not raw.index.is_monotonic_increasing: reasons.append("dates not increasing"); worse("INVALID")
    accepted = accepted or {}; miss_all = [d for d in idx if d not in raw.index]; miss = [d for d in miss_all if d not in accepted]
    if len(miss) > RULES["max_missing_bars"]: reasons.append(f"{len(miss)} official sessions in window without a bar: {[str(d.date()) for d in miss[:10]]}"); worse("INCOMPLETE")
    present = w.dropna(how="all")
    bad = present[bad_bar_mask(present)] if len(present) else present
    if len(bad) > RULES["max_invalid_bars"]: reasons.append(f"{len(bad)} invalid/zero-volume/flat bars in window: {[str(d.date()) for d in bad.index[:10]]}"); worse("INVALID")
    bad_set = set(bad.index) | set(miss_all)
    # price basis
    if "Stock Splits" in raw.columns:
        sp = raw[(raw["Stock Splits"].fillna(0) != 0) & raw.index.isin(idx)]
        for d, v in sp["Stock Splits"].items():
            if (symbol, str(d.date())) not in overrides: reasons.append(f"split event {v:g} on {d.date()} inside window (price basis unverified)"); worse("INVALID")
    c = w["Close"].drop(index=[d for d in accepted if d in w.index]); mv = (c / c.shift(1) - 1).abs()
    for d, v in mv[mv > RULES["max_abs_daily_close_move"]].items():
        if (symbol, str(d.date())) not in overrides: reasons.append(f"close move {v:.0%} on {d.date()} inside window (corporate action or data error, unverified)"); worse("INVALID")
    return {"symbol": symbol, "state": state, "reasons": reasons, "n_bars": len(raw), "window_bars_present": int(len(present)), "bad_or_missing_dates": sorted(str(d.date()) for d in bad_set)[:20],
            "last_bar": str(raw.index.max().date()),
            "overrides_used": sorted(f"{k[1]}:{v}" for k, v in overrides.items() if k[0] == symbol)}
