"""Safe local bootstrap for the UPKB SQLite database.

Dry-run is the default. Applying to an existing database requires a verified
pre-change backup path.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sqlite3
from typing import Any

from UPKB.SQL.backup import backup_database
from UPKB.SQL.import_legacy import import_legacy


def bootstrap(
    repository_root: str | Path,
    database_path: str | Path,
    *,
    apply: bool = False,
    backup_before_apply: str | Path | None = None,
) -> dict[str, Any]:
    root = Path(repository_root).resolve()
    database = Path(database_path)
    if database.is_symlink():
        raise ValueError(f"database path must not be a symlink: {database}")
    exists = database.exists()
    if not apply:
        if backup_before_apply is not None:
            raise ValueError("backup_before_apply is only valid with apply=True")
        report = import_legacy(root, database, apply=False)
        return {
            "mode": "dry-run",
            "database_exists": exists,
            "report": report,
        }

    if exists:
        if backup_before_apply is None:
            raise ValueError("existing database requires backup_before_apply before import")
        backup = backup_database(database, backup_before_apply)
    else:
        if backup_before_apply is not None:
            raise ValueError("cannot back up a database that does not exist")
        backup = None

    report = import_legacy(root, database, apply=True)
    connection = sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)
    try:
        integrity = connection.execute("PRAGMA integrity_check").fetchone()
        if not integrity or integrity[0] != "ok":
            raise RuntimeError(f"database integrity check failed: {integrity[0] if integrity else 'no result'}")
        violations = connection.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise RuntimeError(f"database foreign key check failed: {violations[:3]}")
    finally:
        connection.close()
    return {
        "mode": "apply",
        "database_exists_before": exists,
        "backup_path": str(backup) if backup else None,
        "report": report,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Dry-run or safely bootstrap the local UPKB SQLite database.")
    parser.add_argument("--root", default=".", help="Repository root containing UPKB/INDEX")
    parser.add_argument("--db", default="./data/upkb.sqlite", help="SQLite database path")
    parser.add_argument("--apply", action="store_true", help="Apply migrations and import; default is dry-run")
    parser.add_argument("--backup-before-apply", help="Required when applying to an existing database")
    args = parser.parse_args()
    report = bootstrap(
        args.root,
        args.db,
        apply=args.apply,
        backup_before_apply=args.backup_before_apply,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
