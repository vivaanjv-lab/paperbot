"""Daily research + portfolio-decision command (library function). ALL decision-material inputs are frozen per run_id (inputs_hash); re-running the same run_id with the same
inputs is a no-op, with different inputs it raises. Real research/proposal functions are injected; without them the day records screening and 'research not run' and makes no entry trades.
ONE canonical official-calendar window frame per symbol (dataquality.build) feeds screening, signals and held-position exits."""
import os, json, math, hashlib, glob
import pandas as pd
from . import records, nse_calendar as cal, dataquality as dq
from .portfolio import ShadowPortfolio
from .policy import RiskPolicy
from .risk import Intent, size_buy
from .fillqual import bar_check
from .screening import screen, SCREEN_RULES
from .strategy import validate_v1, VERSION_TAG
from .signals import make_signals

def code_hash():
    here = os.path.dirname(__file__); h = hashlib.sha256()
    for f in sorted(glob.glob(os.path.join(here, "*.py"))) + [os.path.join(here, "..", "strategy_bridge.py")]:
        h.update(os.path.basename(f).encode()); h.update(open(f, "rb").read())
    return h.hexdigest()

def settle_pending(sp, fill_date, opens, fee_pct, slip_pct, recheck=None, qualify=None):
    """Fill pending hypothetical orders decided BEFORE fill_date at that session's raw open. Idempotent. qualify(symbol, decision_date) -> (ok, reason) must pass for EVERY fill (calendar,
    per-symbol canonical data/basis quality, and fill_date being the FIRST eligible session); otherwise the order is closed as an explicit blocked/missed fill, never filled at a later open."""
    rows = sp.con.execute("SELECT i.intent_key, i.symbol, i.session_date FROM orders o JOIN intents i ON i.intent_key=o.order_id WHERE o.status='PENDING' AND i.session_date < ? ORDER BY i.intent_key", (fill_date,)).fetchall()
    if recheck is not None and len(recheck) == 4: recheck = (*recheck, opens)
    out = {}
    for k, s, dd in rows:
        ok, why = qualify(s, dd) if qualify else (False, "no qualification function supplied (fail closed)")
        out[k] = sp.fill(k, fill_date, opens.get(s, float("nan")), fee_pct, slip_pct, recheck) if ok else sp.block_order(k, "fill_blocked", why)
    return out

def _frame_hash(df): return hashlib.sha256(pd.util.hash_pandas_object(df, index=True).values.tobytes()).hexdigest()

def run_daily(db_path, as_of, frames, universe_rows, policy: RiskPolicy, out_dir, research_fn=None, proposal_fn=None, unavailable=(),
              initial_cash=100000.0, allow_synthetic_policy=False, provenance=(), verified_overrides=None, accepted_gaps=None, research_config=None, supplement_df=None, _fault=None, lock_lease_s=1800, precommit=None, reissue_interrupted=False, take_over_dead_lock=False):   # precommit: optional zero-arg callable returning True while NEW decisions are still allowed; evaluated inside the commit transaction immediately before new intents are submitted
    fault = _fault or (lambda phase: None)
    os.makedirs(out_dir, exist_ok=True); run_id = f"daily-{as_of}"
    if (research_fn or proposal_fn) and not research_config: raise ValueError("research_config (provider/model/prompt/budget identifiers) is required when research or proposal functions are injected, so it is frozen with the run")
    from . import supplement as SUP
    supp = SUP.as_frames(supplement_df) if supplement_df is not None and len(supplement_df) else None
    canon = dq.build(frames, as_of, unavailable, verified_overrides, accepted_gaps, supp)     # raises CalendarUnverified if as_of is not an official session / outside coverage
    sp = ShadowPortfolio(db_path, initial_cash); records.init(sp.con)
    sectors = {r["yahoo_symbol"]: r["sector"] for r in universe_rows}
    inputs_hash = records.hash_json({"as_of": as_of, "screen_rules": SCREEN_RULES, "dq_rules": dq.RULES, "calendar": cal.calendar_fingerprint(), "code": code_hash(), "strategy_tag": VERSION_TAG,
        "frames": {s: _frame_hash(df) for s, df in sorted(frames.items())}, "unavailable": sorted(unavailable), "policy": policy.__dict__, "universe": sorted(universe_rows, key=lambda r: r["symbol"]),
        "provenance": sorted(provenance, key=lambda p: p["symbol"]), "verified_overrides": sorted((k[0], k[1], v) for k, v in (verified_overrides or {}).items()), "accepted_gaps": sorted((accepted_gaps or {}).items()), "supplement": None if supplement_df is None else records.hash_json(supplement_df.sort_values(["symbol", "date"]).to_dict("records")),
        "research_config": research_config, "has_research": research_fn is not None, "has_proposal": proposal_fn is not None, "initial_cash": initial_cash, "allow_synthetic": allow_synthetic_policy})
    state = sp.start_run(run_id, as_of, inputs_hash)
    if state == "DONE":
        _restore_report(sp, run_id, out_dir); return {"run_id": run_id, "status": "ALREADY_DONE"}
    records.check_chronology(sp.con, as_of)   # fail fast before any staging/LLM spend
    owner = records.acquire_run_lock(sp.con, run_id, lock_lease_s, take_over_dead_lock)   # RunInProgress if another live process holds this day
    try:
        return _staged_day(sp, owner, fault, run_id, as_of, frames, universe_rows, policy, out_dir, research_fn, proposal_fn, unavailable, allow_synthetic_policy, provenance, verified_overrides, accepted_gaps, supplement_df, canon, supp, sectors, SUP, precommit, reissue_interrupted)
    finally: records.release_run_lock(sp.con, run_id, owner)

def _staged_day(sp, owner, fault, run_id, as_of, frames, universe_rows, policy, out_dir, research_fn, proposal_fn, unavailable, allow_synthetic_policy, provenance, verified_overrides, accepted_gaps, supplement_df, canon, supp, sectors, SUP, precommit=None, reissue_interrupted=False):
    if supplement_df is not None and len(supplement_df): SUP.store(sp.con, supplement_df)
    for s, df in frames.items(): df.to_csv(f"{out_dir}/{run_id}_{s}.csv")   # frozen raw inputs (unchanged)
    for p in provenance:
        sp.con.execute("INSERT OR REPLACE INTO data_provenance VALUES(?,?,?,?,?,?,?,?,?,?)", (run_id, p["symbol"], p["source"], p["retrieval_started_utc"], p["retrieval_finished_utc"], p["rows"], p["first_bar"], p["last_bar"], p["status"], p["error"]))
    if not canon.calendar_ok and canon.off_calendar_valid_dates is not None and (canon.calendar_notes and any("as_of" in n for n in canon.calendar_notes)):
        raise ValueError("; ".join(canon.calendar_notes))   # as_of itself has no usable data: refuse the day
    sess_idx = {str(d.date()): i for i, d in enumerate(canon.index)}; as_of_idx = len(canon.index) - 1
    asof_ts = pd.Timestamp(as_of)
    # 1. settle yesterday's pending hypothetical orders at today's raw open
    # Fill-time information ONLY: the official calendar, the decision-time (frozen, t-1) data-quality verdict from the decision run's stored screening, and the ACTUAL raw open.
    # The fill-day High/Low/Close/Volume are deliberately NOT consulted (they are not known at the open).
    opens = {}
    for s, df in frames.items():
        o = float(df.loc[asof_ts, "Open"]) if asof_ts in df.index else float("nan")
        opens[s] = o if (o == o and o not in (float("inf"), float("-inf")) and o > 0) else float("nan")
    def qualify(sym, decision_date):
        if not cal.is_session(as_of): return False, f"calendar_unverified: {as_of} is not an official session"
        di = sess_idx.get(decision_date)
        if di is None: return False, f"fill blocked: decision session {decision_date} not in the official window"
        if di != as_of_idx - 1: return False, f"missed fill: first eligible session was the official session after {decision_date}; {as_of} is later, not filled at a later open"
        row = sp.con.execute("SELECT dq_state FROM screening_results WHERE run_id=? AND symbol=?", (f"daily-{decision_date}", sym)).fetchone()
        if row is None or row[0] != "OK": return False, f"fill blocked: symbol data/basis not qualified at decision time {decision_date} ({row[0] if row else 'no frozen decision-time screening record'})"
        ok_, why_ = bar_check(frames.get(sym), decision_date, asof_ts, opens.get(sym))
        if not ok_: return False, f"fill blocked: {why_}"
        return True, "ok"
    closes = {}
    for s, df in frames.items():
        if asof_ts in df.index and not bool(dq.bad_bar_mask(df.loc[[asof_ts]]).iloc[0]): closes[s] = float(df.loc[asof_ts, "Close"])
    # 3. screen all on the canonical window
    scr = screen(frames, as_of, unavailable, verified_overrides, canon=canon, accepted_gaps=accepted_gaps, supplement=supp)
    for r in scr.itertuples():
        sp.con.execute("INSERT OR REPLACE INTO screening_results VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (run_id, r.symbol, SCREEN_RULES["version"], r.dq_state, r.dq_reasons, int(r.eligible), r.reject_reason, r.setup,
            *[None if pd.isna(v) else float(v) for v in (r.close, r.sma50, r.sma200, r.ret63, r.rsi14, r.median_traded_value, r.score, r.rank)], int(r.shortlisted)))
    scr.to_csv(f"{out_dir}/{run_id}_screening.csv", index=False)
    notes = list(canon.calendar_notes); decisions = []
    for p in provenance:
        fin = pd.Timestamp(p["retrieval_finished_utc"]).tz_convert("Asia/Kolkata") if p.get("retrieval_finished_utc") else None
        if fin is not None and str(fin.date()) <= as_of and fin.hour * 60 + fin.minute < 16 * 60 + 30:
            notes.append(f"{p['symbol']}: retrieved {fin.isoformat()} on/before as_of close+1h; last bar may be partial"); break
    # 5. NEW-ENTRY research on today's shortlist (symbols already held are not re-entered)
    shortlist = list(scr[scr.shortlisted].sort_values("rank").symbol); cands = []
    if research_fn is None: notes.append("research not run (no provider/budget configured); no proposals, no new entries")
    else:
        for s in shortlist:
            rid = f"{run_id}:{s}"; pid = f"{rid}:proposal"
            # ---- research call: persisted BEFORE any portfolio effect; a call is never re-issued on resume (ambiguous/errored calls are recorded, not retried)
            row = sp.con.execute("SELECT status, evidence_refs, recommendation FROM research_runs WHERE research_id=?", (rid,)).fetchone()
            if row is None:
                prior = sp.con.execute("SELECT status FROM llm_calls WHERE call_id=?", (rid + ":research",)).fetchone()
                if prior is not None and not (reissue_interrupted and prior[0] == 'STARTED'):   # STARTED/ERROR without a stored result: interrupted mid-call; NOT re-issued by default. Opt-in qualification mode re-issues a STARTED READ-ONLY call as a NEW recorded attempt.
                    sp.con.execute("INSERT OR REPLACE INTO research_runs(research_id,run_id,symbol,status,error) VALUES(?,?,?,?,?)", (rid, run_id, s, "AMBIGUOUS_INTERRUPTED", "call started in an earlier attempt without a stored result; not re-issued")); notes.append(f"{s}: research call ambiguous after interruption, skipped"); continue
                _n = records.start_call(sp.con, rid + ":research", run_id, s, "research")
                if _n > 1: notes.append(f"{s}: research re-issued as attempt {_n} after an interrupted attempt (NOT an exact resume; original attempt times kept in llm_call_attempts)")
                try: rec = research_fn(s, as_of)
                except Exception as e:
                    rec = {"status": "ERROR", "error": f"{type(e).__name__}: {str(e)[:300]}"}
                    sp.con.execute("UPDATE llm_calls SET status='ERROR', finished_utc=?, error=? WHERE call_id=?", (records.now(), rec["error"], rid + ":research"))
                else: sp.con.execute("UPDATE llm_calls SET status='DONE', finished_utc=? WHERE call_id=?", (records.now(), rid + ":research"))
                sp.con.execute("INSERT OR REPLACE INTO research_runs VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (rid, run_id, s, rec.get("status"), rec.get("recommendation"), rec.get("report_path"), rec.get("model"), rec.get("provider"),
                    rec.get("started_utc"), rec.get("finished_utc"), rec.get("latency_s"), rec.get("tokens"), json.dumps(rec.get("missing_sources")), json.dumps(rec.get("evidence_refs")), rec.get("prompt_config_version"), rec.get("error")))
                if rec.get("recovered_from_completion_manifest"): notes.append(f"{s}: research RECOVERED from a verified completion manifest (original finish {rec.get('finished_utc')}); no model call repeated")
                fresh_rec = rec
            else: fresh_rec = {"status": row[0], "evidence_refs": json.loads(row[1]) if row[1] else [], "recommendation": row[2]}
            rec = fresh_rec
            if rec.get("status") not in ("OK", "CLAIMS_UNSUPPORTED") or proposal_fn is None: continue   # CLAIMS_UNSUPPORTED = unsupported numbers recorded, not blocking; the bridge decides from the pack
            # ---- proposal call: same rule; stored decision (valid/action/cohort/params) is REUSED on resume, never recomputed from a possibly different state
            prow = sp.con.execute("SELECT raw, valid, reasons, action, strategy_version, cohort_id, params FROM strategy_proposals WHERE proposal_id=?", (pid,)).fetchone()
            if prow is None:
                prior = sp.con.execute("SELECT status FROM llm_calls WHERE call_id=?", (pid,)).fetchone()
                if prior is not None and not (reissue_interrupted and prior[0] == 'STARTED'):
                    sp.con.execute("INSERT OR REPLACE INTO strategy_proposals VALUES(?,?,?,?,?,?,?,?,?,?,?)", (pid, run_id, s, rid, None, 0, json.dumps(["proposal call ambiguous after interruption; not re-issued"]), None, None, None, None)); notes.append(f"{s}: proposal call ambiguous after interruption, skipped"); continue
                _n = records.start_call(sp.con, pid, run_id, s, "proposal")
                if _n > 1: notes.append(f"{s}: proposal re-issued as attempt {_n} after an interrupted attempt (NOT an exact resume; original attempt times kept in llm_call_attempts)")
                try: raw = proposal_fn(s, as_of, rec)
                except Exception as e:
                    err = f"{type(e).__name__}: {str(e)[:300]}"; sp.con.execute("UPDATE llm_calls SET status='ERROR', finished_utc=?, error=? WHERE call_id=?", (records.now(), err, pid))
                    sp.con.execute("INSERT OR REPLACE INTO strategy_proposals VALUES(?,?,?,?,?,?,?,?,?,?,?)", (pid, run_id, s, rid, None, 0, json.dumps(["proposal call raised: " + err]), None, None, None, None)); continue
                sp.con.execute("UPDATE llm_calls SET status='DONE', finished_utc=? WHERE call_id=?", (records.now(), pid))
                ok, why, prop = validate_v1(raw)
                if ok:   # evidence must be THIS research record (id, symbol, date), not mere presence
                    valid_refs = {rid} | set(rec.get("evidence_refs") or [])
                    if prop["source_research"] not in valid_refs: ok, why, prop = False, [f"source_research {prop['source_research']!r} does not match this research record {rid!r} or its evidence refs"], None
                    elif rec.get("symbol", s) != s or rec.get("as_of", as_of) != as_of: ok, why, prop = False, ["research record symbol/date does not match the run"], None
                if ok and prop["action"] != "ABSTAIN":
                    try: records.bind_cohort(sp.con, prop["cohort_id"], prop["strategy_version"], prop["params"], rid)
                    except records.CohortConflict as e: ok, why, prop = False, [str(e)], None
                sp.con.execute("INSERT OR REPLACE INTO strategy_proposals VALUES(?,?,?,?,?,?,?,?,?,?,?)", (pid, run_id, s, rid, json.dumps(raw, default=str), int(ok), json.dumps(why), prop and prop["action"],
                    prop and prop["strategy_version"], prop and prop["cohort_id"], prop and json.dumps(prop.get("params"))))
            else:
                raw0, ok, why, action, sv, cid, params = prow; ok = bool(ok); prop = None
                if ok:
                    r0 = json.loads(raw0)
                    prop = {"action": action, "template": (sv or "").split("@")[0] if sv else "ABSTAIN", "params": json.loads(params) if params else None, "strategy_version": sv, "cohort_id": cid, "rationale": r0.get("rationale", "")}
            if not ok or prop["action"] == "ABSTAIN": continue
            if canon.assessments[s]["state"] != "OK" or not canon.calendar_ok: continue
            cands.append((s, rid, pid, prop))
    fault('before_commit_tx')
    with sp.day_tx():
        if not records.lock_held(sp.con, run_id, owner): raise records.RunInProgress('lost the run lock before commit')
        if sp.run_status(run_id) == 'DONE': return {'run_id': run_id, 'status': 'ALREADY_DONE'}
        records.check_chronology(sp.con, as_of)   # authoritative, inside the write-locked transaction
        settled = settle_pending(sp, as_of, opens, policy.fee_pct_per_side or 0.0, policy.slippage_pct_per_side or 0.0, (policy, sess_idx, as_of_idx, allow_synthetic_policy), qualify)
        fault('after_settle')
        _allow = lambda: True if precommit is None else bool(precommit())   # pending-fill reconciliation above is separate and always runs
        allow_new = _allow()
        sp.value(as_of, closes, run_id); fault('after_mark')
        # 4. HELD-POSITION MANAGEMENT (separate from new-entry research): every held symbol is reviewed every day, whether or not it is shortlisted
        pending_sell = {s for (s,) in sp.con.execute("SELECT i.symbol FROM orders o JOIN intents i ON i.intent_key=o.order_id WHERE o.status='PENDING' AND i.side='SELL'")}
        for s, pos in sorted(sp.positions().items()):
            if s in pending_sell: sp.con.execute("INSERT OR REPLACE INTO held_reviews VALUES(?,?,?,?)", (run_id, s, "SELL_PENDING", "")); continue
            co = sp.con.execute("SELECT strategy_version, params FROM strategy_cohorts WHERE cohort_id=?", (pos.get("cohort_id"),)).fetchone()
            a = canon.assessments.get(s, {"state": "UNAVAILABLE", "reasons": ["no data"]})
            if co is None: status, detail = "REVIEW_REQUIRED", "no frozen strategy cohort bound to this position; cannot evaluate exit"
            elif a["state"] != "OK": status, detail = "REVIEW_REQUIRED", f"data quality {a['state']}: {'; '.join(a['reasons'])}; exit signal cannot be evaluated"
            else:
                tmpl = co[0].split("@")[0]; wdf = canon.frames[s]
                try: en, ex = make_signals(wdf, tmpl, json.loads(co[1]))
                except Exception as e: en = ex = None; status, detail = "REVIEW_REQUIRED", f"signal error {type(e).__name__}"
                if ex is not None:
                    last = wdf.index[-1]
                    if bool(ex.loc[last]) and not allow_new: status, detail = "EXIT_WITHHELD_DEADLINE", "exit signal present but the decision deadline passed before commit; no new intent created"; notes.append(f"HELD {s}: {detail}")
                    elif bool(ex.loc[last]):
                        it = Intent(f"{as_of}:{s}:SELL", s, "SELL", int(pos["qty"]), float(wdf["Close"].iloc[-1]), co[0], str(last.date()), pos["sector"], pos.get("cohort_id") or "")
                        d = sp.submit(run_id, it, policy, sess_idx, as_of_idx, rationale="exit signal from frozen cohort", research_ref="", allow_synthetic_policy=allow_synthetic_policy)
                        decisions.append((it.intent_key, d.result, list(d.reasons))); status, detail = "EXIT_" + d.result, "; ".join(d.reasons)
                    else: status, detail = "HOLD", "no exit signal"
            sp.con.execute("INSERT OR REPLACE INTO held_reviews VALUES(?,?,?,?)", (run_id, s, status, detail))
            if status == "REVIEW_REQUIRED": notes.append(f"HELD {s}: {detail}")
        fault('after_held')
        allow_new = allow_new and _allow()   # re-check as late as possible, before any new entry is written
        if not allow_new and cands: notes.append("NEW entries withheld: decision deadline passed before commit; no new intents created")
        for s, rid, pid, prop in (cands if allow_new else []):
            wdf = canon.frames[s]; en, ex = make_signals(wdf, prop["template"], prop["params"]); last = wdf.index[-1]
            c = float(wdf["Close"].iloc[-1]); held = sp.positions().get(s, {}).get("qty", 0)
            if bool(en.loc[last]) and not held:
                qty = size_buy(sp.state(sess_idx, as_of_idx, policy), policy, c)
                sp.con.execute("INSERT OR REPLACE INTO portfolio_actions VALUES(?,?,?,?,?,?,?)", (f"{rid}:BUY", run_id, s, pid, "BUY", qty, "proposed from accepted strategy signal at decision close"))
                it = Intent(f"{as_of}:{s}:BUY", s, "BUY", qty, c, prop["strategy_version"], str(last.date()), sectors.get(s, "UNKNOWN"), prop["cohort_id"])
                d = sp.submit(run_id, it, policy, sess_idx, as_of_idx, rationale=prop["rationale"], research_ref=rid, allow_synthetic_policy=allow_synthetic_policy)
                decisions.append((it.intent_key, d.result, list(d.reasons)))
        fault('after_entries')
        val = sp.value(as_of, closes, run_id); fault('after_valuation')
        held_rows = sp.con.execute("SELECT symbol,status,detail FROM held_reviews WHERE run_id=?", (run_id,)).fetchall()
        el = int(scr.eligible.sum()); report = [f"# Daily report {as_of} (HYPOTHETICAL simulated orders only; no broker, no real orders)", "",
            f"- Calendar: {cal.CALENDAR_VERSION} ({cal.calendar_fingerprint()}), window {canon.index[0].date()}..{canon.index[-1].date()} ({len(canon.index)} official sessions), calendar_ok={canon.calendar_ok}",
            f"- Accepted data gaps (explicit): {canon.accepted_gaps}", f"- Sourced supplement bars used (NSE bhavcopy, reconciled): { {k: v for k, v in canon.supplemented.items()} }", f"- Universe rows: {len(universe_rows)}; frames retrieved: {len(frames)}; unavailable: {len(set(unavailable))}",
            f"- Data quality: " + ", ".join(f"{k}={v}" for k, v in scr.dq_state.value_counts().items()),
            f"- Eligible: {el}; shortlist ({SCREEN_RULES['shortlist_size']} max): {shortlist}",
            f"- Held-position reviews: {held_rows}", f"- Settled pending hypothetical orders: {settled}", f"- Risk decisions: {decisions}", f"- Notes: {notes}",
            f"- Valuation: {val}", "- Not a profitability claim. Hypothetical fills only."]
        sp.con.execute('INSERT OR REPLACE INTO run_reports VALUES(?,?,?)', (run_id, '\n'.join(report), records.now()))
        sp.finish_run(run_id); fault('after_finish_before_commit')
    fault('after_commit')
    _restore_report(sp, run_id, out_dir)
    return {"run_id": run_id, "status": "DONE", "screening": scr, "shortlist": shortlist, "decisions": decisions, "settled": settled, "valuation": val, "notes": notes, "held": held_rows}

def _restore_report(sp, run_id, out_dir):
    r = sp.con.execute("SELECT report FROM run_reports WHERE run_id=?", (run_id,)).fetchone()
    if r:
        os.makedirs(out_dir, exist_ok=True)
        with open(f"{out_dir}/{run_id}_report.md", "w") as fh: fh.write(r[0])
