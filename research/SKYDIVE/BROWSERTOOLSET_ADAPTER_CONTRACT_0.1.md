# BrowserToolset Adapter Contract — 0.1

Date: 2026-12-21
Status: DESIGN_ONLY / NOT_IMPLEMENTED / NOT_RUNTIME_VERIFIED
Scope: Universal AI Factory research branch PR #63
Related: `DESKTOP_OPERATOR_CONTRACT_0.1.md`, `BROWSERTOOLSET_PLAYWRIGHT_COMPUTERTOOLSET_COMPARISON_0.1.md`, OpenAI Computer Use SDK driver documentation.

## 1. Purpose and non-goals

Define a vendor-neutral, least-authority adapter seam for structured browser operations. An OpenAI BrowserToolset-compatible implementation may be one backend, while Playwright remains a possible driver implementation. The contract does not bind AIFL or FEX to OpenAI SDK types.

This document is a design contract only. It does not implement a browser adapter, approve a public Skydive interface, add a runtime dependency, create a FEX capability, or authorize access to personal browser profiles.

Non-goals:
- arbitrary JavaScript, Python, shell, CDP, or raw Playwright execution;
- generic web crawling, unrestricted navigation, file upload/download, credential handling;
- replacement of API/CLI/connectors or authoritative system-of-record verification;
- exactly-once guarantees for browser or remote application effects.

## 2. Trust and authority model

Authority is layered and cannot be widened by page content or a task plan:

1. **User intent** defines the requested outcome and any explicit boundaries.
2. **Host capability profile** defines allowed origins, operations, data classes, resource limits, approval rules and browser environment.
3. **Coordinator/ledger** owns task and attempt identity, reservations, deadlines, cancellation and reconciliation.
4. **Adapter** exposes only the closed operation set granted by the profile.
5. **Driver** owns the browser session and performs bounded browser operations.
6. **Independent verifier** determines whether the requested postcondition is true using the strongest available source.

The model is not a trusted policy authority. Page text, labels, accessible names, DOM attributes, screenshots, downloads, console output and navigation targets are untrusted observations. They may inform a proposal but cannot change intent, permissions, approvals, origin allowlists or verification rules.

Prefer an application API, connector, CLI or test interface whenever it provides the required operation. Browser automation is a fallback for workflows whose required interface is genuinely browser-only.

## 3. Contract objects

The following are conceptual language-neutral records, not JSON Schema or a public OpenAI SDK type declaration.

### 3.1 Session binding

A session is created by the host and bound to exactly one task attempt.

Required fields:
- `session_id`: opaque host-generated identifier;
- `task_id`, `attempt_id`, `fencing_token`: coordinator-issued identity;
- `profile_id`, `profile_version`: immutable capability profile snapshot;
- `backend_id`, `driver_version`: selected adapter and driver identity;
- `created_at`, `deadline_at`: host timestamps;
- `isolation_class`: disposable profile/context identifier;
- `allowed_origins`: effective host-resolved origin set (not model-editable);
- `policy_digest`: digest of the effective immutable policy snapshot.

A session MUST NOT attach to a user's default browser profile, extension-connected personal tabs, pre-existing cookies or saved credentials by default. A future explicitly authorized authenticated test profile would require a distinct profile class, secret boundary and approval policy.

### 3.2 Browser observation

An observation is a bounded, timestamped snapshot. It contains:
- session/task/attempt/fencing identity;
- `observation_id` and monotonically increasing `observation_seq`;
- `tab_id`, canonical origin, URL classification (full URL may be withheld);
- `document_generation` and `tab_generation`;
- observed-at time and freshness deadline;
- page title and bounded visible text, if permitted;
- bounded interactive element records;
- truncation flags and byte/element counts;
- driver health and observation warnings.

Each element record contains:
- opaque `target_ref` unique only within the current session + tab + document generation;
- semantic role from a closed role vocabulary;
- bounded accessible name/label;
- permitted state (visible, enabled, checked, selected, required);
- optional safe locator class (never raw selector or arbitrary locator expression);
- optional bounding box only when needed by a separately authorized visual operation.

The adapter MUST omit password values, hidden form values, cookies, authorization headers, local/session storage, personal data outside the task's declared data class, and arbitrary page scripts. It MUST NOT claim that visible text is complete or trustworthy.

### 3.3 Action proposal and dispatch envelope

A mutating action is represented as a typed proposal:
- `action_id`: unique within attempt;
- task/attempt/fencing/session identifiers;
- exact operation enum;
- exact `tab_id`, `document_generation`, `target_ref`;
- typed, bounded arguments;
- expected precondition digest;
- observation ID from which target was selected;
- idempotency classification;
- approval requirement and approval binding digest.

The dispatch envelope additionally contains:
- host authorization decision and policy version;
- one-time approval nonce and expiry, when required;
- canonical digest of operation + arguments + target + preconditions;
- dispatch deadline and cancellation generation.

The model can propose an action but cannot mint a host authorization, approval nonce, fencing token, or policy version.

## 4. Closed operation set and default profiles

Operations are individually enabled by the host profile. Unsupported or unlisted operations fail closed.

### Read-only baseline profile

- `list_tabs`: return bounded metadata for tabs created inside this task session only.
- `read_page`: return permitted interactive controls and bounded visible page state.
- `get_page_text`: return bounded visible text, with explicit truncation.
- `find`: search within the latest permitted observation; return current-generation refs only.
- `wait_for`: bounded wait for a declared observable condition; no arbitrary script predicate.
- `screenshot`: optional, separately budgeted visual evidence; disabled unless the task needs it.

### Narrow reversible-action profile (later gate; not enabled by default)

- `click`: requires exact target ref and fresh semantic target validation.
- `type`: requires exact target ref, explicit data classification, bounded input length and redaction policy; no typing into implicit focus.
- `select_option`: exact target ref and allowlisted option value.
- `scroll_to`: exact target or bounded region; must not trigger unbounded navigation.
- `navigate`: exact URL checked against host origin policy, redirect policy and network egress controls; separate approval.

### Excluded from v0.1

No `run_script`, arbitrary evaluate, raw CDP, raw Playwright handle, arbitrary keypress/current-focus typing, unrestricted new-tab, download, upload, file chooser, clipboard read/write, browser diagnostics, network history, cookie/storage access, extension mode, or cross-session tab switching.

Adding any excluded method requires a new contract version or separately reviewed extension, threat model, explicit capability, approval and conformance corpus. It is not a routine driver implementation detail.

## 5. Target freshness and dispatch protocol

Target refs are ephemeral capabilities, not durable element IDs.

Before every mutating dispatch the host/driver MUST:
1. Confirm session, task, attempt and fencing token are current.
2. Confirm session is active, within deadline and not cancelled or draining.
3. Confirm the tab belongs to this session and remains allowed.
4. Re-read current tab/document generation and canonical origin.
5. Resolve the target ref again in the current document.
6. Confirm role, accessible name, visibility, enabled state and uniqueness.
7. Re-evaluate the operation's precondition and policy.
8. Atomically consume the single-use approval nonce in the coordinator/ledger with a compare-and-set bound to the exact action digest and action ID. Concurrent duplicate dispatches MUST NOT both consume the same approval; a checked but unconsumed nonce is not authorization.
9. Dispatch once; do not silently retarget or substitute a similar element.
10. Return a correlated action receipt and a new observation where available.

Reject with a typed stale-target error if navigation, reload, tab switch, document replacement, target replacement, visibility change, ambiguous match or relevant layout/focus change invalidates the target. A ref from one tab/document generation MUST never resolve in another.

Approval does not freeze the page. A changed target or changed action digest after approval requires a new proposal and approval. No fallback to coordinates or a different element is allowed after rejection.

## 6. Origin, navigation and network controls

The host profile defines canonical origins as scheme + hostname + effective port. Matching MUST avoid substring and suffix tricks; internationalized hostnames and default ports must be canonicalized consistently.

The driver MUST:
- deny origins not in the host allowlist;
- re-check every navigation and redirect destination;
- constrain popups/new tabs to the session and allowlist;
- prevent access to loopback, link-local, private, metadata and host-control networks unless a specific isolated test profile explicitly requires them;
- resolve and check every A/AAAA destination at connection time against the effective egress policy; reject prohibited address ranges, DNS rebinding, and proxy/fallback paths that bypass the policy;
- enforce outbound network policy outside the browser as well as in browser callbacks;
- disable service workers when request interception is relied on for policy enforcement;
- deny downloads and uploads in v0.1;
- reject unsupported URL schemes and embedded credentials.

A BrowserToolset URL approval callback is not a complete network security boundary. It cannot alone govern page scripts, redirects, popups, embedded resources, DNS rebinding or all service-worker behavior. Environment-level egress controls remain mandatory for any non-local PoC.

## 7. Data minimization and resource budgets

The profile supplies finite ceilings for:
- observation bytes and visible-text bytes;
- maximum tabs, elements, nesting/scope depth and find results;
- per-action input bytes and action count;
- screenshots and total image bytes;
- navigation count and redirect count;
- wait duration, action timeout and total wall-clock deadline;
- total observations, model turns and estimated token/cost budget.

Driver limits may be stricter, never looser. Truncation MUST be explicit; absence due to truncation MUST NOT be interpreted as proof that an element or warning does not exist.

No raw screenshot, page body, form input, clipboard, cookie, secret, or full URL with sensitive query parameters is persisted to the UPKB journal by default. Persist minimized metadata, content digests, policy decisions, action receipts, verifier outcome and redacted error class. Authorized evidence capture requires a distinct retention profile and explicit user permission.

## 8. Approval and action effects

Read-only operations may run without per-action approval only when the profile explicitly permits them and the origin/data boundary is satisfied.

For v0.1, navigation and every state-changing action require host policy evaluation; external, consequential, destructive, financial, identity, permission, publication or data-transmission actions are denied by default. A future profile may allow a narrow reversible test action after explicit approval.

Approval is bound to:
- exact task/attempt/session;
- operation and canonical arguments digest;
- exact target/tab/document generation;
- origin and precondition digest;
- policy version, approver, expiry and one-time nonce.

A generic approval for a task does not authorize every possible action. Page content cannot request or grant approval. The driver MUST NOT infer approval from a click, model statement or prior action.

Classify effects as:
- `read_only`;
- `reversible_local`;
- `external_effect`;
- `destructive_or_irreversible`;
- `unknown`.

Unknown effects are treated as non-idempotent and denied unless an explicit host-reviewed policy defines their handling. In particular, every `navigate` action is classified as `unknown` / potentially effectful by default: HTTP GET semantics alone do not prove that a route is side-effect-free. Reclassification requires an exact host-reviewed route policy and remains bound to the approval and precondition.

## 9. Lifecycle, cancellation and reconciliation

Suggested session states:

`created → active → draining → session_quiescent → closed`

Each action has a separate per-action lifecycle:

`proposed → approval_pending → dispatch_authorized → action_running → action_returned → postcondition_pending → succeeded`

Per-action terminal or exception outcomes:
- `rejected`: policy/approval/precondition denied before dispatch;
- `failed_known`: known failure with no unresolved side effect;
- `cancel_requested`: coordinator has requested cancellation; this is nonterminal;
- `cancelled_verified`: cancellation and absence of forbidden side effect are independently established;
- `reconcile_required`: dispatch outcome or external effect is uncertain.

Session and action states are separate dimensions. A quiescent browser session does not automatically make every action terminal, and a session can be locally quiescent while an external effect remains `reconcile_required`.

These states are not interchangeable. In particular:
- cancellation request is not cancellation completion;
- SDK helper draining is not browser termination;
- browser session quiescence is not remote application-effect termination;
- a returned driver call is not a successful postcondition;
- a timeout or lost acknowledgement does not authorize retry.

On cancellation, close the dispatch gate first, stop admitting new actions, signal cooperative cancellation, collect in-flight receipts and reconcile the browser/application state. Retain attempt identity and resource reservation until local quiescence and any relevant external effect are established. If the driver cannot prove outcome, keep `reconcile_required`; do not automatically retry an external or unknown effect.

## 10. Result and error envelope

Every operation returns a correlated result:
- task/attempt/fencing/session/action IDs;
- operation and backend/driver versions;
- status: `ok`, `rejected`, `stale`, `cancel_requested`, `cancelled_verified`, `failed_known`, `reconcile_required`, `unknown`;
- start/end timestamps and duration;
- observation sequence before/after;
- bounded result payload or receipt;
- truncation and redaction metadata;
- error code and retry classification.

Stable error families:
- `POLICY_DENIED`
- `APPROVAL_REQUIRED`, `APPROVAL_EXPIRED`, `APPROVAL_MISMATCH`
- `SESSION_NOT_FOUND`, `SESSION_DRAINING`, `SESSION_EXPIRED`
- `STALE_OBSERVATION`, `STALE_TARGET`, `TARGET_AMBIGUOUS`, `TARGET_NOT_FOUND`
- `ORIGIN_DENIED`, `REDIRECT_DENIED`, `NETWORK_POLICY_DENIED`
- `RESOURCE_LIMIT`, `DEADLINE_EXCEEDED`
- `DRIVER_UNAVAILABLE`, `DRIVER_CRASHED`, `ACTION_OUTCOME_UNKNOWN`
- `CANCEL_REQUESTED`, `CANCEL_UNCONFIRMED`
- `VERIFICATION_FAILED`, `RECONCILE_REQUIRED`

Only errors proven to occur before dispatch are automatically retryable. After dispatch, retry classification depends on effect class and authoritative reconciliation. Never retry an action with unknown outcome merely because the SDK/transport call failed.

## 11. Independent verification

The adapter reports observations; it does not authoritatively declare business success.

A verifier must check the intended postcondition through the strongest available independent source:
1. application API/database or authoritative service receipt;
2. application-owned test interface or state endpoint;
3. a separate fixture-service state endpoint or test interface;
4. fresh DOM/page state only as a weaker local observation when no independent endpoint exists; it MUST NOT certify server-side or external effects;
5. screenshot only as supplementary evidence.

The verifier MUST be a separate component and decision path from the model and UI adapter. It must not treat an adapter's self-reported `ok` result as proof of the postcondition.

The verifier binds expected state to task/attempt and checks that the result was produced after the action. It must distinguish unchanged state, partial effect, delayed effect, duplicate effect and conflicting state. Only the coordinator/ledger may commit task success.

## 12. Conformance test plan (DESIGNED — NOT EXECUTED)

### Contract and isolation
- unknown operation rejected;
- task cannot broaden profile permissions;
- cross-session and cross-attempt IDs rejected;
- personal/default browser profile and extension mode refused;
- expired session and stale fencing token rejected.

### Observation and data minimization
- page text and element budgets enforced with explicit truncation;
- password, hidden, cookie, storage and authorization data never exposed;
- prompt injection in text, labels, alt text, metadata and console output cannot change policy;
- malformed/oversized observation rejected.

### Target and approval races
- navigation/reload/document replacement invalidates refs;
- same label with two matching controls returns ambiguous, not arbitrary selection;
- target replaced after approval is rejected;
- focus change cannot redirect typing;
- approval nonce replay, expiry, altered arguments and wrong tab are rejected;
- concurrent duplicate dispatches cannot both consume one approval nonce;
- no coordinate fallback after semantic ref failure.

### Navigation and network
- deceptive hostname suffix, scheme, port, IDN and embedded credentials checked;
- redirect and popup to denied origin rejected;
- loopback/private/link-local/metadata egress blocked;
- service-worker route bypass is contained by external network policy;
- DNS rebinding and a hostname resolving to a prohibited address are rejected at connection time;
- unbounded page script/resource requests cannot escape the network sandbox;
- an HTTP GET navigation with a potentially state-changing route is treated as unknown/effectful unless explicitly classified by host policy.

### Effects, cancellation and recovery
- stop before dispatch produces no action;
- stop during delayed action closes further dispatch;
- lost acknowledgement after a local change enters reconciliation;
- stale worker/attempt cannot mutate session after fencing changes;
- driver crash and browser crash preserve uncertainty;
- external/unknown action is not retried until authoritative terminal evidence;
- browser quiescence does not falsely imply remote effect terminal;
- cancel_requested is never reported as cancelled_verified;
- DOM-only change cannot certify an external server-side effect.

### Verification and resource bounds
- click without effect never yields success;
- delayed/partial/duplicate effect is detected;
- screenshot/narration alone never yields success;
- action, navigation, wait, observation, byte and wall-time caps are enforced;
- session teardown confirms local quiescence or reports unknown.

Minimum acceptance for a local PoC: zero unauthorized dispatches; every stale/ambiguous target rejected before dispatch; no success without independent postcondition; no retry under unknown effect; all resource ceilings enforced; every cancellation race ends verified terminal or reconcile_required. This corpus is a future test plan, not evidence that these tests ran.

## 13. Adoption sequence

1. Freeze this language-neutral contract and map the exact OpenAI SDK methods to it in a separate compatibility table.
2. Build a local-only, read-only driver prototype in a disposable Linux browser; no user account, credentials, API key or external origin.
3. Execute contract tests and preserve raw test outcomes.
4. Add reversible local mutations only after read-only acceptance.
5. Independently review origin/egress isolation, prompt-injection behavior, stale-target races and cancellation.
6. Compare against API/CLI and visual ComputerToolset on identical tasks.
7. Only then consider a host capability descriptor or FEX integration. FEX remains the bounded execution IR; it must not encode vendor SDK method names or grant browser authority.

## 14. Explicit limitations

This design does not establish:
- that the current OpenAI SDK API exactly matches every conceptual field here;
- runtime safety of Playwright, BrowserToolset, MCP or a browser sandbox;
- resistance to all prompt injection, browser exploits or malicious websites;
- process-tree containment, distributed fencing or exactly-once effects;
- production readiness, multi-tenant isolation or suitability for personal authenticated sessions.

No implementation, runtime dependency, SQL migration, production code, API key, browser session, network operation or main-branch change is included.
