"""Bounded real read: Yahoo daily bars for N Nifty 50 symbols + ^NSEI. Personal research; not point-in-time."""
import sys, json, pickle, time
sys.path.insert(0, ".")
from v1 import universe, data
n = int(sys.argv[1])
rows = universe.parse_constituents_csv(open("data/nifty50_list_raw_2026-11-28.csv").read(), "2026-11-28")
syms = [r["yahoo_symbol"] for r in rows][:n] if n < 50 else [r["yahoo_symbol"] for r in rows]
t = time.time(); frames, prov = data.fetch_daily(syms + ["^NSEI"], "2025-01-01", "2026-11-28", pause_s=1.0, retries=1)
pickle.dump({"frames": frames, "prov": prov, "rows": rows}, open(f"v1_runs/real_{n}.pkl", "wb"))
print("secs", round(time.time() - t), "ok", len(frames), "failed", [(p["symbol"], p["error"]) for p in prov if p["status"] != "OK"])
for s, df in frames.items():
    if s in ("^NSEI", syms[0]): print(s, len(df), df.index.min().date(), df.index.max().date())
