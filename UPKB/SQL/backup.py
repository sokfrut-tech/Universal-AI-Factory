"""Consistent SQLite backup and verified restore for UPKB.

Uses SQLite's online backup API so committed WAL content is included. Restores
are staged in the destination directory, integrity-checked, then atomically
published; an existing destination is never overwritten without opt-in.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import sqlite3
import tempfile


class BackupError(RuntimeError):
    """Raised when a backup or restore cannot be safely completed."""


def _validate_database(path: str | Path) -> None:
    candidate = Path(path)
    if candidate.is_symlink() or not candidate.is_file():
        raise BackupError(f"database must be a regular non-symlink file: {candidate}")
    try:
        connection = sqlite3.connect(f"{candidate.resolve().as_uri()}?mode=ro", uri=True, timeout=5.0)
    except sqlite3.Error as exc:
        raise BackupError(f"cannot open SQLite database: {exc}") from exc
    try:
        try:
            integrity = connection.execute("PRAGMA integrity_check").fetchone()
            if not integrity or integrity[0] != "ok":
                raise BackupError(f"SQLite integrity_check failed: {integrity[0] if integrity else 'no result'}")
            violations = connection.execute("PRAGMA foreign_key_check").fetchall()
            if violations:
                raise BackupError(f"SQLite foreign_key_check failed: {violations[:3]}")
            exists = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
            ).fetchone()
            if not exists:
                raise BackupError("UPKB schema_migrations table is missing")
            migrations = connection.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0]
            if migrations < 1:
                raise BackupError("database has no recorded schema migrations")
        except sqlite3.Error as exc:
            raise BackupError(f"SQLite validation failed: {exc}") from exc
    finally:
        connection.close()


def _online_copy(source: Path, target: Path) -> None:
    src = sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True, timeout=10.0)
    try:
        dst = sqlite3.connect(target, timeout=10.0)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def _staged_path(destination: Path) -> Path:
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent)
    os.close(fd)
    os.unlink(name)
    return Path(name)


def _publish(staged: Path, destination: Path, overwrite: bool) -> None:
    if destination.is_symlink():
        raise BackupError(f"destination must not be a symlink: {destination}")
    if overwrite:
        os.replace(staged, destination)
        return
    try:
        os.link(staged, destination)
    except FileExistsError as exc:
        raise BackupError(f"destination already exists (use overwrite=True): {destination}") from exc
    finally:
        if staged.exists():
            staged.unlink()


def backup_database(source: str | Path, destination: str | Path, *, overwrite: bool = False) -> Path:
    source_path = Path(source)
    destination_path = Path(destination)
    if source_path.resolve() == destination_path.resolve():
        raise BackupError("source and backup destination must be different files")
    _validate_database(source_path)
    staged = _staged_path(destination_path)
    try:
        _online_copy(source_path, staged)
        _validate_database(staged)
        _publish(staged, destination_path, overwrite)
    finally:
        if staged.exists():
            staged.unlink()
    return destination_path


def restore_database(backup: str | Path, destination: str | Path, *, overwrite: bool = False) -> Path:
    backup_path = Path(backup)
    destination_path = Path(destination)
    if backup_path.resolve() == destination_path.resolve():
        raise BackupError("backup and restore destination must be different files")
    _validate_database(backup_path)
    staged = _staged_path(destination_path)
    try:
        _online_copy(backup_path, staged)
        _validate_database(staged)
        _publish(staged, destination_path, overwrite)
    finally:
        if staged.exists():
            staged.unlink()
    return destination_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Create or restore a verified UPKB SQLite backup.")
    subparsers = parser.add_subparsers(dest="command", required=True)
    backup_parser = subparsers.add_parser("backup")
    backup_parser.add_argument("--db", required=True)
    backup_parser.add_argument("--output", required=True)
    backup_parser.add_argument("--overwrite", action="store_true")
    restore_parser = subparsers.add_parser("restore")
    restore_parser.add_argument("--backup", required=True)
    restore_parser.add_argument("--db", required=True)
    restore_parser.add_argument("--overwrite", action="store_true")
    args = parser.parse_args()
    if args.command == "backup":
        result = backup_database(args.db, args.output, overwrite=args.overwrite)
    else:
        result = restore_database(args.backup, args.db, overwrite=args.overwrite)
    print(f"Verified {args.command}: {result}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
