"""Incremental sync: discovery -> parse -> atomic replace in SQLite.

A file is re-ingested when its mtime or size changed; its rows are then deleted
by `session_uuid` and rewritten inside one transaction, so readers never see a
half-parsed session.

A changed file is normally only *continued*.  Session logs grow at the end, so
`parsed_files` keeps the parser fold plus the byte offset it stopped at; before
reusing it, the bytes below that offset are rehashed and the price table is
checked, and only the lines appended since are read.  A log that was rewritten,
truncated or priced differently is read whole again.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path

from .db import json_dump, now
from .discovery import DiscoveredFile, decode_encoded_dir, discover_files, root_short_label
from .model_registry import ingest_model_configs
from .parser import (
    ParsedSession, PriceSample, ResumeState, load_state, parse_session_file, seal_state,
    tail_proof,
)
from .price_sources import DEFAULT_URLS, FetchResult, refresh
from .pricing import (
    PRIORITY_LOG_DERIVED, SOURCE_UNKNOWN, PricingRecord, PricingTable, pricing_fingerprint,
    upsert_all,
)

META_PRICING_SYNCED_AT = "pricing_catalog_synced_at"
META_PRICING_ERRORS = "pricing_catalog_errors"
META_PRICING_SOURCES = "pricing_catalog_sources"
CATALOG_REFRESH_SECONDS = 6 * 3600
# parse -> learn prices from usage.cost -> re-parse, so costs land in one run
MAX_PRICE_PASSES = 2
# How long a checkpoint may go without its prefix being digested whole.  The
# per-sync tail hash only sees a window; this catches a change further up.
DEEP_VERIFY_SECONDS = 3600.0
READ_CHUNK = 1 << 20


def file_digest(path: str | Path, span: int, chunk: int = READ_CHUNK) -> str:
    """Digest of the first `span` bytes — a full read, so it runs rarely."""
    digest = hashlib.sha256()
    remaining = int(span)
    with Path(path).open("rb") as fh:
        while remaining > 0:
            block = fh.read(min(chunk, remaining))
            if not block:
                break
            digest.update(block)
            remaining -= len(block)
    return digest.hexdigest()[:32]


@dataclass(slots=True)
class SyncStats:
    scanned: int = 0
    ingested: int = 0
    resumed: int = 0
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
            "resumed": self.resumed,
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


@dataclass(slots=True)
class PrevFile:
    """What the last ingest of this path left behind, checkpoint included."""

    mtime: float
    size: int
    session_uuid: str
    offset: int
    tail_hash: str
    pricing: str
    terminated: bool
    fold: str | None
    deep_span: int = 0
    deep_hash: str = ""
    deep_at: float = 0.0


@dataclass(slots=True)
class DeepProof:
    """Digest of the first `span` bytes of a log, and when it was taken.

    `verified` is set for the pass that rechecked it, which is the only pass
    worth re-reading the file to extend the digest in.
    """

    span: int = 0
    digest: str = ""
    at: float = 0.0
    verified: bool = False


@dataclass(slots=True)
class Checkpoint:
    """The `parsed_files` columns that let the next sync continue this log."""

    offset: int = 0
    last_id: str = ""
    tail_hash: str = ""
    pricing: str = ""
    terminated: bool = False
    fold: str | None = None
    deep: DeepProof = field(default_factory=DeepProof)

    def values(self) -> tuple:
        return (
            self.offset, self.last_id, self.tail_hash, self.pricing,
            1 if self.terminated else 0, self.fold,
            self.deep.span, self.deep.digest, self.deep.at,
        )


def _existing_state(conn: sqlite3.Connection) -> dict[str, PrevFile]:
    rows = conn.execute(
        "SELECT file_path, file_mtime, file_size, session_uuid, parse_offset,"
        " parse_tail_hash, parse_pricing, parse_terminated, parse_state,"
        " parse_deep_span, parse_deep_hash, parse_deep_at FROM parsed_files"
    ).fetchall()
    return {
        r["file_path"]: PrevFile(
            mtime=r["file_mtime"],
            size=r["file_size"],
            session_uuid=r["session_uuid"],
            offset=r["parse_offset"] or 0,
            tail_hash=r["parse_tail_hash"] or "",
            pricing=r["parse_pricing"] or "",
            terminated=bool(r["parse_terminated"]),
            fold=r["parse_state"],
            deep_span=r["parse_deep_span"] or 0,
            deep_hash=r["parse_deep_hash"] or "",
            deep_at=r["parse_deep_at"] or 0.0,
        )
        for r in rows
    }


def resumable(
    conn: sqlite3.Connection,
    prev: PrevFile,
    dfile: DiscoveredFile,
    pricing_fp: str,
    *,
    verify_after: float = DEEP_VERIFY_SECONDS,
) -> tuple[ResumeState | None, DeepProof | None]:
    """The stored fold plus the proof it belongs to this file, or (None, None).

    Every check errs towards re-reading the whole log: an offset past the end, a
    half-written last line, a changed tail window, a digest that no longer
    matches further up, a different price table or session rows that are gone.
    """
    if not prev.fold or prev.offset <= 0 or not prev.terminated:
        return None, None
    if prev.pricing != pricing_fp:
        return None, None
    deep = DeepProof(prev.deep_span, prev.deep_hash, prev.deep_at)
    try:
        if Path(dfile.file_path).stat().st_size < prev.offset:
            return None, None
        if tail_proof(dfile.file_path, prev.offset) != prev.tail_hash:
            return None, None
        if deep.digest and time.time() - deep.at >= verify_after:
            if file_digest(dfile.file_path, deep.span) != deep.digest:
                return None, None
            deep.at, deep.verified = time.time(), True
    except OSError:
        return None, None
    state = load_state(prev.fold)
    if state is None:
        return None, None
    uuid = state.session_uuid or dfile.session_uuid
    if uuid != prev.session_uuid:
        return None, None
    # this file must still own the rows to append to — a second log with the same
    # session id takes them over, and appending onto it would double its events
    if not conn.execute(
        "SELECT 1 FROM sessions WHERE session_uuid = ? AND first_file = ?",
        (uuid, dfile.file_path),
    ).fetchone():
        return None, None
    return state, deep


def checkpoint_for(
    parsed: ParsedSession,
    path: str | Path,
    pricing_fp: str,
    deep: DeepProof | None = None,
) -> Checkpoint:
    """Freeze where the parse stopped, so a later sync can pick it up there.

    A full parse baselines the deep digest at the new end; a resumed one keeps
    the digest it was just verified against and only extends it, so reading the
    whole prefix costs once per verification interval, not once per append.
    """
    state = parsed.state
    if state is None:
        return Checkpoint()
    ckpt = Checkpoint(
        offset=state.offset,
        last_id=state.last_id,
        pricing=pricing_fp,
        terminated=bool(state.terminated),
    )
    if not parsed.appended or not deep or not deep.digest:
        ckpt.deep = DeepProof(state.offset, file_digest(path, state.offset), time.time())
    elif deep.verified and state.offset > deep.span:
        # already paid for a prefix read verifying it, so let it cover more file
        ckpt.deep = DeepProof(state.offset, file_digest(path, state.offset), deep.at)
    else:
        ckpt.deep = deep
    ckpt.fold = seal_state(state, path, pricing_fp)
    ckpt.tail_hash = state.tail_hash
    return ckpt


def _delete_session(conn: sqlite3.Connection, session_uuid: str) -> None:
    conn.execute("DELETE FROM events WHERE session_uuid = ?", (session_uuid,))
    conn.execute("DELETE FROM session_context_category WHERE session_uuid = ?", (session_uuid,))
    conn.execute("DELETE FROM session_context_composition WHERE session_uuid = ?", (session_uuid,))
    conn.execute("DELETE FROM sessions WHERE session_uuid = ?", (session_uuid,))


def write_session(
    conn: sqlite3.Connection,
    dfile: DiscoveredFile,
    parsed: ParsedSession,
    checkpoint: Checkpoint | None = None,
) -> None:
    """Write one session's rows (caller owns the transaction).

    A full parse replaces everything under `session_uuid`; a resumed one only
    appends, because the prefix rows are already there and `parsed` describes
    the session as a whole.
    """
    resolved = parsed.resolved_disk_path or decode_encoded_dir(dfile.encoded_path)
    source_label = root_short_label(dfile.source_root)
    session_uuid = parsed.session_uuid
    if parsed.appended:
        # the category split is re-derived for the whole session, not per append
        conn.execute(
            "DELETE FROM session_context_category WHERE session_uuid = ?", (session_uuid,)
        )
    else:
        _delete_session(conn, session_uuid)

    conn.execute(
        """INSERT INTO sessions (session_uuid, agent_name, source_root, source_label,
               encoded_path, resolved_disk_path, llm_gateway, primary_model, title,
               started_at, ended_at, started_date, turn_count, user_turn_count,
               tool_call_count, input_tokens, output_tokens, cache_read_tokens,
               cache_write_tokens, total_tokens, cost_usd, first_file, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(session_uuid) DO UPDATE SET
               agent_name=excluded.agent_name, source_root=excluded.source_root,
               source_label=excluded.source_label, encoded_path=excluded.encoded_path,
               resolved_disk_path=excluded.resolved_disk_path,
               llm_gateway=excluded.llm_gateway, primary_model=excluded.primary_model,
               title=excluded.title, started_at=excluded.started_at,
               ended_at=excluded.ended_at, started_date=excluded.started_date,
               turn_count=excluded.turn_count, user_turn_count=excluded.user_turn_count,
               tool_call_count=excluded.tool_call_count, input_tokens=excluded.input_tokens,
               output_tokens=excluded.output_tokens,
               cache_read_tokens=excluded.cache_read_tokens,
               cache_write_tokens=excluded.cache_write_tokens,
               total_tokens=excluded.total_tokens, cost_usd=excluded.cost_usd,
               first_file=excluded.first_file, updated_at=excluded.updated_at""",
        (
            session_uuid,
            dfile.agent_name,
            dfile.source_root,
            source_label,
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

    # a tool call whose result was logged after the pass that stored it
    for row in parsed.merged_calls:
        conn.execute(
            """UPDATE events SET timestamp=?, result_chars=?, is_error=?, duration_ms=?
               WHERE session_uuid=? AND tool_call_id=?""",
            (row.timestamp, row.result_chars, row.is_error, row.duration_ms,
             session_uuid, row.tool_call_id),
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
            source_label,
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
            e.tool_call_id,
        )
        for e in parsed.events
    ]
    if event_rows:
        conn.executemany(
            """INSERT INTO events (session_uuid, timestamp, date_bucket, event_type, role,
                   model, llm_gateway, agent_name, source_label, resolved_disk_path,
                   input_tokens, output_tokens, cache_read_tokens, cache_write_tokens,
                   cost_usd, tool_name, is_error, args_chars, result_chars, duration_ms,
                   attributed_tokens, attributed_cost_usd, cost_source, tool_call_id)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            event_rows,
        )

    c = parsed.composition
    conn.execute(
        """INSERT INTO session_context_composition (session_uuid, agent_name, source_label,
               model, llm_gateway,
               resolved_disk_path, session_date, max_context_limit, peak_total_tokens,
               peak_prompt_tokens, avg_turn_tokens, avg_prompt_tokens, turns_with_usage)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(session_uuid) DO UPDATE SET
               agent_name=excluded.agent_name, source_label=excluded.source_label,
               model=excluded.model, llm_gateway=excluded.llm_gateway,
               resolved_disk_path=excluded.resolved_disk_path,
               session_date=excluded.session_date,
               max_context_limit=excluded.max_context_limit,
               peak_total_tokens=excluded.peak_total_tokens,
               peak_prompt_tokens=excluded.peak_prompt_tokens,
               avg_turn_tokens=excluded.avg_turn_tokens,
               avg_prompt_tokens=excluded.avg_prompt_tokens,
               turns_with_usage=excluded.turns_with_usage""",
        (
            session_uuid,
            dfile.agent_name,
            source_label,
            parsed.primary_model,
            parsed.llm_gateway,
            resolved,
            parsed.started_date,
            c.max_context_limit,
            c.peak_total_tokens,
            c.peak_prompt_tokens,
            c.avg_turn_tokens,
            c.avg_prompt_tokens,
            c.turns_with_usage,
        ),
    )
    # category paths of any depth: fixed categories, tools/{tool}, tools/mcp/{server}/{tool}
    paths = sorted({*c.peak, *c.avg})
    if paths:
        conn.executemany(
            """INSERT INTO session_context_category (session_uuid, category, peak_tokens, avg_tokens)
               VALUES (?,?,?,?) ON CONFLICT(session_uuid, category) DO UPDATE SET
                   peak_tokens=excluded.peak_tokens, avg_tokens=excluded.avg_tokens""",
            [(session_uuid, path, float(c.peak.get(path, 0)), float(c.avg.get(path, 0.0)))
             for path in paths],
        )

    ckpt = checkpoint or Checkpoint()
    conn.execute(
        """INSERT INTO parsed_files (file_path, source_root, agent_name, encoded_path,
               resolved_disk_path, session_uuid, session_date, file_size, file_mtime,
               parsed_at, parse_offset, parse_last_id, parse_tail_hash, parse_pricing,
               parse_terminated, parse_state, parse_deep_span, parse_deep_hash, parse_deep_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(file_path) DO UPDATE SET
               source_root=excluded.source_root, agent_name=excluded.agent_name,
               encoded_path=excluded.encoded_path, resolved_disk_path=excluded.resolved_disk_path,
               session_uuid=excluded.session_uuid, session_date=excluded.session_date,
               file_size=excluded.file_size, file_mtime=excluded.file_mtime,
               parsed_at=excluded.parsed_at, parse_offset=excluded.parse_offset,
               parse_last_id=excluded.parse_last_id,
               parse_tail_hash=excluded.parse_tail_hash,
               parse_pricing=excluded.parse_pricing,
               parse_terminated=excluded.parse_terminated,
               parse_state=excluded.parse_state,
               parse_deep_span=excluded.parse_deep_span,
               parse_deep_hash=excluded.parse_deep_hash,
               parse_deep_at=excluded.parse_deep_at""",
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
            *ckpt.values(),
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
    deep_verify_seconds: float = DEEP_VERIFY_SECONDS,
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
        return prev is None or prev.mtime != d.file_mtime or prev.size != d.file_size

    todo = [d for d in discovered if force or stale_state(d)]
    touched: set[str] = set()
    priced_ok: set[str] = set()
    failures: dict[str, str] = {}
    learned_total = 0

    def read(dfile: DiscoveredFile, *, allow_resume: bool
             ) -> tuple[ParsedSession, DeepProof | None]:
        """Parse one file, continuing its stored fold where that is safe.

        A read that fails on a resumed fold is retried from byte zero, so a
        checkpoint that stopped matching costs one wasted pass, never a session.
        """
        prev = existing.get(dfile.file_path)
        state, deep = ((None, None) if not prev or not allow_resume
                       else resumable(conn, prev, dfile, pricing_fp,
                                      verify_after=deep_verify_seconds))
        kwargs = dict(
            fallback_uuid=dfile.session_uuid,
            fallback_date=dfile.session_date,
            default_context_limit=default_context_limit,
            max_file_mb=max_file_mb,
        )
        try:
            return (parse_session_file(dfile.file_path, pricing, resume=state, **kwargs),
                    deep)
        except Exception:
            if state is None:
                raise
            # a checkpoint that stopped matching must never lose the session
            return parse_session_file(dfile.file_path, pricing, **kwargs), None

    pricing = PricingTable.load(conn)
    pricing_fp = pricing_fingerprint(conn)
    resumed_paths: set[str] = set()
    batch: list[DiscoveredFile] = todo
    for attempt in range(MAX_PRICE_PASSES):
        if not batch:
            break
        if attempt:
            pricing = PricingTable.load(conn)
            pricing_fp = pricing_fingerprint(conn)
        learned: dict[str, PriceSample] = {}
        need_reprice: set[str] = set()
        for dfile in batch:
            touched.add(dfile.file_path)
            # a re-price pass rewrites whole sessions, so only the first pass resumes
            parsed, deep = read(dfile, allow_resume=attempt == 0 and not force)
            if parsed.appended:
                resumed_paths.add(dfile.file_path)
            try:
                with conn:  # one atomic transaction per session
                    write_session(
                        conn, dfile, parsed,
                        checkpoint_for(parsed, dfile.file_path, pricing_fp, deep),
                    )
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
        # re-parse the files that still hold unpriced turns — and, now that a
        # rate is known, the sessions that were only read from their checkpoint.
        batch = [d for d in todo
                 if d.file_path in need_reprice or d.file_path in resumed_paths]

    stats.resumed = len(resumed_paths)
    stats.ingested = len(priced_ok)
    stats.errors = len(failures)
    stats.error_detail = [f"{path}: {msg}" for path, msg in list(failures.items())[:20]]
    stats.skipped = max(len(discovered) - len(touched), 0)
    stats.catalog["learned"] = learned_total

    stale = [p for p in existing if p not in seen]
    if stale:
        with conn:
            for path in stale:
                uuid = existing[path].session_uuid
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
            f"resumed={stats.resumed} skipped={stats.skipped} "
            f"removed={stats.removed} errors={stats.errors} "
            f"({stats.duration_s:.2f}s)"
        )
    except Exception:  # pragma: no cover
        pass
    return stats
