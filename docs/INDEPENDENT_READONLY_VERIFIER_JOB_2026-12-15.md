# Independent Read-only Verifier Job v1 — 2026-12-15

## Purpose

Add a second GitHub Actions job that re-fetches source-run metadata independently from the collector process and compares it with the collected evidence report. The verifier runs on a separate GitHub-hosted runner and holds only read permissions.

## Independent checks

- Re-fetch the source workflow run, source job inventory, observer workflow run and observer job inventory through GitHub Actions REST API.
- Recheck source repository, run ID, event type, branch, checkout SHA, PR source/base SHA, successful completion and the required CI job.
- Compare every source job ID/name/status/conclusion/runner ID with the collector report; reject missing, extra or altered records.
- Require unique collector and verifier job names, collector completion success, and verifier job actively running.
- Require platform-reported runner IDs for the source required job, collector job and verifier job to be present and pairwise distinct.
- Validate the downloaded collector report against the versioned schema before reading trust-relevant fields.

## Isolation and permissions

The `verify` job is a separate `runs-on: ubuntu-latest` job with `actions: read` and `contents: read`. It checks out only the default branch and downloads the report artifact from the current observer workflow run. It does not check out the source PR, run source PR scripts, execute artifact members, publish a PR status, write to the Task Ledger, or access provider credentials.

The source CI, collector and verifier execute in separate GitHub Actions jobs. The verifier checks the platform-provided numeric `runner_id` fields and rejects missing or repeated runner IDs.

## What PASS means

`PLATFORM_METADATA_RECHECK_AND_RUNNER_SEPARATION` means that:
1. the verifier independently retrieved source and observer metadata from the GitHub API;
2. the collector report matched the fresh source API run/job inventory; and
3. GitHub reported three distinct runner IDs for the required source job, collector job and verifier job.

This does **not** cryptographically authenticate the runner or process, prove that the runner IDs are tamper-proof, prove that test commands were scientifically adequate, or establish that a test result is truthful. GitHub platform metadata remains the trust anchor. The result is a stronger platform-observed process separation, not a cryptographic attestation.

## Fail-closed cases

The verifier rejects schema-invalid or rejected collector reports, source/API/event disagreement, run or job failures, missing or extra job records, altered source commit bindings, wrong observer repository/event, missing collector/verifier jobs, non-running verifier, and missing or reused runner IDs.

## Verification

The positive/negative test suite uses independent fake API snapshots and covers successful PR source/merge SHA separation, tampered report fields, event/API mismatch, failed or missing jobs, runner ID reuse, missing runner IDs, and wrong observer identity. The UPKB validation workflow runs all tests and validates the new JSON schema.
