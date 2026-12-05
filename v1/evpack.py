"""Evidence pack: the ONLY factual input the proposal step trusts. Built by the supervisor from data-tool outputs (no LLM text). Every item has an id, value, source sha256 and
either a vendor field name or a formula over other pack items. Fetch timestamps are included only if actually captured (else 'unknown'). Research reports are NOT in the pack:
they stay untrusted commentary. The validator binds every claim the proposal model makes to the cited items' VALUES (numbers must match; the cited items must be relevant to the template)."""
import re, json, hashlib, math

def _sha(t): return hashlib.sha256((t or "").encode()).hexdigest()
def _f(x):
    try:
        v = float(str(x).replace(",", "")); return v if math.isfinite(v) else None
    except ValueError: return None

def _last_session(as_of):
    import datetime as _dt
    from .nse_calendar import is_session
    d = _dt.date.fromisoformat(as_of)
    for _ in range(12):
        if is_session(d): return d.isoformat()
        d -= _dt.timedelta(days=1)
    return None

def build(symbol, as_of, sources, bars=None, bars_fetched_utc=None):
    """sources: list of {method, args, text, fetched_utc?}. -> pack dict {items:{id:item}, missing:{...}, sha}"""
    items = {}; missing = {}
    def add(i, v, src, field=None, formula=None, unit=None): items[i] = {"id": i, "value": v, "source_sha256": src["sha"], "source_method": src["method"], "fetched_utc": src.get("fetched_utc") or "unknown", **({"field": field} if field else {}), **({"formula": formula} if formula else {}), **({"unit": unit} if unit else {})}
    by = {}
    for s in sources:
        t = s.get("text") or ""; by.setdefault(s["method"], []).append({"method": s["method"], "sha": _sha(t), "text": t, "fetched_utc": s.get("fetched_utc")})
    snap = next((x for x in by.get("get_verified_market_snapshot", []) if f"snapshot for {symbol}" in x["text"][:120]), None)
    mkt_why = None
    if snap:
        import datetime as _dt
        t = snap["text"]; m = re.search(r"Latest trading row used: (\d{4}-\d{2}-\d{2})", t); ohlcv = {}
        for lab in ("Open", "High", "Low", "Close", "Volume"):
            mm = re.search(rf"^\| {lab} \| *([0-9.]+) \|", t, re.M); ohlcv[lab] = _f(mm.group(1)) if mm else None
        try: ls = _last_session(as_of)
        except Exception as e: ls = None; mkt_why = f"calendar unverified ({type(e).__name__})"
        if mkt_why: pass
        elif not m: mkt_why = "no parseable last-row date"
        elif ls is None or m.group(1) != ls: mkt_why = f"last row {m.group(1) if m else None} is not the most recent NSE session at or before as_of {as_of} ({ls}); the governor's 1-session staleness is separate and unchanged"
        elif any(v is None for v in ohlcv.values()): mkt_why = "snapshot lacks a full OHLCV row"
        elif not (ohlcv["Low"] <= ohlcv["Close"] <= ohlcv["High"] and ohlcv["Low"] <= ohlcv["Open"] <= ohlcv["High"]): mkt_why = "OHLC row is internally inconsistent"
    if not snap: missing["market"] = "no verified snapshot naming the symbol"
    elif mkt_why: missing["market"] = mkt_why; snap = None
    else:
        add("snap.last_row_date", m.group(1), snap, field="Latest trading row used")
        for lab, v in ohlcv.items(): add(f"snap.{lab.lower()}", v, snap, field=lab)
        for mm in re.finditer(r"^\| (close_\d+_[es]ma|rsi|boll(?:_ub|_lb)?|macd[sh]?|atr) \| *(-?[0-9.]+) \|", t, re.M):
            if _f(mm.group(2)) is not None: add(f"ind.{mm.group(1)}", _f(mm.group(2)), snap, field=mm.group(1))
        g = lambda k: items.get(k, {}).get("value")
        if g("ind.close_50_sma") is not None and g("ind.close_200_sma") is not None:
            add("drv.sma50_minus_sma200", round(g("ind.close_50_sma") - g("ind.close_200_sma"), 4), snap, formula="ind.close_50_sma - ind.close_200_sma")
        if g("snap.close") is not None and g("ind.close_200_sma"):
            add("drv.close_vs_sma200_pct", round((g("snap.close") / g("ind.close_200_sma") - 1) * 100, 4), snap, formula="(snap.close / ind.close_200_sma - 1) * 100", unit="%")
        if g("snap.close") is not None and g("ind.close_50_sma"):
            add("drv.close_vs_sma50_pct", round((g("snap.close") / g("ind.close_50_sma") - 1) * 100, 4), snap, formula="(snap.close / ind.close_50_sma - 1) * 100", unit="%")
        if g("ind.rsi") is not None: add("drv.rsi_zone", "oversold(<30)" if g("ind.rsi") < 30 else "overbought(>70)" if g("ind.rsi") > 70 else "neutral(30-70)", snap, formula="ind.rsi thresholds 30/70")
    if snap and bars is not None:
        try:
            from .indicators import sma as _sma, rsi_wilder as _rsi
            c = bars.astype(float); c = c[[str(i.date()) <= as_of for i in c.index]]
            src = {"method": "saved_bars", "sha": _sha(",".join(f"{i.date()}:{v:.6g}" for i, v in c.tail(260).items())), "fetched_utc": bars_fetched_utc}   # original bar retrieval time from the saved-bars provenance record when supplied, else unknown
            if len(c) < 201 or str(c.index[-1].date()) != items["snap.last_row_date"]["value"]: missing["bars"] = "saved bars too short or last bar date differs from the snapshot row"
            else:
                vals = {"bar.close": float(c.iloc[-1]), "bar.sma_50": float(_sma(c, 50).iloc[-1]), "bar.sma_200": float(_sma(c, 200).iloc[-1]), "bar.rsi_14": float(_rsi(c, 14).iloc[-1])}
                fm = {"bar.close": "last saved close", "bar.sma_50": "mean of last 50 saved closes", "bar.sma_200": "mean of last 200 saved closes", "bar.rsi_14": "v1.indicators.rsi_wilder(saved closes, 14)"}
                bad = []
                if abs(vals["bar.close"] / items["snap.close"]["value"] - 1) > 0.005: bad.append("close")
                for k, vk, tol in (("bar.sma_50", "ind.close_50_sma", 0.02), ("bar.sma_200", "ind.close_200_sma", 0.02)):
                    if vk in items and abs(vals[k] / items[vk]["value"] - 1) > tol: bad.append(k)
                if "ind.rsi" in items and abs(vals["bar.rsi_14"] - items["ind.rsi"]["value"]) > 3: bad.append("bar.rsi_14")
                if bad: missing["bars"] = f"saved-bar values disagree with the vendor snapshot beyond tolerance: {bad}; bar items dropped"
                else:
                    for k, v in vals.items(): add(k, round(v, 4), src, formula=fm[k])
        except Exception as e: missing["bars"] = f"bar computation failed ({type(e).__name__})"
    elif snap: missing["bars"] = "no saved bars supplied"
    fu = next((x for x in by.get("get_fundamentals", []) if f"Fundamentals for {symbol}" in x["text"][:200] and not re.search(r"withheld", x["text"][:700], re.I)), None)
    if not fu:
        _fx = by.get("get_fundamentals", [])
        missing["fundamentals"] = ("no get_fundamentals response captured" if not _fx else "vendor withheld point-in-time fundamentals (supervisor outcome UNAVAILABLE)" if any(re.search(r"withheld", x["text"][:700], re.I) for x in _fx) else "fundamentals response did not name the symbol")
    else:
        n = 0
        for mm in re.finditer(r"^([A-Za-z0-9 ()/&%.\-]+?):\s*(-?[0-9][0-9,]*\.?[0-9]*(?:[eE][-+]?\d+)?)", fu["text"], re.M):
            v = _f(mm.group(2))
            if v is not None: add("fund." + re.sub(r"[^a-z0-9]+", "_", mm.group(1).strip().lower()).strip("_"), v, fu, field=mm.group(1).strip()); n += 1
        if n < 3: missing["fundamentals"] = "fewer than 3 finite fields"
        add("fund.vintage", "present-day vendor snapshot, no historical vintage", fu, field="caveat")
    nw = next((x for x in by.get("get_news", []) if symbol in x["text"][:80]), None)
    if not nw: missing["news"] = "no news response naming the symbol"
    else:
        from .evidence import parse_news, company_tokens
        its, _ = parse_news(nw["text"], symbol, company_tokens(fu["text"] if fu else "", symbol)); k = 0
        for it in its:
            if it["publisher"] and it["url"]:
                k += 1; add(f"news.{k}", {"title": it["title"], "publisher": it["publisher"], "url": it["url"], "mentions_company": it["mentions_company"]}, nw, field="article")
        if not k: missing["news"] = "no article with publisher and link"
        elif not any(v["value"]["mentions_company"] for i, v in items.items() if i.startswith("news.")): missing["news_company_specific"] = "no article names the company"
    for mth in ("get_macro_indicators", "get_prediction_markets"): missing[mth] = "not provided in V1"
    missing["social_sentiment"] = "no feed"
    pack = {"symbol": symbol, "as_of": as_of, "items": items, "missing": missing}; pack["sha256"] = _sha(json.dumps(pack, sort_keys=True, default=str)); return pack

NEEDED_ANY = {"sma_crossover": (("bar.sma_50", "bar.sma_200"), ("ind.close_50_sma", "ind.close_200_sma")), "rsi_mean_reversion": (("bar.rsi_14", "bar.close", "bar.sma_200"),)}   # RSI only from saved bars (Wilder14), never from the vendor value
GROUNDED_PARAMS = {"sma_crossover": {"fast": 50, "slow": 200}, "rsi_mean_reversion": {"rsi_window": 14, "trend_sma": 200}}   # periods the pack actually carries (50/200 SMA from the snapshot; vendor rsi default window 14, assumed not read)
_OPS = {">": lambda a, b: a > b, "<": lambda a, b: a < b, ">=": lambda a, b: a >= b, "<=": lambda a, b: a <= b}
_isnum = lambda x: isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)

def validate_assertions(pack, template, params, assertions):
    """Typed assertions only: {"field","op","value"} or {"field","op","other"}. Each is EVALUATED against pack values (relation must be true, no abs/sign/year exemptions, no free-text numbers).
    Params must equal the periods the pack grounds. Returns (ok, reasons, facts[str]) ; facts are generated deterministically from pack values, never from model text."""
    if template == "ABSTAIN": return True, [], []
    r = []; it = pack["items"]; facts = []; touched = set()
    if template not in GROUNDED_PARAMS: return False, [f"template {template!r} not allowed"], []
    if params != GROUNDED_PARAMS[template]: r.append(f"params {params} are not the periods grounded by the pack {GROUNDED_PARAMS[template]}")
    if not isinstance(assertions, list) or not (1 <= len(assertions) <= 8): return False, r + ["1-8 typed assertions required"], []
    for a in assertions:
        if not isinstance(a, dict) or a.get("op") not in _OPS or "field" not in a or set(a) not in ({"field", "op", "value"}, {"field", "op", "other"}): r.append("malformed assertion"); continue
        f = a["field"]
        if f not in it or not _isnum(it[f]["value"]): r.append(f"field {f!r} is not a numeric pack item"); continue
        if "other" in a:
            o = a["other"]
            if o not in it or not _isnum(it[o]["value"]): r.append(f"other {o!r} is not a numeric pack item"); continue
            rhs, rd = it[o]["value"], f"{o} ({it[o]['value']})"; touched.add(o)
        else:
            if not _isnum(a["value"]): r.append("value must be a number"); continue
            rhs, rd = a["value"], str(a["value"])
        touched.add(f)
        if not _OPS[a["op"]](it[f]["value"], rhs): r.append(f"assertion false: {f} ({it[f]['value']}) {a['op']} {rd}"); continue
        facts.append(f"{f} ({it[f]['value']}) {a['op']} {rd}")
    if not any(all(i in touched for i in grp) for grp in NEEDED_ANY[template]): r.append(f"template {template} requires assertions touching one of {NEEDED_ANY[template]}")
    if template == "rsi_mean_reversion" and "bar.rsi_14" not in it: r.append("RSI template needs saved-bar RSI14 in the pack (not available)")
    return not r, r, facts
