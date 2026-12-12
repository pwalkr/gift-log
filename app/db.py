"""SQLite connection helpers and the tiny migration runner."""

from __future__ import annotations

import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

MIGRATIONS_DIR = Path(__file__).parent / "migrations"
_MIGRATION_RE = re.compile(r"^(\d+)_([A-Za-z0-9_-]+)\.sql$")


def connect(path: str | Path) -> sqlite3.Connection:
    """Open a connection in autocommit mode; use `transaction()` for writes."""
    conn = sqlite3.connect(
        str(path), isolation_level=None, check_same_thread=False, timeout=10
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def migrate(conn: sqlite3.Connection, migrations_dir: Path = MIGRATIONS_DIR) -> list[int]:
    """Apply any numbered *.sql files not yet recorded in schema_version.

    Each file runs in its own transaction together with its schema_version row,
    so a failed migration leaves the database untouched. Returns the versions
    applied in this call.
    """
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute(
        """CREATE TABLE IF NOT EXISTS schema_version (
               version    INTEGER PRIMARY KEY,
               name       TEXT NOT NULL,
               applied_at TEXT NOT NULL
           )"""
    )
    applied = {r[0] for r in conn.execute("SELECT version FROM schema_version")}
    done: list[int] = []
    files = []
    for f in migrations_dir.glob("*.sql"):
        m = _MIGRATION_RE.match(f.name)
        if m:
            files.append((int(m.group(1)), m.group(2), f))
    for version, name, f in sorted(files):
        if version in applied:
            continue
        script = (
            "BEGIN IMMEDIATE;\n"
            + f.read_text(encoding="utf-8")
            + f"\n;INSERT INTO schema_version(version, name, applied_at)"
            f" VALUES ({version}, '{name}', '{utcnow()}');\nCOMMIT;"
        )
        try:
            conn.executescript(script)
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        done.append(version)
    return done


def like_escape(s: str) -> str:
    """Escape LIKE wildcards; use with ESCAPE '\\'."""
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
