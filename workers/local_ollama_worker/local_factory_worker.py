#!/usr/bin/env python3
"""Local zero-cost Factory Worker backed strictly by loopback Ollama (127.0.0.1 / localhost).

Scans coordination/<channel>/inbox/*.md for uncompleted tasks (no matching REPORT_*.md in outbox/),
validates strict offline loopback boundary (blocks any non-loopback URL or paid cloud API),
redacts secret patterns before logging/writing, and writes structured draft reports into
coordination/<channel>/outbox/ (never writing empty ACKs).
"""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Callable


DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
DEFAULT_MODEL = "qwen3.5:4b"
SUPPORTED_CHANNELS = ("qwen", "gemini", "claude", "chatgpt")

SECRET_PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{16,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z\-_]{20,}\b"),
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9\-._~+/=]{16,}"),
    re.compile(r"(?i)(password|passwd|api[_-]?key|secret|token)\s*[:=]\s*['\"]?([A-Za-z0-9\-._~+/!@#$%^&*=]{8,})"),
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
)


def validate_loopback_ollama_url(raw_url: str) -> str:
    """Enforce zero-cost local-only rule: refuse any non-loopback or non-HTTP(S) endpoint."""
    parsed = urllib.parse.urlparse((raw_url or "").strip())
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"Unsupported scheme for local Ollama worker: {parsed.scheme!r}")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("Ollama URL must include a loopback hostname")
    if host != "localhost":
        try:
            ip = ipaddress.ip_address(host)
        except ValueError as exc:
            raise ValueError(
                f"External host blocked ({host!r}): local factory worker allows only localhost/127.0.0.1/::1"
            ) from exc
        if not ip.is_loopback:
            raise ValueError(
                f"Non-loopback IP blocked ({host!r}): local factory worker cannot reach remote networks"
            )
    return raw_url.rstrip("/")


def redact_secrets(text: str) -> str:
    """Mask accidental credentials before persisting worker reports or printing diagnostics."""
    cleaned = text or ""
    for pat in SECRET_PATTERNS:
        if pat.groups >= 2:
            cleaned = pat.sub(lambda m: f"{m.group(1)}=[REDACTED]", cleaned)
        elif pat.groups == 1:
            cleaned = pat.sub(r"\1[REDACTED]", cleaned)
        else:
            cleaned = pat.sub("[REDACTED_SECRET]", cleaned)
    return cleaned


def strip_think_blocks(text: str) -> str:
    """Strip inline <think>...</think> reasoning blocks emitted by thinking models."""
    return re.sub(r"(?is)<think>.*?</think>", "", text or "").strip()


def is_substantive_task_file(path: Path) -> bool:
    name = path.name
    if not path.is_file() or path.suffix.lower() != ".md":
        return False
    if name.startswith(".") or name.upper() == "README.MD":
        return False
    return True


def expected_report_path(repo_root: Path, channel: str, inbox_file: Path) -> Path:
    stem = inbox_file.stem
    report_name = f"REPORT_{stem.upper()}.md"
    return repo_root / "coordination" / channel / "outbox" / report_name




def acquire_worker_lock(repo_root: Path) -> Path:
    """Prevent concurrent worker processes from racing on one task/ledger."""
    lock_path = repo_root / "coordination" / "local_worker" / "worker.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({
        "pid": os.getpid(),
        "started_at": datetime.now(timezone.utc).isoformat(),
    }).encode("utf-8")
    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as exc:
        raise RuntimeError(
            "Local worker lock already exists. Confirm no worker is running before manually removing "
            "coordination/local_worker/worker.lock; stale locks are never auto-deleted."
        ) from exc
    try:
        os.write(fd, payload)
    finally:
        os.close(fd)
    return lock_path


def release_worker_lock(lock_path: Path) -> None:
    try:
        lock_path.unlink(missing_ok=True)
    except OSError as exc:
        raise RuntimeError(f"Unable to release local worker lock: {exc}") from exc


def task_fingerprint(channel: str, inbox_file: Path, raw_task: str, model: str, prompt: str, repo_root: Path) -> str:
    """Stable identity for the exact task/model/prompt input without storing task contents."""
    task_hash = hashlib.sha256(raw_task.encode("utf-8")).hexdigest()
    prompt_hash = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    identity = {
        "channel": channel,
        "task_path": inbox_file.relative_to(repo_root).as_posix(),
        "task_sha256": task_hash,
        "model": model,
        "prompt_sha256": prompt_hash,
    }
    encoded = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def ledger_path(repo_root: Path, fingerprint: str) -> Path:
    return repo_root / "coordination" / "local_worker" / "ledger" / f"{fingerprint}.json"



def safe_report_path(repo_root: Path, report_rel: object) -> Path:
    """Resolve only expected worker report paths contained inside this repository."""
    if not isinstance(report_rel, str) or not report_rel or "\x00" in report_rel:
        raise ValueError("ledger report_path must be a non-empty relative path")
    if "\\" in report_rel:
        raise ValueError("ledger report_path must use POSIX separators")
    raw_parts = report_rel.split("/")
    if any(part in {"", ".", ".."} for part in raw_parts):
        raise ValueError("ledger report_path contains an unsafe path component")

    relative = PurePosixPath(report_rel)
    if relative.is_absolute():
        raise ValueError("ledger report_path must be relative")
    parts = relative.parts
    if (
        len(parts) != 4
        or parts[0] != "coordination"
        or parts[1] not in SUPPORTED_CHANNELS
        or parts[2] != "outbox"
        or not parts[3].startswith("REPORT_")
        or not parts[3].endswith(".md")
    ):
        raise ValueError("ledger report_path is not an expected channel outbox report")

    root = repo_root.resolve()
    target = (root / Path(*parts)).resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise ValueError("ledger report_path resolves outside the repository") from exc
    return target


def write_ledger(path: Path, record: dict[str, Any]) -> None:
    """Persist each state transition atomically on the same filesystem."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(f".{path.name}.{record['run_id']}.tmp")
    temp_path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temp_path, path)


def load_ledger(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Local worker ledger is unreadable ({path.name}); refusing to retry: {exc}") from exc
    if not isinstance(record, dict) or not record.get("run_id") or not record.get("status"):
        raise RuntimeError(f"Local worker ledger is malformed ({path.name}); refusing to retry.")
    return record


def reconcile_worker_ledger(repo_root: Path) -> list[dict[str, str]]:
    """Recover interrupted RUNNING attempts without silently repeating model work."""
    directory = repo_root / "coordination" / "local_worker" / "ledger"
    if not directory.is_dir():
        return []
    reconciled: list[dict[str, str]] = []
    for path in sorted(directory.glob("*.json")):
        record = load_ledger(path)
        if record is None or record.get("status") not in {"RUNNING", "OUTCOME_UNKNOWN"}:
            continue
        report_rel = record.get("report_path")
        report = None
        report_path_error = None
        try:
            report = safe_report_path(repo_root, report_rel)
        except ValueError as exc:
            report_path_error = str(exc)
        if report is not None and report.is_file():
            try:
                content = report.read_text(encoding="utf-8")
            except OSError:
                content = ""
            if f"Run ID: {record['run_id']}" in content:
                record["status"] = "COMPLETED"
                record["reconciled_at"] = datetime.now(timezone.utc).isoformat()
                record["reconciliation"] = "report artifact exists and carries matching run_id"
                write_ledger(path, record)
                reconciled.append({"run_id": record["run_id"], "status": "COMPLETED"})
                continue
        if record.get("status") == "RUNNING":
            record["status"] = "OUTCOME_UNKNOWN"
            record["reconciled_at"] = datetime.now(timezone.utc).isoformat()
            record["reconciliation"] = (
                f"unsafe report_path in ledger; report was not read ({report_path_error})"
                if report_path_error
                else "previous process ended without a terminal record; model outcome is unknown"
            )
            write_ledger(path, record)
            reconciled.append({"run_id": record["run_id"], "status": "OUTCOME_UNKNOWN"})
    return reconciled


def write_report_atomic(target: Path, content: str, run_id: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(f".{target.name}.{run_id}.tmp")
    temp.write_text(content, encoding="utf-8")
    os.replace(temp, target)


def has_existing_report(repo_root: Path, channel: str, inbox_file: Path) -> bool:
    outbox = repo_root / "coordination" / channel / "outbox"
    if not outbox.is_dir():
        return False
    if expected_report_path(repo_root, channel, inbox_file).is_file():
        return True
    stem_norm = re.sub(r"[^a-z0-9]+", "", inbox_file.stem.lower())
    # Ignore empty ACK_/ACCEPTED_ placeholders: only real REPORT_* closes an inbox task.
    for existing in outbox.glob("REPORT_*.md"):
        norm = re.sub(r"[^a-z0-9]+", "", existing.stem.lower())
        if stem_norm and stem_norm in norm and existing.stat().st_size > 200:
            return True
    return False


def discover_pending_tasks(repo_root: Path, channels: list[str] | tuple[str, ...] | None = None) -> list[tuple[str, Path]]:
    targets = tuple(channels) if channels else SUPPORTED_CHANNELS
    pending: list[tuple[str, Path]] = []
    for channel in targets:
        if channel not in SUPPORTED_CHANNELS:
            raise ValueError(f"Unsupported channel {channel!r}; expected one of {SUPPORTED_CHANNELS}")
        inbox_dir = repo_root / "coordination" / channel / "inbox"
        if not inbox_dir.is_dir():
            continue
        for item in sorted(inbox_dir.iterdir()):
            if is_substantive_task_file(item) and not has_existing_report(repo_root, channel, item):
                pending.append((channel, item))
    return pending


def ollama_http_json(url: str, payload: dict[str, Any] | None = None, timeout_s: float = 120.0) -> dict[str, Any]:
    validated_base = validate_loopback_ollama_url(url) if payload is None else url
    full_url = validated_base
    if payload is not None:
        base_root = f"{urllib.parse.urlparse(url).scheme}://{urllib.parse.urlparse(url).netloc}"
        validate_loopback_ollama_url(base_root)
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(full_url, data=data, headers={"Content-Type": "application/json"}, method="POST")
    else:
        req = urllib.request.Request(full_url, method="GET")
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        return json.loads(resp.read().decode("utf-8"))


def check_ollama_health(base_url: str, model: str, transport: Callable[..., dict[str, Any]] = ollama_http_json) -> dict[str, Any]:
    root = validate_loopback_ollama_url(base_url)
    tags = transport(f"{root}/api/tags", None, timeout_s=10.0)
    models = [m.get("name", "") for m in tags.get("models", []) if isinstance(m, dict)]
    return {
        "ok": True,
        "url": root,
        "requested_model": model,
        "model_available": model in models or any(m.startswith(model.split(":")[0]) for m in models),
        "installed_models": models,
    }


def build_task_prompt(channel: str, inbox_path: Path, raw_text: str, repo_root: Path) -> str:
    clipped = raw_text[:6000]
    if len(raw_text) > 6000:
        clipped += "\n\n[... содержимое обрезано до 6000 символов для локального контекста ...]"
    rel = inbox_path.relative_to(repo_root).as_posix()
    return (
        "Ты локальный zero-cost ревьюер Universal AI Factory. "
        "Пиши строго технически на русском языке, не придумывай непроверенные тесты/устройства, "
        "не выводи пустых ACK и не используй платные облачные API. "
        "Пиши компактно (до ~700–1000 слов), не выдумывай URL, пути репозитория, названия файлов моделей "
        "или замеры производительности — опирайся только на факты из задания и явно помечай открытые вопросы для ручной проверки. "
        "Не копируй статус `QUEUED` или `PENDING` из исходного задания как статус самого отчёта — "
        "указывай статус `LOCAL_OLLAMA_DRAFT`. Напиши полный законченный отчёт со всеми разделами, не обрывая списки.\n\n"
        f"Канал: {channel}\nЗадача: `{rel}`\n\n"
        "Подготовь структурированный черновой отчёт строго по следующим разделам:\n"
        "1. Резюме и соблюдение zero-cost.\n"
        "2. Проверенные факты из задания.\n"
        "3. Исключённые платные и облачные варианты.\n"
        "4. Ограничения и риски (включая отсутствие замеров на физическом OPPO).\n"
        "5. Следующие шаги без мержа PR и запуска платных сервисов.\n\n"
        f"{clipped}"
    )



def _generate_with_think_fallback(
    root: str,
    model: str,
    prompt: str,
    transport: Callable[..., dict[str, Any]],
    request_timeout_s: float = 240.0,
    deadline_monotonic: float | None = None,
) -> dict[str, Any]:
    """Generate with a bounded socket wait; recompute remaining budget before fallback."""
    def remaining_timeout() -> float:
        remaining = request_timeout_s
        if deadline_monotonic is not None:
            remaining = min(remaining, deadline_monotonic - time.monotonic())
        if remaining <= 0:
            raise TimeoutError("Local model generation deadline exhausted")
        return remaining

    payload: dict[str, Any] = {
        "model": model,
        "prompt": prompt,
        "stream": False,
        "think": False,
        "options": {"temperature": 0.2, "num_ctx": 8192, "num_predict": 4096},
    }
    try:
        return transport(f"{root}/api/generate", payload, timeout_s=remaining_timeout())
    except urllib.error.HTTPError as exc:
        if exc.code != 400:
            raise
        fallback_payload = dict(payload)
        fallback_payload.pop("think", None)
        return transport(f"{root}/api/generate", fallback_payload, timeout_s=remaining_timeout())



def run_once(
    repo_root: Path,
    base_url: str = DEFAULT_OLLAMA_URL,
    model: str = DEFAULT_MODEL,
    channels: list[str] | None = None,
    dry_run: bool = False,
    max_tasks: int = 1,
    transport: Callable[..., dict[str, Any]] = ollama_http_json,
    request_timeout_s: float = 240.0,
    max_generation_wait_s: float = 300.0,
    retry_unknown: bool = False,
) -> dict[str, Any]:
    root = validate_loopback_ollama_url(base_url)
    if request_timeout_s <= 0 or max_generation_wait_s <= 0:
        raise ValueError("request_timeout_s and max_generation_wait_s must be positive")
    if dry_run:
        pending = discover_pending_tasks(repo_root, channels)
        previews = []
        for channel, inbox_file in pending:
            raw_task = redact_secrets(inbox_file.read_text(encoding="utf-8", errors="replace"))
            prompt = build_task_prompt(channel, inbox_file, raw_task, repo_root)
            fingerprint = task_fingerprint(channel, inbox_file, raw_task, model, prompt, repo_root)
            prior = load_ledger(ledger_path(repo_root, fingerprint))
            previews.append({
                "channel": channel,
                "inbox": inbox_file.relative_to(repo_root).as_posix(),
                "target_report": expected_report_path(repo_root, channel, inbox_file).relative_to(repo_root).as_posix(),
                "task_fingerprint": fingerprint,
                "ledger_status": prior.get("status") if prior else "NEW",
            })
        return {
            "mode": "dry_run",
            "ollama_url": root,
            "model": model,
            "pending_total": len(pending),
            "reconciled": [],
            "pending": previews,
        }

    lock_path = acquire_worker_lock(repo_root)
    try:
        reconciled = reconcile_worker_ledger(repo_root)
        pending = discover_pending_tasks(repo_root, channels)
        selected = pending[: max(1, max_tasks)]
        health = check_ollama_health(root, model, transport=transport)
        if not health["model_available"]:
            raise RuntimeError(
                f"Requested local model {model!r} not found in Ollama ({health['installed_models']})"
            )

        results: list[dict[str, Any]] = []
        skipped: list[dict[str, str]] = []
        for channel, inbox_file in selected:
            raw_task = redact_secrets(inbox_file.read_text(encoding="utf-8", errors="replace"))
            prompt = build_task_prompt(channel, inbox_file, raw_task, repo_root)
            fingerprint = task_fingerprint(channel, inbox_file, raw_task, model, prompt, repo_root)
            path = ledger_path(repo_root, fingerprint)
            previous = load_ledger(path)

            if previous:
                prior_status = previous.get("status")
                prior_report = previous.get("report_path")
                try:
                    prior_report_path = safe_report_path(repo_root, prior_report)
                    report_exists = prior_report_path.is_file()
                except ValueError:
                    report_exists = False
                if prior_status in {"COMPLETED", "INCOMPLETE"} and report_exists:
                    skipped.append({"inbox": inbox_file.name, "status": prior_status, "reason": "terminal ledger record"})
                    continue
                if prior_status == "RUNNING":
                    previous["status"] = "OUTCOME_UNKNOWN"
                    previous["reconciled_at"] = datetime.now(timezone.utc).isoformat()
                    previous["reconciliation"] = "found RUNNING attempt; no automatic replay"
                    write_ledger(path, previous)
                    prior_status = "OUTCOME_UNKNOWN"
                if prior_status in {"COMPLETED", "INCOMPLETE"} and not report_exists:
                    previous["status"] = "OUTCOME_UNKNOWN"
                    previous["reconciliation"] = "completed ledger record has no report artifact"
                    write_ledger(path, previous)
                    prior_status = "OUTCOME_UNKNOWN"
                if prior_status == "OUTCOME_UNKNOWN" and not retry_unknown:
                    skipped.append({"inbox": inbox_file.name, "status": "OUTCOME_UNKNOWN",
                                    "reason": "explicit --retry-unknown required to avoid duplicate model work"})
                    continue

            run_id = uuid.uuid4().hex
            attempt_number = int(previous.get("attempt_number", 0)) + 1 if previous else 1
            attempt_id = f"{run_id[:12]}-{attempt_number}"
            target = expected_report_path(repo_root, channel, inbox_file)
            started_at = datetime.now(timezone.utc).isoformat()
            ledger = {
                "ledger_version": "1.0.0",
                "task_fingerprint": fingerprint,
                "run_id": run_id,
                "attempt_id": attempt_id,
                "attempt_number": attempt_number,
                "previous_attempt_id": previous.get("attempt_id") if previous else None,
                "channel": channel,
                "source_task": inbox_file.relative_to(repo_root).as_posix(),
                "model": model,
                "status": "RUNNING",
                "started_at": started_at,
                "request_timeout_s": request_timeout_s,
                "max_generation_wait_s": max_generation_wait_s,
                "report_path": target.relative_to(repo_root).as_posix(),
            }
            write_ledger(path, ledger)
            started = time.monotonic()
            deadline = started + max_generation_wait_s
            try:
                response = _generate_with_think_fallback(
                    root, model, prompt, transport,
                    request_timeout_s=request_timeout_s,
                    deadline_monotonic=deadline,
                )
            except Exception as exc:
                elapsed_s = round(time.monotonic() - started, 2)
                ledger.update({
                    "status": "OUTCOME_UNKNOWN",
                    "finished_at": datetime.now(timezone.utc).isoformat(),
                    "elapsed_s": elapsed_s,
                    "error_type": type(exc).__name__,
                    "error": redact_secrets(str(exc))[:500],
                    "reconciliation": "request failed after dispatch boundary; model-side completion cannot be inferred",
                })
                write_ledger(path, ledger)
                results.append({
                    "channel": channel, "inbox": inbox_file.relative_to(repo_root).as_posix(),
                    "status": "OUTCOME_UNKNOWN", "run_id": run_id, "attempt_id": attempt_id,
                    "elapsed_s": elapsed_s, "error_type": type(exc).__name__,
                })
                continue

            elapsed_s = round(time.monotonic() - started, 2)
            done_reason = str(response.get("done_reason") or "").strip()
            answer = redact_secrets(strip_think_blocks(response.get("response") or ""))
            if len(answer) < 80:
                ledger.update({
                    "status": "FAILED",
                    "finished_at": datetime.now(timezone.utc).isoformat(),
                    "elapsed_s": elapsed_s,
                    "done_reason": done_reason,
                    "error": f"response too short ({len(answer)} chars); no report written",
                })
                write_ledger(path, ledger)
                results.append({
                    "channel": channel, "inbox": inbox_file.relative_to(repo_root).as_posix(),
                    "status": "FAILED", "run_id": run_id, "attempt_id": attempt_id,
                    "elapsed_s": elapsed_s, "done_reason": done_reason,
                })
                continue
            if done_reason == "length":
                answer += "\n\n> [!WARNING]\n> Generation reached num_predict limit (done_reason=length). Report completeness requires review.\n"

            stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            header = (
                f"# Local Ollama Draft Report — {inbox_file.name}\n\n"
                f"- **Generated at:** {stamp}\n"
                f"- **Worker:** local_factory_worker.py (strict loopback 127.0.0.1, zero-cost)\n"
                f"- **Model:** {model} ({elapsed_s}s, done_reason={done_reason or 'unknown'})\n"
                f"- **Run ID:** {run_id}\n"
                f"- **Attempt ID:** {attempt_id}\n"
                f"- **Task fingerprint:** {fingerprint}\n"
                f"- **Source task:** {inbox_file.relative_to(repo_root).as_posix()}\n"
                f"- **Notice:** Draft generated offline from inbox specification; verify source code and run tests before merge.\n\n"
                "---\n\n"
            )
            report_content = header + answer + "\n"
            try:
                write_report_atomic(target, report_content, run_id)
            except OSError as exc:
                ledger.update({
                    "status": "OUTCOME_UNKNOWN",
                    "finished_at": datetime.now(timezone.utc).isoformat(),
                    "elapsed_s": elapsed_s,
                    "error_type": type(exc).__name__,
                    "error": "model returned a response but report persistence failed: " + redact_secrets(str(exc))[:400],
                })
                write_ledger(path, ledger)
                results.append({
                    "channel": channel, "inbox": inbox_file.relative_to(repo_root).as_posix(),
                    "status": "OUTCOME_UNKNOWN", "run_id": run_id, "attempt_id": attempt_id,
                    "elapsed_s": elapsed_s, "error_type": type(exc).__name__,
                })
                continue

            report_bytes = target.read_bytes()
            final_status = "INCOMPLETE" if done_reason == "length" else "COMPLETED"
            ledger.update({
                "status": final_status,
                "finished_at": datetime.now(timezone.utc).isoformat(),
                "elapsed_s": elapsed_s,
                "done_reason": done_reason,
                "report_sha256": hashlib.sha256(report_bytes).hexdigest(),
                "report_bytes": len(report_bytes),
            })
            write_ledger(path, ledger)
            results.append({
                "channel": channel,
                "inbox": inbox_file.relative_to(repo_root).as_posix(),
                "report": target.relative_to(repo_root).as_posix(),
                "bytes": len(report_bytes),
                "elapsed_s": elapsed_s,
                "done_reason": done_reason,
                "status": final_status,
                "run_id": run_id,
                "attempt_id": attempt_id,
            })

        return {
            "mode": "executed",
            "ollama_url": root,
            "model": model,
            "pending_before": len(pending),
            "reconciled": reconciled,
            "processed": results,
            "skipped": skipped,
        }

    finally:
        release_worker_lock(lock_path)

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Zero-cost loopback Ollama worker for Universal AI Factory.")
    parser.add_argument("--repo", default=str(Path(__file__).resolve().parents[2]), help="Path to Universal-AI-Factory repo")
    parser.add_argument("--ollama-url", default=os.environ.get("OLLAMA_HOST", DEFAULT_OLLAMA_URL))
    parser.add_argument("--model", default=os.environ.get("FACTORY_LOCAL_MODEL", DEFAULT_MODEL))
    parser.add_argument("--channel", action="append", choices=SUPPORTED_CHANNELS, help="Restrict scan to specific channel(s)")
    parser.add_argument("--max-tasks", type=int, default=1)
    parser.add_argument("--request-timeout-s", type=float, default=240.0)
    parser.add_argument("--max-generation-wait-s", type=float, default=300.0)
    parser.add_argument("--retry-unknown", action="store_true", help="Explicitly retry a task with OUTCOME_UNKNOWN outcome")
    parser.add_argument("--health", action="store_true", help="Check local loopback Ollama health and installed models")
    parser.add_argument("--dry-run", action="store_true", help="List pending inbox tasks without invoking model or writing files")
    parser.add_argument("--once", action="store_true", help="Process up to --max-tasks pending inbox tasks and exit")
    args = parser.parse_args(argv)

    repo_root = Path(args.repo).resolve()
    try:
        if args.health:
            out = check_ollama_health(args.ollama_url, args.model)
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0 if out["model_available"] else 2
        if args.dry_run or args.once:
            out = run_once(
                repo_root=repo_root,
                base_url=args.ollama_url,
                model=args.model,
                channels=args.channel,
                dry_run=args.dry_run,
                max_tasks=args.max_tasks,
                request_timeout_s=args.request_timeout_s,
                max_generation_wait_s=args.max_generation_wait_s,
                retry_unknown=args.retry_unknown,
            )
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0
        parser.print_help()
        return 1
    except (ValueError, RuntimeError, urllib.error.URLError) as exc:
        print(json.dumps({"ok": False, "error": redact_secrets(str(exc))}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
