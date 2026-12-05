"""SQLite schema, connection helpers and low-level write utilities."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import weakref
from pathlib import Path

SCHEMA_VERSION = 2

SCHEMA = """
-- A resumed read restarts at `parse_offset`; `parse_tail_hash` proves the bytes
-- below it are the ones that were parsed, `parse_pricing` the price table they
-- were priced with, and `parse_state` the fold to continue from.  The tail hash
-- only sees a window, so `parse_deep_hash` digests the first `parse_deep_span`
-- bytes and is rechecked at most once per verification interval.
CREATE TABLE IF NOT EXISTS parsed_files (
    file_path          TEXT PRIMARY KEY,
    source_root        TEXT NOT NULL,
    agent_name         TEXT NOT NULL,
    encoded_path       TEXT NOT NULL,
    resolved_disk_path TEXT NOT NULL,
    session_uuid       TEXT NOT NULL,
    session_date       TEXT NOT NULL,
    file_size          INTEGER NOT NULL DEFAULT 0,
    file_mtime         REAL NOT NULL,
    parsed_at          REAL NOT NULL,
    parse_offset       INTEGER NOT NULL DEFAULT 0,
    parse_last_id      TEXT NOT NULL DEFAULT '',
    parse_tail_hash    TEXT NOT NULL DEFAULT '',
    parse_pricing      TEXT NOT NULL DEFAULT '',
    parse_terminated   INTEGER NOT NULL DEFAULT 0,
    parse_state        TEXT,
    parse_deep_span    INTEGER NOT NULL DEFAULT 0,
    parse_deep_hash    TEXT NOT NULL DEFAULT '',
    parse_deep_at      REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_parsed_files_session ON parsed_files (session_uuid);
CREATE INDEX IF NOT EXISTS idx_parsed_files_agent ON parsed_files (agent_name);

CREATE TABLE IF NOT EXISTS sessions (
    session_uuid       TEXT PRIMARY KEY,
    agent_name         TEXT NOT NULL,
    source_root        TEXT NOT NULL,
    -- short root word ("pi", "omp"); agent names repeat across roots, so rows
    -- are keyed pi/agent vs omp/agent
    source_label       TEXT NOT NULL DEFAULT '',
    encoded_path       TEXT NOT NULL,
    resolved_disk_path TEXT NOT NULL,
    llm_gateway        TEXT,
    primary_model      TEXT,
    title              TEXT,
    started_at         TEXT,
    ended_at           TEXT,
    started_date       TEXT,
    turn_count         INTEGER NOT NULL DEFAULT 0,
    user_turn_count    INTEGER NOT NULL DEFAULT 0,
    tool_call_count    INTEGER NOT NULL DEFAULT 0,
    input_tokens       INTEGER NOT NULL DEFAULT 0,
    output_tokens      INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens  INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens       INTEGER NOT NULL DEFAULT 0,
    cost_usd           REAL NOT NULL DEFAULT 0,
    first_file         TEXT,
    updated_at         REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_date ON sessions (started_date);
CREATE INDEX IF NOT EXISTS idx_sessions_agent ON sessions (agent_name);
CREATE INDEX IF NOT EXISTS idx_sessions_model ON sessions (primary_model);
CREATE INDEX IF NOT EXISTS idx_sessions_path ON sessions (resolved_disk_path);

CREATE TABLE IF NOT EXISTS events (
    id                 INTEGER PRIMARY KEY,
    session_uuid       TEXT NOT NULL REFERENCES sessions (session_uuid) ON DELETE CASCADE,
    timestamp          TEXT NOT NULL,
    date_bucket        TEXT NOT NULL,
    event_type         TEXT NOT NULL,
    role               TEXT,
    model              TEXT,
    llm_gateway        TEXT,
    agent_name         TEXT NOT NULL,
    source_label       TEXT NOT NULL DEFAULT '',
    resolved_disk_path TEXT NOT NULL,
    input_tokens       INTEGER NOT NULL DEFAULT 0,
    output_tokens      INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens  INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd           REAL NOT NULL DEFAULT 0,
    tool_name          TEXT,
    is_error           INTEGER,
    args_chars         INTEGER NOT NULL DEFAULT 0,
    result_chars       INTEGER NOT NULL DEFAULT 0,
    duration_ms        INTEGER NOT NULL DEFAULT 0,
    attributed_tokens  INTEGER NOT NULL DEFAULT 0,
    attributed_cost_usd REAL NOT NULL DEFAULT 0,
    cost_source        TEXT NOT NULL DEFAULT 'unknown',
    -- toolCallId of a tool_call row: a result logged after a resume updates the
    -- stored row instead of adding a second one for the same invocation
    tool_call_id       TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_events_date ON events (date_bucket);
CREATE INDEX IF NOT EXISTS idx_events_type_date ON events (event_type, date_bucket);
CREATE INDEX IF NOT EXISTS idx_events_tool ON events (tool_name, date_bucket);
CREATE INDEX IF NOT EXISTS idx_events_model ON events (model, date_bucket);
CREATE INDEX IF NOT EXISTS idx_events_gateway ON events (llm_gateway, date_bucket);
CREATE INDEX IF NOT EXISTS idx_events_agent ON events (agent_name, date_bucket);
CREATE INDEX IF NOT EXISTS idx_events_path ON events (resolved_disk_path, date_bucket);
CREATE INDEX IF NOT EXISTS idx_events_session ON events (session_uuid);
CREATE INDEX IF NOT EXISTS idx_events_tool_call_id ON events (session_uuid, tool_call_id);

CREATE TABLE IF NOT EXISTS session_context_composition (
    session_uuid        TEXT PRIMARY KEY REFERENCES sessions (session_uuid) ON DELETE CASCADE,
    agent_name          TEXT NOT NULL,
    source_label        TEXT NOT NULL DEFAULT '',
    model               TEXT,
    llm_gateway         TEXT,
    resolved_disk_path  TEXT NOT NULL,
    session_date        TEXT,
    max_context_limit   INTEGER,
    peak_total_tokens   INTEGER NOT NULL DEFAULT 0,
    peak_prompt_tokens  INTEGER NOT NULL DEFAULT 0,
    avg_turn_tokens     INTEGER NOT NULL DEFAULT 0,
    avg_prompt_tokens   INTEGER NOT NULL DEFAULT 0,
    turns_with_usage    INTEGER NOT NULL DEFAULT 0
);
-- One row per context category per session. Categories are paths
-- (`tools/mcp/organizeer/list_tasks`), so the tree the dashboard draws is a
-- property of the data, not of a fixed column list.
CREATE TABLE IF NOT EXISTS session_context_category (
    session_uuid  TEXT NOT NULL REFERENCES sessions (session_uuid) ON DELETE CASCADE,
    category      TEXT NOT NULL,
    peak_tokens   REAL NOT NULL DEFAULT 0,
    avg_tokens    REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (session_uuid, category)
);
CREATE INDEX IF NOT EXISTS idx_ctx_agent ON session_context_composition (agent_name);
CREATE INDEX IF NOT EXISTS idx_ctx_date ON session_context_composition (session_date);
CREATE INDEX IF NOT EXISTS idx_ctx_path ON session_context_composition (resolved_disk_path);
CREATE INDEX IF NOT EXISTS idx_ctx_cat ON session_context_category (category);

-- Pure price table: patterns may be exact model ids or fnmatch globs.
CREATE TABLE IF NOT EXISTS model_pricing (
    model_pattern           TEXT PRIMARY KEY,
    input_cost_per_mtok     REAL NOT NULL,
    output_cost_per_mtok    REAL NOT NULL,
    cache_read_cost_per_mtok REAL NOT NULL,
    cache_write_cost_per_mtok REAL NOT NULL,
    priority                INTEGER NOT NULL DEFAULT 0,
    note                    TEXT
);

-- Per-model metadata learned from the agents' own model catalogues.
CREATE TABLE IF NOT EXISTS model_info (
    model_id       TEXT PRIMARY KEY,
    context_limit  INTEGER,
    max_output     INTEGER,
    display_name   TEXT,
    gateway        TEXT,
    note           TEXT,
    updated_at     REAL NOT NULL
);

-- Free-form keys: schema_version, gateway_labels, price catalog sync state.
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS sync_runs (
    id          INTEGER PRIMARY KEY,
    started_at  REAL NOT NULL,
    finished_at REAL,
    scanned     INTEGER NOT NULL DEFAULT 0,
    ingested    INTEGER NOT NULL DEFAULT 0,
    skipped     INTEGER NOT NULL DEFAULT 0,
    removed     INTEGER NOT NULL DEFAULT 0,
    errors      INTEGER NOT NULL DEFAULT 0,
    detail      TEXT
);
"""

CATEGORIES = (
    "system_prompt",
    "agents_md",
    "injected_context",
    "user_messages",
    "agent_messages",
    "tool_calls",
    "tool_outputs",
)


def connect(db_path: Path | str) -> sqlite3.Connection:
    """Open a WAL-mode connection tuned for a writer + many readers."""
    path = Path(db_path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


# `CREATE TABLE IF NOT EXISTS` never touches a table that already exists, so a
# database from an earlier release is patched column by column here.
ADDED_COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {
    "parsed_files": (
        ("parse_offset", "INTEGER NOT NULL DEFAULT 0"),
        ("parse_last_id", "TEXT NOT NULL DEFAULT ''"),
        ("parse_tail_hash", "TEXT NOT NULL DEFAULT ''"),
        ("parse_pricing", "TEXT NOT NULL DEFAULT ''"),
        ("parse_terminated", "INTEGER NOT NULL DEFAULT 0"),
        ("parse_state", "TEXT"),
        ("parse_deep_span", "INTEGER NOT NULL DEFAULT 0"),
        ("parse_deep_hash", "TEXT NOT NULL DEFAULT ''"),
        ("parse_deep_at", "REAL NOT NULL DEFAULT 0"),
    ),
    "events": (("tool_call_id", "TEXT NOT NULL DEFAULT ''"),),
}
ADDED_INDEXES: dict[str, tuple[str, ...]] = {
    "events": ("CREATE INDEX IF NOT EXISTS idx_events_tool_call_id"
               " ON events (session_uuid, tool_call_id)",),
}


def migrate(conn: sqlite3.Connection) -> None:
    """Patch a pre-existing database; runs before SCHEMA, which is all no-ops then."""
    existing = {r["name"] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    for table, columns in ADDED_COLUMNS.items():
        if table not in existing:
            continue
        have = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, declaration in columns:
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}")
        for statement in ADDED_INDEXES.get(table, ()):
            conn.execute(statement)


def init_db(conn: sqlite3.Connection) -> None:
    migrate(conn)          # old tables first: SCHEMA cannot add a column to one
    conn.executescript(SCHEMA)
    conn.execute(
        "INSERT OR REPLACE INTO meta (key, value) VALUES ('schema_version', ?)",
        (str(SCHEMA_VERSION),),
    )
    conn.commit()


def ensure_meta(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
    conn.commit()


def bootstrap(db_path: Path | str) -> sqlite3.Connection:
    conn = connect(db_path)
    ensure_meta(conn)
    init_db(conn)
    return conn


class Database:
    """A connection per thread, behind one object.

    A sqlite handle must not be used from two threads at once, while FastAPI runs
    every sync endpoint in a worker thread — sharing one handle produces
    `InterfaceError: bad parameter or other API misuse` as soon as a dashboard
    fires a dozen parallel requests. WAL mode lets the readers overlap; writers
    serialise on the database lock (busy_timeout covers the wait).

    Attribute access forwards to the calling thread's connection, so query code
    keeps taking a plain `conn`.
    """

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path).expanduser()
        self._local = threading.local()
        # thread ident -> (weakref to thread, connection).  The weakrefs let us
        # reap connections of dead threads: anyio retires idle worker threads
        # after 10s, and a strong ref alone would leak an fd per recycled
        # thread until the process hits its open-files limit.
        self._open: dict[int, tuple[weakref.ref, sqlite3.Connection]] = {}
        self._guard = threading.Lock()
        # schema creation happens once per process, not once per thread
        self._booted = threading.Event()

    def _reap_dead(self) -> None:
        with self._guard:
            dead = [ident for ident, (ref, _) in self._open.items() if ref() is None]
            for ident in dead:
                _, conn = self._open.pop(ident)
                try:
                    conn.close()
                except sqlite3.Error:  # already gone: nothing to clean up
                    pass

    def connection(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            self._reap_dead()
            if self._booted.is_set():
                conn = connect(self.db_path)
            else:
                conn = bootstrap(self.db_path)
                self._booted.set()
            self._local.conn = conn
            with self._guard:
                self._open[threading.get_ident()] = (
                    weakref.ref(threading.current_thread()), conn)
        return conn

    def __getattr__(self, name: str):
        return getattr(self.connection(), name)

    # `with conn:` inside a transaction must reach this thread's handle; Python
    # looks up context-manager protocols on the type, so forward them explicitly.
    def __enter__(self) -> sqlite3.Connection:
        return self.connection().__enter__()

    def __exit__(self, exc_type, exc, tb) -> bool | None:
        return self.connection().__exit__(exc_type, exc, tb)

    def close(self) -> None:
        with self._guard:
            for _, conn in self._open.values():
                try:
                    conn.close()
                except sqlite3.Error:  # already gone: nothing to clean up
                    pass
            self._open.clear()


def json_dump(obj: object) -> str:
    return json.dumps(obj, separators=(",", ":"), sort_keys=True)


def now() -> float:
    return time.time()
