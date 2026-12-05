"""Step 3: TradingAgents research capture (hypothetical personal research; not point-in-time)."""
import os, sys, json, datetime as dt, traceback
P = os.path.dirname(os.path.abspath(__file__))
os.environ["HOME"] = P + "/.home"; os.environ["XDG_CACHE_HOME"] = P + "/.cache"
os.environ["TRADINGAGENTS_RESULTS_DIR"] = P + "/ta_logs"
os.environ["TRADINGAGENTS_CACHE_DIR"] = P + "/ta_cache"
os.environ["TRADINGAGENTS_MEMORY_LOG_PATH"] = P + "/ta_memory/trading_memory.md"
os.environ["TRADINGAGENTS_CHECKPOINT_ENABLED"] = "false"
for d in ["ta_logs", "ta_cache", "ta_memory", ".home", ".cache", "runs"]: os.makedirs(f"{P}/{d}", exist_ok=True)

PROVIDER, MODEL, BACKEND = "openai_compatible", "nvidia/nemotron-3-ultra-550b-a55b", "https://integrate.api.nvidia.com/v1"
TICKER, TRADE_DATE = "RELIANCE.NS", "2026-11-27"   # latest completed NSE session, fixed before run

PROGRESS = P + "/runs/step3_progress.log"
REQUEST_TIMEOUT_S = 120   # per model request; a silent socket fails after this, not the library's 600 s

def _plog(msg):
    with open(PROGRESS, "a") as f:
        f.write(dt.datetime.now().strftime("%H:%M:%S") + " " + msg + "\n")

def _make_handler():
    import time
    from langchain_core.callbacks import BaseCallbackHandler
    class H(BaseCallbackHandler):   # logs timing/counts only, never prompts, outputs or keys
        def __init__(self): self.t = {}
        def on_chat_model_start(self, serialized, messages, *, run_id, **kw):
            self.t[run_id] = time.time(); _plog(f"model_call_start run={str(run_id)[:8]} msgs={sum(len(m) for m in messages)}")
        def on_llm_end(self, response, *, run_id, **kw):
            u = (response.llm_output or {}).get("token_usage", {}) if response.llm_output else {}
            _plog(f"model_call_end run={str(run_id)[:8]} secs={time.time()-self.t.pop(run_id, time.time()):.1f} tokens={u.get('total_tokens')}")
        def on_llm_error(self, error, *, run_id, **kw):
            _plog(f"model_call_error run={str(run_id)[:8]} secs={time.time()-self.t.pop(run_id, time.time()):.1f} type={type(error).__name__}")
        def on_tool_start(self, serialized, input_str, *, run_id, **kw):
            _plog(f"tool_start name={(serialized or {}).get('name')}")
    return H()

def run_research(keyfile):
    os.environ["OPENAI_COMPATIBLE_API_KEY"] = open(keyfile).read().strip()   # never printed
    import tradingagents
    from tradingagents.default_config import build_default_config
    from tradingagents.graph.trading_graph import TradingAgentsGraph
    cfg = build_default_config()
    cfg.update({"llm_provider": PROVIDER, "deep_think_llm": MODEL, "quick_think_llm": MODEL, "backend_url": BACKEND,
                "checkpoint_enabled": False, "llm_max_retries": 1, "max_tokens": 4096,
                "results_dir": P + "/ta_logs", "data_cache_dir": P + "/ta_cache", "memory_log_path": P + "/ta_memory/trading_memory.md"})
    import tradingagents.graph.trading_graph as tg
    _orig = tg.create_tier_client
    def _patched(config, tier, **extra):
        extra["timeout"] = REQUEST_TIMEOUT_S
        return _orig(config, tier, **extra)
    tg.create_tier_client = _patched
    t0 = dt.datetime.now(dt.timezone.utc)
    _plog(f"run_start model={MODEL} timeout_s={REQUEST_TIMEOUT_S} retries={cfg['llm_max_retries']}")
    ta = TradingAgentsGraph(debug=False, config=cfg, callbacks=[_make_handler()])
    final_state, decision = ta.propagate(TICKER, TRADE_DATE)
    t1 = dt.datetime.now(dt.timezone.utc)
    _plog("run_end")
    out = {"ticker": TICKER, "analysis_date": TRADE_DATE, "research_started_utc": t0.isoformat(), "research_finished_utc": t1.isoformat(),
           "provider": PROVIDER, "model": MODEL, "backend_url": BACKEND, "tradingagents_version": tradingagents.__version__,
           "final_state_keys": sorted(final_state.keys()), "processed_decision": decision, "final_state": final_state,
           "caveat": "Current news/fundamentals/sentiment reflect when this ran, not what was known on the analysis date. Not point-in-time research."}
    fn = f"{P}/runs/research_{t0.strftime('%Y%m%dT%H%M%SZ')}.json"
    json.dump(out, open(fn, "w"), indent=2, default=str)
    return fn, out

if __name__ == "__main__":
    try:
        fn, out = run_research(sys.argv[1])
        print("OK", fn, "decision:", out["processed_decision"], "keys:", out["final_state_keys"])
    except Exception:
        traceback.print_exc(); sys.exit(1)
