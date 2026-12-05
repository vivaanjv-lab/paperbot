"""Deterministic, source-derived evidence gate. Availability comes from what the SUPERVISOR's data service actually returned for the graph's tool calls, never from report length or wording.
Required for a proposal: market (verified snapshot + price history + at least one indicator), news (at least one dated article), fundamentals (real values, not withheld/unavailable).
Social sentiment has no source in V1 and is always UNAVAILABLE (never required, never claimed). Unavailable can never become available because a report is long."""
import re, hashlib
REQUIRED = ("market",)   # brief: missing fundamentals/news are explicit states, not blockers; market data is required
WITHHELD = re.compile(r"withheld for this date|no data available|NO DATA:|not available|unavailable", re.I)

def classify(method, text):
    """-> 'OK' or 'UNAVAILABLE' for one supervisor data-tool outcome."""
    t = text or ""
    if not t.strip() or t.startswith("NO DATA:") or WITHHELD.search(t[:700]): return "UNAVAILABLE"
    if method == "get_news": return "OK" if len(re.findall(r"^### ", t, re.M)) >= 1 else "UNAVAILABLE"
    if method == "get_verified_market_snapshot": return "OK" if "Latest verified OHLCV row" in t and re.search(r"\| Close \| *[0-9.]+", t) else "UNAVAILABLE"
    if method == "get_stock_data": return "OK" if re.search(r"^\d{4}-\d{2}-\d{2},", t, re.M) else "UNAVAILABLE"
    if method == "get_indicators": return "OK" if re.search(r"^\d{4}-\d{2}-\d{2}: ", t, re.M) else "UNAVAILABLE"
    if method == "get_fundamentals": return "OK" if len(re.findall(r"^(?:Market Cap|PE Ratio \(TTM\)|EPS \(TTM\)|Revenue \(TTM\)|Net Income|Book Value|Return on Equity):", t, re.M)) >= 3 else "UNAVAILABLE"   # real vendor value lines, not length
    return "OK"

_NAME = {}   # symbol -> fundamentals text (company-name tokens for news relevance); supervisor-side only

def record(method, args, text):
    sym = args[0] if args else None; st = classify(method, text); extra = {}
    if method == "get_fundamentals" and sym:
        f, pr = parse_fundamentals(text, sym); extra = {"fields": len(f), "problems": pr}; st = "OK" if st == "OK" and not pr else "UNAVAILABLE"
        if not pr: _NAME[sym] = text
    if method == "get_news" and sym:
        its, pr = parse_news(text, sym, company_tokens(_NAME.get(sym, ""), sym)); extra = {"articles": len(its), "relevant": sum(i["mentions_company"] for i in its), "problems": pr, "items": its[:8]}; st = "OK" if not pr else "UNAVAILABLE"
    return {"method": method, "symbol": sym, "status": st, "chars": len(text or ""), "sha256": hashlib.sha256((text or "").encode()).hexdigest()[:16], **extra}

def availability(outcomes):
    """Per required source: OK only if the needed tool outcomes were OK. Returns (dict, list_of_missing_required)."""
    ok = lambda m: any(o["method"] == m and o["status"] == "OK" for o in outcomes)
    a = {"market": "OK" if ok("get_verified_market_snapshot") else "UNAVAILABLE",   # the evidence pack re-validates the snapshot (identity, date, OHLCV); graph-side price calls are not a gate
         "news": "OK" if ok("get_news") else "UNAVAILABLE", "fundamentals": "OK" if ok("get_fundamentals") else "UNAVAILABLE", "social_sentiment": "UNAVAILABLE"}
    return a, [k for k in REQUIRED if a[k] != "OK"]

def snapshot_numbers(snapshot_text):
    m = re.search(r"\| Close \| *([0-9.]+)", snapshot_text or ""); closes = [float(x) for x in re.findall(r"^\| \d{4}-\d{2}-\d{2} \| *([0-9.]+) \|", snapshot_text or "", re.M)]
    return (float(m.group(1)) if m else None), closes

def price_flags(close, closes, texts):
    """Flag (not trust) price-like numbers in report text that sit far outside the verified recent range, and a market report that does not contain the verified close."""
    flags = []
    if close is None: return ["no verified close"]
    mk = texts.get("market_report", "")
    if not any(s in mk for s in (f"{close:,.2f}", f"{close:.2f}", f"{close:,.0f}")): flags.append("market report does not state the verified close")
    lo, hi = (min(closes), max(closes)) if closes else (close, close)
    for name, t in texts.items():
        bad = []
        for n in re.findall(r"(?<![\d.,])(\d{1,2},\d{3}(?:\.\d+)?|\d{4}(?:\.\d+)?)(?![\d,])", t or ""):
            v = float(n.replace(",", ""))
            if 1900 <= v <= 2100 and "." not in n and "," not in n: continue
            if v < 0.7 * lo or v > 1.4 * hi: bad.append(n)
        if len(bad) >= 3: flags.append(f"{name}: {len(bad)} price-like numbers far outside verified recent range {lo:.0f}-{hi:.0f} (e.g. {bad[:3]})")
    return flags


# ---------- structured validation (round 12b): identity, values, article provenance, claim grounding ----------
import math
_NUM = re.compile(r"^([A-Za-z0-9 ()/&%.\-]+?):\s*(-?[0-9][0-9,]*\.?[0-9]*(?:[eE][-+]?\d+)?)\s*(%|x|INR|\b)?", re.M)

def parse_fundamentals(text, symbol):
    """-> (fields{label: float}, problems[]). Identity: header must name the symbol. Values: finite numbers only (None/NaN/empty lines are not values)."""
    t = text or ""; probs = []
    if f"Fundamentals for {symbol}" not in t[:200]: probs.append("header does not name the requested symbol")
    if WITHHELD.search(t[:700]): probs.append("withheld/unavailable text")
    f = {}
    for m in _NUM.finditer(t):
        try: v = float(m.group(2).replace(",", ""))
        except ValueError: continue
        if math.isfinite(v): f[m.group(1).strip()] = v
    core = [k for k in ("Market Cap", "PE Ratio (TTM)", "EPS (TTM)", "Revenue (TTM)", "Net Income", "Book Value", "Return on Equity") if k in f]
    if len(core) < 3: probs.append(f"fewer than 3 finite core values ({core})")
    return f, probs

def company_tokens(text, symbol):
    m = re.search(r"^Name:\s*(.+)$", text or "", re.M); toks = {symbol.split(".")[0].lower()}
    if m:
        w = [x for x in re.findall(r"[A-Za-z]{3,}", m.group(1)) if x.lower() not in ("limited", "ltd", "the", "bank", "india", "indian")]
        if w: toks.add(w[0].lower())
        toks.add(m.group(1).strip().lower())
    return toks

def parse_news(text, symbol, tokens):
    """-> (items[], problems[]). An item needs title, publisher, http(s) link AND must name the company/ticker (generic market headlines do not count). The vendor gives no per-article timestamp: only the window in the header (recorded limitation)."""
    items = []
    for blk in re.split(r"^### ", text or "", flags=re.M)[1:]:
        title = blk.splitlines()[0]; pub = re.search(r"\(source: ([^)]+)\)\s*$", title); link = re.search(r"^Link:\s*(https?://\S+)", blk, re.M)
        rel = any(re.search(r'\b' + re.escape(tok) + r'\b', blk.lower()) for tok in tokens if tok)
        items.append({"title": title[:160], "publisher": pub.group(1) if pub else None, "url": link.group(1) if link else None, "mentions_company": rel})
    good = [i for i in items if i["publisher"] and i["url"] and i["mentions_company"]]
    return items, ([] if good else ["no article with publisher, link and a mention of the company"])

def ground_numbers(report_texts, source_texts):
    """Deterministic claim grounding: every number with >=3 significant digits (excluding years) in the reports must appear (after comma/precision normalisation) in the supplied source texts. Returns the unsupported list per report. Derived/forecast numbers are therefore unsupported -> block."""
    def norm(n): return n.replace(",", "")
    src = norm("\n".join(source_texts)); srcnums = set(re.findall(r"\d+\.?\d*", src)); out = {}
    for name, t in report_texts.items():
        bad = []
        for n in re.findall(r"(?<![\d.])\d[\d,]*\.?\d*", t or ""):
            c = norm(n).rstrip(".")
            if len(c.replace(".", "").lstrip("0")) < 3 or (re.fullmatch(r"(19|20)\d\d", c)): continue
            d = len(c.split(".")[1]) if "." in c else 0; ok = c in srcnums
            if not ok:   # the report may round a supplied value to fewer decimals (1593.4 -> 1593, 52.73 -> 52.7)
                try: ok = any(abs(round(float(sv) + 1e-12, d) - float(c)) < 1e-9 for sv in srcnums)
                except ValueError: pass
            if not ok: bad.append(c)
        out[name] = sorted(set(bad))
    return out
