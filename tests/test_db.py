"""Schema bootstrap and connection lifecycle: patched, never dropped, never leaked."""

from __future__ import annotations

import gc
import sqlite3
import threading

from pi_stats import db as dbmod

# The two tables as the first release created them: no resume columns, and no
# tool call id to point a late result back at.
V1 = """
CREATE TABLE parsed_files (
    file_path          TEXT PRIMARY KEY,
    source_root        TEXT NOT NULL,
    agent_name         TEXT NOT NULL,
    encoded_path       TEXT NOT NULL,
    resolved_disk_path TEXT NOT NULL,
    session_uuid       TEXT NOT NULL,
    session_date       TEXT NOT NULL,
    file_size          INTEGER NOT NULL DEFAULT 0,
    file_mtime         REAL NOT NULL,
    parsed_at          REAL NOT NULL
);
CREATE TABLE events (
    id                 INTEGER PRIMARY KEY,
    session_uuid       TEXT NOT NULL,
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
    cost_source        TEXT NOT NULL DEFAULT 'unknown'
);
"""


def _columns(conn, table: str) -> set[str]:
    return {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}


def test_bootstrap_patches_an_older_database(tmp_path):
    path = tmp_path / "old.db"
    raw = sqlite3.connect(path)
    raw.executescript(V1)
    raw.execute("INSERT INTO events (session_uuid, timestamp, date_bucket, event_type,"
                " agent_name, resolved_disk_path) VALUES"
                " ('s', '2026-01-05T10:00:00.000Z', '2026-01-05', 'message', 'agent', '/x')")
    raw.commit()
    raw.close()

    conn = dbmod.bootstrap(path)

    assert {"parse_offset", "parse_last_id", "parse_tail_hash", "parse_pricing",
            "parse_terminated", "parse_state", "parse_deep_span", "parse_deep_hash",
            "parse_deep_at"} <= _columns(conn, "parsed_files")
    assert "tool_call_id" in _columns(conn, "events")
    assert conn.execute("SELECT COUNT(*) n FROM events").fetchone()["n"] == 1
    assert conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == \
        str(dbmod.SCHEMA_VERSION)
    assert "idx_events_tool_call_id" in {r["name"] for r in conn.execute("PRAGMA index_list(events)")}
    conn.close()


def test_connections_of_dead_threads_are_reaped(tmp_path):
    """Anyio retires idle worker threads; their connections must not pile up as
    open file descriptors (this once exhausted the process fd limit)."""
    database = dbmod.Database(tmp_path / "leak.db")
    try:
        for _ in range(25):
            thread = threading.Thread(target=database.connection)
            thread.start()
            thread.join()
            del thread
        gc.collect()
        # a recycled anyio worker has no thread-local connection, so creating
        # one is what triggers the reap of the previous occupant's handle
        database._reap_dead()
        assert len(database._open) == 0  # every dead thread's connection is gone
        database.connection()  # fresh thread-local, still works
        assert len(database._open) == 1
    finally:
        database.close()


def test_migrate_is_a_no_op_on_a_current_database(tmp_path):
    conn = dbmod.bootstrap(tmp_path / "new.db")
    before = _columns(conn, "events") | _columns(conn, "parsed_files")
    dbmod.migrate(conn)
    assert _columns(conn, "events") | _columns(conn, "parsed_files") == before
    conn.close()
