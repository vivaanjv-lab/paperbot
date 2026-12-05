# RELIANCE.NS research-to-backtest prototype (hypothetical personal research)
Pipeline demo, not evidence of AI skill. Not financial advice. Illustrative, incomplete cost model. No broker and no real or broker-paper orders, no real money. V1 records hypothetical simulated orders only.

## What happened
- Research (TradingAgents 0.7.1, model nvidia/nemotron-3-ultra-550b-a55b) saved in runs/research_*.json. It is NOT point-in-time: news and fundamentals reflect the run time. Fundamentals were withheld, there was no company news, sentiment sources 404'd, macro data was unavailable. Its numbers are unverified model output (close and 50 SMA spot-checked; its 200 SMA differs from this repo's window value).
- Strategy proposal (separate record, runs/proposal_*.json): sma_crossover fast 50 / slow 200, accepted by strategy_bridge.py. Two model calls: the first returned empty text (output cap spent on reasoning), the second is the accepted one.
- One backtest (vectorbt, Portfolio.from_signals): signals at close shifted one session, fills at raw next Open, valued at raw Close, long-only, whole shares, no pyramiding, quantity from cash at the decision close (90%), whole order rejected if cash at the fill is short. Rs 1,00,000 simulated cash, 0.05% fee and 0.05% slippage per side.
- Result: 0 trades, cash unchanged. The 50 SMA stayed below the 200 SMA for all 167 evaluation bars. Entry is never taken at the start if fast is already above slow.
- Sizing/fill logic is tested only on SYNTHETIC bars (14 assertions) and signal rules on SYNTHETIC series (8 assertions). No RELIANCE trade ever exercised the fill path.

## Data
data/RELIANCE_NS_daily_raw.csv and _meta.json are unchanged Yahoo output (yfinance 1.8.0, auto_adjust=False, 2019-01-01 to 2026-11-27, 1953 rows). meta.validation.ok=true is structural only. See derived_validation.json for the known session defects, the approved 417-bar derived window (2025-03-19 to 2026-11-27, excluding 2026-01-15, 250-session warmup, evaluation from 2026-03-24), costs, and limitations.

## Versions
Python 3.12.16. vectorbt 1.2.1, yfinance 1.8.0, tradingagents 0.7.1, openai 3.60.0, pandas 3.1.1, numpy 2.5.5, langgraph 1.2.24, langchain-core 1.8.5

## Reproduce WITHOUT calling any provider or rerunning the evaluation
Safe, offline (synthetic data only): python test_strategy_bridge.py ; python test_vbt_runner.py ; python test_signals.py
Inspect results: sqlite3 runs.db "select * from runs"; the terminal output is runs/step7_terminal_output.txt.
DO NOT RUN (not needed to review): agent_bridge.py and propose_strategy.py call a model provider and need an API key file; run_once.py needs --confirmed-inputs and refuses if runs.db already holds a run. Do not delete runs.db to rerun without the user's say.

## Known limitations
Window is short and single regime; price basis limited verification; no point-in-time data; incomplete costs; RSI helper seeded unlike classic Wilder (unselected alternative, see derived_validation.json); research indicators unverified.
