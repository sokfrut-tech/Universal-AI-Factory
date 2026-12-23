# Skydive computer-use technology evaluation — 2026-12-20

## Scope and identity

This review concerns **OpenAI Skydive**, announced 2026-12-14 and updated 2026-12-18 to announce Windows availability. It is not the unrelated `skydive-project/skydive` network topology and flow analyzer.

Primary sources:
- OpenAI product announcement: https://openai.com/index/meet-skydive/
- OpenAI Help Center, Mac and Windows: https://help.openai.com/en/articles/20001745-using-skydive-on-mac-and-windows
- ChatGPT Learn Skydive guide: https://learn.chatgpt.com/docs/features/skydive
- GPT-6.1 Terra deployment safety addendum: https://deploymentsafety.openai.com/gpt-6-1-terra/skydive
- ChatGPT Work announcement: https://openai.com/index/chatgpt-for-your-most-ambitious-work/
- Agentic tools Help Center: https://help.openai.com/en/articles/20001275-agentic-tools-in-chatgpt

## Confirmed product behavior

- Skydive is a desktop computer-use interface built into ChatGPT desktop for macOS and Windows.
- User gives voice or text instructions; with permission, Skydive observes the desktop and can click, type, scroll and navigate applications.
- Its key interaction change is a continuous live desktop video stream to the model rather than a repeated screenshot/request/action cycle. Voice is streamed as audio tokens.
- The user can watch, redirect, take over and stop the session. Current Help Center says moving the mouse or typing in another app lets the user take over; Skydive pauses and may resume when the user pauses. The Stop control cancels the current action. Do not overstate this as a verified process-tree kill guarantee: the docs describe product-level action cancellation, not a public OS process-supervision contract.
- Skydive may begin working before the user finishes speaking. This reduces latency but creates a need to keep initial instructions narrow and interrupt promptly if scope is wrong.
- It can show text, draw and annotate the screen as feedback. An overlay or cursor movement is not authoritative evidence that a task succeeded.
- OpenAI reports roughly 2 minutes per OSWorld 2.1 task versus 11 minutes for its earlier computer-use implementation, with similar accuracy in that evaluation. This is vendor-reported, not independently replicated or guaranteed for Factory workloads.
- OpenAI reports 17x Default and 26x Fastest response speed for a particular action-response comparison. Do not equate this with end-to-end task speed or assume those ratios generalize.

## Privacy and safety boundaries

- OpenAI states that desktop images/video and microphone audio are not saved or retained during normal Skydive use.
- OpenAI says it may retain prompt/transcript text, a text summary of screen contents and an action record if safety checks flag a concern.
- The system-card addendum describes low-latency, real-time monitoring and safeguards. Its evaluations do not prove robustness against all attacks or harm categories.
- Screen content is untrusted input. Malicious instructions embedded in documents, webpages, terminals, notifications or chat messages can attempt to redirect an agent. Observed content must not be treated as authorization.
- Fast execution increases the importance of narrow task scope, reversible actions, checkpoints, stop controls and explicit approval for external side effects.

## Availability snapshot (rechecked 2026-12-20)

Current Help Center:
- ChatGPT desktop app for Mac or Windows is required.
- Mac requires macOS 26 or later.
- Pro 100/200/500 include Skydive except in the EEA, UK and Switzerland.
- A ChatGPT Business Premium seat can use Skydive wherever ChatGPT Business is available, including the EEA, UK and Switzerland. Standard Business seats can request Premium.
- Temporary holiday promotion: eligible Plus users outside the EEA/UK/Switzerland and Standard Business seats in supported regions may try Skydive for up to 60 minutes per week at Default speed. Rollout is gradual; promotion ends 2027-01-02 at 10 a.m. PT.
- Free is not listed as eligible in the current Help Center availability rules.
- Access and rollout can change; confirm current eligibility in the Help Center and desktop app UI.

Implication for this project: the user's currently known Free plan and Germany/EEA location do not match any listed access route. Do not promise that Skydive is available to this account. A separate Business Premium seat is an exception, but must not be assumed.

## Skydive vs ChatGPT Work / Computer Use

These capabilities are related but serve different roles:

| Capability | Primary role | Best-fit use |
|---|---|---|
| Skydive | Live, low-latency desktop interaction using continuous screen video and optional streamed voice | User-supervised control of visible desktop applications, guidance, rapid UI steps |
| ChatGPT Work | Long-running task orchestration across connected apps, cloud browser and files; can create finished artifacts and continue multi-step work | Research, analysis, document/spreadsheet/site creation, multi-step workflows |
| Desktop Computer Use | Work's ability to interact with local desktop apps/files where granted | Local file and application workflows |
| Codex | Software engineering agent and repository/code workflows | Implement, inspect, test and review code |

The product surfaces may evolve and merge; this is a functional distinction, not a promise that every account has every control. Prefer Work/Codex/API/CLI for durable multi-step work and structured artifacts; use Skydive when the task specifically benefits from live visual interaction and a person can supervise it.

## Relevance to Universal AI Factory and related projects

### Factory orchestration / UPKB / FEX / AIFL

- Do not make Skydive a scheduler, worker, durable executor or trusted capability.
- Do not infer success from a click or a visual change. A task should complete only after an authoritative postcondition is independently verified and recorded in the Factory ledger.
- A future desktop-operator adapter could expose a narrow capability such as `desktop.observe` or `desktop.perform_approved_step`, but only if a supported public integration/API exists. No such Skydive SDK/API is established by the reviewed product documentation.
- FEX should represent the request and its evidence requirements, not embed screen credentials, arbitrary coordinates, shell commands or unrestricted desktop authority.
- AIFL should not gain a special Skydive syntax until there is a stable cross-platform adapter contract. Use ordinary typed capability declarations and trusted host policy if integration becomes possible.
- Keep UI automation as a last-mile adapter. Prefer GitHub/API/CLI/plugin calls for deterministic repository operations.

### Universal AI Factory / GitHub research workflows

Potentially useful for manual visual review of Actions pages, PR diffs, deployment dashboards and IDE output. It should not replace API-backed status retrieval, source diffs, test logs or cryptographically verifiable artifacts. For CI, use authoritative workflow/job status and logs; screenshots are supplementary evidence only.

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

**Skydive is useful as a supervised product/reference, not a core Factory dependency. A separate OpenAI Responses API Computer Use adapter is technically plausible, but should remain deferred until a scoped proof of concept is justified.** The most transferable ideas are low-latency observation/action loops, interruption priority, real-time safety monitoring and approval gates. Factory should implement these through its own typed, auditable adapter contracts.

## Architecture addendum

See `research/SKYDIVE/SKYDIVE_FACTORY_ADAPTER_BOUNDARY_0.1.md` for the conceptual boundary between AIFL intent, FEX request, host capability registry, coordinator/ledger, desktop adapter and independent verifier; it also defines cancellation/reconciliation states, trust rules and ten validation groups. This is not a FEX 0.1 schema, public Skydive API, implementation or production integration.

## Evidence status and limitations

- Product behavior and availability are based on current OpenAI public product/help documentation as of 2026-12-20.
- Performance figures are vendor-reported.
- No Skydive runtime was available in this research environment; no hands-on benchmark or integration test was run.
- No public Skydive-specific SDK/API for programmatic embedding was identified. A separate public Responses API Computer Use tool is documented; it is not Skydive and requires an application-owned driver/environment. This is a bounded documentation finding, not proof that no private or future Skydive interface exists.
- No production code, runtime, dependency, database schema or existing PR was modified by this evaluation.

## Correction note — 2026-12-20

An earlier draft incorrectly generalized that some Skydive actions may continue after mouse/keyboard takeover. The current Help Center instead says takeover pauses Skydive and Stop cancels the current action. The corrected text above replaces that earlier claim. Factory should still distinguish product-level action cancellation from independently verified process termination, since the public guide does not specify a process-supervision contract.


## Computer Use API clarification — 2026-12-21

OpenAI's current API documentation describes a public Computer Use integration through the Responses API and SDK helpers. Keep it separate from the Skydive ChatGPT Desktop product.

- The model returns structured computer actions; the application implements the driver, executes allowed operations and returns screenshots. The application owns the environment, session, permissions and cleanup.
- A BrowserToolset can expose structured browser state and target refs; use it instead of screenshot coordinates where possible. A ComputerToolset is the screenshot/action path.
- SDK approval callbacks must explicitly approve; per-action before_action checks are available. Approval binds fixed arguments but does not freeze screen/focus, so the driver must revalidate target identity after approval.
- The SDK does not retry driver actions. Cancellation is cooperative and cannot forcibly stop arbitrary in-flight operations or undo effects. A draining session and uncertain effects require reconciliation before retry.
- The official native desktop examples use an isolated Linux guest (Docker on x86-64 Linux or VM on Apple silicon). This is not a ready-made native Windows/Android runtime. Other environments require a separately implemented and tested driver.
- Official safety guidance requires isolation, network/action allowlists, untrusted treatment of screen content, human approval for consequential effects, bounded runs and independent outcome verification.
- Factory decision: if later approved, prototype first in a disposable Linux guest with one harmless reversible task; compare BrowserToolset/Playwright with ComputerToolset. No API key, API call, dependency or runtime integration was created during this research.

Official API references:
- https://developers.openai.com/api/docs/guides/tools-computer-use
- https://developers.openai.com/api/docs/guides/tools-computer-use-sdk-drivers
- https://developers.openai.com/api/docs/guides/tools-computer-use-integration
