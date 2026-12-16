"""Bounded extraction of marker payloads from GitHub Actions job-log ZIPs."""
from __future__ import annotations

import base64
import binascii
import hashlib
import io
import re
import zipfile
from pathlib import PurePosixPath

MAX_JOB_LOG_ZIP_BYTES = 16 * 1024 * 1024
MAX_JOB_LOG_ENTRIES = 128
MAX_JOB_LOG_MEMBER_BYTES = 8 * 1024 * 1024
MAX_JOB_LOG_TOTAL_BYTES = 32 * 1024 * 1024
MAX_MARKER_CHUNKS = 512
MAX_MARKER_CHUNK_CHARS = 5000


class JobLogTransportError(ValueError):
    """Raised for invalid, oversized or ambiguous GitHub job-log payloads."""


def read_job_log_archive(raw_zip: bytes) -> list[str]:
    """Read flat regular text members from a GitHub job log ZIP in memory."""
    if not isinstance(raw_zip, bytes) or not raw_zip or len(raw_zip) > MAX_JOB_LOG_ZIP_BYTES:
        raise JobLogTransportError("job log ZIP is missing or exceeds the compressed size limit")
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw_zip), "r")
    except (zipfile.BadZipFile, OSError):
        raise JobLogTransportError("job log response is not a valid ZIP archive") from None

    texts: list[str] = []
    total_uncompressed = 0
    with archive:
        infos = archive.infolist()
        if not infos or len(infos) > MAX_JOB_LOG_ENTRIES:
            raise JobLogTransportError("job log ZIP has an invalid number of entries")
        seen: set[str] = set()
        for info in infos:
            raw_name = info.filename
            path = PurePosixPath(raw_name)
            raw_parts = raw_name.split("/")
            if (
                not raw_name
                or "\\" in raw_name
                or path.is_absolute()
                or any(part in {"", ".", ".."} for part in raw_parts)
                or ":" in raw_name
                or raw_name.endswith("/")
            ):
                raise JobLogTransportError("job log ZIP contains an unsafe member path")
            if raw_name in seen:
                raise JobLogTransportError("job log ZIP contains duplicate member paths")
            seen.add(raw_name)
            mode = (info.external_attr >> 16) & 0o170000
            if mode not in (0, 0o100000):
                raise JobLogTransportError("job log ZIP contains a special or symbolic-link entry")
            if info.is_dir() or info.flag_bits & 0x1:
                raise JobLogTransportError("job log ZIP contains a directory or encrypted entry")
            if not raw_name.lower().endswith(".txt"):
                raise JobLogTransportError("job log ZIP contains a non-text member")
            if info.file_size < 0 or info.file_size > MAX_JOB_LOG_MEMBER_BYTES:
                raise JobLogTransportError("job log member exceeds the size limit")
            total_uncompressed += info.file_size
            if total_uncompressed > MAX_JOB_LOG_TOTAL_BYTES:
                raise JobLogTransportError("job log ZIP expands beyond the total size limit")
            try:
                with archive.open(info, "r") as stream:
                    payload = stream.read(MAX_JOB_LOG_MEMBER_BYTES + 1)
            except (zipfile.BadZipFile, RuntimeError, OSError):
                raise JobLogTransportError("job log member failed ZIP integrity checks") from None
            if len(payload) != info.file_size or len(payload) > MAX_JOB_LOG_MEMBER_BYTES:
                raise JobLogTransportError("job log member size differs from its ZIP header")
            try:
                texts.append(payload.decode("utf-8"))
            except UnicodeDecodeError:
                raise JobLogTransportError("job log member is not valid UTF-8") from None
    return texts


def extract_chunked_payload(
    log_texts: list[str],
    *,
    marker: str,
    key: str,
    max_raw_bytes: int,
) -> tuple[bytes, str]:
    """Rebuild exactly one payload from complete SHA-256-bound marker chunks."""
    if not isinstance(marker, str) or not re.fullmatch(r"[A-Z0-9_]{3,48}", marker):
        raise JobLogTransportError("marker name is invalid")
    if not isinstance(key, str) or not key or "|" in key or "\n" in key:
        raise JobLogTransportError("marker key is invalid")
    chunks: dict[int, str] = {}
    metadata: tuple[str, int, int] | None = None
    seen_markers = 0
    for text in log_texts:
        for line in text.splitlines():
            if marker not in line:
                continue
            seen_markers += 1
            if seen_markers > MAX_MARKER_CHUNKS:
                raise JobLogTransportError("job logs contain too many payload marker chunks")
            suffix = line[line.find(marker):].strip()
            fields = suffix.split("|")
            if len(fields) != 6 or fields[0] != marker:
                raise JobLogTransportError("job logs contain a malformed payload marker")
            actual_key, digest, raw_size_text, chunk_position, chunk = fields[1:]
            if actual_key != key:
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
        import gzip
        import io as _io
        with gzip.GzipFile(fileobj=_io.BytesIO(compressed), mode="rb") as stream:
            raw = stream.read(max_raw_bytes + 1)
    except (OSError, EOFError):
        raise JobLogTransportError("payload marker gzip stream is invalid") from None
    if len(raw) != raw_size or len(raw) > max_raw_bytes:
        raise JobLogTransportError("reconstructed payload size differs from marker")
    actual_sha = hashlib.sha256(raw).hexdigest()
    if actual_sha != digest:
        raise JobLogTransportError("reconstructed payload SHA-256 differs from marker")
    return raw, actual_sha


def extract_payload_from_job_log_zip(
    raw_zip: bytes,
    *,
    marker: str,
    key: str,
    max_raw_bytes: int,
) -> tuple[bytes, str, str]:
    texts = read_job_log_archive(raw_zip)
    payload, payload_sha = extract_chunked_payload(
        texts,
        marker=marker,
        key=key,
        max_raw_bytes=max_raw_bytes,
    )
    return payload, payload_sha, hashlib.sha256(raw_zip).hexdigest()
