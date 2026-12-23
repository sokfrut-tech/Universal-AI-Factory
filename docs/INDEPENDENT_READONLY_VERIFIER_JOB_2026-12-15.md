# Independent Read-only Verifier Job v1 — 2026-12-16

## Purpose

A separate GitHub Actions verify job independently re-fetches source/observer metadata and reads the collector receipt and source JUnit summaries from plain-text job logs. It performs no Actions artifact upload/download and has only read permissions.

## Independent checks

- Re-fetch source workflow run and job inventory, plus observer run/job inventory, from GitHub Actions REST API.
- Reconcile source repository, run ID, workflow name/path, event, branch, checkout SHA, PR source/base SHA, successful completion and the required CI job.
- Compare every source job ID/name/status/conclusion/runner ID with the collector receipt; reject missing, extra or altered records.
- Retrieve the unique successful collect job's plain-text log from the same observer run, reconstruct its bounded UAI_JSON_LOG_V1|collect receipt and validate SHA/size.
- Require unique collector and verifier job names, collector completion success and a verifier job that is actively running during the independent check.
- Require platform-reported runner IDs for the source required job, collector job and verifier job to be present and pairwise distinct.
- Download the required source job's plain-text log using GET /repos/{owner}/{repo}/actions/jobs/{job_id}/logs.
- Reconstruct only the exact JUnit report set for the selected source workflow. Verify contiguous unique chunks, exact raw sizes and SHA-256 values before parsing.
- Validate JUnit root/suite counters against testcase entries; require unique testcase identities; reject DTD/entities, malformed XML, failures, errors, skipped tests, undersized suites and unexpected/missing reports.

## Reviewed report contract

For UPKB validation / validate:
- upkb-contract-tests.xml: minimum 100 testcases.
- worker-contract-tests.xml: minimum 5 testcases.

For Factory Core & Scientific Center Tests / core-tests:
- factory-core-tests.xml: minimum 50 testcases.
- event-intelligence-e0.xml: minimum 10 testcases.
- upkb-contract-tests.xml: minimum 100 testcases.

These are reviewed lower bounds, not quality scores. Any failure, error or skip rejects the verifier result.

## Receipt flow without Actions artifacts

The collector emits a compact JSON receipt into its job's plain-text log. The verifier reads it from the collect job log, then independently reads the source job's plain-text log. It emits UAI_JSON_LOG_V1|verify receipts into its own log. The context builder later reads both job logs and repeats the API/JUnit checks. No report is uploaded as a GitHub Actions artifact.

## Isolation and permissions

The verify job is a separate ubuntu-latest job with actions: read and contents: read. It checks out only the default branch. It does not check out or execute source PR code, execute report payloads, write to the Task Ledger, publish PR status, or access provider credentials.

The source CI, collector and verifier execute in separate GitHub Actions jobs. The verifier checks platform-provided numeric runner_id values and rejects missing or reused IDs.

## What PASS means

PLATFORM_METADATA_RUNNER_SEPARATION_AND_JUNIT_RECHECK means:
1. source and observer metadata were independently retrieved from GitHub API;
2. the collector JSON receipt matched fresh source run/job metadata;
3. GitHub reported three distinct runner IDs for source, collector and verifier jobs;
4. source job logs were independently fetched and the exact JUnit set was reconstructed, SHA/size checked and validated for zero failures/errors/skips.

It does not cryptographically authenticate runners/processes, make runner IDs tamper-proof, prove test-code adequacy, or prove that test results are truthful. The PR under test can modify its test code and report generator. The result is a rechecked report plus platform-observed process separation, not a cryptographic attestation.

## Fail-closed cases

The verifier rejects schema-invalid receipts, event/API disagreement, unreviewed workflow paths/jobs, failed or missing jobs, incomplete inventories, source SHA mismatch, wrong observer repository/event, missing collector/verifier jobs, non-running verifier, missing/reused runner IDs, inaccessible or oversized plain-text logs, invalid UTF-8, missing/extra/duplicate/out-of-order markers, invalid Base64/gzip, SHA/size mismatch, malformed JUnit XML, inconsistent counters, duplicate testcase identities, failures/errors/skips and counts below reviewed minima.
