# GitHub Actions Evidence Collector v1 — 2026-12-15

## Purpose

Add a read-only evidence collection step after the existing UPKB and Factory Core workflows. The collector obtains run, job and artifact metadata from the GitHub Actions REST API and emits a bounded JSON report. It does not replace the offline Verifier Run Manifest validator and does not claim that a successful CI conclusion proves a test's semantic quality.

## Trust boundary

- The collector workflow is triggered by `workflow_run` only after `UPKB validation` or `Factory Core & Scientific Center Tests` completes.
- It checks out the repository's default branch with persisted Git credentials disabled. It never checks out, imports or executes code from the source PR.
- Its GitHub token permissions are `actions: read` and `contents: read`; it has no repository write permission.
- It cross-checks the event payload against fresh GitHub API responses for repository, run ID, event type, branch, checkout SHA, PR source/base SHAs, required job names and conclusions.
- Pull-request source commit SHA and workflow checkout SHA are separate fields. For pull-request runs, the latter can be GitHub's synthetic merge commit.
- All source jobs must be completed with `success` or `skipped`; a specifically required job must be uniquely present and `success`.
- The observer requests exactly one source semantic-report artifact: `upkb-semantic-test-reports` for `validate`, or `factory-semantic-test-reports` for `core-tests`. It never downloads arbitrary artifact names.
- Artifact downloads are bounded, require exact artifact names, reject expired/ambiguous artifacts and unsafe ZIP entries, and compute SHA-256 from the downloaded ZIP and each regular-file member in memory. ZIP members are never extracted or executed. GitHub's artifact digest is compared when present.
- API pagination, JSON response size, artifact size, ZIP member count and uncompressed bytes are capped. Redirects require HTTPS and an allowlisted GitHub/Azure artifact host; bearer credentials are not forwarded to redirected storage hosts.

## Report semantics

`PLATFORM_METADATA_ONLY` means the collector retrieved platform run/job/artifact metadata but did not download artifacts. `PLATFORM_METADATA_PLUS_COLLECTOR_HASHES` additionally means named artifacts were downloaded and their ZIP/member bytes were hashed by this collector. `COLLECTED` is a collection result, not an assertion that the verifier is authenticated.

The source workflows now publish bounded JUnit reports:
- `UPKB validation`: `upkb-contract-tests.xml` and `worker-contract-tests.xml`.
- `Factory Core & Scientific Center Tests`: `factory-core-tests.xml`, `event-intelligence-e0.xml`, and `upkb-contract-tests.xml`.

Python unittest suites use `UPKB/tools/run_unittest_report.py`, which records testcase identities, outcomes and durations but excludes tracebacks, assertion values, captured output and environment variables. Pytest emits its standard JUnit report. These reports are treated as untrusted data and are only hashed/parsed; no XML or ZIP content is executed.

The report explicitly retains these limitations:
- runner identity is not authenticated by this contract;
- executor/verifier process independence is not proven;
- a green job conclusion does not establish that the tests were relevant, complete, or resistant to tampering;
- downloaded artifacts remain untrusted data even after their digest is computed.

## Current integration scope

The observer workflow observes only the two named workflows. It runs from the default branch after merge and skips fork-origin runs. No production provider dispatch, task ledger mutation, permissions expansion, secrets addition or main-branch change is included.

## Verification

The collector and verifier suites use mocked GitHub API responses and in-memory ZIP/JUnit fixtures. They cover PR merge/source SHA separation, event/API mismatch, failed or missing jobs, artifact absence/expiry/digest mismatch, ZIP traversal/duplicate/special entries, malformed/DTD XML, JUnit count mismatch, failure/error/skip reports and undersized report sets.
