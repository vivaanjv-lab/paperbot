"""Risk policy fields. ALL activation values are intentionally None: they need the user's explicit approval.
Nothing in this package sets them. Tests use SYNTHETIC fixtures (synthetic=True) that are not user values."""
from dataclasses import dataclass, field, fields
from typing import Optional
import math, os, re

@dataclass(frozen=True)
class RiskPolicy:
    max_positions: Optional[int] = None
    max_per_stock_pct: Optional[float] = None        # of total equity, 0-100
    max_total_exposure_pct: Optional[float] = None   # of total equity, 0-100
    max_sector_pct: Optional[float] = None           # of total equity, 0-100
    cash_reserve_pct: Optional[float] = None         # of total equity kept as cash, 0-100
    max_drawdown_halt_pct: Optional[float] = None    # block new entries when drawdown from peak >= this
    stale_price_max_sessions: Optional[int] = None   # price older than this many sessions => reject
    fee_pct_per_side: Optional[float] = None
    slippage_pct_per_side: Optional[float] = None
    gap_buffer_pct: Optional[float] = None           # extra % added to BUY price for gap risk between decision close and next open
    authorized_strategy_versions: tuple = ()         # e.g. ("sma_crossover@v1",)
    approved_by_user_at: Optional[str] = None        # set only after the user approves actual values
    synthetic: bool = False                          # test fixture marker; never a user value

    def missing(self):
        req = [f.name for f in fields(self) if f.name not in ("approved_by_user_at", "synthetic", "authorized_strategy_versions")]
        m = [n for n in req if getattr(self, n) is None]
        if not self.authorized_strategy_versions: m.append("authorized_strategy_versions")
        return m

    def invalid(self):
        """Type/bounds/finite/cross-field validation of every SET field. Returns list of problems (empty = consistent). Unset (None) fields are reported by missing()."""
        p = []
        def num(n, lo=None, hi=None, lo_open=False, integer=False):
            v = getattr(self, n)
            if v is None: return None
            if isinstance(v, bool) or not isinstance(v, (int, float)) or (integer and not isinstance(v, int)): p.append(f"{n} must be {'an int' if integer else 'a real number'} (got {type(v).__name__})"); return None
            if not math.isfinite(v): p.append(f"{n} must be finite"); return None
            if lo is not None and (v < lo or (lo_open and v == lo)): p.append(f"{n} must be {'>' if lo_open else '>='} {lo}"); return None
            if hi is not None and v > hi: p.append(f"{n} must be <= {hi}"); return None
            return v
        mp = num("max_positions", 1, 50, integer=True)
        ps, tot, sec = num("max_per_stock_pct", 0, 100, True), num("max_total_exposure_pct", 0, 100, True), num("max_sector_pct", 0, 100, True)
        res = num("cash_reserve_pct", 0, 100); num("max_drawdown_halt_pct", 0, 100, True); num("stale_price_max_sessions", 0, 20, integer=True)
        for n in ("fee_pct_per_side", "slippage_pct_per_side", "gap_buffer_pct"): num(n, 0, 10)
        if ps is not None and tot is not None and ps > tot: p.append("max_per_stock_pct must be <= max_total_exposure_pct")
        if ps is not None and sec is not None and ps > sec: p.append("max_per_stock_pct must be <= max_sector_pct")
        if res is not None and tot is not None and res + tot > 100 + 1e-9: p.append("cash_reserve_pct + max_total_exposure_pct must be <= 100")
        a = self.authorized_strategy_versions
        if not isinstance(a, tuple) or not all(isinstance(x, str) and re.fullmatch(r"[a-z_]+@v[0-9]+", x) for x in a): p.append("authorized_strategy_versions must be a tuple of 'template@vN' strings")
        if self.approved_by_user_at is not None and (not isinstance(self.approved_by_user_at, str) or not self.approved_by_user_at.strip()): p.append("approved_by_user_at must be a non-empty string")
        if not isinstance(self.synthetic, bool): p.append("synthetic must be a bool")
        return p

    def activation_state(self, allow_synthetic=False):
        """Returns (usable, reason). Real use requires every value set AND approved_by_user_at. Synthetic only if allow_synthetic."""
        m = self.missing()
        if m: return False, "policy values unset: " + ",".join(m)
        bad = self.invalid()
        if bad: return False, "policy values invalid: " + "; ".join(bad)
        if self.synthetic:
            ok = bool(allow_synthetic) and os.environ.get("V1_TEST_FIXTURES") == "1"   # soft guard: only the test package sets this
            return (ok, "synthetic fixture" if ok else "synthetic fixture not allowed outside tests")
        if not self.approved_by_user_at: return False, "policy not approved by user"
        return True, "ok"
