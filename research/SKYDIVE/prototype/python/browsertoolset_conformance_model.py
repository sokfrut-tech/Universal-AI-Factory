"""Deterministic host-side model for the BrowserToolset conformance corpus.

NOT an OpenAI SDK driver and does not launch a browser. It models host-side
invariants using a task-owned fake page and an authoritative local fixture.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


class PolicyReject(Exception):
    pass


class ConsentRefused(Exception):
    pass


class StaleObservation(Exception):
    pass


@dataclass(frozen=True)
class TabState:
    tab_id: str
    origin: str
    generation: int
    title: str = "Fixture"
    owned: bool = True


@dataclass(frozen=True)
class ElementRef:
    session_id: str
    tab_id: str
    generation: int
    element_id: str


class FakeReadDriver:
    def __init__(self, session_id: str = "s-1", max_tabs: int = 4,
                 max_state_bytes: int = 1024,
                 allowed_origins: set[str] | None = None):
        self.session_id = session_id
        self.max_tabs = max_tabs
        self.max_state_bytes = max_state_bytes
        self.allowed_origins = allowed_origins or {"https://fixture.local"}
        self.tabs: dict[str, TabState] = {}
        self.read_calls = 0
        self.state_calls = 0
        self.last_consent_context: dict[str, Any] | None = None
        self.last_result: dict[str, Any] | None = None

    def add_tab(self, tab: TabState) -> None:
        self.tabs[tab.tab_id] = tab

    def state(self) -> dict[str, Any]:
        self.state_calls += 1
        owned = [tab for tab in self.tabs.values() if tab.owned]
        projected = [
            {"tab_id": tab.tab_id, "origin": tab.origin,
             "generation": tab.generation, "title": tab.title[:80]}
            for tab in owned
        ]
        encoded_size = sum(len(repr(item).encode("utf-8")) for item in projected)
        if len(projected) > self.max_tabs or encoded_size > self.max_state_bytes:
            raise PolicyReject("state_budget_exceeded")
        return {"session_id": self.session_id, "tabs": projected}

    def read_page(self, tab_id: str, consent: bool = True,
                  before_read=None, after_approval=None,
                  during_read=None, ref: ElementRef | None = None) -> str:
        # Mirrors only the documented pre-read callback context shape.
        if before_read is not None:
            self.last_consent_context = {"phase": "before_read", "state": None}
            if not before_read(self.last_consent_context):
                raise ConsentRefused("read_consent_refused")
        elif not consent:
            raise ConsentRefused("read_consent_refused")

        # Fault injection point: page may change after approval but before
        # the driver's immediate pre-read authorization check.
        if after_approval is not None:
            after_approval(self, tab_id)

        tab = self.tabs.get(tab_id)
        if tab is None or not tab.owned or tab.origin not in self.allowed_origins:
            raise PolicyReject("tab_or_origin_not_authorized")
        before = (tab.origin, tab.generation)
        if ref is not None and (
            ref.session_id != self.session_id or ref.tab_id != tab_id
            or ref.generation != tab.generation
        ):
            raise StaleObservation("ref_scope_mismatch")

        self.read_calls += 1
        if during_read is not None:
            during_read(self, tab_id)

        current = self.tabs[tab_id]
        if current.origin not in self.allowed_origins:
            raise StaleObservation("origin_changed_during_read")
        if (current.origin, current.generation) != before:
            raise StaleObservation("document_generation_changed")
        content = f"fixture-content:{tab_id}:{before[1]}"
        self.last_result = {"content": content, "generation": before[1]}
        return content

    def replace_tab(self, tab_id: str, *, origin: str | None = None,
                    generation: int | None = None) -> None:
        old = self.tabs[tab_id]
        self.tabs[tab_id] = TabState(
            tab_id=old.tab_id,
            origin=origin if origin is not None else old.origin,
            generation=generation if generation is not None else old.generation + 1,
            title=old.title,
            owned=old.owned,
        )


@dataclass
class DispatchRecord:
    action_id: str
    task_id: str
    attempt_id: str
    fencing_token: int
    dispatched: bool = False
    driver_returned: bool = False
    receipt_persisted: bool = False
    cancel_requested: bool = False
    locally_quiescent: bool = False
    outcome: str = "not_dispatched"
    admission_open: bool = True


class FakeEffectStore:
    def __init__(self):
        self.effects: dict[str, str] = {}

    def commit(self, action_id: str) -> None:
        self.effects[action_id] = "committed"

    def status(self, action_id: str) -> str:
        return self.effects.get(action_id, "absent")


class FakeCoordinator:
    """In-memory dispatch/effect model; deliberately not crash durable."""

    def __init__(self):
        self.current_fence: dict[str, int] = {}
        self.records: dict[str, DispatchRecord] = {}
        self.store = FakeEffectStore()
        self.active_calls: set[str] = set()
        self.driver_invocations = 0

    def begin(self, action_id: str, attempt_id: str, fence: int,
              task_id: str = "task-1") -> DispatchRecord:
        self.current_fence[task_id] = fence
        record = DispatchRecord(action_id, task_id, attempt_id, fence)
        self.records[action_id] = record
        return record

    def dispatch(self, record: DispatchRecord, *, cancel_before: bool = False,
                 effect: bool = False, lose_ack: bool = False,
                 cancel_after_effect: bool = False) -> None:
        if cancel_before or not record.admission_open:
            record.cancel_requested = True
            record.outcome = "not_dispatched"
            return
        record.dispatched = True
        record.outcome = "dispatched_outcome_unknown"
        self.driver_invocations += 1
        self.active_calls.add(record.action_id)
        if effect:
            self.store.commit(record.action_id)
        record.driver_returned = True
        if not lose_ack:
            record.receipt_persisted = True
        if cancel_after_effect:
            record.cancel_requested = True
            record.admission_open = False
            record.outcome = "reconcile_required"
        elif lose_ack:
            record.outcome = "reconcile_required"
        else:
            record.outcome = "driver_returned"

    def request_cancel(self, record: DispatchRecord) -> None:
        record.cancel_requested = True
        record.admission_open = False
        record.outcome = (
            "reconcile_required" if record.dispatched else "not_dispatched"
        )

    def mark_quiescent(self, record: DispatchRecord) -> None:
        record.locally_quiescent = True
        self.active_calls.discard(record.action_id)

    def reconcile(self, record: DispatchRecord,
                  provider_status: str | None = None) -> str:
        status = provider_status or self.store.status(record.action_id)
        if status == "committed":
            record.outcome = "effect_confirmed"
        elif status == "terminal_absent" and record.locally_quiescent:
            record.outcome = "effect_absent"
        else:
            record.outcome = "reconcile_required"
        return record.outcome

    def verify_success(self, action_id: str, dom_claim: bool) -> bool:
        # DOM is advisory only; only the independent fixture store is authority.
        return dom_claim and self.store.status(action_id) == "committed"

    def worker_write(self, record: DispatchRecord, result: str) -> bool:
        if self.current_fence.get(record.task_id) != record.fencing_token:
            return False
        record.outcome = result
        return True

    def restart_recover(self, action_id: str) -> DispatchRecord:
        record = self.records[action_id]
        if record.dispatched and not record.receipt_persisted:
            record.outcome = "reconcile_required"
            record.admission_open = False
        return record

    def close_helper(self, action_id: str) -> str:
        return "draining" if action_id in self.active_calls else "closed"


def make_read_driver(**kwargs) -> FakeReadDriver:
    driver = FakeReadDriver(**kwargs)
    driver.add_tab(TabState("task-tab", "https://fixture.local", 1))
    return driver
