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
    "audit_document": "de9296245336ebec4c09d04512a96e4b1f622658",
    "research_index": "e6955611c6c451e0f35188bae78616dd9c197f30",
    "document_index": "26c4ed8026dfce083c67327ffbb450f874cfe3f9"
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
  "verification": "REPORTED: public source files and UPKB JSON indexes were fetched and inspected; updated indexes parse as JSON. No Windows build, runtime test, independent benchmark reproduction, schema CI run or private upstream research-harness audit was performed.",
  "adoption": "under-review; no code or dependency adopted",
  "scope_safety": "No existing implementation PR, main-branch file or external project was modified. Research changes are isolated on a documentation-only branch.",
  "next_action": "Audit remaining PhysX core variants and worker shutdown/failure paths; then map only safe CPU-local scheduling and shadow-verification contracts onto the actual Factory executor after the current SQL and World Intelligence PR chain stabilizes."
}
