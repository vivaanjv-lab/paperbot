import sys
import pandas as pd, numpy as np
from vbt_runner import run
idx = pd.bdate_range("2026-01-05", periods=6)
def mk(o, c): return pd.DataFrame({"Open": o, "Close": c}, index=idx)
B = lambda l: pd.Series(l, index=idx)
fee, slip, cash, alloc = 0.0005, 0.0005, 100000.0, 0.9
T = lambda s: pd.Series([s == i for i in range(6)], index=idx)
fails = 0
def chk(name, got, exp, tol=1e-6):
    global fails; ok = abs(got - exp) <= tol; fails += not ok; print("PASS" if ok else "FAIL", name, "got", round(got, 6), "expected", round(exp, 6))
# Test 1: entry decision at bar0 close=100 -> qty=floor(0.9*100000/100)=900; fill bar1 open=101 -> price 101*1.0005; exit decision bar3 -> fill bar4 open=110
df = mk([100,101,102,103,110,111], [100,100,101,104,109,112])
pf, q = run(df, T(0), T(3), cash, alloc, fee, slip)
buy_px, sell_px = 101*(1+slip), 110*(1-slip)
exp_cash = cash - 900*buy_px*(1+fee) + 900*sell_px*(1-fee)
chk("t1 qty", q.iloc[1], 900); chk("t1 trades", pf.trades.count(), 1)
chk("t1 buy price", pf.trades.records_readable["Avg Entry Price"].iloc[0], buy_px)
chk("t1 final cash", pf.cash().iloc[-1], exp_cash, 1e-4); chk("t1 final value", pf.value().iloc[-1], exp_cash, 1e-4)
chk("t1 value at close bar2 (holding 900 @ close 101)", pf.value().iloc[2], cash - 900*buy_px*(1+fee) + 900*101, 1e-4)
# Test 2: gap up next open makes whole order unaffordable -> rejected, no partial fill. qty at decision = 900 (close 100); open 120 -> 900*120*1.0005*1.0005 > 100000
df = mk([100,120,120,120,120,120], [100,120,120,120,120,120])
pf, q = run(df, T(0), T(4), cash, alloc, fee, slip)
chk("t2 qty at decision", q.iloc[1], 900); chk("t2 trades (rejected whole order)", pf.trades.count(), 0); chk("t2 cash unchanged", pf.cash().iloc[-1], cash)
# Test 3: no pyramiding, second entry signal while long ignored
df = mk([100,100,100,100,100,100], [100,100,100,100,100,100])
e = pd.Series([True, True, False, False, False, False], index=idx)
pf, q = run(df, e, T(4), cash, alloc, fee, slip)
chk("t3 trades", pf.trades.count(), 1); chk("t3 max position", pf.assets().max(), 900)
# Test 4: exit signal while flat does nothing
pf, q = run(df, T(5), T(0), cash, alloc, fee, slip); chk("t4 trades", pf.trades.count(), 0)
# Test 5: sizing from cash at decision, second trade uses cash left after first (hand-computed)
df = mk([100,100,100,100,100,100], [100,100,100,100,50,50])
pf, q = run(df, pd.Series([True,False,False,True,False,False], index=idx), pd.Series([False,False,True,False,False,False], index=idx), cash, alloc, fee, slip)
c1 = cash - 900*100*(1+slip)*(1+fee) + 900*100*(1-slip)*(1-fee)   # exit decision bar2, fill bar3 open
q2 = np.floor(alloc*c1/100.0)   # entry decision bar3 (close 100) -> fill bar4 open 100
chk("t5 second qty from decision cash", q.iloc[4], q2); chk("t5 trades", pf.trades.count(), 2)
print("failures:", fails)

sys.exit(1 if fails else 0)
