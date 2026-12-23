# Native process supervisor comparison — Desktop Operator 0.1

Date: 2026-12-21  
Status: research-only architecture comparison; no native supervisor implemented or certified.

## 1. Decision summary

A process supervisor must prove the lifetime of the **whole execution boundary**, not merely observe that the root PID disappeared or that a stop request was accepted.

The strongest documented host primitives differ by platform:

| Platform | Preferred containment primitive | Stop operation | Quiescence evidence | Main caveat |
|---|---|---|---|---|
| Linux | Dedicated cgroup v2 subtree, preferably managed through systemd | `cgroup.kill=1` or systemd unit stop with `KillMode=control-group` | `cgroup.events: populated=0` for the whole subtree; pidfd can independently confirm the root process exit | Processes can be moved between cgroups by actors with sufficient permissions; deployment must enforce the cgroup ownership boundary |
| Windows | Job Object | `TerminateJobObject`; `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` as crash fallback | `JOB_OBJECT_MSG_ACTIVE_PROCESS_ZERO` or queried `ActiveProcesses == 0` | Breakaway flags and alternate process-creation brokers can place descendants outside the job |
| macOS | launchd-managed XPC helper / LaunchAgent architecture | Stop the owned service through its lifecycle manager and ask the helper to drain its owned children | Supervisor-owned child registry and confirmed child exits; XPC connection/service state is only one part of evidence | The reviewed public docs do not establish a general Job-Object/cgroup-style recursive process-tree handle for arbitrary child processes |
| Android | App-owned process/worker boundary; WorkManager for durable scheduling | Stop the owned worker or app-owned child process within sandbox permissions | App/supervisor observation scoped to the app's own process identity; unknown when ownership or child lifetime cannot be proven | Android owns app process lifetime; `killProcess(pid)` is permission-limited, and WorkManager is a scheduler, not a general process-tree containment API |

**Recommendation for Factory:** define one vendor-neutral supervisor protocol, but retain platform-specific capability profiles and evidence semantics. Linux cgroup v2 and Windows Job Objects are the strongest first candidates for a real desktop worker. macOS should use launchd/XPC-managed helper architecture rather than imitate a Linux process group. Android needs a separate sandbox-scoped worker profile; it must not claim arbitrary process-tree control.

A stop request, UI disappearance, timeout, lost RPC acknowledgement, or root-PID exit is not by itself `quiescence_proven`. Do not release a reservation until the supervisor proves that no process within the attempt's declared containment boundary remains active and the verifier separately reconciles possible external side effects.

## 2. Terminology and proof boundary

- **Launch intent:** immutable coordinator-owned request to start one worker instance, keyed by `launch_id` and an immutable envelope digest.
- **Process identity:** platform-specific identity for one process instance. A numeric PID alone is not sufficient because PIDs can be reused.
- **Containment boundary:** an OS-managed group/scope/job/service that is intended to include the root process and every permitted descendant.
- **Supervisor identity:** the host-controlled component allowed to create, inspect, stop and confirm quiescence for that boundary.
- **Quiescence:** proof that no process in the exact boundary can continue executing the attempt. It is not proof that a remote side effect did not complete.
- **External-effect reconciliation:** authoritative provider/system query using a stable operation ID or idempotency key after local execution is quiescent.

Two facts must be proven independently:

1. **Local execution is quiescent:** the exact process boundary is empty or the supervisor has an equally strong platform-specific proof.
2. **External effects are reconciled:** the target system confirms `absent`, `present` or `unknown` for the stable operation identity. A worker exiting does not roll back a request that was already accepted by a remote service.

The existing Desktop Operator SQLite prototype addresses the ordering of these facts for a single-host model: it now requires verified quiescence before side-effect reconciliation. This document proposes how a real OS supervisor could supply the missing evidence; it does not add that supervisor.

## 3. Linux — cgroup v2 + pidfd + systemd

### 3.1 Containment

cgroup v2 organizes processes hierarchically. A process belongs to one cgroup, and on creation its children inherit the parent's cgroup. That makes a dedicated per-attempt cgroup subtree a stronger boundary than a shell process group, because ordinary descendants remain accounted for even when they detach from a terminal or create another session.

For a new process, Linux `clone3(CLONE_INTO_CGROUP)` can create it directly in a target cgroup v2. The documented interface exists since Linux 5.7. This avoids the weaker pattern “spawn first, then move the process,” which creates a period in which the child is outside the intended boundary.

Where systemd owns the hierarchy, use a transient service/scope or another systemd-managed unit according to the host deployment contract. A scope groups externally created processes; a service is generally the cleaner option when the manager itself should start the worker inside the unit's control group. Configure stop behavior as `KillMode=control-group`; avoid `process` or `none`, which can leave descendants outside the unit's lifecycle.

### 3.2 Stop and quiescence evidence

- Send a graceful stop request if the worker supports it.
- If the grace period expires, write `1` to `cgroup.kill` for the dedicated non-root cgroup. The kernel documentation says this kills the cgroup and all descendant cgroups with SIGKILL and handles concurrent forks and migrations.
- Observe `cgroup.events` until `populated 0`. The kernel defines this as no live processes in the cgroup or its descendants and provides poll/inotify notifications when it changes.
- Optionally hold a pidfd for the root process as a separate exact-process identity/exit signal. A pidfd refers to one task/process; it does not replace the cgroup-wide empty check.

Do not treat “pidfd readable” as proof that the process subtree is empty. The root may exit while descendants remain. Do not treat `cgroup.kill` returning as quiescence until the populated state is confirmed.

### 3.3 Trust and deployment caveats

- The supervisor must own the cgroup directory/file descriptors and not expose write/migration rights to the worker or unrelated processes.
- The worker must not be able to move itself or descendants out of the delegated boundary.
- The host kernel must support cgroup v2 and the required interface. If the deployment cannot create/manage a dedicated subtree, the capability is unavailable; do not silently fall back to PID enumeration or `killpg`.
- Record an opaque cgroup/unit reference, not a user-controlled path. Persist kernel boot identity and cgroup instance identity so an old path cannot be mistaken for a newly created attempt after restart.
- For systemd deployments, confirm the unit's cgroup has no remaining processes after stop; a unit's main-process exit is not enough.

**Proposed Linux proof:** `supervisor_epoch`, `launch_id`, cgroup/unit instance identity, root pidfd identity (if available), successful stop operation, and an observed `cgroup.events populated=0` after the stop request.

Sources:
- Linux cgroup v2: https://docs.kernel.org/admin-guide/cgroup-v2.html
- Linux `pidfd_open`: https://man7.org/linux/man-pages/man2/pidfd_open.2.html
- Linux `clone3` / `CLONE_INTO_CGROUP`: https://man7.org/linux/man-pages/man2/clone3.2.html
- systemd `systemd.kill`: https://www.freedesktop.org/software/systemd/man/latest/systemd.kill.html
- systemd `systemd.scope`: https://www.freedesktop.org/software/systemd/man/latest/systemd.scope.html

## 4. Windows — Job Objects

### 4.1 Containment and launch race

A Job Object groups processes and applies operations to all processes associated with it. By default, child processes created by an associated process with `CreateProcess` join the same job. The documented exception is child processes created through `Win32_Process.Create`; breakaway flags can also allow children to leave the job.

Recommended launch sequence:

1. Create a Job Object and configure its limits before starting the worker.
2. Set `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` as a supervisor-crash fallback. Keep the controlling job handle non-inheritable and retain its lifetime in the trusted supervisor.
3. Create the worker with `CREATE_SUSPENDED`.
4. Assign the still-suspended process to the Job Object with `AssignProcessToJobObject`.
5. Check that the process is in the expected job and that no breakaway mode is enabled.
6. Only then call `ResumeThread`.

If assignment, identity validation or policy configuration fails, terminate the suspended process and fail admission. Do not resume a process that is not proven to be inside its assigned job.

### 4.2 Stop and quiescence evidence

- Request cooperative shutdown.
- On timeout or cancellation, call `TerminateJobObject` for the exact Job Object.
- Wait for `JOB_OBJECT_MSG_ACTIVE_PROCESS_ZERO` from the associated completion port, or query `JOBOBJECT_BASIC_ACCOUNTING_INFORMATION.ActiveProcesses` until it is zero.
- Only then emit supervisor quiescence evidence for that job/launch ID.

Do not treat the successful return of `TerminateJobObject` as proof that all processes have already exited. The accounting field `ActiveProcesses` is the current count; Windows documents that it is decremented when the process exits and all references to that process are released. The completion-port active-process-zero message is the corresponding lifecycle notification.

### 4.3 Trust and deployment caveats

- Do not enable `JOB_OBJECT_LIMIT_BREAKAWAY_OK` or `JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK` for a strict worker boundary unless an independently controlled child-job design explicitly requires it.
- Do not use a process broker such as WMI `Win32_Process.Create` for descendants unless the broker itself is separately supervised.
- Account for nested jobs and host/job restrictions. If `AssignProcessToJobObject` fails because of an existing job or access limits, mark the capability unsupported for that host; do not continue uncontained.
- Retain the job handle across coordinator reconnection or make the supervisor service itself durable. A coordinator crash must not accidentally close the last job handle unless kill-on-close is the intended crash policy.
- Keep a stable supervisor-owned `launch_id → job handle/name + immutable envelope digest` registry for lookup and re-adoption after restart.

**Proposed Windows proof:** job object identity, launch ID and supervisor epoch; completion-port `JOB_OBJECT_MSG_ACTIVE_PROCESS_ZERO` or a fresh `ActiveProcesses == 0` query after the stop request; no breakaway path enabled.

Sources:
- Microsoft Job Objects: https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects
- `AssignProcessToJobObject`: https://learn.microsoft.com/en-us/windows/win32/api/jobapi2/nf-jobapi2-assignprocesstojobobject
- `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`: https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-jobobject_basic_limit_information
- `CREATE_SUSPENDED`: https://learn.microsoft.com/en-us/windows/win32/procthread/process-creation-flags
- `JOBOBJECT_BASIC_ACCOUNTING_INFORMATION`: https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-jobobject_basic_accounting_information
- `JOB_OBJECT_MSG_ACTIVE_PROCESS_ZERO`: https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-jobobject_associate_completion_port

## 5. macOS — XPC and launchd

Apple documents XPC services as launchd-managed helpers. Depending on the service type, launchd starts them on demand, shuts them down when idle, or restarts them after a crash. XPC services are tied to the client lifetime, while LaunchAgents/LaunchDaemons are registered background services managed through the platform's service-management model. Apple also places responsibility on apps to terminate their background work or provide a visible way to stop it.

This is a sound architecture for a trusted helper process, but the reviewed public documentation does not establish a general recursive process-tree object equivalent to a Windows Job Object or Linux cgroup subtree for arbitrary descendants created by that helper.

Recommended profile:

- Put the worker execution inside a dedicated XPC service or launchd-managed helper with a stable service label and explicit lifecycle protocol.
- Keep a supervisor-owned registry of every child process the helper starts. The helper must use one audited spawn path and must not delegate work to untracked helpers, shell sessions or external process brokers.
- On stop, reject new launches, stop each owned child, wait for their process handles/exit observations, and then report the helper's own clean shutdown.
- If the helper loses contact with a child or cannot account for every launched child, return `reconcile_required`. XPC connection invalidation alone is not proof that all descendants are gone.
- For persistent background work that must outlive the GUI, use the appropriate Service Management/launchd model and a visible stop control; do not detach ad-hoc background processes from the app lifecycle.

**Proposed macOS proof:** exact XPC service/LaunchAgent identity and supervisor epoch, plus evidence that the helper's registry is closed and every child it launched has exited. This is weaker than a kernel-enforced group proof unless a reviewed platform-specific containment mechanism is added.

Sources:
- Apple XPC: https://developer.apple.com/documentation/XPC
- Apple managing ongoing background processes: https://developer.apple.com/documentation/appkit/managing-ongoing-background-processes-in-your-mac
- Apple Service Management: https://developer.apple.com/documentation/servicemanagement

## 6. Android — app sandbox and persistent work

Android process lifetime is controlled by the system, which can kill an app process to reclaim memory. The public `android.os.Process.killProcess(pid)` API still obeys kernel restrictions; the documentation says it typically applies to processes running the caller's packages/application and additional processes created by that app, and packages sharing a UID may affect one another.

WorkManager is the recommended API for persistent work that should continue across leaving a screen, app exit or device restart. It provides scheduling, constraints, state observation and retry; it is **not** a generic process-tree containment API, nor proof that an arbitrary child process or remote operation has stopped.

Recommended profile:

- Keep all worker activity inside the app-owned process or an explicitly owned child process under the app's own sandbox/UID.
- Use WorkManager/JobScheduler to schedule durable app work where that is the user-facing requirement; use a stable unique work/operation identity so restarts reconcile rather than duplicate effects.
- For a child process, track a process-instance identity (PID plus start/instance evidence) and its owning launch ID; never use PID alone.
- If app lifecycle, permission limits, UID boundary, OEM background restrictions or a lost supervisor prevent verification, set `reconcile_required`. Do not claim that a process is stopped merely because the app UI or service disappeared.
- Do not elevate the Android profile into a host-wide process supervisor. Device-management, rooted or OEM-privileged deployments would need a separate explicit trust profile and threat model.

**Project implication:** Jarvis/OPPO and UFB Android code should use Android lifecycle/work APIs for Android work, but no Factory-wide guarantee of arbitrary process-tree termination is available to an ordinary app sandbox. Desktop Operator's Android adapter must remain capability-limited and separate from desktop profiles.

Sources:
- Android process lifecycle: https://developer.android.com/guide/components/activities/process-lifecycle
- Android `Process.killProcess`: https://developer.android.com/reference/android/os/Process#killProcess(int)
- Android WorkManager/persistent work: https://developer.android.com/develop/background-work/background-tasks/persistent

## 7. Vendor-neutral supervisor protocol

The shared API should expose intent and outcomes without pretending the underlying OS handles are interchangeable.

### Host-owned launch descriptor

Required immutable fields:

- `launch_id`: globally unique and idempotent for one launch intent;
- `task_id`, `attempt_id`, `fencing_token`, `reservation_id`;
- `capability_id`, exact version and descriptor digest;
- `operation_envelope_digest` and target-scope digest;
- `platform_profile`, required OS version/features and supervisor implementation/version;
- `deadline_at`, resource budget and approval reference/digest;
- `idempotency_class` and required independent verifier profile.

The descriptor must be committed with the launch-intent/outbox record before the supervisor is asked to create a process. Every at-least-once delivery reuses the same `launch_id` and immutable digest. A new process must not be spawned merely because the coordinator lost the acknowledgement.

### Supervisor operations

| Operation | Meaning |
|---|---|
| `ensure_started(launch_id, envelope_digest)` | Start exactly the previously committed launch intent or return its existing state; never reinterpret an ID with a different digest |
| `lookup(launch_id)` | Return the supervisor's durable state and exact containment/process identity, including after restart |
| `request_stop(launch_id, stop_id)` | Idempotently request stop; acceptance is not quiescence |
| `wait_quiescent(launch_id)` | Return proof tied to the exact launch and containment boundary, or `unknown` |
| `inspect(launch_id)` | Return platform profile, root process identity, containment membership and last observed supervisor epoch |

Every operation also checks task/attempt/fencing/reservation correlation. A stale fencing token cannot stop, release or mutate a newer launch.

### Supervisor state model

`intent_committed → start_pending → running → stop_requested → stopping → quiescent`

Additional states:

- `not_started_verified`: supervisor can prove the launch was never created and cannot be created later for that ID;
- `reconcile_required`: process or side-effect outcome is uncertain;
- `escaped_or_uncontained`: a process is found outside the declared boundary or the adapter cannot enforce the boundary;
- `failed`: known failure with no unresolved process or external effect.

The supervisor must persist `launch_id` before launch, make `ensure_started` idempotent, and support lookup/re-adoption after restart. If the supervisor itself has a crash window between OS creation and its own durable registry write, it must use an OS-visible launch marker or authoritative query. If it cannot resolve the window, the correct result is `reconcile_required`, not a speculative second spawn.

### Quiescence evidence envelope

A supervisor proof should minimally contain:

- `launch_id`, task/attempt IDs, fencing token and reservation ID;
- `supervisor_id` and monotonic `supervisor_epoch`;
- `platform_profile` and adapter version;
- opaque `containment_ref` (job/cgroup/unit/XPC service/Android worker scope);
- root process-instance reference, where the platform exposes one;
- stop request ID and stop timestamp;
- OS-specific evidence type and value (for example cgroup `populated=0`, Windows active-process-zero, or a macOS child-registry drain);
- evidence digest and the supervisor's authenticated response identity.

Evidence must be verified by the coordinator against the trusted supervisor registry and exact launch envelope. A string supplied by the adapter is not by itself an authenticated process proof.

## 8. Required platform integration and fault-injection tests

These tests are mandatory before any native supervisor profile can claim production readiness:

| Test | Required outcome |
|---|---|
| Spawn then coordinator crash before launch acknowledgement | Lookup by same launch ID returns existing worker; no duplicate spawn |
| Supervisor crash after OS process creation but before registry commit | Re-adopt from OS-visible identity or enter reconcile_required; never issue a speculative second launch |
| Root exits while child/grandchild remains | Quiescence remains false |
| Child detaches from terminal/session | Child remains in declared boundary or profile fails closed |
| Fork/spawn races with stop | No descendant can escape; quiescence only after boundary empty |
| Breakaway or external process broker attempted on Windows | Child is denied or capability is rejected |
| Process migration attempted on Linux | Worker cannot migrate out; cgroup populated/kill evidence remains authoritative |
| XPC helper loses track of child on macOS | reconcile_required, not quiescent |
| Android app process is reclaimed by OS | Durable work restarts/reconciles; no false proof that external work stopped |
| PID reuse / stale process response | Exact process-instance + launch/fence check rejects stale evidence |
| Delayed remote provider completion after local worker exit | Keep external-effect state unknown until authoritative provider reconciliation |
| Permission, kernel or OS feature unavailable | Capability unavailable; no weaker silent fallback |

For each adapter, the harness report must identify the exact OS version/build, API level/kernel version, privilege context, supervisor version, capability profile, and whether the test is mock, simulator, VM or physical host. A mock trace suite is necessary but cannot certify OS behavior.

## 9. Adoption order for Universal AI Factory

1. **Keep the coordinator and ledger platform-neutral.** They own attempt, fencing, reservation, launch intent, stop state, reconciliation and final verifier decision.
2. **Add native supervisors only behind explicit host capability profiles.** Never make a general `process.kill` or shell command part of the task language.
3. **First candidates:** Linux cgroup v2/systemd and Windows Job Objects, because the documented APIs expose group containment plus group-level empty/process-count evidence.
4. **macOS:** XPC/launchd helper with a strict owned-child registry; do not claim recursive containment without separate evidence.
5. **Android:** sandbox-limited worker profile; use WorkManager for persistent scheduling, not as evidence of process-tree kill.
6. **No production integration yet.** The current PR is research-only. The first implementation should be an isolated supervisor contract test harness for one selected OS, not a universal cross-platform daemon.

## 10. Decision and limitations

**Decision:** adopt the platform-specific proof model as a design constraint for Desktop Operator. Do not change the generic contract into a fake common denominator. A platform adapter may report `quiescent` only when it can provide its declared OS-specific evidence; otherwise it must report `unknown/reconcile_required`.

This comparison is based on public platform documentation, not local implementation experiments. No native supervisor, process launcher, OS process-tree test or benchmark was executed. Kernel/configuration permissions differ between installations. macOS and Android conclusions are deliberately bounded to the public APIs reviewed; privileged or enterprise-specific process-management systems may alter what is available.

## References reviewed on 2026-12-21

- Linux Kernel: cgroup v2 — https://docs.kernel.org/admin-guide/cgroup-v2.html
- Linux man-pages: pidfd_open(2) — https://man7.org/linux/man-pages/man2/pidfd_open.2.html
- Linux man-pages: clone3(2) — https://man7.org/linux/man-pages/man2/clone3.2.html
- freedesktop: systemd.kill — https://www.freedesktop.org/software/systemd/man/latest/systemd.kill.html
- freedesktop: systemd.scope — https://www.freedesktop.org/software/systemd/man/latest/systemd.scope.html
- Microsoft: Job Objects — https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects
- Microsoft: AssignProcessToJobObject — https://learn.microsoft.com/en-us/windows/win32/api/jobapi2/nf-jobapi2-assignprocesstojobobject
- Microsoft: Process Creation Flags — https://learn.microsoft.com/en-us/windows/win32/procthread/process-creation-flags
- Microsoft: JOBOBJECT_BASIC_ACCOUNTING_INFORMATION — https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-jobobject_basic_accounting_information
- Microsoft: JOB_OBJECT_ASSOCIATE_COMPLETION_PORT — https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-jobobject_associate_completion_port
- Apple: XPC — https://developer.apple.com/documentation/XPC
- Apple: Managing ongoing background processes — https://developer.apple.com/documentation/appkit/managing-ongoing-background-processes-in-your-mac
- Apple: Service Management — https://developer.apple.com/documentation/servicemanagement
- Android Developers: Process lifecycle — https://developer.android.com/guide/components/activities/process-lifecycle
- Android Developers: Process.killProcess — https://developer.android.com/reference/android/os/Process#killProcess(int)
- Android Developers: WorkManager/persistent work — https://developer.android.com/develop/background-work/background-tasks/persistent


## 11. Spawn-gate closure and stop/start race

OS containment is necessary but does not replace coordinator/supervisor serialization. The supervisor must close the logical launch gate for the exact `launch_id` before it begins termination:

1. Atomically move the launch record from `running/start_pending` to `stop_requested` and increment the supervisor epoch.
2. Reject any new `ensure_started` or child-spawn request for that launch ID after this transition. An exact duplicate request received before the stop transition returns the already-known worker; it must never create a second worker.
3. Prevent scheduled retries, service restarts or process brokers from resurrecting the same attempt while stop is in progress.
4. Stop the already-admitted containment boundary and wait for its platform-specific empty proof.
5. Keep the launch gate closed permanently for that attempt. A later retry requires a new attempt, fencing token and launch ID after reservation release and side-effect reconciliation.

Quiescence evidence should include `spawn_gate_closed=true`, the closing supervisor epoch, the stop request ID, and proof that no accepted start request remains unresolved. For tracked-child platforms, the supervisor's child registry must be sealed before it begins draining. For OS-managed boundaries, all in-flight descendants must remain inside the job/cgroup/service while termination completes.

The linearization rule is simple: if `ensure_started` wins the supervisor transaction first, the supervisor records exactly one worker and the subsequent stop must drain it. If `request_stop` wins first, `ensure_started` is rejected and no worker may be created. After restart, the supervisor must recover this closed state from its durable registry; it must not infer that a missing process record permits a fresh spawn.

Additional fault-injection tests:
- Race `ensure_started` against `request_stop` repeatedly; exactly one linearized outcome is allowed.
- Crash after stop state commits but before OS termination; restart must continue stopping, not launch.
- Replay `ensure_started` after quiescence for the old launch ID; it must return terminal state/reject, never create a process.
- Race a scheduled retry, Windows process broker, macOS helper callback or Android WorkManager retry against gate closure; no work may be resurrected for the stopped attempt.


## 12. OS-specific launch-ID lookup and restart recovery

A durable `launch_id` must resolve to an OS-visible or supervisor-durable record after a coordinator restart. A missing in-memory PID/handle record must never be treated as permission to spawn again.

| Platform | Lookup/re-adoption mechanism | Recovery rule |
|---|---|---|
| Linux/systemd | Use a deterministic unit name plus systemd invocation identity; query the systemd manager by unit or invocation ID and inspect its ControlGroup/state. If directly using cgroup v2, reserve a deterministic per-launch cgroup and retain its instance identity until a durable terminal receipt is written. | If the unit/cgroup exists, inspect and adopt its current state. If it is absent, do not infer "never started"; consult the durable supervisor/outbox record and side-effect verifier. Ambiguous cleanup or missing history becomes reconcile_required. |
| Windows | Create a named Job Object derived from a non-secret hash of launch_id. CreateJobObjectW can open an existing named job and reports ERROR_ALREADY_EXISTS; OpenJobObject can reopen a named job while it exists. | If the named job exists, inspect membership/accounting and adopt it. If it is gone, KILL_ON_JOB_CLOSE may have terminated its processes when the last handle closed, or the job may never have been created. The OS result alone cannot distinguish every history; never relaunch the same launch ID until durable launch history and side effects are reconciled. |
| macOS | Persist a supervisor-owned launch registry keyed by launch_id and stable XPC service/helper identity. launchd owns helper lifecycle and may relaunch an XPC service after a crash, but the reviewed docs do not provide a generic query for arbitrary child processes by launch ID. | Reconnect to the helper and load its durable registry. If a previously launched child is missing from the registry or cannot be queried, do not restart it automatically; return reconcile_required. |
| Android | Use launch_id as the WorkManager unique-work name and an appropriate ExistingWorkPolicy such as KEEP to deduplicate a still-pending chain. Keep a separate durable terminal/tombstone record in the app coordinator. | Query WorkManager state and reconcile the app-owned process/operation. WorkManager's unique name deduplicates active work, but it does not prove a child process tree is empty and does not replace a durable terminal record after work history is pruned. |

### Recovery states

The supervisor's `lookup(launch_id)` must return one of:

- `running`: exact process/containment identity is found and matches the immutable launch envelope.
- `quiescent`: the exact boundary is empty and the spawn gate is closed; the result includes platform-native evidence.
- `not_started_verified`: the supervisor can prove that no process was created for this launch ID and that no delayed start can still occur.
- `reconcile_required`: the launch may have started, exited, escaped, or performed an external side effect, but the supervisor cannot prove which state applies.
- `identity_conflict`: the same launch ID is associated with a different envelope digest, task/attempt/fence or containment reference; fail closed and raise an integrity/security finding.

**Important:** `not_found` is not a valid synonym for `not_started_verified`. If the supervisor registry, OS object or systemd unit is missing, the safe default is `reconcile_required`. The process may have run and exited before the supervisor persisted its acknowledgement. No OS API can atomically commit the Factory database transaction and arbitrary external side effect.

### Platform-specific edge notes

- **Linux:** systemd exposes manager lookup by unit name, control group, PID/PIDFD and invocation ID. Keep the invocation/unit identity and terminal receipt long enough for recovery. A cgroup path reused for a different launch must be distinguished by its cgroup instance identity and supervisor epoch.
- **Windows:** named Job Objects support reopening while the kernel object still exists. With `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`, closing the last handle terminates associated processes and destroys the job. A named job is therefore a live recovery anchor, not an indefinite durable tombstone; the coordinator must keep a separate terminal record.
- **macOS:** XPC service identity is a helper-service identity, not a unique durable task identity. Put launch_id dedupe in the helper protocol and persistent helper registry; treat a lost connection as unknown until the helper can re-establish state.
- **Android:** `beginUniqueWork(name, KEEP, request)` ensures a new chain is a no-op while a chain with that unique name is pending. Preserve a separate launch tombstone so a later retry after pruning cannot resurrect an already stopped attempt.

Additional tests:
1. Crash after OS creation but before the supervisor response is journaled; restart must re-adopt the OS object or return reconcile_required.
2. OS object missing after supervisor crash; verify no code path treats not-found as not-started.
3. Reuse an old launch_id with a changed envelope digest; reject identity conflict.
4. WorkManager chain has been pruned but durable tombstone remains; no same-attempt enqueue.
5. systemd unit invocation or named Windows Job is reused/recreated; stale incarnation must not satisfy the old launch.

Official references for this recovery profile:
- systemd D-Bus Manager API: https://www.freedesktop.org/software/systemd/man/latest/org.freedesktop.systemd1.html
- Microsoft CreateJobObjectW: https://learn.microsoft.com/en-us/windows/win32/api/jobapi2/nf-jobapi2-createjobobjectw
- Microsoft OpenJobObjectW: https://learn.microsoft.com/en-us/windows/win32/api/jobapi2/nf-jobapi2-openjobobjectw
- Apple XPC service lifecycle: https://developer.apple.com/documentation/XPC
- Android WorkManager unique work: https://developer.android.com/reference/kotlin/androidx/work/WorkManager#beginUniqueWork(kotlin.String,androidx.work.ExistingWorkPolicy,androidx.work.OneTimeWorkRequest)
