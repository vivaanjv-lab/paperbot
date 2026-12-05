import numpy as np, pandas as pd
def sma(s, n): return s.rolling(n).mean()
def rsi_wilder(close, n=14):
    """Classic Wilder RSI: first average = simple mean of first n gains/losses (at index n), then avg = (prev*(n-1)+x)/n.
    Replaces V0's nonstandard ewm-seeded helper."""
    c = close.astype(float).to_numpy(); out = np.full(len(c), np.nan)
    if len(c) <= n: return pd.Series(out, index=close.index)
    d = np.diff(c); g = np.where(d > 0, d, 0.0); l = np.where(d < 0, -d, 0.0)
    ag, al = g[:n].mean(), l[:n].mean()
    def rs(ag, al): return 100.0 if al == 0 and ag > 0 else (50.0 if al == 0 else 100 - 100 / (1 + ag / al))
    out[n] = rs(ag, al)
    for i in range(n, len(d)):
        ag = (ag * (n - 1) + g[i]) / n; al = (al * (n - 1) + l[i]) / n; out[i + 1] = rs(ag, al)
    return pd.Series(out, index=close.index)
