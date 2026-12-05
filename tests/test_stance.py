import json, os, sys, tempfile, sqlite3, re, unittest
import numpy as np, pandas as pd
from types import SimpleNamespace as NS
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from v1 import evpack, stance, realwire
from v1.indicators import sma, rsi_wilder
from v1.strategy import validate_v1
S, AS = "TST.NS", "2026-11-27"
def bars(n=320, drift=0.004, seed=1):
    r = np.random.default_rng(seed); idx = pd.bdate_range(end=AS, periods=n); c = 100 * np.cumprod(1 + drift + r.normal(0, 0.006, n)); return pd.Series(c, index=idx)
def snap_text(c, sym=S, d=AS, rsi_shift=0.0, sma_scale=1.0):
    x = float(c.iloc[-1]); s50, s200, rs = float(sma(c, 50).iloc[-1]) * sma_scale, float(sma(c, 200).iloc[-1]) * sma_scale, float(rsi_wilder(c, 14).iloc[-1]) + rsi_shift
    return f"## Verified market data snapshot for {sym}\n\n- Requested analysis date: {d}\n- Latest trading row used: {d}\n\n### Latest verified OHLCV row\n\n| Field | Value |\n|---|---:|\n| Open | {x*0.99:.2f} |\n| High | {x*1.01:.2f} |\n| Low | {x*0.98:.2f} |\n| Close | {x:.2f} |\n| Volume | 100000 |\n\n### Verified technical indicators (latest row)\n\n| Indicator | Value |\n|---|---:|\n| close_50_sma | {s50:.2f} |\n| close_200_sma | {s200:.2f} |\n| rsi | {rs:.2f} |\n"
def pack_for(c=None, **kw):
    c = bars() if c is None else c; return evpack.build(S, AS, [{"method": "get_verified_market_snapshot", "text": snap_text(c, **kw)}], bars=c)

REPORT = {"final_trade_decision": "Rating: Overweight. The stock is in a sustained uptrend with the 50-day above the 200-day moving average.", "market_report": "Technical view: price holds above the 200 SMA, momentum constructive.", "investment_plan": "Accumulate on pullbacks."}
BULL = {"stance": "bullish_trend", "refs": [{"section": "final_trade_decision", "quote": "The stock is in a sustained uptrend with the 50-day above the 200-day moving average."}], "assertions": [{"field": "bar.sma_50", "op": ">", "other": "bar.sma_200"}]}

class PackBars(unittest.TestCase):
    def test_bar_items_computed_with_existing_wilder_and_formulas(self):
        c = bars(); pk = pack_for(c); it = pk["items"]
        self.assertAlmostEqual(it["bar.rsi_14"]["value"], round(float(rsi_wilder(c, 14).iloc[-1]), 4)); self.assertIn("rsi_wilder", it["bar.rsi_14"]["formula"]); self.assertNotIn("bars", pk["missing"])
    def test_vendor_disagreement_drops_bar_items(self):
        pk = pack_for(rsi_shift=10.0); self.assertIn("bars", pk["missing"]); self.assertNotIn("bar.rsi_14", pk["items"])
    def test_short_bars_missing(self):
        self.assertIn("bars", pack_for(bars(150))["missing"] if False else evpack.build(S, AS, [{"method": "get_verified_market_snapshot", "text": snap_text(bars())}], bars=bars(150))["missing"])
    def test_last_row_must_be_most_recent_session(self):
        pk = evpack.build(S, "2026-11-30", [{"method": "get_verified_market_snapshot", "text": snap_text(bars(), d=AS)}], bars=bars()); self.assertIn("market", pk["missing"])   # Monday 11-30 is a session; the 11-27 row is a session stale
        self.assertNotIn("market", evpack.build(S, "2026-11-28", [{"method": "get_verified_market_snapshot", "text": snap_text(bars(), d=AS)}], bars=bars())["missing"])   # Saturday: Friday row is the last session

class Decide(unittest.TestCase):
    pk = pack_for()
    def t(self, out, rating="Overweight", sections=REPORT): return stance.decide(self.pk, rating, sections, out)
    def test_bullish_maps_to_sma_with_lineage(self):
        d, why = self.t(BULL); self.assertEqual(why, []); self.assertEqual((d["template"], d["params"]), ("sma_crossover", {"fast": 50, "slow": 200})); self.assertEqual(d["refs"][0]["section"], "final_trade_decision")
    def test_quote_not_in_original_rejected(self):
        b = dict(BULL, refs=[{"section": "final_trade_decision", "quote": "The stock is in a spectacular uptrend with massive upside ahead."}]); self.assertIsNone(self.t(b)[0])
        b2 = dict(BULL, refs=[{"section": "market_report", "quote": BULL["refs"][0]["quote"]}]); self.assertIsNone(self.t(b2)[0])   # right text, wrong section
    def test_report_rating_conflict_abstains(self): self.assertIsNone(self.t(BULL, "Sell")[0]); self.assertIsNone(self.t(BULL, "Underweight")[0])
    def test_false_assertion_rejected(self): self.assertIsNone(self.t(dict(BULL, assertions=[{"field": "bar.sma_50", "op": "<", "other": "bar.sma_200"}]))[0])
    def test_bullish_needs_supportive_assertion(self): self.assertIsNone(self.t(dict(BULL, assertions=[{"field": "bar.rsi_14", "op": "<", "value": 100}, {"field": "bar.sma_50", "op": ">", "value": 1}, {"field": "bar.sma_200", "op": ">", "value": 1}]))[0])
    def test_bearish_neutral_none_abstain_by_bridge(self):
        for s_ in ("bearish", "neutral", "none"): d, why = self.t({"stance": s_}); self.assertEqual(d["template"], "ABSTAIN")
    def test_mean_reversion_needs_oversold_true_and_trend(self):
        out = {"stance": "mean_reversion_setup", "refs": BULL["refs"], "assertions": [{"field": "bar.rsi_14", "op": "<", "value": 40}, {"field": "bar.close", "op": ">", "other": "bar.sma_200"}]}
        d, why = self.t(out); self.assertTrue(why)   # synthetic RSI is not < 40: false assertion rejected, not accepted
    def test_unknown_stance(self): self.assertIsNone(self.t({"stance": "moon"})[0])
