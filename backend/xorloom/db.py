"""SQLite 访问 — 环境变量 XORLOOM_DB 默认 data/xorloom.sqlite."""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

DEFAULT_DB = Path("data/xorloom.sqlite")


def db_path() -> Path:
    raw = os.environ.get("XORLOOM_DB", str(DEFAULT_DB))
    return Path(raw)


def ensure_parent(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)


def connect() -> sqlite3.Connection:
    path = db_path()
    ensure_parent(path)
    conn = sqlite3.connect(str(path), check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    password TEXT NOT NULL,
    display_name TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS comb_feeds (
    id INTEGER PRIMARY KEY,
    label TEXT NOT NULL,
    raw_hex TEXT NOT NULL,
    byte_len INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS cut_traces (
    id INTEGER PRIMARY KEY,
    feed_id INTEGER REFERENCES comb_feeds(id),
    tooth_count INTEGER NOT NULL,
    spindle_id INTEGER NOT NULL,
    summary_json TEXT NOT NULL,
    preview_ok INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    bookable INTEGER NOT NULL DEFAULT 1,
    half_tooth INTEGER NOT NULL DEFAULT 0,
    boundary_status TEXT NOT NULL DEFAULT 'clean',
    digest TEXT
);

CREATE TABLE IF NOT EXISTS formal_cuts (
    id INTEGER PRIMARY KEY,
    trace_id INTEGER REFERENCES cut_traces(id),
    book_no TEXT NOT NULL,
    version INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft',
    promoted_at TEXT,
    booking_key TEXT,
    feed_digest TEXT,
    source_digest TEXT,
    meta_json TEXT
);

CREATE TABLE IF NOT EXISTS scrap_blocks (
    id INTEGER PRIMARY KEY,
    feed_id INTEGER,
    reason_code TEXT NOT NULL,
    detail TEXT,
    boxed_at TEXT NOT NULL DEFAULT (datetime('now')),
    status TEXT NOT NULL DEFAULT 'boxed',
    digest TEXT,
    trace_id INTEGER,
    start_offset INTEGER,
    seen_bytes INTEGER,
    expected_bytes INTEGER,
    aligned_at TEXT
);

CREATE TABLE IF NOT EXISTS thermal_samples (
    id INTEGER PRIMARY KEY,
    loom_id INTEGER NOT NULL,
    mem_kb INTEGER NOT NULL,
    threshold_kb INTEGER NOT NULL,
    xor_digest_hex TEXT NOT NULL,
    kit_green INTEGER NOT NULL DEFAULT 0,
    sampled_at TEXT NOT NULL DEFAULT (datetime('now')),
    half_tooth INTEGER NOT NULL DEFAULT 0,
    boundary_code TEXT
);

CREATE TABLE IF NOT EXISTS weave_logs (
    id INTEGER PRIMARY KEY,
    loom_id INTEGER NOT NULL,
    block_no INTEGER NOT NULL,
    half_write INTEGER NOT NULL DEFAULT 0,
    recovered INTEGER NOT NULL DEFAULT 0,
    note TEXT,
    logged_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS loom_sessions (
    id INTEGER PRIMARY KEY,
    loom_name TEXT NOT NULL,
    buffer_token TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    started_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS blackbox_versions (
    version INTEGER PRIMARY KEY,
    label TEXT NOT NULL,
    registered INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS cut_runs (
    id INTEGER PRIMARY KEY,
    cut_no INTEGER NOT NULL,
    payload_json TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""

INDEX_SQL = """
CREATE UNIQUE INDEX IF NOT EXISTS ux_formal_booking_key
    ON formal_cuts(booking_key) WHERE booking_key IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS ux_formal_digest_booked
    ON formal_cuts(feed_digest)
    WHERE feed_digest IS NOT NULL AND status IN ('booked', 'aligned');

CREATE UNIQUE INDEX IF NOT EXISTS ux_formal_source_digest_booked
    ON formal_cuts(source_digest)
    WHERE source_digest IS NOT NULL AND status IN ('booked', 'aligned');

CREATE UNIQUE INDEX IF NOT EXISTS ux_scrap_boundary_digest
    ON scrap_blocks(digest)
    WHERE digest IS NOT NULL AND reason_code = 'boundary_break';
"""

# 演进式补列：旧库（母仓种子）没有这些列时平滑升级。
MIGRATIONS: list[tuple[str, str, str]] = [
    ("cut_traces", "bookable", "INTEGER NOT NULL DEFAULT 1"),
    ("cut_traces", "half_tooth", "INTEGER NOT NULL DEFAULT 0"),
    ("cut_traces", "boundary_status", "TEXT NOT NULL DEFAULT 'clean'"),
    ("cut_traces", "digest", "TEXT"),
    ("formal_cuts", "booking_key", "TEXT"),
    ("formal_cuts", "feed_digest", "TEXT"),
    ("formal_cuts", "source_digest", "TEXT"),
    ("formal_cuts", "meta_json", "TEXT"),
    ("scrap_blocks", "status", "TEXT NOT NULL DEFAULT 'boxed'"),
    ("scrap_blocks", "digest", "TEXT"),
    ("scrap_blocks", "trace_id", "INTEGER"),
    ("scrap_blocks", "start_offset", "INTEGER"),
    ("scrap_blocks", "seen_bytes", "INTEGER"),
    ("scrap_blocks", "expected_bytes", "INTEGER"),
    ("scrap_blocks", "aligned_at", "TEXT"),
    ("thermal_samples", "half_tooth", "INTEGER NOT NULL DEFAULT 0"),
    ("thermal_samples", "boundary_code", "TEXT"),
]


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    try:
        rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    except sqlite3.OperationalError:
        return set()
    return {str(r[1]) for r in rows}


def apply_migrations(conn: sqlite3.Connection) -> None:
    for table, column, decl in MIGRATIONS:
        cols = _table_columns(conn, table)
        if not cols:
            continue
        if column not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")


def init_schema(conn: sqlite3.Connection | None = None) -> None:
    own = conn is None
    c = conn or connect()
    try:
        c.executescript(SCHEMA_SQL)
        apply_migrations(c)
        c.executescript(INDEX_SQL)
        c.commit()
    finally:
        if own:
            c.close()


@contextmanager
def transaction():
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
