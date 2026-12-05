# Read-only audit, 2026-11-28 (no rerun, no model call, no strategy change)
Independent re-computation (plain python, raw CSV) vs the saved run:
- Window: 417 bars, 2025-03-19 to 2026-11-27, 2026-01-15 excluded; no weekend, zero-volume or flat bars. Matches runs.db (window, eval start 2026-03-24, excluded date).
- SMA path (selected strategy, 50/200): SMA200 first valid 2026-01-07 (index 199). Fast was ABOVE slow from then until a death cross on 2026-03-09 (inside the 250-bar warmup, so masked). On the first evaluation bar (2026-03-24) fast 1416.54 < slow 1448.65, and fast stayed below slow for all 167 bars (end 1252.89 vs 1322.19). Zero golden crosses in the evaluation window: confirmed independently. The saved zero-trade result is consistent.
- Database/report: runs.db has 1 run, 0 trades, 417 equity rows (min=max value 100,000, shares 0); the terminal report matches the db row (cash 100,000, alloc 0.90, fee/slippage 0.0005, final value 100,000, open shares 0).
- 25 weekdays in the window have no bar. They are counted here but the per-date holiday match was done earlier against NSE circulars/holiday tables and was NOT re-done in this audit.
- No Yahoo split/bonus falls inside this window (only 2024-10-28 in range), so the raw Close is not distorted by an adjustment within the window; dividends are not adjusted in Close (raw).
Defects and limits found (substantive items first):
1. Execution path unproven on real data: with zero trades, fills, costs, sizing and cash rejection ran only in synthetic tests. Nothing real tested them.
2. An entry whose computed quantity is 0 (cash too small) is dropped silently by vbt_runner (e_fill & qty>0) rather than logged as a rejection. No effect on this run; would hide a rejection in a future one. Not fixed.
3. The fixed 250-bar warmup is longer than the SMA200 needs (200), so 50 evaluation bars were given up, including the death-cross region; chosen before the strategy and kept, as the user approved.
4. Crossover entries need a cross EVENT inside the evaluation window; a state already "above" at the start gives no entry. This is the disclosed design choice, and it did not matter here (fast started below).
5. RSI helper is not classic SMA-seeded Wilder (unselected, see derived_validation.json).
6. Holiday/calendar match for the 25 window gaps relies on the earlier reconciliation.
