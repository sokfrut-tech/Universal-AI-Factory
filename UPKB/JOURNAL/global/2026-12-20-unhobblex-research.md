# Research Journal — UnhobbleX Adaptive Execution Audit — 2026-12-20

{
  "entry_id": "UPKB-UNHOBBLEX-RESEARCH-2026-12-20-01",
  "timestamp": "2026-12-20T11:50:00Z",
  "project_id": "UNIVERSAL_AI_FACTORY",
  "agent": "GPT-6",
  "event_type": "research_checkpoint",
  "summary": "Inspected the public UnhobbleX source export and recorded multiple specialized CPU scheduling paths, Borderlands 2 queue capture and scratch snapshots, cloth multi-job sharing and phase-specific helper tuning, worker-pool lifetime, cost prediction, profiling, benchmarking, deterministic tests, shadow-equivalence checks, self-disabling cache verification, fallback and release-boundary patterns. No upstream code or dependency was adopted.",
  "branch": "research/unhobblex-adaptive-execution-2026-12-20",
  "base_commit": "cab57830feacb90ecf2b1cfc48cb7489bab172b1",
  "commits": {
    "audit_document": "6725dde64b3a94e41129565c5f9af17a4157a76f",
    "research_index": "93a1741a91a3f5f73c87075e208cdd6b2ac8f0d3",
    "document_index": "80f6c00cbd482d15ad82281d2dc05b5e7a47fd34"
  },
  "upstream": {
    "repository": "villevu/UnhobbleX",
    "public_snapshot_commit": "f2f243af942ccedb8e16d4abae4d7a5fee52fd08",
    "source_commit_date": "2026-12-12",
    "license": "MIT"
  },
  "evidence": [
    "research/UNHOBBLEX/UNHOBBLEX_ADAPTIVE_EXECUTION_AUDIT_2026-12-20.md",
    "UPKB/INDEX/RESEARCH_INDEX.json#UNHOBBLEX-ADAPTIVE-EXECUTION-001",
    "UPKB/INDEX/DOCUMENT_INDEX.json#DOC-UNHOBBLEX-ADAPTIVE-EXECUTION-AUDIT-2026-12-20"
  ],
  "factory_mapping": {
    "inspected_pr": 61,
    "head_sha": "2658bc965148998d0b387e1b92e2a2f7a1905dda",
    "base_sha": "cab57830feacb90ecf2b1cfc48cb7489bab172b1",
    "candidate_first_experiment": "Shadow-parallel execution of read-only federated query adapters with deterministic ordered merge and serial-baseline comparison.",
    "protected_boundaries": ["Task Ledger remains storage-only and single-writer", "Critic/Verifier evidence gate unchanged", "No external agent/provider fan-out", "No current implementation PR changed"]
  },
  "world_knowledge_store": {
    "inspected_pr61_head": "2658bc965148998d0b387e1b92e2a2f7a1905dda",
    "file_database": "Per-operation SQLite connections; WAL; BEGIN IMMEDIATE serialized writes with busy timeout/retry.",
    "memory_database": "One shared in-memory sqlite3.Connection retained by store instance; do not share across worker threads.",
    "file_database_test_evidence": "PR #61 test_world_intelligence_w2_w3_w4.py uses ThreadPoolExecutor(max_workers=4), one WorldKnowledgeStore instance per worker, 10 writes each, then verifies 40 unique IDs and an intact event hash chain. Test was inspected, not independently run in this audit.",
    "policy": "Use separate store/session connections per worker for file-backed DBs; preserve BEGIN IMMEDIATE and hash-chain transactions. Do not share the :memory: store connection across threads; benchmark lock contention before increasing concurrency."
  },
  "adapter_benchmark_protocol": {
    "candidate": "shadow-parallelism for read-only SQL FTS, TF-IDF and graph-link adapters",
    "baseline": "current sequential implementation remains authoritative",
    "requirements": ["exact QueryResponse equivalence", "deterministic ordered RRF aggregation", "project ACL parity", "injected per-adapter failure parity", "paired repeated latency/CPU/memory measurement", "serial fallback when overhead exceeds benefit"],
    "caveat": "Most adapter work is Python CPU code; thread speedup may be GIL-limited. Process execution includes corpus serialization/duplication cost. No speedup is assumed."
  },
  "ci_issue_and_fix": {
    "failed_validator": "UPKB/tools/validate_upkb.py",
    "cause": "Seven Factory PR #61 source records used source_type=project_repository_snapshot, which is not an allowed enum value in research.schema.json.",
    "fix_commit": "d58bce7861c6bc4e8bd2b9640128eacf1dfa84fc",
    "correction": "Changed only those seven source_type values to the schema-allowed value other; retained exact URIs, source IDs, commit references and provenance description."
  },
  "adaptive_budget": {
    "source": "loader/par_bl2_live.c",
    "scope": "cosmetic particle emission only, not gameplay physics",
    "policy": "Exponential frame-time smoothing; fast reduction above 20ms; recover only after 2 seconds below 18ms; slow recovery to 16x; game-specific values not portable."
  },
  "release_integrity": {
    "sources": ["release/source-files.txt", "tools/release.py", "scripts/test_release.py", "scripts/test_release_privacy.py", "release/run_checks.ps1"],
    "policy": "Explicit file allowlist, frozen hashed source snapshot, build from fresh copy, embedded-resource hash validation, privacy scan on staged output, upload only after all checks pass."
  },
  "diagnostic_profiler": {
    "source": "loader/par_cloth.c",
    "mode": "PXPAR_CLOTHSAMPLE=1 or par_clothsample.txt",
    "period_us": "150 default; 1000 for marker-file run",
    "caveat": "Suspends threads briefly to capture instruction/caller samples; diagnostics only; measured timings are not representative."
  },
  "release_subprocess_caveat": "tools/release.py run() invokes build/check subprocesses without a timeout; static reliability concern, not a reproduced hang.",
  "cache_epoch_model": {
    "source": "loader/par.c + loader/mafia_query_cache.h",
    "scope": "one collision dispatch; epoch propagated into each worker task through thread-local state and restored in finally",
    "state_aware_reuse": {
    "sources": ["loader/mafia_debris_sleep.cpp", "loader/mafia_update_policy.h", "loader/mafia_cloth_policy.h"],
    "validity": "Owner + particle ID + generation + <250ms freshness + lifetime; additional geometry / material parameter / support / finite-state checks before reuse.",
    "wake": "Position displacement, timestep-normalized velocity impulse, changed geometry/parameters or failed periodic support probe restore native collision work.",
    "probe_budget": "Deterministically staggered ~2-second deadlines; maximum 64 rows per packet/visit; maximum 500ms deferral.",
    "quality_policy": "Cosmetic cloth iterations are changed under a hysteretic frame budget and authored values are restored in finally; separate optional 16-point motion sampling can halve iterations only after sustained quiet.",
    "test_gap": "Public standalone CMake suite exercises independent Jolt cloth behavior but does not include dedicated unit tests for the Mafia policy headers or Windows hooks."
  },
  "verified_cache": {
    "source": "loader/mafia_query_cache.h",
    "scope": "one verified game build, one call site, Mode 3, one joined collision dispatch",
    "safeguards": "Versioned dispatch epoch, bounded fixed-size table, native bypass for unsupported cases, sampled or forced shadow verification, process-wide disable on mismatch.",
    "Factory_transfer": "Only deterministic read-only derived results; prefer content/version keys, authoritative fallback and circuit breaker. Never cache ACL/evidence/security decisions."
  },
  "worker_pool_contract": {
    "source": "playground/independent/parallel.h",
    "publication": "Job fields are initialized before generation publish; workers acquire generation; caller joins via active counter.",
    "limitation": "No callback exception transport/cancellation contract; callback must not throw across worker thread."
  },
  "workload_ordering": {
    "source": "loader/par_cloth.c",
    "finding": "Cloth recorder calls are buffered per task and replayed in serial task order after join; bounded overflow is forwarded under lock in arrival order and explicitly counted.",
    "factory_policy": "Use separate contracts for pure CPU, read-only I/O, ordered side effects, shared-state transactions and provider calls."
  },
  "adaptive_cost_model": {
    "fluid_283": "Per-fluid/per-cell cost history with 40-call freshness, bounded scaling, serial-path learning, minimum predicted-work gate, bounded split plan and clone cap.",
    "fluid_280": "Per-object cost EMA; time-sized pieces, minimum 100us target and per-definition split cap.",
    "cloth": "Per-phase helper efficiency, bounded candidate sweep, periodic re-sweep, best +/-1 probes, 85/15 EMA and >3% improvement threshold. g_model_mode defaults to 0 (legacy); experimental learning remains opt-in.",
    "factory_transfer": "Estimate -> minimum-work gate -> bounded chunking -> measured outcome -> controlled probe/hysteresis; workload-specific models and authoritative fallback. Do not copy upstream thresholds."
  },
  "verification": "Normal mode samples 1 in 64 cache hits per worker thread; check mode validates every hit against the original function, output pointer/count/list and related state; mismatch disables cache for the process.",
    "policy": "Use epoch-scoped caches only for pure/local computations, keep native/original fallback available, and never promote evidence from a cache hit."
  },
  "verification": "REPORTED: public source files and UPKB JSON indexes were fetched and inspected; indexes parse as JSON. Factory UPKB CI run 50611770253 passed index/schema validation, all checkpoint context packet builds, negative/positive schema and context contract tests, and local Ollama mock-transport contracts. No Windows build, UnhobbleX runtime test, independent performance benchmark reproduction, or private upstream research-harness audit was performed.",
  "adoption": "under-review; no code or dependency adopted",
  "scope_safety": "No existing implementation PR, main-branch file or external project was modified. Research changes are isolated on a documentation-only branch.",
  "next_action": "Audit remaining PhysX core variants and worker shutdown/failure paths; then map only safe CPU-local scheduling and shadow-verification contracts onto the actual Factory executor after the current SQL and World Intelligence PR chain stabilizes."
}


## Checkpoint 2026-12-20 — drift, stale learning, and fallback

Inspected `loader/par_cloth.c` system-level dispatch and adaptive model paths. Recorded two distinct mechanisms: (a) SysLoad compares smoothed parallel wall time against a refreshed serial baseline and selects the original serial path when the parallel estimate is worse than 80% of the remembered serial time; the check is skipped every 64th step; (b) optional SceneCost learning resets on scene/owner/cloth-count/range/thread-count changes, uses per-cloth samples with a 40-step freshness window, and periodically probes helper counts. `g_model_mode` remains default 0 (legacy).

Interpretation: this is a workload-specific no-scale fallback, not a general concept-drift detector. Factory research now specifies stationary and regime-shift tests, gradual drift, alternating workloads, noise/contention, stale history, cold-start bias, transition count, time-to-detect, false switches, p50/p95, CPU, peak memory, and exact result/ACL/error parity. Proposed guardrails: short/long windows, minimum sample count, deadband, minimum dwell time, stale-sample invalidation/down-weighting, transition reason logging, and authoritative sequential fallback.

Report commit: `e09eff6b94601e832859f2753dbaee83fc360874`. Research remains documentation-only; no Factory execution code or dependency adopted.


## Checkpoint 2026-12-20 — shared worker pool and cross-project fairness

Inspected UnhobbleX `loader/par_cloth.c` worker pool: one process-wide team capped at 31 helpers; eight static job slots; multiple systems can publish concurrent jobs; workers scan open slots, join up to per-job max_helpers and drain tasks via atomic index claims; submitting scene thread participates. Slot exhaustion falls back to caller-thread execution. Workers scan slots in ascending order and drain a job; no explicit priority, weighted fair queue, aging, deadline scheduling or global per-tenant CPU/memory quota was observed. Heavy-first sorting applies within one phase, not across projects. These are source properties, not reproduced starvation incidents.

Factory mapping from current main: `factory_runner/isolated_executor.py` is per-invocation process/workspace isolation; `factory_runner/task_ledger.py` is append-only storage with a single-writer lock. Neither is a global resource scheduler. Keep scheduling outside Task Ledger. Future coordinator candidate: per-project bounded queues, weighted fair/deficit round-robin with aging, resource classes, global/per-project CPU/process/memory/queue limits, deadline/cancellation propagation, backpressure, and explicit outcomes.

Proposed first step is a deterministic scheduler simulator with synthetic read-only tasks, not production executor changes. Test equal-share, CPU-heavy vs latency-sensitive, memory-heavy mix, throttled provider, hung/cancelled worker, saturated queue, worker crash, and tenant churn. Measure per-project throughput, p50/p95/p99 wait/completion latency, starvation interval, CPU, peak RSS, queue depth, cancellation latency and correctness/evidence parity.

Report commit: `ba6510472afc6c20f4b5edfb25f00478ed526af2`. Research only; no Factory runtime implementation or dependency adopted.


## Checkpoint 2026-12-20 — DRR, bounded backpressure, and worker recovery

Reviewed the original Shreedhar–Varghese DRR paper and current Airflow pool / Kubernetes priority documentation. DRR provides near-fair throughput allocation across continuously backlogged queues, but the original paper does not provide latency bounds. Therefore DRR alone is not a deadline or starvation-latency guarantee. Airflow provides a practical model for bounded pool slots and weighted task slot consumption; Kubernetes documents priority/preemption and the risk of unrestricted high-priority workloads.

Factory proposal: hierarchical project-level DRR; resource-specific CPU, memory, provider and exclusive-resource admission; bounded per-project/global queues by count and estimated bytes; high/low watermark backpressure; bounded deadline promotion; no worker held while waiting for an unavailable resource. For worker loss, use attempt IDs, leases and monotonically increasing fencing tokens; reject late stale completions; retry only idempotent work or reconcile side effects, otherwise preserve an explicit uncertain state. Cancellation and resource release must be race-safe.

Added report section 3.21 and updated Research Index / Document Index. This is a literature-based design proposal, not an UnhobbleX implementation finding and not a Factory runtime implementation. No production code, dependencies or existing implementation PRs changed.

Research report update commit: `44d585535849ccf90aecc2fa22945b3ae72c5cf0`.
Research Index update commit: `cac4ccfc4f410976488f9cd1afd724fca7b8c1ca`.
Document Index update commit: `8ed8d9cac5b784d67f64368ebe5a9d81ea890984`.

Sources: [DRR paper](https://web.stanford.edu/class/ee384x/EE384X/papers/DRR.pdf); [Airflow pools](https://airflow.apache.org/docs/apache-airflow/stable/administration-and-deployment/pools.html); [Kubernetes priority/preemption](https://kubernetes.io/docs/concepts/scheduling-eviction/pod-priority-preemption/).


## Checkpoint 2026-12-20 — first deterministic coordinator simulator

Added a research-only standard-library Python model at:
- `research/UNHOBBLEX/simulator/coordinator_simulator.py`
- `research/UNHOBBLEX/simulator/test_coordinator_simulator.py`

The model covers project DRR service credit, separate CPU-slot/memory/provider admission, per-project queue count/byte limits and high/low watermark pause/resume, explicit integer time, attempt leases and fencing tokens, stale-completion rejection, resource retention until worker termination is confirmed, idempotent retry, and explicit uncertain outcome for non-idempotent work.

Local test command: `python -m unittest -v test_coordinator_simulator.py` from the simulator directory. Result: 11 tests passed. This is local authoring-environment evidence, not a GitHub Actions run and not a production reliability claim.

Explicit limitations: one task per project per scheduler tick (possible underutilization for a single active project); abstract CPU service units; hard memory reservation rather than RSS measurement; global queue hard limit without global watermarks; no GPU/disk/network model; no real process supervision, heartbeat transport, durable lease storage, coordinator restart, cancellation protocol, distributed concurrency or deadline/aging policy. Expired attempts retain resource reservations until termination is confirmed. No application executor code or dependencies were changed.

Report section 3.22 and UPKB indexes were updated. The next research slice is weighted service-share and maximum-starvation measurement, bounded multi-task DRR visits, global watermarks, cancellation/crash-restart, and resource-release/late-worker races.


## Validation correction — Research Index source enum

Latest-head UPKB validation run `50613628189` failed at `Validate UPKB indexes and schemas` before downstream context-packet and contract tests. Exact errors: four newly appended UnhobbleX research source entries used unsupported `technical_documentation` values. Corrected source types: DRR papers → `paper`; Airflow and Kubernetes docs → `official_documentation`. Research Index correction commit: `22a0906f4a24cc7189c6c9b3f1418d11b099e5b6`. Report records this failure and correction. A fresh workflow run for the corrected latest head has not yet been returned; CI remains unverified, not green.
