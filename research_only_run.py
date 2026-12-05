"""Research-only run for ONE symbol at the current cutoff via the free NVIDIA route. No DB, no portfolio, no fills. Saves original source payloads, supervisor report, claim checks and the (non-actionable-until-reviewed) proposal."""
import sys, os, json, hashlib, datetime as dt; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); from v1.keyconfig import nvidia_keyfile
from v1 import realwire, llm, datasvc, evidence as ev; from v1.llmproxy import FreeModelProxy
SYM = sys.argv[1]; now = dt.datetime.now(dt.timezone.utc); cut = (sys.argv[2] if len(sys.argv) > 2 else now.astimezone(dt.timezone(dt.timedelta(hours=5, minutes=30))).date().isoformat()); print('as_of', cut, 'exec_utc', now.isoformat())
MODEL = "nvidia/nemotron-3-ultra-550b-a55b"; A = "v1_runs/"; OUT = A + f"research_only_{SYM}_{cut}/"; os.makedirs(OUT + "sources", exist_ok=True)
payloads = []
def capture(a):
    r = datasvc.fetch(a); t = r.get("text") or ""; _rec = ({"method": a.get("method"), "args": a.get("args"), "fetched_utc": dt.datetime.now(dt.timezone.utc).isoformat(), "sha256": hashlib.sha256(t.encode()).hexdigest(), "text": t}); payloads.append(_rec); open(OUT + "sources/source_payloads.jsonl", "a").write(json.dumps(_rec) + "\n"); return r
proxy = FreeModelProxy(nvidia_keyfile(), MODEL, "unlimited", 4096, "unlimited", A + "llm_attempts_nvidia.db", timeout_s=300, rawlog_path=A + "nv_raw_research_only.jsonl", mode="nvidia", min_interval_s=1.6, max_prompt_chars=None)
proxy.verify_free()
rf = realwire.make_sandboxed_research_fn(proxy, OUT + "research", MODEL, provider="nvidia", max_output_tokens=4096, timeout_s=300, sandbox_timeout=3000, scratch_root=A + "scratch", data_service=capture)
rec = rf(SYM, cut); json.dump(payloads, open(OUT + "sources/source_payloads.json", "w"), indent=1)
res = {"symbol": SYM, "cutoff_utc": now.isoformat(), "as_of": cut, "research_status": rec["status"], "recommendation": rec.get("recommendation"), "missing_sources": rec.get("missing_sources"), "unsupported_numbers": rec.get("unsupported_numbers"), "price_flags": rec.get("price_flags"), "tokens": rec.get("tokens"), "error": rec.get("error"), "report_path": rec.get("report_path")}
if rec["status"] in ("OK", "CLAIMS_UNSUPPORTED"):
    import pickle; from v1 import stance; frames = pickle.load(open(A + "real_50.pkl", "rb"))["frames"]
    cfg = llm.LLMConfig(provider="nvidia", model=MODEL, backend="openai_compatible", max_calls_per_run="unlimited", max_total_tokens="unlimited", max_output_tokens=4096, timeout_s=300, min_interval_s=0)
    pf = stance.make_stance_proposal_fn(cfg, llm.BudgetGuard(cfg), realwire.proxy_client_factory(proxy), bars_fn=lambda s_, d_: frames[s_]["Close"][frames[s_]["Close"].index <= d_])
    try: res["proposal"] = pf(SYM, cut, rec)
    except Exception as e: res["proposal_error"] = type(e).__name__ + ": " + str(e)[:300]
res["actionable"] = False; res["note"] = "research-only; numeric overlap is not claim validation; needs human review of grounding before any use"
json.dump(res, open(OUT + "result.json", "w"), indent=1, default=str); print(json.dumps(res, default=str)[:1500])
