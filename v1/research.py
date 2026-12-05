"""Research layer interface. Real implementation wraps the EXISTING TradingAgentsGraph (no re-creation of its agents).
NOT executed in this build stage: it needs a provider key and a call budget the user has not scoped. Verified only by import/signature checks."""
import os, json, time, datetime as dt
PROVIDER, MODEL, BACKEND = "openai_compatible", "nvidia/nemotron-3-ultra-550b-a55b", "https://integrate.api.nvidia.com/v1"
PROMPT_CONFIG_VERSION = "ta-0.7.1+v1cfg"
REQUEST_TIMEOUT_S = 120

def tradingagents_research(symbol_yahoo, trade_date, keyfile, out_dir, memory_dir, handler=None, cfg=None, guard=None):   # cfg = LLMConfig (budget/timeouts/model/backend)
    """Returns the record dict for research_runs. Separate V1 memory dir; never reads V0 evaluation results."""
    from .llm import missing_sources, evidence_states, BudgetRefused
    if handler is None or cfg is None or guard is None: raise BudgetRefused("real research refused: no provider-level request guard (handler/cfg) supplied")
    os.makedirs(out_dir, exist_ok=True); os.makedirs(memory_dir, exist_ok=True)
    os.environ["OPENAI_COMPATIBLE_API_KEY"] = open(keyfile).read().strip()   # never printed or stored
    import tradingagents
    from tradingagents.default_config import build_default_config
    from tradingagents.graph.trading_graph import TradingAgentsGraph
    import tradingagents.graph.trading_graph as tg
    tcfg = build_default_config()
    tcfg.update({"llm_provider": PROVIDER, "deep_think_llm": cfg.model, "quick_think_llm": cfg.model, "backend_url": cfg.backend, "checkpoint_enabled": False,
                "llm_max_retries": 0, "max_tokens": int(cfg.max_output_tokens), "results_dir": out_dir, "data_cache_dir": out_dir + "/cache", "memory_log_path": memory_dir + "/trading_memory.md"})
    orig = tg.create_tier_client
    def patched(config, tier, **extra): extra["timeout"] = cfg.timeout_s; return orig(config, tier, **extra)
    tg.create_tier_client = patched
    t0 = dt.datetime.now(dt.timezone.utc); status, err, state, decision = "OK", None, {}, None
    try:
        from .httpguard import provider_http_guard
        with provider_http_guard(guard, cfg.backend):   # transport-level: counts EVERY request to the backend host, including SDK retries and any client without callbacks
            ta = TradingAgentsGraph(debug=False, config=tcfg)   # no LangChain callbacks: the transport guard is the only enforcement path
            for nm in ("deep_thinking_llm", "quick_thinking_llm"):   # fail closed if the library built a model client for a different endpoint
                if str(getattr(getattr(ta, nm), "openai_api_base", None)).rstrip("/") != cfg.backend.rstrip("/"): raise BudgetRefused(f"{nm} does not point at the configured backend; refused")
            state, decision = ta.propagate(symbol_yahoo, trade_date)
    except Exception as e: status, err = "ERROR", f"{type(e).__name__}: {str(e)[:300]}"
    finally: tg.create_tier_client = orig
    t1 = dt.datetime.now(dt.timezone.utc)
    path = f"{out_dir}/research_{symbol_yahoo}_{trade_date}.json"
    json.dump({"symbol": symbol_yahoo, "trade_date": trade_date, "decision": decision, "final_state": state, "caveat": "not point-in-time; fundamentals/news may be missing", "evidence_states": evidence_states(state)}, open(path, "w"), indent=2, default=str)
    missing = missing_sources(state)   # structured "source:STATE" entries (MISSING/EMPTY/WITHHELD/UNAVAILABLE/INSUFFICIENT); heuristic text classification
    return {"status": status, "recommendation": str(decision) if decision is not None else None, "report_path": path, "model": cfg.model, "provider": cfg.provider,
            "started_utc": t0.isoformat(), "finished_utc": t1.isoformat(), "latency_s": (t1 - t0).total_seconds(), "tokens": None,
            "missing_sources": missing, "evidence_refs": [path], "prompt_config_version": PROMPT_CONFIG_VERSION + f"@tradingagents-{tradingagents.__version__}", "error": err}
