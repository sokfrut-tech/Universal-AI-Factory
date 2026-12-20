# UPKB Research Checkpoint — Dispatch crash windows and worker reconciliation — 2026-12-20

- **Research ID:** `UNHOBBLEX-ADAPTIVE-EXECUTION-001`
- **Parent PR:** [#62](https://github.com/sokfrut-tech/Universal-AI-Factory/pull/62)
- **Branch:** `research/unhobblex-adaptive-execution-2026-12-20`

Added a SQLite dispatch-intent ledger and deterministic fake supervisor. The intent has a stable launch key and fencing token. The coordinator persists `launch_requested` before asking the supervisor to launch. On recovery it looks up the launch key first, adopting an existing worker rather than spawning another. Supervisor `UNKNOWN` means hold in `reconcile_required`; relaunch is allowed only after authoritative `ABSENT`. Worker identity includes boot ID + PID + process start ticks. Terminal attempts cannot be relaunched.

Eight local tests passed: crash after prepare/before spawn; crash after spawn/before acknowledgement; unavailable supervisor hold; relaunch after authoritative absence; identity mismatch hold; old fencing token rejection; wrong process identity rejection; terminal attempt cannot redispatch.

Limitations: fake supervisor is in-memory and does not launch OS processes or survive its own restart. Simulated coordinator restart only reopens SQLite. This does not prove exactly-once execution, multi-host recovery or real process identity semantics. Standalone tests are not part of CI. No production executor changes.

Evidence:
- `research/UNHOBBLEX/DISPATCH_CRASH_RECOVERY_EXPERIMENT_2026-12-20.md`
- `research/UNHOBBLEX/simulator/dispatch_crash_recovery.py`
- `research/UNHOBBLEX/simulator/test_dispatch_crash_recovery.py`

Next: assess whether real host supervisors provide idempotent launch keys and authoritative lookup; then add cancellation/termination races and crash-injection boundaries around each persisted transition.
