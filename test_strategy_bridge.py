import sys
from strategy_bridge import validate
cases = [
 ("valid sma", {"template":"sma_crossover","params":{"fast":20,"slow":150}}, True),
 ("valid rsi", {"template":"rsi_mean_reversion","params":{"rsi_window":5,"trend_sma":200}}, True),
 ("sma fast>=slow impossible via ranges but equal bound", {"template":"sma_crossover","params":{"fast":50,"slow":100}}, True),
 ("unknown template", {"template":"momentum","params":{}}, False),
 ("code injection key", {"template":"sma_crossover","params":{"fast":20,"slow":150},"code":"import os"}, False),
 ("fast out of range", {"template":"sma_crossover","params":{"fast":5,"slow":150}}, False),
 ("slow out of range", {"template":"sma_crossover","params":{"fast":20,"slow":300}}, False),
 ("float param", {"template":"sma_crossover","params":{"fast":20.5,"slow":150}}, False),
 ("bool param", {"template":"sma_crossover","params":{"fast":True,"slow":150}}, False),
 ("missing param", {"template":"rsi_mean_reversion","params":{"rsi_window":5}}, False),
 ("rsi window 1", {"template":"rsi_mean_reversion","params":{"rsi_window":1,"trend_sma":200}}, False),
 ("rsi thresholds override", {"template":"rsi_mean_reversion","params":{"rsi_window":5,"trend_sma":200,"entry_rsi_below":40}}, False),
 ("not object", [1], False),
]
bad = 0
for n, p, exp in cases:
    ok, why = validate(p)
    flag = "PASS" if ok == exp else "FAIL"; bad += ok != exp
    print(flag, n, "->", "accepted" if ok else "rejected", why)
print("failures:", bad)

sys.exit(1 if bad else 0)
