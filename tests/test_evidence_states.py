"""Authoritative evidence states: a source that was not OK can never be AVAILABLE, whatever the model wrote."""
import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from v1.realwire import authoritative_evidence_states as A
LONG = "x" * 5000
ST = {"fundamentals_report": LONG, "news_report": LONG, "sentiment_report": LONG}
class T(unittest.TestCase):
    def test_unavailable_sources_cannot_be_available(self):
        r = A(ST, {"market": "OK", "news": "UNAVAILABLE", "fundamentals": "UNAVAILABLE", "social_sentiment": "UNAVAILABLE"})
        self.assertEqual(r, {"fundamentals_report": "UNAVAILABLE", "news_report": "UNAVAILABLE", "sentiment_report": "UNAVAILABLE"})
    def test_ok_sources_keep_text_state(self):
        r = A(ST, {"news": "OK", "fundamentals": "OK", "social_sentiment": "OK"}); self.assertTrue(all(v == "AVAILABLE" for v in r.values()))
    def test_missing_outcome_is_not_available(self):
        r = A(ST, {"news": "OK", "fundamentals": "OK"}); self.assertEqual(r["sentiment_report"], "UNVERIFIED_NO_SOURCE_OUTCOME")
    def test_error_status_propagates(self):
        r = A(ST, {"news": "ERROR", "fundamentals": "OK", "social_sentiment": "OK"}); self.assertEqual(r["news_report"], "ERROR")
    def test_legacy_all_five_records_corrected(self):
        import json
        d = json.load(open(os.path.join(os.path.dirname(__file__), "..", "replay_inputs", "replay_data.json")))
        for s, rec in d["records"].items():
            rr = json.load(open(os.path.join(os.path.dirname(__file__), "..", rec["report_path"])))
            r = A(rr["final_state"], rr["source_availability"]); self.assertNotIn("AVAILABLE", r.values(), s)
if __name__ == "__main__": unittest.main()
