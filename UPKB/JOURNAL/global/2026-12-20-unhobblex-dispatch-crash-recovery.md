# UPKB Research Checkpoint — Dispatch crash windows and worker reconciliation — 2026-12-20

- **Research ID:** `UNHOBBLEX-ADAPTIVE-EXECUTION-001`
- **Parent PR:** [#62](https://github.com/sokfrut-tech/Universal-AI-Factory/pull/62)
- **Branch:** `research/unhobblex-adaptive-execution-2026-12-20`

Added a SQLite dispatch-intent ledger and deterministic fake supervisor. The intent has a stable launch key and fencing token. The coordinator persists `launch_requested` before asking the supervisor to launch. On recovery it looks up the launch key first, adopting an existing worker rather than spawning another. Supervisor `UNKNOWN` means hold in `reconcile_required`; relaunch is allowed only after authoritative `ABSENT`. Worker identity includes boot ID + PID + process start ticks. Terminal attempts cannot be relaunched.

Eight scenario-equivalent cases passed in a separate local Python harness implementing the same transition rules; the committed unittest module was authored but not executed directly from the repository runtime: crash after prepare/before spawn; crash after spawn/before acknowledgement; unavailable supervisor hold; relaunch after authoritative absence; identity mismatch hold; old fencing token rejection; wrong process identity rejection; terminal attempt cannot redispatch.

Limitations: fake supervisor is in-memory and does not launch OS processes or survive its own restart. Simulated coordinator restart only reopens SQLite. This does not prove exactly-once execution, multi-host recovery or real process identity semantics. Committed standalone tests are not part of CI; the local harness run does not prove that the committed test file itself executed. No production executor changes.

Evidence:
- `research/UNHOBBLEX/DISPATCH_CRASH_RECOVERY_EXPERIMENT_2026-12-20.md`
- `research/UNHOBBLEX/simulator/dispatch_crash_recovery.py`
- `research/UNHOBBLEX/simulator/test_dispatch_crash_recovery.py`

Next: assess whether real host supervisors provide idempotent launch keys and authoritative lookup; then add cancellation/termination races and crash-injection boundaries around each persisted transition.


## Factory architecture mapping

Read-only review of PR #61 branch `feat/world-intelligence-w0-w1-and-artex-audit-2026-12-17`:
- `factory_runner/isolated_executor.py` currently invokes verification synchronously via `subprocess.run` with a timeout in a disposable workspace. No durable launch key, worker identity ledger or supervisor reconciliation protocol was observed in the inspected file. Its own boundary note says OS/container network namespace enforcement is separate.
- `factory_runner/task_ledger.py` explicitly remains storage-only append-only journal with one-writer lock; it does not own process lifecycle.

Implication: do not merge process orchestration into the Task Ledger or call process isolation a security sandbox. The new protocol is relevant only if Factory moves to asynchronous workers that must survive coordinator restart. This was a PR #61 branch snapshot, not main; no PR #61 code changed.


## Additional recovery edge case

Independent review found a dangerous case: a worker had been acknowledged as running, but the supervisor later reports it absent. The coordinator must not reuse the pre-spawn ABSENT path because the old worker may have performed side effects before disappearing. Updated recovery to set `reconcile_required` and return `worker_missing_hold`; it does not blindly relaunch. Added a ninth scenario for this case. Nine scenario-equivalent local Python harness cases passed; the committed unittest module itself was not run directly and remains outside CI.


## Native process-supervisor documentation review

Compared official host primitives:
- Windows Job Objects can group processes and terminate associated descendants; `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` is available. Must control breakaway and nested-job behavior and reliably assign children.
- Linux pidfd provides a stable handle to one process and avoids PID-reuse races for signalling; it does not contain descendants.
- Linux cgroup v2 provides process-tree grouping/resource controls; `cgroup.kill` kills the subtree on supported kernels. systemd transient units can own and stop a process group. Both require host support and appropriate delegation/privileges.
- Do not assume cgroup.kill or pidfd on old Android/Linux kernels; do not assume systemd exists in constrained environments.

Sources in the report: Microsoft Learn Job Objects; Linux man-pages pidfd_open/pidfd_send_signal; Linux kernel cgroup v2 docs; systemd transient unit docs. Documentation review only; no runtime adapter tested. If the host cannot provide authoritative lookup and process-tree containment, keep attempts in `reconcile_required`.
