# GitHub Actions Evidence Collector v1 — 2026-12-15

## Purpose

Add a read-only evidence collection step after the existing UPKB and Factory Core workflows. The collector obtains run, job and artifact metadata from the GitHub Actions REST API and emits a bounded JSON report. It does not replace the offline Verifier Run Manifest validator and does not claim that a successful CI conclusion proves a test's semantic quality.

## Trust boundary

- The collector workflow is triggered by `workflow_run` only after `UPKB validation` or `Factory Core & Scientific Center Tests` completes.
- It checks out the repository's default branch with persisted Git credentials disabled. It never checks out, imports or executes code from the source PR.
- Its GitHub token permissions are `actions: read` and `contents: read`; it has no repository write permission.
- It cross-checks the event payload against fresh GitHub API responses for repository, run ID, event type, branch, checkout SHA, PR source/base SHAs, required job names and conclusions.
- Pull-request source commit SHA and workflow checkout SHA are separate fields. For pull-request runs, the latter can be GitHub's synthetic merge commit.
- All jobs must be completed with `success` or `skipped`; a specifically required job must be uniquely present and `success`.
- Optional artifact downloads are bounded, require exact artifact names, reject expired/ambiguous artifacts and unsafe ZIP entries, and compute SHA-256 from the downloaded ZIP and each regular-file member in memory. ZIP members are never extracted or executed. GitHub's artifact digest is compared when present.
- API pagination, JSON response size, artifact size, ZIP member count and uncompressed bytes are capped. Redirects require HTTPS and an allowlisted GitHub/Azure artifact host; bearer credentials are not forwarded to redirected storage hosts.

## Report semantics

`PLATFORM_METADATA_ONLY` means the collector retrieved platform run/job/artifact metadata but did not download artifacts. `PLATFORM_METADATA_PLUS_COLLECTOR_HASHES` additionally means named artifacts were downloaded and their ZIP/member bytes were hashed by this collector. `COLLECTED` is a collection result, not an assertion that the verifier is authenticated.

The report explicitly retains these limitations:

- runner identity is not authenticated by this contract;
- executor/verifier process independence is not proven;
- a green job conclusion does not establish that the tests were relevant, complete, or resistant to tampering;
- downloaded artifacts remain untrusted data even after their digest is computed.

## Current integration scope

The new workflow observes only the two named workflows. It runs from the default branch after merge and skips fork-origin runs. No production provider dispatch, task ledger mutation, permissions expansion, secrets addition, source workflow changes, or main-branch change is included. Artifact hashing is available through the collector CLI when an exact `--artifact-name` is supplied; the initial observer workflow inventories artifacts without downloading arbitrary names.

## Verification

The local contract suite uses mocked GitHub API responses and in-memory ZIP fixtures. It covers correct PR merge/source SHA separation, event/API mismatch, run failure, failed/incomplete jobs, missing required jobs, fork runs, requested artifact absence/expiry, ZIP traversal, corrupt ZIPs and artifact digest mismatch. CI runs the same tests through the existing UPKB test discovery.
