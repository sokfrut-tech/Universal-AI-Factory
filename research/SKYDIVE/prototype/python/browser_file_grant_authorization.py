"""Research-only model of task-bound, one-use file-grant authorization.

This is not production authorization code and does not import the OpenAI SDK.
The model encodes proposed host invariants for a future isolated adapter.
"""
from __future__ import annotations

from dataclasses import dataclass
from threading import Lock


@dataclass(frozen=True)
class Approval:
    owner_id: str
    grant_id: str
    direction: str
    file_sha256: str


@dataclass
class Grant:
    grant_id: str
    owner_id: str
    task_id: str
    direction: str
    file_sha256: str
    max_bytes: int
    expires_at: int
    revoked: bool = False
    consumed: bool = False


@dataclass(frozen=True)
class Request:
    owner_id: str
    task_id: str
    direction: str
    file_sha256: str
    size_bytes: int


class GrantStore:
    """In-memory reference model; the lock models atomic consume only."""

    def __init__(self, grant: Grant, approval: Approval | None):
        self._grant = grant
        self._approval = approval
        self._lock = Lock()

    def authorize_and_consume(self, request: Request, *, now: int) -> str:
        # Keep all checks and the one-use transition inside the same critical
        # section. A production implementation needs a durable atomic store.
        with self._lock:
            grant = self._grant
            approval = self._approval
            if request.owner_id != grant.owner_id:
                return "OWNER_MISMATCH"
            if request.task_id != grant.task_id:
                return "TASK_MISMATCH"
            if request.direction != grant.direction:
                return "DIRECTION_MISMATCH"
            if grant.revoked:
                return "GRANT_REVOKED"
            if now >= grant.expires_at:
                return "GRANT_EXPIRED"
            if grant.consumed:
                return "GRANT_ALREADY_CONSUMED"
            if request.file_sha256 != grant.file_sha256:
                return "FILE_IDENTITY_MISMATCH"
            if type(request.size_bytes) is not int or request.size_bytes < 0:
                return "INVALID_FILE_SIZE"
            if request.size_bytes > grant.max_bytes:
                return "FILE_SIZE_EXCEEDED"
            if approval is None:
                return "APPROVAL_REQUIRED"
            if approval.owner_id != grant.owner_id:
                return "APPROVAL_OWNER_MISMATCH"
            if approval.grant_id != grant.grant_id:
                return "APPROVAL_GRANT_MISMATCH"
            if approval.direction != grant.direction:
                return "APPROVAL_DIRECTION_MISMATCH"
            if approval.file_sha256 != grant.file_sha256:
                return "APPROVAL_FILE_MISMATCH"
            grant.consumed = True
            return "AUTHORIZED_AND_CONSUMED"

    @property
    def consumed(self) -> bool:
        with self._lock:
            return self._grant.consumed
