# UnhobbleX Source Audit: Adaptive CPU Execution Patterns

**Date:** 2026-12-20  
**Project:** Universal AI Factory  
**Status:** RESEARCH / REPORTED / NOT INTEGRATED  
**Upstream:** [villevu/UnhobbleX](https://github.com/villevu/UnhobbleX)  
**Public source snapshot:** `f2f243af942ccedb8e16d4abae4d7a5fee52fd08` (2026-12-12)  
**Upstream license metadata:** MIT  
**Factory baseline for this research branch:** `main@cab57830feacb90ecf2b1cfc48cb7489bab172b1`

## 1. Executive conclusion

UnhobbleX is not an AI model or a general-purpose execution framework. It is a Windows/x86 performance project that parallelizes selected CPU PhysX work in specific, recognized versions of older games. Its public repository also contains a standalone Jolt-based physics playground with custom CPU fluid and cloth code.

The transferable value for Universal AI Factory is in the engineering patterns, not in copying its binary hooks or game-specific code:

1. Predict task cost from recent observations and avoid parallel dispatch when overhead exceeds expected benefit.
2. Split only sufficiently large work, bound the number and size of pieces, and schedule expensive pieces first.
3. Reuse a bounded worker team and let the caller participate in the queue.
4. Isolate mutable per-worker state and use immutable inputs / per-index outputs where possible.
5. Measure wall time, total work, wait time, slowest task and per-stage costs separately.
6. Compare serial and parallel outputs under a deterministic test protocol.
7. Keep experiments isolated from the production integration path and fail closed when compatibility cannot be established.

**Recommendation:** retain this as a source-backed design reference for a future, opt-in Adaptive Execution Policy inside the Factory's existing execution adapter. Do not introduce a second orchestrator, do not modify current execution or evidence-gate behavior, and do not transplant UnhobbleX's Windows hooks.

## 2. Scope and evidence boundary

This review inspected the public GitHub export at the source snapshot above, including:

- `loader/par.c`, `loader/par_280.c`, `loader/par_273.c`, `loader/par_ctl.c`, `loader/par_prof.c`, `loader/par_bench.c`, `loader/par_bench.h`, `loader/par_packet_clone.h`;
- `playground/independent/parallel.h`, `fluid_solver.h`, `fluid_test.cpp`, `fluid_bench.cpp`, `world_test.cpp`;
- `scripts/test_release.py`, `scripts/test_release_privacy.py`, `release/run_checks.ps1`, `DEVELOPMENT.md`, `README.md`.

This was a static source audit through the public repository. No Windows build, game runtime, CPU benchmark or independent reproduction of the README's performance figures was performed here. The public development guide states that SDK-based simulator and game-integration harnesses used during research are not part of the minimal public export. Therefore, this report verifies the presence and structure of the inspected public source, not full runtime correctness or the advertised speedups.

The public export describes itself as a deliberately minimal release snapshot. It says historical notes, raw measurements and work-in-progress research remain in a private working repository. The upstream export commit message identifies private source commit `bed07de77da199d22533dc672cd8aab19d8a40c4`, but that private commit was not accessible for this review.

## 3. Findings

### 3.1 Adaptive cost prediction and task splitting

Primary implementation: [loader/par.c](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/loader/par.c).

The PhysX 2.8.3 path estimates a packet's cost using the previous measured cost for the same fluid/cell key when that observation is no more than 40 calls old. It scales that cost by the current-to-previous particle-count ratio, clamped to 0.5x–2.0x. When no recent observation exists, it uses a global smoothed per-particle estimate.

The inspected default tuning values include:

- approximately 150 microseconds as the minimum predicted workload worth waking the pool for;
- approximately 80 microseconds as the task-size floor;
- a split threshold of 600 particles;
- a 300-particle chunk heuristic for large packets;
- at most 64 pieces per packet in the normal path;
- a bounded clone count.

These are project-specific tuning values, not recommended Factory defaults. The scheduler computes a target task duration from predicted total work and available threads, then splits large packets to approach that target. It sorts tasks by descending predicted cost before dispatch, reducing the chance that one expensive tail task holds up the entire batch.

The code also learns from serial calls, so small jobs initially left serial can update the predictor for later calls. If the pool is already occupied by another scene, the hook uses the original serial path instead of starting a competing job.

**Transferable lesson:** make dispatch a measured admission decision. Cost prediction, batching, bounded splitting, heavy-first ordering and serial fallback should be explicit policy decisions, each with a recorded reason.

### 3.2 Worker pool and isolated execution state

Primary implementation: [loader/par.c](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/loader/par.c), [playground/independent/parallel.h](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/playground/independent/parallel.h).

The PhysX path creates a bounded helper pool and reuses it. The game/physics caller is also a participant; workers and the caller claim work through an atomic incrementing task index. Each PhysX helper has a private shadow context, initialized with the core's constructor and refreshed from the live context before executing a batch.

The independent playground uses a separate C++ worker pool. It publishes a generation number, distributes index ranges in fixed-size chunks through an atomic counter, lets the caller process work too, spins briefly for short jobs, then waits on a condition variable. The fluid solver uses per-particle writes and staged reads so task ownership can vary without changing which output element is written by a given input index.

These are two different implementations for two different domains. The playground pool is not a drop-in replacement for the PhysX worker pool.

**Transferable lesson:** use bounded reusable workers, immutable task inputs, explicit output ownership, a join/barrier before aggregation and a serial path for small jobs.

### 3.3 Defensive splitting and safe degradation

Primary implementation: [loader/par_packet_clone.h](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/loader/par_packet_clone.h), [loader/par.c](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/loader/par.c).

Packet cloning checks the source cell range, integer bounds, linked-list consistency, shape-count limits and allocation capacity. Its arena has a fixed upper bound. If a split plan cannot be built, the caller discards the partial split plan and reverts that packet to one original unsplit task. This is an important safe-degradation pattern: optimization failure does not silently become data loss or a partial result.

**Transferable lesson:** task decomposition must be transactional. Build and validate the full split plan before exposing it to workers; otherwise revert to the intact task or mark it blocked.

### 3.4 Profiling and timing boundaries

Primary implementation: [loader/par_prof.c](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/loader/par_prof.c).

The optional profiler is enabled explicitly. It reads the engine's profiler data through a documented scene boundary, after the fetch-results call, rather than reading arbitrary mutable simulation state from an unrelated thread. It has a warm-up window, resets counters between reporting windows, sorts zones by self time and reports both self and hierarchical time. If the profiling hook detects an exception, it restores the original vtable function and disables itself.

Support is restricted to recognized PhysX core families and verified vtable layouts. The implementation disables itself for unsupported core identities.

**Transferable lesson:** instrument only through safe observation points; separate optional diagnostics from functional execution; record warm-up and reset boundaries; disable instrumentation when its assumptions are not met.

### 3.5 Benchmark data model

Primary implementation: [loader/par_bench.h](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/loader/par_bench.h), [loader/par_bench.c](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/loader/par_bench.c), [playground/independent/fluid_bench.cpp](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/playground/independent/fluid_bench.cpp).

The native benchmark separates wall time, summed worker time, waiting time, slowest task, number of tasks, number of helpers and serial-fallback reasons. Reset/read are documented to occur only when scene threads have joined and no physics work is in flight. Benchmark aggregation is protected by a critical section.

The fluid benchmark runs a fixed-step workload, discards the initial 60 steps from its timing sample, and reports mean, p95 and worst observed step time against a 60 Hz frame budget. It also reports stage timings, finite-state count, a state checksum and simple quality summaries.

**Transferable lesson:** benchmark the work and the scheduler overhead separately. Record warm-up, sample count, tail latency, failed/serial jobs, environment and output fingerprint. A single average or a headline speedup is insufficient.

### 3.6 Deterministic and safety tests

Primary implementation: [playground/independent/fluid_test.cpp](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/playground/independent/fluid_test.cpp), [playground/independent/world_test.cpp](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/playground/independent/world_test.cpp).

The fluid tests compare state vectors from fixed-step runs with 1, 2, 4 and 12 fluid worker threads. They also exercise particle caps, finite values, floor and wall collisions, coincident particles, dense-particle stress and bounded impulses on rigid bodies. World tests check authored transforms, collision surfaces, map gaps and openings.

The bitwise comparison is evidence for the tested solver, workload and build environment only. It does not prove cross-platform, cross-compiler or whole-engine determinism.

**Transferable lesson:** create a serial reference, compare parallel results under identical inputs, and test safety constraints as well as output equality. Use bitwise equality only where the numerical contract justifies it; otherwise define explicit tolerances and invariants.

### 3.7 Release and privacy boundary

Primary implementation: [DEVELOPMENT.md](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/DEVELOPMENT.md), [scripts/test_release.py](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/scripts/test_release.py), [scripts/test_release_privacy.py](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/scripts/test_release_privacy.py), [release/run_checks.ps1](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/release/run_checks.ps1).

The release process uses an explicit source allowlist, freezes and hashes source bytes, builds from a fresh copy, scans the actual export and archives, and avoids exposing the final upload directory until required steps pass. The tests use synthetic fixtures for path traversal, missing files, private metadata, tokens and archive contents. The Windows public checks exercise selected synthetic behavior and explicitly state they do not modify real game files.

The development guide also describes limitations: the native loader is 32-bit Windows code; the panel targets .NET Framework 4.x; builds are documented for Visual Studio 2022; and public checks do not certify every physics path because some private simulator/integration harnesses are absent.

**Transferable lesson:** the release boundary should be a frozen, explicit, hashed set of reviewed files. Unit/synthetic checks and runtime acceptance must remain separate evidence levels.

### 3.8 Alternate scheduling path for PhysX 2.8.0 / 2.8.1 / 2.7.3

Primary implementation: [loader/par_280.c](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/loader/par_280.c).

This path uses a different integration strategy because these PhysX builds do not expose the same packet loop as the 2.8.3 path. The original collision stage runs its serial setup and builds its packet/shape records, while an intercepted per-packet call stores a task descriptor in a thread-local queue. The descriptor copies the arguments and also copies two words from a stack slot that the original stage reuses for subsequent packets. After the stage returns, a flush routine narrows the stored records into independent particle-index ranges and invokes the original packet function on the worker pool.

The work unit is not simply particle count: it is the sum of particle/shape record counts. A small per-fluid cost table estimates microseconds per work unit and updates it with a smoothed measurement (70% previous estimate, 30% newly observed per-unit work). The target piece duration is derived from predicted total work and thread count, with a 100 microsecond floor and a maximum of 64 pieces per packet. Pieces are sorted heaviest first. The main thread also participates, and a global busy guard sends overlapping scene work down the serial path.

**Transferable lesson:** there is no single universal splitting algorithm. Estimate work in the units that actually drive cost for each task family. When an upstream stage builds temporary or stack-backed records, copy the required task state before that storage is reused, then execute only after the serial setup phase has completed.

### 3.9 Shadow verification, exactness checks and self-disabling caches

Primary implementation: [loader/par_283_tri.c](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/loader/par_283_tri.c), [loader/mafia_query_cache.h](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/loader/mafia_query_cache.h), [loader/par_273.c](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/loader/par_273.c).

Three separate techniques are visible:

1. **Check-before-skip:** the triangle optimization has a check mode that still executes the original native test. It independently evaluates whether the optimized predicate would have skipped that test, then checks both the return value and the relevant output-memory region. A candidate skip that would have had an effect is counted as a mismatch. Only the separate skip mode omits the native calculation. Non-finite inputs and unusable radii stay on the original path, and a code-signature mismatch leaves the original function unchanged.
2. **Verify cached results:** the Mafia query cache is scoped to a collision-dispatch epoch rather than reused indefinitely. Its key includes the query geometry and relevant model/mesh state. In verification mode every cache hit is re-executed natively; in the regular mode a periodic sample is re-executed. The cached result is compared with the native result and associated state. A mismatch disables the cache for the process. Allocation failures and ineligible queries bypass the cache and call the native function.
3. **Equivalent helper replacement with fallback:** the Cryostasis path replaces a bitwise CRC helper with a table-based equivalent and a finite-value floor helper with SSE4.1 when the CPU supports it. Disabled mode, unsupported CPU capability and NaN/infinity inputs use the original function. The source comments state that the results were checked bit-for-bit by a private minisim test; that test harness is not part of the public export, so this audit cannot independently inspect its test cases.

**Transferable lesson:** optimizations and caches should have a shadow-validation path, a bounded verification sampling policy, mismatch counters, and an immediate native/original fallback. The baseline must remain callable until the optimized path has sufficient evidence. This applies to Factory caching and computation shortcuts as a design pattern; it does not authorize caching unverified evidence or suppressing independent verification.

### 3.10 Cloth scheduler: shared multi-job execution and per-phase tuning

Primary implementation: [loader/par_cloth.c](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/loader/par_cloth.c).

This is the most sophisticated scheduling path in the public export. Unlike the packet schedulers, it handles several independent cloth systems that may be stepped concurrently by different scene threads.

**Shared multi-job pool.** The implementation has a fixed worker team (up to 31 helpers) and eight static job slots. A scene thread claims a free slot, fills its task list, opens the job and releases helper permits through one semaphore. A worker wakes, scans all open jobs, takes a reference before inspecting a job, and joins only while the job remains open and its per-job helper limit has not been reached. The owner participates in the same atomic task queue, closes the job when its own queue is drained, waits for outstanding references to reach zero, and only then releases the slot for reuse. If no job slot is available, the phase stays on the scene thread. This reference-counted close-before-reuse protocol protects the task list while multiple scene threads share the pool.

**Phase barriers and ordered side effects.** Cloth work is divided into five stages: prepare, pre-step, state/contact generation, solver iterations and finish. Each stage completes before the next stage begins. Some broadphase/recorder operations cannot safely happen in arbitrary worker order, so the Arkham path can defer them and replay them in the original sequence on the owning thread after the parallel phase. The code includes a bounded queue and a logged overflow path; that overflow path passes extra calls through in thread order, so a reusable system should instead make queue-capacity failure an explicit fallback condition if deterministic replay is required.

**Adaptive helpers per phase.** The cost model uses particles multiplied by iteration count (or a one-unit task for phases without iterations), with separate learned microseconds-per-work-unit for each phase. A candidate sweep tries helper counts `1,2,3,4,5,6,7,8,10,12,16,20,31` during initial learning, repeats shorter sweeps periodically, and probes the current best at plus or minus one helper between sweeps. Per-helper efficiency is smoothed with an 85% prior / 15% new sample; a candidate replaces the current best only when its measured wall-time-per-unit is more than 3% better. It can therefore learn that one phase benefits from more helpers while another phase is limited by allocator contention and should use fewer.

The more granular per-scene and per-cloth learning modes are explicitly opt-in: `g_model_mode` defaults to 0; mode 1 learns per scene, and mode 2 learns per scene plus per cloth, using a per-cloth sample only while it is no more than 40 steps old. Do not treat this experimental tuner as an already-on default feature.

**Reasons to stay serial.** The hook records why it retains the original path: disabled, only one cloth (unless a separately enabled supported split can subdivide it), unsupported workload, below the measured work threshold, or a previous parallel run that failed to scale. Systems with work below the configured threshold stay serial. When the measured parallel wall time is above 80% of the serial wall time, the path generally falls back to original execution, with periodic re-evaluation. Unsupported/hardware cloth is not forced through this CPU scheduler.

**Single-cloth split with dependency repair.** Arkham's phase-3 contact generation is a special case. The serial loop has a hidden stack-residue value that can flow from one particle to the next and affect a triangle-mesh comparison. The implementation therefore does not blindly cut a cloth into ranges. It plants a candidate incoming value, records the comparison interval for each particle, executes bounded particle ranges, then walks particles on the scene thread in serial order. A particle whose recorded comparisons could differ under the true incoming value is restored from a snapshot and rerun; the true residue then continues to the next particle. Cloths with unsupported shape arrangements remain unsplit. This is a highly specialized speculative-parallelism/repair technique, not a general pattern to copy without a formal dependency proof.

**State checking.** `PXPAR_CLOTHHASH=1` enables a rolling hash over particle records after each cloth-system step, excluding only documented pointer/padding words. The source comments state that this was used to compare serial and parallel state. That runtime evidence and the simulator fixtures are not part of the public export, so the present audit can verify the hash mechanism but cannot independently reproduce the equality claim.

**Transferable lesson:** a shared executor can support concurrent parent jobs if it has explicit slot ownership, references, a close-and-drain barrier and bounded admission. Tune concurrency per workload phase, not only per project. Preserve order for side effects, and treat hidden cross-item state as a dependency until disproven or safely repaired. Keep the more advanced tuner in shadow/opt-in mode until representative measurement establishes a gain.

### 3.11 Borderlands 2 queue capture and transform snapshots

Primary implementation: [loader/par_bl2.c](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/loader/par_bl2.c).

Borderlands 2 has a related but distinct PhysX 2.8.4.6 path. The original stage uses one mutable collision slot and one shape-transform vector sequentially for all packets. The hook lets the original stage perform its setup, but redirects the per-packet call into a collection queue. At capture time it snapshots the transform vector into a reusable arena, because the original stage will overwrite that vector for the next packet. After collection, queued packets run against worker-local shadow contexts and collision slots; each task gets a private vector header that points to its captured transform snapshot.

This is a useful example of separating a serial setup/capture phase from parallel execution while preserving short-lived inputs whose owning buffer is reused upstream. The global busy guard prevents a second concurrent stage from mutating the shared collection state; it stays on the native serial path.

The task scheduler reuses the cell-cost predictor approach, splits large packet ranges, sorts expensive work first and lets the caller share the atomic task queue. If packet cloning exceeds the shape-node limit, it discards the partial split plan and runs that packet as one original task. If the number of captured calls differs from the original packet count, it records a mismatch and executes the captured calls serially in order rather than entering parallel execution.

The public code also exposes resource-hardening gaps: the collection queue's `realloc`, arena block `_aligned_malloc`, task-array `malloc` and clone-array allocation are not all checked before later dereference/use. These are static source observations, not reproduced crashes.

**Transferable lesson:** when work depends on mutable upstream scratch data, snapshot the minimum required immutable inputs at the exact handoff boundary. Validate that the capture contract matches the original work count. On mismatch or an incomplete split plan, do not parallelize; retain the intact serial path. Resource acquisition and snapshot construction must fail atomically before a batch is published.

### 3.12 Adaptive budget for non-critical work

Primary implementation: [loader/par_bl2_live.c](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/loader/par_bl2_live.c).

The live Borderlands 2 bridge contains a frame-budget controller for cosmetic particle emissions, explicitly not for gameplay physics. It smooths frame-time observations with an exponential response (`alpha = 1 - exp(-dt / 0.4)`). When the smoothed frame time exceeds 20 ms, it reduces the emission multiplier exponentially, down to a floor of 1x. When frame time stays below 18 ms, it waits two seconds and then recovers the multiplier gradually toward 16x. Between the two thresholds, recovery is reset; invalid timing samples do not increase the budget.

The bridge also enforces one owner for Mode 3: it yields to an installed Python bridge and disables itself while a Python test scene owns the control block. Native test scenes use their own explicit ownership path. This avoids two independent controllers mutating the same runtime state.

**Transferable lesson:** separate critical work from optional work, use smoothed load signals and hysteresis to avoid oscillation, reduce optional work faster than it is restored, and establish a single owner for mutable control state. This is potentially useful for non-critical background work in Jarvis / Android UI or infotainment overlays, but it is not a justification to shed evidence validation, user commands, voice interaction, simulation correctness, or other critical work. The numeric thresholds are game-specific and must not be copied as device defaults.

### 3.13 Reproducible release and privacy boundary

Primary sources: [DEVELOPMENT.md](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/DEVELOPMENT.md), [release/source-files.txt](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/release/source-files.txt), [tools/release.py](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/tools/release.py), [scripts/test_release.py](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/scripts/test_release.py), [scripts/test_release_privacy.py](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/scripts/test_release_privacy.py), [release/run_checks.ps1](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/release/run_checks.ps1).

The release contract is unusually explicit:

- `release/source-files.txt` is a path-by-path allowlist, not a glob. The guide says the public export contains exactly two Markdown guides and excludes private research notes, historical audits and raw measurements.
- The release builder freezes and hashes the selected source bytes, builds from a fresh copy, derives embedded-resource expectations from the build command, extracts and hashes those resources without executing the panel, and compares them with their source inputs.
- It records release identity using the requested version, aggregate source fingerprint and executable hash. A source build alone is not treated as proof of the final package.
- The pipeline avoids exposing the final upload directory until required steps pass. The synthetic tests cover path traversal, absolute paths, case collisions, missing inputs, frozen-snapshot behavior, unexpected docs, archive contents, embedded executables/scripts and privacy failures.
- Privacy tests include synthetic tokens, private keys, personal paths, archive contents and compressed content. The guide explicitly warns that these checks cannot prove the absence of arbitrary unknown secrets.
- The documented Windows checks use synthetic game paths / mode-switch behavior and state that no game files are modified. The guide also warns against unrestricted test discovery in the larger private checkout because some legacy scripts may require proprietary runtimes or perform integration work at import time.

**Transferable lesson:** Factory release and evidence-export workflows should use explicit path allowlists, content-frozen snapshots, source and artifact hashes, archive inspection, privacy scans on the actual staged output, and a final upload gate. Synthetic contract tests, local builds and real runtime acceptance should be reported as different evidence levels. Do not copy UnhobbleX's two-document publication policy; copy the auditable boundary and tailor the allowlist to each Factory product.

### 3.14 Optional sampling profiler for multi-stage workloads

Primary implementation: [loader/par_cloth.c](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/loader/par_cloth.c).

The cloth path also contains an opt-in sampling profiler, activated by `PXPAR_CLOTHSAMPLE=1` or a diagnostic marker file. The diagnostic thread samples approximately every 150 microseconds by default (a marker-file run uses a slower 1,000-microsecond interval). It only targets threads currently marked as executing a cloth task, briefly suspends each, reads the instruction pointer and optionally a caller address, resumes the thread, and then updates a preallocated histogram. Logging and heap work are kept outside the suspended interval. Samples are categorized by pipeline phase (prepare, pre, state, solve, finish, serial) and reported by hot instruction/caller.

The source explicitly warns that the sampling profiler is diagnostic-only and that timings from a sampling run are not representative. It is not enabled in normal runs.

**Transferable lesson:** profiling should be stage-aware and should minimize its own work inside critical sections. Report sampling mode and measurement overhead alongside results. Do not copy the Windows `SuspendThread` implementation into Factory or Android production paths; use platform-native profilers / tracing for live systems and keep invasive sampling confined to controlled debugging sessions.

### 3.15 Collision-dispatch-scoped cache with differential verification

Primary sources: [loader/mafia_query_cache.h](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/loader/mafia_query_cache.h), [loader/par.c](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/loader/par.c).

The query cache is more constrained than a typical LRU/TTL cache:

- It only activates for a verified 2010 Mafia II core, only in Mode 3, only at the expected native return site, and only while a collision-dispatch epoch is active.
- `hook_ce60` allocates a new epoch for one dispatch. The dispatch stores that epoch in its task job; each worker installs the job epoch in thread-local state around its native packet task and restores the previous epoch in a `finally` block. This makes cache entries shareable across tasks of one dispatch but not across later simulation dispatches.
- The key includes the query box, model and mesh identities, model flags, triangle count and backing pointers, query flags and option. Cached output includes triangle results and associated native container/state fields. A busy entry, unrecognized caller, unsupported argument combination, tiny mesh, allocation failure or uncacheable result goes to the native implementation.
- The table is bounded: 256 sets × 2 ways, with at most 512 cached triangle results per entry. Meshes with fewer than 32 triangles bypass the cache because the native traversal is cheaper than hashing/copying.
- In normal mode, one of every 64 cache hits **per worker thread** is checked by running the original function and comparing the result, output pointer, count, triangle list and relevant state fields. Check mode verifies every cache hit. A mismatch increments telemetry and disables the cache for the rest of the process.
- The installer checks the expected function bytes, resize routine and caller signature. An unsupported binary remains on the native path.

**Transferable lesson:** cache validity should be scoped to a precise execution epoch, with all relevant input identity and output invariants represented. Share the epoch explicitly with workers; do not make a cache global just because the computation is read-only. Add bounded hit sampling against an authoritative baseline, counters for bypass reasons, and a one-way self-disable on mismatch. In Factory this is relevant only to deterministic, pure/local computations; a cache hit must never upgrade evidence status, bypass source provenance, or replace independent verification.

### 3.16 Conservative state reuse, wake conditions and budgeted revalidation

Primary sources: [loader/mafia_debris_sleep.cpp](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/loader/mafia_debris_sleep.cpp), [loader/mafia_update_policy.h](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/loader/mafia_update_policy.h).

The Mafia II / Last Light debris module is not a generic object cache. It stores a conservative history row for a native particle and uses it to avoid repeating selected collision work only while the physical state remains demonstrably stable.

**Identity and freshness.** A history row is associated with a particle-system owner and particle ID. Reuse requires the same generation, a recent observation (under 250 ms), finite lifetime data and matching lifetime. The standard path additionally checks collision geometry (including transforms and shape data), physical parameters and stable contact state. The geometry hash is bounded by an upper limit on transform records and linked-list traversal. A changed identity, epoch, lifetime, geometry or physical parameter resets or invalidates the reuse state.

**Wake / invalidate conditions.** A supposedly resting particle wakes when its position moves beyond the displacement threshold, its input velocity diverges from the timestep-normalized expected velocity (impulse), or a scheduled support probe shows it is no longer supported. Small gravity / timestep residuals and contact-flag churn do not automatically count as an impulse. An age-only fallback still requires actual support, finite position/velocity and low output speed; airborne particles are not frozen merely because they are old.

**Staggered probes and bounded maintenance.** Support-probe deadlines are deterministically staggered from owner/cell identity over a 2-second period. The path caps probes at 64 rows per packet/visit and limits deferral to 500 ms. This prevents a large resting population from revalidating all at once. If a probe is deferred, the row can remain frozen only within that explicit budget. Movement and impulse wake paths are evaluated before the deferral logic.

**Safe packet fallback.** The optimization clones only the packet metadata and validated linked shape nodes required for awake ranges. It checks shape count, list links, particle limits, timestep and allocation. If cloning or validation fails before native work is modified, it invalidates the partial history observations and sends the untouched original packet through the native collision routine. This is another example of all-or-nothing optimization fallback.

**Rate reduction is separate from movement cadence.** An optional collision-rate policy starts only after at least 1 second of simulation grace, only for stable static support, and at most skips every other eligible collision while the step is no slower than the configured 60 Hz boundary. A detected disturbance imposes a 0.5-second native-check hold. It does not reduce particle movement/integration cadence or alter particle lifetimes. Forced-freeze debug mode is explicitly different and is not the normal quality policy.

**Quiet cloth quality policy.** `mafia_cloth_policy.h` is a small platform-independent policy header. It smooths frame time with a 0.4-second response, uses a narrow hysteresis band around the target frame time, decreases the allowed solver-iteration fraction only after at least 10 samples and 0.5 seconds of sustained over-budget time, and restores quality more slowly after 2 seconds under budget. Its adaptive range is 40–85% of authored iterations, with a hard minimum of four; a fixed benchmark/user budget is a separate mode. The controller discards frame samples when the window is not the foreground owner unless a test/benchmark/background mode makes those samples meaningful.

A separate optional quiet-cloth path samples 16 evenly spaced particle positions, and only trusts its short history when cloth identity, particle-buffer bounds, authored iteration count, mode epoch and observation age all still match. It must observe roughly one second below 0.05 units/second before halving the current iteration count (minimum four); once quiet, it uses a wider 0.25 units/second hysteresis threshold to avoid rapid toggling. Observed movement restores the normal budget on the next policy decision. The code adjusts iterations for one native call and restores the authored values in a `finally` block.

**Transferable lesson:** expensive work may be skipped only with a state-validity contract, explicit wake/invalidation conditions and bounded revalidation. Spread maintenance probes to avoid synchronized spikes. For Factory, the analogous validity key should include content hash, source revision, policy/model version, permissions and execution epoch; re-check expiry and invalidation events, and fall back to the authoritative computation on uncertainty. For Jarvis / AVTOY, only optional background or cosmetic work should be quality-throttled; voice input, commands, safety checks, file integrity and core state updates remain on the critical path. Do not copy game-specific motion thresholds or reduce actual user-visible update cadence without a separate product requirement.

**Test evidence boundary:** the public standalone CMake suite contains independent fluid/world and standalone cloth behavior tests, but does not include dedicated unit tests for `mafia_cloth_policy.h` or the Windows Mafia debris hooks. Those policies and hooks are therefore source-inspected here, not independently executed. The public development guide also describes separate private simulator/integration fixtures that are not in the public export.

### 3.15 Exact-scope cache: useful safeguards and review questions

Primary source: [loader/mafia_query_cache.h](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/loader/mafia_query_cache.h).

The Mafia collision-query cache is deliberately narrow: one verified game build, one call site, one Mode 3 path, and one joined collision dispatch. Its key includes the oriented-box bytes, model and mesh addresses, model flags, triangle count and backing pointers, plus query flags. It uses a fixed 256-set / 2-way table and stores at most 512 triangle indices per entry. Small meshes, unsupported call shapes, busy slots, allocation failures and oversized results bypass to the native function. A thread-local dispatch epoch prevents reuse across dispatches. A cache hit is re-verified against the native result every 64th hit (or on every hit in verification mode); any mismatch globally disables the cache for the process.

This is stronger than a conventional performance cache because correctness is continuously checked against the authoritative implementation and failure returns to native execution. It also makes the cache's scope explicit instead of assuming pointer identity is globally stable.

**Review questions before borrowing this pattern:** (1) Are all key fields sufficient to capture mutable inputs, not merely object addresses? (2) Is the epoch advanced at every lifecycle boundary where reuse becomes invalid? (3) Are cache publication and slot ownership correct under the target memory model? (4) Does a verification mismatch disable all future shortcuts before another stale hit can occur? (5) Can the original path be called safely after a failed cache write or verification? The source is Windows/MSVC-specific and this audit did not reproduce its runtime behavior; these are design-review questions, not reported defects.

**Factory transfer:** use only for deterministic, read-only derived results with explicit versioned inputs and an authoritative fallback. Prefer content/version keys over raw pointers. Add sampled shadow verification, a global circuit breaker, and counters for hit/miss/bypass/mismatch. Never cache evidence decisions, ACL outcomes, task state transitions, or other security-sensitive mutable decisions.

### 3.16 Worker-pool memory publication and exception boundary

Primary source: [playground/independent/parallel.h](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/playground/independent/parallel.h).

The independent playground pool publishes a new generation under a mutex and uses release/acquire atomic operations to make the job fields visible to workers. The owner initializes `call`, `context`, `total`, `grain`, `next` and `active` before publishing. Workers briefly spin, then wait on a condition variable with a generation predicate. Each range is claimed by atomic `fetch_add`; the caller also participates. Worker completion decrements `active`, and the caller waits until it reaches zero before returning from `run()`. Resizing stops and joins the old team before creating the new one.

This is a compact example of a fixed-team, generation-based barrier protocol. It depends on strict usage: one owner calls `run/resize`, no concurrent calls mutate the pool, and the callback must not throw across a worker thread. The source does not contain an exception transport / cancellation protocol; a throwing callback in a worker would escape the thread entry and can terminate the process. That is a static API limitation, not a reported runtime test failure.

**Factory transfer:** define the executor contract explicitly: owner thread, job lifetime, publication barrier, cancellation semantics, callback exception capture, join guarantees and shutdown behavior. For Python CPU-bound work, benchmark processes rather than assuming a C++ thread pool's scaling; for I/O/model calls, use bounded async concurrency instead of this CPU worker design.

### 3.17 Different workloads require different scheduling and ordering contracts

The source uses distinct implementations rather than a single universal pool:

- PhysX 2.8.3 fluid packets: split packets into bounded tasks, estimate cost, sort heavy-first and let workers claim indices.
- PhysX 2.8.0 / 2.8.1 / 2.7.3: queue packets while the native stage is running, then dispatch a separate collision-stage job; piece size is time-based.
- Cloth: shared pool across multiple concurrently open scene jobs, per-phase barriers, adaptive helper count and a serial participation path.
- Independent playground fluid: fixed worker team and per-index writes, with a stated deterministic contract for its own solver.

The Cloth source documents an actual ordering failure: several cloth tasks appended operations concurrently to a recorder that used an unprotected vector. Entries were lost or torn, followed by a later access violation. The repair collects operations per task, orders them by original cloth/task sequence and replays them on the scene thread after the parallel phase. If the bounded buffer overflows, extra operations are forwarded under a critical section in arrival order and an overflow counter is raised; the normal deterministic replay guarantee is therefore not silently claimed for the overflow tail.

**Factory transfer:** concurrency must be attached to a workload-specific contract, not simply to a function name. Distinguish:
1. pure independent calculations (parallel by item);
2. read-only I/O fan-out (bounded async);
3. ordered side effects (collect then commit/replay serially);
4. shared-state transactions (single-writer or explicit transaction protocol);
5. model-provider calls (rate-limited, cancellation-aware and cost-aware).

Do not parallelize a pipeline stage until its reads, writes, side effects and ordering requirements are enumerated.

### 3.18 Adaptive cost model: estimate, gate, probe, measure, and fall back

Primary sources:
- [loader/par.c](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/loader/par.c)
- [loader/par_280.c](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/loader/par_280.c)
- [loader/par_cloth.c](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/loader/par_cloth.c)

The 2.8.3 fluid path uses a per-fluid/per-cell cost history with a short validity window (40 calls). It predicts packet cost from the previous measured cell cost, scales cautiously when particle count changes (bounded 0.5x–2x), and falls back to a global average-per-particle estimate when the history is absent/stale. It learns from serial calls too, so a workload initially classified as small can become eligible for parallel execution later. If predicted total work is below `g_min_us`, it runs the original serial path and measures that run. Otherwise it builds tasks whose predicted duration is about half a thread's fair share, but not below a configurable target floor; packet splitting is bounded by a max piece count and clone cap. If the clone cap would be exceeded, it relaxes the target (multiplies by 1.5) and replans rather than allocating unbounded tasks. A pool-busy condition falls back to serial.

The 2.8.0/2.8.1 path estimates time from a per-object cost model, sizes pieces by a time target (about one quarter of fair per-thread share, at least 100 microseconds), caps pieces per definition, and uses an EMA (70% previous estimate / 30% new measured cost). It separately reports original-stage queue construction and parallel collision time.

The Cloth model is more advanced and importantly opt-in: `g_model_mode` defaults to 0 (legacy); modes 1 and 2 enable per-scene and per-cloth learning. In model mode it keeps per-phase efficiency for helper counts, initially sweeps a bounded candidate set, periodically re-sweeps, and probes the current best ±1. The score is measured wall time per work unit and smoothed with an EMA (85% old / 15% new); a candidate replaces the current best only when it is more than 3% better. Per-cloth/per-phase cost estimates have a 40-step freshness window. The actual number of workers that joined is used for measurement, not merely the requested count. The helper cap is also bounded by task count and pool capacity.

**Key distinction:** the model does not simply maximize thread count. It learns where the phase stops scaling (e.g. allocator contention), can settle on fewer helpers, and can record the scene-thread-only path as a candidate. The code comments say the more complex model remains opt-in until representative workloads establish a gain.

**Factory transfer:** define a scheduler policy with five explicit stages: (1) cheap initial estimate, (2) minimum-work gate, (3) bounded chunk plan, (4) measured outcome including queue/wait/slowest-task overhead, (5) periodic controlled probe with hysteresis. Keep independent models per workload class/phase, not one global model. Always retain serial/async fallback and cap both task count and memory. Do not copy UnhobbleX's numerical thresholds: its microsecond values are specific to its Windows PhysX call paths and must be learned from Factory's own measurements.

**Factory experiment proposal:** for three read-only federated adapters, compare sequential execution with bounded fan-out at concurrency 1/2/3 and, only if justified, a process-based CPU path. Measure p50/p95 wall latency, total CPU time, memory, queue/wait overhead, exact ordered result parity, ACL parity and error parity. Use paired repeated runs on the same query corpus. Select a higher concurrency only if it beats the lower setting by a predeclared practical margin and does not regress correctness or resource limits. Keep sequential output authoritative until the experiment is independently verified.

### 3.19 Drift detection, stale learning, and serial fallback

The Cloth system has two distinct learning layers; they should not be conflated.

1. `SysLoad` tracks recent system-level work, serial wall time, and parallel wall time. The parallel wall estimate is smoothed with an 80/20 EMA. When a recent parallel estimate is worse than 80% of the remembered serial wall time, the dispatcher selects reason 5 ("does not scale") and executes the original serial path. On that serial path, both `work_us` and `ser_us` are refreshed from the measured wall time. This gives the next dispatch a fresh serial comparison point. The check is skipped on every 64th step by the `steps & 63` condition.
2. The optional `SceneCost` model learns per-phase/per-helper efficiency. It resets when scene owner, cloth count, cloth identity/range, or requested thread count changes. Per-cloth samples are considered fresh for 40 steps. Periodic sweeps and local +/-1 probes continue to test whether a different helper count is better.

The system-level no-scale fallback is separate from the optional helper-count optimizer. It is not proof of a universal concept-drift detector: it compares aggregate timings against a recent serial baseline, and its 80% threshold is a project-specific policy. The public source does not establish that the optional model is enabled by default; `g_model_mode` defaults to 0.

**Factory risks to test:** abrupt workload regime changes, gradual drift, alternating small/large requests, cold-start and warm-up bias, noisy CPU contention, and oscillation around the serial/parallel boundary. A single EMA can lag after a regime change; a single threshold can cause mode flapping if measurements hover near its boundary. These are engineering risks inferred from the policy shape, not reported UnhobbleX failures.

**Factory policy proposal:** maintain separate short- and long-window estimates per workload class; require a minimum sample count; use a deadband and minimum dwell time before changing execution mode; detect drift from normalized prediction error; invalidate or down-weight stale samples after material workload/schema changes; and retain a hard resource/correctness fallback. The sequential baseline remains authoritative in the first shadow experiment. Log every mode transition with the reason, estimates, sample counts, resource pressure, and observed outcome.

**Falsifiable test matrix:** stationary-low, stationary-high, low-to-high step, high-to-low step, gradual ramp, alternating bimodal, injected latency/noise, CPU contention, and missing/stale history. Compare a static policy, one-window EMA, two-window drift detector, and hysteretic policy. Report transition count, time-to-detect, false switches, p50/p95 latency, CPU, peak memory, and exact result/ACL/error parity. No scheduler should be selected from average latency alone.

### 3.20 Shared worker pool across concurrent systems: capacity, admission, and fairness

Primary source:
- [loader/par_cloth.c](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/loader/par_cloth.c)
- [playground/independent/parallel.h](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/playground/independent/parallel.h)

The Cloth implementation has one process-wide worker team (up to 31 helpers) and eight static job slots. Multiple ClothSystem phases can publish jobs concurrently. Workers wake from a semaphore and scan the fixed job-slot array; for each open job they take a reference, attempt to join up to that job's `max_helpers`, and drain its task queue with atomic index claims. The submitting scene thread also calls the same run loop and participates in the work. The owner closes the job and waits until all worker references have left before reusing its task memory.

Admission and fallback:
- A job slot is claimed atomically. If every slot is occupied, the phase uses a local job and executes on its scene thread rather than allocating unbounded shared jobs.
- If workers are already occupied by another system, fewer than the requested helpers may join; the measured joined count is used by the adaptive model.
- The worker team grows on demand under a pool-creation lock and is capped at 31 helpers.
- The pool is shared across systems, avoiding one dedicated worker team per scene.

Fairness limitation from source inspection:
- Workers scan job slots in ascending slot order and drain the selected job's task queue before scanning again.
- The inspected dispatcher does not show explicit per-project priority, weighted fair queuing, aging, deadline scheduling, or a global per-tenant CPU/memory quota.
- Heavy-first ordering is within a phase's task list; it is not cross-project fairness.
- The eight-slot admission cap bounds job metadata, but does not by itself bound total task memory or guarantee fairness.
- A saturated slot table deliberately causes caller-thread fallback; this preserves bounded admission but can increase latency on the submitting scene thread.
These are static properties of the inspected implementation, not reproduced starvation or latency failures.

Factory architecture mapping:
- `factory_runner/isolated_executor.py` creates disposable per-invocation workspaces and launches verification subprocesses. This is an execution-isolation boundary, not a global resource scheduler.
- `factory_runner/task_ledger.py` explicitly provides append-only storage and a single-writer lock; it is not an execution queue or resource coordinator.
- Therefore, do not overload Task Ledger with scheduling. A future coordinator should own admission, concurrency limits, fairness, cancellation/deadlines, and resource accounting; the ledger should record durable state and evidence.

**Factory coordinator design candidate (research only):**
1. Per-project bounded queues, with global admission limits.
2. Weighted fair scheduling or deficit round-robin across projects; age waiting tasks to prevent starvation.
3. Separate resource classes: CPU-bound, I/O-bound, provider/rate-limited, memory-heavy, and exclusive/shared-state.
4. Global and per-project limits for active workers, process count, memory reservation, and queued work.
5. Deadline/cancellation propagation and bounded shutdown; never silently convert a timed-out task into success.
6. Backpressure when queue or memory limits are reached; reject/defer explicitly rather than spawn unbounded processes.
7. Keep task-local adaptive tuning below the coordinator. The coordinator decides which project receives capacity; the local scheduler decides how a task uses its assigned capacity.

**Falsifiable multi-tenant test matrix:** one project with many tiny tasks; two projects with equal CPU work; one CPU-heavy project plus one latency-sensitive project; memory-heavy and CPU-heavy mixed load; provider throttling; one hung/cancelled worker; saturated queue/job slots; worker crash during a task; and project arrival/exit churn. Measure per-project throughput, p50/p95/p99 wait and completion latency, maximum starvation interval, CPU utilization, peak resident memory, queue depth, cancellation latency, worker restart cost, and correctness/evidence parity. A fairness policy is not accepted merely because aggregate throughput rises.

No Factory coordinator code is proposed in this research PR. First prototype should use synthetic read-only tasks and a deterministic scheduler simulator; only later consider a small isolated runtime experiment.

### 3.21 Deficit Round Robin, bounded backpressure, and worker recovery contract

Primary scheduling reference:
- [Shreedhar & Varghese, Efficient Fair Queuing Using Deficit Round-Robin (IEEE/ACM Transactions on Networking, 1996)](https://web.stanford.edu/class/ee384x/EE384X/papers/DRR.pdf)
- [Washington University technical report WUCS-94-17](https://repository.library.washu.edu/cse_research/339)

**DRR mechanics and limits.** Each continuously backlogged project queue receives a configured quantum at its service opportunity. Its deficit counter carries unused service credit forward; a task is dispatched only when its estimated cost fits the available deficit, then that cost is subtracted. When a queue becomes empty, its deficit is reset. This avoids ordinary round-robin's bias toward small tasks and offers near-fair throughput with constant-time scheduling work per serviced unit in the original packet setting. The original paper explicitly distinguishes throughput fairness from latency guarantees: basic DRR does not bound queueing delay. A large non-preemptible task can therefore wait through several rounds, and a high-priority deadline task needs a separate, bounded urgency policy rather than an unbounded priority bypass.

**Factory adaptation (proposal, not implementation).**
- Use a hierarchical scheduler: global project-level DRR first, then an optional per-project task-class scheduler. This prevents one project from multiplying its share by creating many task queues.
- Estimate service cost in a workload-specific unit. CPU-bound tasks can use measured CPU milliseconds; I/O/provider waits must use separate concurrency/rate-limit pools and must not consume CPU deficit as if wall-clock wait were CPU work.
- Keep resource dimensions separate: CPU/process slots, memory reservations, provider concurrency and exclusive resources each need independent admission constraints. A single scalar cost can hide memory exhaustion or provider quota violations.
- Apply weighted quantum only from explicit project policy. Add bounded aging/deadline promotion with a reserved service budget and anti-starvation limits; do not let arbitrary task-supplied priority values bypass project fairness.
- Define a maximum task quantum/estimated cost or split only when the task has a proven independent decomposition and deterministic join. Do not silently cap deficit below the largest accepted task cost, which could make that task permanently undispatchable.
- Keep both per-project and global queue bounds, including estimated queued bytes/resource demand. At a high-water mark, stop accepting or defer work with an explicit reason; resume only below a lower water mark (hysteresis). Never create an unbounded process/thread as an overflow response.
- Do not hold an execution worker while waiting for admission, provider quota, memory or another resource. Reserve the complete required resource bundle before dispatch, or acquire resources in one documented global order with rollback.

**Worker failure and retry semantics.** A timeout/heartbeat expiry is evidence that a worker stopped reporting, not proof that the task stopped or that its side effects did not occur. Each dispatch should carry a task ID, attempt ID, lease expiry, worker identity and monotonically increasing fencing token. On expiry, the coordinator must revoke the old token before another attempt can publish. Accept output only from the current token and only after validating the input fingerprint and output manifest. Retry automatically only for declared idempotent work; otherwise reconcile the prior attempt's output/side effects or leave the task in an explicit uncertain state for review. Cancellation should be cooperative first, then use a bounded hard-stop only for an isolated process; cleanup must release reservations after confirmed termination, not merely after a timeout event. A late worker must not be able to overwrite a newer attempt's output.

**Backpressure and failure tests required before a runtime prototype:**
1. One tenant floods tiny tasks while another submits a few large tasks; verify weighted service shares and bounded maximum starvation.
2. A task cost exceeds one quantum; verify deficit accumulation and eventual dispatch without integer overflow or permanent starvation.
3. One tenant reaches its queue count/byte limit; verify only that tenant is throttled unless the global limit is reached.
4. CPU is available but memory reservation fails; verify admission blocks before worker launch and does not leak CPU slots.
5. Provider concurrency is saturated; verify tasks wait outside CPU workers and provider limits remain respected.
6. A worker crashes before output, after writing a temporary output, and after external side effect but before acknowledgement; verify recovery is idempotent or marked uncertain.
7. An expired worker returns late after a retry has started; verify fencing rejects its stale completion.
8. Cancellation races with completion and with resource release; verify exactly one terminal state and no double-release.
9. Queue pressure oscillates around limits; verify high/low watermarks avoid rapid admission flapping.
10. A deadline task arrives during saturation; verify bounded promotion does not permanently starve ordinary project queues.

Metrics: per-project granted versus consumed service units, deficit balance, queue count/bytes, admission wait, p50/p95/p99 wait and completion latency, maximum starvation interval, reserved versus actual CPU/RSS, worker lease expiries, late/stale completions rejected, retry/uncertain outcomes, cancellation latency and resource-release lag.

**Decision:** DRR is a strong candidate for project-level throughput fairness, but not a complete Factory scheduler. Combine it with resource-specific admission, bounded queues/backpressure, separate deadline handling and lease/fencing-based recovery. This section is a literature-based design proposal; it is not evidence that UnhobbleX implements DRR (it does not in the inspected Cloth dispatcher), and no Factory scheduler code or benchmark was added.

### 3.22 Deterministic coordinator simulator — first executable model

Added a research-only standard-library Python simulator:
- research/UNHOBBLEX/simulator/coordinator_simulator.py
- research/UNHOBBLEX/simulator/test_coordinator_simulator.py

The model exercises project-level DRR service credit, separate CPU-slot / memory / provider admission, per-project queue count and byte caps, high/low watermark pause/resume, attempt leases, fencing tokens, stale-completion rejection, confirmed worker termination, idempotent retry and explicit uncertain outcome for non-idempotent work. The caller advances a deterministic integer clock; no real subprocess, thread, provider, or external side effect is started.

**Important modelling simplifications / limits:**
1. One task per project per scheduler tick. This deliberately makes the first fairness model easy to inspect, but it can underutilize spare CPU slots when only one project is active. A later model should compare this policy with bounded multi-task service per DRR visit.
2. CPU cost is an abstract positive service unit, not measured CPU milliseconds. It must be calibrated per workload before interpreting throughput.
3. CPU, memory and provider slots are independent admission dimensions, but memory is a hard reservation, not a measured RSS controller. There is no GPU, disk, network bandwidth or tenant-level I/O model yet.
4. Per-project high/low watermarks are modelled; the global queue has a hard count/byte rejection limit but no global pause/resume watermark yet.
5. The clock is discrete and completions are explicit. There is no OS process supervision, heartbeat transport, durable lease store, distributed coordinator, persistence/restart recovery, cancellation protocol, or proof against concurrent races.
6. Deadline priority, bounded aging, weighted project quantum calibration, dynamic project registration and task splitting are not implemented.
7. A lease expiry fences completion immediately, but the reservation remains held until termination is explicitly confirmed. This is intentionally conservative: timeout alone does not prove that the worker stopped.

**Local verification:** 11 deterministic unittest cases passed in the authoring environment. Covered equal-share dispatch, large-task deficit accumulation without a busy loop, memory admission isolation, active-work-aware backpressure, late completion and fencing, confirmed termination before resource release, idempotent retry, non-idempotent uncertain state, lease expiry without an intermediate scheduler tick, provider-slot isolation, global queue limit and duplicate task IDs. This is a local model check, not a CI run or production reliability claim.


**UPKB validation correction:** The first PR validation run for the simulator checkpoint failed before context-packet/contract steps because four newly added source records used unsupported `technical_documentation` enum values. Corrected in the Research Index: the two DRR research papers now use `paper`; Airflow and Kubernetes references use `official_documentation`. This was a metadata schema failure, not a simulator test failure. A new latest-head validation run has not yet been returned; do not mark CI green until it completes.

**Next experiments:** compare one-task-per-visit against bounded multi-task DRR visits; add weighted service-share and maximum-starvation measurements; add global high/low watermarks; model cancellation and crash/restart; test queue byte pressure, fairness under asymmetric task costs, resource-release races and a late stale worker after a newer attempt has completed. Keep all work research-only until the current implementation PR chain is stable.

## 4. Static-review caveats in the inspected source

The following are source-level concerns to test, not reproduced runtime defects:

1. In the inspected PhysX worker startup path, `CreateEventA` results are not checked before the handles are passed to `CreateThread`; the worker's `_aligned_malloc` result is used without a null check.
2. The main thread waits for worker completion with an infinite wait. A worker that exits abnormally before signalling its completion event could leave the caller waiting indefinitely.
3. The independent playground's generic `WorkerPool::run` does not validate a zero chunk size and does not catch exceptions thrown by the worker callback. Its current inspected call sites use a non-zero fixed grain; a Factory generalization should strengthen the API contract.
4. The alternate `par_280.c` path also uses unchecked `realloc` / `malloc` results for its captured queue and split buffers. This is another resource-exhaustion failure path to test before treating the code as a reference implementation.
5. Both inspected native worker implementations appear to use process-lifetime pools: `g_quit` is read by each worker but has no write in either source file, and the worker handle/event pairs are not closed by a shutdown routine. `DllMain(DLL_PROCESS_DETACH)` in `physx_loader.c` calls the report function but does not stop or join the pools. This may be intentional for a loader that lives until process termination, but it is not a reusable-library lifecycle contract.
6. The cloth scheduler also uses infinite waits while draining active job references. Its safety depends on workers reaching the decrement/signal path; cancellation and hard worker-fault handling are not demonstrated by the public code.
7. The optional cloth sampling profiler suspends threads and has a process-lifetime sampling loop. It is explicitly diagnostic-only; a sampling run is not valid for representative latency benchmarks.
8. The release builder's shared `run()` helper invokes build and check subprocesses without a timeout. This is a static reliability caveat: a stuck tool can stall packaging indefinitely. The public source tests shown do not demonstrate a hang, so this is not a reproduced defect.
9. The independent playground WorkerPool has no callback exception transport/cancellation contract; callbacks must be non-throwing or exceptions need a wrapper at the call site. This is a static API limitation, not a reproduced crash.
10. The Cloth recorder's bounded overflow tail is forwarded under a critical section in arrival order, not the normal deterministic task order; overflow is counted and logged. Treat overflow as a degraded mode and test it explicitly before adopting the pattern.
11. The Cloth helper-count learning model is present but defaults to legacy mode (`g_model_mode=0`); source inspection does not establish that its experimental modes are enabled in normal releases or broadly validated.
12. The profiler and native hooks rely on version-specific layouts, offsets and call conventions. They are not general-purpose instrumentation techniques.

These caveats reinforce why the Factory should reimplement the safe abstractions rather than copy implementation details.

## 5. Factory applicability

The Factory's existing roadmap already defines a Task Ledger, Planner, Agent Mesh, Research Engine, Execution Engine, Verification Engine and Evolution Lab. The Scientific Center MVP already has a staged pipeline and an isolated synthetic execution boundary. UnhobbleX should therefore be treated as an input to those existing components, not as justification for a parallel orchestrator or a second ledger.

| Existing Factory area | Candidate pattern | Safe initial scope |
|---|---|---|
| Planner / Execution Adapter | Cost-aware task admission, bounded splitting, heavy-first scheduling | Pure local CPU jobs only |
| Execution Engine | Shared multi-job pool with job slots, leases/references and close/drain barriers | Synthetic jobs only; keep within existing executor |
| Scientific Center | Stage-level profiler and repeatable benchmark manifest | Read-only instrumentation |
| Task Ledger / Evidence Gate | Execution lease, attempt identity, output hash, shadow-check result and explicit fallback reason | Contract/design review only |
| Scientific Center / retrieval | Cache verification, expiry/epoch scoping and self-disable on mismatch | Read-only or synthetic tests only |
| Task Ledger / execution telemetry | Per-phase cost curves and measured optimal worker count | Shadow mode only; local CPU tasks |
| Evolution Lab | Isolated benchmark harness, serial reference and shadow-equivalence tests | Synthetic sandbox |
| UPKB | Source-pinned research and experiment record | Research record only |

**Important distinction:** UnhobbleX schedules homogeneous CPU-bound work in one process. Factory tasks may be network-bound, model-provider-bound, quota-limited, or human-gated. The CPU scheduler must not become an automatic fan-out mechanism for Gemini/Claude/other agents or external APIs.

### 5.1 Mapping against the current Factory implementation snapshot

**Inspection basis:** the open World Intelligence PR #61 branch `feat/world-intelligence-w0-w1-and-artex-audit-2026-12-17`, head `2658bc965148998d0b387e1b92e2a2f7a1905dda`, base `cab57830feacb90ecf2b1cfc48cb7489bab172b1`. This is a review of that PR head, not a claim that the code is already on `main`. The branch may move after this review.

Files inspected: `factory_runner/task_ledger.py`, `factory_runner/isolated_executor.py`, `scientific_center/pipeline.py`, `scientific_center/federated_query.py`, and the E0 `generator.py` / `evaluator.py` / `splits.py` implementation.

#### Existing boundaries

- **Task Ledger is storage-only.** Its module contract explicitly says it does not execute commands, call providers, access repositories or grant permissions. It maintains an append-only SHA-256 hash chain, legal task-state transitions, one exclusive writer, compare-and-swap on the expected head, and strict Task Evidence v1 verification before completion when configured. Treat it as the authoritative journal, not as the worker queue or scheduler.
- **Isolated Executor is a bounded single-invocation process boundary, not a pool.** It validates the patch, copies a symlink-free snapshot into a disposable workspace, applies the patch, runs one allowlisted profile using `subprocess.run` with `shell=False` and a profile timeout, sanitizes the environment, redacts/bounds output, and removes the workspace in `finally`. Unknown profiles, invalid profiles and patch validation failures return rejected evidence. Its own boundary note says process isolation plus environment sanitization do not enforce an OS/container network namespace; that needs separate runtime review. No worker queue, cost predictor or shared concurrency controller is present in this module.
- **Scientific Center pipeline is sequential and evidence-gated.** The inspected eight-stage workflow validates scope/roles, performs federated search, synthesizes the hypothesis and experiment plan, creates and checks E0 scenarios, evaluates holdout and negative control, enforces critic/verifier checks, writes reports and finally appends/re-reads the Task Ledger. Keep report publication, the independent critic/verifier boundary and the ledger's single-writer semantics unchanged.
- **Federated Query Engine has the clearest low-risk parallel boundary.** It scopes the immutable loaded corpus by `allowed_projects` before invoking three independent read-only adapters. The SQL FTS adapter creates its own in-memory SQLite connection per call; TF-IDF builds local dictionaries and scores in memory; graph search builds local link maps and scores in memory. They return rankings; the caller merges them with deterministic RRF and builds provenance-bearing hits, including a second project-scope check. The current implementation invokes the adapters sequentially in `request.enabled_adapters` order and records individual adapter failures as degradation.
- **E0 scenario generation is independently seeded, but not yet an adopted parallel boundary.** The generator constructs a local `random.Random(seed)` per invocation and returns a bundle; the evaluator consumes a bundle and returns metrics without writing reports. This suggests that distinct scenarios can be prepared for an isolated comparison. The pipeline currently writes each scenario's input and evaluator-only ground truth to its own directory, runs temporal/leakage checks and gates metrics. Parallel evaluation should only be considered after verifying separate output paths, deterministic outputs and evaluator invariants with paired serial/parallel fixtures.

- **World Intelligence W0/W3 already has a tested file-backed concurrent-write path, but it is connection-per-worker rather than shared-connection concurrency.** In the inspected PR #61 head, `WorldKnowledgeStore` opens a new SQLite connection per operation for file-backed databases, enables WAL and foreign keys, and wraps writes in `BEGIN IMMEDIATE` with a 15-second busy timeout and bounded retry handling. The PR's `tests/test_world_intelligence_w2_w3_w4.py::test_w3_concurrent_sqlite_writes_preserve_ids_and_hash_chain` creates four threads, constructs a separate `WorldKnowledgeStore` instance per thread against the same file database, writes ten assertions per worker, then checks 40 unique IDs and verifies the event hash chain. This is useful source evidence for concurrent callers backed by independent connections; this audit inspected the test but did not execute it independently. It does not establish that one shared store instance is thread-safe. The `:memory:` mode retains one shared `sqlite3.Connection` on the store instance, so sharing that instance across worker threads is unsafe under SQLite's default thread check and has no explicit per-instance lock. Preserve connection-per-worker ownership, bounded concurrency, SQLite transaction/retry semantics and hash-chain consistency; benchmark lock contention before increasing the worker count.

#### Recommended first experiment — retrieval adapter shadow-parallelism

The first candidate is not the whole Scientific Center pipeline and not agent/provider fan-out. It is the three local, read-only federated-search adapters:

1. Keep corpus loading, project scoping and query tokenization on the calling thread.
2. Run the existing three adapter callables in a bounded executor, initially in **shadow mode**: collect their outputs while continuing to use the current serial result as authoritative.
3. Merge parallel results in the exact configured adapter order, not future-completion order, so `adapters_used`, degradation ordering, `matched_adapters`, RRF tie-breaks and final serialization remain deterministic.
4. Compare per-adapter rankings and final response objects against the serial baseline for a fixed corpus/query/ACL matrix. Inject a failure into each adapter and verify that per-adapter degradation remains identical.
5. Measure serial and candidate paths with repeated paired runs, including small corpora where thread startup/coordination may cost more than the work. Enable only if the measured benefit exceeds overhead and outputs match.
6. Retain the serial path for small requests, failures, unsupported task types and any uncertainty. No model/API calls, Task Ledger writes or World Knowledge Store writes are included.

This recommendation is **a candidate for a separate experiment**, not an assertion that parallel adapters are already implemented or benchmarked. Because the three paths perform similar CPU work over the same corpus, concurrency may increase CPU contention without reducing latency for small indexes.

#### Required evaluation protocol before changing adapter execution

The adapter methods are read-only and use request-local state, but their workload is largely Python CPU work. A thread pool may therefore be limited by Python interpreter/GIL overhead; the SQL FTS path also does substantial native SQLite work and may overlap differently. Do not assume a thread pool will speed this up. A process pool is not automatically better because it would have to serialize or duplicate the corpus and incur startup / memory costs.

The benchmark should compare three implementations against the exact same corpus and query matrix:

- existing sequential path (authoritative baseline);
- bounded thread execution with ordered result collection;
- only if evidence justifies it, process execution with explicit corpus transfer/initialization cost included.

Record separately: corpus-load and scope time, each adapter's wall time, total request wall time, process CPU time, queue/dispatch overhead, peak memory, output equality, and degradation behavior. Use fixed query/ACL cases across small, medium and large corpora; warm up separately; perform paired repeated runs; report median, p95, worst, variance and confidence interval of paired latency change. Include FTS5-present and LIKE-fallback environments if both are supported in the test matrix.

Acceptance requirements:
1. The final `QueryResponse` must match the serial result exactly (including adapter order, failures, hit ordering, matched adapter lists, scores and source SHA-256 provenance).
2. Access-control filtering must happen before any adapter runs, with the existing result-scope defense retained.
3. An injected exception in any one adapter must produce the same per-adapter degradation contract, and other adapters must still contribute as before.
4. Small-corpus performance must not regress materially. If scheduling overhead exceeds expected saved time, keep the serial path or use a measured admission threshold.
5. The parallel path must not use a global unbounded executor or create nested thread pools. Its worker count and lifecycle must be explicit and bounded.
6. If the measured paired latency benefit is not robust beyond benchmark noise, retain serial execution.

No numeric speedup target is set before measuring the current implementation; the first result is a baseline report, not a feature enablement decision.

#### What must remain serialized / protected

- Task Ledger append and verification transitions: one authoritative writer; do not let workers append concurrently.
- Critic and Verifier decisions: independent roles and strict evidence contracts remain distinct; worker completion is not verification.
- Report/manifest publication and any shared mutable SQLite writer: one owner/transaction boundary unless the relevant store defines a tested concurrency contract.
- External model agents, network providers, user approvals and quotas: outside a CPU-local scheduler.
- Any multi-step task with ordering dependencies, shared output paths or hidden mutable state: serial until dependencies and join semantics are proven.

## 6. Proposed Factory design contract (not implemented)

A future policy layer may expose the following concepts without replacing the existing Task Ledger or executor:

- `TaskEnvelope`: stable task ID, project ID, task kind, input hash, declared output paths, resource class, retry class, deadline and allowed capabilities.
- `CostEstimate`: estimate, measurement count, recentness, uncertainty and predictor version.
- `AdmissionDecision`: `SERIAL`, `PARALLEL`, `DEFER` or `BLOCKED`, with a machine-readable reason.
- `ExecutionLease`: attempt ID, worker ID, claim time, deadline/heartbeat and immutable input fingerprint.
- `TaskMeasurement`: queue wait, wall time, worker time, peak/mean resource use, retry count, outcome and output hash.

Policy invariants:

1. Default to serial execution until a task family has a benchmark and a deterministic output contract.
2. Keep the worker count and queued work bounded by an explicit resource budget.
3. Never split a task unless its subranges are independent and the join operation is defined.
4. Make task outputs immutable and worker-owned; aggregate and persist them through one authoritative writer.
5. Use idempotency keys and lease reconciliation before retrying tasks with ambiguous outcomes.
6. A task may fall back to serial only when the original intact task remains available and fallback is safe.
7. Record the admission decision and its reason; do not infer success from a worker acknowledgement.
8. Keep CPU-local scheduling separate from external agent dispatch, API quotas and user approval gates.
9. Any cache or computational shortcut must support shadow comparison against its baseline, bounded sampling, mismatch telemetry and fail-safe disablement.
10. Keep cached research results scoped to the exact source revision, query/input fingerprint and validity epoch; never allow a cache hit to upgrade evidence status by itself.
11. Preserve fail-closed behavior when a task's capabilities, provenance, resource budget or verification contract is unknown.

## 7. Recommended staged evaluation

**Stage 0 — no code changes:** retain this audit as a research record and map it against the current PR stack.  
**Stage 1 — contract only:** define task envelope, cost estimate, admission decision and measurement schema by reusing existing Factory contracts where possible.  
**Stage 2 — shadow mode:** compute scheduler decisions and log predicted cost without changing execution order. Compare predictions to measured durations.  
**Stage 3 — synthetic CPU-only prototype:** test bounded worker count, zero-size inputs, cancellation, worker failure, timeout, idempotent retry, deterministic outputs and serial fallback.  
**Stage 4 — opt-in execution:** enable only for a proven family of independent local tasks behind a feature flag and separate CI evidence.  
**Stage 5 — adoption review:** compare repeated paired runs against serial baseline; record mean, p95/p99, variance, throughput, memory, CPU and failure rate. Require independent verification before wider rollout.

Do not apply these stages to live provider calls, production workflows, Jarvis device runtime, UFB file transfer, or other repositories without separate project-specific review and authorization.

## 8. Decision and next research actions

- **Research status:** `RESEARCHING`
- **Evidence status:** `REPORTED` — public source inspection; no dynamic reproduction.
- **Adoption status:** `under-review`
- **Code adoption:** none.
- **Dependencies added:** none.
- **Production / project changes:** none.
- **Current PRs:** no existing implementation PR was modified by this research branch.

Next source-audit actions:
1. Keep the current UPKB/PR #62 research audit current and inspect CI validation results for its latest head.
2. Independently validate the proposed federated-adapter shadow experiment with serial-versus-parallel contract tests and paired benchmark design; do not implement it inside PR #60 or #61.
3. Review the World Intelligence SQLite write/transaction paths before considering any concurrency in that subsystem.
4. After the SQL / World Intelligence PR chain stabilizes, propose a separate opt-in experiment PR only if the adapter benchmark demonstrates a reliable gain without output or provenance drift.

## 9. Source references

All source links below are pinned to public snapshot `f2f243af942ccedb8e16d4abae4d7a5fee52fd08`.

- [UnhobbleX repository](https://github.com/villevu/UnhobbleX)
- [README](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/README.md)
- [Development and release guide](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/DEVELOPMENT.md)
- [PhysX 2.8.3 adaptive task scheduler](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/loader/par.c)
- [PhysX worker pool and alternate core path](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/loader/par_280.c)
- [Packet clone validation and arena](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/loader/par_packet_clone.h)
- [Borderlands 2 queue capture and transform snapshot scheduler](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/loader/par_bl2.c)
- [Alternate PhysX core scheduling path](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/loader/par_280.c)
- [Shadow check for skipped collision tests](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/loader/par_283_tri.c)
- [Conservative particle history, wake and support-probe policy](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/loader/mafia_debris_sleep.cpp)
- [Cosmetic frame / cloth motion policies](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/loader/mafia_cloth_policy.h)
- [Collision-dispatch-scoped self-verifying query cache](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/loader/mafia_query_cache.h)
- [Exact helper replacements with CPU-feature fallback](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/loader/par_273.c)
- [Loader attach/detach and process-lifetime boundary](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/loader/physx_loader.c)
- [Live cosmetic frame-budget controller and bridge ownership](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/loader/par_bl2_live.c)
- [Optional cloth sampling profiler and stage attribution](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/loader/par_cloth.c)
- [Exact-scope collision query cache with native shadow verification](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/loader/mafia_query_cache.h)
- [Explicit release source allowlist](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/release/source-files.txt)
- [Release builder](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/tools/release.py)
- [Profiler integration](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/loader/par_prof.c)
- [Benchmark collection](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/loader/par_bench.c)
- [Independent playground worker pool](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/playground/independent/parallel.h)
- [Fluid solver](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/playground/independent/fluid_solver.h)
- [Fluid deterministic / safety tests](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/playground/independent/fluid_test.cpp)
- [Fluid benchmark](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/playground/independent/fluid_bench.cpp)
- [Release tests](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4abae4d7a5fee52fd08/scripts/test_release.py)
- [Privacy tests](https://github.com/villevu/UnhobbleX/blob/f2f243af942ccedb8e16d4dabae4d7a5fee52fd08/scripts/test_release_privacy.py)
