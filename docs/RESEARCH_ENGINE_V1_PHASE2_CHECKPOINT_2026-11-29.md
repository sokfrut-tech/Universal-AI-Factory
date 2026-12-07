# Research Engine v1 — Phase 2 Evidence Gate checkpoint

- **Date:** 2026-11-29
- **Status:** CI VERIFIED ON FEATURE BRANCH
- **Branch:** `docs/research-engine-v1-spec-2026-11-28`
- **PR:** [#32](https://github.com/sokfrut-tech/Universal-AI-Factory/pull/32) (draft; not merged)
- **Scope:** offline evidence gate for research claims and verification report artifacts.
- **Not performed:** no merge, no model invocation, no external agent dispatch, no Android/PC runtime operations.

## Implemented

1. Added `UPKB/SCHEMA/verification_report.schema.json` (Draft 2020-12).
2. Extended research claim schema: `independent_pass` requires a verifier ID, verification report path and SHA-256.
3. Added `UPKB/tools/evidence_gate.py`:
   - offline-only file inspection;
   - safe path confinement to `UPKB/ARTIFACTS/RESEARCH_VERIFICATION/`;
   - report SHA-256 check;
   - report schema and date/enum validation;
   - exact research/claim/project/analyst/verifier identity matching;
   - distinct analyst and verifier IDs;
   - completed PASS outcome;
   - verification report must cover every source ID cited by the claim.
4. Integrated Evidence Gate into `UPKB/tools/validate_upkb.py`.
5. A research record cannot claim lifecycle `VERIFIED` unless every claim passes the Evidence Gate, there is at least one claim, and top-level `verification_status` is `VERIFIED`.
6. Added direct and end-to-end validator contract tests for valid reports, missing artifacts, bad hashes, metadata mismatch, missing source coverage, same analyst/verifier, unsafe paths and VERIFIED lifecycle.

## Gate semantics

- `PASS`: the referenced report is present, hash-matched, schema-valid and consistent with the claim.
- `BLOCKED`: required independent verification is absent or incomplete.
- `FAIL`: malformed/tampered report, invalid schema, unsafe path or mismatched metadata.
- `NOT_REQUESTED`: no independent verification is claimed and record is not marked VERIFIED.

The gate is deterministic and does not access the network.

## Trust boundary

The gate validates the artifact and its internal consistency. It **does not authenticate the real-world identity of the verifier** and does not prove that the declared agent actually performed the review. Agent identity is currently a declared identifier. Cryptographic signatures or a trusted execution/dispatch attestation are a separate future trust layer. Do not describe this gate as cryptographic agent authentication.

## Verification

GitHub Actions [run #46225780924](https://github.com/sokfrut-tech/Universal-AI-Factory/actions/runs/46225780924) completed SUCCESS on head commit `8d003e187e98facdbfed900a4f8aa306452d6dbc`.

- UPKB validation: SUCCESS — 15 projects, 62 indexed records, 10 JSON Schemas.
- Context packet build: SUCCESS.
- Contract suite: **59/59 tests passed** (0.870 s).
- Direct Evidence Gate and validator integration tests passed, including valid report acceptance and missing-report rejection.

This verifies the checked-in implementation and test contracts at that exact commit. It does not authenticate real agent identity, prove an external agent executed a review, or validate live model/device behavior.

## Next step

Run the existing PR validation workflow and inspect the exact head SHA, test count, logs and final conclusion. If green, Phase 2 can be marked CI-verified. Next design step is a trusted verifier provenance/attestation boundary, not an automatic external-agent dispatch.
