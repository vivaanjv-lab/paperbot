"""Fill-time logic shared by the daily path and the evaluator (single source of truth)."""
import dataclasses, math
import pandas as pd
from .risk import Intent, authorize
from . import dataquality as dq

def valid_open(o):
    return isinstance(o, (int, float)) and math.isfinite(o) and o > 0

def bar_check(frame, decision_date, fill_ts, open_px, open_only=False):
    """Information available at the open only: finite open, no split/bonus effective on the fill day, open gap vs decision close within the DQ move limit.
    FAIL CLOSED: a missing frame, missing fill-date row, missing Stock Splits data or missing decision close REJECTS. open_only=True (synthetic fixtures only) checks the open alone.
    This is the bar-level part of fill qualification only, not the full daily qualification (calendar, frozen decision-time screening record, session adjacency)."""
    if not valid_open(open_px): return False, "no valid raw open"
    if open_only: return True, "ok"
    if frame is None: return False, "no price frame for the symbol; fill qualification impossible"
    if fill_ts not in frame.index or "Stock Splits" not in frame.columns: return False, "no fill-date corporate action data; fill qualification impossible"
    sp_ = frame.loc[fill_ts, "Stock Splits"]
    if not (isinstance(sp_, (int, float)) or hasattr(sp_, "__float__")) or sp_ != sp_: return False, "fill-date corporate action value missing"
    if float(sp_) != 0: return False, "corporate action (split/bonus) effective on the fill date; basis not qualified at the open"
    dts = pd.Timestamp(decision_date)
    if "Close" not in frame.columns or dts not in frame.index: return False, "no decision-session close row; open gap cannot be checked"
    dc = frame.loc[dts, "Close"]
    try: dc = float(dc)
    except (TypeError, ValueError): dc = float("nan")
    if not valid_open(dc): return False, "decision-session close missing or invalid; open gap cannot be checked"
    if abs(open_px / dc - 1) > dq.RULES["max_abs_daily_close_move"]:
        return False, f"open gap vs decision close exceeds {dq.RULES['max_abs_daily_close_move']:.0%} without a verified corporate action"
    return True, "ok"

def fill_time_authorize(state, policy, key, sym, qty, px, sv, fill_date, sector, cohort, opens, allow_syn):
    """Fill-time risk re-check for a BUY at the ACTUAL fill price: no gap allowance, held positions marked at this session's raw opens. Returns Decision."""
    policy = dataclasses.replace(policy, gap_buffer_pct=0.0)
    state.seen_intent_keys.discard(key)
    for hs, hp in state.positions.items():
        o_ = opens.get(hs)
        if valid_open(o_): hp["last_price"], hp["mark_date"] = o_, fill_date
    return authorize(Intent(key + ":fill", sym, "BUY", qty, px, sv, fill_date, sector, cohort or ""), state, policy, allow_syn)
