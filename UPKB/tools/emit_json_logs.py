"""Emit bounded JSON payloads into GitHub Actions job logs."""
from __future__ import annotations

import argparse
import gzip
import hashlib
import base64
from pathlib import Path
import sys

ALLOWED_KINDS = {"collect", "verify", "context"}
MAX_RAW_BYTES = 2 * 1024 * 1024
MAX_COMPRESSED_BYTES = 1024 * 1024
MAX_CHUNK_CHARS = 5000
MAX_CHUNKS = 512
MARKER = "UAI_JSON_LOG_V1"


class JSONLogEmissionError(ValueError):
    """Raised when a JSON payload cannot safely fit in job logs."""


def build_markers(kind: str, payload: bytes) -> list[str]:
    if kind not in ALLOWED_KINDS:
        raise JSONLogEmissionError("JSON payload kind is not in the reviewed allowlist")
    if not isinstance(payload, bytes) or not payload or len(payload) > MAX_RAW_BYTES:
        raise JSONLogEmissionError("JSON payload is empty or exceeds the size limit")
    digest = hashlib.sha256(payload).hexdigest()
    compressed = gzip.compress(payload, compresslevel=9, mtime=0)
    if len(compressed) > MAX_COMPRESSED_BYTES:
        raise JSONLogEmissionError("compressed JSON payload exceeds the log transport limit")
    encoded = base64.b64encode(compressed).decode("ascii")
    chunks = [encoded[i:i + MAX_CHUNK_CHARS] for i in range(0, len(encoded), MAX_CHUNK_CHARS)]
    if not chunks or len(chunks) > MAX_CHUNKS:
        raise JSONLogEmissionError("JSON payload requires too many log chunks")
    total = len(chunks)
    return [
        f"{MARKER}|{kind}|{digest}|{len(payload)}|{index}/{total}|{chunk}"
        for index, chunk in enumerate(chunks, 1)
    ]


def emit_file(kind: str, file_path: str) -> int:
    try:
        payload = Path(file_path).read_bytes()
    except OSError:
        raise JSONLogEmissionError("JSON payload file cannot be read") from None
    markers = build_markers(kind, payload)
    for marker in markers:
        sys.stdout.write(marker + "\n")
    sys.stdout.flush()
    print(f"{MARKER}_SUMMARY: kind={kind} chunks={len(markers)} status=EMITTED", file=sys.stderr)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind", required=True, choices=sorted(ALLOWED_KINDS))
    parser.add_argument("--file", required=True)
    args = parser.parse_args(argv)
    try:
        return emit_file(args.kind, args.file)
    except JSONLogEmissionError as exc:
        print(f"JSON log emission failed: {type(exc).__name__}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
