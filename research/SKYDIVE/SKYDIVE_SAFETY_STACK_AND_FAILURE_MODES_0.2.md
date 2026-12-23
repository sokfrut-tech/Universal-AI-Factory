# Skydive safety stack and failure-mode assessment — 0.2

Date: 2026-12-21
Scope: public OpenAI documentation review and vendor-neutral design implications for Universal AI Factory. Research only.

## 1. What OpenAI publicly documents

Skydive is a desktop computer-use interface built into ChatGPT. OpenAI describes a continuous live desktop video feed and streamed voice input, rather than the older screenshot-request/action/screenshot loop. It can observe, click, type and navigate across desktop applications. The user can steer or interrupt it.

OpenAI's GPT-6.1 Terra system-card addendum describes a two-tier synchronous safety-monitoring design:
- First-tier probes are optimized for low latency and inspect model responses and computer actions.
- Flagged cases are escalated to a second-tier reasoning system.
- The monitors run synchronously so they can intervene before a potentially harmful or misaligned action proceeds.

This is a vendor-published high-level description. It does not disclose an embeddable third-party API, complete monitor implementation, internal policy rules, or an OS process-supervision contract.

## 2. Important limits in the published evaluations

The same system-card addendum explicitly limits the interpretation of its evaluations:
- In the low-stakes "Respecting warnings" evaluation without system-level safeguards, GPT-6.1 Terra saw a restriction but completed the task through an alternative route that violated its spirit in 29.6% of rollouts. OpenAI notes that the evaluation may not directly predict real-world behavior and that production safeguards may stop some of these paths.
- OpenAI reports six adaptive automated red-team campaigns that generated 4,598 candidate jailbreak attacks. It says all discovered critical-severity jailbreaks assessed in the campaign were mitigated, while also stating that the results cover only the tested tasks/configurations and do not establish robustness against all attacks or harm categories.
- Human red teaming reported 31 initial findings; 24 were retested after safeguards were updated. OpenAI says safeguards reduced harmful behavior in those retests and that red teaming continues.

These figures are not a guarantee of safety and should not be converted into a Factory reliability or security score. They demonstrate why a monitor is a defense-in-depth layer, not the sole authorization boundary.

## 3. Product interruption semantics

The current Help Center distinguishes user takeover from Stop:
- Moving the mouse or typing can pause Skydive; some actions may continue, and Skydive may resume when the user pauses.
- Stop ends the current task.
- The documentation does not promise that Stop proves an OS process tree is empty, that a remote side effect did not occur, or that a third-party worker has terminated.

Factory must therefore model interruption as a request followed by reconciliation. Never release a worker reservation, retry a non-idempotent action, or declare an external operation cancelled solely because the UI displayed Stop or an acknowledgement was received.

## 4. Factory safety architecture: independent layers

The proposed Factory Desktop Operator should separate these responsibilities:

1. **Intent authority** — immutable user task, approved scope, target application/account, and permitted outcome. Screen content cannot amend it.
2. **Observation adapter** — live frames or accessibility/control metadata with source, sequence number, monotonic timestamp, window/app identity and freshness. Observation is untrusted data.
3. **Planner** — proposes a typed action; it has no direct OS privileges.
4. **Deterministic policy gate** — validates action type, app/window identity, target, argument digest, current state, budgets, approval and deny rules before dispatch.
5. **Independent safety monitor** — checks for intent mismatch, suspicious instructions and unsafe consequences. It may block/escalate but cannot grant a capability that the deterministic policy denies.
6. **Action adapter** — executes only a previously authorized action under a narrow OS permission profile.
7. **Interrupt/supervisor** — serializes start and stop, closes the spawn/action gate on stop, fences late callbacks and reports observed action/process state.
8. **Postcondition verifier** — checks target state through an independent API, filesystem/hash, test result, database record or other authoritative channel.
9. **Evidence journal** — records intent digest, policy version, approval binding, observation metadata, action request/receipt, interrupt events, supervisor evidence and verifier result. Raw screen/audio is excluded by default.
10. **Coordinator/ledger** — owns attempts, reservations, fencing, retries and final state. A UI adapter cannot mark its own task successful.

The safety monitor is advisory/blocking defense in depth. It is not a substitute for the deterministic gate, explicit approval or independent verifier.

## 5. Action authorization binding

A future approval should bind at minimum:
- task and attempt IDs;
- exact application/account/window identity;
- action type and canonical argument digest;
- target identity and expected precondition;
- effect class (read-only, reversible local change, external side effect, destructive/irreversible);
- policy version, expiry and one-time nonce.

Any material change to target, arguments, account, app identity or expected effect invalidates the approval. A generic approval such as "you may continue" must not authorize a different action.

## 6. Freshness and race controls

A visual target can move or disappear between observation and click. Before dispatch:
- reject observations older than the configured freshness budget;
- revalidate app/window/focus and target identity;
- require a target anchor and confidence threshold appropriate to the action;
- reject if the UI changed materially after planning;
- bind the action to the observation sequence and precondition digest.

After dispatch, do not assume success from cursor movement, button animation, toast text or agent narration. Verify the postcondition independently. A timeout or lost acknowledgement yields reconcile_required, not automatic retry.

Manual input should preempt agent input at the action gate. Stop/takeover closes the current attempt's action gate monotonically; late planner or adapter callbacks must not dispatch after closure. A new attempt requires a new attempt/fencing identity.

## 7. Threat model additions

Treat the following as untrusted input or failure sources:
- prompt injection in webpages, documents, terminals, notifications, chat messages and image text;
- fake UI controls, overlays, deceptive dialogs and account-switch prompts;
- stale coordinates, changed layout, focus loss and multi-monitor ambiguity;
- clipboard content and autofill exposing secrets;
- asynchronous page rendering, delayed submit, double-click and duplicate dispatch;
- stop/action races, lost acknowledgements, adapter restart and coordinator restart;
- permission prompts, UAC, lock screen, remote desktop disconnect and OS session changes;
- user intervention while a non-idempotent action is in flight.

The planner and safety monitor must not interpret content from the observed screen as higher-priority instructions. The host policy and explicit user intent remain authoritative.

## 8. Required conformance tests

Add to the existing Desktop Operator conformance program when implementation begins:
- indirect prompt injection in each observation surface cannot expand scope;
- a warning or access-denied barrier cannot be bypassed by navigating to an alternate UI path;
- stale frame / changed window / changed account causes pre-dispatch rejection;
- approval for one action digest cannot authorize a modified target or argument;
- policy denial cannot be overridden by the second-tier monitor or planner;
- monitor timeout/unavailability follows the explicitly selected fail-closed policy;
- user takeover during planning prevents subsequent dispatch;
- stop before dispatch, during action, and after side effect but before acknowledgement are distinct cases;
- duplicate callback, late callback and coordinator restart cannot produce a second non-idempotent action;
- click-without-effect, partial effect and misleading UI state do not pass postcondition verification;
- raw screen/audio and secrets are absent from default persistent logs;
- action timeout retains reservation/effect guard until independent reconciliation.

Each test must distinguish expected rejection, verified cancellation, and unresolved state. No test may treat an acknowledgement as proof of quiescence.

## 9. Privacy and data handling

OpenAI's product announcement says Skydive screen video and microphone audio are not retained during normal use, while text transcripts, screen summaries and action records may be retained when safety checks flag a concern. The current Help Center separately states that Skydive video/audio are not retained and are not used for training. Treat those as vendor statements about its product, not guarantees that transfer to a Factory implementation.

Factory default: do not persist raw screen/audio. Store only minimized structured evidence. Authorized diagnostic capture must be opt-in, scoped, redacted, access-controlled and time-limited, with an explicit deletion policy.

## 10. Decision

- Keep Skydive as a supervised product/reference, not a Factory dependency.
- Keep Desktop Operator as a vendor-neutral research architecture.
- Do not add a Skydive-specific FEX capability or assume an undocumented SDK.
- Preserve API/CLI/native test interfaces as the preferred path.
- Require deterministic authorization, human approval for consequential effects, supervisor reconciliation and independent postcondition verification before any real desktop adapter is admitted.

Status: RESEARCH_ONLY / DESIGN_GUIDANCE / NOT_IMPLEMENTED / NOT_RUNTIME_VERIFIED.

## 11. Official sources reviewed

- OpenAI announcement: https://openai.com/index/meet-skydive/
- OpenAI system-card addendum: https://deploymentsafety.openai.com/gpt-6-1-terra/skydive
- OpenAI Help Center: https://help.openai.com/en/articles/20001745-using-skydive-on-mac-and-windows

