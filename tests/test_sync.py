"""Sync: mtime-based and checkpoint-based incremental behaviour."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from conftest import assistant_msg, line, text_block, usage

from pi_stats.pricing import (
    PRIORITY_LOG_DERIVED, PRIORITY_MANUAL, PricingRecord, pricing_fingerprint, upsert_all,
)
from pi_stats.sync import (
    catalog_refresh_due, learn_prices_from_samples, sync,
)

TABLES = ("sessions", "events", "session_context_composition", "session_context_category")


def _sessions_dir(root: Path) -> Path:
    return root / "agent" / "sessions" / "--home-dev-project--"


def _target(session_dir: Path) -> Path:
    return next(_sessions_dir(session_dir).glob("*.jsonl"))


def _append(target: Path, lines: list[str]) -> None:
    with target.open("a", encoding="utf-8") as fh:
        fh.write("".join(l + "\n" for l in lines))


def _snapshot(conn) -> dict:
    """Everything an ingest writes, row ids and clocks aside."""
    out = {}
    for table in TABLES:
        cols = [r["name"] for r in conn.execute(f"PRAGMA table_info({table})")
                if r["name"] not in ("id", "updated_at", "parsed_at")]
        out[table] = sorted(
            tuple(str(r[c]) for c in cols)
            for r in conn.execute(f"SELECT {', '.join(cols)} FROM {table}")
        )
    return out


def _user(idn: str, ts: str, text: str = "keep going") -> str:
    return line(type="message", id=idn, parentId=None, timestamp=ts,
                message={"role": "user", "content": [text_block(text)], "timestamp": 99})


def test_first_pass_ingests_second_pass_skips(session_dir, conn, tmp_path):
    roots = [session_dir]
    stats = sync(conn, roots, refresh_catalogs=False)
    assert stats.scanned == 1 and stats.ingested == 1 and stats.errors == 0
    assert conn.execute("SELECT COUNT(*) n FROM events").fetchone()["n"] > 0

    again = sync(conn, roots, refresh_catalogs=False)
    assert again.ingested == 0 and again.skipped == 1

    # touching the file with a new mtime re-ingests exactly once
    target = next(_sessions_dir(session_dir).glob("*.jsonl"))
    text = target.read_text(encoding="utf-8")
    target.write_text(text.replace('"do the thing"', '"do the thing v2"'), encoding="utf-8")
    os.utime(target, (time.time() + 5, time.time() + 5))

    third = sync(conn, roots, refresh_catalogs=False)
    assert third.ingested == 1
    assert conn.execute("SELECT COUNT(*) n FROM sessions").fetchone()["n"] == 1


def test_deleted_file_is_purged(session_dir, conn):
    sync(conn, [session_dir], refresh_catalogs=False)
    assert conn.execute("SELECT COUNT(*) n FROM sessions").fetchone()["n"] == 1
    for f in _sessions_dir(session_dir).glob("*.jsonl"):
        f.unlink()

    stats = sync(conn, [session_dir], refresh_catalogs=False)
    assert stats.removed == 1
    assert conn.execute("SELECT COUNT(*) n FROM sessions").fetchone()["n"] == 0
    assert conn.execute("SELECT COUNT(*) n FROM events").fetchone()["n"] == 0
    assert conn.execute("SELECT COUNT(*) n FROM parsed_files").fetchone()["n"] == 0


def test_catalog_refresh_is_throttled(conn):
    assert catalog_refresh_due(conn) is True
    from pi_stats.sync import META_PRICING_SYNCED_AT, set_meta

    set_meta(conn, META_PRICING_SYNCED_AT, str(time.time()))
    conn.commit()
    assert catalog_refresh_due(conn) is False
    assert catalog_refresh_due(conn, interval=-1) is True


def test_catalog_refresh_records_partial_failure(conn):
    def fake_fetch(url, timeout=20.0):
        if "openrouter" in url:
            raise OSError("offline")
        return {"x": {"input_cost_per_token": 2e-06, "output_cost_per_token": 1e-05}}

    out = sync(conn, [], refresh_catalogs=True, catalog_fetch=fake_fetch,
               catalog_urls=["https://raw.githubusercontent.com/BerriAI/litellm/x.json",
                             "https://openrouter.ai/api/v1/models"])
    assert out.catalog["prices"] == 1
    assert len(out.catalog["errors"]) == 1
    assert conn.execute("SELECT COUNT(*) n FROM model_pricing").fetchone()["n"] == 1


def test_prices_learned_from_usage_cost_in_the_logs(session_dir, conn):
    """A gateway-computed cost becomes a reusable, low-priority price row."""
    target = next(_sessions_dir(session_dir).glob("*.jsonl"))
    rows = [json.loads(l) for l in target.read_text(encoding="utf-8").splitlines()]
    for r in rows:
        if r.get("id") == "a1":
            r["message"]["usage"]["cost"] = {
                "input": 0.001, "output": 0.0002, "cacheRead": 0, "cacheWrite": 0,
                "total": 0.0012, "totalFromProvider": False,
            }
    target.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    sync(conn, [session_dir], refresh_catalogs=False)
    row = conn.execute("SELECT * FROM model_pricing WHERE model_pattern = 'test-model'").fetchone()
    assert row is not None
    assert row["priority"] == PRIORITY_LOG_DERIVED
    # 0.001 USD over 1000 input tokens -> 1.0 USD per Mtok
    assert abs(row["input_cost_per_mtok"] - 1.0) < 1e-9
    assert abs(row["output_cost_per_mtok"] - (0.0002 / 60 * 1_000_000)) < 1e-6

    # a forced re-parse now prices every turn from the learned row
    stats = sync(conn, [session_dir], refresh_catalogs=False, force=True)
    assert stats.ingested == 1
    priced = conn.execute(
        "SELECT COUNT(*) n FROM events WHERE cost_source IN ('catalog','provider')"
    ).fetchone()["n"]
    assert priced >= 3


def test_learn_prices_keeps_known_fallbacks(conn, pricing):
    from pi_stats.parser import PriceSample

    sample = PriceSample(input_tokens=1000, output_tokens=500,
                         cache_read_tokens=0, cache_write_tokens=0,
                         input_cost=0.002, output_cost=0.01)
    assert learn_prices_from_samples(conn, {"m": sample}, pricing) == 1
    row = conn.execute("SELECT * FROM model_pricing WHERE model_pattern='m'").fetchone()
    assert row["input_cost_per_mtok"] == 2.0 and row["output_cost_per_mtok"] == 20.0
    assert row["cache_read_cost_per_mtok"] == 0.0


def test_corrupt_line_is_counted_not_fatal(session_dir, conn):
    target = next(_sessions_dir(session_dir).glob("*.jsonl"))
    target.write_text(target.read_text(encoding="utf-8") + "{not json\n", encoding="utf-8")
    stats = sync(conn, [session_dir], refresh_catalogs=False)
    assert stats.ingested == 1 and stats.errors == 0
    assert conn.execute("SELECT COUNT(*) n FROM events").fetchone()["n"] > 0


# --- resuming an appended log -------------------------------------------------

def test_appended_lines_are_resumed_and_match_a_full_reparse(session_dir, conn):
    """Reading only the new tail must land where reading the whole file lands."""
    target = _target(session_dir)
    sync(conn, [session_dir], refresh_catalogs=False)
    before = conn.execute("SELECT COUNT(*) n FROM events").fetchone()["n"]

    _append(target, [
        _user("u9", "2026-01-05T10:00:30.000Z"),
        assistant_msg(ts="2026-01-05T10:00:35.000Z", mid="a9",
                      content=[text_block("fine")], use=usage(inp=300, out=25, cr=1500)),
    ])
    stats = sync(conn, [session_dir], refresh_catalogs=False)
    assert (stats.ingested, stats.resumed, stats.errors) == (1, 1, 0)
    resumed = _snapshot(conn)
    assert conn.execute("SELECT COUNT(*) n FROM events").fetchone()["n"] == before + 2

    row = conn.execute(
        "SELECT parse_offset, parse_tail_hash, parse_pricing, parse_state, parse_deep_hash"
        " FROM parsed_files"
    ).fetchone()
    assert row["parse_offset"] == target.stat().st_size
    assert row["parse_state"] and row["parse_tail_hash"] and row["parse_deep_hash"]

    sync(conn, [session_dir], refresh_catalogs=False, force=True)
    assert _snapshot(conn) == resumed
    assert conn.execute("SELECT COUNT(*) n FROM events").fetchone()["n"] == before + 2


def test_result_logged_after_the_checkpoint_merges_into_its_call(session_dir, conn):
    """A tool call left open at the checkpoint is completed, not duplicated."""
    target = _target(session_dir)
    entries = [json.loads(l) for l in target.read_text(encoding="utf-8").splitlines()]
    kept = [e for e in entries if e["id"] not in {"r1", "r2", "a2", "cmp", "u2", "a3"}]
    target.write_text("\n".join(json.dumps(e) for e in kept) + "\n", encoding="utf-8")

    sync(conn, [session_dir], refresh_catalogs=False)
    open_calls = list(conn.execute(
        "SELECT tool_call_id, args_chars, result_chars FROM events"
        " WHERE event_type='tool_call' ORDER BY tool_call_id"))
    assert [c["tool_call_id"] for c in open_calls] == ["c1", "c2"]
    assert all(c["result_chars"] == 0 for c in open_calls)
    args = {c["tool_call_id"]: c["args_chars"] for c in open_calls}

    _append(target, [
        line(type="message", id="r1", parentId="a1", timestamp="2026-01-05T10:00:36.000Z",
             message={"role": "toolResult", "toolCallId": "c1", "toolName": "bash",
                      "content": [text_block("R" * 800)], "isError": False, "durationMs": 12}),
        line(type="message", id="r2", parentId="r1", timestamp="2026-01-05T10:00:37.000Z",
             message={"role": "toolResult", "toolCallId": "c2", "toolName": "read",
                      "content": [text_block("F" * 400)], "isError": True, "durationMs": 3}),
    ])
    stats = sync(conn, [session_dir], refresh_catalogs=False)
    assert stats.resumed == 1
    closed = list(conn.execute(
        "SELECT tool_call_id, args_chars, result_chars, is_error, duration_ms FROM events"
        " WHERE event_type='tool_call' ORDER BY tool_call_id"))
    assert [tuple(c) for c in closed] == [
        ("c1", args["c1"], 800, 0, 12), ("c2", args["c2"], 400, 1, 3)]


def test_truncated_log_is_read_from_scratch(session_dir, conn):
    target = _target(session_dir)
    sync(conn, [session_dir], refresh_catalogs=False)
    assert conn.execute("SELECT parse_offset > 0 o FROM parsed_files").fetchone()["o"]

    head = target.read_text(encoding="utf-8").splitlines()[:4]
    target.write_text("\n".join(head) + "\n", encoding="utf-8")
    stats = sync(conn, [session_dir], refresh_catalogs=False)

    assert stats.resumed == 0
    assert conn.execute("SELECT COUNT(*) n FROM events").fetchone()["n"] == 2
    assert conn.execute("SELECT turn_count c FROM sessions").fetchone()["c"] == 0


def test_edited_prefix_is_caught_once_the_digest_is_due(session_dir, conn):
    """A same-size edit above the tail window survives it, not the deep digest."""
    target = _target(session_dir)
    sync(conn, [session_dir], refresh_catalogs=False)
    # push the checkpoint window well past the line about to be edited
    _append(target, [_user("u9", "2026-01-05T10:00:30.000Z", "x" * 20000)])
    assert sync(conn, [session_dir], refresh_catalogs=False).resumed == 1

    text = target.read_text(encoding="utf-8")
    assert text.count('"command"') == 1
    assert text.index('"command"') < len(text) - 8192
    target.write_text(text.replace('"command"', '"kommand"', 1), encoding="utf-8")
    os.utime(target, (time.time() + 5, time.time() + 5))
    assert sync(conn, [session_dir], refresh_catalogs=False).resumed == 1

    conn.execute("UPDATE parsed_files SET parse_deep_at = 0")
    conn.commit()
    os.utime(target, (time.time() + 10, time.time() + 10))
    assert sync(conn, [session_dir], refresh_catalogs=False).resumed == 0


def test_half_written_tail_line_is_read_again(session_dir, conn):
    target = _target(session_dir)
    sync(conn, [session_dir], refresh_catalogs=False)
    settled = tuple(conn.execute(
        "SELECT input_tokens, turn_count, user_turn_count FROM sessions").fetchone())

    with target.open("a", encoding="utf-8") as fh:
        fh.write('{"type":"message","id":"torn","timestamp":"2026-01-05T10:01:00.000Z"')
    sync(conn, [session_dir], refresh_catalogs=False)
    # the prefix is still proven, but nothing may be trusted past a torn line
    assert conn.execute("SELECT parse_terminated t FROM parsed_files").fetchone()["t"] == 0

    with target.open("a", encoding="utf-8") as fh:
        fh.write(',"message":{"role":"user","content":[{"type":"text","text":"at last"}]}}\n')
    stats = sync(conn, [session_dir], refresh_catalogs=False)
    assert stats.resumed == 0
    after = conn.execute("SELECT input_tokens, turn_count, user_turn_count FROM sessions").fetchone()
    assert tuple(after) == (settled[0], settled[1], settled[2] + 1)


def test_new_price_forces_a_whole_re_read(session_dir, conn):
    """Rows already written were costed with the old table, so resume must stop."""
    target = _target(session_dir)
    sync(conn, [session_dir], refresh_catalogs=False)
    _append(target, [_user("u9", "2026-01-05T10:00:30.000Z")])
    assert sync(conn, [session_dir], refresh_catalogs=False).resumed == 1

    upsert_all(conn, [PricingRecord(pattern="test-model", input_per_mtok=2.0,
                                    output_per_mtok=8.0, cache_read_per_mtok=0.0,
                                    cache_write_per_mtok=0.0, priority=PRIORITY_MANUAL,
                                    note="manual")])
    assert pricing_fingerprint(conn) != conn.execute(
        "SELECT parse_pricing p FROM parsed_files").fetchone()["p"]

    _append(target, [_user("u10", "2026-01-05T10:00:40.000Z")])
    assert sync(conn, [session_dir], refresh_catalogs=False).resumed == 0


def test_two_logs_sharing_a_session_id_still_land_correctly(session_dir, conn):
    """A copied log means two files, one session: only the owner may append."""
    target = _target(session_dir)
    twin = target.with_name(target.name.replace("sess-1", "sess-2"))
    twin.write_text(target.read_text(encoding="utf-8"), encoding="utf-8")
    sync(conn, [session_dir], refresh_catalogs=False)
    assert conn.execute("SELECT COUNT(*) n FROM sessions").fetchone()["n"] == 1

    _append(target, [_user("u9", "2026-01-05T10:00:30.000Z")])
    _append(twin, [_user("u9", "2026-01-05T10:00:30.000Z")])
    sync(conn, [session_dir], refresh_catalogs=False)
    resumed = _snapshot(conn)

    sync(conn, [session_dir], refresh_catalogs=False, force=True)
    assert _snapshot(conn) == resumed


def test_session_rows_missing_means_no_resume(session_dir, conn):
    """Without the prefix rows to append to, a checkpoint is worthless."""
    target = _target(session_dir)
    sync(conn, [session_dir], refresh_catalogs=False)
    conn.execute("DELETE FROM sessions")   # cascades: the prefix rows are gone
    conn.commit()

    _append(target, [_user("u9", "2026-01-05T10:00:30.000Z")])
    assert sync(conn, [session_dir], refresh_catalogs=False).resumed == 0
    assert conn.execute("SELECT COUNT(*) n FROM events").fetchone()["n"] > 0
