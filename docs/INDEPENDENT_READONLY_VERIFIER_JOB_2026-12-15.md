# Independent Read-only Verifier Job v1 — 2026-12-15

## Purpose

Add a second GitHub Actions job that re-fetches source-run metadata independently from the collector process, downloads the exact semantic-test artifact directly from the source run, and checks its JUnit summaries. The verifier runs on a separate GitHub-hosted runner and holds only read permissions.

## Independent checks

- Re-fetch the source workflow run, source job inventory, observer workflow run and observer job inventory through GitHub Actions REST API.
- Recheck source repository, run ID, workflow name/path, event type, branch, checkout SHA, PR source/base SHA, successful completion and the required CI job.
- Compare every source job ID/name/status/conclusion/runner ID with the collector report; reject missing, extra or altered records.
- Require unique collector and verifier job names, collector completion success, and verifier job actively running.
- Require platform-reported runner IDs for the source required job, collector job and verifier job to be present and pairwise distinct.
- Resolve the only allowed semantic artifact from the source workflow: `validate` maps to `upkb-semantic-test-reports`; `core-tests` maps to `factory-semantic-test-reports`.
- Download the artifact independently from the source run, verify the SHA-256 against both the collector's recomputed digest and GitHub artifact metadata when present, then parse only the exact expected JUnit filenames in memory.
- Check JUnit root and suite counters against testcase entries, require unique testcase identities, reject DTD/entity declarations, failures, errors, skipped tests, undersized suites, missing/extra reports, unsafe ZIP members and mismatched artifact/run IDs.

## Reviewed report contract

For `UPKB validation` / `validate`:
- `upkb-contract-tests.xml`: minimum 100 testcases.
- `worker-contract-tests.xml`: minimum 5 testcases.

For `Factory Core & Scientific Center Tests` / `core-tests`:
- `factory-core-tests.xml`: minimum 50 testcases.
- `event-intelligence-e0.xml`: minimum 10 testcases.
- `upkb-contract-tests.xml`: minimum 100 testcases.

These are reviewed lower bounds, not claims that a larger number of tests is necessarily better. They prevent empty or materially reduced reports from being accepted as semantic evidence. Any failures, errors or skips reject the verifier result.

## Isolation and permissions

The `verify` job is a separate `runs-on: ubuntu-latest` job with `actions: read` and `contents: read`. It checks out only the default branch. It does not check out the source PR, run source PR scripts, execute artifact members, publish a PR status, write to the Task Ledger, or access provider credentials.

The source CI, collector and verifier execute in separate GitHub Actions jobs. The verifier checks the platform-provided numeric `runner_id` fields and rejects missing or repeated runner IDs.

## What PASS means

`PLATFORM_METADATA_RUNNER_SEPARATION_AND_JUNIT_RECHECK` means that:
1. the verifier independently retrieved source and observer metadata from the GitHub API;
2. the collector report matched the fresh source API run/job inventory;
3. GitHub reported three distinct runner IDs for the required source job, collector job and verifier job;
4. the verifier independently fetched the expected report artifact, matched the artifact digest, and validated the bounded JUnit report structure, test identities and zero failure/error/skip counts.

This is stronger evidence than a workflow conclusion alone, but it does **not** cryptographically authenticate the runner or process, prove that runner IDs are tamper-proof, prove that the test implementation is adequate, or establish that a test result is truthful. PR-controlled test code and report generation can still be altered by the PR being tested. The result is a rechecked test summary plus platform-observed process separation, not a cryptographic attestation or proof of test semantics.

## Fail-closed cases

The verifier rejects schema-invalid or rejected collector reports, source/API/event disagreement, unreviewed workflow paths/jobs, run or job failures, missing or extra job records, altered source commit bindings, wrong observer repository/event, missing collector/verifier jobs, non-running verifier, missing or reused runner IDs, missing/expired/cross-run artifacts, SHA mismatch, unsafe ZIP content, unexpected/missing reports, invalid JUnit XML, inconsistent counters, duplicate testcase identities, failures/errors/skips and counts below the reviewed minimum.

## Verification

The positive/negative test suite uses fake API snapshots and in-memory ZIP/JUnit fixtures. CI also runs the report-generation tests and the independent verifier tests through UPKB validation.
