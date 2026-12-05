# Nifty 50 V1 (hypothetical simulated orders only)
No broker, no real or broker-paper orders, no real money. Not financial advice, not a profitability claim. No V2. No recurring or scheduled activation is set up. Status: see ACCEPTANCE.md (read it first: it separates what was tested, observed live, and only replayed).

## Prerequisites
- Python 3.12 and the packages pinned in environment/pip-freeze.txt (pandas, vectorbt, yfinance, langgraph and others). Live research additionally needs the TradingAgents package (pinned commit c4544913a14ed3df5f1ed7b9e8483270ce20682a, see environment/PINS_PROVENANCE.md) and a free NVIDIA endpoint key file whose path is given in the env var NVIDIA_API_KEY_FILE. Never put a key inside this folder. Tests and the replay need neither the key nor the network.
- Sandbox layout (needed by the research sandbox tests): bubblewrap (`bwrap`) installed, and this folder must sit inside a project directory that also holds a self-contained `.venv` and `.uv-python` (the venv's python must resolve inside that project directory, because the sandbox mounts only those paths). Without it, the sandbox-dependent tests (tests/test_resume.py kill tests and others that run research workers) fail with `bwrap: execvp .../.venv/bin/python`. Pure-Python modules and the offline replay do not need it.
- Run everything from this folder: `python -W ignore <script>`.

## Approved simulation policy (policy/approved_policy_v1.json)
Virtual capital INR 1,000,000; max 10 positions; max 10% per stock; max 80% total exposure; max 30% per sector; 20% cash reserve; drawdown halt 10%; stale price max 1 session; fee 0.1% and slippage 0.1% per side; gap buffer 0.5%; strategies sma_crossover@v1 and rsi_mean_reversion@v1 only. The user approved this policy in chat on 2026-11-28 22:59 IST. The approval string in the JSON is a recorded note, not a cryptographic proof: the code cannot stop code that edits code.

## Run the tests
`python -W ignore -m unittest discover -s tests -t .`   (about 355 tests; the suite was run per module, see evidence/suite_summary.txt)

## Offline replay of the recorded live dry-run (no network, no LLM, no key)
`python -W ignore replay_final.py --qualification`
Reads bundled frozen inputs (replay_inputs/frozen_inputs) and recorded research records and model outputs (replay_inputs/), writes an isolated persistent qualification DB under v1_runs/replay_qualification/ and prints a report labelled REPLAY. A second run resumes it and returns ALREADY_DONE. It cannot refresh data. It is not live research and not the observed final state of the live run.

## Daily dry-run command (needs network and a key; do not run casually)
`python -W ignore daily_forward.py --qualification --live-research` : prospective as_of is the latest closed NSE session; frozen inputs are written under v1_runs/forward/<as_of>/inputs; the persistent qualification DB is v1_runs/forward/<as_of>/qualification/qual.db; nothing is written to a portfolio DB. `--execute` (writes the simulated portfolio DB v1_runs/forward_portfolio.db) is refused in qualification mode and was never run. The decision deadline is the next session open (09:15 IST) minus 5 minutes.

## Layout
v1/ package (risk governor, shadow portfolio, daily pipeline, data quality, screening, research wrapper, stance bridge, forward/qualification, realwire sandbox, llm proxy); tests/; policy/; data/ (bundled universe and supplement files); reports/; evidence/ (acceptance evidence, replay DB, suite logs); replay_inputs/.

## Threat model
LLM output, research and strategy are untrusted. Only the supervisor code writes policy, the DB and order authority. A missing source is an explicit state (UNAVAILABLE), not an error; abstention is valid.

## V0 prototype
The earlier RELIANCE.NS prototype (old fee model, Rs 1 lakh) is kept in README_V0_prototype.md for history only. It is not the V1 entrypoint.
