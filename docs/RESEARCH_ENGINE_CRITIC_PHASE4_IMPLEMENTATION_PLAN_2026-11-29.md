# Research Engine Phase 4 — Critic Contract and Implementation Plan

Date: 2026-11-29  
Status: IMPLEMENTATION CHECKPOINT — code and contract tests added; tests not executed  
Working branch: `feat/research-engine-critic-contract-2026-11-29`  
Base branch: `docs/research-engine-v1-spec-2026-11-28`

## 1. Why a separate Critic gate

The current UPKB has a deterministic Evidence Gate for independent verification reports. It validates report bytes, SHA-256, research/claim/project identity, analyst/verifier separation, and source coverage. It does not yet have a Critic report contract or a gate that can block verification when a material challenge remains unresolved.

The existing research record has a legacy top-level `critic_report_ref`, but it is not sufficient to bind a critique to one exact claim, one analyst, one critic, one source set, and one immutable research snapshot. The new design therefore makes claim-level critique metadata canonical while retaining the legacy top-level field for compatibility.

## 2. Required pipeline

```text
Analyst
  |
  v
Research record + claim + typed sources
  |
  v
Critic report (separate identity; source coverage; exact snapshot binding)
  |
  +-- CHALLENGE --------------------> BLOCKED until a new critique resolves it
  |
  +-- INCONCLUSIVE / BLOCKED -------> BLOCKED
  |
  +-- NO_ISSUE_FOUND --------------> eligible for independent verification
                                         |
                                         v
                                Independent Verifier
                                         |
                                         v
                                   Evidence Gate
                                         |
                                         v
                              experiment / adoption gates
```

A Critic report is not a verifier report. `NO_ISSUE_FOUND` means only that the critic found no blocking issue in the reviewed claim and evidence. It does not prove the claim and must never set `verifier_status=independent_pass` by itself.

## 3. Critic report artifact

Proposed location:

`UPKB/ARTIFACTS/RESEARCH_CRITIQUE/<critic_report_id>.json`

Required report fields:

- `critic_report_id`
- `research_id`, `claim_id`, `project_id`
- `analyst_id`, `critic_id` (must differ)
- `upkb_commit` — exact immutable commit snapshot reviewed by the critic
- `generated_at`
- `method`
- `outcome`: `CHALLENGE`, `NO_ISSUE_FOUND`, `INCONCLUSIVE`, or `BLOCKED`
- `reviewed_source_ids`
- `findings`, `alternatives`, `missing_assumptions`, `counterexamples`, `risks`, `unresolved`, `abstentions`

The report is an auditable artifact, not proof of the critic's real-world identity. Identity fields are assertions until a trusted signed execution channel exists.

## 4. Claim-level fields

Add optional fields to the research claim schema:

- `critic_status`: `pending`, `no_issue_found`, `challenge`, `inconclusive`, `blocked`
- `critic_id`
- `critic_report_ref`
- `critic_report_sha256`
- `reviewed_upkb_commit`

For a claim marked `independent_pass`, all five fields become required, and `critic_status` must be `no_issue_found`. Existing legacy records without claims remain valid. A claim cannot retain a successful critique after its statement, evidence references, or analyst identity changes: the critique metadata must be invalidated and the claim re-reviewed.

### Avoiding circular commit hashes

The report must not try to bind to the commit that contains itself. `reviewed_upkb_commit` records the immutable analyst snapshot commit that existed before the Critic report was added. The report repeats that exact value in `upkb_commit`; the Critic gate compares the two. A later change to the claim requires a new snapshot and a new report. This makes the binding deterministic without a self-referential commit hash.

## 5. Deterministic Critic Gate

A new offline module should validate:

1. Report reference is restricted to `ARTIFACTS/RESEARCH_CRITIQUE/<safe-name>.json`; reject absolute paths, traversal, backslashes, and symlink escapes.
2. Report exists, parses as UTF-8 JSON, validates against the Draft 2020-12 Critic schema, and matches the stored SHA-256.
3. Research, claim, and project IDs match the indexed record.
4. Analyst and critic IDs are both present and distinct.
5. The report's `upkb_commit` exactly matches the claim's `reviewed_upkb_commit`.
6. Every claim `evidence_ref` is included in `reviewed_source_ids`; unknown source IDs remain a separate validation error.
7. Only `NO_ISSUE_FOUND` with an empty `unresolved` list returns Critic Gate PASS.
8. `CHALLENGE`, `INCONCLUSIVE`, `BLOCKED`, missing report, invalid hash, incomplete source coverage, or identity mismatch cannot pass.

The Evidence Gate must call the Critic Gate before accepting an independent verifier report. A Critic PASS is a prerequisite, never a substitute for verifier PASS.

## 6. Compatibility and storage

- Preserve legacy required fields and existing research lifecycle values.
- Keep critique state separate from research lifecycle, evidence confidence, task status, and verifier status.
- Do not create a second dispatcher, task ledger, or research index.
- Store Critic reports as immutable artifacts under `ARTIFACTS/RESEARCH_CRITIQUE/`.
- Do not add a separate Critic index unless later retrieval requirements demonstrate that the artifact directory and research claim references are insufficient.
- Keep the existing top-level `critic_report_ref` nullable field for legacy compatibility; claim-level references are canonical for new records.
- Do not seed fabricated Critic reports or change the currently empty Research Index.

## 7. Required contract tests

Positive:
- Valid Critic report, correct digest, exact claim/project/snapshot binding, distinct identities, and complete source coverage returns PASS.
- A valid Critic PASS allows the existing independent verifier flow to proceed, but only a separate verifier report can produce Evidence Gate PASS.

Negative:
- Same analyst and critic identity.
- Wrong research ID, claim ID, or project ID.
- Snapshot commit mismatch.
- Missing or malformed commit hash.
- Missing report, malformed JSON, invalid schema, digest mismatch, or report substitution.
- Unknown source ID or incomplete source coverage.
- Unsafe traversal path and symlink escape.
- `CHALLENGE` remains blocked even if the report has no unresolved strings.
- `INCONCLUSIVE` and `BLOCKED` cannot be treated as PASS.
- `NO_ISSUE_FOUND` with unresolved items is rejected.
- An independent verifier claim without a successful Critic report is rejected.
- Changing the claim or evidence while retaining an old critique binding is rejected.

## 8. Implementation sequence

1. Add `critic_report.schema.json`.
2. Extend the claim definition in `research.schema.json` additively.
3. Add `critic_gate.py` with path, digest, schema, identity, snapshot, and evidence checks.
4. Integrate Critic Gate into `evidence_gate.py` before verifier acceptance.
5. Register the schema in `validate_upkb.py`; keep the current single-writer index architecture.
6. Add focused Critic Gate tests and update verifier fixtures to include valid Critic artifacts where independent verification is expected.
7. Update UPKB README and the Research Engine continuation handoff.
8. Run local tests and UPKB validation only after explicit approval; do not dispatch a model or call an external API as part of these deterministic tests.

## 9. Execution and CI guardrail

The current `.github/workflows/upkb-validation.yml` runs on every pull-request update affecting `UPKB/**` or `workers/local_ollama_worker/**`. Therefore, pushing these changes to PR #32 would automatically start Actions.

This design checkpoint is kept on a separate working branch without a pull request. Its branch name is not included in the workflow's push branch filters, and no workflow dispatch was requested or performed. No tests, builds, Ollama requests, external model calls, Android operations, or deployments were performed for this checkpoint.

Before merging this work into PR #32, obtain explicit authorization for the resulting pull-request CI run.


## 10. Implementation status — 2026-11-29

Implemented on this separate branch:

- `UPKB/SCHEMA/critic_report.schema.json`
- Additive Critic fields and the independent-pass condition in `UPKB/SCHEMA/research.schema.json`
- Offline `UPKB/tools/critic_gate.py`
- Critic-before-verifier integration in `UPKB/tools/evidence_gate.py`
- Critic schema registration in `UPKB/tools/validate_upkb.py`
- Positive/negative Critic and Evidence Gate contract cases in `UPKB/tests/test_evidence_gate.py`
- Phase 4 implementation note in `UPKB/README.md`

The independent verifier report is now required to bind to the same `reviewed_upkb_commit` as the Critic report. This closes a snapshot mismatch where the Critic and verifier could otherwise attest to different versions of the claim.

### Verification status

No tests, validator, build, model, Ollama request, or external API call was run for this implementation. The code and tests were written through GitHub repository file operations and reviewed by fetching the resulting files. This is source inspection only, not runtime verification. No CI workflow run was triggered; this branch has no PR and is not included in the UPKB workflow's push branch filters.

Known trust limitation remains: analyst/critic/verifier IDs are asserted metadata, not authenticated identities. Commit binding establishes consistent declared snapshot references, not a cryptographic proof that a named agent actually reviewed that commit.

### Next safe step

Run the focused `UPKB/tests/test_evidence_gate.py` and `python UPKB/tools/validate_upkb.py` in a controlled local environment after explicit approval. Then run the complete UPKB test suite. Do not open a PR or merge until the user authorizes the automatic GitHub Actions run.
