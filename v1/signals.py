import numpy as np, pandas as pd
from .indicators import sma, rsi_wilder
def make_signals(df, template, p, first_signal_idx=0):
    """Decision-close signals. Same rules as V0 but with classic Wilder RSI. RSI thresholds fixed (30/70) as in V0 templates."""
    c = df["Close"]
    if template == "sma_crossover":
        f, s = sma(c, p["fast"]), sma(c, p["slow"]); above = f > s
        entries = above & ~above.shift(1, fill_value=False) & f.shift(1).notna() & s.shift(1).notna()
        exits = ~above & above.shift(1, fill_value=False) & f.notna() & s.notna()
    elif template == "rsi_mean_reversion":
        r, t = rsi_wilder(c, p["rsi_window"]), sma(c, p["trend_sma"]); entries = (c > t) & (r < 30); exits = r > 70
    else: raise ValueError("template not whitelisted")
    mask = pd.Series(np.arange(len(df)) >= first_signal_idx, index=df.index)
    return (entries.fillna(False) & mask), (exits.fillna(False) & mask)
