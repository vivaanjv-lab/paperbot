"""Step 2: daily NSE OHLCV loader (personal research prototype; not point-in-time data)."""
import json, os, sys, datetime as dt
P = os.path.dirname(os.path.abspath(__file__))
for k, v in {"HOME": P + "/.home", "XDG_CACHE_HOME": P + "/.cache"}.items():
    os.environ[k] = v; os.makedirs(v, exist_ok=True)
import pandas as pd, yfinance as yf

TICKER = "RELIANCE.NS"
START = "2019-01-01"       # fixed before any run
END_EXCLUSIVE = "2026-11-28"  # yfinance end is exclusive -> last possible bar 2026-11-27

def load(ticker=TICKER, start=START, end=END_EXCLUSIVE):
    t0 = dt.datetime.now(dt.timezone.utc).isoformat()
    df = yf.Ticker(ticker).history(start=start, end=end, interval="1d", auto_adjust=False, actions=True)
    t1 = dt.datetime.now(dt.timezone.utc).isoformat()
    if df.empty: raise RuntimeError("no rows returned")
    df.index = pd.to_datetime(df.index).tz_localize(None).normalize()
    return df, t0, t1

def validate(df):
    r = {}
    r["duplicate_dates"] = int(df.index.duplicated().sum())
    r["monotonic_increasing"] = bool(df.index.is_monotonic_increasing)
    core = ["Open", "High", "Low", "Close", "Volume"]
    r["nan_cells_core"] = int(df[core].isna().sum().sum())
    r["nonpositive_prices"] = int((df[["Open", "High", "Low", "Close"]] <= 0).sum().sum())
    r["ohlc_inconsistent_rows"] = int(((df.High < df[["Open", "Close", "Low"]].max(axis=1)) | (df.Low > df[["Open", "Close", "High"]].min(axis=1))).sum())
    r["zero_volume_rows"] = int((df.Volume == 0).sum())
    wk = pd.bdate_range(df.index.min(), df.index.max())
    missing = wk.difference(df.index)
    r["weekdays_without_bar"] = len(missing)   # includes NSE holidays; no official calendar used
    gaps = df.index.to_series().diff().dt.days.dropna()
    r["max_gap_calendar_days"] = int(gaps.max())
    r["gaps_over_5_days"] = {str(d.date()): int(g) for d, g in gaps[gaps > 5].items()}
    r["ok"] = r["duplicate_dates"] == 0 and r["monotonic_increasing"] and r["nan_cells_core"] == 0 and r["nonpositive_prices"] == 0 and r["ohlc_inconsistent_rows"] == 0
    return r

def main():
    df, t0, t1 = load()
    v = validate(df)
    splits = df.loc[df["Stock Splits"] != 0, "Stock Splits"]
    divs = df.loc[df["Dividends"] != 0, "Dividends"]
    adj_ratio = (df["Adj Close"] / df["Close"])
    meta = {
        "source": "Yahoo Finance via yfinance " + yf.__version__, "ticker": TICKER, "interval": "1d",
        "auto_adjust": False, "requested_start": START, "requested_end_exclusive": END_EXCLUSIVE,
        "first_bar": str(df.index.min().date()), "last_bar": str(df.index.max().date()), "rows": int(len(df)),
        "retrieval_started_utc": t0, "retrieval_finished_utc": t1,
        "adjustment_treatment": "Open/High/Low/Close are as returned with auto_adjust=False (Yahoo history is split-adjusted; NOT dividend-adjusted). 'Adj Close' is separately dividend-adjusted and is not used for execution.",
        "splits_in_range": {str(k.date()): float(x) for k, x in splits.items()},
        "dividend_events_in_range": int(len(divs)),
        "adj_close_to_close_ratio_first_last": [float(adj_ratio.iloc[0]), float(adj_ratio.iloc[-1])],
        "validation": v,
        "caveats": "Personal research prototype. Yahoo data is not approved for commercial redistribution, is not point-in-time, and may be revised.",
    }
    df.to_csv(P + "/data/RELIANCE_NS_daily_raw.csv")
    json.dump(meta, open(P + "/data/RELIANCE_NS_daily_meta.json", "w"), indent=2)
    return df, meta

if __name__ == "__main__":
    df, meta = main()
    print(json.dumps({k: meta[k] for k in ["source","ticker","auto_adjust","first_bar","last_bar","rows","splits_in_range","dividend_events_in_range","adj_close_to_close_ratio_first_last"]}, indent=1))
    print(json.dumps(meta["validation"], indent=1))
    print(df.tail(3)[["Open","High","Low","Close","Adj Close","Volume"]].to_string())
