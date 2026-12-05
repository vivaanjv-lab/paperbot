import sqlite3
SCHEMA = """
CREATE TABLE IF NOT EXISTS runs(run_id TEXT PRIMARY KEY, created_utc TEXT, label TEXT, ticker TEXT, data_file TEXT,
 window_start TEXT, eval_start TEXT, window_end TEXT, excluded_dates TEXT, template TEXT, params_json TEXT, proposal_file TEXT,
 research_file TEXT, cash REAL, alloc REAL, fee REAL, slippage REAL, final_cash REAL, final_value REAL, open_shares REAL,
 n_trades INTEGER, status TEXT, notes TEXT);
CREATE TABLE IF NOT EXISTS trades(run_id TEXT, n INTEGER, entry_date TEXT, entry_price REAL, exit_date TEXT, exit_price REAL,
 shares REAL, pnl REAL, status TEXT);
CREATE TABLE IF NOT EXISTS equity(run_id TEXT, date TEXT, value REAL, cash REAL, shares REAL);
"""
def connect(path="runs.db"):
    c = sqlite3.connect(path); c.executescript(SCHEMA); return c
