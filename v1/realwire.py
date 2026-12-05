"""Supervisor-side wiring: sandboxed research function and proxy-backed proposal client for run_daily. Everything the sandbox returns is DATA; run_daily validates, sizes and authorizes."""
import json, os, datetime as dt
from types import SimpleNamespace as NS
from .sandbox import run_sandboxed, scratch_for
from .llm import evidence_states, missing_sources, BudgetRefused
from . import datasvc, evidence

def _sha_file(path):
    import hashlib
    return hashlib.sha256(open(path, "rb").read()).hexdigest() if os.path.exists(path) else None

def _atomic_json(path, obj):
    """write-temp, fsync, rename: the file either exists complete or not at all."""
    tmp = path + ".tmp"
    with open(tmp, "w") as f: json.dump(obj, f, indent=1, default=str); f.flush(); os.fsync(f.fileno())
    os.replace(tmp, path)

_AV_MAP = {"fundamentals_report": "fundamentals", "news_report": "news", "sentiment_report": "social_sentiment"}
def authoritative_evidence_states(state, availability):
    """Evidence states derived from the supervisor's recorded SOURCE OUTCOMES. A report whose source returned anything but OK can never be AVAILABLE, whatever text the model wrote (the old text-length heuristic is kept only as text_states)."""
    st = dict(evidence_states(state)); av = availability or {}
    for k, src in _AV_MAP.items():
        a = av.get(src)
        if a is None and st.get(k) == "AVAILABLE": st[k] = "UNVERIFIED_NO_SOURCE_OUTCOME"
        elif a is not None and a != "OK": st[k] = a if a else "UNAVAILABLE"
    return st

def completion_identity(symbol, as_of, model, provider, prompt_config_version, analysts, debate_rounds, risk_rounds):
    return {"symbol": symbol, "as_of": as_of, "model": model, "provider": provider, "prompt_config_version": prompt_config_version, "analysts": list(analysts), "debate_rounds": debate_rounds, "risk_rounds": risk_rounds}

def recover_completed(out_dir, symbol, as_of, identity):
    """COMMIT MARKER recovery. A completion manifest is written (atomically) AFTER the report and BEFORE the record is handed to run_daily. If a process died between them, the next call returns the stored record ONLY when the manifest identity equals this call's identity AND the report and the captured source outcomes still hash to the values bound in the manifest. Anything else is never adopted: a mismatching report/manifest pair is renamed aside (kept as evidence) and the research is re-run. Returns the original record (original start/finish times) or None."""
    mp = f"{out_dir}/completion_{symbol}_{as_of}.json"; rp = f"{out_dir}/research_{symbol}_{as_of}.json"; jl = f"{out_dir}/outcomes_{symbol}_{as_of}.jsonl"
    if not os.path.exists(mp): return None
    try: m = json.load(open(mp))
    except ValueError: m = None
    ok = isinstance(m, dict) and m.get("identity") == identity and isinstance(m.get("record"), dict) and m.get("report_sha256") == _sha_file(rp) and m.get("outcomes_sha256") == _sha_file(jl) and m["record"].get("report_path") == rp
    if not ok:
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S"); os.replace(mp, f"{mp}.rejected_{stamp}")
        return None
    rec = dict(m["record"]); rec["recovered_from_completion_manifest"] = mp; rec["recovered_utc"] = dt.datetime.now(dt.timezone.utc).isoformat(); return rec

def make_sandboxed_research_fn(proxy, out_dir, model, provider="openrouter", max_output_tokens=1500, timeout_s=60, sandbox_timeout=900, analysts=("market", "social", "news", "fundamentals"),
                               debate_rounds=1, risk_rounds=1, worker_fn="v1.workers.research:research", data_service=None, prompt_config_version="ta+sandbox-v1", scratch_root=None, scratch_version="nv1"):
    os.makedirs(out_dir, exist_ok=True)
    def research(symbol, as_of):
        t0 = dt.datetime.now(dt.timezone.utc); outcomes = []; snap = {"text": ""}; srcs = []; base = data_service or datasvc.fetch
        os.makedirs(out_dir, exist_ok=True); jl = f"{out_dir}/outcomes_{symbol}_{as_of}.jsonl"
        ident = completion_identity(symbol, as_of, model, provider, prompt_config_version, analysts, debate_rounds, risk_rounds)
        _rec = recover_completed(out_dir, symbol, as_of, ident)
        if _rec is not None: return _rec   # verified completed artifact: no model call is repeated   # durable supervisor-side capture: survives a restart/resume of the graph
        if os.path.exists(jl):
            for ln in open(jl):
                try: e = json.loads(ln)
                except ValueError: continue
                outcomes.append(e["outcome"]); srcs.append(e["text"])
                if e["outcome"].get("method") == "get_verified_market_snapshot": snap["text"] = e["text"]
        def ds(a):
            try: r = base(a)
            except Exception as e:
                outcomes.append({"method": a.get("method"), "symbol": (a.get("args") or [None])[0], "status": "ERROR", "error": type(e).__name__}); raise
            outcomes.append(evidence.record(a.get("method"), a.get("args") or [], r.get("text")))
            srcs.append(r.get("text") or ""); open(jl, "a").write(json.dumps({"outcome": outcomes[-1], "text": r.get("text") or "", "fetched_utc": dt.datetime.now(dt.timezone.utc).isoformat()}) + "\n")
            if a.get("method") == "get_verified_market_snapshot": snap["text"] = r.get("text") or ""
            return r
        # PREFLIGHT (supervisor-side, no LLM spend): the three required sources must be obtainable for this symbol and date, or the graph is not run
        pre = []
        for m, args in (("get_fundamentals", [symbol, as_of]), ("get_news", [symbol, (dt.date.fromisoformat(as_of) - dt.timedelta(days=7)).isoformat(), as_of]), ("get_verified_market_snapshot", [symbol, as_of, 30])):
            try:
                _t = base({"method": m, "args": args}).get("text"); pre.append(evidence.record(m, args, _t))
                if m == "get_verified_market_snapshot" and not snap["text"]: snap["text"] = _t or ""
                open(jl, "a").write(json.dumps({"outcome": pre[-1], "text": _t or "", "fetched_utc": dt.datetime.now(dt.timezone.utc).isoformat(), "stage": "preflight"}) + "\n")
            except Exception as e: pre.append({"method": m, "symbol": symbol, "status": "ERROR", "error": type(e).__name__})
        pa = {"fundamentals": next(o["status"] for o in pre if o["method"] == "get_fundamentals"), "news": next(o["status"] for o in pre if o["method"] == "get_news"), "market": next(o["status"] for o in pre if o["method"] == "get_verified_market_snapshot")}
        if any(pa[k] != "OK" for k in evidence.REQUIRED):
            path = f"{out_dir}/research_{symbol}_{as_of}.json"; miss = [k for k in evidence.REQUIRED if pa[k] != "OK"]
            json.dump({"symbol": symbol, "trade_date": as_of, "decision": None, "final_state": {}, "source_outcomes": pre, "source_availability": pa, "gate": "PREFLIGHT_FAILED", "missing_required": miss, "caveat": "graph not run: required source unavailable"}, open(path, "w"), indent=2, default=str)
            return {"status": "SOURCE_UNAVAILABLE", "recommendation": None, "report_path": path, "model": model, "provider": provider, "started_utc": t0.isoformat(), "finished_utc": dt.datetime.now(dt.timezone.utc).isoformat(), "latency_s": 0.0, "tokens": 0,
                    "missing_sources": miss, "evidence_refs": [path], "prompt_config_version": prompt_config_version, "error": "required sources unavailable before run: " + ",".join(miss)}
        r = run_sandboxed(worker_fn, {"symbol": symbol, "trade_date": as_of, "model": model, "max_output_tokens": max_output_tokens, "timeout_s": timeout_s, "analysts": list(analysts),
                                      "debate_rounds": debate_rounds, "risk_rounds": risk_rounds, **({"checkpoint": True} if scratch_root else {})}, services={"llm_http": proxy.handle, "data": ds}, timeout=sandbox_timeout,
                         **({"scratch_dir": scratch_for(scratch_root, {"symbol": symbol, "date": as_of, "model": model, "analysts": "all4" if len(analysts) == 4 else list(analysts), "debate": debate_rounds, "risk": risk_rounds, "v": scratch_version})} if scratch_root else {}))
        if not isinstance(r, dict): raise ValueError("sandbox result is not an object")
        state = r.get("final_state") if isinstance(r.get("final_state"), dict) else {}; status = "OK" if r.get("status") == "OK" else "ERROR"
        path = f"{out_dir}/research_{symbol}_{as_of}.json"   # written by the SUPERVISOR
        av, miss_req = evidence.availability(pre + outcomes); close, closes = evidence.snapshot_numbers(snap["text"])
        flags = evidence.price_flags(close, closes, {k: str(state.get(k) or "") for k in ("market_report", "news_report", "fundamentals_report", "investment_plan", "final_trade_decision")})
        gr = evidence.ground_numbers({k: str(state.get(k) or "") for k in ("market_report", "fundamentals_report", "news_report")}, srcs + [snap["text"]])
        unsupported = {k: v for k, v in gr.items() if v}
        status = "ERROR" if status != "OK" else ("SOURCE_GATE_FAILED" if miss_req else ("OK" if not unsupported else "CLAIMS_UNSUPPORTED"))   # report-vs-snapshot flags and unsupported numbers are recorded; the report is commentary, the evidence pack is the trusted input
        json.dump({"symbol": symbol, "trade_date": as_of, "decision": r.get("decision"), "final_state": state, "source_outcomes": outcomes, "source_availability": av, "missing_required": miss_req, "price_flags": flags, "unsupported_numbers": unsupported, "caveat": "not point-in-time; sandboxed run; data via read-only Yahoo service",
                   "evidence_states": authoritative_evidence_states(state, av), "text_states_legacy_heuristic": evidence_states(state)}, open(path, "w"), indent=2, default=str)
        t1 = dt.datetime.now(dt.timezone.utc)
        rec = {"status": status, "recommendation": str(r.get("decision")) if r.get("decision") is not None else None, "report_path": path, "model": model, "provider": provider,
                "started_utc": t0.isoformat(), "finished_utc": t1.isoformat(), "latency_s": (t1 - t0).total_seconds(), "tokens": proxy.usage.get("total_tokens"),
                "missing_sources": miss_req or [f"{k}:{v}" for k, v in authoritative_evidence_states(state, av).items() if v != "AVAILABLE"], "price_flags": flags, "unsupported_numbers": unsupported, "evidence_refs": [path], "prompt_config_version": prompt_config_version, "error": r.get("error")}
        _atomic_json(f"{out_dir}/completion_{symbol}_{as_of}.json", {"identity": ident, "record": rec, "report_sha256": _sha_file(path), "outcomes_sha256": _sha_file(jl), "written_utc": t1.isoformat()})   # commit marker, written last
        return rec
    return research

def proxy_client_factory(proxy):
    """Minimal chat.completions.create adapter over the proxy for the proposal step (supervisor-side code, untrusted OUTPUT only)."""
    def create(model, messages, temperature=0, max_tokens=500, timeout=60, **kw):
        out = proxy.handle({"body": {"model": model, "messages": messages, "temperature": temperature, "max_tokens": max_tokens}})
        if out["status"] != 200: raise RuntimeError(f"provider status {out['status']}")
        b = out["body"]; c = b["choices"][0]["message"]; u = b.get("usage") or {}
        return NS(choices=[NS(message=NS(content=c.get("content")))], usage=NS(total_tokens=u.get("total_tokens")))
    return lambda: NS(chat=NS(completions=NS(create=create)))
