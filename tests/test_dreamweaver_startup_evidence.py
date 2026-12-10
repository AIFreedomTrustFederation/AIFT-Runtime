"""Require measured inference evidence before runtime startup acceptance."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime" / "bootstrap"))
from aetherion_bootstrap import service


class StartupEvidenceTests(unittest.TestCase):
    def evaluate(self, text="READY", usage=None, timings=None):
        payload = {"choices": [{"message": {"content": text}}], "usage": usage, "timings": timings}
        with patch.object(service, "http_json", return_value=(200, payload)):
            return service.self_test(18080, "test")

    def test_positive_measured_tokens(self):
        result = self.evaluate(usage={"completion_tokens": 3})
        self.assertTrue(result["passed"])
        self.assertEqual(result["completion_tokens"], 3)

    def test_missing_or_invalid_counts_fail_closed(self):
        for usage in (None, {}, [], {"completion_tokens": 0}, {"completion_tokens": -1},
                      {"completion_tokens": True}, {"completion_tokens": 1.5}, {"completion_tokens": "3"}):
            with self.subTest(usage=usage):
                self.assertFalse(self.evaluate(usage=usage)["passed"])

    def test_missing_or_non_string_output_fails_closed(self):
        for text in ("", " ", None, 42, {"message": "ready"}):
            with self.subTest(text=text):
                self.assertFalse(self.evaluate(text=text, usage={"completion_tokens": 3})["passed"])

    def test_malformed_optional_timings_do_not_crash(self):
        self.assertTrue(self.evaluate(usage={"completion_tokens": 3}, timings=7)["passed"])
