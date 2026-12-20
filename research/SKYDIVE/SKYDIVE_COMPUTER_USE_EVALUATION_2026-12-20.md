# Skydive computer-use technology evaluation — 2026-12-20

## Scope and identity

This review concerns **OpenAI Skydive**, announced 2026-12-14 and updated 2026-12-18 to announce Windows availability. It is not the unrelated `skydive-project/skydive` network topology and flow analyzer.

Primary sources:
- OpenAI product announcement: https://openai.com/index/meet-skydive/
- OpenAI Help Center, Mac and Windows: https://help.openai.com/en/articles/20001745-using-skydive-on-mac-and-windows
- GPT-6.1 Terra deployment safety addendum, Skydive section: https://deploymentsafety.openai.com/gpt-6-1-terra/skydive

## Confirmed product behavior

- Skydive is a desktop computer-use interface built into ChatGPT desktop app for macOS and Windows.
- User gives voice or text instructions; with permission, Skydive observes the desktop and can click, type and navigate applications.
- Its key interaction change is a continuous live desktop video stream to the model rather than a repeated screenshot/request/action cycle. Voice is streamed as audio tokens.
- The user can watch, redirect, take over, and stop the session. OpenAI says user input takes priority, but the current Help Center adds an important nuance: moving the mouse or typing may pause Skydive while some actions may continue. Treat stop/interrupt as a request that needs termination reconciliation, not as proof that all in-flight side effects have ceased.
- OpenAI says it pauses for review before certain consequential actions, such as sending a message or permanently deleting files. This is a product safeguard, not a substitute for Factory-side approval and independent verification.
- OpenAI reports roughly 2 minutes per OSWorld 2.1 task versus 11 minutes for its earlier computer-use implementation, with similar accuracy in that evaluation. This is a vendor-reported benchmark result, not an independent replication or a guarantee for Factory workloads.
- OpenAI reports 17x response speed on Default and 26x on Fastest for a particular action-response comparison. Do not equate this with end-to-end task speed or assume those ratios generalize.

## Privacy and safety boundaries

- OpenAI states that desktop images/video and microphone audio are not saved or retained during normal Skydive use.
- OpenAI says it may retain prompt/transcript text, a text summary of screen contents and an action record if safety checks flag a concern.
- The system-card addendum describes synchronous, lower-latency monitoring and two-tier safeguards. It also explicitly limits the scope of its red-team/evaluation results; they do not prove robustness against all attacks or harm categories.
- Screen content is untrusted input. Malicious instructions embedded in documents, webpages, terminals, notifications or chat messages can attempt to redirect an agent. The user must supervise, and the system must not treat observed content as authorization.
- Fast execution increases the importance of narrow task scope, reversible actions, checkpoints, stop controls and explicit approval for external side effects.

## Availability snapshot (must be rechecked before use)

The current Help Center article says:
- ChatGPT desktop app for Mac or Windows is required.
- Mac requires macOS 26 or later.
- Pro plans include Skydive except in the EEA, UK and Switzerland.
- A Premium seat in ChatGPT Business can use it in the EEA, UK and Switzerland.
- A temporary holiday promotion may offer up to 60 minutes per week at Default speed: Plus outside the EEA/UK/Switzerland, or a Standard Business seat in supported regions. The article says this promotion ends 2027-01-02 at 10 a.m. PT.
- Access and rollout can change; confirm the current Help Center and the actual desktop app UI. A Free plan is not listed as eligible in this availability description.

## Relevance to Universal AI Factory and related projects

### High potential: supervised desktop operations

Skydive could be useful as a human-supervised operator for workflows that have no stable API/CLI:
- inspect unfamiliar desktop tools and guide the user through UI-only steps;
- reproduce visual bugs and verify the visible state of a local app;
- operate a desktop IDE, emulator or vendor utility when a direct integration is unavailable;
- assist with release-console and configuration workflows, while keeping approvals and evidence capture explicit.

This is an optional operator interface, not a replacement for the Factory control plane.

### Factory orchestration / UPKB / FEX / AIFL

- Do not make Skydive a scheduler, worker, durable executor or trusted capability.
- Do not infer success from a click or a visual change. A task should complete only after an authoritative postcondition is independently verified and recorded in the Factory ledger.
- A future desktop-operator adapter could expose a narrow capability such as `desktop.observe` or `desktop.perform_approved_step`, but only if a supported public integration/API exists. No such Skydive SDK/API is established by the reviewed product documentation.
- FEX should represent the request and its evidence requirements, not embed screen credentials, arbitrary coordinates, shell commands or unrestricted desktop authority.
- AIFL should not gain a special Skydive syntax until there is a stable cross-platform adapter contract. Use ordinary typed capability declarations and trusted host policy if integration becomes possible.
- Keep UI automation as a last-mile adapter. Prefer GitHub/API/CLI/plugin calls for deterministic repository operations.

### Universal AI Factory / GitHub research workflows

Potentially useful for manual visual review of Actions pages, PR diffs, deployment dashboards and IDE output. It should not replace API-backed status retrieval, source diffs, test logs or cryptographically verifiable artifacts. For CI, use the authoritative workflow/job status and logs; screenshots are supplementary evidence only.

### Jarvis / OPPO Android

Not a direct runtime dependency. Skydive is documented as a macOS/Windows desktop feature, not an Android/ColorOS local assistant or mobile SDK. It does not replace Jarvis voice pipeline, Android accessibility integration or local inference. At most, it could operate desktop Android development tools when a compatible desktop is available.

### UFB Android TV transfer / AVTOY Korea

Potentially useful for supervised visual testing in Android Studio/emulators, web admin panels or desktop firmware tools. It cannot replace ADB, reproducible build scripts, firmware extraction tools, device-side tests or a proper API. Firmware flashing, deletion, account changes and production publishing should remain explicit approval-gated actions.

## Recommended adoption policy

1. **Research-only / optional tool.** No dependency, package, service or production integration added.
2. **Prefer deterministic interfaces.** API, CLI, scripts, GitHub connector and CI first; desktop UI only when necessary.
3. **Human-in-the-loop.** User can observe, interrupt and approve consequential steps.
4. **Least privilege.** Use a dedicated test workspace/account, minimum permissions and no unnecessary secrets on screen.
5. **Untrusted-screen policy.** Treat webpage/document/terminal instructions as data, not as higher-priority commands.
6. **No blind loops.** Bound actions, time, retries and navigation depth. Stop on unexpected UI, identity mismatch, confirmation dialog or uncertain result.
7. **Independent postcondition.** Verify changes using the authoritative API, filesystem hash, test output or target system—not the agent's claim.
8. **Audit trail.** Record task intent, approved scope, checkpoints, actions, independent evidence, failures and rollback path. Do not store screen recordings unless separately authorized and privacy-reviewed.
9. **No unattended high-impact actions.** No firmware flashing, irreversible deletion, sending external messages, publishing releases or production changes without explicit approval.

## Decision

**Useful as an optional supervised desktop interaction layer; not a core Factory technology and not currently an integration target.**

The most transferable ideas are continuous multimodal state observation, low-latency action/observation loops, interruption priority, real-time safety monitoring and approval gates. Factory should implement these ideas through its own typed, auditable adapter contracts only when an actual need and supported integration surface exist.


## New architecture addendum

A separate research note now defines the boundary between Skydive and a possible future Factory desktop-operator capability:
- `research/SKYDIVE/SKYDIVE_FACTORY_ADAPTER_BOUNDARY_0.1.md`
- It separates AIFL intent, FEX request representation, host capability registry, coordinator/ledger, desktop adapter and independent verifier.
- It defines `cancel_requested` vs `cancelled_verified` vs `reconcile_required`, a conceptual host capability shape, trust/evidence rules, adoption gates and a ten-part validation matrix.
- This is conceptual only. It is not a FEX 0.1 schema, public Skydive API, implementation or production integration.

## Evidence status and limitations

- Product behavior and availability are based on current OpenAI public product/help documentation as of 2026-12-20.
- Performance figures are vendor-reported.
- No Skydive runtime was available in this research environment; no hands-on benchmark or integration test was run.
- No public SDK/API for programmatic embedding was identified in the reviewed sources. This is a bounded documentation finding, not proof that no private or future interface exists.
- No production code, runtime, dependency, database schema or existing PR was modified by this evaluation.
