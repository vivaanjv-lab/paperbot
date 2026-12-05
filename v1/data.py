"""Daily OHLCV retrieval via yfinance (Yahoo, unofficial; personal research only: not point-in-time, may be revised, no redistribution).
Sequential, polite pacing, one retry. Per-symbol provenance; failures are recorded, never silently dropped."""
import time, datetime as dt
import pandas as pd
def fetch_daily(symbols, start, end_exclusive, pause_s=1.0, retries=1, ticker_factory=None):
    import yfinance as yf
    mk = ticker_factory or (lambda s: yf.Ticker(s))
    frames, prov = {}, []
    for s in symbols:
        t0 = dt.datetime.now(dt.timezone.utc).isoformat(); err = None; df = None
        for attempt in range(retries + 1):
            try:
                df = mk(s).history(start=start, end=end_exclusive, interval="1d", auto_adjust=False, actions=True)
                err = None if df is not None and len(df) else "no rows returned"
                if err is None: break
            except Exception as e: err = f"{type(e).__name__}: {str(e)[:200]}"
            time.sleep(pause_s * (attempt + 1))
        t1 = dt.datetime.now(dt.timezone.utc).isoformat()
        if err is None:
            df.index = pd.to_datetime(df.index).tz_localize(None).normalize(); frames[s] = df
            prov.append({"symbol": s, "source": "yfinance", "retrieval_started_utc": t0, "retrieval_finished_utc": t1, "rows": len(df),
                         "first_bar": str(df.index.min().date()), "last_bar": str(df.index.max().date()), "status": "OK", "error": None})
        else:
            prov.append({"symbol": s, "source": "yfinance", "retrieval_started_utc": t0, "retrieval_finished_utc": t1, "rows": 0, "first_bar": None, "last_bar": None, "status": "UNAVAILABLE", "error": err})
        time.sleep(pause_s)
    return frames, prov
