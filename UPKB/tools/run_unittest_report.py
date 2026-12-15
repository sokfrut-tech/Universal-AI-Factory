"""Run unittest discovery and emit a minimal, secret-free JUnit XML report.

The report records test identities and aggregate outcomes only. Tracebacks,
captured stdout/stderr, environment variables, and assertion values are never
written to the artifact.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
import time
import unittest
import xml.etree.ElementTree as ET
from typing import Any


class JUnitReportResult(unittest.TestResult):
    """Minimal result recorder that deliberately excludes test output/details."""

    def __init__(self) -> None:
        super().__init__()
        self.records: list[dict[str, Any]] = []
        self._active: dict[int, dict[str, Any]] = {}
        self._started: dict[int, float] = {}

    @staticmethod
    def _identity(test: unittest.case.TestCase) -> tuple[str, str]:
        # Never call overridable TestCase.id()/str(), which could read runtime secrets.
        test_type = type(test)
        module_name = getattr(test_type, "__module__", "unknown")
        class_qualname = getattr(test_type, "__qualname__", "unknown")
        if not isinstance(module_name, str) or not module_name:
            module_name = "unknown"
        if not isinstance(class_qualname, str) or not class_qualname:
            class_qualname = "unknown"
        method_name = getattr(test, "_testMethodName", None)
        if not isinstance(method_name, str) or not method_name:
            function = getattr(test, "_testFunc", None)
            method_name = getattr(function, "__name__", "function_case")
        if not isinstance(method_name, str) or not method_name:
            method_name = "unknown"
        # Test identifiers are metadata only; bound their lengths before XML output.
        return (
            f"{module_name[:160]}.{class_qualname[:160]}",
            method_name[:160],
        )

    def startTest(self, test: unittest.case.TestCase) -> None:
        super().startTest(test)
        classname, name = self._identity(test)
        record = {
            "classname": classname,
            "name": name,
            "status": "passed",
            "duration": 0.0,
            "kind": None,
        }
        key = id(test)
        self.records.append(record)
        self._active[key] = record
        self._started[key] = time.monotonic()

    def stopTest(self, test: unittest.case.TestCase) -> None:
        key = id(test)
        started = self._started.pop(key, None)
        record = self._active.pop(key, None)
        if record is not None and started is not None:
            record["duration"] = max(0.0, time.monotonic() - started)
        super().stopTest(test)

    def _set_status(
        self,
        test: unittest.case.TestCase,
        status: str,
        kind: str | None = None,
    ) -> None:
        record = self._active.get(id(test))
        if record is None:
            # Module/class fixture failures may be reported through unittest's
            # _ErrorHolder without a preceding startTest callback.
            classname, name = self._identity(test)
            record = {
                "classname": classname,
                "name": name,
                "status": status,
                "duration": 0.0,
                "kind": kind,
            }
            self.records.append(record)
            self._active[id(test)] = record
        else:
            record["status"] = status
            record["kind"] = kind

    def addSuccess(self, test: unittest.case.TestCase) -> None:
        self._set_status(test, "passed")
        super().addSuccess(test)

    def addFailure(self, test: unittest.case.TestCase, err: tuple[Any, Any, Any]) -> None:
        self._set_status(test, "failure", getattr(err[0], "__name__", "AssertionFailure"))
        super().addFailure(test, err)

    def addError(self, test: unittest.case.TestCase, err: tuple[Any, Any, Any]) -> None:
        self._set_status(test, "error", getattr(err[0], "__name__", "TestError"))
        super().addError(test, err)

    def addSkip(self, test: unittest.case.TestCase, reason: str) -> None:
        self._set_status(test, "skipped", "SkipTest")
        super().addSkip(test, reason)

    def addExpectedFailure(
        self,
        test: unittest.case.TestCase,
        err: tuple[Any, Any, Any],
    ) -> None:
        # The independent verifier treats skipped/expected-failure tests as non-pass.
        self._set_status(test, "skipped", "ExpectedFailure")
        super().addExpectedFailure(test, err)

    def addUnexpectedSuccess(self, test: unittest.case.TestCase) -> None:
        self._set_status(test, "failure", "UnexpectedSuccess")
        super().addUnexpectedSuccess(test)

    def addSubTest(
        self,
        test: unittest.case.TestCase,
        subtest: unittest.case.TestCase,
        err: tuple[Any, Any, Any] | None,
    ) -> None:
        if err is not None:
            status = "failure" if issubclass(err[0], test.failureException) else "error"
            self._set_status(test, status, getattr(err[0], "__name__", "SubTestFailure"))
        super().addSubTest(test, subtest, err)


def build_junit_xml(
    result: JUnitReportResult,
    *,
    suite_name: str,
) -> bytes:
    """Serialize a single JUnit suite. No exception messages or test output leak."""
    if not isinstance(suite_name, str) or not suite_name.strip():
        raise ValueError("suite_name must be non-empty")

    failures = sum(item["status"] == "failure" for item in result.records)
    errors = sum(item["status"] == "error" for item in result.records)
    skipped = sum(item["status"] == "skipped" for item in result.records)
    total = len(result.records)
    duration = sum(float(item["duration"]) for item in result.records)

    root = ET.Element(
        "testsuites",
        {
            "tests": str(total),
            "failures": str(failures),
            "errors": str(errors),
            "skipped": str(skipped),
            "time": f"{duration:.6f}",
        },
    )
    suite = ET.SubElement(
        root,
        "testsuite",
        {
            "name": suite_name,
            "tests": str(total),
            "failures": str(failures),
            "errors": str(errors),
            "skipped": str(skipped),
            "time": f"{duration:.6f}",
        },
    )
    for item in result.records:
        case = ET.SubElement(
            suite,
            "testcase",
            {
                "classname": str(item["classname"]),
                "name": str(item["name"]),
                "time": f"{float(item['duration']):.6f}",
            },
        )
        status = item["status"]
        if status in {"failure", "error"}:
            # Do not place tracebacks, assertion values, paths or stdout into artifacts.
            ET.SubElement(
                case,
                status,
                {
                    "type": str(item.get("kind") or "TestFailure"),
                    "message": "test did not pass",
                },
            )
        elif status == "skipped":
            ET.SubElement(
                case,
                "skipped",
                {"message": "test was skipped or expected to fail"},
            )

    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def run_discovery(
    *,
    start_dir: str,
    pattern: str,
    top_level_dir: str | None,
    suite_name: str,
    output: str,
) -> int:
    start = Path(start_dir).resolve()
    if not start.is_dir():
        raise ValueError("test start directory does not exist")
    top = Path(top_level_dir).resolve() if top_level_dir else None
    repository_root = Path.cwd().resolve()
    if str(repository_root) not in sys.path:
        sys.path.insert(0, str(repository_root))
    # A fresh loader avoids reusing top_level_dir state from an outer discovery run.
    loader = unittest.TestLoader()
    suite = loader.discover(
        start_dir=str(start),
        pattern=pattern,
        top_level_dir=str(top) if top else None,
    )
    result = JUnitReportResult()
    started = time.monotonic()
    suite.run(result)
    report = build_junit_xml(result, suite_name=suite_name)

    target = Path(output).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".tmp")
    temporary.write_bytes(report)
    os.replace(temporary, target)

    duration = time.monotonic() - started
    failures = sum(item["status"] == "failure" for item in result.records)
    errors = sum(item["status"] == "error" for item in result.records)
    skipped = sum(item["status"] == "skipped" for item in result.records)
    print(
        f"{suite_name}: tests={len(result.records)} failures={failures} "
        f"errors={errors} skipped={skipped} duration={duration:.3f}s"
    )
    for item in result.records:
        if item["status"] in {"failure", "error", "skipped"}:
            # Safe diagnostics: testcase identity and exception class only.
            print(
                f"NON_PASS {suite_name} "
                f"{item['classname']}.{item['name']} "
                f"status={item['status']} kind={item.get('kind') or 'none'}",
                file=sys.stderr,
            )
    print(f"Secret-free JUnit report written: {target}")
    return 0 if result.records and not (failures or errors or skipped) else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start-dir", required=True)
    parser.add_argument("--pattern", default="test*.py")
    parser.add_argument("--top-level-dir")
    parser.add_argument("--suite-name", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    try:
        return run_discovery(
            start_dir=args.start_dir,
            pattern=args.pattern,
            top_level_dir=args.top_level_dir,
            suite_name=args.suite_name,
            output=args.output,
        )
    except (OSError, ValueError, ImportError) as exc:
        # Avoid echoing raw exception details into an artifact or CI log.
        print(f"unittest report runner failed: {type(exc).__name__}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
