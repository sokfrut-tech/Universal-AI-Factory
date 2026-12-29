"""Corpus-driven tests for the synthetic host file-grant model.

No SDK, browser, file I/O, network, or external provider is used.
"""
from __future__ import annotations

import json
import threading
import unittest
from pathlib import Path

from browser_file_grant_authorization import Approval, Grant, GrantStore, Request


CORPUS_PATH = (
    Path(__file__).resolve().parents[2]
    / "BROWSERTOOLSET_FILE_GRANT_AUTHORIZATION_CORPUS_0.1.json"
)
CORPUS = json.loads(CORPUS_PATH.read_text(encoding="utf-8"))
CASES = {case["id"]: case for case in CORPUS["cases"]}


def build_case(case):
    grant_values = {
        "grant_id": "grant-001",
        "owner_id": "owner-001",
        "task_id": "task-001",
        "direction": "upload",
        "file_sha256": "sha256:abc",
        "max_bytes": 4096,
        "expires_at": 200,
        "revoked": False,
        "consumed": False,
    }
    grant_values.update(case.get("grant", {}))
    request_values = {
        "owner_id": "owner-001",
        "task_id": "task-001",
        "direction": "upload",
        "file_sha256": "sha256:abc",
        "size_bytes": 1024,
    }
    request_values.update(case.get("request", {}))
    approval_values = {
        "owner_id": "owner-001",
        "grant_id": "grant-001",
        "direction": "upload",
        "file_sha256": "sha256:abc",
    }
    if "approval" in case:
        override = case["approval"]
        if override is None:
            approval_values = None
        else:
            approval_values.update(override)
    approval = Approval(**approval_values) if approval_values is not None else None
    return (
        Grant(**grant_values),
        Request(**request_values),
        approval,
        case.get("now", 199),
    )


class BrowserToolsetHostGrantCorpusTests(unittest.TestCase):
    def test_corpus_inventory_and_source_pin(self):
        self.assertEqual(CORPUS["status"], "MODEL_TESTED_NOT_SDK_OR_PRODUCTION_VERIFIED")
        self.assertEqual(len(CASES), 17)
        self.assertEqual(len(CASES), len(CORPUS["cases"]))
        self.assertEqual(CORPUS["source"]["sdk_tag"], "v3.76.1")
        self.assertEqual(
            CORPUS["source"]["sdk_blob_sha"],
            "6b7688938b7c5d94196f21511296ca21889955ab",
        )

    def assert_case(self, case_id):
        case = CASES[case_id]
        grant, request, approval, now = build_case(case)
        store = GrantStore(grant, approval)
        result = store.authorize_and_consume(request, now=now)
        self.assertEqual(result, case["expected"], case_id)
        self.assertEqual(store.consumed, case["consumed_after"], case_id)
        if "follow_up_attempt_expected" in case:
            second = store.authorize_and_consume(request, now=now)
            self.assertEqual(second, case["follow_up_attempt_expected"])

    def test_concurrent_requests_consume_once(self):
        grant = Grant("grant-race", "owner", "task", "upload", "sha256:race", 4096, 200)
        approval = Approval("owner", "grant-race", "upload", "sha256:race")
        request = Request("owner", "task", "upload", "sha256:race", 1024)
        store = GrantStore(grant, approval)
        barrier = threading.Barrier(3)
        results = []

        def attempt():
            barrier.wait()
            results.append(store.authorize_and_consume(request, now=199))

        workers = [threading.Thread(target=attempt) for _ in range(2)]
        for worker in workers:
            worker.start()
        barrier.wait()
        for worker in workers:
            worker.join()
        self.assertCountEqual(
            results,
            ["AUTHORIZED_AND_CONSUMED", "GRANT_ALREADY_CONSUMED"],
        )

    def test_rejected_request_does_not_consume_grant(self):
        case = CASES["GRANT-008"]
        grant, request, approval, now = build_case(case)
        store = GrantStore(grant, approval)
        self.assertEqual(
            store.authorize_and_consume(request, now=now),
            "FILE_IDENTITY_MISMATCH",
        )
        self.assertFalse(store.consumed)
        # A denied pre-dispatch request does not burn the grant. A subsequent
        # valid request may consume it exactly once.
        valid_request = Request(
            "owner-001", "task-001", "upload", "sha256:abc", 1024
        )
        self.assertEqual(
            store.authorize_and_consume(valid_request, now=now),
            "AUTHORIZED_AND_CONSUMED",
        )
        self.assertTrue(store.consumed)
        self.assertEqual(
            store.authorize_and_consume(valid_request, now=now),
            "GRANT_ALREADY_CONSUMED",
        )


def _scenario_test(case_id):
    def test(self):
        self.assert_case(case_id)
    return test


for _case_id in sorted(CASES):
    setattr(
        BrowserToolsetHostGrantCorpusTests,
        f"test_{_case_id.lower().replace('-', '_')}",
        _scenario_test(_case_id),
    )


if __name__ == "__main__":
    unittest.main(verbosity=2)
