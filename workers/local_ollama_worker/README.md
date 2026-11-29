# Local Ollama Worker — execution ledger

The worker remains loopback-only and zero-cost. This layer adds durable run identity and conservative recovery; it does not dispatch to hosted models.

## Execution records

Per-task state is written atomically under `coordination/local_worker/ledger/<task_fingerprint>.json`. The directory is local runtime state and is ignored by Git. The ledger stores hashes and execution metadata, not task or prompt contents.

- `RUNNING`: persisted before the Ollama generation request.
- `COMPLETED`: a substantive draft report was atomically written and its SHA-256 recorded.
- `INCOMPLETE`: Ollama stopped at `done_reason=length`; report exists but requires human completeness review.
- `FAILED`: a response arrived but was too short to create a report.
- `OUTCOME_UNKNOWN`: request, process, or report persistence ended ambiguously. The model may have completed remotely inside the local Ollama process; the worker cannot infer that from a client-side timeout.
- `OUTCOME_UNKNOWN` is never replayed automatically. Use `--retry-unknown` only after deciding that a duplicate generation is acceptable.

On startup, a stale `RUNNING` ledger record is reconciled to `OUTCOME_UNKNOWN`. If a report exists and contains the matching run ID, the ledger is reconciled to `COMPLETED` instead.

Before a ledger-supplied report path is read, the worker accepts only the expected
`coordination/<channel>/outbox/REPORT_*.md` shape, rejects absolute paths,
traversal and non-POSIX separators, and resolves symlinks to ensure the target
remains inside the repository. An unsafe path is never read and leaves the run
`OUTCOME_UNKNOWN`; a completed ledger with an unsafe/missing report is not trusted.

## Timeout controls

- `--request-timeout-s` (default 240): maximum socket inactivity wait passed to each HTTP request.
- `--max-generation-wait-s` (default 300): shared monotonic budget across the initial generate call and the HTTP-400 compatibility fallback.
- Remaining budget is recomputed before fallback. A timeout after request dispatch is recorded as `OUTCOME_UNKNOWN`, not a clean failure.

Python urllib's timeout is a socket inactivity timeout, not a hard process-kill deadline. It does not cancel generation inside Ollama. The worker therefore does not claim hard cancellation or exactly-once execution.

## Concurrency and recovery

Only one worker process may execute against a repository at a time. An exclusive lock at `coordination/local_worker/worker.lock` prevents concurrent executions. If the process is killed, the lock remains. Confirm that no worker process is running before manually deleting a stale lock; it is deliberately never auto-deleted.

Dry-run is read-only: it does not reconcile or write the ledger. It reports the current ledger state beside each pending task.

## Example

```powershell
./workers/local_ollama_worker/run_local_worker.ps1 -Channel qwen -Once
```

If the previous attempt is recorded as `OUTCOME_UNKNOWN`, inspect its ledger record and local Ollama state first. Only then, if duplicate work is acceptable:

```powershell
./workers/local_ollama_worker/run_local_worker.ps1 -Channel qwen -Once -RetryUnknown
```

All report outputs remain drafts. This worker does not create independent verification reports and cannot mark research claims VERIFIED.
