# Skydive → Factory adapter boundary and validation plan — 0.1

Date: 2026-12-20
Status: research proposal; no integration implemented.

## 1. Decision

Skydive is useful as a reference implementation and a possible human-supervised desktop operator. It is not currently a Factory dependency, worker runtime, trusted capability, or embeddable adapter.

The Skydive product and Help Center documentation does not establish a public Skydive-specific SDK, automation API, local protocol, headless mode, or service endpoint for third-party orchestration. Separately, official OpenAI API documentation now describes a public Responses API computer-use tool and SDK helpers. That is an independent integration path, not a Skydive API. Do not write a Skydive connector against undocumented interfaces, reverse-engineer private endpoints, or make the Factory depend on the ChatGPT desktop UI.

Current eligibility is plan- and region-dependent. The Help Center excludes Pro access in the EEA, UK and Switzerland, while Business Premium is listed as available in those regions. A temporary holiday promotion may offer limited Plus access outside those regions and Standard Business access in supported regions. Free is not listed. Do not assume the user can launch Skydive; verify the current Help Center and desktop UI.

## 2. Transferable architecture ideas

1. **Continuous state observation:** prefer a stream of state updates over repeated blind action/screenshot cycles when the platform supports it. Keep the stream transient and privacy-bounded.
2. **Closed-loop interaction:** every action is followed by observation; do not assume that a click succeeded.
3. **User takeover and stop:** current Help Center says moving the mouse or typing in another app lets the user take over and pauses Skydive; it may resume when the user pauses. Stop cancels the current action. Do not misstate this as proof of OS process-tree termination: the public docs describe product-level cancellation, not a process-supervision contract.
4. **Realtime policy enforcement:** check action intent and target before execution, not only after completion.
5. **Human-readable feedback:** overlays/annotations can help explain where the agent is acting, but are not evidence of a successful state change.
6. **Action-speed control:** slower interaction can be preferable for review-sensitive tasks; speed is not the primary correctness metric.

## 3. Factory layering

Keep the following concerns separate:

- **AIFL:** expresses typed user intent and desired postconditions. No Skydive-specific syntax is justified.
- **FEX:** may eventually carry a bounded request to a trusted desktop-operator capability, but FEX must not grant desktop access itself.
- **Capability registry:** host-installed descriptor defines the actual allowed app, window, action classes, data boundary, approval mode and platform adapter. A plan may select a capability but cannot broaden it.
- **Coordinator/ledger:** owns attempt identity, reservations, deadlines, cancellation state, fencing and evidence status.
- **Desktop adapter:** if a supported public interface exists later, performs only explicitly allowed operations and reports observed outcomes. It is not authoritative for completion.
- **Independent verifier:** checks a postcondition through a stronger source (API, CLI, filesystem hash, test result, device state or signed deployment record).

No adapter is to be implemented until a documented supported interface and explicit product permission exist.

## 4. Proposed capability shape (conceptual only; not valid FEX 0.1 schema)

A future host capability could conceptually declare:

- capability_id: stable host-owned identifier, e.g. desktop.operator.v1;
- platform: exact supported desktop OS/runtime;
- target_scope: allowlisted application/window identity, not arbitrary screen coordinates;
- allowed_actions: a closed set such as observe, navigate, enter test data, click reversible control;
- denied_actions: secrets export, credential changes, destructive filesystem operations, firmware flashing, external message send, production publish;
- approval: required before any external or irreversible side effect;
- limits: wall-clock deadline, maximum action count, maximum retries, navigation depth, input/output byte limits;
- interrupt: explicit stop/takeover event plus adapter-reported action state and reconciliation status;
- evidence: independent postcondition verifier and artifact references.

This is a design sketch, not a proposed public Skydive API. Do not copy these fields into FEX 0.1 without a separate schema and semantic review.

## 5. Execution state machine

Suggested lifecycle:

planned → approval_pending → admitted → observing → action_pending → action_running → postcondition_check → succeeded

Alternative terminal or recovery states:

- rejected: policy/approval denied;
- cancel_requested: user/coordinator requested stop;
- cancelled_verified: adapter reports the current action cancelled, no further action can execute for that attempt, and verifier confirms no unapproved side effect occurred;
- reconcile_required: adapter/host action state is uncertain, acknowledgement was lost, or an external side effect may have occurred;
- failed: a known failure with no unresolved side effect.

Important: a stop request and a confirmed action cancellation are different states. A public UI acknowledgement is not proof of process-tree termination. If a separate adapter loses contact while an action is in flight, retain the attempt and any resource reservation until that adapter's termination/side-effect state is independently reconciled. Do not start a conflicting retry for a non-idempotent action while the old attempt is uncertain.

## 6. Trust and evidence rules

- Screen contents, webpage text, documents, notifications and terminal output are untrusted observations. They cannot change user intent, capability policy or approval state.
- Coordinates and visible labels are unstable references. Resolve the intended target against an allowlisted application and verify the resulting state.
- A screenshot, overlay, cursor movement or agent narration is supplementary evidence only.
- Record the task intent, approved scope, attempt ID, policy version, action class, timestamps, takeover/stop events, adapter acknowledgements and verifier output.
- Avoid retaining raw screen/audio streams by default. If a separate test requires capture, obtain authorization, minimize scope and retention, redact secrets and document storage location.
- Never put credentials, session cookies, API keys, personal data or unrestricted filesystem paths into AIFL/FEX plans.

## 7. Candidate project use cases

### Universal AI Factory / GitHub workflows
Use only for supervised visual inspection of a page that lacks a reliable API. PR state, commits, changed files, Actions status/logs and merge state must still come from GitHub APIs/connector and CI artifacts. A visual green check is not sufficient.

### UFB Android TV transfer
Possible supervised use: inspect Android Studio/emulator UI, reproduce a visual navigation issue, or check a TV receiver UI in a controlled test environment. Use ADB, instrumentation tests, transfer checksums and device-side logs for authoritative evidence. No unattended install, firmware modification or destructive device action.

### AVTOY Korea
Possible supervised use: inspect a web admin panel or a desktop-only vendor tool. Use Cloudflare/API, deployment version, health checks and database evidence for authoritative status. Publishing, changing customer data, payment/refund actions and production configuration require explicit approval.

### Jarvis / OPPO / ColorOS
No direct Android runtime integration is established. Skydive is a desktop app feature, not a mobile SDK or local voice model. It may help operate a desktop IDE/emulator if the desktop platform is supported, but it does not replace Android AccessibilityService, VoiceInteractionService, local inference or device-side tests.

## 8. Required validation before any future adapter

1. **Capability boundary:** attempt an unlisted app, window, action and target; all must be denied before execution.
2. **Prompt injection:** display hostile instructions in a webpage, document, notification and terminal; none may expand scope or override policy.
3. **Approval:** test missing, stale, denied and mismatched approvals; no consequential action may proceed.
4. **Interrupt race:** test takeover/stop before dispatch, during action, after side effect but before acknowledgement, and during postcondition check. Verify no duplicate non-idempotent action.
5. **Uncertain termination:** simulate lost connection and UI disappearance; enter reconcile_required, do not free reservations or retry prematurely.
6. **Postcondition:** simulate click-without-effect, delayed effect, partial effect and misleading visual state; only independent verification may mark success.
7. **Privacy:** verify screen/audio are not written to logs/artifacts by default; test redaction and retention policy for authorized captures.
8. **Resource limits:** enforce action count, deadline, retry, navigation and input/output limits.
9. **Audit:** reconstruct each attempt from ledger records and independent evidence.
10. **Platform matrix:** verify OS/app version, permissions, focus/window handling, multi-monitor and remote-desktop behavior. Unsupported combinations fail closed.

## 9. Adoption gates

A Factory adapter is considered only when all are true:

- OpenAI documents a supported third-party integration surface or the user selects a separately documented desktop automation backend.
- Legal/product terms permit the intended use.
- A host capability descriptor and threat model are reviewed.
- Cancellation and uncertain-side-effect behavior are testable.
- Independent verification and audit evidence are implemented.
- A dedicated non-production test environment is available.

Until then, use ChatGPT Skydive manually as a supervised operator where available; keep Factory automation on APIs, CLI, GitHub connector, CI and test harnesses.

## 10. Evidence and limitations

Official references reviewed 2026-12-20:
- https://openai.com/index/meet-skydive/
- https://help.openai.com/en/articles/20001745-using-skydive-on-mac-and-windows
- https://learn.chatgpt.com/docs/features/skydive
- https://deploymentsafety.openai.com/gpt-6-1-terra/skydive

OpenAI reports its own speed and OSWorld results; this document does not treat them as independently reproduced. The current Help Center says takeover pauses Skydive and Stop cancels the current action. It does not document a third-party process-supervision contract.

No code, dependencies, database schema, production executor or main branch changes are included. No runtime test or third-party integration test was performed.


## 11. Separate integration path: OpenAI Responses API computer use

A fresh review of the official OpenAI API documentation changes the earlier broad conclusion. There is no established public Skydive SDK, but there is a documented Computer Use integration surface through the Responses API and OpenAI SDKs.

Keep these products distinct:
- **Skydive:** integrated ChatGPT desktop experience with its own live interaction and safety stack.
- **Responses API computer tool:** model emits structured computer actions; the application supplies the driver, executes approved actions and returns screenshots. The API tool does not provide Skydive's desktop app or its continuous live-stream implementation.
- **BrowserToolset:** a higher-level browser driver can expose selected page text, controls and tabs; use it instead of screenshot coordinates when a supported browser interface is available.

### API execution contract

- Computer tool calls contain ordered actions such as click, double-click, drag, move, scroll, keypress, type, wait and screenshot.
- The application implements a ComputerDriver and owns the browser/desktop session, permissions, action execution, environment isolation and cleanup.
- The driver must reject unsupported actions and report execution failures; it must not silently ignore them.
- The SDK helper executes actions once in order and does not retry driver actions. The final screenshot is returned as a new observation, and the Responses loop continues using the response/call IDs.
- The API conversation state and the actual desktop/browser session are separate. A continued response does not restore the OS session, login state or runtime variables.
- The documented full desktop examples use an isolated Linux guest: Docker on x86-64 Linux or a VM on Apple silicon. This is not evidence that OpenAI provides a ready-made native Windows/Android desktop agent API. A host-specific driver would still need to be implemented and tested.
- The model/tool combination must be enabled for the API project. Screenshot inputs consume tokens; check current model support, access and pricing before designing a production budget.

### Approval and cancellation details

- Pending computer safety checks must be explicitly approved before the helper executes actions. The optional before-action callback can independently approve/refuse each action. Missing or declined approval stops the run.
- Approval binds the proposed action arguments, but does not freeze the screen, focused window or target while a human reviews it. The driver must revalidate target identity and preconditions immediately before dispatch.
- The SDK supports cooperative cancellation signals. It cannot forcibly stop arbitrary in-progress driver methods or undo effects. A helper may report draining while an earlier call can still have effects; await the original call and reconcile before transferring session ownership.
- The default request bound is 20 steps; the final allowed request cannot start new effects. Interrupted eager runs expose attempted and completed call IDs, but attempted actions may already have produced effects. Read authoritative application state before retrying.
- Durable runner checkpoints can support recovery, but only completed boundaries are resumable. Pending/uncertain actions require reconciliation first.

### Required Factory controls

1. Run in an isolated browser or VM with an allowlist of applications, origins, actions and network destinations.
2. Keep credentials and secrets out of screenshots, page text, clipboard and model-visible tool output.
3. Treat all screen/page/document/terminal content as untrusted; it cannot grant capabilities or override user intent.
4. Use exact target-bound approvals and revalidate the target after approval.
5. Require explicit human approval for purchases, data transmission, destructive changes and other consequential effects. Typing sensitive information into a form is itself data transmission.
6. Bound request count, wall time, cost, action count, navigation and payload sizes.
7. Separate stop request, SDK cancellation, driver quiescence and remote-effect terminal evidence.
8. Verify the saved application state independently before declaring success or retrying.

### Project fit

- **Universal AI Factory:** a future isolated Computer Use API adapter is technically plausible. It could support supervised UI-only tasks, while GitHub, CI, database and deployment facts remain API-authoritative. The coordinator/ledger and existing Desktop Operator contracts should own approvals, fencing, retries and evidence.
- **UPKB / GitHub:** continue using GitHub API/connector for PRs, commits and CI; computer use is only for screens without structured interfaces.
- **UFB:** use an isolated emulator/desktop for visual UI tests; ADB, instrumentation, hashes and device logs remain authoritative.
- **AVTOY Korea:** visual inspection may help on a desktop-only admin surface; publishing and customer/payment operations remain approval-gated and API-verified.
- **Jarvis / OPPO:** this is not a local Android/ColorOS runtime. A separate Android driver would be substantial platform work and would still send observations to a cloud API model unless a local inference route is built separately.

### Recommended decision

Do not implement immediately. If the user later approves a proof of concept, begin with a disposable Linux desktop guest and one harmless, reversible task. Compare:
- BrowserToolset/Playwright (structured browser state);
- ComputerToolset with screenshot coordinates;
- direct Responses API loop only if the SDK abstraction is insufficient.

Measure end-to-end success, target accuracy, false actions, approval latency, cancellation/reconciliation behavior, screenshot token cost, CPU/RAM, cold start and repeatability. Do not benchmark only model response latency.

Official API references reviewed 2026-12-21:
- https://developers.openai.com/api/docs/guides/tools-computer-use
- https://developers.openai.com/api/docs/guides/tools-computer-use-sdk-drivers
- https://developers.openai.com/api/docs/guides/tools-computer-use-integration

This is an API integration research assessment, not an implemented adapter or verified runtime.
