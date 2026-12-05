"""Step 7 driver. Exactly ONE run. Refuses to run without --confirmed-inputs (user approval of cash/cost) and refuses a second run."""
import sys, json, glob, datetime as dt, pandas as pd, numpy as np
from strategy_bridge import validate
from vbt_runner import make_signals, run
import runs_db
CASH, ALLOC, FEE, SLIP = 100000.0, 0.90, 0.0005, 0.0005   # illustrative scenario inputs, not broker rates
START, EXCLUDE, WARMUP = "2025-03-19", ["2026-01-15"], 250
if "--confirmed-inputs" not in sys.argv: sys.exit("refused: cash/cost assumptions not confirmed by the user")
db = runs_db.connect()
if db.execute("select count(*) from runs").fetchone()[0] > 0: sys.exit("refused: a run already exists (one run only)")
pf_file = sorted(glob.glob("runs/proposal_*.json"))
prop = [json.load(open(f)) | {"_f": f} for f in pf_file]; prop = [p for p in prop if p["validation_ok"]][-1]
ok, why = validate(prop["proposal"]); assert ok, why
template, params = prop["proposal"]["template"], prop["proposal"]["params"]
df = pd.read_csv("data/RELIANCE_NS_daily_raw.csv", parse_dates=["Date"]).set_index("Date")[["Open", "Close"]]
df = df.loc[START:].drop([pd.Timestamp(d) for d in EXCLUDE], errors="ignore")
assert len(df) == 417 and df.isna().sum().sum() == 0
e, x = make_signals(df, template, params, WARMUP)
pf, qty = run(df, e, x, CASH, ALLOC, FEE, SLIP)
tr = pf.trades.records_readable; val = pf.value(); cash = pf.cash(); sh = pf.assets()
rid = dt.datetime.now(dt.timezone.utc).strftime("run_%Y%m%dT%H%M%SZ")
open_sh = float(sh.iloc[-1])
db.execute("insert into runs values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (rid, dt.datetime.now(dt.timezone.utc).isoformat(),
  "hypothetical personal research; pipeline demo, not evidence of AI skill", "RELIANCE.NS", "data/RELIANCE_NS_daily_raw.csv", str(df.index[0].date()),
  str(df.index[WARMUP].date()), str(df.index[-1].date()), ",".join(EXCLUDE), template, json.dumps(params), prop["_f"], "runs/" + prop["research_file"].split("/")[-1],
  CASH, ALLOC, FEE, SLIP, float(cash.iloc[-1]), float(val.iloc[-1]), open_sh, int(len(tr)), "completed", "illustrative costs; brokerage/STT/exchange/GST/stamp/DP not modelled"))
for i, r in tr.iterrows():
    db.execute("insert into trades values(?,?,?,?,?,?,?,?,?)", (rid, int(i), str(r["Entry Timestamp"])[:10], float(r["Avg Entry Price"]), str(r["Exit Timestamp"])[:10], float(r["Avg Exit Price"]), float(r["Size"]), float(r["PnL"]), str(r["Status"])))
for d in df.index: db.execute("insert into equity values(?,?,?,?,?)", (rid, str(d.date()), float(val[d]), float(cash[d]), float(sh[d])))
db.commit()
print("HYPOTHETICAL PERSONAL RESEARCH. Pipeline demo, not evidence of AI skill. Illustrative, incomplete cost model.")
print(f"{rid} RELIANCE.NS {template} {params}; window {df.index[0].date()}..{df.index[-1].date()} (excl {EXCLUDE}); evaluation from {df.index[WARMUP].date()} ({len(df)-WARMUP} bars)")
print(f"cash {CASH:,.0f} alloc {ALLOC:.0%} fee {FEE:.2%}/side slippage {SLIP:.2%}/side; trades {len(tr)}; open shares at end {open_sh:g}; final value {val.iloc[-1]:,.2f}")
if len(tr): print(tr[["Entry Timestamp", "Avg Entry Price", "Exit Timestamp", "Avg Exit Price", "Size", "PnL", "Status"]].to_string())
print("signals: entries", int(e.sum()), "exits", int(x.sum()), "(no entry is taken if the fast SMA is already above the slow at evaluation start)")
