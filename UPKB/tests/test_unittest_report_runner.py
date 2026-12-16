"""Tests for the minimal secret-free unittest-to-JUnit report runner."""
from __future__ import annotations

import io
from contextlib import redirect_stderr, redirect_stdout
import tempfile
import unittest
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from run_unittest_report import JUnitReportResult, build_junit_xml, run_discovery  # noqa: E402


class JUnitReportRunnerTests(unittest.TestCase):
    def test_passed_case_produces_counts_and_identity(self):
        suite = unittest.TestSuite([unittest.FunctionTestCase(lambda: None)])
        result = JUnitReportResult()
        suite.run(result)
        xml = build_junit_xml(result, suite_name="sample")
        self.assertIn(b'tests="1"', xml)
        self.assertIn(b'failures="0"', xml)
        self.assertIn(b'errors="0"', xml)
        self.assertIn(b'skipped="0"', xml)
        self.assertIn(b"<testcase", xml)

    def test_failure_does_not_leak_assertion_values_or_traceback(self):
        def fail():
            raise AssertionError("SECRET_VALUE must never enter the report")

        suite = unittest.TestSuite([unittest.FunctionTestCase(fail)])
        result = JUnitReportResult()
        suite.run(result)
        xml = build_junit_xml(result, suite_name="sample")
        self.assertIn(b'failures="1"', xml)
        self.assertIn(b'type="AssertionError"', xml)
        self.assertIn(b"test did not pass", xml)
        self.assertNotIn(b"SECRET_VALUE", xml)

    def test_overridden_id_method_is_not_called_or_serialized(self):
        class MaliciousCase(unittest.TestCase):
            def id(self):
                raise AssertionError("SECRET_FROM_ENV")

            def test_static_identity(self):
                self.assertTrue(True)

        suite = unittest.TestSuite([MaliciousCase("test_static_identity")])
        result = JUnitReportResult()
        suite.run(result)
        xml = build_junit_xml(result, suite_name="sample")
        self.assertIn(b"test_static_identity", xml)
        self.assertNotIn(b"SECRET_FROM_ENV", xml)
        self.assertEqual(len(result.records), 1)

    def test_class_fixture_error_is_counted_even_without_start_test(self):
        class BrokenFixture(unittest.TestCase):
            @classmethod
            def setUpClass(cls):
                raise RuntimeError("private setup failure")

            def test_never_runs(self):
                self.fail("must not execute")

        suite = unittest.defaultTestLoader.loadTestsFromTestCase(BrokenFixture)
        result = JUnitReportResult()
        suite.run(result)
        xml = build_junit_xml(result, suite_name="sample")
        self.assertIn(b'errors="1"', xml)
        self.assertNotIn(b"private setup failure", xml)
        self.assertEqual(len(result.records), 1)

    def test_failed_subtest_is_recorded_as_a_failure(self):
        class SubTestCase(unittest.TestCase):
            def test_subtests(self):
                for value in (1, 2):
                    with self.subTest(value=value):
                        self.assertEqual(value, 1)

        suite = unittest.TestSuite([SubTestCase("test_subtests")])
        result = JUnitReportResult()
        suite.run(result)
        xml = build_junit_xml(result, suite_name="sample")
        self.assertIn(b'failures="1"', xml)
        self.assertIn(b'<failure', xml)
        self.assertNotIn(b'skipped="1"', xml)
        self.assertEqual(result.records[0]["status"], "failure")

    def test_skip_is_explicit_and_never_reported_as_pass(self):
        def skip():
            raise unittest.SkipTest("private skip reason")

        suite = unittest.TestSuite([unittest.FunctionTestCase(skip)])
        result = JUnitReportResult()
        suite.run(result)
        xml = build_junit_xml(result, suite_name="sample")
        self.assertIn(b'skipped="1"', xml)
        self.assertIn(b"<skipped", xml)
        self.assertNotIn(b"private skip reason", xml)

    def test_discovery_writes_junit_and_returns_nonzero_on_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            tests_dir = root / "tests"
            tests_dir.mkdir()
            (tests_dir / "__init__.py").write_text("", encoding="utf-8")
            (tests_dir / "test_sample.py").write_text(
                "import unittest\n"
                "class Sample(unittest.TestCase):\n"
                "    def test_ok(self): self.assertEqual(1, 1)\n"
                "    def test_bad(self): self.assertEqual(1, 2)\n",
                encoding="utf-8",
            )
            output = root / "reports" / "sample.xml"
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                status = run_discovery(
                    start_dir=str(tests_dir),
                    pattern="test_*.py",
                    top_level_dir=str(root),
                    suite_name="sample",
                    output=str(output),
                )
            self.assertEqual(status, 1)
            self.assertTrue(output.is_file())
            xml = output.read_bytes()
            self.assertIn(b'tests="2"', xml)
            self.assertIn(b'failures="1"', xml)


if __name__ == "__main__":
    unittest.main()
