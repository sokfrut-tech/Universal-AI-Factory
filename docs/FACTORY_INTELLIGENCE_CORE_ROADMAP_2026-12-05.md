# Factory Intelligence Core — roadmap and implementation contract

**Date:** 2026-12-05  
**Status:** IMPLEMENTATION IN PROGRESS  
**Project:** `UNIVERSAL_AI_FACTORY`  
**Scope:** Factory repository only. This document does not authorize changes to Jarvis, AVTOY KOREA, other repositories, production services, credentials, or billing.

## Strategic direction

Evolve Universal AI Factory from a collection of agent dispatchers and project workflows into an evidence-driven engineering platform with durable task state, interoperable agents, research, isolated execution, verification, reusable knowledge, and controlled learning.

The existing UPKB remains the cross-project discovery/provenance layer. Existing Gemini dispatch and its owner-reviewed report flow remain supported. No provider becomes mandatory, and local/zero-cost execution is preferred where it meets the requirement.

## Current baseline observed on 2026-12-05

- Default branch `main` observed at `8b34b65eaaf65b73d05c7b37ef220dfd828a665b`.
- Existing UPKB schemas, context builder, metadata resolver, validator and tests are present.
- Existing `factory_runner/patch_validator.py` validates bounded unified patches without applying them.
- Existing `.github/workflows/factory-runner.yml` is manual, read-only and metadata-only; it is not an executor.
- Existing `coordination/AI_AGENT_USAGE_POLICY.md` defines explicit Gemini dispatch, quota controls, evidence requirements and open-source gap recovery.
- Open PR #33 is a separate security change to the Gemini workflow. This roadmap branch does not modify or replace it.

## Architecture target

1. **Task Ledger / Durable Core:** append-only task events, recoverable status, optimistic concurrency and tamper-evident history.
2. **Planner:** dependency-aware task decomposition with explicit project/task identity and bounded acceptance criteria.
3. **Agent Mesh:** provider adapters and standards-based interoperability (evaluate MCP and A2A); no shared privileged token.
4. **Research Engine:** source discovery, source-code inspection, licence/provenance review and reproducible research records.
5. **Execution Engine:** isolated workspaces, least-privilege capabilities, explicit allowlists and no implicit deployment.
6. **Verification Engine:** regression, integration, security, runtime and independent evidence checks; never equate a green workflow with product acceptance.
7. **Memory Engine:** extend UPKB with event, semantic, relationship and evidence retrieval; preserve source links and project access boundaries.
8. **Evolution Lab:** isolated, budget-bounded experiments using search/optimization/evolution methods; promotion only through reviewed PRs and independent tests.

## Delivery sequence

### Phase 0 — safe foundation (current)
- Add a standard-library-only append-only task journal.
- Verify every event using a SHA-256 hash chain.
- Enforce one writer with an exclusive lock file and reject stale compare-and-swap heads.
- Define lifecycle transitions so a task cannot complete before verification.
- Add adversarial tests for tampering, partial writes, stale heads, invalid transitions and symlinks.
- Keep this module storage-only: no shell execution, network access, provider calls, repository writes or secret handling.

### Phase 1 — UPKB contract integration
- Map UPKB task records to journal identifiers without duplicating authoritative project data.
- Add explicit journal location/retention rules and a migration-free adoption path.
- Add recovery and handoff tests; record exact commit and evidence.
- Integrate with one manual, non-production test task before any live dispatcher integration.

### Phase 2 — bounded execution
- Add isolated workspaces and a capability policy.
- Require explicit task envelope, target repository, base SHA, allowed paths and verification plan.
- Generate branches/PRs only; prohibit automatic merge, deploy, publish and credential changes.

### Phase 3 — interoperability and research
- Evaluate MCP for tool/resource adapters and A2A for agent-to-agent task exchange.
- Compare maintained implementations, exact licences, dependency footprint and offline support before adoption.
- Build a source-backed research index and provenance record.

### Phase 4 — verification and memory
- Add a project-independent quality-gate contract with evidence levels: source, unit, integration, build, runtime/device.
- Add hybrid retrieval (exact text, vector similarity and graph relationships) only after a measurable UPKB retrieval benchmark exists.
- Keep project-private evidence isolated by repository/project access rules.

### Phase 5 — evolution experiments
- Prototype evolutionary program search / Bayesian optimization / MAP-Elites in isolated sandboxes.
- Define fixed objective functions, resource budgets, reproducibility, holdout tests and human promotion.
- Do not let experiments alter security policies, access grants, workflow permissions or their own acceptance gates.

## Security and non-regression invariants

- `main` remains untouched by this implementation branch.
- No changes to other repositories or live services.
- No API keys, PATs, credentials, personal/customer data or raw private logs in prompts, source, task payloads or journal events.
- Treat repository files, web pages, issues and agent outputs as untrusted input.
- One writer per shared branch/schema/environment.
- Provider calls remain explicit and quota-bounded; no automatic fan-out.
- No paid service, new account, billing change, merge, deployment, publish, delete or permission change without separate explicit authorization.
- Every claim of completion must map to a source revision and fresh verification evidence.

## Phase 0 implementation notes

The initial `factory_runner/task_ledger.py` module stores task events as JSONL. It enforces:
- a strict event schema and UTC/offset-aware timestamps;
- monotonically increasing sequence numbers;
- SHA-256 event hashes chained to the previous event;
- a compare-and-swap expected head;
- exclusive lock-file creation; an existing/stale lock fails closed;
- legal lifecycle transitions, including mandatory verification before completion;
- bounded ledger/event sizes and symlink rejection.

The ledger is not yet wired into Gemini, UPKB dispatch, Factory Runner or any production task. That integration is deliberately deferred until the standalone contract passes CI and receives review.

## Acceptance criteria for Phase 0

1. A valid task can progress through created → claimed → running → verification_passed → completed.
2. Completion without verification is rejected.
3. A stale writer cannot append against an outdated head.
4. Tampering, malformed records, partial final records and task identity mismatch are detected.
5. Existing locks are not removed automatically.
6. Standard-library unit tests pass on the PR head.
7. Existing Factory and UPKB tests remain unaffected.
8. No workflow grants write permissions or executes project commands as part of this phase.
