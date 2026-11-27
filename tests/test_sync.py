"""Sync: mtime-based incremental behaviour and catalog learning."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from pi_stats.pricing import PRIORITY_LOG_DERIVED
from pi_stats.sync import catalog_refresh_due, learn_prices_from_samples, sync


def _sessions_dir(root: Path) -> Path:
    return root / "agent" / "sessions" / "--home-dev-project--"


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
