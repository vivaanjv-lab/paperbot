"""Deterministic risk governor. Every intent gets ACCEPT or REJECT with reasons. No override path exists."""
from dataclasses import dataclass, field
import math
from .policy import RiskPolicy

@dataclass(frozen=True)
class Intent:
    intent_key: str          # unique per (run, symbol, side, session); duplicates rejected
    symbol: str
    side: str                # "BUY" | "SELL"
    quantity: int
    ref_price: float         # decision-close price used for checks
    strategy_version: str    # e.g. "sma_crossover@v1"
    price_date: str          # session date of ref_price
    sector: str = "UNKNOWN"
    cohort_id: str = ""      # frozen strategy cohort this intent belongs to (held-position exits use it)

@dataclass
class State:
    cash: float
    positions: dict          # symbol -> {"qty": int, "sector": str, "last_price": float}
    peak_equity: float
    seen_intent_keys: set = field(default_factory=set)
    as_of_session_index: int = 0
    session_index_of: dict = field(default_factory=dict)  # date str -> session index (for staleness)
    pending_sells: dict = field(default_factory=dict)      # symbol -> qty already pending SELL

    def equity(self, prices=None):
        v = self.cash
        for s, p in self.positions.items():
            px = (prices or {}).get(s, p["last_price"])
            v += p["qty"] * px
        return v

@dataclass(frozen=True)
class Decision:
    intent_key: str
    result: str              # ACCEPT | REJECT
    reasons: tuple

def authorize(intent: Intent, state: State, policy: RiskPolicy, allow_synthetic_policy=False) -> Decision:
    r = []
    ok, why = policy.activation_state(allow_synthetic=allow_synthetic_policy)
    if not ok: return Decision(intent.intent_key, "REJECT", ("policy_inactive: " + why,))
    if intent.side not in ("BUY", "SELL"): r.append("unknown side (long-only BUY/SELL)")
    if not isinstance(intent.quantity, int) or isinstance(intent.quantity, bool) or intent.quantity <= 0:
        r.append("quantity must be a positive whole number of shares (zero-share or fractional rejected)")
    if intent.intent_key in state.seen_intent_keys: r.append("duplicate intent")
    if intent.strategy_version not in policy.authorized_strategy_versions: r.append("strategy version not authorized")
    px = intent.ref_price
    if not isinstance(px, (int, float)) or isinstance(px, bool) or not math.isfinite(px) or px <= 0: r.append("missing or invalid price")
    idx = state.session_index_of.get(intent.price_date)
    if idx is None: r.append("price date unknown (stale or missing price data)")
    elif idx > state.as_of_session_index: r.append("future-dated price (price date after decision session)")
    elif state.as_of_session_index - idx > policy.stale_price_max_sessions: r.append("stale price")
    if r: return Decision(intent.intent_key, "REJECT", tuple(r))
    pos = state.positions.get(intent.symbol)
    if intent.side == "SELL":
        held = (pos["qty"] if pos else 0) - state.pending_sells.get(intent.symbol, 0)
        if intent.quantity > held: r.append(f"sell {intent.quantity} exceeds held {held} (no shorting)")
        return Decision(intent.intent_key, "REJECT" if r else "ACCEPT", tuple(r) or ("sell reduces long position",))
    # BUY checks. Every held/pending mark used for equity and exposure must be a CURRENT (decision-session), finite, positive, INR mark; otherwise fail closed.
    for sym, p in sorted(state.positions.items()):
        if p.get("qty", 0) <= 0: continue
        lp, md = p.get("last_price"), p.get("mark_date")
        if not isinstance(lp, (int, float)) or isinstance(lp, bool) or not math.isfinite(lp) or lp <= 0: r.append(f"held mark invalid for {sym}")
        elif md is None or state.session_index_of.get(md) is None: r.append(f"held mark date unknown for {sym}")
        elif state.session_index_of[md] != state.as_of_session_index: r.append(f"held mark for {sym} is not from the decision session ({md})")
        if p.get("currency", "INR") != "INR": r.append(f"held position {sym} not in INR")
    if r: return Decision(intent.intent_key, "REJECT", tuple(r))
    eq = state.equity()
    cost = intent.quantity * px * (1 + (policy.fee_pct_per_side + policy.slippage_pct_per_side + policy.gap_buffer_pct) / 100)
    if cost > state.cash: r.append(f"insufficient cash: need {cost:.2f}, have {state.cash:.2f}")
    if state.cash - cost < eq * policy.cash_reserve_pct / 100: r.append("breaches cash reserve")
    if eq > 0 and state.peak_equity > 0 and (state.peak_equity - eq) / state.peak_equity * 100 >= policy.max_drawdown_halt_pct:
        r.append("drawdown halt active: no new entries")
    n_pos = len([1 for p in state.positions.values() if p["qty"] > 0])
    if not pos and n_pos >= policy.max_positions: r.append("max positions reached")
    new_val = intent.quantity * px * (1 + policy.gap_buffer_pct / 100)
    cur_val = pos["qty"] * pos["last_price"] if pos else 0.0
    if eq > 0 and (cur_val + new_val) / eq * 100 > policy.max_per_stock_pct: r.append("per-stock exposure cap")
    tot = sum(p["qty"] * p["last_price"] for p in state.positions.values())
    if eq > 0 and (tot + new_val) / eq * 100 > policy.max_total_exposure_pct: r.append("total exposure cap")
    sec = sum(p["qty"] * p["last_price"] for p in state.positions.values() if p.get("sector") == intent.sector)
    if eq > 0 and (sec + new_val) / eq * 100 > policy.max_sector_pct: r.append("sector concentration cap")
    return Decision(intent.intent_key, "REJECT" if r else "ACCEPT", tuple(r) or ("all checks passed",))

def size_buy(state: State, policy: RiskPolicy, price: float) -> int:
    """Single shared sizing rule for daily and evaluator paths: whole shares up to the per-stock cap of equity, with fee/slippage/gap buffer."""
    if policy.max_per_stock_pct is None or not (isinstance(price, (int, float)) and math.isfinite(price) and price > 0): return 0
    eq = state.equity(); buf = 1 + (policy.gap_buffer_pct or 0) / 100
    return int(math.floor(policy.max_per_stock_pct / 100 * eq / (price * buf)))
