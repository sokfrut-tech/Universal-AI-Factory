# GitHub Actions Evidence Collector v1 — 2026-12-15

## Purpose

Add a read-only evidence collection step after the existing UPKB and Factory Core workflows. The collector obtains run and job metadata from the GitHub Actions REST API and emits a bounded JSON report. It does not replace the offline Verifier Run Manifest validator and does not claim that a successful CI conclusion proves a test's semantic quality.

## Trust boundary

- The collector workflow is triggered by workflow_run only after UPKB validation or Factory Core & Scientific Center Tests completes.
- It checks out the repository's default branch with persisted Git credentials disabled. It never checks out, imports or executes code from the source PR.
- Its GitHub token permissions are actions: read and contents: read; it has no repository write permission.
- It cross-checks the event payload against fresh GitHub API responses for repository, run ID, event type, branch, checkout SHA, PR source/base SHAs, required job names and conclusions.
- Pull-request source commit SHA and workflow checkout SHA are separate fields. For pull-request runs, the latter can be GitHub's synthetic merge commit.
- All source jobs must be completed with success or skipped; the specifically required job must be uniquely present and success.
- The collector does not download source JUnit artifacts. It records platform run/job metadata only; the independent verifier separately downloads the exact required source job's plain-text logs through the GitHub Actions REST API.

## Source JUnit log contract

Source CI uses UPKB/tools/run_unittest_report.py to write minimal JUnit XML for unittest suites. The report contains testcase identities, outcomes, durations and counters; it omits tracebacks, assertion values, captured stdout/stderr and environment variables.

UPKB/tools/emit_junit_logs.py compresses each approved XML report and emits bounded markers:
UAI_JUNIT_LOG_V1|filename|sha256|raw_size|chunk_index/total|base64_chunk

Only these filenames are allowed:
- UPKB validation: upkb-contract-tests.xml (minimum 100 tests) and worker-contract-tests.xml (minimum 5 tests).
- Factory Core: factory-core-tests.xml (minimum 50), event-intelligence-e0.xml (minimum 10), and upkb-contract-tests.xml (minimum 100).

Each payload is split into chunks of at most 5,000 Base64 characters, carries a SHA-256 and exact uncompressed byte count, and is reassembled in memory by the independent verifier. The job log is downloaded through GET /repos/{owner}/{repo}/actions/jobs/{job_id}/logs; the redirect is HTTPS-only and bearer credentials are not forwarded to the log-storage host.

The source workflows upload no semantic-test artifacts. This avoids dependence on Actions artifact storage quota for the source CI suites. The observer still stores its own small collector/verifier/context receipts as run-scoped artifacts.

## Report semantics

PLATFORM_METADATA_ONLY means the collector retrieved platform run/job/artifact metadata but did not download artifacts. COLLECTED is a collection result, not an assertion that the verifier is authenticated.

The report explicitly retains these limitations:
- runner identity is not authenticated by this contract;
- executor/verifier process independence is not proven;
- a green job conclusion does not establish that the tests were relevant, complete, or resistant to tampering;
- source job logs and JUnit markers remain untrusted report data, even after their SHA-256 values are checked.

## Current integration scope

The observer workflow observes only the two named workflows. It runs from the default branch after merge and skips fork-origin runs. No production provider dispatch, task ledger mutation, permissions expansion, secrets addition or main-branch change is included.

## Verification

The collector and verifier suites use mocked GitHub API responses and in-memory log/JUnit fixtures. They cover PR merge/source SHA separation, event/API mismatch, failed or missing jobs, absent/malformed markers, incomplete/duplicate chunks, SHA mismatch, malformed/DTD XML, JUnit count mismatch, failure/error/skip reports and undersized report sets.
