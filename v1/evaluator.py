"""Combined multi-stock evaluator. Reuses V0's vectorbt approach (signals at close t, fills at raw Open t+1, valued at raw Close, whole shares).
Sizing and constraints come from the deterministic governor (authorize), run in a pre-pass over sessions with shared cash. The accepted orders are
then replayed through ONE vectorbt Portfolio (cash_sharing, grouped) and the cash result is cross-checked against the pre-pass.
Every rejected intent (including zero-share and cash-short-at-fill) is recorded. Policy comes from RiskPolicy; unset policy rejects everything."""
import math, numpy as np, pandas as pd, vectorbt as vbt
from .risk import Intent, State, authorize, size_buy
from .policy import RiskPolicy
from .fillqual import bar_check, fill_time_authorize, valid_open

CURRENT_UNIVERSE_WARNING = ("UNIVERSE BASIS: the symbol set passed in is today's Nifty 50 snapshot, not point-in-time historical membership. Results on past dates carry survivorship/membership bias "
                           "and must not be read as a historical strategy test. Historical constituent reconstruction is not implemented.")

def evaluate(opens, closes, entries, exits, policy: RiskPolicy, cash, sectors=None, priority=None, strategy_version="sma_crossover@v1",
             first_signal_idx=0, allow_synthetic_policy=False, benchmark_close=None, frames=None):
    """opens/closes: DataFrames (index sessions, columns symbols). entries/exits: boolean DataFrames of DECISION-close signals."""
    import os
    if frames is None and os.environ.get("V1_TEST_FIXTURES") != "1":
        raise PermissionError("evaluate() refuses an unqualified evaluation: pass frames= (split/open-gap fill qualification). Without frames it only runs as an explicit synthetic test fixture.")
    syms = list(closes.columns); idx = closes.index; n = len(idx)
    sectors = sectors or {}; priority = priority or {s: i for i, s in enumerate(sorted(syms))}
    sess_idx = {str(d.date()): i for i, d in enumerate(idx)}
    size = pd.DataFrame(np.nan, index=idx, columns=syms)
    log = []; seen = set(); qty_held = {s: 0 for s in syms}; avg = {s: 0.0 for s in syms}
    cash_now = float(cash); pending = []; peak = float(cash); eq_hist = []
    fee, slip = (policy.fee_pct_per_side or 0) / 100, (policy.slippage_pct_per_side or 0) / 100
    for t in range(n):
        # fills scheduled at open of session t (decided at close t-1)
        todays = sorted([p for p in pending if p["fill_idx"] == t], key=lambda p: (p["side"] != "SELL", p["prio"]))
        opens_t = {s_: opens[s_].iloc[t] for s_ in syms}
        for k_, it in enumerate(todays):
            s, q = it["symbol"], it["qty"]; op = opens[s].iloc[t]
            ok_, why_ = bar_check(frames.get(s) if frames is not None else None, idx[t - 1].date(), idx[t], op, open_only=frames is None)   # same fill qualification as the daily path (fillqual.bar_check)
            if not ok_: log.append((it["key"], "fill", f"fill blocked: {why_}")); continue
            if it["side"] == "BUY":
                px = op * (1 + slip); tot = px * q * (1 + fee)
                # fill-time risk re-check at the actual price, same shared function as the daily path; other not-yet-filled orders of this session stay reserved
                extra = fee + slip; pos_ = {h: {"qty": qty_held[h], "sector": sectors.get(h, "UNKNOWN"), "last_price": closes[h].iloc[t - 1], "mark_date": str(idx[t - 1].date())} for h in syms if qty_held[h] > 0}
                cash_ = cash_now; psell = {}
                for o2 in todays[k_ + 1:]:
                    if o2["side"] == "BUY":
                        cash_ -= o2["qty"] * o2["ref"] * (1 + extra); h = o2["symbol"]; p0 = pos_.get(h) or {"qty": 0, "sector": sectors.get(h, "UNKNOWN"), "last_price": o2["ref"], "mark_date": str(idx[t - 1].date())}
                        pos_[h] = {**p0, "qty": p0["qty"] + o2["qty"]}
                    else: psell[o2["symbol"]] = psell.get(o2["symbol"], 0) + o2["qty"]
                st2 = State(cash=cash_, positions=pos_, peak_equity=peak, seen_intent_keys=set(seen), as_of_session_index=t, session_index_of=sess_idx, pending_sells=psell)
                d2 = fill_time_authorize(st2, policy, it["key"], s, q, px, strategy_version, str(idx[t].date()), sectors.get(s, "UNKNOWN"), "", opens_t, allow_synthetic_policy)
                if d2.result != "ACCEPT": log.append((it["key"], "fill_risk", "; ".join(d2.reasons))); continue
                if tot > cash_now + 1e-9: log.append((it["key"], "fill", f"cash insufficient at fill: need {tot:.2f}, have {cash_now:.2f}")); continue
                cash_now -= tot; qty_held[s] += q; size.iloc[t, size.columns.get_loc(s)] = q
            else:
                px = op * (1 - slip); cash_now += px * q * (1 - fee); qty_held[s] -= q; size.iloc[t, size.columns.get_loc(s)] = -q
        pending = [p for p in pending if p["fill_idx"] != t]
        c = closes.iloc[t]; eq = cash_now + sum(qty_held[s] * c[s] for s in syms if c[s] == c[s]); peak = max(peak, eq); eq_hist.append(eq)
        if t < first_signal_idx or t + 1 >= n: continue
        pos = {s: {"qty": qty_held[s], "sector": sectors.get(s, "UNKNOWN"), "last_price": c[s], "mark_date": str(idx[t].date())} for s in syms if qty_held[s] > 0}
        st = State(cash=cash_now, positions=pos, peak_equity=peak, seen_intent_keys=seen, as_of_session_index=t, session_index_of=sess_idx)
        dstr = str(idx[t].date())
        for s in sorted([s for s in syms if exits.iloc[t][s] and qty_held[s] > 0], key=lambda s: priority[s]):
            it = Intent(f"{dstr}:{s}:SELL", s, "SELL", int(qty_held[s]), float(c[s]), strategy_version, dstr, sectors.get(s, "UNKNOWN"))
            d = authorize(it, st, policy, allow_synthetic_policy); seen.add(it.intent_key); st.seen_intent_keys = seen
            if d.result == "ACCEPT": pending.append({"key": it.intent_key, "symbol": s, "side": "SELL", "qty": it.quantity, "fill_idx": t + 1, "prio": priority[s]})
            else: log.extend((it.intent_key, "risk", r) for r in d.reasons)
        for s in sorted([s for s in syms if entries.iloc[t][s] and qty_held[s] == 0 and not any(p["symbol"] == s and p["side"] == "BUY" for p in pending)], key=lambda s: priority[s]):
            q = size_buy(st, policy, float(c[s]))
            it = Intent(f"{dstr}:{s}:BUY", s, "BUY", q, float(c[s]) if c[s] == c[s] else float("nan"), strategy_version, dstr, sectors.get(s, "UNKNOWN"))
            d = authorize(it, st, policy, allow_synthetic_policy); seen.add(it.intent_key); st.seen_intent_keys = seen
            if d.result == "ACCEPT":
                pending.append({"key": it.intent_key, "symbol": s, "side": "BUY", "qty": q, "fill_idx": t + 1, "prio": priority[s], "ref": float(c[s])})
                st.cash -= q * c[s] * (1 + fee + slip + (policy.gap_buffer_pct or 0) / 100)   # reserve cash for later candidates the same session
                st.positions[s] = {"qty": q, "sector": sectors.get(s, "UNKNOWN"), "last_price": c[s], "mark_date": dstr}
            else: log.extend((it.intent_key, "risk", r) for r in d.reasons)
    pf = vbt.Portfolio.from_orders(close=closes, size=size, price=opens, size_type="amount", fees=fee, slippage=slip, init_cash=float(cash),
                                   cash_sharing=True, group_by=True, call_seq="auto", freq="D")
    open_pos = {s: q for s, q in qty_held.items() if q > 0}
    res = {"portfolio": pf, "rejections": log, "final_cash_prepass": cash_now, "final_cash_vbt": float(pf.cash().iloc[-1]),
           "open_positions": open_pos, "equity_prepass": pd.Series(eq_hist, index=idx), "n_fills": int(size.notna().sum().sum()),
           "final_value_vbt": float(pf.value().iloc[-1])}
    if benchmark_close is not None:
        b = benchmark_close.reindex(idx).ffill(); res["benchmark_return"] = float(b.iloc[-1] / b.iloc[0] - 1)
    res["portfolio_return"] = res["final_value_vbt"] / float(cash) - 1
    res["warnings"] = [CURRENT_UNIVERSE_WARNING]
    return res
