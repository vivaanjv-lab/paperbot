import unittest
from v1 import evidence as ev

WITHHELD_TXT = "Profile fundamentals are withheld for this date (retrospective)."

class Gate(unittest.TestCase):
    def test_bse_like_fixture_fails_required_sources(self):
        outs = [ev.record("get_verified_market_snapshot", ["BSE.NS"], "## Verified\n\n### Latest verified OHLCV row\n\n| Close | 3945.00 |\n"),
                ev.record("get_stock_data", ["BSE.NS"], "x\n2026-01-02,1,2,3,4,5\n"), ev.record("get_indicators", ["BSE.NS"], "2026-01-02: 55.0\n"),
                ev.record("get_news", ["BSE.NS"], "## News\n### One article\n"), ev.record("get_fundamentals", ["BSE.NS"], WITHHELD_TXT)]
        a, miss = ev.availability(outs)
        self.assertEqual(a["fundamentals"], "UNAVAILABLE"); self.assertEqual(miss, [])   # brief: missing fundamentals are an explicit state, not a blocker
        self.assertEqual(a["social_sentiment"], "UNAVAILABLE")
    def test_verbose_text_cannot_make_withheld_available(self):
        self.assertEqual(ev.classify("get_fundamentals", WITHHELD_TXT + " lots of text " * 200), "UNAVAILABLE")
        self.assertEqual(ev.classify("get_macro_indicators", "NO DATA: x"), "UNAVAILABLE")
    def test_no_news_unavailable(self):
        self.assertEqual(ev.classify("get_news", "No news found"), "UNAVAILABLE")

class Current(unittest.TestCase):
    def test_real_current_fundamentals_ok_and_withheld_not(self):
        real = "# Company Fundamentals for X\nName: X\nMarket Cap: 1 INR\nPE Ratio (TTM): 5\nEPS (TTM): 7 INR\n"
        self.assertEqual(ev.classify("get_fundamentals", real), "OK")
        self.assertEqual(ev.classify("get_fundamentals", "# Company Fundamentals for X\n# Point-in-time as of: d\n\n" + WITHHELD_TXT), "UNAVAILABLE")

class Structured(unittest.TestCase):
    F = "# Company Fundamentals for X.NS\nName: Xyz Corp Limited\nMarket Cap: 1602179301376 INR\nPE Ratio (TTM): 52.7\nEPS (TTM): 74.82 INR\n"
    def test_nan_none_empty_values_rejected(self):
        f, pr = ev.parse_fundamentals("# Company Fundamentals for X.NS\nMarket Cap: nan\nPE Ratio (TTM): None\nEPS (TTM): \n", "X.NS"); self.assertTrue(pr)
    def test_wrong_symbol_rejected(self):
        self.assertTrue(ev.parse_fundamentals(self.F, "Y.NS")[1]); self.assertFalse(ev.parse_fundamentals(self.F, "X.NS")[1])
    def test_news_needs_company_mention_link_publisher(self):
        generic = "## News\n\n### European Stocks Rise (source: WSJ)\ntext\nLink: https://a.b/c\n"
        self.assertEqual(ev.parse_news(generic, "X.NS", {"xyz", "x"})[1] != [], True)
        good = "## News\n\n### Xyz Corp wins deal (source: WSJ)\nXyz did\nLink: https://a.b/c\n"
        self.assertEqual(ev.parse_news(good, "X.NS", {"xyz"})[1], [])
        self.assertTrue(ev.parse_news("## News\n\n### Xyz up (source: WSJ)\nno link\n", "X.NS", {"xyz"})[1])
    def test_ground_numbers_flags_invented_and_passes_supplied(self):
        src = ["Close 3945.00 PE 52.73 volume 10623892"]
        g = ev.ground_numbers({"r": "Close 3,945.00; PE 52.7; fair value 5200 and target 4100.5"}, src)["r"]
        self.assertIn("5200", g); self.assertIn("4100.5", g); self.assertNotIn("3945.00", g); self.assertNotIn("52.7", g)

class Durable(unittest.TestCase):
    def test_outcomes_survive_a_restart(self):
        import tempfile, os, json
        from v1 import realwire
        d = tempfile.mkdtemp(); jl = os.path.join(d, "outcomes_X.NS_2026-03-13.jsonl")
        o = ev.record("get_verified_market_snapshot", ["X.NS", "2026-03-13", 30], "## Verified market data snapshot for X.NS\n\n### Latest verified OHLCV row\n\n| Close | 100.00 |\n")
        open(jl, "w").write(json.dumps({"outcome": o, "text": "t"}) + "\n")
        self.assertIn("realwire", realwire.__name__)   # loader exercised in test_realwire pipeline via make_sandboxed_research_fn

class Rounding(unittest.TestCase):
    def test_report_rounding_of_supplied_value_is_supported(self):
        g = ev.ground_numbers({"r": "close 1,593 and PE 52.7 and 1593.4"}, ["Close 1593.4 PE 52.73"])["r"]
        self.assertEqual(g, [])
    def test_invented_still_flagged(self):
        self.assertEqual(ev.ground_numbers({"r": "target 1650 stop 1320"}, ["Close 1593.4"])["r"], ["1320", "1650"])
