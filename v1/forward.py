"""Forward-daily safety helpers (used by daily_forward.py). No model calls.
Prospective mode = the latest CLOSED official session, current inputs, frozen once, reused on rerun. Historical mode = explicit past session, labelled qualification with no forward commitment.
Prices are for the as_of session; research/news/fundamentals are read at the invocation time (the research cutoff), which is later than the session. That is recorded, never described as point-in-time for the session."""
import os, json, hashlib, sqlite3, datetime as dt
import pandas as pd
from . import nse_calendar as cal, universe
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
class ForwardRefused(Exception): pass

def latest_closed_session(now):
    d = pd.Timestamp(now.astimezone(IST).date())
    if cal.is_session(d) and (now.astimezone(IST).hour, now.astimezone(IST).minute) < (16, 30): d -= pd.Timedelta(days=1)
    while not cal.is_session(d): d -= pd.Timedelta(days=1)
    return str(d.date())

def next_session(as_of):
    d = pd.Timestamp(as_of) + pd.Timedelta(days=1)
    for _ in range(14):
        try:
            if cal.is_session(d): return str(d.date())
        except cal.CalendarUnverified: return None   # beyond verified calendar: unknown, stated as unknown
        d += pd.Timedelta(days=1)
    return None

def resolve_mode(as_of_arg, historical, now):
    lcs = latest_closed_session(now)
    if as_of_arg is None:
        if historical: raise ForwardRefused("--historical-qualification needs an explicit --as-of")
        return "prospective", lcs
    if not cal.is_session(as_of_arg): raise ForwardRefused(f"{as_of_arg} is not an official NSE session")
    if historical:
        if as_of_arg > lcs: raise ForwardRefused(f"{as_of_arg} is after the latest closed session {lcs}: refused")
        return "historical", as_of_arg
    if as_of_arg != lcs: raise ForwardRefused(f"--as-of {as_of_arg} is not the latest closed session ({lcs}); a past, still-open or future session is refused in prospective mode. Use --historical-qualification for a past session (labelled qualification, no forward commitment)")
    return "prospective", as_of_arg

OPEN_IST = (9, 15); STAGING_MARGIN_MIN = 5   # NSE cash open; decisions must be finished this long before it so staging/commit also precedes the open

def open_utc(session):
    """Open of an official session as an aware UTC datetime (None if the session is unknown)."""
    if session is None: return None
    return dt.datetime.fromisoformat(session).replace(hour=OPEN_IST[0], minute=OPEN_IST[1], tzinfo=IST).astimezone(dt.timezone.utc)

def decision_deadline(as_of):
    o = open_utc(next_session(as_of)); return None if o is None else o - dt.timedelta(minutes=STAGING_MARGIN_MIN)

def check_window(now, as_of, mode):
    """Prospective decision generation is refused once the next eligible session's open has (almost) arrived. Fresh research can never authorize an already-past open."""
    if mode != "prospective": return
    d = decision_deadline(as_of)
    if d is None: raise ForwardRefused("next eligible session unknown (beyond the verified calendar): refusing prospective decisions")
    if now >= d: raise ForwardRefused(f"the next eligible session open ({open_utc(next_session(as_of)).isoformat()}) has passed or is within {STAGING_MARGIN_MIN} min: no new prospective research/decisions can be generated for it")

def guard(fn, as_of, clock, cap_path=None):
    """Wrap a research/proposal function: refuses before AND after the call if the decision deadline is reached, so a long run crossing the open yields no decision. Records the actual start/finish of every call."""
    def wrapped(*a, **k):
        t0 = clock(); check_window(t0, as_of, "prospective"); _cap(cap_path, "call_started_utc", t0)
        out = fn(*a, **k); t1 = clock(); _cap(cap_path, "last_call_finished_utc", t1)
        check_window(t1, as_of, "prospective")   # finished at/after the deadline: the result is discarded (recorded as an error by run_daily)
        return out
    return wrapped

def _cap(path, key, t):
    if not path: return
    c = json.load(open(path)) if os.path.exists(path) else {}
    c.setdefault("first_call_started_utc", t.isoformat()) if key == "call_started_utc" else None; c[key] = t.isoformat(); json.dump(c, open(path, "w"), indent=1)

def capture_gate(path, now):
    """Execute-mode rerun rule: research capture is its own record (started/finished). A finished capture is never re-captured under the old price freeze."""
    if os.path.exists(path):
        c = json.load(open(path))
        if c.get("status") == "finished": raise ForwardRefused(f"research was already captured and finished at {c.get('finished_utc')}; a rerun reuses those frozen research/decision artifacts, new live research is refused")
        return c   # interrupted capture: resume allowed only while the window is open (checked separately), original start preserved
    json.dump({"status": "started", "started_utc": now.isoformat()}, open(path, "w"), indent=1); return None

def capture_finish(path, now):
    if path and os.path.exists(path): c = json.load(open(path)); c["status"] = "finished"; c["finished_utc"] = now.isoformat(); json.dump(c, open(path, "w"), indent=1)

def chronology(as_of, price_inputs_frozen_utc, mode, research=None):
    r = research or {}; nxt = next_session(as_of); dl = decision_deadline(as_of)
    return {"mode": mode, "price_session": as_of, "price_inputs_frozen_utc": price_inputs_frozen_utc, "research_started_utc": r.get("started_utc"), "research_finished_utc": r.get("finished_utc"),
            "next_eligible_fill_session": nxt, "next_session_open_utc": None if nxt is None else open_utc(nxt).isoformat(), "decision_deadline_utc": None if dl is None else dl.isoformat(),
            "note": "price inputs are for price_session and were frozen at price_inputs_frozen_utc; that is NOT a research cutoff. Research/news/fundamentals are read live when research runs; the actual research start/finish times are recorded separately and a decision is eligible only if it finished before decision_deadline_utc (next-session open minus a staging margin). Orders are hypothetical and fill only at the open of next_eligible_fill_session. Research is not point-in-time for the session" + ("; HISTORICAL qualification: no forward commitment, current-day inputs applied to a past session" if mode == "historical" else "")}

def _sha(b): return hashlib.sha256(b if isinstance(b, bytes) else b.encode()).hexdigest()
def _wx(path, data):
    with open(path, "xb") as f: f.write(data if isinstance(data, bytes) else data.encode())   # exclusive create: never overwrite a frozen input

def freeze_inputs(root, as_of, mode, fetch_universe, fetch_bars, now_utc, bundled_universe=None):
    """-> (frames, rows, prov, manifest, reused). Existing frozen inputs are reused (hash-verified) or the call fails closed; nothing is ever overwritten."""
    inp = os.path.join(root, "inputs"); mp = os.path.join(inp, "manifest.json")
    if os.path.exists(mp):
        m = json.load(open(mp))
        if m.get("as_of") != as_of or m.get("mode") != mode: raise ForwardRefused("frozen inputs exist for a different as_of/mode: refusing to mutate or reuse them")
        for rel, h in m["sha256"].items():
            p = os.path.join(inp, rel)
            if not os.path.exists(p) or _sha(open(p, "rb").read()) != h: raise ForwardRefused(f"frozen input {rel} is missing or changed: failing closed")
        return (*_load(inp, m), m, True)
    os.makedirs(os.path.join(inp, "bars"), exist_ok=False)
    uni_note = None
    try: txt = fetch_universe(); src = "niftyindices live"; retrieved = now_utc
    except Exception as e:
        if mode == "prospective": raise ForwardRefused(f"current Nifty 50 membership could not be fetched ({type(e).__name__}); prospective mode fails closed (an old dated list is not current membership)")
        if bundled_universe is None: raise ForwardRefused("no universe source")
        txt, retrieved = bundled_universe[0], bundled_universe[1]; src = "bundled dated snapshot"
        uni_note = f"membership is the bundled snapshot dated {bundled_universe[1]}, NOT validated as the effective membership on {as_of}"
    rows = universe.parse_constituents_csv(txt, retrieved[:10], retrieved_utc=retrieved)   # snapshot date = retrieval date, not the session date
    probs = universe.validate_snapshot(rows)
    if probs: raise ForwardRefused(f"universe snapshot invalid: {probs}")
    syms = [r["yahoo_symbol"] for r in rows]
    frames, prov = fetch_bars(syms, as_of)
    sha = {}
    _wx(os.path.join(inp, "universe.csv"), txt); sha["universe.csv"] = _sha(txt)
    for s, df in frames.items():
        b = df.to_csv().encode(); _wx(os.path.join(inp, "bars", s + ".csv"), b); sha[f"bars/{s}.csv"] = _sha(b)
    pj = json.dumps(prov, indent=1, default=str); _wx(os.path.join(inp, "bars_provenance.json"), pj); sha["bars_provenance.json"] = _sha(pj)
    m = {"as_of": as_of, "mode": mode, "price_inputs_frozen_utc": now_utc, "universe_source": src, "universe_retrieved_utc": retrieved, "universe_note": uni_note, "symbols_acquired": sorted(frames), "sha256": sha}
    _wx(mp, json.dumps(m, indent=1))
    return (*_load(inp, m), m, False)

def _load(inp, m):
    txt = open(os.path.join(inp, "universe.csv")).read()
    rows = universe.parse_constituents_csv(txt, m["universe_retrieved_utc"][:10], retrieved_utc=m["universe_retrieved_utc"])
    frames = {s: pd.read_csv(os.path.join(inp, "bars", s + ".csv"), index_col=0, parse_dates=True) for s in m["symbols_acquired"]}
    return frames, rows, json.load(open(os.path.join(inp, "bars_provenance.json")))

def dry_copy(db, dest):
    """Consistent copy of a live (possibly WAL) SQLite DB via the SQLite backup API; the source is opened read-only and never modified."""
    if not os.path.exists(db): return False
    src = sqlite3.connect(f"file:{db}?mode=ro", uri=True); dst = sqlite3.connect(dest)
    try: src.backup(dst)
    finally: dst.close(); src.close()
    return True

PORTFOLIO_DB = "v1_runs/forward_portfolio.db"   # the ONE persistent simulated portfolio (cash and holdings carry across sessions)
def resolve_db(opt_db, mode, root):
    """Prospective default: one stable portfolio DB across all sessions (per-session dirs hold inputs/outputs only). Historical default: its own qualification DB inside its run dir, never the persistent portfolio."""
    if opt_db: return opt_db
    return PORTFOLIO_DB if mode == "prospective" else os.path.join(root, "historical_qualification.db")

# ---------------- durable qualification mode (dry-run that survives a kill) ----------------
def qual_binding(manifest, policy_json, model, prompt, mode, as_of):
    """Identity a persistent qualification DB is bound to: frozen-input manifest, policy, model, prompt config. A rerun with any difference fails closed."""
    return {"as_of": as_of, "mode": mode, "manifest_sha256": _sha(json.dumps(manifest, sort_keys=True, default=str)), "policy_sha256": _sha(json.dumps(policy_json, sort_keys=True, default=str)), "model": model, "prompt": prompt}

def qual_prepare(qdir, portfolio_db, binding):
    """-> (qual_db_path, resumed). First call: makes qdir, copies the portfolio DB through the SQLite backup API (source read-only; an absent portfolio gives a fresh DB) and writes binding.json (exclusive create). Later calls: the binding must match exactly or ForwardRefused; the qual DB is reused (completed stages are not repeated). The portfolio DB is never written."""
    os.makedirs(qdir, exist_ok=True); qdb = os.path.join(qdir, "qual.db"); bp = os.path.join(qdir, "binding.json")
    if os.path.exists(bp):
        old = json.load(open(bp))
        if old != binding: raise ForwardRefused("qualification dir is bound to different inputs/policy/model/prompt: " + ", ".join(k for k in sorted(set(old) | set(binding)) if old.get(k) != binding.get(k)) + "; refusing to reuse it")
        if not os.path.exists(qdb): raise ForwardRefused("qualification binding exists but qual.db is missing: failing closed")
        return qdb, True
    if os.path.exists(qdb): raise ForwardRefused("qual.db exists without binding.json: failing closed")
    dry_copy(portfolio_db, qdb)
    with open(bp, "x") as f: json.dump(binding, f, indent=1, sort_keys=True)
    return qdb, False

def capture_attempt(path, now, pid):
    """Append a new attempt record to the research capture; the original first_call_started_utc and earlier attempts are never rewritten."""
    c = json.load(open(path)) if os.path.exists(path) else {}
    c.setdefault("attempts", []).append({"started_utc": now.isoformat(), "pid": pid}); json.dump(c, open(path, "w"), indent=1)
