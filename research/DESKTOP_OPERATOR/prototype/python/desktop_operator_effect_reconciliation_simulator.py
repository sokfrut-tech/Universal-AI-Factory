"""Research-only model of remote asynchronous side-effect reconciliation.

This simulator separates local worker resource release from the idempotency /
effect guard retained while a remote provider operation is unresolved.
It does not call a real provider or certify provider semantics.
"""
from __future__ import annotations

import copy
import threading
from dataclasses import dataclass, field
from typing import Literal


class EffectError(RuntimeError):
    """Base error for remote effect reconciliation."""


class ProviderConflict(EffectError):
    """Provider idempotency key or operation identity conflicts."""


class ProviderUnavailable(EffectError):
    """Provider cannot currently provide an authoritative answer."""


class ProviderCrash(EffectError):
    """Injected loss of provider acknowledgement after accepting a request."""


class StaleProviderReceipt(EffectError):
    """A provider receipt is older than or conflicts with the accepted revision."""


class UnsafeRetry(EffectError):
    """Retry is unsafe while a remote effect may still occur or has occurred."""


class InvalidProviderReceipt(EffectError):
    """Receipt does not satisfy the provider adapter contract."""


@dataclass(frozen=True)
class EffectIntent:
    provider_id: str
    account_scope: str
    task_id: str
    attempt_id: str
    fencing_token: int
    effect_id: str
    idempotency_key: str
    request_digest: str

    def __post_init__(self) -> None:
        for name in (
            "provider_id", "account_scope", "task_id", "attempt_id",
            "effect_id", "idempotency_key", "request_digest",
        ):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")
        if (
            isinstance(self.fencing_token, bool)
            or not isinstance(self.fencing_token, int)
            or self.fencing_token <= 0
        ):
            raise ValueError("fencing_token must be a positive integer")

    @property
    def binding_key(self) -> tuple[str, str, str, str, int, str, str, str]:
        return (
            self.provider_id, self.account_scope, self.task_id, self.attempt_id,
            self.fencing_token, self.effect_id, self.idempotency_key,
            self.request_digest,
        )


@dataclass(frozen=True)
class ProviderReceipt:
    provider_id: str
    account_scope: str
    effect_id: str
    idempotency_key: str
    request_digest: str
    operation_id: str | None
    revision: int
    status: Literal[
        "not_submitted", "accepted", "pending", "cancel_requested",
        "succeeded", "failed_terminal", "cancelled_verified",
    ]
    effect_occurred: bool
    retry_safe: bool
    authoritative: bool


@dataclass
class ProviderOperation:
    intent: EffectIntent
    operation_id: str
    accepted_tick: int
    visible_tick: int
    revision: int = 1
    status: Literal[
        "accepted", "pending", "cancel_requested",
        "succeeded", "failed_terminal", "cancelled_verified",
    ] = "accepted"
    effect_occurred: bool = False
    retry_safe: bool = False


class FakeAsyncProvider:
    """Fake provider with idempotency-key deduplication and delayed visibility."""

    def __init__(
        self,
        provider_id: str = "provider-A",
        account_scope: str = "account-A",
        *,
        strongly_consistent_lookup: bool = True,
        visibility_delay_ticks: int = 0,
    ) -> None:
        if not provider_id.strip() or not account_scope.strip():
            raise ValueError("provider identity and account scope must be non-empty")
        if isinstance(visibility_delay_ticks, bool) or not isinstance(visibility_delay_ticks, int) or visibility_delay_ticks < 0:
            raise ValueError("visibility_delay_ticks must be a non-negative integer")
        self.provider_id = provider_id
        self.account_scope = account_scope
        self.strongly_consistent_lookup = strongly_consistent_lookup
        self.visibility_delay_ticks = visibility_delay_ticks
        self.available = True
        self.operations: dict[tuple[str, str, str], ProviderOperation] = {}
        self.lock = threading.RLock()

    def _key(self, intent: EffectIntent) -> tuple[str, str, str]:
        return (intent.provider_id, intent.account_scope, intent.idempotency_key)

    def _validate_intent(self, intent: EffectIntent) -> None:
        if not isinstance(intent, EffectIntent):
            raise TypeError("intent must be an EffectIntent")
        if intent.provider_id != self.provider_id or intent.account_scope != self.account_scope:
            raise ProviderConflict("intent provider/account scope does not match this adapter")

    @staticmethod
    def _receipt(operation: ProviderOperation) -> ProviderReceipt:
        return ProviderReceipt(
            provider_id=operation.intent.provider_id,
            account_scope=operation.intent.account_scope,
            effect_id=operation.intent.effect_id,
            idempotency_key=operation.intent.idempotency_key,
            request_digest=operation.intent.request_digest,
            operation_id=operation.operation_id,
            revision=operation.revision,
            status=operation.status,
            effect_occurred=operation.effect_occurred,
            retry_safe=operation.retry_safe,
            authoritative=True,
        )

    def submit(
        self, intent: EffectIntent, now_tick: int, *,
        crash_after_accept: bool = False,
    ) -> ProviderReceipt | None:
        self._validate_intent(intent)
        if isinstance(now_tick, bool) or not isinstance(now_tick, int) or now_tick < 0:
            raise ValueError("now_tick must be a non-negative integer")
        with self.lock:
            if not self.available:
                return None
            key = self._key(intent)
            existing = self.operations.get(key)
            if existing is not None:
                if existing.intent.binding_key != intent.binding_key:
                    raise ProviderConflict("idempotency key already belongs to a different effect intent")
                return self._receipt(existing)

            operation_id = (
                f"{self.provider_id}:{self.account_scope}:{intent.idempotency_key}"
            )
            operation = ProviderOperation(
                intent=intent,
                operation_id=operation_id,
                accepted_tick=now_tick,
                visible_tick=now_tick + self.visibility_delay_ticks,
            )
            self.operations[key] = operation
            if crash_after_accept:
                raise ProviderCrash("provider accepted operation but acknowledgement was lost")
            return self._receipt(operation)

    def query(self, intent: EffectIntent, now_tick: int) -> ProviderReceipt | None:
        self._validate_intent(intent)
        if isinstance(now_tick, bool) or not isinstance(now_tick, int) or now_tick < 0:
            raise ValueError("now_tick must be a non-negative integer")
        with self.lock:
            if not self.available:
                return None
            operation = self.operations.get(self._key(intent))
            if operation is None:
                if not self.strongly_consistent_lookup:
                    return None
                return ProviderReceipt(
                    provider_id=intent.provider_id,
                    account_scope=intent.account_scope,
                    effect_id=intent.effect_id,
                    idempotency_key=intent.idempotency_key,
                    request_digest=intent.request_digest,
                    operation_id=None,
                    revision=0,
                    status="not_submitted",
                    effect_occurred=False,
                    retry_safe=True,
                    authoritative=True,
                )
            if now_tick < operation.visible_tick:
                # Eventual-consistency "not found" is unknown, never proof of absence.
                return None
            return self._receipt(operation)

    def mark_pending(self, intent: EffectIntent) -> ProviderReceipt:
        """Advance an accepted provider operation into its asynchronous work queue."""
        self._validate_intent(intent)
        with self.lock:
            operation = self.operations.get(self._key(intent))
            if operation is None:
                raise ProviderConflict("cannot mark pending an operation that was never accepted")
            if operation.status == "accepted":
                operation.status = "pending"
                operation.revision += 1
            return self._receipt(operation)

    def request_cancel(self, intent: EffectIntent) -> ProviderReceipt | None:
        self._validate_intent(intent)
        with self.lock:
            if not self.available:
                return None
            operation = self.operations.get(self._key(intent))
            if operation is None:
                if not self.strongly_consistent_lookup:
                    return None
                return ProviderReceipt(
                    intent.provider_id, intent.account_scope, intent.effect_id,
                    intent.idempotency_key, intent.request_digest, None, 0,
                    "not_submitted", False, True, True,
                )
            if operation.status in {"succeeded", "failed_terminal", "cancelled_verified", "cancel_requested"}:
                return self._receipt(operation)
            operation.status = "cancel_requested"
            operation.retry_safe = False
            operation.revision += 1
            return self._receipt(operation)

    def settle_success(self, intent: EffectIntent) -> ProviderReceipt:
        self._validate_intent(intent)
        with self.lock:
            operation = self.operations.get(self._key(intent))
            if operation is None:
                raise ProviderConflict("cannot complete an operation that was never accepted")
            if operation.status == "cancelled_verified":
                raise ProviderConflict("provider already confirmed cancellation as terminal")
            if operation.status == "failed_terminal":
                raise ProviderConflict("provider already reported terminal failure")
            if operation.status != "succeeded":
                operation.status = "succeeded"
                operation.effect_occurred = True
                operation.retry_safe = False
                operation.revision += 1
            return self._receipt(operation)

    def settle_cancelled(self, intent: EffectIntent) -> ProviderReceipt:
        self._validate_intent(intent)
        with self.lock:
            operation = self.operations.get(self._key(intent))
            if operation is None:
                raise ProviderConflict("cannot cancel an operation that was never accepted")
            if operation.status == "succeeded":
                return self._receipt(operation)
            if operation.status not in {"cancel_requested", "cancelled_verified"}:
                raise ProviderConflict("cancellation was not requested")
            if operation.status != "cancelled_verified":
                operation.status = "cancelled_verified"
                operation.effect_occurred = False
                operation.retry_safe = True
                operation.revision += 1
            return self._receipt(operation)

    def settle_failure(self, intent: EffectIntent, *, effect_occurred: bool,
                       retry_safe: bool) -> ProviderReceipt:
        self._validate_intent(intent)
        if not isinstance(effect_occurred, bool) or not isinstance(retry_safe, bool):
            raise ValueError("effect_occurred and retry_safe must be booleans")
        if effect_occurred and retry_safe:
            raise ValueError("an effect that occurred cannot be marked retry_safe")
        with self.lock:
            operation = self.operations.get(self._key(intent))
            if operation is None:
                raise ProviderConflict("cannot fail an operation that was never accepted")
            if operation.status in {"succeeded", "cancelled_verified"}:
                return self._receipt(operation)
            if operation.status == "failed_terminal":
                if operation.effect_occurred != effect_occurred or operation.retry_safe != (retry_safe and not effect_occurred):
                    raise ProviderConflict("terminal failure outcome cannot be rewritten")
                return self._receipt(operation)
            operation.status = "failed_terminal"
            operation.effect_occurred = effect_occurred
            operation.retry_safe = retry_safe and not effect_occurred
            operation.revision += 1
            return self._receipt(operation)

    def snapshot(self) -> dict[str, object]:
        with self.lock:
            return {
                "provider_id": self.provider_id,
                "account_scope": self.account_scope,
                "strongly_consistent_lookup": self.strongly_consistent_lookup,
                "visibility_delay_ticks": self.visibility_delay_ticks,
                "available": self.available,
                "operations": copy.deepcopy(self.operations),
            }

    @classmethod
    def restore(cls, snapshot: dict[str, object]) -> "FakeAsyncProvider":
        provider = cls(
            str(snapshot["provider_id"]),
            str(snapshot["account_scope"]),
            strongly_consistent_lookup=bool(snapshot["strongly_consistent_lookup"]),
            visibility_delay_ticks=int(snapshot["visibility_delay_ticks"]),
        )
        provider.available = bool(snapshot["available"])
        provider.operations = copy.deepcopy(snapshot["operations"])
        return provider


@dataclass
class EffectRecord:
    intent: EffectIntent
    state: str = "intent_registered"
    provider_state: str | None = None
    operation_id: str | None = None
    provider_revision: int = -1
    last_receipt: ProviderReceipt | None = None
    worker_quiescent: bool = False
    worker_resources_held: bool = True
    provider_dispatch_gate_closed: bool = False
    dispatch_quiescence_evidence_ref: str | None = None
    queued_dispatch_ids: set[str] = field(default_factory=set)
    in_flight_dispatch_ids: set[str] = field(default_factory=set)
    completed_dispatch_ids: set[str] = field(default_factory=set)
    cancelled_dispatch_ids: set[str] = field(default_factory=set)
    effect_guard_held: bool = True
    effect_occurred: bool | None = None
    retry_safe: bool = False


class EffectCoordinator:
    """Coordinator model with separate local-resource and remote-effect holds."""

    TERMINAL_PROVIDER_STATES = {
        "not_submitted", "succeeded", "failed_terminal", "cancelled_verified"
    }
    RETRYABLE_PROVIDER_STATES = {
        "not_submitted", "cancelled_verified", "failed_terminal"
    }

    def __init__(self, trusted_provider_ids: set[str] | frozenset[str],
                 trusted_account_scopes: set[str] | frozenset[str]) -> None:
        self.trusted_provider_ids = frozenset(trusted_provider_ids)
        self.trusted_account_scopes = frozenset(trusted_account_scopes)
        if not self.trusted_provider_ids or not self.trusted_account_scopes:
            raise ValueError("non-empty trusted provider IDs and account scopes are required")
        self.records: dict[str, EffectRecord] = {}
        self.lock = threading.RLock()

    @staticmethod
    def _validate_effect_id(effect_id: object) -> None:
        if not isinstance(effect_id, str) or not effect_id.strip():
            raise ValueError("effect_id must be a non-empty string")

    def register(self, intent: EffectIntent) -> EffectRecord:
        if not isinstance(intent, EffectIntent):
            raise TypeError("intent must be an EffectIntent")
        if intent.provider_id not in self.trusted_provider_ids:
            raise ProviderConflict("effect intent provider is not trusted")
        if intent.account_scope not in self.trusted_account_scopes:
            raise ProviderConflict("effect intent account scope is not trusted")
        with self.lock:
            existing = self.records.get(intent.effect_id)
            if existing is not None:
                if existing.intent.binding_key != intent.binding_key:
                    raise ProviderConflict("effect ID is already bound to another immutable intent")
                return copy.deepcopy(existing)
            self.records[intent.effect_id] = EffectRecord(intent)
            return copy.deepcopy(self.records[intent.effect_id])

    def get(self, effect_id: str) -> EffectRecord:
        self._validate_effect_id(effect_id)
        with self.lock:
            return copy.deepcopy(self.records[effect_id])

    def _apply_receipt_locked(self, record: EffectRecord, receipt: ProviderReceipt) -> None:
        if not isinstance(receipt, ProviderReceipt):
            raise TypeError("receipt must be a ProviderReceipt")
        intent = record.intent
        if (
            receipt.provider_id != intent.provider_id
            or receipt.account_scope != intent.account_scope
            or receipt.effect_id != intent.effect_id
            or receipt.idempotency_key != intent.idempotency_key
            or receipt.request_digest != intent.request_digest
        ):
            raise ProviderConflict("provider receipt does not match the immutable effect intent")
        if self.trusted_provider_ids and receipt.provider_id not in self.trusted_provider_ids:
            raise ProviderConflict("provider identity is not in the host trust set")
        if self.trusted_account_scopes and receipt.account_scope not in self.trusted_account_scopes:
            raise ProviderConflict("provider account scope is not in the host trust set")
        if isinstance(receipt.revision, bool) or not isinstance(receipt.revision, int) or receipt.revision < 0:
            raise InvalidProviderReceipt("provider revision must be a non-negative integer")
        if receipt.authoritative is not True:
            raise InvalidProviderReceipt("provider receipt must carry authoritative=true")
        if not isinstance(receipt.effect_occurred, bool) or not isinstance(receipt.retry_safe, bool):
            raise InvalidProviderReceipt("provider receipt effect flags must be booleans")
        if not isinstance(receipt.status, str) or receipt.status not in {
            "not_submitted", "accepted", "pending", "cancel_requested",
            "succeeded", "failed_terminal", "cancelled_verified",
        }:
            raise InvalidProviderReceipt("unknown provider state")
        if receipt.status == "not_submitted":
            if receipt.operation_id is not None or receipt.effect_occurred or not receipt.retry_safe:
                raise InvalidProviderReceipt("not_submitted must authoritatively prove no operation and no effect")
        else:
            if not isinstance(receipt.operation_id, str) or not receipt.operation_id:
                raise InvalidProviderReceipt("submitted provider state must include operation_id")
        if receipt.status in {"accepted", "pending", "cancel_requested"}:
            if receipt.effect_occurred or receipt.retry_safe:
                raise InvalidProviderReceipt("non-terminal provider state cannot prove effect completion or retry safety")
        if receipt.status == "succeeded" and (not receipt.effect_occurred or receipt.retry_safe):
            raise InvalidProviderReceipt("succeeded receipt must report an occurred, non-retryable effect")
        if receipt.status == "cancelled_verified" and (receipt.effect_occurred or not receipt.retry_safe):
            raise InvalidProviderReceipt("cancelled_verified must prove no effect and safe retry")
        if receipt.status == "failed_terminal" and receipt.effect_occurred and receipt.retry_safe:
            raise InvalidProviderReceipt("a failed operation with an occurred effect cannot be retry_safe")

        if receipt.revision < record.provider_revision:
            raise StaleProviderReceipt("provider revision is older than the last accepted receipt")
        if receipt.revision == record.provider_revision:
            if record.last_receipt == receipt:
                # A repeated authoritative query can clear a temporary local
                # reconcile_required overlay without changing provider revision.
                record.state = receipt.status
                if (
                    record.worker_quiescent and record.provider_dispatch_gate_closed
                    and not record.queued_dispatch_ids and not record.in_flight_dispatch_ids
                    and receipt.status in self.TERMINAL_PROVIDER_STATES
                ):
                    record.effect_guard_held = False
                return
            raise StaleProviderReceipt("same provider revision was reused with different receipt content")

        record.provider_revision = receipt.revision
        record.last_receipt = receipt
        record.provider_state = receipt.status
        record.operation_id = receipt.operation_id
        record.effect_occurred = receipt.effect_occurred
        record.retry_safe = receipt.retry_safe
        record.state = receipt.status
        if (
            record.worker_quiescent and record.provider_dispatch_gate_closed
            and not record.queued_dispatch_ids and not record.in_flight_dispatch_ids
            and receipt.status in self.TERMINAL_PROVIDER_STATES
        ):
            record.effect_guard_held = False

    def queue_provider_dispatch(self, effect_id: str, dispatch_id: str) -> EffectRecord:
        """Persist one outbound send request before the network call begins."""
        self._validate_effect_id(effect_id)
        if not isinstance(dispatch_id, str) or not dispatch_id.strip():
            raise ValueError("dispatch_id must be a non-empty string")
        with self.lock:
            record = self.records[effect_id]
            if record.provider_dispatch_gate_closed:
                raise UnsafeRetry("provider dispatch gate is closed")
            if record.worker_quiescent:
                raise UnsafeRetry("a quiescent worker cannot enqueue a new provider send")
            if dispatch_id in record.in_flight_dispatch_ids or dispatch_id in record.queued_dispatch_ids:
                return copy.deepcopy(record)
            record.queued_dispatch_ids.add(dispatch_id)
            return copy.deepcopy(record)

    def begin_provider_dispatch(self, effect_id: str, dispatch_id: str) -> EffectRecord:
        """Move an already queued request to in-flight; never begin after gate closure."""
        self._validate_effect_id(effect_id)
        if not isinstance(dispatch_id, str) or not dispatch_id.strip():
            raise ValueError("dispatch_id must be a non-empty string")
        with self.lock:
            record = self.records[effect_id]
            if record.provider_dispatch_gate_closed:
                raise UnsafeRetry("provider dispatch gate is closed")
            if dispatch_id not in record.queued_dispatch_ids:
                raise ProviderConflict("dispatch ID is not in the accepted outbound queue")
            record.queued_dispatch_ids.remove(dispatch_id)
            record.in_flight_dispatch_ids.add(dispatch_id)
            record.state = "submission_uncertain"
            return copy.deepcopy(record)

    def complete_provider_dispatch(self, effect_id: str, dispatch_id: str) -> EffectRecord:
        """Record that the local network call ended; provider outcome may still be unknown."""
        self._validate_effect_id(effect_id)
        if not isinstance(dispatch_id, str) or not dispatch_id.strip():
            raise ValueError("dispatch_id must be a non-empty string")
        with self.lock:
            record = self.records[effect_id]
            if dispatch_id not in record.in_flight_dispatch_ids:
                if dispatch_id in record.completed_dispatch_ids:
                    return copy.deepcopy(record)
                raise ProviderConflict("dispatch ID is not currently in flight")
            record.in_flight_dispatch_ids.remove(dispatch_id)
            record.completed_dispatch_ids.add(dispatch_id)
            return copy.deepcopy(record)

    def dispatch_queued_provider_request(
        self, effect_id: str, provider: FakeAsyncProvider, dispatch_id: str,
        now_tick: int, *, crash_after_accept: bool = False,
    ) -> EffectRecord:
        """Perform one previously queued provider request with explicit in-flight tracking."""
        self._validate_effect_id(effect_id)
        if isinstance(now_tick, bool) or not isinstance(now_tick, int) or now_tick < 0:
            raise ValueError("now_tick must be a non-negative integer")
        with self.lock:
            intent = self.records[effect_id].intent
        self.begin_provider_dispatch(effect_id, dispatch_id)
        try:
            receipt = provider.submit(intent, now_tick, crash_after_accept=crash_after_accept)
        except BaseException:
            self.complete_provider_dispatch(effect_id, dispatch_id)
            with self.lock:
                record = self.records[effect_id]
                if record.provider_state not in self.TERMINAL_PROVIDER_STATES:
                    record.state = "reconcile_required"
            raise
        self.complete_provider_dispatch(effect_id, dispatch_id)
        if receipt is None:
            with self.lock:
                record = self.records[effect_id]
                if record.provider_state not in self.TERMINAL_PROVIDER_STATES:
                    record.state = "reconcile_required"
                return copy.deepcopy(record)
        return self.apply_receipt(effect_id, receipt)

    def submit(self, effect_id: str, provider: FakeAsyncProvider, now_tick: int,
               *, crash_after_accept: bool = False) -> EffectRecord:
        """Convenience dispatcher using a stable key-derived local dispatch ID."""
        self._validate_effect_id(effect_id)
        with self.lock:
            record = self.records[effect_id]
            intent = record.intent
            dispatch_id = f"dispatch:{intent.idempotency_key}"
            if record.provider_dispatch_gate_closed:
                raise UnsafeRetry("provider dispatch gate is closed; no new outbound request may be sent")
            if record.provider_state in {"succeeded", "failed_terminal", "cancelled_verified"}:
                return copy.deepcopy(record)
            already_queued = dispatch_id in record.queued_dispatch_ids
            if record.worker_quiescent and not already_queued:
                raise UnsafeRetry("cannot enqueue a new provider send after worker quiescence")
        if not already_queued:
            self.queue_provider_dispatch(effect_id, dispatch_id)
        return self.dispatch_queued_provider_request(
            effect_id, provider, dispatch_id, now_tick,
            crash_after_accept=crash_after_accept,
        )

    def apply_receipt(self, effect_id: str, receipt: ProviderReceipt) -> EffectRecord:
        self._validate_effect_id(effect_id)
        with self.lock:
            record = self.records[effect_id]
            self._apply_receipt_locked(record, receipt)
            return copy.deepcopy(record)

    def reconcile(self, effect_id: str, provider: FakeAsyncProvider,
                  now_tick: int) -> EffectRecord:
        self._validate_effect_id(effect_id)
        with self.lock:
            intent = self.records[effect_id].intent
        receipt = provider.query(intent, now_tick)
        if receipt is None:
            with self.lock:
                record = self.records[effect_id]
                if record.provider_state not in self.TERMINAL_PROVIDER_STATES:
                    record.state = "reconcile_required"
                return copy.deepcopy(record)
        return self.apply_receipt(effect_id, receipt)

    def request_cancel(self, effect_id: str,
                       provider: FakeAsyncProvider) -> EffectRecord:
        self._validate_effect_id(effect_id)
        with self.lock:
            intent = self.records[effect_id].intent
        receipt = provider.request_cancel(intent)
        if receipt is None:
            with self.lock:
                record = self.records[effect_id]
                if record.provider_state not in self.TERMINAL_PROVIDER_STATES:
                    record.state = "reconcile_required"
                return copy.deepcopy(record)
        return self.apply_receipt(effect_id, receipt)

    def mark_worker_quiescent(self, effect_id: str) -> EffectRecord:
        self._validate_effect_id(effect_id)
        with self.lock:
            record = self.records[effect_id]
            record.worker_quiescent = True
            record.worker_resources_held = False
            if (
                record.provider_dispatch_gate_closed
                and record.provider_state in self.TERMINAL_PROVIDER_STATES
            ):
                record.effect_guard_held = False
            return copy.deepcopy(record)

    def confirm_provider_dispatch_quiescent(self, effect_id: str,
                                            evidence_ref: str) -> EffectRecord:
        """Close new dispatch admission, cancel queued-unsent work and require in-flight drain."""
        self._validate_effect_id(effect_id)
        if not isinstance(evidence_ref, str) or not evidence_ref.strip():
            raise ValueError("evidence_ref must be a non-empty string")
        with self.lock:
            record = self.records[effect_id]
            if not record.worker_quiescent:
                raise UnsafeRetry("provider dispatch gate cannot close before local worker quiescence")
            if not record.provider_dispatch_gate_closed:
                record.provider_dispatch_gate_closed = True
                record.cancelled_dispatch_ids.update(record.queued_dispatch_ids)
                record.queued_dispatch_ids.clear()
            if record.dispatch_quiescence_evidence_ref is not None:
                if record.dispatch_quiescence_evidence_ref != evidence_ref:
                    raise ProviderConflict("dispatch-gate closure evidence cannot be rebound")
            if record.in_flight_dispatch_ids:
                raise UnsafeRetry("provider dispatch calls are still in flight")
            record.dispatch_quiescence_evidence_ref = evidence_ref
            if record.provider_state in self.TERMINAL_PROVIDER_STATES:
                record.effect_guard_held = False
            return copy.deepcopy(record)

    def retry_permitted(self, effect_id: str) -> bool:
        self._validate_effect_id(effect_id)
        with self.lock:
            record = self.records[effect_id]
            return (
                record.worker_quiescent
                and record.provider_dispatch_gate_closed
                and not record.queued_dispatch_ids
                and not record.in_flight_dispatch_ids
                and not record.worker_resources_held
                and not record.effect_guard_held
                and record.provider_state in self.RETRYABLE_PROVIDER_STATES
                and record.effect_occurred is False
                and record.retry_safe is True
            )

    def require_retry_permitted(self, effect_id: str) -> None:
        if not self.retry_permitted(effect_id):
            raise UnsafeRetry(
                "retry requires worker quiescence and authoritative provider proof of no effect"
            )

    def admit_retry(self, previous_effect_id: str, next_intent: EffectIntent) -> EffectRecord:
        """Register a new attempt only after the prior effect is proven retry-safe."""
        self._validate_effect_id(previous_effect_id)
        if not isinstance(next_intent, EffectIntent):
            raise TypeError("next_intent must be an EffectIntent")
        with self.lock:
            previous = self.records[previous_effect_id]
            if not self.retry_permitted(previous_effect_id):
                raise UnsafeRetry(
                    "prior attempt has unresolved, occurred or non-retryable provider effect"
                )
            if next_intent.task_id != previous.intent.task_id:
                raise ProviderConflict("retry intent must belong to the same task")
            if next_intent.provider_id != previous.intent.provider_id or next_intent.account_scope != previous.intent.account_scope:
                raise ProviderConflict("retry must retain the trusted provider and account scope")
            if next_intent.attempt_id == previous.intent.attempt_id:
                raise ProviderConflict("retry requires a new attempt ID")
            if next_intent.fencing_token <= previous.intent.fencing_token:
                raise ProviderConflict("retry fencing token must increase")
            if next_intent.effect_id == previous_effect_id:
                raise ProviderConflict("retry requires a new effect ID")
            if next_intent.idempotency_key == previous.intent.idempotency_key:
                raise ProviderConflict("retry requires a new provider idempotency key after terminal no-effect proof")
            return self.register(next_intent)

    def snapshot(self) -> dict[str, object]:
        with self.lock:
            return {"records": copy.deepcopy(self.records)}

    @classmethod
    def restore(cls, snapshot: dict[str, object], *,
                trusted_provider_ids: set[str] | frozenset[str],
                trusted_account_scopes: set[str] | frozenset[str]) -> "EffectCoordinator":
        coordinator = cls(trusted_provider_ids, trusted_account_scopes)
        coordinator.records = copy.deepcopy(snapshot["records"])
        return coordinator
