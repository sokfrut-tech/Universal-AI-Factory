"""Bounded extraction of marker payloads from GitHub Actions plain-text job logs."""
from __future__ import annotations

import base64
import binascii
import gzip
import hashlib
import io
import re

MAX_JOB_LOG_BYTES = 16 * 1024 * 1024
MAX_MARKER_CHUNKS = 512
MAX_MARKER_CHUNK_CHARS = 5000


class JobLogTransportError(ValueError):
    """Raised for invalid, oversized or ambiguous GitHub job-log payloads."""


def read_job_log_text(raw_logs: bytes) -> str:
    """Decode the plain UTF-8 text returned by GET /actions/jobs/{job_id}/logs."""
    if not isinstance(raw_logs, bytes) or not raw_logs or len(raw_logs) > MAX_JOB_LOG_BYTES:
        raise JobLogTransportError("job logs are missing or exceed the byte limit")
    try:
        # GitHub's job-log endpoint returns a plain-text file, not a ZIP archive.
        return raw_logs.decode("utf-8")
    except UnicodeDecodeError:
        raise JobLogTransportError("job logs are not valid UTF-8 text") from None


def extract_chunked_payload(
    log_texts: list[str] | tuple[str, ...] | str,
    *,
    marker: str,
    key: str,
    max_raw_bytes: int,
    allow_other_keys: bool = False,
) -> tuple[bytes, str]:
    """Rebuild exactly one payload from complete SHA-256-bound marker chunks."""
    if not isinstance(marker, str) or not re.fullmatch(r"[A-Z0-9_]{3,48}", marker):
        raise JobLogTransportError("marker name is invalid")
    if not isinstance(key, str) or not key or "|" in key or "\n" in key:
        raise JobLogTransportError("marker key is invalid")
    if isinstance(log_texts, str):
        sources = (log_texts,)
    elif isinstance(log_texts, (list, tuple)) and all(isinstance(item, str) for item in log_texts):
        sources = log_texts
    else:
        raise JobLogTransportError("job log text collection is invalid")

    chunks: dict[int, str] = {}
    metadata: tuple[str, int, int] | None = None
    seen_markers = 0
    for text in sources:
        for line in text.splitlines():
            marker_offset = line.find(marker)
            if marker_offset < 0:
                continue
            suffix = line[marker_offset:].strip()
            # Emitters write a separate diagnostic line with this exact suffix.
            # Ignore only that known form; every other marker mention must be a
            # well-formed transport record or fail closed.
            if suffix.startswith(marker + "_SUMMARY:"):
                continue
            if not suffix.startswith(marker + "|"):
                raise JobLogTransportError("job logs contain a malformed payload marker")
            seen_markers += 1
            if seen_markers > MAX_MARKER_CHUNKS:
                raise JobLogTransportError("job logs contain too many payload marker chunks")
            fields = suffix.split("|")
            if len(fields) != 6 or fields[0] != marker:
                raise JobLogTransportError("job logs contain a malformed payload marker")
            actual_key, digest, raw_size_text, chunk_position, chunk = fields[1:]
            if actual_key != key:
                if allow_other_keys:
                    continue
                raise JobLogTransportError("job logs contain an unexpected payload marker key")
            if not re.fullmatch(r"[a-f0-9]{64}", digest):
                raise JobLogTransportError("payload marker SHA-256 is invalid")
            if not re.fullmatch(r"[1-9][0-9]{0,8}", raw_size_text):
                raise JobLogTransportError("payload marker size is invalid")
            raw_size = int(raw_size_text)
            if raw_size > max_raw_bytes:
                raise JobLogTransportError("payload marker exceeds the raw size limit")
            position = re.fullmatch(r"([1-9][0-9]{0,2})/([1-9][0-9]{0,2})", chunk_position)
            if position is None:
                raise JobLogTransportError("payload marker chunk position is invalid")
            index, total = int(position.group(1)), int(position.group(2))
            if total > MAX_MARKER_CHUNKS or index > total:
                raise JobLogTransportError("payload marker chunk count exceeds limit")
            if not chunk or len(chunk) > MAX_MARKER_CHUNK_CHARS or not re.fullmatch(r"[A-Za-z0-9+/=]+", chunk):
                raise JobLogTransportError("payload marker chunk data is invalid")
            current = (digest, raw_size, total)
            if metadata is None:
                metadata = current
            elif metadata != current:
                raise JobLogTransportError("payload marker chunks disagree on SHA, size or total")
            if index in chunks:
                raise JobLogTransportError("job logs contain a duplicate payload marker chunk")
            chunks[index] = chunk

    if metadata is None:
        raise JobLogTransportError("job logs do not contain the required payload marker")
    digest, raw_size, total = metadata
    if len(chunks) != total or set(chunks) != set(range(1, total + 1)):
        raise JobLogTransportError("payload marker chunks are incomplete")
    encoded = "".join(chunks[index] for index in range(1, total + 1))
    try:
        compressed = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        raise JobLogTransportError("payload marker Base64 is invalid") from None
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(compressed), mode="rb") as stream:
            raw = stream.read(max_raw_bytes + 1)
    except (OSError, EOFError):
        raise JobLogTransportError("payload marker gzip stream is invalid") from None
    if len(raw) != raw_size or len(raw) > max_raw_bytes:
        raise JobLogTransportError("reconstructed payload size differs from marker")
    actual_sha = hashlib.sha256(raw).hexdigest()
    if actual_sha != digest:
        raise JobLogTransportError("reconstructed payload SHA-256 differs from marker")
    return raw, actual_sha


def extract_payload_from_job_logs(
    raw_logs: bytes,
    *,
    marker: str,
    key: str,
    max_raw_bytes: int,
) -> tuple[bytes, str, str]:
    """Extract one payload and return its SHA plus the full raw job-log SHA."""
    text = read_job_log_text(raw_logs)
    payload, payload_sha = extract_chunked_payload(
        text,
        marker=marker,
        key=key,
        max_raw_bytes=max_raw_bytes,
    )
    return payload, payload_sha, hashlib.sha256(raw_logs).hexdigest()
