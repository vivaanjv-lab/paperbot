"""Immutable SOURCED SUPPLEMENT for official-session bars that Yahoo lacks: NSE CM UDiFF bhavcopy (official NSE archive, raw unadjusted prices).
Never overwrites a Yahoo bar and never rewrites raw files. Bars are converted to Yahoo's CURRENT price basis only with Yahoo's own split events, then RECONCILED against
Yahoo on both neighbouring official sessions; a bar is usable only if both reconcile within tolerance. Provenance (URL, file sha256, retrieval time) travels with every bar."""
import io, os, zipfile, hashlib, json, sqlite3, datetime as dt
import pandas as pd, numpy as np
URL = "https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{d}_F_0000.csv.zip"
TOL = 0.001   # 0.1% close tolerance after basis conversion (engineering default)
SCHEMA = """CREATE TABLE IF NOT EXISTS supplement_bars(symbol TEXT, date TEXT, source TEXT, url TEXT, file_sha256 TEXT, retrieved_utc TEXT, raw_open REAL, raw_high REAL, raw_low REAL, raw_close REAL, raw_volume REAL,
  basis_factor REAL, open REAL, high REAL, low REAL, close REAL, volume REAL, recon_prev_maxdiff REAL, recon_next_maxdiff REAL, reconciled INTEGER, PRIMARY KEY(symbol,date));
CREATE TRIGGER IF NOT EXISTS supplement_no_update BEFORE UPDATE ON supplement_bars BEGIN SELECT RAISE(ABORT,'supplement_bars is immutable'); END;
CREATE TRIGGER IF NOT EXISTS supplement_no_delete BEFORE DELETE ON supplement_bars BEGIN SELECT RAISE(ABORT,'supplement_bars is immutable'); END;"""
def fetch(date_iso, folder, timeout=30):
    """One public GET of the NSE archive file; saved unchanged. Returns (path, sha256, url, retrieved_utc)."""
    import requests
    d = date_iso.replace("-", ""); url = URL.format(d=d); os.makedirs(folder, exist_ok=True); path = f"{folder}/BhavCopy_NSE_CM_0_0_0_{d}_F_0000.csv.zip"
    if not os.path.exists(path):
        r = requests.get(url, timeout=timeout, headers={"User-Agent": "Mozilla/5.0 (research prototype)"}); r.raise_for_status()
        open(path, "wb").write(r.content)
    b = open(path, "rb").read(); return path, hashlib.sha256(b).hexdigest(), url, dt.datetime.now(dt.timezone.utc).isoformat()
def parse(path, universe_rows, date_iso):
    """Returns DataFrame indexed by yahoo_symbol (EQ series, mapped by ISIN so renames cannot mis-map): raw OHLC, volume."""
    z = zipfile.ZipFile(path); b = pd.read_csv(io.BytesIO(z.read(z.namelist()[0])))
    assert (b.TradDt == date_iso).all(), "trade date mismatch inside file"
    isin = {r["isin"]: r["yahoo_symbol"] for r in universe_rows}
    eq = b[b.SctySrs == "EQ"]; e = eq[eq.ISIN.isin(isin)].copy(); e["ysym"] = e.ISIN.map(isin)
    # fallback by ticker ONLY for universe symbols whose ISIN is absent that day (ISINs change at face-value splits/demergers); same ticker + EQ series
    rest = {y for y in isin.values()} - set(e.ysym); fb = eq[(eq.TckrSymb + ".NS").isin(rest) & ~eq.ISIN.isin(isin)].copy(); fb["ysym"] = fb.TckrSymb + ".NS"
    e = pd.concat([e, fb])
    return e.set_index("ysym")[["OpnPric", "HghPric", "LwPric", "ClsPric", "TtlTradgVol", "PrvsClsgPric"]].rename(columns={"OpnPric": "Open", "HghPric": "High", "LwPric": "Low", "ClsPric": "Close", "TtlTradgVol": "Volume"})
def basis_factor(yahoo_df, date):
    """Product of Yahoo split ratios with ex-date AFTER `date` (Yahoo back-adjusts earlier prices by this)."""
    if "Stock Splits" not in yahoo_df: return 1.0
    sp = yahoo_df["Stock Splits"].fillna(0); sp = sp[(sp != 0) & (sp.index > pd.Timestamp(date))]
    return float(np.prod(sp.values)) if len(sp) else 1.0
def to_yahoo_basis(row, f): return {"Open": row.Open / f, "High": row.High / f, "Low": row.Low / f, "Close": row.Close / f, "Volume": row.Volume * f}
def reconcile_close(yahoo_df, bhav, date):
    """max relative close difference between Yahoo and converted bhavcopy over symbols present in both; per-symbol dict."""
    out = {}
    for s, r in bhav.iterrows():
        y = yahoo_df.get(s)
        if y is None or pd.Timestamp(date) not in y.index: continue
        c = r.Close / basis_factor(y, date); out[s] = abs(y.loc[pd.Timestamp(date), "Close"] / c - 1)
    return out
def build_supplement(frames, universe_rows, missing_dates, folder, neighbours):
    """missing_dates: official sessions lacking Yahoo bars. neighbours: {missing_date: (prev_session, next_session)}. Fetches bhavcopy for all of them, returns (DataFrame rows, per-date audit)."""
    rows, audit = [], {}
    for d in missing_dates:
        p, n = neighbours[d]
        fetched = {x: fetch(x, folder) for x in (p, d, n)}
        bh = {x: parse(fetched[x][0], universe_rows, x) for x in fetched}
        rp, rn = reconcile_close(frames, bh[p], p), reconcile_close(frames, bh[n], n)
        audit[d] = {"files": {x: {"url": fetched[x][2], "sha256": fetched[x][1]} for x in fetched}, "n_symbols_in_file": len(bh[d]), "recon_prev_max": max(rp.values()) if rp else None, "recon_next_max": max(rn.values()) if rn else None}
        for s, r in bh[d].iterrows():
            y = frames.get(s)
            if y is None or pd.Timestamp(d) in y.index: continue    # never overwrite or invent
            f = basis_factor(y, d); a = to_yahoo_basis(r, f); pd_, nd_ = rp.get(s), rn.get(s)
            ok = int(pd_ is not None and nd_ is not None and pd_ <= TOL and nd_ <= TOL and r.Volume > 0 and r.Low <= min(r.Open, r.Close) and r.High >= max(r.Open, r.Close))
            rows.append({"symbol": s, "date": d, "source": "nse_bhavcopy_udiff", "url": fetched[d][2], "file_sha256": fetched[d][1], "retrieved_utc": fetched[d][3],
                         "raw_open": r.Open, "raw_high": r.High, "raw_low": r.Low, "raw_close": r.Close, "raw_volume": r.Volume, "basis_factor": f, **{k.lower(): v for k, v in a.items()},
                         "recon_prev_maxdiff": pd_, "recon_next_maxdiff": nd_, "reconciled": ok})
    return pd.DataFrame(rows), audit
def store(con, df):
    con.executescript(SCHEMA)
    for r in df.to_dict("records"):
        con.execute("INSERT OR IGNORE INTO supplement_bars VALUES(:symbol,:date,:source,:url,:file_sha256,:retrieved_utc,:raw_open,:raw_high,:raw_low,:raw_close,:raw_volume,:basis_factor,:open,:high,:low,:close,:volume,:recon_prev_maxdiff,:recon_next_maxdiff,:reconciled)", r)
def as_frames(df):
    """symbol -> DataFrame(Open..Volume, Stock Splits=0) of RECONCILED supplement bars only."""
    out = {}
    for s, g in df[df.reconciled == 1].groupby("symbol"):
        x = g.set_index(pd.to_datetime(g["date"]))[["open", "high", "low", "close", "volume"]]; x.columns = ["Open", "High", "Low", "Close", "Volume"]; x["Stock Splits"] = 0.0; out[s] = x
    return out

def verify_split(frames, universe_rows, symbol, exdate, prev_session, folder):
    """Evidence that a Yahoo split event is a real NSE corporate action AND Yahoo's history is back-adjusted consistently around it:
    (a) NSE raw prev-close / raw close on the ex-date break is within 10% of the split ratio, (b) Yahoo close on the prior session x ratio == NSE raw prev-close (tol), (c) Yahoo close on ex-date == NSE raw close (tol).
    Returns (ok, details, override_ref). Only supports this split event; other breaks in the window still apply."""
    y = frames[symbol]; ratio = float(y.loc[pd.Timestamp(exdate), "Stock Splits"])
    p1, h1, u1, _ = fetch(exdate, folder); p0, h0, u0, _ = fetch(prev_session, folder)
    b1, b0 = parse(p1, universe_rows, exdate), parse(p0, universe_rows, prev_session)
    if symbol not in b1.index or symbol not in b0.index: return False, {"error": "symbol not found by ISIN in bhavcopy"}, None
    r1, r0 = b1.loc[symbol], b0.loc[symbol]; brk = r1.PrvsClsgPric / r1.Close
    yp, yx = y.loc[pd.Timestamp(prev_session), "Close"], y.loc[pd.Timestamp(exdate), "Close"]
    d = {"ratio": ratio, "nse_break_ratio": float(brk), "yahoo_prev_x_ratio_vs_nse_prevclose": float(yp * ratio / r1.PrvsClsgPric - 1), "yahoo_exdate_close_vs_nse_close": float(yx / r1.Close - 1),
         "nse_prev_session_close_equals_exdate_prevclose": bool(abs(r0.Close / r1.PrvsClsgPric - 1) < 1e-6)}
    ok = abs(brk / ratio - 1) < 0.10 and abs(d["yahoo_prev_x_ratio_vs_nse_prevclose"]) <= TOL and abs(d["yahoo_exdate_close_vs_nse_close"]) <= TOL and d["nse_prev_session_close_equals_exdate_prevclose"]
    return bool(ok), d, (f"nse_bhavcopy:{u1}#sha256={h1}; prev:{u0}#sha256={h0}" if ok else None)
