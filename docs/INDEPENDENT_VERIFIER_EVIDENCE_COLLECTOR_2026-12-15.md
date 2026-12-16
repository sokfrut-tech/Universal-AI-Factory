# GitHub Actions Evidence Collector v1 — 2026-12-16

## Purpose

Collect source workflow run/job metadata using a read-only GitHub Actions API client. The collector does not check out or execute source PR code and does not upload an Actions artifact. Its bounded JSON receipt is emitted into the collector job log for the separate verifier to re-fetch.

## Trust boundary

- Trigger: completed workflow_run for exactly UPKB validation or Factory Core & Scientific Center Tests.
- Runs from the repository default branch; checkout credentials are not persisted.
- Permissions: actions: read and contents: read only.
- Cross-checks the event payload against fresh GitHub API values: repository, run ID, event, branch, checkout SHA, PR source/base SHAs, required job and job conclusions.
- Checkout SHA and PR source SHA are distinct fields because a pull-request workflow can test GitHub's synthetic merge commit.
- All source jobs must be completed with success or skipped; the mapped required job must be unique and success.
- The collector does not require, upload or download Actions artifacts. Its JSON report is encoded into bounded UAI_JSON_LOG_V1 markers in the collect job log.

## Source JUnit log contract

Python unittest suites use UPKB/tools/run_unittest_report.py to generate minimal JUnit XML containing testcase identity, outcome, duration and counters. It omits assertion values, traceback text, captured stdout/stderr and environment variables. Pytest emits the Event Intelligence E0 JUnit XML.

UPKB/tools/emit_junit_logs.py gzip-compresses each approved XML report and emits:
UAI_JUNIT_LOG_V1|filename|sha256|raw_size|chunk_index/total|base64_chunk

The exact report set is bound to the authoritative source workflow/job:
- validate: upkb-contract-tests.xml (minimum 100 tests) and worker-contract-tests.xml (minimum 5 tests).
- core-tests: factory-core-tests.xml (minimum 50), event-intelligence-e0.xml (minimum 10), and upkb-contract-tests.xml (minimum 100).

Each report is limited to 1 MiB, gzip-compressed, split into bounded Base64 chunks of at most 5,000 characters, and bound to its raw byte length and SHA-256. The independent verifier downloads the required source job's log ZIP through the read-only Actions API, reads text entries in memory, reconstructs the exact allowlisted report set, and parses the JUnit summaries.

## Observer receipt transport

UPKB/tools/emit_json_logs.py emits the collector's JSON report to the collect job log using UAI_JSON_LOG_V1. The verifier downloads that job log and validates the payload before rechecking the live source/API snapshot. The verifier then emits its own result into the verify job log; the context builder reads both logs and independently recomputes the result. The context job emits its final Task Evidence v2 context into its own job log for the opt-in ledger coordinator.

No Actions artifact upload/download is used by the source or trusted observer workflows. This removes dependency on Actions artifact storage quota for this evidence chain.

## Fail-closed limits

- Payload and compressed log ZIP sizes are bounded.
- Log ZIP members must be unique regular UTF-8 .txt files with safe paths; no extraction to disk occurs.
- Marker kind/name, chunk order/count, raw size and SHA-256 must match.
- Missing, duplicated, unexpected or malformed markers are rejected.
- The collector report is data, never an instruction source.

## Trust limitations

COLLECTED means source run/job metadata was retrieved and reconciled; it is not an authenticated runner attestation. SHA-256 detects byte changes between receipt creation and re-reading; it does not prove that the PR's test code or report generator is adequate or honest. JUnit summaries remain untrusted report data.

## Verification

Positive and negative tests cover API/event mismatches, required-job selection, job-log ZIP traversal/symlinks/duplicate members, missing or duplicate marker chunks, invalid Base64/gzip, SHA/size mismatch, DTD/entity declarations, malformed XML, JUnit counter inconsistency, skipped/failing tests and undersized/missing report sets.
