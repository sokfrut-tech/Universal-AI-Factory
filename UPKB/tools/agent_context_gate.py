"""Fail-closed boundary between UPKB context construction and agent adapters."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from build_context import build_context
from validate_context_trust import validate_context_packet


class AgentContextGateError(ValueError):
    """Raised when context cannot be proven to satisfy the trust contract."""


def validate_agent_context(packet: object) -> dict[str, Any]:
    """Validate a complete packet before it is supplied to any agent/provider."""
    errors = validate_context_packet(packet)
    if errors:
        raise AgentContextGateError(
            "agent context trust gate rejected packet: " + "; ".join(errors)
        )
    return packet


def build_trusted_agent_context(
    root: str | Path,
    project_id: str,
    source_commit: str,
    task_id: str | None = None,
) -> dict[str, Any]:
    """Build and validate context as one mandatory pre-dispatch operation."""
    packet = build_context(Path(root), project_id, source_commit, task_id)
    return validate_agent_context(packet)
