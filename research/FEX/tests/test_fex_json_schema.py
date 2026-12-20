from __future__ import annotations

import copy
import json
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "fex-0.1.schema.json").read_text(encoding="utf-8"))
CORPUS = json.loads((ROOT / "fex-0.1-validation-corpus.json").read_text(encoding="utf-8"))


class FEXJsonSchemaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Draft202012Validator.check_schema(SCHEMA)
        cls.validator = Draft202012Validator(SCHEMA)

    def test_all_accepted_corpus_documents_pass_structural_schema(self):
        accepted = [case for case in CORPUS["cases"] if case["expect"] == "accept"]
        self.assertGreaterEqual(len(accepted), 2)
        for case in accepted:
            with self.subTest(case=case["id"]):
                self.assertEqual(list(self.validator.iter_errors(case["document"])), [])

    def test_unknown_fields_fail_structural_schema(self):
        document = copy.deepcopy(next(c["document"] for c in CORPUS["cases"] if c["expect"] == "accept"))
        document["untrusted"] = True
        self.assertTrue(list(self.validator.iter_errors(document)))

    def test_float_input_values_fail_structural_schema(self):
        document = copy.deepcopy(next(c["document"] for c in CORPUS["cases"] if c["expect"] == "accept"))
        document["tasks"][0]["inputs"]["weight"] = 1.5
        self.assertTrue(list(self.validator.iter_errors(document)))

    def test_input_integer_outside_signed_64_bit_fails_schema(self):
        document = copy.deepcopy(next(c["document"] for c in CORPUS["cases"] if c["expect"] == "accept"))
        document["tasks"][0]["inputs"]["sequence"] = 2**63
        self.assertTrue(list(self.validator.iter_errors(document)))
        document["tasks"][0]["inputs"]["sequence"] = -(2**63) - 1
        self.assertTrue(list(self.validator.iter_errors(document)))

    def test_input_integer_signed_64_bit_boundaries_pass(self):
        document = copy.deepcopy(next(c["document"] for c in CORPUS["cases"] if c["expect"] == "accept"))
        document["tasks"][0]["inputs"]["sequence"] = 2**63 - 1
        self.assertEqual(list(self.validator.iter_errors(document)), [])
        document["tasks"][0]["inputs"]["sequence"] = -(2**63)
        self.assertEqual(list(self.validator.iter_errors(document)), [])

    def test_task_count_limit_is_enforced_by_schema(self):
        document = copy.deepcopy(next(c["document"] for c in CORPUS["cases"] if c["expect"] == "accept"))
        template = copy.deepcopy(document["tasks"][0])
        document["tasks"] = [dict(template, id=f"t{i}") for i in range(4097)]
        self.assertTrue(list(self.validator.iter_errors(document)))


if __name__ == "__main__":
    unittest.main()
