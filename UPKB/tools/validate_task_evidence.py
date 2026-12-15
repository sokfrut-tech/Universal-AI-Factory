"""Pure validation helpers for Factory task-verification evidence v1.

This module validates a supplied record only. It performs no network access,
artifact downloads, command execution, ledger writes, or provider calls.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
from urllib.parse import unquote, urlsplit

from jsonschema import Draft202012Validator, FormatChecker

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = ROOT / "SCHEMA" / "task_verification_evidence.schema.json"


def validate_task_evidence(
    record: object,
    *,
    expected_task_id: str,
    expected_project_id: str,
    expected_repository: str,
    expected_base_commit: str,
    expected_tested_commit: str,
    expected_profile_id: str,
    required_check_ids: set[str],
    allowed_evidence_hosts: set[str],
) -> list[str]:
    """Return validation errors; an empty list means the record passed.

    Expected identity, revision and policy values must come from trusted
    coordinator state, never from the record being validated.
    """
    try:
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        validator = Draft202012Validator(schema, format_checker=FormatChecker())
    except Exception as exc:
        return [f"verification schema unavailable or invalid: {exc}"]

    errors = [
        f"schema:{'.'.join(str(part) for part in error.absolute_path) or '<root>'}: {error.message}"
        for error in sorted(
            validator.iter_errors(record),
            key=lambda item: tuple(str(part) for part in item.absolute_path),
        )
    ]
    if errors:
        return errors
    if not isinstance(record, dict):
        return ["record must be an object"]

    expected_values = {
        "task_id": expected_task_id,
        "project_id": expected_project_id,
        "repository": expected_repository,
        "base_commit": expected_base_commit,
        "tested_commit": expected_tested_commit,
        "profile_id": expected_profile_id,
    }
    for field, expected in expected_values.items():
        if record.get(field) != expected:
            errors.append(f"{field} does not match trusted task context")

    checks = record["checks"]
    seen: set[str] = set()
    allowed_hosts = {item.lower() for item in allowed_evidence_hosts}
    for index, check in enumerate(checks):
        check_id = check["check_id"]
        if check_id in seen:
            errors.append(f"checks[{index}]: duplicate check_id {check_id!r}")
        seen.add(check_id)

        try:
            uri = urlsplit(check["evidence"]["uri"])
            host = (uri.hostname or "").lower()
            port = uri.port
        except ValueError:
            errors.append(f"checks[{index}]: malformed evidence URI")
            continue
        if (
            uri.scheme != "https"
            or not host
            or host not in allowed_hosts
            or port not in (None, 443)
            or uri.username is not None
            or uri.password is not None
        ):
            errors.append(f"checks[{index}]: evidence URI host or scheme is not trusted")
            continue

        # Evidence links are identifiers, not signed download URLs. Reject
        # query strings and fragments so credentials cannot be smuggled into
        # the append-only verification record and hashes remain canonical.
        raw_uri = check["evidence"]["uri"]
        if "?" in raw_uri.split("#", 1)[0] or uri.query:
            errors.append(f"checks[{index}]: evidence URI query is not allowed")
            continue
        if "#" in raw_uri or uri.fragment:
            errors.append(f"checks[{index}]: evidence URI fragment is not allowed")
            continue

        # Decode repeatedly for validation so nested percent-encoding cannot
        # conceal separators or dot segments. The decoded value is never used
        # as a fetch destination. Residual percent escapes fail closed.
        decoded_path = uri.path
        for _ in range(4):
            next_path = unquote(decoded_path)
            if next_path == decoded_path:
                break
            decoded_path = next_path
        if (
            "%" in decoded_path
            or "\\" in decoded_path
            or any(part in (".", "..") for part in decoded_path.split("/"))
        ):
            errors.append(f"checks[{index}]: evidence URI path contains encoded separators or traversal")
            continue

        if host == "github.com":
            expected_path = "/" + expected_repository
            if not decoded_path.startswith(expected_path + "/"):
                errors.append(f"checks[{index}]: GitHub evidence path does not match expected repository")

    missing = required_check_ids - seen
    unexpected = seen - required_check_ids
    if missing:
        errors.append(f"missing required checks: {', '.join(sorted(missing))}")
    if unexpected:
        errors.append(f"unexpected checks: {', '.join(sorted(unexpected))}")

    return errors
