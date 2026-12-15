# Independent Verifier Trust-Boundary Audit

Date: 2026-12-15  
Status: design/audit checkpoint; no production dispatch changes  
Base reviewed: `main` at `ac365f986b9cdae3f18bf32bc68a7d62d19801aa`

## Executive finding

The Factory already has a deterministic evidence chain: Critic Gate validates a claim-bound critique; Evidence Gate validates a verifier report, digest, schema, identity metadata, source coverage and UPKB snapshot; Task Evidence v1 validates task/repository/commit/profile/check identities against coordinator-supplied context; Task Ledger enforces append-only hash chaining, legal transitions, compare-and-swap writes and strict verification-before-completion.

This is strong **evidence consistency and integrity validation**. It is not proof that analyst, critic and verifier are independent principals, nor proof that a named external check actually ran against the claimed artifact.

## Confirmed implementation observations

### Research Critic and Evidence Gates

- `UPKB/tools/critic_gate.py` and `UPKB/tools/evidence_gate.py` are offline validators; they do not call a model or external provider.
- The gates require different analyst/critic/verifier ID strings and bind reports to research, claim, project and UPKB commit.
- Report files are checked against SHA-256 values stored in the research record; source coverage is checked.
- The verifier report schema records method, outcome, execution status, reviewed source IDs, free-text evidence and unverified items.
- The validators explicitly cannot authenticate an agent's identity. Distinct strings are separation labels, not authenticated identity proof.
- A digest detects byte changes only when the expected digest is anchored in a trusted record. If one actor can rewrite both report and expected digest, the pair can be replaced consistently.

### Task Evidence v1 and Ledger

- `UPKB/tools/validate_task_evidence.py` checks a supplied evidence record against trusted coordinator values for task, project, repository, base/tested commits and profile.
- Required check IDs and allowed evidence hosts are supplied by the coordinator.
- Evidence URIs are constrained, and the ledger validates evidence before and under its write lock.
- `factory_runner/task_ledger.py` uses hash-chained events, strict transitions, lock-file exclusion and compare-and-swap on the expected head.
- `verified_by` / `actor` values are recorded as identifiers; the ledger itself does not authenticate the process or person behind those strings.
- The validator does not fetch workflow evidence or independently prove that a URI's referenced run tested the claimed commit. The evidence digest is declared, not recomputed from remotely retrieved artifact bytes.

## Trust-boundary gaps

| Gap | Current protection | Remaining limitation |
|---|---|---|
| Identity authenticity | Different ID strings required | No authenticated provider/process identity |
| Runtime separation | Critic precedes verifier in validation | No enforced separate process, credential, host or provider |
| Evidence existence | URI shape/host and declared digest checked | Remote content/run is not fetched and digest is not recomputed |
| Artifact binding | Research report binds to UPKB snapshot | Does not universally bind source tree, build artifact, test command and test output as one immutable run manifest |
| Coordinator authority | Expected context is passed separately | Trust depends on the caller constructing and protecting that context |
| Ledger integrity | Hash chain and CAS detect mutation/concurrent stale writes | Hash chain is not a signature; an actor able to rewrite the whole journal can recompute it |

## Required design rule

Do not label a result `independent_pass` solely because three identity strings differ. Until authenticated execution provenance exists, describe the result as **independence-declared / evidence-validated**, not independently authenticated.

Do not introduce a fake identity token or a second function in the same process and call it an independent verifier. A separate model prompt is also not sufficient proof of independent execution.

## Target contract for a future verifier adapter

The future adapter should be additive around existing gates and ledger, not a replacement orchestrator or database.

A verifier run manifest should bind:
- immutable task ID and project/repository identity;
- base commit and exact tested commit;
- source tree or artifact digest(s);
- verifier implementation/version and execution profile;
- authenticated runner identity, provider/model identity where available, and credential/tenant boundary identifier (never the secret);
- exact command/check IDs, exit status, timestamps and bounded logs/artifacts;
- evidence object digest computed by the trusted collector from actual bytes;
- nonce/run ID to prevent replay;
- coordinator-signed or otherwise authenticated context binding all the above.

The collector must retrieve evidence only from allowlisted sources, verify run commit and repository, download bounded artifacts safely, compute digests locally, and reject stale, missing, replayed or mismatched evidence. No arbitrary URL fetching should be introduced into offline validators.

The verifier must not modify the task, expected commit, required check set, allowlist or acceptance policy. Its output is evidence; the coordinator remains the policy authority.

## Phased implementation plan

### Phase A — documentation and contract boundary (this checkpoint)
- Record what current gates prove and do not prove.
- Keep production dispatch, provider credentials, network fetchers and ledger formats unchanged.
- Make future requirements testable before implementation.

### Phase B — immutable run-manifest contract
- Add a versioned schema for a verifier run manifest.
- Require artifact/tree digest, exact tested commit, check identity, collector-computed evidence digest, run nonce and execution provenance fields.
- Explicitly represent unavailable identity attestation as `UNAUTHENTICATED`; never default it to trusted.
- Add negative tests for self-attestation, stale commits, replay, artifact mutation, missing checks, untrusted evidence hosts and mismatched runner provenance.

### Phase C — trusted evidence collector
- Implement a separate, narrowly scoped collector with allowlisted GitHub Actions/API sources and bounded response sizes.
- Verify repository, workflow run, head SHA, conclusion, required checks and artifact digests.
- Keep network collection separate from offline schema validation.
- Add deterministic fixtures and mocked API responses; no production credentials in tests.

### Phase D — isolated verifier execution
- Run verifier in a distinct job/process boundary with read-only source checkout and no write credentials.
- Give it only the task envelope, pinned source snapshot and evidence bundle.
- Record runner identity from the CI platform, not verifier-supplied JSON.
- Require a different trust domain from the executor for authenticated independence.
- If the platform cannot prove separation, downgrade the result to declared-only.

### Phase E — coordinator integration
- Adapt existing Evidence Gate and Task Ledger through additive versioned evidence fields.
- Preserve historical journal readability and existing Task Evidence v1 behavior.
- Make strict completion require the new contract only when explicitly enabled by coordinator policy.
- Keep main stable until contract, collector, adapter and migration tests pass.

## Acceptance tests before production rollout

1. Three different strings emitted by one process do not satisfy authenticated independence.
2. A verifier report cannot override coordinator-supplied task, repository, commit, required checks or allowlist.
3. A changed source tree or artifact after testing invalidates the run manifest.
4. A run for a different commit, repository, workflow or branch is rejected.
5. A replayed nonce/run ID is rejected.
6. Missing, stale, oversized, malformed or unavailable evidence fails closed.
7. A verifier with executor write credentials is not classified as isolated.
8. Correct JSON schema without authenticated runner provenance cannot yield authenticated `independent_pass`.
9. Offline gates remain network-free.
10. Legacy ledgers remain readable and are not silently upgraded or rewritten.

## Scope and safety

This checkpoint changes documentation only. It does not create network fetchers, credentials, autonomous execution, provider calls, branch protection changes, workflow permissions or ledger migrations. No claim is made that the production Factory currently has an authenticated independent verifier.

## Files reviewed

- `UPKB/tools/critic_gate.py`
- `UPKB/tools/evidence_gate.py`
- `UPKB/SCHEMA/critic_report.schema.json`
- `UPKB/SCHEMA/verification_report.schema.json`
- `UPKB/tools/validate_task_evidence.py`
- `factory_runner/task_ledger.py`
- `UPKB/tests/test_evidence_gate.py`
- `tests/test_task_ledger.py`
