"""Unit and adversarial containment tests for Phase 2 isolated patch executor."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from factory_runner.isolated_executor import (
    DEFAULT_PROFILES,
    SANDBOX_BOUNDARY_NOTE,
    VerificationProfile,
    _redact_and_bound,
    _sanitized_env,
    execute_patch_in_disposable_workspace,
)

BASE_SHA = "a" * 40
TARGET_REPO = "sokfrut-tech/Universal-AI-Factory"


def _dir_digest(root: Path) -> dict[str, str]:
    digests: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            digests[p.relative_to(root).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return digests


class IsolatedPatchExecutorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.snapshot = Path(self.temp.name) / "snapshot"
        (self.snapshot / "pkg").mkdir(parents=True)
        (self.snapshot / "tests").mkdir(parents=True)
        (self.snapshot / "pkg" / "__init__.py").write_text("", encoding="utf-8", newline="\n")
        (self.snapshot / "pkg" / "calc.py").write_text(
            "def add(a: int, b: int) -> int:\n    return a - b\n",
            encoding="utf-8",
            newline="\n",
        )
        (self.snapshot / "pkg" / "obsolete.py").write_text("OLD = 1\n", encoding="utf-8", newline="\n")
        (self.snapshot / "tests" / "test_calc.py").write_text(
            "import unittest\nfrom pkg.calc import add\n\nclass CalcTest(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n",
            encoding="utf-8",
            newline="\n",
        )
        self.valid_patch = (
            "diff --git a/pkg/calc.py b/pkg/calc.py\n"
            "index 1111111..2222222 100644\n"
            "--- a/pkg/calc.py\n"
            "+++ b/pkg/calc.py\n"
            "@@ -1,2 +1,2 @@\n"
            " def add(a: int, b: int) -> int:\n"
            "-    return a - b\n"
            "+    return a + b\n"
            "diff --git a/pkg/note.txt b/pkg/note.txt\n"
            "new file mode 100644\n"
            "--- /dev/null\n"
            "+++ b/pkg/note.txt\n"
            "@@ -0,0 +1 @@\n"
            "+fixed\n"
            "diff --git a/pkg/obsolete.py b/pkg/obsolete.py\n"
            "deleted file mode 100644\n"
            "--- a/pkg/obsolete.py\n"
            "+++ /dev/null\n"
            "@@ -1 +0,0 @@\n"
            "-OLD = 1\n"
        )

    def test_valid_patch_passes_in_disposable_workspace_without_mutating_snapshot(self) -> None:
        before_digest = _dir_digest(self.snapshot)
        evidence = execute_patch_in_disposable_workspace(
            task_id="TASK-001",
            correlation_id="CORR-001",
            target_repo=TARGET_REPO,
            base_sha=BASE_SHA,
            patch=self.valid_patch,
            base_snapshot_dir=self.snapshot,
        )
        after_digest = _dir_digest(self.snapshot)
        self.assertEqual(before_digest, after_digest)
        self.assertEqual(evidence.status, "tests_passed_in_sandbox")
        self.assertEqual(evidence.exit_code, 0)
        self.assertFalse(evidence.timed_out)
        self.assertTrue(evidence.sandbox_destroyed)
        self.assertEqual(evidence.changed_paths, ("pkg/calc.py", "pkg/note.txt", "pkg/obsolete.py"))
        self.assertEqual(evidence.sandbox_boundary_note, SANDBOX_BOUNDARY_NOTE)

    def test_apply_without_running_tests_reports_applied_in_sandbox(self) -> None:
        evidence = execute_patch_in_disposable_workspace(
            task_id="TASK-002",
            correlation_id="CORR-002",
            target_repo=TARGET_REPO,
            base_sha=BASE_SHA,
            patch=self.valid_patch,
            base_snapshot_dir=self.snapshot,
            run_tests=False,
        )
        self.assertEqual(evidence.status, "applied_in_sandbox")
        self.assertTrue(evidence.sandbox_destroyed)

    def test_failing_tests_in_sandbox_report_tests_failed_in_sandbox(self) -> None:
        bad_patch = (
            "diff --git a/pkg/calc.py b/pkg/calc.py\n"
            "index 1111111..2222222 100644\n"
            "--- a/pkg/calc.py\n"
            "+++ b/pkg/calc.py\n"
            "@@ -1,2 +1,2 @@\n"
            " def add(a: int, b: int) -> int:\n"
            "-    return a - b\n"
            "+    return a * b\n"
        )
        evidence = execute_patch_in_disposable_workspace(
            task_id="TASK-003",
            correlation_id="CORR-003",
            target_repo=TARGET_REPO,
            base_sha=BASE_SHA,
            patch=bad_patch,
            base_snapshot_dir=self.snapshot,
        )
        self.assertEqual(evidence.status, "tests_failed_in_sandbox")
        self.assertIsNotNone(evidence.exit_code)
        self.assertNotEqual(evidence.exit_code, 0)
        self.assertTrue(evidence.sandbox_destroyed)

    def test_timeout_kills_process_and_destroys_sandbox(self) -> None:
        custom_profiles = {
            **DEFAULT_PROFILES,
            "sleep-check": VerificationProfile(
                profile_id="sleep-check",
                command=(sys.executable, "-c", "import time; time.sleep(5)"),
                timeout_seconds=1,
                allow_network=False,
            ),
        }
        evidence = execute_patch_in_disposable_workspace(
            task_id="TASK-004",
            correlation_id="CORR-004",
            target_repo=TARGET_REPO,
            base_sha=BASE_SHA,
            patch=self.valid_patch,
            base_snapshot_dir=self.snapshot,
            profile_id="sleep-check",
            profiles=custom_profiles,
        )
        self.assertEqual(evidence.status, "tests_failed_in_sandbox")
        self.assertTrue(evidence.timed_out)
        self.assertIsNone(evidence.exit_code)
        self.assertTrue(evidence.sandbox_destroyed)

    def test_rejects_traversal_unallowlisted_repo_unknown_profile_and_hunk_mismatch(self) -> None:
        bad_hunk = self.valid_patch.replace("-    return a - b", "-    return a / b")
        for label, kwargs in (
            ("unknown-profile", {"profile_id": "curl-bash"}),
            ("unallowlisted-repo", {"target_repo": "evil/repo"}),
            (
                "traversal",
                {
                    "patch": (
                        "diff --git a/../escape.py b/../escape.py\n"
                        "new file mode 100644\n--- /dev/null\n+++ b/../escape.py\n"
                        "@@ -0,0 +1 @@\n+x\n"
                    )
                },
            ),
            ("hunk-mismatch", {"patch": bad_hunk}),
        ):
            evidence = execute_patch_in_disposable_workspace(
                task_id="TASK-005",
                correlation_id=f"CORR-{label}",
                target_repo=kwargs.get("target_repo", TARGET_REPO),
                base_sha=BASE_SHA,
                patch=kwargs.get("patch", self.valid_patch),
                base_snapshot_dir=self.snapshot,
                profile_id=kwargs.get("profile_id", "python-unittest-discover"),
            )
            self.assertEqual(evidence.status, "rejected", msg=label)
            self.assertTrue(evidence.sandbox_destroyed, msg=label)

    def test_rejects_case_folding_collision_between_patch_and_snapshot(self) -> None:
        colliding_patch = (
            "diff --git a/pkg/Calc.py b/pkg/Calc.py\n"
            "index 1111111..2222222 100644\n"
            "--- a/pkg/Calc.py\n"
            "+++ b/pkg/Calc.py\n"
            "@@ -1,2 +1,2 @@\n"
            " def add(a: int, b: int) -> int:\n"
            "-    return a - b\n"
            "+    return a + b\n"
        )
        evidence = execute_patch_in_disposable_workspace(
            task_id="TASK-006",
            correlation_id="CORR-006",
            target_repo=TARGET_REPO,
            base_sha=BASE_SHA,
            patch=colliding_patch,
            base_snapshot_dir=self.snapshot,
        )
        self.assertEqual(evidence.status, "rejected")
        self.assertIn("case-folding", evidence.rejection_reason or "")
        self.assertTrue(evidence.sandbox_destroyed)

    def test_rejects_symlink_in_base_snapshot(self) -> None:
        link_path = self.snapshot / "pkg" / "evil_link.py"
        try:
            link_path.symlink_to(self.snapshot / "pkg" / "calc.py")
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are unavailable on this platform")
        evidence = execute_patch_in_disposable_workspace(
            task_id="TASK-007",
            correlation_id="CORR-007",
            target_repo=TARGET_REPO,
            base_sha=BASE_SHA,
            patch=self.valid_patch,
            base_snapshot_dir=self.snapshot,
        )
        self.assertEqual(evidence.status, "rejected")
        self.assertIn("symlink", (evidence.rejection_reason or "").lower())
        self.assertTrue(evidence.sandbox_destroyed)

    def test_secret_env_vars_are_excluded_and_output_is_redacted_and_bounded(self) -> None:
        custom_profiles = {
            **DEFAULT_PROFILES,
            "env-leak-probe": VerificationProfile(
                profile_id="env-leak-probe",
                command=(
                    sys.executable,
                    "-c",
                    (
                        "import os; "
                        "print('ENV_PROBES_PRESENT=' + str(any(k in os.environ for k in ('OPENAI_API_KEY', 'GITHUB_TOKEN', 'FACTORY_SECRET')))); "
                        "print('Bearer supersecretbearer12345'); "
                        "print('ghp_1234567890abcdef123456'); "
                        "print('OPENAI_API_KEY=sk-live-secret-999999999'); "
                        "print('X' * 500)"
                    ),
                ),
                timeout_seconds=10,
                allow_network=False,
            ),
        }
        with mock.patch.dict(
            os.environ,
            {
                "OPENAI_API_KEY": "sk-test-env-secret-value-123",
                "GITHUB_TOKEN": "ghp_envtokenvalue1234567890",
                "FACTORY_SECRET": "topsecretvalue99",
            },
            clear=False,
        ):
            clean = _sanitized_env(Path(self.temp.name) / "h")
            self.assertNotIn("OPENAI_API_KEY", clean)
            self.assertNotIn("GITHUB_TOKEN", clean)
            self.assertNotIn("FACTORY_SECRET", clean)

            evidence = execute_patch_in_disposable_workspace(
                task_id="TASK-008",
                correlation_id="CORR-008",
                target_repo=TARGET_REPO,
                base_sha=BASE_SHA,
                patch=self.valid_patch,
                base_snapshot_dir=self.snapshot,
                profile_id="env-leak-probe",
                profiles=custom_profiles,
                max_output_chars=240,
            )

        self.assertEqual(evidence.status, "tests_passed_in_sandbox")
        self.assertIn("ENV_PROBES_PRESENT=False", evidence.stdout_excerpt)
        self.assertNotIn("supersecretbearer12345", evidence.stdout_excerpt)
        self.assertNotIn("ghp_1234567890abcdef123456", evidence.stdout_excerpt)
        self.assertNotIn("sk-live-secret-999999999", evidence.stdout_excerpt)
        self.assertLessEqual(len(evidence.stdout_excerpt), 240)
        self.assertTrue(evidence.stdout_excerpt.endswith("[TRUNCATED]"))

        redacted = _redact_and_bound("Authorization: Bearer abcdef123456789", max_chars=200)
        self.assertNotIn("abcdef123456789", redacted)


if __name__ == "__main__":
    unittest.main()
