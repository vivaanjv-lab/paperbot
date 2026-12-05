"""SQLite Shadow Portfolio: the single authoritative hypothetical record. All fills are HYPOTHETICAL (CHECK constraint).
Restart safe and duplicate safe: intent_key and fill per order are unique; every state change is one transaction."""
import dataclasses, os, sqlite3, json, contextlib, datetime as dt
from .risk import Intent, State, Decision, authorize
from .policy import RiskPolicy

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS cash_ledger(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, kind TEXT, amount REAL, ref TEXT);
CREATE TABLE IF NOT EXISTS runs(run_id TEXT PRIMARY KEY, as_of TEXT, inputs_hash TEXT, status TEXT, created_utc TEXT);
CREATE TABLE IF NOT EXISTS intents(intent_key TEXT PRIMARY KEY, run_id TEXT, session_date TEXT, symbol TEXT, side TEXT,
  quantity INTEGER, ref_price REAL, strategy_version TEXT, sector TEXT, rationale TEXT, research_ref TEXT, created_utc TEXT, cohort_id TEXT);
CREATE TABLE IF NOT EXISTS risk_decisions(intent_key TEXT PRIMARY KEY REFERENCES intents(intent_key), result TEXT CHECK(result IN('ACCEPT','REJECT')),
  reasons TEXT, decided_utc TEXT);
CREATE TABLE IF NOT EXISTS orders(order_id TEXT PRIMARY KEY REFERENCES intents(intent_key), status TEXT CHECK(status IN('PENDING','FILLED','REJECTED')),
  note TEXT, hypothetical INTEGER CHECK(hypothetical=1) DEFAULT 1);
CREATE TABLE IF NOT EXISTS run_commits(seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT UNIQUE);
CREATE TABLE IF NOT EXISTS fills(order_id TEXT PRIMARY KEY REFERENCES orders(order_id), fill_date TEXT, symbol TEXT, side TEXT, quantity INTEGER,
  raw_open REAL, fill_price REAL, fee REAL, slippage_cost REAL, realized_pnl REAL, strategy_version TEXT,
  hypothetical INTEGER CHECK(hypothetical=1) DEFAULT 1);
CREATE TABLE IF NOT EXISTS positions(symbol TEXT PRIMARY KEY, qty INTEGER, avg_cost REAL, sector TEXT, strategy_version TEXT, last_price REAL, mark_date TEXT, currency TEXT DEFAULT 'INR', cohort_id TEXT);
CREATE TABLE IF NOT EXISTS rejections(id INTEGER PRIMARY KEY AUTOINCREMENT, intent_key TEXT, stage TEXT, reason TEXT, ts TEXT);
CREATE TABLE IF NOT EXISTS valuations(date TEXT PRIMARY KEY, cash REAL, positions_value REAL, equity REAL, peak_equity REAL, run_id TEXT);
"""
def _now(): return dt.datetime.now(dt.timezone.utc).isoformat()

class _Rej(Exception):
    def __init__(self, stage, reason): super().__init__(reason); self.stage, self.reason = stage, reason

class ShadowPortfolio:
    def __init__(self, path, initial_cash=None):
        self.con = sqlite3.connect(path, isolation_level=None, timeout=30)
        self.con.execute("PRAGMA busy_timeout=30000")
        self.con.execute("PRAGMA foreign_keys=ON"); self.con.executescript(SCHEMA)
        row = self.con.execute("SELECT value FROM meta WHERE key='initial_cash'").fetchone()
        if row is None:
            if initial_cash is None: raise ValueError("new portfolio needs initial_cash")
            self.con.execute("BEGIN")
            self.con.execute("INSERT INTO meta VALUES('initial_cash',?)", (str(float(initial_cash)),))
            self.con.execute("INSERT INTO cash_ledger(ts,kind,amount,ref) VALUES(?,?,?,?)", (_now(), "INITIAL_SIMULATED_CAPITAL", float(initial_cash), "init"))
            self.con.execute("COMMIT")
        elif initial_cash is not None and float(row[0]) != float(initial_cash):
            raise ValueError("portfolio exists with different initial_cash; refusing to overwrite")

    def cash(self): return self.con.execute("SELECT COALESCE(SUM(amount),0) FROM cash_ledger").fetchone()[0]
    def positions(self):
        return {s: {"qty": q, "sector": sec, "last_price": lp, "avg_cost": ac, "strategy_version": sv, "mark_date": md, "currency": cur, "cohort_id": co}
                for s, q, ac, sec, sv, lp, md, cur, co in self.con.execute("SELECT symbol,qty,avg_cost,sector,strategy_version,last_price,mark_date,currency,cohort_id FROM positions WHERE qty>0")}
    def peak_equity(self):
        r = self.con.execute("SELECT COALESCE(MAX(peak_equity),0) FROM valuations").fetchone()[0]
        return max(r, float(self.con.execute("SELECT value FROM meta WHERE key='initial_cash'").fetchone()[0]))
    def state(self, session_index_of, as_of_index, policy=None, exclude_key=None):
        """Projected state: cash and positions INCLUDE pending hypothetical BUY reservations (fees/slippage/gap buffer) and pending SELL quantities."""
        seen = {k for (k,) in self.con.execute("SELECT intent_key FROM intents")}
        cash, pos, psell = self.cash(), self.positions(), {}
        extra = ((policy.fee_pct_per_side or 0) + (policy.slippage_pct_per_side or 0) + (policy.gap_buffer_pct or 0)) / 100 if policy else 0
        for k, sym, side, q, px, sec, pdate in self.con.execute("SELECT i.intent_key,i.symbol,i.side,i.quantity,i.ref_price,i.sector,i.session_date FROM orders o JOIN intents i ON i.intent_key=o.order_id WHERE o.status='PENDING'"):
            if k == exclude_key: continue
            if side == "BUY":
                cash -= q * px * (1 + extra); p = pos.get(sym) or {"qty": 0, "sector": sec, "last_price": px, "mark_date": pdate, "currency": "INR"}
                pos[sym] = {**p, "qty": p["qty"] + q}
            else: psell[sym] = psell.get(sym, 0) + q
        return State(cash=cash, positions=pos, peak_equity=self.peak_equity(), seen_intent_keys=seen,
                     as_of_session_index=as_of_index, session_index_of=session_index_of, pending_sells=psell)

    # ---- transactions: one outermost BEGIN IMMEDIATE; nested operations use SAVEPOINTs, so a whole day can commit or roll back as one unit
    _depth = 0
    @contextlib.contextmanager
    def _tx(self):
        if self._depth == 0:
            self.con.execute("BEGIN IMMEDIATE"); self._depth = 1
            try: yield
            except BaseException: self.con.execute("ROLLBACK"); raise
            else: self.con.execute("COMMIT")
            finally: self._depth = 0
        else:
            name = f"sp{self._depth}"; self.con.execute(f"SAVEPOINT {name}"); self._depth += 1
            try: yield
            except BaseException: self.con.execute(f"ROLLBACK TO {name}"); self.con.execute(f"RELEASE {name}"); raise
            else: self.con.execute(f"RELEASE {name}")
            finally: self._depth -= 1
    def day_tx(self): return self._tx()

    def start_run(self, run_id, as_of, inputs_hash):
        r = self.con.execute("SELECT inputs_hash,status FROM runs WHERE run_id=?", (run_id,)).fetchone()
        if r:
            if r[0] != inputs_hash: raise ValueError("run_id exists with different frozen inputs")
            return r[1]
        self.con.execute("INSERT OR IGNORE INTO runs VALUES(?,?,?,?,?)", (run_id, as_of, inputs_hash, "STARTED", _now()))
        r = self.con.execute("SELECT inputs_hash,status FROM runs WHERE run_id=?", (run_id,)).fetchone()
        if r[0] != inputs_hash: raise ValueError("run_id exists with different frozen inputs")
        return r[1]
    def run_status(self, run_id):
        r = self.con.execute("SELECT status FROM runs WHERE run_id=?", (run_id,)).fetchone(); return r[0] if r else None
    def finish_run(self, run_id):
        self.con.execute("UPDATE runs SET status='DONE' WHERE run_id=?", (run_id,)); self.con.execute("INSERT OR IGNORE INTO run_commits(run_id) VALUES(?)", (run_id,))

    def submit(self, run_id, intent: Intent, policy: RiskPolicy, session_index_of, as_of_index, rationale="", research_ref="", allow_synthetic_policy=False):
        """Record the intent, run the governor, record decision + pending order or rejection. Idempotent on intent_key. State read + decision + writes under one write lock."""
        ex = self.con.execute("SELECT result,reasons FROM risk_decisions WHERE intent_key=?", (intent.intent_key,)).fetchone()
        if ex: return Decision(intent.intent_key, ex[0], tuple(json.loads(ex[1])))
        with self._tx():
            ex = self.con.execute("SELECT result,reasons FROM risk_decisions WHERE intent_key=?", (intent.intent_key,)).fetchone()
            if ex: return Decision(intent.intent_key, ex[0], tuple(json.loads(ex[1])))
            st = self.state(session_index_of, as_of_index, policy)
            d = authorize(intent, st, policy, allow_synthetic_policy)
            self.con.execute("INSERT INTO intents VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", (intent.intent_key, run_id, intent.price_date, intent.symbol, intent.side,
                intent.quantity, intent.ref_price, intent.strategy_version, intent.sector, rationale, research_ref, _now(), intent.cohort_id))
            self.con.execute("INSERT INTO risk_decisions VALUES(?,?,?,?)", (intent.intent_key, d.result, json.dumps(list(d.reasons)), _now()))
            if d.result == "ACCEPT":
                self.con.execute("INSERT INTO orders(order_id,status,note) VALUES(?,?,?)", (intent.intent_key, "PENDING", "hypothetical order, awaiting next-session fill"))
            else:
                self.con.execute("INSERT INTO orders(order_id,status,note) VALUES(?,?,?)", (intent.intent_key, "REJECTED", "risk governor reject"))
                for reason in d.reasons: self.con.execute("INSERT INTO rejections(intent_key,stage,reason,ts) VALUES(?,?,?,?)", (intent.intent_key, "risk", reason, _now()))
        return d

    def fill(self, intent_key, fill_date, raw_open, fee_pct, slip_pct, recheck=None):
        """Hypothetical fill at next-session open +/- slippage. Idempotent. Any refusal is an explicit REJECTED order with a reason."""
        if recheck is None and os.environ.get("V1_TEST_FIXTURES") != "1":
            raise PermissionError("fill() requires the qualified execution context supplied by the daily run (fill-time risk re-check); direct unqualified fills are test-only")
        o = self.con.execute("SELECT status FROM orders WHERE order_id=?", (intent_key,)).fetchone()
        if o is None: raise KeyError(intent_key)
        if o[0] != "PENDING": return o[0]
        dec = self.con.execute("SELECT result FROM risk_decisions WHERE intent_key=?", (intent_key,)).fetchone()
        if not dec or dec[0] != "ACCEPT": return self._reject_order(intent_key, "fill", "no ACCEPT risk decision on record; refusing to fill")
        sym, side, qty, sector, sv, cohort = self.con.execute("SELECT symbol,side,quantity,sector,strategy_version,cohort_id FROM intents WHERE intent_key=?", (intent_key,)).fetchone()
        if not (isinstance(raw_open, (int, float)) and raw_open == raw_open and raw_open > 0):
            return self._reject_order(intent_key, "fill", "missing or invalid next-session open price")
        px = raw_open * (1 + slip_pct / 100) if side == "BUY" else raw_open * (1 - slip_pct / 100)
        fee = px * qty * fee_pct / 100; slipc = abs(px - raw_open) * qty
        try:
            with self._tx():
                o2 = self.con.execute("SELECT status FROM orders WHERE order_id=?", (intent_key,)).fetchone()[0]
                if o2 != "PENDING": return o2
                pos = self.con.execute("SELECT qty,avg_cost FROM positions WHERE symbol=?", (sym,)).fetchone()
                if side == "BUY" and recheck is not None:   # fill-time risk re-check at the ACTUAL fill price and fill-date state
                    from .fillqual import fill_time_authorize
                    policy, sess_idx, as_idx, allow_syn = recheck[:4]; opens = recheck[4] if len(recheck) > 4 else {}
                    st = self.state(sess_idx, as_idx, dataclasses.replace(policy, gap_buffer_pct=0.0), exclude_key=intent_key)
                    d2 = fill_time_authorize(st, policy, intent_key, sym, qty, px, sv, fill_date, sector, cohort, opens, allow_syn)
                    if d2.result != "ACCEPT": raise _Rej("fill_risk", "; ".join(d2.reasons))
                if side == "BUY":
                    total = px * qty + fee
                    cash = self.con.execute("SELECT COALESCE(SUM(amount),0) FROM cash_ledger").fetchone()[0]
                    if total > cash + 1e-9: raise _Rej("fill", f"cash insufficient at fill: need {total:.2f}, have {cash:.2f}")
                    q0, c0 = pos if pos else (0, 0.0)
                    nq = q0 + qty; nc = (q0 * c0 + total) / nq
                    self.con.execute("INSERT OR REPLACE INTO positions VALUES(?,?,?,?,?,?,?,?,?)", (sym, nq, nc, sector, sv, px, fill_date, "INR", cohort))
                    self.con.execute("INSERT INTO cash_ledger(ts,kind,amount,ref) VALUES(?,?,?,?)", (_now(), "HYPOTHETICAL_BUY", -total, intent_key)); pnl = None
                else:
                    held = pos[0] if pos else 0
                    if qty > held: raise _Rej("fill", f"sell {qty} exceeds held {held}")
                    proceeds = px * qty - fee; pnl = proceeds - pos[1] * qty
                    self.con.execute("UPDATE positions SET qty=qty-?, last_price=?, mark_date=? WHERE symbol=?", (qty, px, fill_date, sym))
                    self.con.execute("INSERT INTO cash_ledger(ts,kind,amount,ref) VALUES(?,?,?,?)", (_now(), "HYPOTHETICAL_SELL", proceeds, intent_key))
                self.con.execute("INSERT INTO fills VALUES(?,?,?,?,?,?,?,?,?,?,?,1)", (intent_key, fill_date, sym, side, qty, raw_open, px, fee, slipc, pnl, sv))
                self.con.execute("UPDATE orders SET status='FILLED', note='HYPOTHETICAL fill, not a broker order' WHERE order_id=?", (intent_key,))
        except _Rej as r: return self._reject_order(intent_key, r.stage, r.reason)
        return "FILLED"

    def block_order(self, intent_key, stage, reason):
        """Explicitly close a still-PENDING order as REJECTED with a reason (blocked or missed fill). No-op if not pending."""
        o = self.con.execute("SELECT status FROM orders WHERE order_id=?", (intent_key,)).fetchone()
        if o is None or o[0] != "PENDING": return o[0] if o else None
        return self._reject_order(intent_key, stage, reason)

    def _reject_order(self, intent_key, stage, reason):
        with self._tx():
            self.con.execute("UPDATE orders SET status='REJECTED', note=? WHERE order_id=?", (reason, intent_key))
            self.con.execute("INSERT INTO rejections(intent_key,stage,reason,ts) VALUES(?,?,?,?)", (intent_key, stage, reason, _now()))
        return "REJECTED"

    def value(self, date, prices, run_id=""):
        """Mark to market with closing prices (missing price keeps last known and is returned as stale list). Idempotent per date."""
        with self._tx():
            pos = self.positions(); stale = []; pv = 0.0
            for s, p in pos.items():
                px = prices.get(s)
                if px is None or px != px: stale.append(s); px = p["last_price"]
                else: self.con.execute("UPDATE positions SET last_price=?, mark_date=? WHERE symbol=?", (px, date, s))
                pv += p["qty"] * px
            cash = self.cash(); eq = cash + pv; peak = max(self.peak_equity(), eq)
            self.con.execute("INSERT OR REPLACE INTO valuations VALUES(?,?,?,?,?,?)", (date, cash, pv, eq, peak, run_id))
        return {"date": date, "cash": cash, "positions_value": pv, "equity": eq, "stale_symbols": stale}

    def unrealized(self):
        return {s: (p["last_price"] - p["avg_cost"]) * p["qty"] for s, p in self.positions().items()}
    def realized(self):
        return self.con.execute("SELECT COALESCE(SUM(realized_pnl),0) FROM fills").fetchone()[0]
