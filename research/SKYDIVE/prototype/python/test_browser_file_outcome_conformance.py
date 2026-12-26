"""Tests for the BrowserToolset file-effect receipt model.

No OpenAI SDK, browser, file transfer, network, or external provider is used.
"""
from __future__ import annotations

import json
import unittest
from pathlib import Path

from browser_file_outcome_conformance import (
    classify_business_action,
    classify_file_outcome,
    validate_file_outcome,
)


CORPUS_PATH = (
    Path(__file__).resolve().parents[2]
    / "BROWSERTOOLSET_FILE_EFFECT_CONFORMANCE_CORPUS_0.1.json"
)
CORPUS = json.loads(CORPUS_PATH.read_text(encoding="utf-8"))
CASES = {case["id"]: case for case in CORPUS["cases"]}


class BrowserFileOutcomeCorpusTests(unittest.TestCase):
    def test_corpus_inventory_and_source_pin(self):
        self.assertEqual(CORPUS["status"], "DESIGN_ONLY_NOT_EXECUTED")
        self.assertEqual(len(CASES), 15)
        self.assertEqual(len(CASES), len(CORPUS["cases"]))
        self.assertEqual(CORPUS["source"]["tag"], "v3.76.1")
        self.assertEqual(
            CORPUS["source"]["blob_sha"],
            "6b7688938b7c5d94196f21511296ca21889955ab",
        )
        self.assertEqual(
            {tuple(pair) for pair in CORPUS["valid_pairs"]},
            {
                ("completed", "completed"),
                ("refused", "none"),
                ("unknown", "unknown"),
                ("interrupted", "none"),
                ("interrupted", "unknown"),
            },
        )

    def assert_case(self, case_id: str):
        case = CASES[case_id]
        expected = case["expected"]
        if not expected["valid"]:
            with self.assertRaises(ValueError):
                validate_file_outcome(case["input"])
            return
        outcome = validate_file_outcome(case["input"])
        self.assertEqual(classify_file_outcome(outcome), expected["classification"])
        self.assertEqual(outcome.tool_ok, expected["tool_ok"])
        self.assertEqual(outcome.effect, expected["effect"])
        self.assertEqual(outcome.cleanup, expected["cleanup"])
        if "business_action" in expected:
            self.assertEqual(
                classify_business_action(independently_verified=False),
                expected["business_action"],
            )


def _scenario_test(case_id: str):
    def test(self):
        self.assert_case(case_id)
    return test


for _case_id in sorted(CASES):
    setattr(
        BrowserFileOutcomeCorpusTests,
        f"test_{_case_id.lower().replace('-', '_')}",
        _scenario_test(_case_id),
    )


if __name__ == "__main__":
    unittest.main(verbosity=2)
