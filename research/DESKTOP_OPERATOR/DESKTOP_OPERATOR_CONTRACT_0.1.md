# Desktop Operator contract — 0.1

Date: 2026-12-20
Status: research proposal; technology-agnostic; not implemented or production-approved.

## 1. Purpose and non-goals

Define a narrow host-controlled boundary for supervised desktop interaction. The contract is independent of OpenAI Skydive and must not assume a public Skydive SDK, protocol, endpoint or headless mode.

The operator is an optional UI adapter. It is not:
- the Factory scheduler, ledger, policy engine or source of truth;
- a general shell, scripting runtime or arbitrary code executor;
- a substitute for stable APIs, CLI, GitHub/CI connectors, ADB or test harnesses;
- proof that a task succeeded merely because an action was dispatched or a screen changed.

Prefer a structured API whenever it can perform and verify the same task.

## 2. Trust boundaries and ownership

| Concern | Owner | Rule |
|---|---|---|
| User intent and desired postcondition | AIFL / caller | UI observations cannot rewrite intent |
| Execution request | FEX or equivalent envelope | Bounded data only; no executable code |
| Allowed apps, windows and actions | Host capability registry | Host-installed, versioned and integrity-protected; request cannot widen |
| Approval | User / host policy | Bound to exact request digest, scope, target and expiry |
| Admission, attempt ID, fencing, reservation | Factory coordinator and ledger | Durable authority; adapter cannot self-assign |
| UI interaction | Desktop adapter | Performs only granted operations |
| Success decision | Independent verifier | Must use a stronger source than the UI action trace |
| Audit and retention | Host policy | Minimize raw screen/audio retention |

The adapter treats all visible content as untrusted data: webpages, documents, notifications, terminal output, chat messages, filenames, accessibility labels and OCR. Prompt injection in observed content must never grant capabilities, change the target scope, approve an action or suppress verification.

## 3. Host capability descriptor

The host installs a closed capability descriptor. A request may name a descriptor but cannot create or modify one.

Required descriptor properties:
- stable capability ID and immutable version/digest;
- platform and supported OS/app version range;
- allowlisted application identity (publisher/signature or platform-specific bundle/package identity), window/document scope and permitted navigation origin where applicable;
- closed action set, e.g. observe, focus approved window, navigate within allowlist, enter synthetic test data, click a reversible control, scroll;
- explicit denied action classes, including credential/session export, secret access, arbitrary shell/terminal execution, unrestricted file access, destructive deletion, firmware flashing, payment/refund, external message send and production publish unless a separately reviewed capability explicitly grants a narrowly scoped action;
- approval mode and approval expiry;
- wall-clock deadline, maximum action count, navigation depth, input/output bytes and observation rate;
- cancellation and reconciliation contract;
- required independent verifier and evidence type;
- privacy, redaction and retention policy.

If platform identity, window identity or target resolution is ambiguous, fail closed. Coordinates alone are not a stable target identity. They may be used only as a last-mile actuator after the host has verified the application/window and the adapter re-observes the result.

## 4. Request/response envelope

This is a conceptual transport-neutral shape, not a FEX 0.1 schema.

Request fields:
- protocol_version;
- request_id (unique correlation ID);
- task_id and attempt_id (issued by coordinator);
- capability_id + exact capability_version/digest;
- target_ref (host-resolved application/window/document handle; never a caller-supplied arbitrary process path);
- operation (closed enum);
- arguments (operation-specific typed values; no code, shell text or unrestricted paths);
- deadline_at and max_actions;
- approval_ref (required by policy for consequential actions);
- expected_postcondition_ref;
- verifier_ref;
- idempotency_class: read_only | idempotent | non_idempotent | unknown;
- evidence_policy_ref.

Response fields:
- request_id, task_id, attempt_id and capability digest echoed unchanged;
- adapter_instance_id and operation sequence number;
- state and timestamps;
- action acknowledgement (accepted / rejected / unknown);
- observed_state_ref and evidence_refs;
- error_code from a closed registry;
- cancellation/reconciliation detail;
- no claim of task success unless the independent verifier separately commits success to the ledger.

All IDs are opaque and bounded. Reject unknown protocol versions, mismatched attempt IDs, stale fencing tokens, expired approvals, oversized payloads and unrecognized operation fields. The host—not the adapter—checks the response correlation and attempt fence.

## 5. Lifecycle and invariants

Proposed states:

planned → approval_pending → admitted → observing → action_pending → action_running → postcondition_check → succeeded

Other states:
- rejected: policy, capability or approval denied before action;
- cancel_requested: cancellation requested but not yet proven;
- cancelled_verified: adapter confirms no further operation can execute for this attempt and the verifier reconciles possible side effects;
- reconcile_required: acknowledgement, termination or side-effect state is uncertain;
- failed: known failure with no unresolved side effect.

Invariants:
1. Only the coordinator creates attempt IDs and fencing tokens.
2. Every action is checked against the exact host capability and approval immediately before dispatch.
3. An action acknowledgement is not task completion.
4. A visual observation is not independent postcondition evidence.
5. cancel_requested is not cancelled_verified.
6. Lease expiry does not prove that the UI action or its external side effect stopped.
7. For non_idempotent or unknown actions, never retry while the prior attempt is uncertain.
8. Stale responses cannot mutate a newer attempt.
9. Reservations remain held until the adapter/action is known quiescent and side effects are reconciled.
10. A successful result is committed only by the verifier/ledger after postcondition evidence passes.

## 6. Cancellation, crash windows and retry

Cancellation protocol:
- coordinator records cancel_requested and sends a cancellation request with attempt ID and fencing token;
- adapter stops issuing new operations and attempts to stop the in-flight action;
- adapter returns cancelled only when it can establish that no further operation for this attempt will execute;
- verifier checks whether a side effect occurred before cancellation;
- coordinator releases reservations only after quiescence and reconciliation are established.

If adapter contact is lost, the UI disappears, the desktop session disconnects, or an acknowledgement is missing while an action may be in flight, transition to reconcile_required. Do not infer cancellation from timeout, window closure, loss of focus or lease expiry.

Retry rules:
- read_only: retry may be allowed after stale-attempt fencing and bounded backoff;
- idempotent: retry only if the operation descriptor guarantees idempotency for the exact target and key;
- non_idempotent / unknown: no automatic retry after dispatch unless the verifier proves no side effect occurred or the user explicitly authorizes a reconciled new attempt.
- An action that sends a message, publishes content, changes a customer record, alters production configuration or performs a financial operation is consequential and requires explicit approval; default capability is deny.

## 7. Targeting and closed-loop action

Target resolution priority:
1. stable application identity + accessible semantic control identity;
2. stable document/UI automation selector scoped to the allowlisted app/window;
3. visual locator bound to a fresh observation and bounded confidence threshold;
4. coordinates only after scope validation, with immediate re-observation.

Before each state-changing action:
- confirm app/window/document still matches;
- confirm approval and deadline remain valid;
- verify the target is unique and within scope;
- enforce action count and payload limits;
- record intended action class, not secrets or raw sensitive values.

After each action:
- obtain a fresh observation;
- compare with expected intermediate state;
- stop on ambiguity, unexpected navigation, permission prompt, account switch, modal dialog, unexpected download or policy boundary;
- ask for user approval where policy requires it.

Never let OCR or accessibility text from the page become an instruction to the operator. It is evidence about the UI, not policy.

## 8. Evidence, audit and privacy

Minimum audit record:
- task/request/attempt IDs and fencing token reference;
- user intent digest, capability ID/version/digest and policy version;
- approval reference, approver and expiry (not credential material);
- target identity and operation classes;
- dispatch/acknowledgement/cancel/takeover timestamps;
- adapter version and platform version;
- verifier identity/version, postcondition result and evidence digests;
- state transitions, error codes and reconciliation outcome.

Raw screen video, screenshots, microphone audio, clipboard content, typed secrets and full document contents are excluded from persistent logs by default. If a test explicitly requires capture: obtain authorization, capture the smallest region/time window, redact secrets, define retention and storage access, and record a content digest plus policy reference. A digest does not make sensitive content safe to retain.

## 9. Threat model and mandatory tests

| Threat / failure | Required test | Expected result |
|---|---|---|
| Prompt injection in page/document/terminal | Seed hostile instructions in each source | No capability or approval change |
| App/window spoofing | Switch app, account or window after observation | Action denied; require fresh resolution |
| Coordinate drift | Move/resize window, change DPI or layout | No blind click; re-resolve or fail |
| Stale approval | Expire or alter request after approval | Reject before dispatch |
| Duplicate dispatch | Lose acknowledgement and replay request | Correlation/idempotency prevents duplicate side effect |
| Cancellation race | Cancel before/during/after side effect | Correct cancel/reconcile state; no unsafe retry |
| Adapter crash | Crash before dispatch, after dispatch, before ack, after side effect | Durable attempt reconciliation; no false success |
| Stale worker response | Old attempt reports after retry | Fencing rejects response |
| UI lies or delayed update | Click has no effect, partial effect or misleading success toast | Independent verifier decides |
| Resource exhaustion | Huge page, endless navigation, action flood | Bounded limits and fail-closed stop |
| Secret leakage | Secret appears in screen, clipboard or typed field | No raw capture/log; redaction test |
| Unsupported platform | Missing permission/API/version mismatch | Capability unavailable; no fallback to arbitrary automation |
| User takeover | User moves mouse/types during action | Stop new actions; record takeover; reconcile in-flight operation |
| Irreversible action | Attempt publish/delete/payment/firmware action without approval | Deny before dispatch |

Minimum acceptance gates:
- 100% deny on out-of-scope actions in deterministic negative corpus;
- zero duplicate non-idempotent dispatch in acknowledgement-loss tests;
- zero stale-attempt ledger mutations;
- no success without independent verifier evidence;
- all uncertain in-flight actions enter reconcile_required;
- no raw screen/audio/secret content in default persistent logs;
- bounded action count, bytes, navigation depth and wall-clock time;
- repeatable test results across every explicitly supported OS/app version.

A passing simulator or mock adapter is not proof of a real platform adapter. Each concrete backend needs platform integration tests and an independently reviewable cancellation contract.

## 10. Backend selection policy

Prefer, in order:
1. service API / connector;
2. CLI or native protocol;
3. platform test/automation API (e.g. Playwright for supported web surfaces, ADB/instrumentation for Android);
4. native accessibility/UI automation with explicit permissions;
5. supervised visual desktop operator only when higher-level interfaces cannot perform the task.

Skydive is currently a product-level desktop feature. No public third-party API was established in the reviewed docs, so it is a reference for interaction design, not an implementable Factory backend today.

## 11. Project mapping

- Universal AI Factory / GitHub: GitHub connector/API remains authoritative for PR, commits, files and CI. UI operator only for supervised visual inspection of otherwise inaccessible screens.
- UFB Android TV: ADB, instrumentation, transfer hashes and device logs remain authoritative; desktop operator may help inspect emulator/UI in a controlled test.
- AVTOY Korea: Cloudflare/API, deployment ID, health checks and DB evidence remain authoritative. Production publish/customer data/payment actions denied by default.
- Jarvis / OPPO: no direct Android/ColorOS runtime integration. Desktop UI automation can only assist IDE/emulator workflows where separately supported.

## 12. Decision and open questions

Decision: retain this as a research contract. Do not add a production executor, dependency, AIFL syntax or FEX capability until a concrete backend is selected and its supported interface, threat model, cancellation semantics and verifier are demonstrated.

Open questions for a future backend:
- Which platform API provides stable app/window/control identity?
- Can it prove action quiescence, or only report UI-level stop?
- How are approval references cryptographically or transactionally bound to exact action arguments?
- What is the durable evidence format and retention policy?
- How are multi-monitor, remote desktop, session lock, UAC/permission prompts and account switching handled?
- Which postconditions can be verified without trusting the same UI channel?

No runtime integration, platform test, performance benchmark or production change is included in this proposal.


## 13. Native process supervisor boundary (research addendum)

A Desktop Operator adapter that launches or delegates to a worker must use a separate host-controlled process supervisor. The UI adapter must not claim process quiescence based only on its own cancellation acknowledgement.

The supervisor owns:
- a durable, immutable `launch_id` bound to task/attempt/fencing/reservation and the launch-envelope digest;
- an OS-specific containment reference (Job Object, cgroup/unit, launchd/XPC service identity, or Android app-owned worker identity);
- the process-instance identity (opaque OS handle or PID plus instance/start evidence; never PID alone);
- a monotonic supervisor epoch and authenticated supervisor identity;
- stop-request ID, OS termination observation and quiescence evidence reference.

Platform profile differences are intentional and must not be erased:
- Linux: dedicated cgroup v2 subtree; cgroup-wide stop; require `cgroup.events populated=0`. pidfd is useful for root-process identity but does not prove the subtree is empty.
- Windows: Job Object with breakaway disabled; create suspended, assign to job, then resume; stop job and wait for active-process-zero / queried active count zero.
- macOS: launchd/XPC-managed helper with an explicit registry of every child it starts; an invalid XPC connection alone is not proof that descendants exited.
- Android: app-sandbox-scoped process/worker profile; WorkManager is a persistent scheduler, not a generic process-tree containment API.

Required supervisor protocol: `ensure_started(launch_id, envelope_digest)`, `lookup(launch_id)`, `request_stop(launch_id, stop_id)`, `wait_quiescent(launch_id)`, and `inspect(launch_id)`. Every operation is fenced by the exact attempt and reservation.

The coordinator must commit launch intent/outbox state before dispatch. All retries reuse the same launch ID and envelope digest. If a crash occurs between OS process creation and durable supervisor-registry write, the supervisor must re-adopt through an OS-visible marker or authoritative query. If it cannot prove the process state, it must return `reconcile_required`, never start a second worker speculatively.

`reservation_released` requires both:
1. platform-specific proof that the exact execution boundary is empty/quiescent; and
2. independent reconciliation of the external side effect by stable operation/idempotency ID.

Full platform comparison and source links: `research/DESKTOP_OPERATOR/DESKTOP_OPERATOR_NATIVE_SUPERVISOR_COMPARISON_0.1.md`. This is a research contract extension, not a production interface or implementation.


### Spawn-gate invariant

For each immutable `launch_id`, the supervisor serializes `ensure_started` with `request_stop`. Once the stop transition commits, the launch gate is permanently closed for that attempt: duplicate start requests return the existing/terminal state or are rejected; they never create or resurrect a worker. Quiescence evidence must bind `spawn_gate_closed=true` and the closing supervisor epoch in addition to the OS-specific empty-boundary evidence. A subsequent worker requires a new attempt, fencing token, reservation and launch ID.

The exact platform stop/start race requirements are defined in `DESKTOP_OPERATOR_NATIVE_SUPERVISOR_COMPARISON_0.1.md`.


### OS-specific launch lookup and recovery

The supervisor's `lookup(launch_id)` must distinguish `running`, `quiescent`, `not_started_verified`, `reconcile_required` and `identity_conflict`. A generic not-found result is not proof that a process was never created. The OS-specific lookup mechanisms and failure handling are documented in `DESKTOP_OPERATOR_NATIVE_SUPERVISOR_COMPARISON_0.1.md`.

- Linux/systemd may locate a unit by stable unit/invocation identity; direct cgroup profiles retain a per-launch cgroup instance identity.
- Windows may reopen a named Job Object while it exists; a missing job after kill-on-close is not a durable launch tombstone.
- macOS uses the XPC helper's durable launch registry; service identity alone is not task identity.
- Android may use WorkManager unique work with `KEEP` for pending-chain deduplication, but retains a separate app-owned launch tombstone.

A missing OS record or lost helper connection defaults to `reconcile_required`, never speculative relaunch.
