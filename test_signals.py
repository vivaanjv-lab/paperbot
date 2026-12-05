import sys
import pandas as pd, numpy as np
from vbt_runner import make_signals, rsi_wilder
idx = pd.bdate_range("2026-01-05", periods=10)
fails = 0
def chk(n, ok): 
    global fails; fails += not ok; print("PASS" if ok else "FAIL", n)
# SMA crossover, fast=2 slow=3, closes hand-computed (see comments): above = F,F,F,F,F,T,T,T,F,F from idx0
c = pd.Series([10,10,10,9,8,12,14,13,9,8], index=idx, dtype=float); df = pd.DataFrame({"Close": c})
e, x = make_signals(df, "sma_crossover", {"fast": 2, "slow": 3}, 0)
chk("sma entry only at idx5", list(np.flatnonzero(e)) == [5]); chk("sma exit only at idx8", list(np.flatnonzero(x)) == [8])
e2, x2 = make_signals(df, "sma_crossover", {"fast": 2, "slow": 3}, 6)
chk("warmup mask: no entry when the cross happened before the first signal bar (no initial entry while already above)", list(np.flatnonzero(e2)) == [] and list(np.flatnonzero(x2)) == [8])
# starts already above: rising series, no cross -> no entries
up = pd.DataFrame({"Close": pd.Series(np.arange(10.0, 20.0), index=idx)})
e3, x3 = make_signals(up, "sma_crossover", {"fast": 2, "slow": 3}, 0)
chk("already above, no cross -> no entry, no exit", e3.sum() == 0 and x3.sum() == 0)
# RSI: independent plain-python Wilder (alpha=1/n, seeded with first diff)
def rsi_ref(vals, n):
    out = [None]*len(vals); au = ad = None; k = 0
    for i in range(1, len(vals)):
        d = vals[i]-vals[i-1]; u, dn = max(d, 0), max(-d, 0); a = 1/n
        au, ad = (u, dn) if au is None else (a*u+(1-a)*au, a*dn+(1-a)*ad); k += 1
        if k >= n: out[i] = 100.0 if ad == 0 else 100-100/(1+au/ad)
    return out
vals = [100,102,101,105,103,99,98,101,107,110]
r = rsi_wilder(pd.Series(vals, index=idx, dtype=float), 2)
ref = rsi_ref(vals, 2)
chk("wilder RSI matches independent reference (n=2)", all((np.isnan(a) and b is None) or abs(a-b) < 1e-9 for a, b in zip(r, ref)))
rise = pd.DataFrame({"Close": pd.Series(np.arange(10.0, 20.0), index=idx)})
_, xr = make_signals(rise, "rsi_mean_reversion", {"rsi_window": 2, "trend_sma": 3}, 0)
chk("rising series RSI=100 -> exit signals from idx2 on", list(np.flatnonzero(xr)) == list(range(2, 10)))
# entry rule: close>trend SMA and RSI<30 (independent evaluation of the rule on a crafted series)
cr = [50,60,70,80,90,100,110,120,119,118,117]; ix = pd.bdate_range("2026-01-05", periods=len(cr))
d2 = pd.DataFrame({"Close": pd.Series(cr, index=ix, dtype=float)})
e4, _ = make_signals(d2, "rsi_mean_reversion", {"rsi_window": 2, "trend_sma": 3}, 0)
rr = rsi_ref(cr, 2); sm = pd.Series(cr, dtype=float).rolling(3).mean()
exp = [i for i in range(len(cr)) if rr[i] is not None and not np.isnan(sm[i]) and cr[i] > sm[i] and rr[i] < 30]
chk(f"rsi entry rule matches reference (entries at {exp})", list(np.flatnonzero(e4)) == exp)
print("note: crafted RSI entry case fires %d time(s)" % len(exp))
print("failures:", fails)
# RSI entry that DOES fire: long base at 90, rally, then pullback while close still above the 8-bar SMA
cf = [80]*10 + [100,110,120,130,128,124,120]
ixf = pd.bdate_range("2026-01-05", periods=len(cf)); df5 = pd.DataFrame({"Close": pd.Series(cf, index=ixf, dtype=float)})
e5, _ = make_signals(df5, "rsi_mean_reversion", {"rsi_window": 2, "trend_sma": 8}, 0)
rr5 = rsi_ref(cf, 2); sm5 = pd.Series(cf, dtype=float).rolling(8).mean()
exp5 = [i for i in range(len(cf)) if rr5[i] is not None and not np.isnan(sm5[i]) and cf[i] > sm5[i] and rr5[i] < 30]
chk(f"rsi entry fires and matches reference (entries at {exp5})", len(exp5) >= 1 and list(np.flatnonzero(e5)) == exp5)
print("failures (after added RSI firing case):", fails)

sys.exit(1 if fails else 0)
