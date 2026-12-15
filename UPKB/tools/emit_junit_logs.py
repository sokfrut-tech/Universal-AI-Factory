"""Emit bounded, integrity-checked JUnit payloads into GitHub job logs.

The format is designed for read-only independent retrieval through the GitHub
Actions job-logs API. It is not a signature: the PR under test can still alter
its report generator, so consumers must preserve the explicit semantic trust
limitation.
"""
from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
from pathlib import Path
import re
import sys

ALLOWED_REPORTS = {
    "factory-core-tests.xml",
    "event-intelligence-e0.xml",
    "upkb-contract-tests.xml",
    "worker-contract-tests.xml",
}
MAX_REPORT_BYTES = 1024 * 1024
MAX_COMPRESSED_BYTES = 512 * 1024
CHUNK_CHARS = 5000
MARKER = "UAI_JUNIT_LOG_V1"


class JUnitLogEmissionError(ValueError):
    """Raised when a report is unsafe or too large to emit into job logs."""


def build_log_markers(report_name: str, payload: bytes) -> list[str]:
    """Build bounded, deterministic markers for one exact expected report file."""
    if report_name not in ALLOWED_REPORTS:
        raise JUnitLogEmissionError("report filename is not in the reviewed allowlist")
    if not isinstance(payload, bytes) or not payload or len(payload) > MAX_REPORT_BYTES:
        raise JUnitLogEmissionError("JUnit report is empty or exceeds the size limit")
    if re.search(br"<!\s*(?:DOCTYPE|ENTITY)\b", payload, flags=re.IGNORECASE):
        raise JUnitLogEmissionError("JUnit report contains a DTD or entity declaration")

    digest = hashlib.sha256(payload).hexdigest()
    compressed = gzip.compress(payload, compresslevel=9, mtime=0)
    if len(compressed) > MAX_COMPRESSED_BYTES:
        raise JUnitLogEmissionError("compressed JUnit report exceeds the log transport limit")
    encoded = base64.b64encode(compressed).decode("ascii")
    chunks = [encoded[i:i + CHUNK_CHARS] for i in range(0, len(encoded), CHUNK_CHARS)]
    total = len(chunks)
    if total < 1 or total > 128:
        raise JUnitLogEmissionError("JUnit report requires too many log chunks")

    return [
        f"{MARKER}|{report_name}|{digest}|{len(payload)}|{index}/{total}|{chunk}"
        for index, chunk in enumerate(chunks, start=1)
    ]


def emit_reports(paths: list[str]) -> int:
    if not paths:
        raise JUnitLogEmissionError("at least one --report is required")
    seen: set[str] = set()
    reports: list[tuple[str, bytes]] = []
    for value in paths:
        path = Path(value)
        name = path.name
        if name in seen:
            raise JUnitLogEmissionError("duplicate JUnit report filename")
        seen.add(name)
        try:
            payload = path.read_bytes()
        except OSError:
            raise JUnitLogEmissionError("JUnit report file cannot be read") from None
        reports.append((name, payload))

    all_markers: list[str] = []
    for name, payload in reports:
        all_markers.extend(build_log_markers(name, payload))
    # Emit only after every input has been validated so a partial marker set is
    # never mistaken for a complete report collection.
    for marker in all_markers:
        sys.stdout.write(marker + "\n")
    sys.stdout.flush()
    print(
        f"{MARKER}_SUMMARY: reports={len(reports)} "
        f"chunks={len(all_markers)} status=EMITTED",
        file=sys.stderr,
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", action="append", required=True)
    args = parser.parse_args(argv)
    try:
        return emit_reports(args.report)
    except (OSError, JUnitLogEmissionError) as exc:
        print(f"JUnit log emission failed: {type(exc).__name__}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
