# Phase 2 Isolated Patch Executor Checkpoint — 2026-12-09

## Scope Implemented
- `factory_runner/isolated_executor.py`: disposable temporary workspace execution on top of `factory_runner/patch_validator.py`.
- `tests/test_isolated_executor.py`: 8 unit and adversarial containment tests covering clean execution, `applied_in_sandbox`, failing tests, timeouts, traversal/hunk/allowlist rejection, case-folding collision detection, symlink rejection, secret env exclusion, and bounded/redacted outputs.

## Security & Trust Boundaries Enforced
1. **Fail-closed preflight (`validate_patch`)**: rejects oversized patches, non-allowlisted target repos, short base SHAs, path traversal, symlinks/submodules, renames, and malformed hunks before creating a sandbox.
2. **Symlink & case-collision snapshot gate (`inspect_tree_safety`)**: refuses symlinks, non-regular entries, and case-folding collisions in the base snapshot and target patch paths.
3. **No-follow patch application (`apply_unified_patch_no_follow`)**: pure-stdlib unified diff applier verifying hunk offsets/context and writing without following symlinks (`O_NOFOLLOW` where available).
4. **Allowlisted verification profiles (`DEFAULT_PROFILES`)**: `shell=False` command tuples only, timeout enforced, network-enabled profiles rejected.
5. **Sanitized environment & redacted bounded evidence (`_sanitized_env`, `_redact_and_bound`)**: token/key/secret env vars excluded from child subprocesses; secret patterns redacted and outputs bounded before returning `ExecutionEvidence`.
6. **Disposable cleanup**: temporary workspace removed in `finally`, leaving `base_snapshot_dir` untouched.

## Explicit Boundary Note
`sandbox_boundary_note = "process-isolated disposable workspace with sanitized env; OS/container network namespace enforcement requires separate container runtime review"`
