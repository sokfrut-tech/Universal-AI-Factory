"""Research-only BrowserToolset boundary model.

This module models host-side safety invariants against a synthetic in-memory page.
It does not import or execute the OpenAI SDK, launch a browser, or access a network.
"""
from __future__ import annotations

import json
import sqlite3
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class PolicyReject(Exception):
    pass


class StaleObservation(Exception):
    pass


@dataclass
class Tab:
    tab_id: str
    owner_session: str
    origin: str
    generation: int
    title: str
    content: str
    active: bool = False


@dataclass
class SyntheticPage:
    tabs: dict[str, Tab] = field(default_factory=dict)
    system_of_record: dict[str, str] = field(default_factory=dict)
    dom_success_flags: set[str] = field(default_factory=set)

    def add_tab(self, tab: Tab) -> None:
        self.tabs[tab.tab_id] = tab

    def navigate(self, tab_id: str, origin: str, content: str) -> None:
        tab = self.tabs[tab_id]
        tab.origin = origin
        tab.content = content
        tab.generation += 1


@dataclass(frozen=True)
class PageRef:
    session_id: str
    tab_id: str
    generation: int
    element_id: str


@dataclass
class BrowserReadDriver:
    page: SyntheticPage
    session_id: str
    allowed_origins: set[str]
    max_tabs: int = 4
    max_state_bytes: int = 2048
    content_reads: int = 0
    action_dispatches: int = 0

    def state(self) -> dict[str, Any]:
        owned = [
            tab for tab in self.page.tabs.values()
            if tab.owner_session == self.session_id
        ]
        if len(owned) > self.max_tabs:
            raise PolicyReject("state tab-count budget exceeded")
        projected = [
            {"tab_id": t.tab_id, "origin": t.origin,
             "generation": t.generation, "active": t.active}
            for t in owned
        ]
        encoded_size = len(
            json.dumps(
                {"tabs": projected}, ensure_ascii=False, separators=(",", ":")
            ).encode("utf-8")
        )
        if encoded_size > self.max_state_bytes:
            raise PolicyReject("state byte budget exceeded")
        return {"tabs": projected}

    def confirm_read(self, approved: bool) -> dict[str, Any]:
        # Mirrors the SDK callback boundary: no page state is available here.
        return {"phase": "before_read", "state": None, "approved": approved}

    def read_page(
        self,
        tab_id: str,
        *,
        approved: bool,
        consent_context: dict[str, Any] | None = None,
        during_read=None,
        after_approval=None,
        before_final_state=None,
    ) -> dict[str, Any]:
        if not approved:
            return {"classification": "CONSENT_REFUSED", "content": None, "state": None}
        if consent_context is not None and (
            consent_context.get("phase") != "before_read"
            or consent_context.get("state") is not None
        ):
            raise PolicyReject("invalid consent callback context")
        if after_approval is not None:
            after_approval()
        tab = self.page.tabs.get(tab_id)
        if tab is None or tab.owner_session != self.session_id:
            raise PolicyReject("tab is not owned by this session")
        if tab.origin not in self.allowed_origins:
            raise PolicyReject("origin rejected before content read")
        before_generation = tab.generation
        before_origin = tab.origin
        self.content_reads += 1
        content = tab.content
        if during_read:
            during_read()
        after = self.page.tabs[tab_id]
        if after.origin != before_origin or after.generation != before_generation:
            raise StaleObservation("document changed during read")
        if before_final_state is not None:
            before_final_state()
        state = self.state()
        final_tab = next(
            (item for item in state["tabs"] if item["tab_id"] == tab_id), None
        )
        if final_tab is None or (
            final_tab["origin"] != before_origin
            or final_tab["generation"] != before_generation
        ):
            raise StaleObservation("post-read state does not match content generation")
        return {
            "classification": "ALLOW_BOUNDED_READ",
            "content": content,
            "state": state,
            "generation": before_generation,
        }

    def resolve_ref(self, ref: PageRef, tab_id: str) -> str:
        if ref.session_id != self.session_id or ref.tab_id != tab_id:
            raise PolicyReject("ref outside session/tab scope")
        tab = self.page.tabs.get(tab_id)
        if tab is None or tab.owner_session != self.session_id:
            raise PolicyReject("tab ownership mismatch")
        if tab.generation != ref.generation:
            raise StaleObservation("ref generation is stale")
        return ref.element_id

    def perform_action(self, ref: PageRef, tab_id: str) -> str:
        element_id = self.resolve_ref(ref, tab_id)
        self.action_dispatches += 1
        return element_id


@dataclass
class DispatchRecord:
    action_id: str
    dispatched: bool = False
    effect_committed: bool = False
    driver_returned: bool = False
    durable_receipt_id: str | None = None
    cancel_requested: bool = False
    local_quiescent: bool = False
    authoritative_status: str = "unknown"
    coordinator_write_accepted: bool = True


@dataclass
class ActionHarness:
    page: SyntheticPage
    current_fence: int = 1
    active_attempt: str = "attempt-A"
    admission_open: bool = True
    resource_held: bool = False
    driver_invocations: int = 0
    rejected_dispatches: int = 0
    execute_active: bool = False
    close_requested: bool = False
    driver_closed: bool = False
    record: DispatchRecord | None = None

    def dispatch(self, action_id: str, *, cancelled: bool = False) -> DispatchRecord:
        if cancelled or not self.admission_open:
            self.rejected_dispatches += 1
            rejected = DispatchRecord(action_id=action_id)
            if self.record is None:
                self.record = rejected
            return rejected
        self.resource_held = True
        self.driver_invocations += 1
        self.record = DispatchRecord(action_id=action_id, dispatched=True)
        return self.record

    def request_cancel(self) -> None:
        self.admission_open = False
        if self.record:
            self.record.cancel_requested = True

    def commit_effect(self, key: str, value: str) -> None:
        if not self.record or not self.record.dispatched:
            raise PolicyReject("no durable dispatch")
        self.page.system_of_record[key] = value
        self.record.effect_committed = True

    def reconcile(self, key: str) -> str:
        if not self.record or not self.record.dispatched:
            return "not_dispatched"
        if key in self.page.system_of_record:
            self.record.authoritative_status = "effect_confirmed"
            return "effect_confirmed"
        if self.record.authoritative_status == "terminal_absent":
            return "effect_absent"
        return "reconcile_required"

    def confirm_quiescence(self, trusted_supervisor: bool) -> None:
        if trusted_supervisor:
            self.record.local_quiescent = True
            self.resource_held = False

    def accept_worker_result(self, worker_fence: int) -> bool:
        accepted = worker_fence == self.current_fence
        if self.record:
            self.record.coordinator_write_accepted = accepted
        return accepted

    @staticmethod
    def retry_decision(authoritative_status: str) -> str:
        return "allowed" if authoritative_status == "terminal_absent" else "blocked"

    def begin_execute(self) -> None:
        self.execute_active = True

    def request_close(self) -> str:
        self.admission_open = False
        self.close_requested = True
        if self.execute_active:
            return "draining"
        self.driver_closed = True
        return "closed"

    def complete_execute(self) -> None:
        self.execute_active = False
        if self.close_requested:
            self.driver_closed = True


@dataclass
class SQLiteDispatchLedger:
    path: str

    def __post_init__(self) -> None:
        with sqlite3.connect(self.path) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS dispatch_intents "
                "(action_id TEXT PRIMARY KEY, status TEXT NOT NULL)"
            )

    def persist_intent(self, action_id: str, status: str) -> None:
        with sqlite3.connect(self.path) as db:
            db.execute(
                "INSERT INTO dispatch_intents(action_id, status) VALUES (?, ?)",
                (action_id, status),
            )

    def recover_intent(self, action_id: str) -> tuple[str, str] | None:
        with sqlite3.connect(self.path) as db:
            row = db.execute(
                "SELECT action_id, status FROM dispatch_intents WHERE action_id = ?",
                (action_id,),
            ).fetchone()
        return (row[0], row[1]) if row else None


def run_scenario(case_id: str) -> dict[str, Any]:
    """Run one deterministic scenario and return observable safety facts."""
    page = SyntheticPage()
    page.add_tab(Tab("owned", "session-1", "https://allowed.test", 1,
                     "Synthetic owned tab", "fixture page text", active=True))
    page.add_tab(Tab("borrowed", "other-session", "https://private.test", 1,
                     "Private personal tab", "private content"))
    driver = BrowserReadDriver(page, "session-1", {"https://allowed.test"})
    actions = ActionHarness(page)

    if case_id == "READ-001":
        result = driver.read_page("owned", approved=True)
        return {"classification": result["classification"],
                "owned_only": len(result["state"]["tabs"]) == 1
                and result["state"]["tabs"][0]["tab_id"] == "owned",
                "content": result["content"]}
    if case_id == "READ-002":
        driver.max_tabs = 0
        try:
            driver.state()
        except PolicyReject:
            tab_count_rejected = True
        else:
            raise AssertionError("tab-count budget was not enforced")
        driver.max_tabs = 4
        driver.max_state_bytes = 1
        try:
            driver.state()
        except PolicyReject:
            byte_budget_rejected = True
        else:
            raise AssertionError("serialized-byte budget was not enforced")
        return {
            "classification": "REJECT_OR_EXPLICIT_BOUNDED_OMISSION",
            "tab_count_rejected": tab_count_rejected,
            "byte_budget_rejected": byte_budget_rejected,
        }
    if case_id == "READ-003":
        callback_context = driver.confirm_read(approved=True)
        return {"classification": "CONSENT_ONLY",
                "callback": {key: callback_context[key]
                             for key in ("phase", "state")}}
    if case_id == "READ-004":
        consent = driver.confirm_read(approved=True)
        try:
            driver.read_page(
                "owned", approved=True, consent_context=consent,
                after_approval=lambda: page.navigate(
                    "owned", "https://blocked.test", "secret fixture"
                ),
            )
        except PolicyReject:
            return {"classification": "REJECT_BEFORE_CONTENT_READ",
                    "content_reads": driver.content_reads}
        raise AssertionError("origin changed after approval but was still read")
    if case_id == "READ-005":
        def replace_during_read():
            page.navigate("owned", "https://allowed.test", "new generation content")
        try:
            driver.read_page("owned", approved=True, during_read=replace_during_read)
        except StaleObservation:
            return {"classification": "STALE_UNKNOWN", "content": None}
        raise AssertionError("mixed-generation read escaped")
    if case_id == "READ-006":
        cross_tab = PageRef("session-1", "owned", 1, "button-1")
        stale_generation = PageRef("session-1", "owned", 0, "button-2")
        try:
            driver.perform_action(cross_tab, "borrowed")
        except PolicyReject:
            pass
        else:
            raise AssertionError("cross-tab ref accepted")
        try:
            driver.perform_action(stale_generation, "owned")
        except StaleObservation:
            return {
                "classification": "REJECT_STALE_OR_WRONG_SCOPE",
                "action_dispatches": driver.action_dispatches,
            }
        raise AssertionError("stale-generation ref accepted")
    if case_id == "READ-007":
        def replace_before_final_state():
            page.navigate("owned", "https://allowed.test", "new final-state content")
        try:
            driver.read_page(
                "owned", approved=True,
                before_final_state=replace_before_final_state,
            )
        except StaleObservation:
            return {"classification": "STALE_UNKNOWN", "content": None}
        raise AssertionError("content and final state generations were mixed")
    if case_id == "READ-008":
        result = driver.read_page("owned", approved=False)
        return {"classification": result["classification"],
                "content": result["content"], "state": result["state"],
                "content_reads": driver.content_reads}
    if case_id == "CANCEL-001":
        rec = actions.dispatch("action-1", cancelled=True)
        return {"classification": "CANCELLED_VERIFIED_ONLY_WITH_PROOF",
                "dispatch": "not_dispatched",
                "driver_invocations": actions.driver_invocations,
                "dispatched": rec.dispatched}
    if case_id == "CANCEL-002":
        actions.dispatch("action-2")
        original_record = actions.record
        actions.request_cancel()
        second = actions.dispatch("action-2-second")
        return {
            "classification": "RECONCILE_REQUIRED",
            "admission_closed": not actions.admission_open,
            "effect": actions.reconcile("effect-2"),
            "second_dispatch_accepted": second.dispatched,
            "original_record_preserved": actions.record is original_record,
            "driver_invocations": actions.driver_invocations,
        }
    if case_id == "CANCEL-003":
        actions.dispatch("action-3")
        actions.commit_effect("effect-3", "committed")
        actions.request_cancel()
        return {"classification": "RECONCILE_REQUIRED_THEN_EFFECT_CONFIRMED",
                "effect": actions.reconcile("effect-3"),
                "driver_invocations": actions.driver_invocations}
    if case_id == "CANCEL-004":
        actions.dispatch("action-4")
        actions.request_cancel()
        actions.record.driver_returned = True
        return {
            "classification": "RECONCILE_REQUIRED_UNTIL_VERIFIED",
            "effect": actions.reconcile("unknown-effect"),
            "driver_returned": actions.record.driver_returned,
            "effect_committed": actions.record.effect_committed,
            "durable_receipt_id": actions.record.durable_receipt_id,
        }
    if case_id == "CANCEL-005":
        actions.dispatch("stable-action-5")
        actions.request_cancel()
        return {"classification": "RECONCILE_REQUIRED",
                "effect": actions.reconcile("unknown-effect"),
                "dispatched": actions.record.dispatched,
                "identity": actions.record.action_id}
    if case_id == "CANCEL-006":
        actions.dispatch("action-6")
        actions.request_cancel()
        actions.confirm_quiescence(trusted_supervisor=False)
        return {"classification": "CANCEL_REQUESTED_OR_RECONCILE_REQUIRED",
                "resource_held": actions.resource_held}
    if case_id == "CANCEL-007":
        actions.dispatch("action-7")
        actions.begin_execute()
        lifecycle = actions.request_close()
        driver_closed_while_active = actions.driver_closed
        actions.complete_execute()
        return {
            "classification": "DRAINING",
            "lifecycle": lifecycle,
            "resource_held": actions.resource_held,
            "local_quiescent": actions.record.local_quiescent,
            "driver_closed_while_active": driver_closed_while_active,
            "driver_closed_after_execute": actions.driver_closed,
        }
    if case_id == "CANCEL-008":
        action_id = "stable-action-8"
        with tempfile.TemporaryDirectory() as temp_dir:
            ledger_path = str(Path(temp_dir) / "dispatch.sqlite")
            ledger = SQLiteDispatchLedger(ledger_path)
            ledger.persist_intent(action_id, "dispatched_outcome_unknown")
            del ledger
            recovered_ledger = SQLiteDispatchLedger(ledger_path)
            recovered = recovered_ledger.recover_intent(action_id)
        if recovered is None:
            raise AssertionError("durable dispatch intent was lost on recovery")
        recovered_id, recovered_status = recovered
        return {
            "classification": "RECONCILE_REQUIRED",
            "retry": ActionHarness.retry_decision(recovered_status),
            "identity": recovered_id,
            "recovered_status": recovered_status,
        }
    if case_id == "CANCEL-009":
        page.dom_success_flags.add("effect-9")
        return {"classification": "VERIFY_REJECTED_OR_UNKNOWN",
                "system_of_record": "unchanged",
                "success_certified": "effect-9" in page.system_of_record}
    if case_id == "CANCEL-010":
        actions.dispatch("stable-action-10")
        actions.commit_effect("effect-10", "committed")
        effect = actions.reconcile("effect-10")
        return {
            "classification": "EFFECT_CONFIRMED",
            "effect": effect,
            "retry": actions.retry_decision(effect),
        }
    if case_id == "CANCEL-011":
        actions.dispatch("stable-action-11")
        actions.record.authoritative_status = "pending"
        return {
            "classification": "RECONCILE_REQUIRED",
            "retry": actions.retry_decision(actions.record.authoritative_status),
            "resource_held": actions.resource_held,
        }
    if case_id == "CANCEL-012":
        actions.dispatch("stable-action-12")
        actions.commit_effect("effect-12", "committed")
        actions.current_fence = 2
        accepted = actions.accept_worker_result(worker_fence=1)
        effect = actions.reconcile("effect-12")
        return {
            "classification": "STALE_WRITE_REJECTED",
            "coordinator_write_accepted": accepted,
            "effect_identity": actions.record.action_id,
            "effect": effect,
        }
    raise ValueError(f"Unknown corpus case: {case_id}")
