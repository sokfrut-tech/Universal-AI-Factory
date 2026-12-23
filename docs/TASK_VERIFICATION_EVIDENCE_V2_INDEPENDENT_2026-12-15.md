# Task Verification Evidence v2 — independent verifier binding

**Status:** isolated contract and pure semantic validator; Task Ledger runtime is unchanged.

## Why v2 exists

Task Evidence v1 binds task, project, repository, base/tested commit, profile, required checks and evidence digests. Its verified_by field is provenance, not proof of process separation. The new GitHub workflow can produce a platform-observed verification report containing a second API recheck and three distinct GitHub runner IDs. V2 defines how a trusted coordinator can bind that report to a task.

## Payload additions

V2 retains the v1 task/check fields and adds:

- independent_verification.result: a complete result matching factory.independent-verification-result v1, with PASS and the exact PLATFORM_METADATA_RECHECK_AND_RUNNER_SEPARATION class.
- independent_verification.evidence: artifact kind, canonical GitHub Actions observer-run URI, and SHA-256 of the verifier result artifact bytes.

The result includes source/observer run IDs, source commit, checked-out commit, base commit, required job name, source/collector/verifier job IDs, three runner IDs, recheck booleans and explicit limitations.

## Trusted coordinator context

The pure validator accepts expected_independent_verification separately from the task payload. It requires the caller to supply these values from fresh GitHub API evidence and a SHA-256 computed over downloaded verifier report bytes:

- source and observer run IDs;
- source, collector and verifier job IDs;
- source, collector and verifier runner IDs;
- PR source SHA, tested checkout SHA, base SHA and required source job;
- report artifact SHA-256 and canonical observer-run URI.

The validator rejects missing or extra context fields, missing/reused IDs, mismatch in any run/job/runner/commit binding, noncanonical report URIs, digest mismatch, missing required checks, duplicate check IDs, untrusted evidence hosts, and a missing external context.

**Do not build this context from the v2 payload itself.** That would make the comparison circular and provide no independent trust. A future adapter must query GitHub directly, download the verifier report from the observer workflow run, hash the exact bytes, and then construct the context.

## Compatibility and scope

- Existing v1 records and validation remain unchanged.
- The v2 schema is separately versioned and registered with UPKB schema validation.
- UPKB/tools/validate_task_evidence_v2.py is pure/offline: no HTTP, artifact download, command execution, provider call or ledger write.
- factory_runner/task_ledger.py, its transition table, its reducer and existing journal bytes are unchanged.
- The Task Ledger does not yet accept or persist v2. This contract is an isolated validated slice; a separate future adapter must add v2-aware append/completion gates while preserving legacy audit status and revalidating under the existing lock.
- A PASS remains a GitHub-platform metadata claim, not cryptographic runner attestation or proof of semantic test quality.

## Verification

UPKB/tests/test_task_verification_evidence_v2.py covers valid bindings, missing/extra trust context, source/observer run mismatch, source/base/checkout SHA mismatch, job/runner identity mismatch, repeated IDs, artifact URI/hash mismatch, rejected statuses, invalid class and check-set errors. UPKB schema validation checks the new Draft 2020-12 schema.
