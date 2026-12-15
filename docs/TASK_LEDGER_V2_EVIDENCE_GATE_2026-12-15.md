# Task Ledger — opt-in Task Evidence v2 gate

**Status:** additive runtime support behind explicit coordinator context; no automatic v2 mode.

## New API

The ledger exports VerificationContextV2. It contains the existing immutable VerificationContext for project/repository/base/tested commit/profile/required checks and a separate expected_independent_verification mapping created by the trusted coordinator.

The mapping is defensively copied and exposed as an immutable mapping. The caller must pass the context returned from the trusted GitHub evidence path; the ledger does not derive it from the task payload.

append_event accepts two new optional arguments:

- verification_context_v2: enables the v2 gate for task.verification_passed and revalidates the preceding v2 evidence at task.completed.
- require_v2_evidence: explicitly requires the v2 path for verification/completion events.

Existing v1 parameters and defaults are unchanged. Supplying v1 and v2 contexts together is rejected. A payload that claims factory.task-verification contract_version 2 is rejected if its shape is incomplete or no v2 context is provided.

## Verification sequence

1. The coordinator obtains the original GitHub workflow_run event payload.
2. The read-only context builder downloads the exact collector/verifier artifacts for that observer run, validates and hashes ZIP/JSON bytes, rechecks fresh API run/job/runner metadata, and creates trusted_context.
3. The coordinator supplies the independent-verification result and its evidence alongside that external context to Task Evidence v2 validation.
4. The ledger validates the new verification event before lock acquisition and again after acquiring the exclusive lock.
5. On task.completed, the ledger locates the latest verification event and revalidates v2 evidence under the same lock before appending completion.
6. Without the same v2 context, completion after a v2 verification is rejected.

## Audit behavior

audit_verification_status keeps existing v1 behavior. For v2:
- without a VerificationContextV2, it reports verification_unproven;
- with matching trusted context, it reports v2_verified;
- with mismatched external context, it reports verification_invalid.

The audit never rewrites historical records.

## Compatibility and security boundaries

- Existing v1 records, v1 validation and the append-only JSONL hash chain are unchanged.
- No migration or backfill is performed.
- Legacy tasks that do not opt into v2 retain their previous behavior.
- New v2 verification claims cannot be appended without the context, and later completion cannot bypass the v2 context requirement.
- The ledger is storage-only. It does not call GitHub, download artifacts, execute code, or grant permissions.
- A caller could still fabricate a Python context object; therefore only the trusted coordinator may construct/pass VerificationContextV2. The current model relies on the coordinator process boundary and GitHub platform metadata, not on cryptographic attestation.
- Task Evidence v2 is not enabled by default for all tasks. Runtime consumers must opt in explicitly after the observer/context workflow is live and validated.
