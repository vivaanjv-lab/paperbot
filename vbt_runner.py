"""Step 5: thin vectorbt adapter. Hypothetical personal research; pipeline demo only.
Signals at close t -> fill at raw Open t+1 (shift 1). Valued at raw Close. Long-only, whole shares, no pyramiding.
Quantity is fixed at the DECISION close: floor(alloc * cash_at_decision_close / decision_close).
If cash at the actual fill (qty*Open*(1+slip)*(1+fee)) is short, vectorbt rejects the whole order (allow_partial=False)."""
import numpy as np, pandas as pd, vectorbt as vbt

def sma(s, n): return s.rolling(n).mean()
def rsi_wilder(s, n):
    d = s.diff(); up = d.clip(lower=0); dn = -d.clip(upper=0)
    au = up.ewm(alpha=1/n, adjust=False, min_periods=n).mean(); ad = dn.ewm(alpha=1/n, adjust=False, min_periods=n).mean()
    return 100 - 100/(1 + au/ad)

def make_signals(df, template, p, first_signal_idx):
    c = df["Close"]
    if template == "sma_crossover":
        f, s = sma(c, p["fast"]), sma(c, p["slow"])
        above = f > s
        entries = above & ~above.shift(1, fill_value=False) & f.shift(1).notna() & s.shift(1).notna()
        exits = ~above & above.shift(1, fill_value=False) & f.notna() & s.notna()
    elif template == "rsi_mean_reversion":
        r, t = rsi_wilder(c, p["rsi_window"]), sma(c, p["trend_sma"])
        entries = (c > t) & (r < 30)
        exits = r > 70
    else:
        raise ValueError("template not whitelisted")
    entries, exits = entries.fillna(False), exits.fillna(False)
    mask = pd.Series(np.arange(len(df)) >= first_signal_idx, index=df.index)   # warmup: no signals before this bar
    return (entries & mask), (exits & mask)

def run(df, entries, exits, cash, alloc, fee, slip):
    """df: raw Open/Close. entries/exits: decision-close signals. Returns vectorbt Portfolio."""
    e_fill, x_fill = entries.shift(1, fill_value=False), exits.shift(1, fill_value=False)   # act next session
    size = pd.Series(np.nan, index=df.index)
    qty = pd.Series(0.0, index=df.index)
    for _ in range(len(df) + 1):   # fixed point: cash at each decision close depends on earlier trades only
        size[:] = np.nan; size[e_fill] = qty[e_fill]
        pf = vbt.Portfolio.from_signals(close=df["Close"], price=df["Open"], entries=e_fill & (qty > 0), exits=x_fill,
                                        size=size.where(e_fill, np.nan).fillna(0).where(e_fill, np.inf), size_type="amount",
                                        direction="longonly", accumulate=False, allow_partial=False, fees=fee, slippage=slip,
                                        init_cash=cash, freq="D")
        cash_dec = pf.cash()   # cash after each bar's close
        new = pd.Series(0.0, index=df.index)
        for i in np.flatnonzero(entries.values):
            if i + 1 < len(df): new.iloc[i + 1] = np.floor(alloc * cash_dec.iloc[i] / df["Close"].iloc[i])
        if (new == qty).all(): break
        qty = new
    return pf, qty
