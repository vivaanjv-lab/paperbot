"""Runs INSIDE the sandbox: the real TradingAgents graph. No network and no key. LLM requests go to a loopback HTTP endpoint that forwards them over the supervisor pipe; market-data tool calls go over
the same pipe. The result is DATA ONLY: the supervisor writes files, decides, sizes and authorizes. This worker can never submit an order."""
import os, json, threading, datetime as dt
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

def research(payload, call):
    os.environ["OPENAI_COMPATIBLE_API_KEY"] = "sandbox-placeholder-not-a-key"
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_POST(self):
            try:
                n = int(self.headers.get("Content-Length", "0"))
                if n > 2_000_000: self.send_response(413); self.end_headers(); return
                body = json.loads(self.rfile.read(n)); r = call("llm_http", body=body)
                out = json.dumps(r["body"]).encode(); self.send_response(r["status"]); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out)
            except Exception as e:
                out = json.dumps({"error": {"message": str(e)[:200]}}).encode(); self.send_response(502); self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out)
    srv = ThreadingHTTPServer(("127.0.0.1", 18765), H); port = srv.server_address[1];  # fixed port inside the private netns keeps the graph config signature (checkpoint resume) stable
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    import tradingagents.agents.tools as tools_mod
    def routed(method, *args, **kw): return call("data", method=method, args=list(args))["text"]
    tools_mod.route_to_vendor = routed
    try: tools_mod.get_indicators.description += " EFFICIENCY: pass ALL indicators you need as ONE comma-separated list in a single call (this tool supports it)."
    except Exception: pass
    tools_mod.build_verified_market_snapshot = lambda symbol, as_of_, look_back=30: call("data", method="get_verified_market_snapshot", args=[str(symbol), str(as_of_), int(look_back)])["text"]   # tools.py bypasses the router for this one
    from tradingagents.default_config import build_default_config
    from tradingagents.graph.trading_graph import TradingAgentsGraph
    import tradingagents.graph.trading_graph as tg
    tcfg = build_default_config(); model = payload["model"]
    tcfg.update({"llm_provider": "openai_compatible", "deep_think_llm": model, "quick_think_llm": model, "backend_url": f"http://127.0.0.1:{port}/v1", "checkpoint_enabled": bool(payload.get("checkpoint")), "llm_max_retries": 0,
                 "max_tokens": int(payload["max_output_tokens"]), "results_dir": ("/scratch/res" if payload.get("checkpoint") else "/tmp/res"), "data_cache_dir": ("/scratch/cache" if payload.get("checkpoint") else "/tmp/res/cache"), "memory_log_path": "/tmp/mem/trading_memory.md", "max_debate_rounds": int(payload.get("debate_rounds", 1)), "max_risk_discuss_rounds": int(payload.get("risk_rounds", 1))})
    os.makedirs(tcfg["data_cache_dir"], exist_ok=True); os.makedirs("/tmp/mem", exist_ok=True)
    orig = tg.create_tier_client
    def patched(config, tier, **extra): extra["timeout"] = payload["timeout_s"]; return orig(config, tier, **extra)
    tg.create_tier_client = patched
    status, err, state, decision = "OK", None, {}, None
    try:
        ta = TradingAgentsGraph(selected_analysts=tuple(payload.get("analysts", ("market", "social", "news", "fundamentals"))), debug=False, config=tcfg)
        for nm in ("deep_thinking_llm", "quick_thinking_llm"):
            if str(getattr(getattr(ta, nm), "openai_api_base", None)).rstrip("/") != f"http://127.0.0.1:{port}/v1": raise RuntimeError(f"{nm} not bound to the sandbox bridge")
        state, decision = ta.propagate(payload["symbol"], payload["trade_date"])
    except Exception as e: status, err = "ERROR", f"{type(e).__name__}: {str(e)[:300]}"
    return json.loads(json.dumps({"status": status, "error": err, "decision": decision, "final_state": state}, default=str))
