# Task Evidence Contract v1 — Design and Compatibility Gate

**Status:** design proposal; documentation-only branch. No runtime enforcement is enabled.
**Branch base:** PR #34 head `01a929c8124242307a3547bd55afc5661b1322f7`.
**Scope:** define the evidence required before a task can be marked verified/completed. No changes to the ledger implementation, UPKB schemas, workflows, permissions, dispatchers, or other repositories.

## 1. Problem statement

The current task ledger transition table requires:

`task.verification_passed: running -> verified`
`task.completed: verified -> completed`

However, the current writer accepts any JSON-object payload for `task.verification_passed`. The existing happy-path test uses `{"note":"metadata only"}`. Therefore the state transition proves only that an event was appended, not that a verification was performed or that its result applies to the intended source revision.

This is a contract gap, not evidence that an actual task has been falsely completed. No runtime behavior is changed by this document.

## 2. Required verification evidence payload

A new verification event should require a versioned object with these fields:

```json
{
  "contract": "factory.task-verification",
  "contract_version": 1,
  "task_id": "TASK-123",
  "project_id": "PROJECT-456",
  "repository": "owner/repository",
  "base_commit": "40-character-git-sha",
  "tested_commit": "40-character-git-sha",
  "profile_id": "repo-policy-profile@revision",
  "checks": [
    {
      "check_id": "unit-tests",
      "result": "passed",
      "exit_code": 0,
      "evidence": {
        "kind": "workflow_run",
        "uri": "https://github.com/owner/repository/actions/runs/123",
        "sha256": "64-character-hex-digest"
      }
    }
  ],
  "verified_by": "agent-or-reviewer-id",
  "verified_at": "2026-12-05T12:00:00Z"
}
```

Normative rules:

- `contract` and `contract_version` are exact constants.
- Repository identity must match the task contract; it must not be inferred from a display name.
- `base_commit` and `tested_commit` must be full 40-character hexadecimal commit IDs. The tested commit must equal the commit the task claims to verify.
- `profile_id` must resolve to a versioned, repository-specific verification profile maintained outside task text. Task authors and agents cannot invent commands by embedding them in the profile reference.
- At least one check is required. Every required check must be `passed`; skipped, missing, unknown, timed-out, or failed checks cannot produce a passing verification event.
- Evidence must identify a durable artifact or authoritative run and include its content digest where the artifact is downloadable. A free-form note or agent assertion is not evidence.
- `verified_by` and `verified_at` are provenance fields, not proof by themselves.
- A successful verification does not authorize merge, release, deployment, account changes, or production actions.

## 3. Relationship to existing UPKB contracts

The current schemas were inspected on `main` at the design checkpoint.

- `UPKB/SCHEMA/task.schema.json`: `evidence` is an array of strings; the task record has no repository URL, source SHA, profile ID, or structured checks field.
- `UPKB/SCHEMA/agent_report.schema.json`: `evidence` is an array of strings; `checks` is an array of objects with required `name` and `result`, optional nullable `command`, `exit_code`, and `evidence`. Both schemas set `additionalProperties: false`.

Therefore v1 must NOT replace these existing fields with objects or inject new properties into the existing records. That would break validation.

Compatibility mapping:

| Evidence contract | Existing UPKB field | Compatibility rule |
|---|---|---|
| task identity | `task_id` | Preserve existing identifier |
| project identity | `project_id` | Preserve existing identifier |
| repository and tested revision | no direct field in task schema | Keep in a separate versioned task-evidence sidecar/envelope, keyed by task ID; do not overload `branch` or `checkpoint_id` |
| check name and result | `agent_report.checks[].name/result` | Map directly; retain the existing allowed result values |
| exit code | `agent_report.checks[].exit_code` | Map to integer or null; never infer a zero exit code |
| evidence reference | `agent_report.checks[].evidence` and top-level `evidence[]` | Store a URI/reference as a string; digest and evidence kind belong in the sidecar envelope |
| verification outcome | `verification_status` | Use `VERIFIED` only after the sidecar and required checks are validated |

The v1 sidecar is the authoritative structured proof. A proposed JSON Schema is provided at `UPKB/SCHEMA/task_verification_evidence.schema.json`; it is review material only and is not connected to runtime validation. Existing UPKB report/task records remain compatible projections and can link to the sidecar through their existing string evidence fields. If a future schema revision adds structured evidence, it must be a separately versioned schema with explicit migration and compatibility tests.

JSON Schema validates shape and local constraints only. A companion semantic validator must additionally enforce unique `check_id` values, exact task/repository binding, `tested_commit` equality with the claimed revision, profile existence/revision and revocation, required-check completeness, trusted evidence-provider identity, and artifact digest verification.

UPKB task status `active` is a broader work-state label. It must not be mechanically equated with ledger `claimed` or `running`. A mapping layer must use the event history and preserve unknown states rather than guessing.

## 4. Compatibility and rollout — fail closed without corrupting history

The existing ledger format has no explicit per-event schema version and its hash chain covers the exact payload. Reinterpreting or rewriting old events would invalidate hashes and audit history.

Required rollout:

1. **Read-only audit:** inventory current ledgers and classify verification payloads as legacy/unproven or contract-v1 evidence. Never rewrite records during this step.
2. **Versioned writer gate:** new `task.verification_passed` appends must validate the v1 payload before acquiring the write lock where possible, then revalidate task identity/head under the lock.
3. **Legacy preservation:** old events remain byte-for-byte readable. A legacy verification event must be reported as `verification_unproven` by a compatibility/audit view; it must not be silently upgraded to verified.
4. **Completion gate:** new `task.completed` events require a preceding verification event that has passed v1 evidence validation for the same task and tested commit.
5. **No silent migration:** if a legacy task needs renewed verification, append a new explicit verification record referencing the current exact commit. Do not edit historical JSONL lines.
6. **Versioned transition semantics:** choose and document whether the ledger stores an explicit `task.verification_recorded` followed by a validated `task.verification_passed`, or retains the existing event name with a versioned payload. Do not change the transition table until this choice and the legacy reducer behavior are covered by tests.
7. **No false green:** absent artifact access, unknown profile revision, mismatched SHA, or unavailable check result must remain unverified/blocked.

Important design constraint: simply validating the new payload in `append_event` is insufficient if `read_ledger` and `_reduce` still treat every historical verification event as verified. Writer, reader, reducer, and reporting semantics must be designed together.

## 5. Acceptance test matrix

### Positive cases
- Valid v1 payload with exact repository, base/tested SHA, pinned profile revision and all required checks passed.
- Multiple required checks, each with a distinct evidence reference and valid digest.
- Valid append is hash-chained; reread produces the same event and state.
- Completion succeeds only after an evidence-valid verification for the same tested commit.
- Retry with stale expected head is rejected without duplicating an event.

### Negative and adversarial cases
- Missing payload, note-only payload, wrong contract name, unsupported version, unknown properties.
- Invalid repository identifier; task/repository mismatch.
- Short, malformed, uppercase/lowercase-normalization edge cases for commit SHA; base/tested SHA mismatch.
- Empty checks; duplicate check IDs (semantic validator); unknown check ID; missing required check.
- `failed`, `skipped`, `not-run`, timeout, null or non-zero exit code for a required check.
- Missing evidence URI, unsupported evidence kind, malformed digest, artifact digest mismatch.
- Profile absent, unpinned, revoked, or changed after task start.
- Verification from another task, branch, repository, or commit.
- Attempted completion after a legacy/unproven verification event.
- Malformed JSON types, booleans in integer fields, NaN/Infinity, oversized payload, excessive check count.
- Tampering with evidence after append; hash-chain validation must detect changed bytes.
- Concurrent verification attempts and duplicate event IDs.
- Crash between validation and append; no partial event or false verified state.
- Existing legacy journal read: bytes and hashes remain unchanged and audit view marks verification as unproven.

## 6. Security boundaries

- Evidence URIs are references, not permission to fetch arbitrary URLs. A future verifier must use an allowlisted provider adapter and validate repository/run identity before downloading.
- Never put secrets, access tokens, private logs, or personal data in payloads.
- Do not execute commands supplied by task content or agent reports.
- The verifier consumes fixed policy profiles. No shell command string from the payload is executable.
- Verification and human approval are separate. Passing checks does not merge a PR.
- Keep provider-specific evidence adapters optional; the local ledger remains usable without paid APIs or external agents.

## 7. Implementation slices

**Slice A — schema and pure validator:** add a standalone schema/validator and positive/negative tests. No ledger behavior change.

**Slice B — reducer compatibility:** implement explicit legacy/unproven semantics and v1 evidence state; test old fixtures byte-for-byte.

**Slice C — writer enforcement:** require valid evidence for new verification events and gate completion against the same tested commit.

**Slice D — UPKB projection:** map verified evidence into existing task/report schemas without breaking existing indexes or records.

**Slice E — provider adapters:** optional read-only adapters for GitHub Actions and other approved evidence sources; never dispatch or rerun workflows automatically.

Each slice gets its own reviewed diff and tests. Do not combine with runner/Actions troubleshooting.

## 8. Out of scope

- Merging PR #34 or enabling auto-merge.
- Changing `main`, branch protection, Actions permissions, secrets, or workflows.
- Enabling the isolated patch executor.
- Automatically invoking Gemini, Claude, or any other provider.
- Cross-repository schema migrations or updates to Jarvis, AVTOY, OGAM, Antigravity, GitLab, or Cloudflare.
- Production deployment, release, publishing, or destructive cleanup.

## 9. Decision gate

Before Slice B/C implementation, independently review:
- event naming and state transition semantics;
- legacy journal compatibility;
- exact tested-commit binding;
- profile registry ownership and revocation behavior;
- evidence URI trust and digest verification;
- reducer behavior under partial/corrupt records.

Until those decisions and tests are complete, the existing ledger remains an append-only event journal, not a proof-of-test system.
