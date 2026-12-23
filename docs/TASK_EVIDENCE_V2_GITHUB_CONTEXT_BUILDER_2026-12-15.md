# Task Evidence v2 — live GitHub trusted-context builder

**Status:** read-only coordinator adapter; no Task Ledger runtime writes.

## Purpose

The Task Evidence v2 validator deliberately refuses to trust the independent-verification JSON embedded in a task payload. The expected values must come from a separate coordinator that obtains the original GitHub Actions artifacts and current GitHub API metadata independently.

## Implemented adapter

UPKB/tools/build_task_evidence_v2_context.py performs the following operations:

1. Reads the original workflow_run event payload available to the observer workflow job.
2. Confirms the selected observer run belongs to the repository, was triggered by workflow_run, uses the trusted default-branch workflow path, and is running from the repository default branch.
3. Finds exactly one non-expired collector artifact and one non-expired verifier artifact by exact names within that observer run.
4. Downloads the ZIP bytes using the read-only GitHub Actions API client. It validates every ZIP entry, rejects traversal/symlinks/special files/duplicate paths/encrypted entries, applies archive/member limits, and never extracts files to disk or executes them.
5. Recomputes the GitHub artifact ZIP SHA-256 and the exact JSON member SHA-256. If GitHub publishes its own artifact digest, the adapter compares it.
6. Validates the stored verifier result against the versioned schema.
7. Runs the independent verifier logic again using fresh GitHub API responses and the original workflow_run event. The stored verifier result must match the newly computed result, except for the expected verified_at timestamp.
8. Constructs the trusted context expected by Task Evidence v2, including source/observer run IDs, source/collector/verifier job IDs, three distinct runner IDs, source/checkout/base SHAs, required source job, canonical observer run URI and recomputed verifier-report SHA-256.

The adapter requires the observer workflow path to be .github/workflows/trusted-evidence-collector.yml. Task Evidence v2 currently requires a pull-request run with full source/base/checkout SHAs; push runs without a base SHA are rejected rather than guessed.

## Workflow integration

The trusted evidence workflow now contains a third read-only context job after the verifier job. It checks out only the default branch, installs the same jsonschema dependency range as existing UPKB CI, calls the context builder with the GitHub event payload and read-only token, and uploads task-evidence-v2-context-{source_run_id}. The output includes the separate trusted_context object and the exact independent_verification result/evidence fields expected by the v2 validator.

## Trust boundaries

- This job and the adapter do not write to the Task Ledger or alter legacy JSONL events.
- The context is grounded in GitHub API responses and downloaded artifact bytes, but GitHub Actions runner identity is still platform-reported, not cryptographically attested.
- SHA-256 establishes byte identity, not truthfulness of the test output.
- The builder output artifact is itself an input artifact; a consuming coordinator must retrieve it from the exact observer run and preserve its provenance. It must not accept a same-named artifact from another workflow run.
- A successful context build is not permission to merge, release, deploy, execute source PR code or perform any unrelated side effect.
