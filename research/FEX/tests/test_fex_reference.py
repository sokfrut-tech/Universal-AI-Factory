from __future__ import annotations

import copy
import json
import random
import unittest
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "reference"))
from fex_reference import FEXError, parse_document, validate
CORPUS = json.loads((ROOT / "fex-0.1-validation-corpus.json").read_text(encoding="utf-8"))


def _pointer_parent(root, pointer):
    parts = [p.replace("~1", "/").replace("~0", "~") for p in pointer.strip("/").split("/")]
    current = root
    for part in parts[:-1]:
        current = current[int(part)] if isinstance(current, list) else current[part]
    return current, parts[-1]


def _generate(spec):
    kind = spec["kind"]
    if kind == "nested_object":
        value = {"leaf": "x"}
        for _ in range(spec["depth"] - 1):
            value = {"n": value}
        return value
    if kind == "utf8_string":
        return {"value": "x" * spec["utf8_bytes"]}
    if kind == "array":
        return {"values": [None] * spec["count"]}
    if kind == "aggregate_strings":
        return {f"v{i}": "x" * spec["utf8_bytes_each"] for i in range(spec["count"])}
    if kind == "task_array":
        template = {
            "id": "t", "op": "a.b.v1", "depends_on": [], "inputs": {},
            "resources": {"cpu_millis": 1, "memory_bytes": 1048576, "timeout_ms": 1},
            "effects": {"class": "read_only", "idempotency_key": None},
            "retry": {"max_attempts": 1, "backoff_ms": 0},
            "cancel": {"mode": "cooperative", "grace_ms": 0},
            "evidence": {"required": False, "media_type": "x"},
        }
        return [dict(template, id=f"t{i}") for i in range(spec["count"])]
    raise AssertionError(f"unknown generator: {kind}")

def _materialize(case, base):
    doc = copy.deepcopy(base)
    for mutation in case.get("mutations", []):
        if mutation["op"] == "raw_input":
            return mutation["value"].encode("utf-8")
        parent, leaf = _pointer_parent(doc, mutation["path"])
        if mutation["op"] == "replace":
            value = mutation["value"]
            if isinstance(parent, list):
                parent[int(leaf)] = value
            else:
                parent[leaf] = value
        elif mutation["op"] == "add":
            if isinstance(parent, list):
                parent.insert(int(leaf), mutation["value"])
            else:
                parent[leaf] = mutation["value"]
        elif mutation["op"] == "generate":
            generator = mutation["generator"]
            value = _generate(generator)
            if isinstance(parent, list):
                parent[int(leaf)] = value
            else:
                parent[leaf] = value
        else:
            raise AssertionError(f"unknown mutation: {mutation['op']}")
    return json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


class FEXReferenceCorpusTests(unittest.TestCase):
    def setUp(self):
        valid = next(c for c in CORPUS["cases"] if c["expect"] == "accept")
        self.base = valid["document"]
        self.profiles = CORPUS["capability_profiles"]

    def test_all_corpus_cases(self):
        for case in CORPUS["cases"]:
            with self.subTest(case=case["id"]):
                raw = _materialize(case, case.get("document", self.base))
                if case["expect"] == "accept":
                    self.assertEqual(validate(raw, self.profiles), case.get("expected_order", ["hash", "validate", "finalize"]))
                else:
                    with self.assertRaises(FEXError) as caught:
                        validate(raw, self.profiles)
                    self.assertEqual(caught.exception.code, case["error"])

    def test_shared_parser_fixtures_match_expected_acceptance(self):
        fixtures = json.loads((ROOT / "rust-parser-conformance" / "parser-cases.json").read_text(encoding="utf-8"))
        from fex_reference import parse_document
        for case in fixtures["cases"]:
            with self.subTest(case=case["id"]):
                raw = bytes.fromhex(case["hex"]) if "hex" in case else case["raw"].encode("utf-8")
                if case["accept"]:
                    parse_document(raw)
                else:
                    with self.assertRaises(FEXError):
                        parse_document(raw)

    def test_duplicate_keys_are_rejected_before_document_validation(self):
        with self.assertRaises(FEXError) as caught:
            parse_document(b'{"x":1,"x":2}')
        self.assertEqual(caught.exception.code, "E_DUPLICATE_JSON_KEY")

    def test_json_parser_rejects_lone_surrogate_escapes(self):
        with self.assertRaises(FEXError) as caught:
            parse_document(b'{"x":"\\uD800"}')
        self.assertEqual(caught.exception.code, "E_UTF8")

    def test_json_parser_enforces_maximum_nesting_depth(self):
        from fex_reference import LIMITS
        depth = LIMITS["max_json_depth"] + 1
        raw = ('{"x":' + "[" * depth + "0" + "]" * depth + "}").encode()
        with self.assertRaises(FEXError) as caught:
            parse_document(raw)
        self.assertEqual(caught.exception.code, "E_JSON_DEPTH")

    def test_invalid_utf8_is_rejected(self):
        with self.assertRaises(FEXError) as caught:
            parse_document(b'{"x":"\xff"}')
        self.assertEqual(caught.exception.code, "E_UTF8")

    def test_document_size_limit(self):
        with self.assertRaises(FEXError) as caught:
            parse_document(b" " * (CORPUS["limits"]["max_document_bytes"] + 1))
        self.assertEqual(caught.exception.code, "E_DOCUMENT_LIMIT")


    def test_reference_limits_match_corpus(self):
        from fex_reference import LIMITS
        self.assertEqual(LIMITS, CORPUS["limits"])

    def test_generated_dags_preserve_dependency_order_and_are_deterministic(self):
        rng = random.Random(20261220)
        tasks = []
        for i in range(24):
            task_id = f"t{i:02d}"
            deps = [f"t{j:02d}" for j in range(i) if rng.random() < 0.18]
            tasks.append({
                "id": task_id, "op": "artifact.hash.v1", "depends_on": deps,
                "inputs": {"artifact_ref": f"artifact://{task_id}"},
                "resources": {"cpu_millis": 10, "memory_bytes": 1048576, "timeout_ms": 1000},
                "effects": {"class": "read_only", "idempotency_key": None},
                "retry": {"max_attempts": 1, "backoff_ms": 0},
                "cancel": {"mode": "cooperative", "grace_ms": 0},
                "evidence": {"required": False, "media_type": "application/octet-stream"},
            })
        doc = {"fex_version": "0.1", "plan_id": "generated-dag-001",
               "capability_profile": "factory-readonly-v1", "tasks": list(reversed(tasks))}
        raw = json.dumps(doc, separators=(",", ":"))
        order = validate(raw, self.profiles)
        self.assertEqual(order, validate(raw, self.profiles))
        positions = {task_id: index for index, task_id in enumerate(order)}
        for task in tasks:
            for dep in task["depends_on"]:
                self.assertLess(positions[dep], positions[task["id"]])

    def test_trusted_profile_versions_are_mandatory(self):
        profiles = copy.deepcopy(self.profiles)
        del profiles["factory-readonly-v1"]["profile_version"]
        with self.assertRaises(FEXError) as caught:
            validate(json.dumps(self.base), profiles)
        self.assertEqual(caught.exception.code, "E_SCHEMA_INVALID")

    def test_trusted_operation_implementation_version_is_mandatory(self):
        profiles = copy.deepcopy(self.profiles)
        del profiles["factory-readonly-v1"]["operations"]["artifact.hash.v1"]["implementation_version"]
        with self.assertRaises(FEXError) as caught:
            validate(json.dumps(self.base), profiles)
        self.assertEqual(caught.exception.code, "E_SCHEMA_INVALID")

    def test_profile_allowlist_must_match_descriptors(self):
        profiles = copy.deepcopy(self.profiles)
        profiles["factory-readonly-v1"]["allowed_ops"].append("extra.operation.v1")
        with self.assertRaises(FEXError) as caught:
            validate(json.dumps(self.base), profiles)
        self.assertEqual(caught.exception.code, "E_PROFILE_INVALID")

    def test_malformed_profile_types_are_rejected_without_typeerror(self):
        profiles = copy.deepcopy(self.profiles)
        profiles["factory-readonly-v1"]["allowed_ops"].append({"not": "hashable"})
        with self.assertRaises(FEXError) as caught:
            validate(json.dumps(self.base), profiles)
        self.assertEqual(caught.exception.code, "E_PROFILE_INVALID")

    def test_lone_surrogate_is_rejected_as_utf8_error(self):
        raw = b'{"fex_version":"0.1","plan_id":"p","capability_profile":"factory-readonly-v1","tasks":[{"id":"x","op":"artifact.hash.v1","depends_on":[],"inputs":{"artifact_ref":"\\ud800"},"resources":{"cpu_millis":1,"memory_bytes":1048576,"timeout_ms":1},"effects":{"class":"read_only","idempotency_key":null},"retry":{"max_attempts":1,"backoff_ms":0},"cancel":{"mode":"cooperative","grace_ms":0},"evidence":{"required":false,"media_type":"x"}}]}'
        with self.assertRaises(FEXError) as caught:
            validate(raw, self.profiles)
        self.assertEqual(caught.exception.code, "E_UTF8")

    def test_cancel_policy_requires_consistent_grace(self):
        bad = copy.deepcopy(self.base)
        bad["tasks"][0]["cancel"]["mode"] = "terminate_after_grace"
        bad["tasks"][0]["cancel"]["grace_ms"] = 0
        with self.assertRaises(FEXError) as caught:
            validate(json.dumps(bad), self.profiles)
        self.assertEqual(caught.exception.code, "E_CANCEL_POLICY")

    def test_non_idempotent_effect_rejects_caller_key(self):
        bad = copy.deepcopy(self.base)
        bad["tasks"][0]["effects"]["class"] = "non_idempotent"
        bad["tasks"][0]["effects"]["idempotency_key"] = "caller-key"
        with self.assertRaises(FEXError) as caught:
            validate(json.dumps(bad), self.profiles)
        self.assertEqual(caught.exception.code, "E_EFFECT_KEY_INVALID")

    def test_malformed_operation_descriptor_enums_are_rejected(self):
        profiles = copy.deepcopy(self.profiles)
        profiles["factory-readonly-v1"]["operations"]["artifact.hash.v1"]["idempotency_mode"] = []
        with self.assertRaises(FEXError) as caught:
            validate(json.dumps(self.base), profiles)
        self.assertEqual(caught.exception.code, "E_PROFILE_INVALID")

    def test_retry_attempts_above_capability_ceiling_are_rejected(self):
        bad = copy.deepcopy(self.base)
        bad["tasks"][0]["retry"]["max_attempts"] = 4
        with self.assertRaises(FEXError) as caught:
            validate(json.dumps(bad), self.profiles)
        self.assertEqual(caught.exception.code, "E_RETRY_POLICY")

    def test_nested_capability_input_schema_rejects_unknown_nested_fields(self):
        profiles = copy.deepcopy(self.profiles)
        desc = profiles["factory-readonly-v1"]["operations"]["artifact.hash.v1"]
        desc["input_schema"] = {
            "type": "object",
            "properties": {
                "artifact_ref": {"type": "string", "minLength": 1, "maxLength": 2048},
                "options": {
                    "type": "object",
                    "properties": {"algorithm": {"type": "string", "minLength": 1, "maxLength": 32}},
                    "required": ["algorithm"],
                    "additionalProperties": False,
                },
            },
            "required": ["artifact_ref", "options"],
            "additionalProperties": False,
        }
        bad = copy.deepcopy(self.base)
        bad["tasks"][0]["inputs"]["options"] = {"algorithm": "sha256", "shell": "forbidden"}
        with self.assertRaises(FEXError) as caught:
            validate(json.dumps(bad), profiles)
        self.assertEqual(caught.exception.code, "E_CAPABILITY_INPUT")

    def test_capability_schema_malformed_regex_free_subset_rejected(self):
        profiles = copy.deepcopy(self.profiles)
        profiles["factory-readonly-v1"]["operations"]["artifact.hash.v1"]["input_schema"] = {
            "type": "object", "properties": {}, "required": [], "additionalProperties": True
        }
        with self.assertRaises(FEXError) as caught:
            validate(json.dumps(self.base), profiles)
        self.assertEqual(caught.exception.code, "E_PROFILE_INVALID")

    def test_capability_input_string_byte_bounds(self):
        profiles = copy.deepcopy(self.profiles)
        profiles["factory-readonly-v1"]["operations"]["artifact.hash.v1"]["input_schema"]["properties"]["artifact_ref"]["maxLength"] = 8
        bad = copy.deepcopy(self.base)
        bad["tasks"][0]["inputs"]["artifact_ref"] = "artifact://too-long"
        with self.assertRaises(FEXError) as caught:
            validate(json.dumps(bad), profiles)
        self.assertEqual(caught.exception.code, "E_CAPABILITY_INPUT")

    def test_unhashable_schema_type_is_rejected_without_typeerror(self):
        profiles = copy.deepcopy(self.profiles)
        profiles["factory-readonly-v1"]["operations"]["artifact.hash.v1"]["input_schema"]["type"] = []
        with self.assertRaises(FEXError) as caught:
            validate(json.dumps(self.base), profiles)
        self.assertEqual(caught.exception.code, "E_PROFILE_INVALID")

    def test_nested_array_item_type_and_bounds_are_enforced(self):
        profiles = copy.deepcopy(self.profiles)
        desc = profiles["factory-readonly-v1"]["operations"]["artifact.hash.v1"]
        desc["input_schema"]["properties"]["options"] = {
            "type": "array", "minItems": 1, "maxItems": 2,
            "items": {"type": "integer", "minimum": 1, "maximum": 9},
        }
        desc["input_schema"]["required"].append("options")
        bad = copy.deepcopy(self.base)
        bad["tasks"][0]["inputs"]["options"] = [1, True]
        with self.assertRaises(FEXError) as caught:
            validate(json.dumps(bad), profiles)
        self.assertEqual(caught.exception.code, "E_CAPABILITY_INPUT")

    def test_retry_backoff_above_capability_ceiling_is_rejected(self):
        bad = copy.deepcopy(self.base)
        bad["tasks"][0]["retry"]["backoff_ms"] = 60001
        with self.assertRaises(FEXError) as caught:
            validate(json.dumps(bad), self.profiles)
        self.assertEqual(caught.exception.code, "E_RETRY_POLICY")

    def test_idempotent_capability_requires_keyed_mode(self):
        profiles = copy.deepcopy(self.profiles)
        desc = profiles["factory-readonly-v1"]["operations"]["artifact.hash.v1"]
        desc["effect_class"] = "idempotent"
        desc["idempotency_mode"] = "none"
        with self.assertRaises(FEXError) as caught:
            validate(json.dumps(self.base), profiles)
        self.assertEqual(caught.exception.code, "E_PROFILE_INVALID")

    def test_non_idempotent_capability_cannot_allow_multiple_attempts(self):
        profiles = copy.deepcopy(self.profiles)
        desc = profiles["factory-readonly-v1"]["operations"]["artifact.hash.v1"]
        desc["effect_class"] = "non_idempotent"
        desc["max_attempts"] = 2
        with self.assertRaises(FEXError) as caught:
            validate(json.dumps(self.base), profiles)
        self.assertEqual(caught.exception.code, "E_PROFILE_INVALID")

    def test_duplicate_keys_after_unicode_escape_are_rejected(self):
        raw = b'{"fex_version":"0.1","\\u0066ex_version":"0.1","plan_id":"p","capability_profile":"factory-readonly-v1","tasks":[]}'
        with self.assertRaises(FEXError) as caught:
            validate(raw, self.profiles)
        self.assertEqual(caught.exception.code, "E_DUPLICATE_JSON_KEY")

    def test_input_schema_property_count_is_bounded(self):
        profiles = copy.deepcopy(self.profiles)
        desc = profiles["factory-readonly-v1"]["operations"]["artifact.hash.v1"]
        props = {f"k{i}": {"type": "string"} for i in range(129)}
        desc["input_schema"] = {"type": "object", "properties": props, "required": [], "additionalProperties": False}
        with self.assertRaises(FEXError) as caught:
            validate(json.dumps(self.base), profiles)
        self.assertEqual(caught.exception.code, "E_PROFILE_INVALID")

    def test_profile_operation_count_is_bounded(self):
        profiles = copy.deepcopy(self.profiles)
        profile = profiles["factory-readonly-v1"]
        template = copy.deepcopy(profile["operations"]["artifact.hash.v1"])
        for i in range(1023):
            name = f"artifact.extra{i}.v1"
            profile["operations"][name] = copy.deepcopy(template)
            profile["allowed_ops"].append(name)
        profile["operations"]["artifact.extra1023.v1"] = copy.deepcopy(template)
        profile["allowed_ops"].append("artifact.extra1023.v1")
        with self.assertRaises(FEXError) as caught:
            validate(json.dumps(self.base), profiles)
        self.assertEqual(caught.exception.code, "E_PROFILE_INVALID")

    def test_topological_order_is_lexicographically_stable(self):
        order_case = next(c for c in CORPUS["cases"] if c["id"] == "valid-independent-ready-order")
        raw = json.dumps(order_case["document"], separators=(",", ":"))
        self.assertEqual(validate(raw, self.profiles), ["alpha", "middle", "zeta"])


if __name__ == "__main__":
    unittest.main()
