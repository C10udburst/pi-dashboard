"""Incremental sync: discovery -> parse -> atomic replace in SQLite.

A file is re-ingested when its mtime or size changed; its rows are then deleted
by `session_uuid` and rewritten inside one transaction, so readers never see a
half-parsed session.
"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path

from .db import json_dump, now
from .discovery import DiscoveredFile, decode_encoded_dir, discover_files
from .model_registry import ingest_model_configs
from .parser import ParsedSession, PriceSample, parse_session_file
from .price_sources import DEFAULT_URLS, FetchResult, refresh
from .pricing import (
    PRIORITY_LOG_DERIVED, SOURCE_UNKNOWN, PricingRecord, PricingTable, upsert_all,
)

META_PRICING_SYNCED_AT = "pricing_catalog_synced_at"
META_PRICING_ERRORS = "pricing_catalog_errors"
META_PRICING_SOURCES = "pricing_catalog_sources"
CATALOG_REFRESH_SECONDS = 6 * 3600
# parse -> learn prices from usage.cost -> re-parse, so costs land in one run
MAX_PRICE_PASSES = 2


@dataclass(slots=True)
class SyncStats:
    scanned: int = 0
    ingested: int = 0
    skipped: int = 0
    removed: int = 0
    errors: int = 0
    error_detail: list[str] = field(default_factory=list)
    catalog: dict = field(default_factory=dict)
    duration_s: float = 0.0
    started_at: float = field(default_factory=time.time)

    def as_dict(self) -> dict:
        return {
            "scanned": self.scanned,
            "ingested": self.ingested,
            "skipped": self.skipped,
            "removed": self.removed,
            "errors": self.errors,
            "error_detail": self.error_detail[:20],
            "catalog": self.catalog,
            "duration_ms": round(self.duration_s * 1000, 1),
        }


def catalog_refresh_due(conn: sqlite3.Connection, interval: float = CATALOG_REFRESH_SECONDS) -> bool:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (META_PRICING_SYNCED_AT,)).fetchone()
    if not row:
        return True
    try:
        return (time.time() - float(row["value"])) >= interval
    except (TypeError, ValueError):
        return True


def refresh_price_catalogs(
    conn: sqlite3.Connection,
    *,
    urls: tuple[str, ...] | list[str] = DEFAULT_URLS,
    force: bool = False,
    interval: float = CATALOG_REFRESH_SECONDS,
    fetch=None,
) -> dict:
    """Pull public price catalogs into `model_pricing` (best effort)."""
    if not force and not catalog_refresh_due(conn, interval):
        return {"skipped": True, "reason": "within refresh interval"}
    kwargs = {"fetch": fetch} if fetch else {}
    result: FetchResult = refresh(urls, **kwargs)
    applied_records, applied_infos = upsert_all(conn, result.records, result.infos) if result.records or result.infos else (0, 0)
    if not result.errors:
        set_meta(conn, META_PRICING_SYNCED_AT, str(time.time()))
    set_meta(conn, META_PRICING_ERRORS, json.dumps(result.errors[:5]))
    set_meta(conn, META_PRICING_SOURCES, json.dumps(result.sources))
    conn.commit()
    return {
        "skipped": False,
        "prices": applied_records,
        "models": applied_infos,
        "sources": result.sources,
        "errors": result.errors,
    }


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def _existing_state(conn: sqlite3.Connection) -> dict[str, tuple[float, int, str]]:
    rows = conn.execute(
        "SELECT file_path, file_mtime, file_size, session_uuid FROM parsed_files"
    ).fetchall()
    return {r["file_path"]: (r["file_mtime"], r["file_size"], r["session_uuid"]) for r in rows}


def _delete_session(conn: sqlite3.Connection, session_uuid: str) -> None:
    conn.execute("DELETE FROM events WHERE session_uuid = ?", (session_uuid,))
    conn.execute("DELETE FROM session_context_composition WHERE session_uuid = ?", (session_uuid,))
    conn.execute("DELETE FROM sessions WHERE session_uuid = ?", (session_uuid,))


def write_session(conn: sqlite3.Connection, dfile: DiscoveredFile, parsed: ParsedSession) -> None:
    """Replace one session's rows atomically (caller owns the transaction)."""
    resolved = parsed.resolved_disk_path or decode_encoded_dir(dfile.encoded_path)
    session_uuid = parsed.session_uuid
    _delete_session(conn, session_uuid)

    conn.execute(
        """INSERT INTO sessions (session_uuid, agent_name, source_root, encoded_path,
               resolved_disk_path, llm_gateway, primary_model, title, started_at, ended_at,
               started_date, turn_count, user_turn_count, tool_call_count, input_tokens,
               output_tokens, cache_read_tokens, cache_write_tokens, total_tokens, cost_usd,
               first_file, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            session_uuid,
            dfile.agent_name,
            dfile.source_root,
            dfile.encoded_path,
            resolved,
            parsed.llm_gateway,
            parsed.primary_model,
            parsed.title,
            parsed.started_at,
            parsed.ended_at,
            parsed.started_date,
            parsed.turn_count,
            parsed.user_turn_count,
            parsed.tool_call_count,
            parsed.input_tokens,
            parsed.output_tokens,
            parsed.cache_read_tokens,
            parsed.cache_write_tokens,
            parsed.total_tokens,
            parsed.cost_usd,
            dfile.file_path,
            now(),
        ),
    )

    event_rows = [
        (
            session_uuid,
            e.timestamp,
            e.date_bucket or parsed.started_date,
            e.event_type,
            e.role,
            e.model,
            e.llm_gateway,
            dfile.agent_name,
            resolved,
            e.input_tokens,
            e.output_tokens,
            e.cache_read_tokens,
            e.cache_write_tokens,
            e.cost_usd,
            e.tool_name,
            e.is_error,
            e.args_chars,
            e.result_chars,
            e.duration_ms,
            e.attributed_tokens,
            e.attributed_cost_usd,
            e.cost_source,
        )
        for e in parsed.events
    ]
    if event_rows:
        conn.executemany(
            """INSERT INTO events (session_uuid, timestamp, date_bucket, event_type, role,
                   model, llm_gateway, agent_name, resolved_disk_path, input_tokens,
                   output_tokens, cache_read_tokens, cache_write_tokens, cost_usd, tool_name,
                   is_error, args_chars, result_chars, duration_ms, attributed_tokens,
                   attributed_cost_usd, cost_source)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            event_rows,
        )

    c = parsed.composition
    conn.execute(
        """INSERT INTO session_context_composition (session_uuid, agent_name, model, llm_gateway,
               resolved_disk_path, session_date, max_context_limit, peak_total_tokens,
               peak_prompt_tokens, avg_turn_tokens, avg_prompt_tokens, peak_system_prompt,
               peak_agents_md, peak_injected_context, peak_user_messages, peak_agent_messages,
               peak_tool_calls, peak_tool_outputs, avg_system_prompt, avg_agents_md,
               avg_injected_context, avg_user_messages, avg_agent_messages, avg_tool_calls,
               avg_tool_outputs, peak_tool_outputs_json, avg_tool_outputs_json, turns_with_usage)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            session_uuid,
            dfile.agent_name,
            parsed.primary_model,
            parsed.llm_gateway,
            resolved,
            parsed.started_date,
            c.max_context_limit,
            c.peak_total_tokens,
            c.peak_prompt_tokens,
            c.avg_turn_tokens,
            c.avg_prompt_tokens,
            c.peak.get("system_prompt", 0),
            c.peak.get("agents_md", 0),
            c.peak.get("injected_context", 0),
            c.peak.get("user_messages", 0),
            c.peak.get("agent_messages", 0),
            c.peak.get("tool_calls", 0),
            c.peak.get("tool_outputs", 0),
            c.avg.get("system_prompt", 0.0),
            c.avg.get("agents_md", 0.0),
            c.avg.get("injected_context", 0.0),
            c.avg.get("user_messages", 0.0),
            c.avg.get("agent_messages", 0.0),
            c.avg.get("tool_calls", 0.0),
            c.avg.get("tool_outputs", 0.0),
            json_dump({k: int(v) for k, v in sorted(c.peak_tool_outputs.items(), key=lambda kv: -kv[1])[:24]}),
            json_dump({k: round(float(v), 3) for k, v in sorted(c.avg_tool_outputs.items(), key=lambda kv: -kv[1])[:24]}),
            c.turns_with_usage,
        ),
    )

    conn.execute(
        """INSERT INTO parsed_files (file_path, source_root, agent_name, encoded_path,
               resolved_disk_path, session_uuid, session_date, file_size, file_mtime, parsed_at)
           VALUES (?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(file_path) DO UPDATE SET
               source_root=excluded.source_root, agent_name=excluded.agent_name,
               encoded_path=excluded.encoded_path, resolved_disk_path=excluded.resolved_disk_path,
               session_uuid=excluded.session_uuid, session_date=excluded.session_date,
               file_size=excluded.file_size, file_mtime=excluded.file_mtime,
               parsed_at=excluded.parsed_at""",
        (
            dfile.file_path,
            dfile.source_root,
            dfile.agent_name,
            dfile.encoded_path,
            resolved,
            session_uuid,
            parsed.started_date or dfile.session_date,
            dfile.file_size,
            dfile.file_mtime,
            now(),
        ),
    )


def learn_prices_from_samples(
    conn: sqlite3.Connection,
    samples: dict[str, PriceSample],
    pricing: PricingTable,
) -> int:
    """Recover effective per-Mtok rates from `usage.cost` totals in the logs.

    Components that never appeared (e.g. cache writes) keep the previously known
    rate instead of collapsing to zero.
    """
    records: list[PricingRecord] = []
    for model, s in samples.items():
        if not model or not s.priced:
            continue
        current = pricing.price_for(model)

        def rate(tokens: int, cost: float, fallback: float) -> float:
            if tokens > 0 and cost > 0:
                return cost / tokens * 1_000_000.0
            return fallback

        records.append(
            PricingRecord(
                pattern=model,
                input_per_mtok=rate(s.input_tokens, s.input_cost, current.input_per_mtok),
                output_per_mtok=rate(s.output_tokens, s.output_cost, current.output_per_mtok),
                cache_read_per_mtok=rate(s.cache_read_tokens, s.cache_read_cost,
                                         current.cache_read_per_mtok),
                cache_write_per_mtok=rate(s.cache_write_tokens, s.cache_write_cost,
                                          current.cache_write_per_mtok),
                priority=PRIORITY_LOG_DERIVED,
                note="derived from usage.cost in session logs",
            )
        )
    if records:
        upsert_all(conn, records)
    return len(records)


def has_unpriced_turns(events) -> bool:
    """True when a token-bearing turn could not be matched to any price."""
    return any(
        e.cost_source == SOURCE_UNKNOWN
        and (e.input_tokens + e.output_tokens + e.cache_read_tokens + e.cache_write_tokens) > 0
        for e in events
    )


def sync(
    conn: sqlite3.Connection,
    roots: list[Path],
    *,
    default_context_limit: int = 128_000,
    refresh_catalogs: bool = True,
    force_catalogs: bool = False,
    catalog_urls: tuple[str, ...] | list[str] = DEFAULT_URLS,
    catalog_fetch=None,
    max_file_mb: float = 96.0,
    force: bool = False,
    log=print,
) -> SyncStats:
    """Scan and ingest; re-parse once when the logs taught us a new price."""
    stats = SyncStats()
    run_id = conn.execute(
        "INSERT INTO sync_runs (started_at) VALUES (?)", (stats.started_at,)
    ).lastrowid

    if refresh_catalogs:
        try:
            stats.catalog = refresh_price_catalogs(
                conn, urls=catalog_urls, force=force_catalogs, fetch=catalog_fetch,
            )
        except Exception as exc:  # pragma: no cover - network stack surprises
            stats.catalog = {"errors": [f"{type(exc).__name__}: {exc}"]}

    try:
        stats.catalog["local"] = ingest_model_configs(conn, roots)
    except Exception as exc:  # pragma: no cover
        stats.catalog["local"] = {"error": f"{type(exc).__name__}: {exc}"}

    existing = _existing_state(conn)
    discovered = discover_files(roots)
    stats.scanned = len(discovered)
    seen = {d.file_path for d in discovered}

    def stale_state(d: DiscoveredFile) -> bool:
        prev = existing.get(d.file_path)
        return prev is None or prev[0] != d.file_mtime or prev[1] != d.file_size

    todo = [d for d in discovered if force or stale_state(d)]
    touched: set[str] = set()
    priced_ok: set[str] = set()
    failures: dict[str, str] = {}
    learned_total = 0

    pricing = PricingTable.load(conn)
    batch: list[DiscoveredFile] = todo
    for attempt in range(MAX_PRICE_PASSES):
        if not batch:
            break
        if attempt:
            pricing = PricingTable.load(conn)
        learned: dict[str, PriceSample] = {}
        need_reprice: set[str] = set()
        for dfile in batch:
            touched.add(dfile.file_path)
            try:
                parsed = parse_session_file(
                    dfile.file_path,
                    pricing,
                    fallback_uuid=dfile.session_uuid,
                    fallback_date=dfile.session_date,
                    default_context_limit=default_context_limit,
                    max_file_mb=max_file_mb,
                )
            except Exception as exc:
                failures[dfile.file_path] = f"{type(exc).__name__}: {exc}"
                continue
            try:
                with conn:  # one atomic transaction per session
                    write_session(conn, dfile, parsed)
            except Exception as exc:
                failures[dfile.file_path] = f"write: {type(exc).__name__}: {exc}"
                continue
            failures.pop(dfile.file_path, None)
            priced_ok.add(dfile.file_path)
            for model, sample in parsed.price_samples.items():
                agg = learned.setdefault(model, PriceSample())
                agg.input_tokens += sample.input_tokens
                agg.output_tokens += sample.output_tokens
                agg.cache_read_tokens += sample.cache_read_tokens
                agg.cache_write_tokens += sample.cache_write_tokens
                agg.input_cost += sample.input_cost
                agg.output_cost += sample.output_cost
                agg.cache_read_cost += sample.cache_read_cost
                agg.cache_write_cost += sample.cache_write_cost
            if has_unpriced_turns(parsed.events):
                need_reprice.add(dfile.file_path)

        learned_total += learn_prices_from_samples(conn, learned, pricing)
        if attempt + 1 >= MAX_PRICE_PASSES or not need_reprice or not learned:
            break
        # Prices learned from `usage.cost` only exist after the first pass, so
        # re-parse the files that still hold unpriced turns.
        batch = [d for d in todo if d.file_path in need_reprice]

    stats.ingested = len(priced_ok)
    stats.errors = len(failures)
    stats.error_detail = [f"{path}: {msg}" for path, msg in list(failures.items())[:20]]
    stats.skipped = max(len(discovered) - len(touched), 0)
    stats.catalog["learned"] = learned_total

    stale = [p for p in existing if p not in seen]
    if stale:
        with conn:
            for path in stale:
                uuid = existing[path][2]
                if uuid:
                    _delete_session(conn, uuid)
                conn.execute("DELETE FROM parsed_files WHERE file_path = ?", (path,))
                stats.removed += 1

    stats.duration_s = time.time() - stats.started_at
    conn.execute(
        """UPDATE sync_runs SET finished_at=?, scanned=?, ingested=?, skipped=?, removed=?,
               errors=?, detail=? WHERE id=?""",
        (time.time(), stats.scanned, stats.ingested, stats.skipped, stats.removed,
         stats.errors, json.dumps(stats.as_dict())[:4000], run_id),
    )
    conn.commit()
    try:
        log(
            f"pi-stats: scan={stats.scanned} ingested={stats.ingested} "
            f"skipped={stats.skipped} removed={stats.removed} errors={stats.errors} "
            f"({stats.duration_s:.2f}s)"
        )
    except Exception:  # pragma: no cover
        pass
    return stats
