"""RESEARCH-ONLY cutoff mode (no portfolio, no DB, no fills, no orders). Cutoff = run timestamp; prices = last verified session. The session-only governor (run_daily) is untouched.
Usage: research_only.py preflight   -> supervisor-side source preflight for the saved shortlist, NO LLM calls."""
import sys, os, json, datetime as dt; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from v1 import datasvc, evidence as ev
SHORT = ["BSE.NS", "ICICIBANK.NS", "KOTAKBANK.NS", "BHARTIARTL.NS", "ETERNAL.NS"]   # saved 2026-11-27 screening shortlist
now = dt.datetime.now(dt.timezone.utc); cut = now.astimezone(dt.timezone(dt.timedelta(hours=5, minutes=30))).date().isoformat(); wk = (dt.date.fromisoformat(cut) - dt.timedelta(days=7)).isoformat()
out = {"cutoff_utc": now.isoformat(), "as_of": cut, "mode": "research_only", "symbols": {}}
for s in SHORT:
    f = datasvc.fetch({"method": "get_fundamentals", "args": [s, cut]})["text"]; n = datasvc.fetch({"method": "get_news", "args": [s, wk, cut]})["text"]; m = datasvc.fetch({"method": "get_verified_market_snapshot", "args": [s, cut, 30]})["text"]
    rf, rn = ev.record("get_fundamentals", [s, cut], f), None; rn = ev.record("get_news", [s, wk, cut], n); rm = ev.record("get_verified_market_snapshot", [s, cut, 30], m)
    last = [l for l in m.splitlines() if l.startswith("- Latest trading row used")]
    ok = rf["status"] == "OK" and rn["status"] == "OK" and rm["status"] == "OK" and s in m[:120]
    out["symbols"][s] = {"fundamentals": {k: rf.get(k) for k in ("status", "fields", "problems", "sha256")}, "news": {k: rn.get(k) for k in ("status", "articles", "relevant", "problems", "sha256")}, "news_items": rn.get("items"),
                         "market": {"status": rm["status"], "last_row": last[0] if last else None, "sha256": rm["sha256"]}, "preflight_pass": ok}
print(json.dumps(out, indent=1)); json.dump(out, open("v1_runs/research_only_preflight_%s.json" % cut, "w"), indent=1)
