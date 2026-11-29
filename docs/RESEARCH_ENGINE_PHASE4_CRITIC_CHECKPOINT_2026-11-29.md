# Research Engine Phase 4 — Critic Gate Checkpoint

**Date:** 2026-11-29  
**Branch:** `feat/research-engine-critic-contract-2026-11-29`  
**Foundation:** `docs/research-engine-v1-spec-2026-11-28`  
**PR:** none for this implementation branch  
**Status:** IMPLEMENTED / UNVERIFIED

## Implemented

- `UPKB/SCHEMA/critic_report.schema.json`: strict Draft 2020-12 report contract with four outcomes and no unresolved items permitted for `NO_ISSUE_FOUND`.
- `UPKB/SCHEMA/research.schema.json`: additive claim-level critic status, identity, report reference/hash and reviewed snapshot commit. An `independent_pass` claim requires a Critic PASS binding.
- `UPKB/tools/critic_gate.py`: offline validation of artifact path, symlink containment, JSON schema, SHA-256, research/claim/project identity, analyst/critic separation, exact snapshot binding and evidence source coverage.
- `UPKB/tools/evidence_gate.py`: Critic Gate runs before independent verifier validation. The verifier report must also bind to the same snapshot commit.
- `UPKB/tools/validate_upkb.py`: registers the new Critic report schema.
- `UPKB/tests/test_evidence_gate.py`: adds positive/negative contract cases for Critic PASS, digest mismatch, identity separation, challenge outcome, snapshot mismatch, metadata mismatch, source coverage, missing report, unsafe path, symlink escape, unresolved issue, and Evidence Gate ordering.
- Updated UPKB README, implementation plan and continuation handoff.

## Safety and compatibility

- No Critic artifact or research record was fabricated or seeded into the Research Index.
- Legacy research records without structured claims remain compatible.
- A Critic PASS does not set verifier status and does not establish VERIFIED by itself.
- Identity fields remain asserted metadata; no cryptographic agent authentication exists.
- The Critic and verifier commit comparison proves only consistency of declared snapshot references, not actual execution against that commit.
- No second dispatcher, task ledger, or research index was added.
- No Jarvis runtime, Android device, bridge, Ollama service, external API, secrets, or production workflow was touched.

## Verification

Not performed:
- no Python tests;
- no UPKB validator run;
- no context packet build;
- no GitHub Actions run;
- no model/agent execution.

Source files were re-fetched after repository writes for inspection. This is not a substitute for runtime tests. The branch is separate and has no PR; the UPKB workflow's PR trigger has therefore not been activated.

## Next action

After explicit approval, run the focused Critic/Evidence Gate tests and UPKB validator locally. Fix any failures, then run the full UPKB test suite. Ask separately before opening/updating a PR because that will automatically trigger GitHub Actions.


## Gate Semantics v1 — addendum (2026-11-29)

**Current branch head:** `99229084133b58a50513b2cd6075be1a4273bb5a`

Implemented in this package:
- Valid Critic `CHALLENGE` maps to `FAIL` (and claim-level `critic_status` must match the report outcome); `INCONCLUSIVE` and `BLOCKED` map to `BLOCKED`.
- Completed verifier `FAIL` remains `FAIL`; incomplete or blocked verifier execution maps to `BLOCKED`.
- Research aggregation uses `FAIL > BLOCKED > PASS`; `NOT_REQUESTED` is ignored when other records are gated and remains `NOT_REQUESTED` when no gate was requested.
- CLI diagnostics separate failed and blocked records and count only gated records.
- Added regression coverage for challenge, inconclusive, completed verifier failure, blocked verifier, aggregation precedence and challenge before verifier.

Files changed in the Gate Semantics package:
- `UPKB/tools/critic_gate.py`
- `UPKB/tools/evidence_gate.py`
- `UPKB/SCHEMA/verification_report.schema.json`
- `UPKB/tests/test_evidence_gate.py`

The package is source-inspected after writes, but **no Python tests or UPKB validator were run**. No workflow run or PR was created. Status remains **IMPLEMENTED / UNVERIFIED**. 

## Gate Semantics v1.1 — report-backed verifier failure (2026-11-29)

A claim-level `verifier_status: failed` is no longer sufficient to produce a failed gate. The Evidence Gate now requires the same complete verifier artifact chain as a pass: Critic PASS first; verifier report reference and SHA-256; schema-valid report; matching research/claim/project/analyst/verifier/snapshot metadata; and coverage of every claim evidence source. A completed report outcome must match the claim status (`failed` ↔ `FAIL`, `independent_pass` ↔ `PASS`). Missing report or incomplete source coverage is BLOCKED; digest, schema, metadata, or outcome mismatch is FAIL. The research schema now requires analyst and verifier identities and both report references/digests for either completed verifier status.

Six regression tests were added for missing report, valid report-backed failure, bad digest, metadata mismatch, outcome mismatch, and missing source coverage. Source files were re-fetched after the edits. **No tests or validator were run**; status remains IMPLEMENTED / UNVERIFIED. No CI, PR, merge, or main-branch change.


## Gate hardening follow-up — three-role separation and malformed-record guard (2026-11-29)

Implemented on this branch after static audit:
- Evidence Gate now requires analyst, critic and verifier IDs and rejects every pairwise identity collision. Comparisons use equality checks rather than hashing untrusted values.
- Verification artifact paths now use the same exact path shape as Critic artifacts: exactly three POSIX components under ARTIFACTS/RESEARCH_VERIFICATION/, ending in .json; traversal, absolute paths, backslashes, wrong depth and wrong extension are rejected.
- UPKB validator records schema-invalid research records and skips secondary claim/source traversal and Evidence Gate evaluation for those records. The schema diagnostic remains the primary reported error; malformed arrays/objects are not forwarded into the gate.
- Added regression test for critic/verifier identity collision.

Code commits in this follow-up: 8e92c88f982a9798b5f409f337855ead6e8ab93a, 2eb75b2114a0640a3edfa19a925e23ff3c56e2d4, afc6d690227368bc0181550f5dfd681055e3966c, 6e2cac4a5dd2899c44d4a9c96ac4ce264f223887.

Verification status: source writes were accepted by GitHub and inspected through repository reads. No Python tests, UPKB validator, CI, PR, merge, model or device operation was run. Status remains IMPLEMENTED / UNVERIFIED. Path edge cases and malformed-record behavior still require runtime regression tests.


## Validator robustness follow-up — malformed indexes and checkpoint containment (2026-11-29)

Further source review found malformed secondary-index values could still cause runtime exceptions even after Research schema failures were skipped. Hardened the validator:
- Schema-invalid Experiment records are now excluded from foreign-key lookups, preventing unhashable/wrong-type research_id values from reaching dict lookup.
- project_id is only checked against the project ID set when it is a string; malformed values are left to the JSON Schema diagnostic.
- Pull request identity now requires a non-empty string repository and a true integer number (booleans excluded).
- Agent records require a non-empty string agent_id before duplicate detection.
- Checkpoint file reads resolve paths and reject any path outside UPKB, including traversal and symlink escapes; loaded checkpoint JSON must be an object before field access.

Code commits: 86bd618db51e490a499b77bf06e3019194b4bfde and d8419aec491b454088d54bcd0eba005287038b06.

No tests or validator execution performed. This is static hardening only; status remains IMPLEMENTED / UNVERIFIED. Next verification should include malformed arrays/objects in agent, pull-request, experiment, checkpoint and research indexes, plus checkpoint traversal/symlink tests.


## Validator static-audit correction — 2026-11-29

A follow-up read of the latest validator source found a literal escaped newline between the declarations of invalid_research_records and invalid_experiment_records. That made validate_upkb.py syntactically invalid. Corrected the declarations onto separate Python lines and added test_upkb_validator_source_compiles so the contract suite explicitly guards against this regression.

Additional fail-closed hardening in the same validator update:
- non-string project evidence status no longer reaches set membership and can raise TypeError;
- malformed/missing MASTER_INDEX, AGENT_INDEX and secondary index documents now produce explicit errors rather than being silently skipped;
- MASTER_INDEX paths must resolve to existing files inside UPKB;
- schema-invalid Environment records are excluded from environment foreign-key resolution;
- schema-invalid Research records are excluded from the research foreign-key map as well as gate evaluation;
- JSON decoding, Unicode decoding, invalid path values and symlink-resolution errors are reported as load failures.

Commits: validator fix 878217c57a27d095dcfd67165171993061dda8ad; syntax regression test 58c07449cbb853c8a2fed8c47221a63055c27835.

The modified source and test were fetched again from the branch and inspected. **No Python tests, validator execution, context build, or CI run was performed.** This fixes the statically identified syntax defect but does not establish runtime correctness. Status remains **IMPLEMENTED / UNVERIFIED**.

- Follow-up path tightening: MASTER_INDEX references must resolve specifically inside UPKB/INDEX, not merely somewhere inside UPKB. This rejects a valid-but-mispointed reference to a project artifact. Commit: e87c85ed2be176083e0810265a4247226b19f0f7.
 

## Critic abstention and malformed-schema hardening — 2026-11-29

Static review found that a Critic report could declare NO_ISSUE_FOUND while listing abstentions and still pass. Critic Gate now returns BLOCKED when abstentions are present; a report that admits incomplete review cannot authorize Independent Verifier.

Both Critic Gate and Evidence Gate now handle report path resolution/read failures as BLOCKED rather than leaking filesystem exceptions. Both also catch JSON Schema SchemaError when a report schema itself is invalid and return a closed FAIL result.

Added regression cases for:
- NO_ISSUE_FOUND with abstentions;
- invalid Critic report schema;
- invalid verification report schema.

Removed one duplicate Critic CHALLENGE test that asserted the same behavior twice.

Commits: fc4eb40877ef2090fc0d6705740f9fa3fb04aa19; 301cc0b0210f0ea650d7fbfd283c79e2649a85a8; f241e7bca1453600f4f1927b6d48f1bf70836a70; 7a79724731802203b5bc5c22dc3bfc824be21fe4.

Source and test files were re-fetched after writes. **No tests, validator, context builder or CI were executed.** Status remains IMPLEMENTED / UNVERIFIED.

## Cross-reference invalid-record exclusion — 2026-11-29

A further validator audit found that invalid Research/Experiment/Environment records were excluded from dependent maps only when their JSON Schema validation failed. Errors discovered earlier in the record pass (for example an unknown project_id or duplicate identity) were not included in that exclusion. The record error boundary now begins before identity and project checks, and any record-level error excludes the record from downstream foreign-key resolution. Added a regression test where an invalid Research record must not satisfy an Experiment's research_id reference. Commits: 42871dd3b3efd8755fccbf9b54eda522664afbd0 and 710f13e98c02c498b027a14f3486e7c4bcb873d7. Source/test were re-fetched; no tests or validator execution performed. Status remains IMPLEMENTED / UNVERIFIED.

## MASTER_INDEX traversal rejection — 2026-11-29

MASTER_INDEX path validation now rejects absolute paths, parent traversal components and backslash-separated paths before resolving the target, in addition to requiring an existing file under UPKB/INDEX. Added a regression test for ../ traversal. Commits: f1e9760d6b1079031bd706b5baba2cb8c4f44bec and 48d7fde0aa764b09b8cb29d625fe6da0112e65a9. No tests or validator execution performed; status remains IMPLEMENTED / UNVERIFIED.


### 2026-11-29 — standalone Evidence Gate malformed-index guard

The standalone Evidence Gate CLI now validates research-index structure and each record against the Research schema before evaluating claims. Malformed index documents, non-object entries, invalid UTF-8, unavailable/invalid schema, and schema-invalid records return `ERROR` (exit 2) rather than silently appearing as an empty `NOT_REQUESTED` run. A valid empty index remains `NOT_REQUESTED`. Five regression tests were added. Source-level only; no tests or CI were executed. Status remains **IMPLEMENTED / UNVERIFIED**. Commits: `d3ee9fcdd7434b23f9928920b4fb35595415347b`, `072b60d21ff50cb7e7d6799b0f6dfe6712d2c72e`.


The invalid-UTF-8 regression fixture was corrected to contain an actual raw `0xFF` byte rather than the printable JSON escape sequence. Test-source-only correction: `cd2d7e9f57796e2007ab06b2652679bad0936782`. No tests were run.
