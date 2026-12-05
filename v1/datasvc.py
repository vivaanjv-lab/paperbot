"""Supervisor-side READ-ONLY market-data service for the sandboxed research graph. Keyless Yahoo (yfinance) only, a fixed method allowlist, validated scalar arguments, bounded output.
No accounts, no keys, nothing from the user's data is sent: only a ticker/date/indicator string chosen by the research graph."""
import re
METHODS = {"get_stock_data", "get_indicators", "get_fundamentals", "get_balance_sheet", "get_cashflow", "get_income_statement", "get_news", "get_global_news", "get_insider_transactions", "get_verified_market_snapshot"}
UNAVAILABLE = {"get_macro_indicators", "get_prediction_markets"}   # tools the graph may call that V1 deliberately does not serve; answered with an explicit NO DATA, never fetched
_ARG = re.compile(r"^[\w&\.\^\-: ]{0,60}$"); MAX_OUT = 200_000
_cfg_done = False
def _configure():
    global _cfg_done
    if _cfg_done: return
    from tradingagents.default_config import build_default_config
    from tradingagents.dataflows.config import set_config
    c = build_default_config(); c["data_vendors"] = {k: "yfinance" for k in ("core_stock_apis", "technical_indicators", "fundamental_data", "news_data")}; c["tool_vendors"] = {}
    set_config(c); _cfg_done = True
def fetch(args):
    m = args.get("method"); a = args.get("args", [])
    if m in UNAVAILABLE: return {"text": f"NO DATA: the source '{m}' is not provided in this V1 run (free read-only Yahoo route only). Do not infer values from it."}   # disclosed gap, nothing fetched
    if m not in METHODS: raise PermissionError(f"data method not allowlisted: {str(m)[:40]}")
    if not isinstance(a, list) or len(a) > 6 or any(not (x is None or isinstance(x, (str, int))) or isinstance(x, bool) or (isinstance(x, str) and not _ARG.match(x)) for x in a): raise ValueError("invalid arguments")
    _configure()
    if m == "get_verified_market_snapshot":   # tools.py calls the Yahoo snapshot builder directly (bypasses the router); serve it supervisor-side, Yahoo only
        from tradingagents.dataflows.vendors.yahoo.snapshot import build_verified_market_snapshot
        if len(a) != 3 or not isinstance(a[2], int): raise ValueError("invalid arguments")
        return {"text": str(build_verified_market_snapshot(*a))[:MAX_OUT]}
    from tradingagents.dataflows.router import route_to_vendor
    out = route_to_vendor(m, *a)
    return {"text": str(out)[:MAX_OUT]}
