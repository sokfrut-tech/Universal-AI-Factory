"""Phase 2 disposable-workspace patch executor for Factory Core.

Executes validated unified diffs inside a fresh, process-isolated temporary
copy of a snapshot directory without following symlinks, using allowlisted
verification profiles, sanitized environment variables, and secret-redacted
bounded evidence outputs.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any, Iterable, Mapping

from .patch_validator import (
    DEFAULT_ALLOWED_TARGETS,
    MAX_PATCH_BYTES,
    FileChange,
    PatchReport,
    PatchValidationError,
    validate_patch,
)

SANDBOX_BOUNDARY_NOTE = (
    "process-isolated disposable workspace with sanitized env; "
    "OS/container network namespace enforcement requires separate container runtime review"
)
DEFAULT_MAX_OUTPUT_CHARS = 8192

_SECRET_KEY_RE = re.compile(
    r"(TOKEN|SECRET|PASSWORD|PASSWD|KEY|COOKIE|CREDENTIAL|AUTH|SESSION|PRIVATE|BEARER|GITHUB|OPENAI|ANTHROPIC|GEMINI|AWS|AZURE|GCP|HF_)",
    re.IGNORECASE,
)
_SAFE_ENV_PASSTHROUGH_KEYS = (
    "PATH",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TZ",
    "SYSTEMROOT",
    "COMSPEC",
    "PATHEXT",
    "WINDIR",
    "NUMBER_OF_PROCESSORS",
)
_HUNK_HEADER_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(?: .*)?$")

_REDACTION_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"Bearer\s+[A-Za-z0-9._\-+/=]{8,}"), "Bearer [REDACTED]"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{10,}\b"), "[REDACTED_TOKEN]"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{12,}\b"), "[REDACTED_KEY]"),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}\b"), "[REDACTED_KEY]"),
    (
        re.compile(
            r'(?i)\b([A-Z0-9_]*(?:TOKEN|SECRET|PASSWORD|API_KEY|ACCESS_KEY|PRIVATE_KEY|COOKIE|CREDENTIAL|AUTH)[A-Z0-9_]*)\s*([:=])\s*("[^"]*"|\'[^\']*\'|[^\s]+)'
        ),
        r"\1\2[REDACTED]",
    ),
)


class IsolatedExecutionError(Exception):
    """Base error for Phase 2 isolated patch execution failures."""


class UnsafeWorkspaceError(IsolatedExecutionError):
    """Raised when snapshot or target workspace violates symlink or path safety."""


class PatchApplyError(IsolatedExecutionError):
    """Raised when applying a validated unified diff fails closed."""


@dataclass(frozen=True, slots=True)
class VerificationProfile:
    profile_id: str
    command: tuple[str, ...]
    timeout_seconds: int = 30
    allow_network: bool = False
    description: str = ""


DEFAULT_PROFILES: dict[str, VerificationProfile] = {
    "python-unittest-discover": VerificationProfile(
        profile_id="python-unittest-discover",
        command=(sys.executable, "-m", "unittest", "discover", "-s", "tests", "-p", "test_*.py"),
        timeout_seconds=30,
        allow_network=False,
        description="Run Python unittest discovery inside the disposable workspace.",
    ),
    "python-compileall": VerificationProfile(
        profile_id="python-compileall",
        command=(sys.executable, "-m", "compileall", "-q", "."),
        timeout_seconds=20,
        allow_network=False,
        description="Compile Python modules inside the disposable workspace.",
    ),
}


@dataclass(frozen=True, slots=True)
class ExecutionEvidence:
    status: str
    task_id: str
    correlation_id: str
    target_repo: str
    base_sha: str
    patch_sha256: str | None
    profile_id: str
    changed_paths: tuple[str, ...]
    exit_code: int | None
    timed_out: bool
    duration_ms: int
    stdout_excerpt: str
    stderr_excerpt: str
    rejection_reason: str | None
    sandbox_destroyed: bool
    sandbox_boundary_note: str = SANDBOX_BOUNDARY_NOTE

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["changed_paths"] = list(self.changed_paths)
        return payload


def _validate_rel_posix(path_str: str) -> PurePosixPath:
    if not path_str or "\\" in path_str or ":" in path_str:
        raise UnsafeWorkspaceError(f"invalid relative workspace path: {path_str!r}")
    pure = PurePosixPath(path_str)
    if pure.is_absolute() or ".." in pure.parts or "." in pure.parts or any(part == "" for part in pure.parts):
        raise UnsafeWorkspaceError(f"unsafe relative workspace path: {path_str!r}")
    if ".git" in pure.parts:
        raise UnsafeWorkspaceError(f"refusing path inside .git metadata: {path_str!r}")
    return pure


def inspect_tree_safety(root: Path) -> dict[str, str]:
    """Verify root contains no symlinks or case-folding path collisions.

    Returns a mapping from lowercased POSIX relative paths to their canonical
    POSIX relative paths within ``root``.
    """
    if not root.exists() or not root.is_dir():
        raise UnsafeWorkspaceError(f"snapshot directory does not exist: {root}")
    if root.is_symlink():
        raise UnsafeWorkspaceError("snapshot root cannot be a symlink")

    canonical_map: dict[str, str] = {}

    def _walk(current: Path, rel_prefix: str) -> None:
        with os.scandir(current) as entries:
            sorted_entries = sorted(entries, key=lambda e: e.name)
        for entry in sorted_entries:
            if entry.is_symlink():
                rel = f"{rel_prefix}/{entry.name}" if rel_prefix else entry.name
                raise UnsafeWorkspaceError(f"symlink prohibited inside workspace: {rel}")
            rel = f"{rel_prefix}/{entry.name}" if rel_prefix else entry.name
            lowered = rel.lower()
            existing = canonical_map.get(lowered)
            if existing is not None and existing != rel:
                raise UnsafeWorkspaceError(f"case-folding path collision detected: {existing!r} vs {rel!r}")
            canonical_map[lowered] = rel
            if entry.is_dir(follow_symlinks=False):
                _walk(Path(entry.path), rel)
            elif not entry.is_file(follow_symlinks=False):
                raise UnsafeWorkspaceError(f"non-regular filesystem entry prohibited: {rel}")

    _walk(root, "")
    return canonical_map


def _copy_verified_snapshot(src_root: Path, dst_root: Path) -> dict[str, str]:
    """Copy a verified symlink-free tree into ``dst_root`` without following symlinks."""
    canonical_map = inspect_tree_safety(src_root)
    dst_root.mkdir(parents=True, exist_ok=True)
    for rel_posix in sorted(canonical_map.values()):
        src_path = src_root.joinpath(*rel_posix.split("/"))
        dst_path = dst_root.joinpath(*rel_posix.split("/"))
        if src_path.is_symlink():
            raise UnsafeWorkspaceError(f"symlink appeared during copy: {rel_posix}")
        if src_path.is_dir():
            dst_path.mkdir(parents=True, exist_ok=True)
        else:
            dst_path.parent.mkdir(parents=True, exist_ok=True)
            dst_path.write_bytes(src_path.read_bytes())
    return canonical_map


def _parse_patch_hunks(patch: str) -> list[dict[str, Any]]:
    """Parse validated unified diff hunks per file section."""
    lines = patch.splitlines()
    idx = 0
    total = len(lines)
    parsed_files: list[dict[str, Any]] = []

    while idx < total:
        line = lines[idx]
        if not line.startswith("diff --git "):
            raise PatchApplyError("expected diff --git header")
        parts = line.split(" ")
        if len(parts) != 4 or not parts[2].startswith("a/") or not parts[3].startswith("b/"):
            raise PatchApplyError("malformed diff --git header")
        diff_a, diff_b = parts[2][2:], parts[3][2:]
        idx += 1

        old_path: str | None = None
        new_path: str | None = None
        saw_headers = False
        hunks: list[dict[str, Any]] = []

        while idx < total and not lines[idx].startswith("diff --git "):
            cur = lines[idx]
            if cur.startswith(("index ", "new file mode ", "deleted file mode ", "old mode ", "new mode ")):
                idx += 1
                continue
            if cur.startswith("--- "):
                raw_old = cur[4:]
                old_path = None if raw_old == "/dev/null" else raw_old[2:] if raw_old.startswith("a/") else raw_old
                idx += 1
                if idx >= total or not lines[idx].startswith("+++ "):
                    raise PatchApplyError("missing +++ header after ---")
                raw_new = lines[idx][4:]
                new_path = None if raw_new == "/dev/null" else raw_new[2:] if raw_new.startswith("b/") else raw_new
                saw_headers = True
                idx += 1
                continue
            if cur.startswith("@@ "):
                if not saw_headers:
                    raise PatchApplyError("hunk encountered before file headers")
                m = _HUNK_HEADER_RE.match(cur)
                if m is None:
                    raise PatchApplyError(f"malformed hunk header: {cur!r}")
                old_start = int(m.group(1))
                old_count = 1 if m.group(2) is None else int(m.group(2))
                new_start = int(m.group(3))
                new_count = 1 if m.group(4) is None else int(m.group(4))
                idx += 1

                ops: list[tuple[str, str]] = []
                seen_old = 0
                seen_new = 0
                no_eof_nl_new = False
                while idx < total and (seen_old < old_count or seen_new < new_count):
                    hline = lines[idx]
                    if hline == "\\ No newline at end of file":
                        no_eof_nl_new = True
                        idx += 1
                        continue
                    if not hline:
                        raise PatchApplyError("empty line inside hunk missing prefix")
                    prefix = hline[0]
                    content = hline[1:]
                    if prefix == " ":
                        seen_old += 1
                        seen_new += 1
                    elif prefix == "-":
                        seen_old += 1
                    elif prefix == "+":
                        seen_new += 1
                    else:
                        raise PatchApplyError(f"unexpected hunk line prefix: {prefix!r}")
                    ops.append((prefix, content))
                    idx += 1

                if idx < total and lines[idx] == "\\ No newline at end of file":
                    no_eof_nl_new = True
                    idx += 1

                if seen_old != old_count or seen_new != new_count:
                    raise PatchApplyError("hunk line counts do not match header")

                hunks.append(
                    {
                        "old_start": old_start,
                        "old_count": old_count,
                        "new_start": new_start,
                        "new_count": new_count,
                        "ops": ops,
                        "no_eof_newline": no_eof_nl_new,
                    }
                )
                continue
            raise PatchApplyError(f"unexpected line while parsing diff: {cur!r}")

        parsed_files.append(
            {
                "rel_path": new_path if new_path is not None else (old_path or diff_b or diff_a),
                "old_path": old_path,
                "new_path": new_path,
                "hunks": hunks,
            }
        )
    return parsed_files


def _assert_no_symlink_components(root: Path, rel_posix: str) -> Path:
    """Verify no directory or final component along ``rel_posix`` is a symlink."""
    pure = _validate_rel_posix(rel_posix)
    cur = root
    if cur.is_symlink():
        raise UnsafeWorkspaceError("workspace root became a symlink")
    for part in pure.parts:
        cur = cur / part
        if cur.is_symlink():
            raise UnsafeWorkspaceError(f"refusing symlink path component: {rel_posix}")
    return cur


def _write_no_follow(path: Path, data: bytes) -> None:
    """Write file bytes using O_NOFOLLOW when supported by the OS."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    fd = os.open(path, flags, 0o644)
    try:
        view = memoryview(data)
        total = 0
        while total < len(data):
            total += os.write(fd, view[total:])
    finally:
        os.close(fd)


def apply_unified_patch_no_follow(
    workspace_root: Path,
    patch: str,
    report: PatchReport,
    *,
    known_paths_ci: dict[str, str] | None = None,
) -> tuple[str, ...]:
    """Apply a validated unified diff into ``workspace_root`` without following symlinks."""
    canonical_map = dict(known_paths_ci) if known_paths_ci is not None else inspect_tree_safety(workspace_root)
    parsed_files = _parse_patch_hunks(patch)
    if len(parsed_files) != len(report.files):
        raise PatchApplyError("parsed patch file count does not match validated report")

    applied_paths: list[str] = []
    for file_entry, change in zip(parsed_files, report.files):
        rel_path = change.new_path if change.new_path is not None else change.old_path
        if rel_path is None:
            raise PatchApplyError("missing file path in patch entry")
        pure = _validate_rel_posix(rel_path)

        # Reject case-folding collisions against workspace files and parent directories
        prefix_accum: list[str] = []
        for idx_part, part in enumerate(pure.parts):
            prefix_accum.append(part)
            prefix_str = "/".join(prefix_accum)
            existing = canonical_map.get(prefix_str.lower())
            if existing is not None and existing != prefix_str:
                raise UnsafeWorkspaceError(f"case-folding collision with existing path: {existing!r} vs {prefix_str!r}")
            if idx_part < len(pure.parts) - 1 and existing is None:
                canonical_map[prefix_str.lower()] = prefix_str

        target = _assert_no_symlink_components(workspace_root, rel_path)
        change_type: str = change.change_type

        if change_type == "add":
            if target.exists():
                raise PatchApplyError(f"cannot add existing file: {rel_path}")
            orig_lines: list[str] = []
            preserve_crlf = False
        else:
            if not target.exists() or not target.is_file() or target.is_symlink():
                raise PatchApplyError(f"target file missing or invalid for {change_type}: {rel_path}")
            raw_bytes = target.read_bytes()
            raw_text = raw_bytes.decode("utf-8")
            preserve_crlf = "\r\n" in raw_text
            orig_lines = raw_text.splitlines()

        new_lines: list[str] = []
        cursor = 0
        no_eof_newline = False
        for hunk in file_entry["hunks"]:
            old_start = hunk["old_start"]
            expected_cursor = 0 if old_start == 0 else old_start - 1
            if expected_cursor < cursor or expected_cursor > len(orig_lines):
                raise PatchApplyError(f"invalid hunk offset for {rel_path}")
            new_lines.extend(orig_lines[cursor:expected_cursor])
            cursor = expected_cursor

            for op, text in hunk["ops"]:
                if op in (" ", "-"):
                    if cursor >= len(orig_lines) or orig_lines[cursor] != text:
                        raise PatchApplyError(f"hunk context/removal mismatch in {rel_path}")
                    if op == " ":
                        new_lines.append(orig_lines[cursor])
                    cursor += 1
                elif op == "+":
                    new_lines.append(text)
            no_eof_newline = bool(hunk["no_eof_newline"])

        new_lines.extend(orig_lines[cursor:])

        if change_type == "delete":
            if new_lines:
                raise PatchApplyError(f"deleted file patch left trailing lines: {rel_path}")
            target.unlink()
            canonical_map.pop(rel_path.lower(), None)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            _assert_no_symlink_components(workspace_root, rel_path)
            sep = "\r\n" if preserve_crlf else "\n"
            rendered = sep.join(new_lines)
            if new_lines and not no_eof_newline:
                rendered += sep
            _write_no_follow(target, rendered.encode("utf-8"))
            canonical_map[rel_path.lower()] = rel_path

        applied_paths.append(rel_path)

    return tuple(applied_paths)


def _sanitized_env(sandbox_home: Path, source_env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Construct a minimal, secret-stripped environment for sandbox verification."""
    raw = os.environ if source_env is None else source_env
    clean: dict[str, str] = {}
    for key in _SAFE_ENV_PASSTHROUGH_KEYS:
        for actual_key, val in raw.items():
            if actual_key.upper() == key.upper() and not _SECRET_KEY_RE.search(actual_key):
                clean[actual_key] = val
    sandbox_tmp = sandbox_home / "tmp"
    sandbox_tmp.mkdir(parents=True, exist_ok=True)
    clean["HOME"] = str(sandbox_home)
    clean["USERPROFILE"] = str(sandbox_home)
    clean["TMPDIR"] = str(sandbox_tmp)
    clean["TMP"] = str(sandbox_tmp)
    clean["TEMP"] = str(sandbox_tmp)
    clean["PYTHONDONTWRITEBYTECODE"] = "1"
    clean["PYTHONNOUSERSITE"] = "1"
    clean["PYTHONIOENCODING"] = "utf-8"
    return clean


def _redact_and_bound(
    text: str,
    *,
    max_chars: int = DEFAULT_MAX_OUTPUT_CHARS,
    extra_secrets: Iterable[str] = (),
) -> str:
    """Scrub secret patterns/values and truncate output to ``max_chars``."""
    redacted = text
    for secret_val in extra_secrets:
        if secret_val and len(secret_val) >= 8:
            redacted = redacted.replace(secret_val, "[REDACTED_SECRET]")
    for pattern, repl in _REDACTION_PATTERNS:
        redacted = pattern.sub(repl, redacted)
    if len(redacted) > max_chars:
        suffix = "\n...[TRUNCATED]"
        keep = max(0, max_chars - len(suffix))
        redacted = redacted[:keep] + suffix
    return redacted


def _collect_secret_values(source_env: Mapping[str, str] | None = None) -> list[str]:
    raw = os.environ if source_env is None else source_env
    values: list[str] = []
    for key, val in raw.items():
        if _SECRET_KEY_RE.search(key) and len(val) >= 8:
            values.append(val)
    return values


def execute_patch_in_disposable_workspace(
    *,
    task_id: str,
    correlation_id: str,
    target_repo: str,
    base_sha: str,
    patch: str,
    base_snapshot_dir: Path,
    profile_id: str = "python-unittest-discover",
    profiles: Mapping[str, VerificationProfile] = DEFAULT_PROFILES,
    allowed_targets: Iterable[str] = DEFAULT_ALLOWED_TARGETS,
    max_patch_bytes: int = MAX_PATCH_BYTES,
    run_tests: bool = True,
    max_output_chars: int = DEFAULT_MAX_OUTPUT_CHARS,
) -> ExecutionEvidence:
    """Validate, apply, and verify a candidate patch in a disposable workspace."""
    started = time.monotonic()
    profile = profiles.get(profile_id)
    if profile is None:
        return ExecutionEvidence(
            status="rejected",
            task_id=task_id,
            correlation_id=correlation_id,
            target_repo=target_repo,
            base_sha=base_sha,
            patch_sha256=None,
            profile_id=profile_id,
            changed_paths=(),
            exit_code=None,
            timed_out=False,
            duration_ms=int((time.monotonic() - started) * 1000),
            stdout_excerpt="",
            stderr_excerpt="",
            rejection_reason=f"unknown verification profile: {profile_id!r}",
            sandbox_destroyed=True,
        )
    if profile.allow_network or profile.timeout_seconds <= 0 or not profile.command:
        return ExecutionEvidence(
            status="rejected",
            task_id=task_id,
            correlation_id=correlation_id,
            target_repo=target_repo,
            base_sha=base_sha,
            patch_sha256=None,
            profile_id=profile_id,
            changed_paths=(),
            exit_code=None,
            timed_out=False,
            duration_ms=int((time.monotonic() - started) * 1000),
            stdout_excerpt="",
            stderr_excerpt="",
            rejection_reason="profile violates Phase 2 offline/timeout constraints",
            sandbox_destroyed=True,
        )

    patch_sha: str | None = None
    changed_paths: tuple[str, ...] = ()
    try:
        report = validate_patch(
            task_id=task_id,
            correlation_id=correlation_id,
            target_repo=target_repo,
            base_sha=base_sha,
            patch=patch,
            allowed_targets=allowed_targets,
            max_patch_bytes=max_patch_bytes,
        )
        patch_sha = report.patch_sha256
        changed_paths = report.changed_paths
    except PatchValidationError as exc:
        return ExecutionEvidence(
            status="rejected",
            task_id=task_id,
            correlation_id=correlation_id,
            target_repo=target_repo,
            base_sha=base_sha,
            patch_sha256=None,
            profile_id=profile_id,
            changed_paths=(),
            exit_code=None,
            timed_out=False,
            duration_ms=int((time.monotonic() - started) * 1000),
            stdout_excerpt="",
            stderr_excerpt="",
            rejection_reason=str(exc),
            sandbox_destroyed=True,
        )

    temp_parent = Path(tempfile.mkdtemp(prefix="uaf_phase2_sandbox_"))
    workspace_dir = temp_parent / "workspace"
    sandbox_home = temp_parent / "home"
    sandbox_home.mkdir(parents=True, exist_ok=True)
    secret_values = _collect_secret_values()

    try:
        canonical_map = _copy_verified_snapshot(Path(base_snapshot_dir), workspace_dir)
        apply_unified_patch_no_follow(
            workspace_dir,
            patch,
            report,
            known_paths_ci=canonical_map,
        )

        if not run_tests:
            return ExecutionEvidence(
                status="applied_in_sandbox",
                task_id=task_id,
                correlation_id=correlation_id,
                target_repo=target_repo,
                base_sha=base_sha,
                patch_sha256=patch_sha,
                profile_id=profile_id,
                changed_paths=changed_paths,
                exit_code=0,
                timed_out=False,
                duration_ms=int((time.monotonic() - started) * 1000),
                stdout_excerpt="",
                stderr_excerpt="",
                rejection_reason=None,
                sandbox_destroyed=True,
            )

        child_env = _sanitized_env(sandbox_home)
        timed_out = False
        try:
            proc = subprocess.run(
                list(profile.command),
                cwd=str(workspace_dir),
                env=child_env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                shell=False,
                timeout=profile.timeout_seconds,
                check=False,
            )
            exit_code = proc.returncode
            raw_stdout = proc.stdout or ""
            raw_stderr = proc.stderr or ""
        except subprocess.TimeoutExpired as exc:
            timed_out = True
            exit_code = None
            raw_stdout = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            raw_stderr = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")

        stdout_excerpt = _redact_and_bound(raw_stdout, max_chars=max_output_chars, extra_secrets=secret_values)
        stderr_excerpt = _redact_and_bound(raw_stderr, max_chars=max_output_chars, extra_secrets=secret_values)
        status = "tests_passed_in_sandbox" if (not timed_out and exit_code == 0) else "tests_failed_in_sandbox"
        return ExecutionEvidence(
            status=status,
            task_id=task_id,
            correlation_id=correlation_id,
            target_repo=target_repo,
            base_sha=base_sha,
            patch_sha256=patch_sha,
            profile_id=profile_id,
            changed_paths=changed_paths,
            exit_code=exit_code,
            timed_out=timed_out,
            duration_ms=int((time.monotonic() - started) * 1000),
            stdout_excerpt=stdout_excerpt,
            stderr_excerpt=stderr_excerpt,
            rejection_reason="verification command timed out" if timed_out else None,
            sandbox_destroyed=True,
        )
    except IsolatedExecutionError as exc:
        return ExecutionEvidence(
            status="rejected",
            task_id=task_id,
            correlation_id=correlation_id,
            target_repo=target_repo,
            base_sha=base_sha,
            patch_sha256=patch_sha,
            profile_id=profile_id,
            changed_paths=changed_paths,
            exit_code=None,
            timed_out=False,
            duration_ms=int((time.monotonic() - started) * 1000),
            stdout_excerpt="",
            stderr_excerpt="",
            rejection_reason=str(exc),
            sandbox_destroyed=True,
        )
    finally:
        shutil.rmtree(temp_parent, ignore_errors=False)
