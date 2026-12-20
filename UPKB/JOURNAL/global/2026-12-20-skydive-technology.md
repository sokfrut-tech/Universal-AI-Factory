# Skydive technology research checkpoint — 2026-12-20

## Identification
The requested technology is OpenAI Skydive (announced 2026-12-14; Windows availability announced 2026-12-18), not the unrelated skydive-project network topology analyzer.

## Findings
- Desktop computer-use interface in ChatGPT for macOS and Windows; voice/text instruction, live desktop video stream, streamed audio, mouse/keyboard actions, user interruption and redirection.
- OpenAI reports OSWorld 2.1 tasks around 2 minutes vs 11 minutes for the earlier computer-use flow with similar accuracy in that evaluation. This is vendor-reported, not independently reproduced.
- Safety card describes synchronous two-tier monitoring and acknowledges that evaluations do not establish robustness against all threats.
- OpenAI says live screen video and microphone audio are not saved/retained during normal use; text transcript, screen summary and action record may be retained when safety checks flag a concern.
- Current Help Center availability: desktop app required; Pro excluded in EEA/UK/Switzerland; Business Premium available in those regions; a temporary promotion may grant up to 60 minutes/week to Plus outside EEA/UK/Switzerland or Standard Business in supported regions through 2027-01-02. Confirm current eligibility in app/help docs. Free is not listed as eligible.
- No public Skydive SDK/API for embedding in Factory was established from the reviewed official product docs.
- Help Center clarification: moving the mouse or typing may pause Skydive, but some actions may continue. Therefore an interruption is not equivalent to verified worker/process termination. Model it as cancel request followed by reconciliation.
- Consequential-action review pauses are product safeguards, not substitutes for Factory-side approval and independent verification.

## Factory applicability
- Useful as an optional, supervised desktop operator for UI-only tasks, unfamiliar tools, emulator/IDE visual testing and admin consoles.
- Not a scheduler, trusted worker, execution engine, local Android SDK or replacement for API/CLI/GitHub/CI.
- Never accept a click or visual change as authoritative completion. Verify via API, test, hash, filesystem or target-system evidence and record in the Factory ledger.
- Do not let screen content override user intent or host policy. Use least privilege, bounded actions, stop/interrupt, explicit approvals for side effects, and rollback.
- AIFL/FEX integration is deferred until a supported public adapter surface exists. No special syntax or new runtime dependency is justified now.
- Jarvis/OPPO: no direct Android/ColorOS runtime relevance. UFB/AVTOY: possible supervised desktop visual testing only; do not use for unattended firmware flashing, irreversible changes or production publishing.

## Artifacts and status
- Detailed report: `research/SKYDIVE/SKYDIVE_COMPUTER_USE_EVALUATION_2026-12-20.md`.
- Adapter boundary and validation plan: `research/SKYDIVE/SKYDIVE_FACTORY_ADAPTER_BOUNDARY_0.1.md`.
- The addendum separates AIFL intent, FEX request, host capability registry, coordinator/ledger, desktop adapter and independent verifier; it defines cancellation/reconciliation states and a ten-part validation matrix. It is conceptual only, not a FEX schema, public Skydive API or implementation.
- Research branch: `research/skydive-computer-use-2026-12-20`.
- No application code, dependencies, DB schema, main branch or existing PR #60/#61/#62 changed.
- No runtime access or hands-on test; performance numbers remain vendor claims.
- Decision: research-only; optional supervised interaction layer, not a core Factory dependency.
