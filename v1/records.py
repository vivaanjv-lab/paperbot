"""Research/screening/universe records, in the same SQLite file as the Shadow Portfolio. Recommendation, proposal and portfolio action are SEPARATE tables."""
import json, hashlib, datetime as dt
SCHEMA = """
CREATE TABLE IF NOT EXISTS universe_snapshots(snapshot_date TEXT, symbol TEXT, yahoo_symbol TEXT, name TEXT, sector TEXT, isin TEXT, source TEXT, retrieved_utc TEXT, note TEXT,
  PRIMARY KEY(snapshot_date, symbol));
CREATE TABLE IF NOT EXISTS data_provenance(run_id TEXT, symbol TEXT, source TEXT, retrieval_started_utc TEXT, retrieval_finished_utc TEXT, rows INTEGER, first_bar TEXT, last_bar TEXT,
  status TEXT, error TEXT, PRIMARY KEY(run_id, symbol));
CREATE TABLE IF NOT EXISTS screening_results(run_id TEXT, symbol TEXT, rules_version TEXT, dq_state TEXT, dq_reasons TEXT, eligible INTEGER, reject_reason TEXT, setup TEXT,
  close REAL, sma50 REAL, sma200 REAL, ret63 REAL, rsi14 REAL, median_traded_value REAL, score REAL, rank REAL, shortlisted INTEGER, PRIMARY KEY(run_id, symbol));
CREATE TABLE IF NOT EXISTS research_runs(research_id TEXT PRIMARY KEY, run_id TEXT, symbol TEXT, status TEXT, recommendation TEXT, report_path TEXT, model TEXT, provider TEXT,
  started_utc TEXT, finished_utc TEXT, latency_s REAL, tokens INTEGER, missing_sources TEXT, evidence_refs TEXT, prompt_config_version TEXT, error TEXT);
CREATE TABLE IF NOT EXISTS strategy_proposals(proposal_id TEXT PRIMARY KEY, run_id TEXT, symbol TEXT, research_id TEXT, raw TEXT, valid INTEGER, reasons TEXT, action TEXT,
  strategy_version TEXT, cohort_id TEXT, params TEXT);
CREATE TABLE IF NOT EXISTS portfolio_actions(action_id TEXT PRIMARY KEY, run_id TEXT, symbol TEXT, proposal_id TEXT, side TEXT, quantity INTEGER, note TEXT);
CREATE TABLE IF NOT EXISTS strategy_cohorts(cohort_id TEXT PRIMARY KEY, strategy_version TEXT, params TEXT, frozen_utc TEXT, first_research_id TEXT);
CREATE TABLE IF NOT EXISTS run_locks(run_id TEXT PRIMARY KEY, owner TEXT, acquired_epoch REAL, lease_s REAL);
CREATE TABLE IF NOT EXISTS run_commits(seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT UNIQUE);
CREATE TABLE IF NOT EXISTS run_reports(run_id TEXT PRIMARY KEY, report TEXT, created_utc TEXT);
CREATE TABLE IF NOT EXISTS llm_calls(call_id TEXT PRIMARY KEY, run_id TEXT, symbol TEXT, kind TEXT, status TEXT, started_utc TEXT, finished_utc TEXT, error TEXT);
CREATE TABLE IF NOT EXISTS llm_call_attempts(call_id TEXT, attempt INTEGER, started_utc TEXT, finished_utc TEXT, status TEXT, note TEXT, PRIMARY KEY(call_id, attempt));
CREATE TABLE IF NOT EXISTS held_reviews(run_id TEXT, symbol TEXT, status TEXT, detail TEXT, PRIMARY KEY(run_id, symbol));
"""
def now(): return dt.datetime.now(dt.timezone.utc).isoformat()
def init(con): con.executescript(SCHEMA)

class RunInProgress(RuntimeError): pass
class StaleDay(RuntimeError): pass

def check_chronology(con, as_of):
    """Global single-timeline guard: a day may not commit (or even stage) once a LATER as_of is DONE. Same-day re-run is handled as idempotent before this is reached."""
    r = con.execute("SELECT run_id, as_of FROM runs WHERE status='DONE' AND as_of > ? ORDER BY as_of DESC LIMIT 1", (as_of,)).fetchone()
    if r: raise StaleDay(f"{as_of} is earlier than already-committed {r[1]} ({r[0]}); a later day has mutated the portfolio, refusing out-of-order commit")

def _pid_alive(owner):
    import os
    try: os.kill(int(str(owner).split(':')[0]), 0); return True
    except ProcessLookupError: return False
    except Exception: return True   # unknown/permission: assume alive (fail closed)

def start_call(con, call_id, run_id, symbol, kind):
    """Record a research/proposal call start. A first start inserts the row. Re-starting a STARTED row (opt-in qualification resume only) archives the interrupted attempt with its ORIGINAL timestamps into llm_call_attempts, then marks a NEW attempt. Returns the attempt number."""
    r = con.execute("SELECT status, started_utc, finished_utc FROM llm_calls WHERE call_id=?", (call_id,)).fetchone()
    if r is None:
        con.execute("INSERT INTO llm_calls VALUES(?,?,?,?,?,?,?,?)", (call_id, run_id, symbol, kind, "STARTED", now(), None, None)); return 1
    n = (con.execute("SELECT COALESCE(MAX(attempt),0) FROM llm_call_attempts WHERE call_id=?", (call_id,)).fetchone()[0]) + 1
    con.execute("INSERT INTO llm_call_attempts VALUES(?,?,?,?,?,?)", (call_id, n, r[1], r[2], "INTERRUPTED", "no stored result; superseded by a new attempt (re-issue of a read-only call, not an exact resume)"))
    con.execute("UPDATE llm_calls SET status='STARTED', started_utc=?, finished_utc=NULL, error=NULL WHERE call_id=?", (now(), call_id)); return n + 1

def acquire_run_lock(con, run_id, lease_s=1800, take_over_dead=False):
    """Single-writer guard per day run. Atomic via BEGIN IMMEDIATE; an unexpired lease held by another owner raises RunInProgress. A crashed owner's lease expires."""
    import os, time, uuid
    owner = f"{os.getpid()}:{uuid.uuid4().hex[:8]}"; now = time.time()
    con.execute("BEGIN IMMEDIATE")
    try:
        row = con.execute("SELECT owner, acquired_epoch, lease_s FROM run_locks WHERE run_id=?", (run_id,)).fetchone()
        if row and row[1] + row[2] > now and take_over_dead and not _pid_alive(row[0]): row = None   # opt-in: the owner process on THIS host is gone (crashed), take over
        if row and row[1] + row[2] > now: con.execute("ROLLBACK"); raise RunInProgress(f"{run_id} is being run by {row[0]}")
        con.execute("INSERT OR REPLACE INTO run_locks VALUES(?,?,?,?)", (run_id, owner, now, lease_s)); con.execute("COMMIT")
    except RunInProgress: raise
    except BaseException:
        try: con.execute("ROLLBACK")
        except Exception: pass
        raise
    return owner

def lock_held(con, run_id, owner):
    row = con.execute("SELECT owner FROM run_locks WHERE run_id=?", (run_id,)).fetchone(); return bool(row and row[0] == owner)

def release_run_lock(con, run_id, owner):
    try: con.execute("DELETE FROM run_locks WHERE run_id=? AND owner=?", (run_id, owner))
    except Exception: pass
def hash_json(o): return hashlib.sha256(json.dumps(o, sort_keys=True, default=str).encode()).hexdigest()

class CohortConflict(ValueError): pass
def bind_cohort(con, cohort_id, version, params, research_id):
    """Cohorts are IMMUTABLE: same id must carry the same version and params. Never INSERT OR IGNORE blindly."""
    pj = json.dumps(params, sort_keys=True)
    row = con.execute("SELECT strategy_version, params FROM strategy_cohorts WHERE cohort_id=?", (cohort_id,)).fetchone()
    if row:
        if row[0] != version or json.dumps(json.loads(row[1]), sort_keys=True) != pj: raise CohortConflict(f"cohort {cohort_id} already frozen with different version/params")
        return "EXISTING"
    con.execute("INSERT INTO strategy_cohorts VALUES(?,?,?,?,?)", (cohort_id, version, pj, now(), research_id)); return "NEW"
