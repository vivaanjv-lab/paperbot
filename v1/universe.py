"""Nifty 50 dated membership snapshots. A snapshot is what the source said on retrieval_date; it is NOT historical membership for old dates."""
import csv, io, datetime as dt
NSE_LIST_URL = "https://www.niftyindices.com/IndexConstituent/ind_nifty50list.csv"
def parse_constituents_csv(text, snapshot_date, source=NSE_LIST_URL, retrieved_utc=None):
    rows = list(csv.DictReader(io.StringIO(text))); out = []
    for r in rows:
        sym = (r.get("Symbol") or "").strip()
        if not sym: continue
        out.append({"snapshot_date": snapshot_date, "symbol": sym, "yahoo_symbol": sym + ".NS", "name": (r.get("Company Name") or "").strip(),
                    "sector": (r.get("Industry") or "UNKNOWN").strip(), "isin": (r.get("ISIN Code") or "").strip(), "source": source,
                    "retrieved_utc": retrieved_utc or dt.datetime.now(dt.timezone.utc).isoformat(), "note": "dated snapshot; mapping symbol+'.NS' is unverified against Yahoo until data retrieval"})
    return out
def validate_snapshot(rows):
    errs = []
    if len(rows) != 50: errs.append(f"expected 50 constituents, got {len(rows)}")
    syms = [r["symbol"] for r in rows]
    if len(set(syms)) != len(syms): errs.append("duplicate symbols")
    return errs
def store_snapshot(con, rows):
    errs = validate_snapshot(rows)
    if errs: raise ValueError("; ".join(errs))
    con.executemany("INSERT OR IGNORE INTO universe_snapshots VALUES(:snapshot_date,:symbol,:yahoo_symbol,:name,:sector,:isin,:source,:retrieved_utc,:note)", rows)
def membership_changes(con, old_date, new_date):
    a = {s for (s,) in con.execute("SELECT symbol FROM universe_snapshots WHERE snapshot_date=?", (old_date,))}
    b = {s for (s,) in con.execute("SELECT symbol FROM universe_snapshots WHERE snapshot_date=?", (new_date,))}
    return {"added": sorted(b - a), "removed": sorted(a - b)}
def fetch_list(url=NSE_LIST_URL, timeout=30):
    """Public read of NSE Indices' constituent CSV (one request). Returns text."""
    import requests
    r = requests.get(url, timeout=timeout, headers={"User-Agent": "Mozilla/5.0 (research prototype)"}); r.raise_for_status(); return r.text
