"""Research-only validator model for BrowserToolset file-effect receipts.

This is a host-side conformance model, not OpenAI SDK code and not a driver.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


_VALID_PAIRS = {
    ("completed", "completed"),
    ("refused", "none"),
    ("unknown", "unknown"),
    ("interrupted", "none"),
    ("interrupted", "unknown"),
}
_CLEANUP_STATES = {"not_started", "pending", "completed"}
_REQUIRED_FIELDS = {"version", "status", "effect", "cleanup"}


@dataclass(frozen=True)
class FileOutcome:
    version: int
    status: str
    effect: str
    cleanup: str

    @property
    def tool_ok(self) -> bool:
        """Mirror the pinned SDK output rule: status alone controls ok."""
        return self.status == "completed"


def validate_file_outcome(value: Any) -> FileOutcome:
    """Validate the exact v1 shape; bool is not accepted as integer version."""
    if type(value) is not dict:
        raise ValueError("file outcome must be an object")
    if any(type(key) is not str for key in value) or set(value) != _REQUIRED_FIELDS:
        raise ValueError("file outcome must contain exactly four fields")
    if type(value["version"]) is not int or value["version"] != 1:
        raise ValueError("unsupported file outcome version")
    if type(value["status"]) is not str or type(value["effect"]) is not str:
        raise ValueError("status and effect must be strings")
    if type(value["cleanup"]) is not str or value["cleanup"] not in _CLEANUP_STATES:
        raise ValueError("invalid cleanup state")
    if (value["status"], value["effect"]) not in _VALID_PAIRS:
        raise ValueError("invalid status/effect pair")
    return FileOutcome(
        version=value["version"],
        status=value["status"],
        effect=value["effect"],
        cleanup=value["cleanup"],
    )


def classify_file_outcome(outcome: FileOutcome) -> str:
    """Keep effect certainty separate from transfer status and cleanup."""
    if outcome.effect == "unknown":
        return "RECONCILE_REQUIRED"
    if outcome.status == "completed" and outcome.effect == "completed":
        return "TRANSFER_COMPLETED"
    if outcome.status == "refused" and outcome.effect == "none":
        return "REFUSED_NO_EFFECT"
    if outcome.status == "interrupted" and outcome.effect == "none":
        return "INTERRUPTED_NO_EFFECT"
    raise AssertionError("validated outcome has no classification")


def classify_business_action(*, independently_verified: bool) -> str:
    """A file receipt cannot certify a later, separate business operation."""
    return (
        "BUSINESS_ACTION_CONFIRMED"
        if independently_verified
        else "BUSINESS_ACTION_UNVERIFIED"
    )
