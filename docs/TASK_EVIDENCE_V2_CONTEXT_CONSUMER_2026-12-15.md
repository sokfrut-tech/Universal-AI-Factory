# Task Evidence v2 — trusted context consumer and ledger coordinator

**Status:** opt-in local coordinator adapter; no global dispatch enablement.

## Purpose

The GitHub context job emits a receipt artifact. A task coordinator must not trust that JSON merely because it was uploaded. It must fetch it from the exact selected observer run, recompute its hash, validate its structure and rebuild its claims against the source collector/verifier artifacts plus fresh GitHub API data.

## Implemented consumer

factory_runner/task_evidence_v2_coordinator.py provides:

- consume_trusted_task_evidence_v2_context(...): read-only context artifact consumer and verifier;
- append_verified_task_evidence_v2(...): explicit coordinator wrapper that consumes/rebuilds context, compares the task payload's independent_verification section to the fresh result, then delegates to append_event with VerificationContextV2.

The consumer requires the selected observer run to be completed successfully, to belong to the configured repository, to have been triggered by workflow_run, to point at .github/workflows/trusted-evidence-collector.yml, and to run from the authoritative repository default branch obtained from GitHub REST API.

It accepts exactly one artifact named task-evidence-v2-context-{source_run_id}, requires the artifact's workflow_run.id to match the selected observer run, rejects expired/ambiguous artifacts, applies bounded ZIP validation, recomputes the artifact and JSON member SHA-256, and compares GitHub's artifact digest when supplied.

The receipt contains the original workflow_run event payload. The consumer checks its digest, then invokes build_trusted_task_evidence_context again. That second pass downloads the original collector/verifier artifacts, checks their provenance and digests, validates the verifier schema, re-fetches source/observer run and job data, and recomputes the independent result. The stored receipt must exactly match the rebuilt stable fields; its own self-asserted trusted_context is never used as the source of truth.

The resulting VerificationContextV2 is built from the recomputed trusted_context, not the uploaded values. The supplied task VerificationContext must match the GitHub repository, base commit and tested checkout commit. Project/profile/required-check policy remains coordinator-owned.

## Ledger behavior

append_verified_task_evidence_v2 supports only task.verification_passed and task.completed. For verification_passed, the task payload's independent_verification must equal the fresh reconstructed result. The wrapper then calls the existing append_event API with the immutable VerificationContextV2; the ledger validates before and under lock. For completion, the same live context is rebuilt and supplied again so the ledger revalidates the preceding v2 record under lock.

This wrapper is explicit and opt-in. It is not automatically invoked by existing task dispatchers, workflows or providers.

## Trust boundaries

- GitHub Actions REST metadata and runner IDs remain platform-reported, not cryptographically attested.
- SHA-256 confirms byte identity, not test truth.
- The context receipt is not accepted merely because its own digest or embedded status looks correct; the consumer rebuilds it from the source run and artifacts.
- The adapter only uses read API methods and existing local ledger append; it does not dispatch providers, execute PR artifacts, rerun workflows or change permissions.
- No production provider dispatch or global v2 mode is enabled.

## Verification

The coordinator contract tests cover valid consumption, exact observer-run artifact binding, expiry, digest mismatch, missing/ambiguous artifacts, observer failure/path/branch mismatch, tampered context, event hash mismatch, task repository/commit mismatch, successful v2 append, payload mismatch rejection and completion with fresh context.
