"""FastAPI app: the JSON API and the compiled Astro bundle, one process, one port."""

from __future__ import annotations

import sqlite3
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import __version__
from .config import Settings
from .db import Database
from .model_registry import get_gateway_labels
from .pricing import PRIORITY_MANUAL, PricingRecord, upsert_all
from .query import (
    BUCKET_PATTERN,
    DIMENSIONS,
    SESSION_TABLE_COLUMNS,
    Filters,
    available_filters,
    context_composition,
    dimension_table,
    summary,
    timeseries,
    where,
)
from .scheduler import SyncScheduler, make_sync_job
from .sync import sync

sync_lock = threading.Lock()


def run_sync(app: FastAPI, *, force: bool = False, refresh_catalogs: bool | None = None) -> dict:
    settings: Settings = app.state.settings
    conn: sqlite3.Connection = app.state.conn
    with sync_lock:
        stats = sync(
            conn,
            settings.existing_roots,
            default_context_limit=settings.default_context_limit,
            refresh_catalogs=(settings.refresh_pricing if refresh_catalogs is None
                              else refresh_catalogs),
            catalog_urls=tuple(settings.pricing_urls),
            catalog_fetch=None,
            force=force,
            log=lambda msg: app.state.log.append(msg),
        )
    app.state.last_sync = stats.as_dict()
    return app.state.last_sync


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    conn = Database(settings.db_path)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.log: list[str] = []
        if settings.sync_on_startup:
            run_sync(app)
        scheduler = None
        if settings.poll_interval > 0:
            scheduler = SyncScheduler(make_sync_job(
                conn, settings.existing_roots,
                default_context_limit=settings.default_context_limit,
            ), settings.poll_interval)
            app.state.scheduler_backend = scheduler.start()
        app.state.scheduler = scheduler
        try:
            yield
        finally:
            if scheduler is not None:
                scheduler.shutdown()
            conn.close()

    app = FastAPI(
        title="pi & omp agent analytics",
        version=__version__,
        lifespan=lifespan,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
    )
    app.state.settings = settings
    app.state.conn = conn
    app.state.last_sync: dict[str, Any] = {}
    app.state.log = []
    app.state.scheduler = None

    app.add_middleware(GZipMiddleware, minimum_size=1024)
    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    # ---------------------------------------------------------------- API ----
    @app.get("/api/health")
    def health() -> dict:
        row = conn.execute(
            "SELECT (SELECT COUNT(*) FROM sessions) AS sessions,"
            " (SELECT COUNT(*) FROM events) AS events,"
            " (SELECT COUNT(*) FROM parsed_files) AS files,"
            " (SELECT MAX(parsed_at) FROM parsed_files) AS last_parsed"
        ).fetchone()
        return {
            "status": "ok",
            "version": __version__,
            "roots": [str(p) for p in settings.existing_roots],
            "db_path": str(settings.db_path),
            "static_dir": str(settings.static_dir) if settings.static_dir else None,
            "poll_interval": settings.poll_interval,
            "scheduler": getattr(app.state, "scheduler_backend", None),
            "counts": {k: row[k] for k in row.keys()},
            "last_sync": app.state.last_sync,
        }

    @app.get("/api/filters")
    def filters() -> dict:
        return available_filters(conn)

    @app.get("/api/stats/timeseries")
    def stats_timeseries(
        request: Request,
        metrics: str = Query("tool_calls"),
        bucket: str = Query("day", pattern=BUCKET_PATTERN),
        group_by: str = Query("none"),
        top: int = Query(10, ge=1, le=50),
        start_date: str | None = None,
        end_date: str | None = None,
        agent: str | None = None,
        gateway: str | None = None,
        model: str | None = None,
        path: str | None = None,
    ) -> dict:
        f = Filters.parse(start_date, end_date, agent, gateway, model, path)
        from .query import METRICS

        keys = [m for m in (x.strip() for x in metrics.split(",")) if m]
        if not keys:
            raise HTTPException(422, "metrics is required")
        unknown = [k for k in keys if k not in METRICS]
        if unknown:
            raise HTTPException(422, f"unknown metric(s): {', '.join(unknown)}")
        try:
            return timeseries(conn, f, keys, bucket=bucket, group_by=group_by, top=top)
        except KeyError as exc:
            raise HTTPException(422, f"unknown metric or group: {exc}") from exc

    @app.get("/api/stats/summary")
    def stats_summary(
        metrics: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        agent: str | None = None,
        gateway: str | None = None,
        model: str | None = None,
        path: str | None = None,
    ) -> dict:
        f = Filters.parse(start_date, end_date, agent, gateway, model, path)
        from .query import METRICS

        keys = [m.strip() for m in metrics.split(",")] if metrics else None
        if keys:
            unknown = [k for k in keys if k not in METRICS and not k.startswith("_")]
            if unknown:
                raise HTTPException(422, f"unknown metric(s): {', '.join(unknown)}")
        return summary(conn, f, keys)

    @app.get("/api/stats/context-composition")
    def stats_context(
        mode: str = Query("avg_turn", pattern="^(avg_turn|peak_session)$"),
        include_headroom: bool = True,
        start_date: str | None = None,
        end_date: str | None = None,
        agent: str | None = None,
        gateway: str | None = None,
        model: str | None = None,
        path: str | None = None,
    ) -> dict:
        f = Filters.parse(start_date, end_date, agent, gateway, model, path)
        return context_composition(conn, f, mode=mode, include_headroom=include_headroom)

    @app.get("/api/tables/{dimension}")
    def tables(
        dimension: str,
        sort_by: str = Query("calls"),
        order: str = Query("desc", pattern="^(asc|desc)$"),
        bucket: str = Query("day", pattern=BUCKET_PATTERN),
        limit: int = Query(0, ge=0, le=1000),
        offset: int = Query(0, ge=0),
        start_date: str | None = None,
        end_date: str | None = None,
        agent: str | None = None,
        gateway: str | None = None,
        model: str | None = None,
        path: str | None = None,
    ) -> dict:
        if dimension not in DIMENSIONS:
            raise HTTPException(404, f"unknown dimension '{dimension}';"
                                     f" try {', '.join(sorted(DIMENSIONS))}")
        f = Filters.parse(start_date, end_date, agent, gateway, model, path)
        return dimension_table(conn, dimension, f,
                               sort_by=sort_by, order=order, bucket=bucket,
                               limit=limit or None, offset=offset)

    @app.get("/api/sessions")
    def sessions(
        limit: int = Query(50, ge=1, le=500),
        offset: int = Query(0, ge=0),
        start_date: str | None = None,
        end_date: str | None = None,
        agent: str | None = None,
        gateway: str | None = None,
        model: str | None = None,
        path: str | None = None,
    ) -> dict:
        """Recent sessions, newest first (lightweight drill-down list)."""
        clause, params = where(
            Filters.parse(start_date, end_date, agent, gateway, model, path),
            alias="s",
            columns=SESSION_TABLE_COLUMNS,
        )
        total = conn.execute(
            f"SELECT COUNT(*) AS n FROM sessions s WHERE {clause or '1=1'}", params
        ).fetchone()["n"]
        rows = conn.execute(
            f"""SELECT s.session_uuid, s.agent_name, s.source_root, s.source_label,
                       s.resolved_disk_path,
                       s.llm_gateway, s.primary_model, s.title, s.started_at, s.ended_at,
                       s.turn_count, s.user_turn_count, s.tool_call_count, s.total_tokens,
                       s.cost_usd
                FROM sessions s WHERE {clause or '1=1'}
                ORDER BY s.started_at DESC LIMIT ? OFFSET ?""",
            [*params, limit, offset],
        ).fetchall()
        out = []
        for r in rows:
            row = dict(r)
            row["agent_label"] = (
                f"{row['source_label']}/{row['agent_name']}" if row.get("source_label")
                else row["agent_name"]
            )
            out.append(row)
        return {"total": total, "limit": limit, "offset": offset, "rows": out}

    @app.post("/api/sync")
    def trigger_sync(force: bool = False, refresh_catalogs: bool | None = None) -> dict:
        return run_sync(app, force=force, refresh_catalogs=refresh_catalogs)

    @app.get("/api/pricing")
    def pricing_list(query: str | None = None, limit: int = Query(200, ge=1, le=2000)) -> dict:
        sql = "SELECT * FROM model_pricing"
        params: list = []
        if query:
            sql += " WHERE model_pattern LIKE ?"
            params.append(f"%{query}%")
        sql += " ORDER BY priority DESC, model_pattern LIMIT ?"
        params.append(limit)
        rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
        return {
            "rows": rows,
            "gateway_labels": get_gateway_labels(conn),
            "catalog": _catalog_state(conn),
        }

    @app.put("/api/pricing/{pattern}")
    def pricing_put(pattern: str, payload: dict = Body(...)) -> dict:
        try:
            rec = PricingRecord(
                pattern=pattern,
                input_per_mtok=float(payload.get("input_cost_per_mtok", 0.0)),
                output_per_mtok=float(payload.get("output_cost_per_mtok", 0.0)),
                cache_read_per_mtok=float(payload.get("cache_read_cost_per_mtok", 0.0)),
                cache_write_per_mtok=float(payload.get("cache_write_cost_per_mtok", 0.0)),
                priority=int(payload.get("priority", PRIORITY_MANUAL)),
                note=str(payload.get("note", "manual override")),
            )
        except (TypeError, ValueError) as exc:
            raise HTTPException(422, f"invalid pricing payload: {exc}") from exc
        upsert_all(conn, [rec])
        return {"ok": True, "pattern": pattern}

    @app.delete("/api/pricing/{pattern}")
    def pricing_delete(pattern: str) -> dict:
        cur = conn.execute("DELETE FROM model_pricing WHERE model_pattern = ?", (pattern,))
        conn.commit()
        return {"ok": cur.rowcount > 0, "deleted": cur.rowcount}

    @app.get("/api/pricing/resolved/{model:path}")
    def pricing_resolved(model: str) -> dict:
        from .pricing import PricingTable

        table = PricingTable.load(conn)
        price = table.price_for(model)
        return {
            "model": model,
            "known": price.known,
            "matched_pattern": price.pattern,
            "input_cost_per_mtok": price.input_per_mtok,
            "output_cost_per_mtok": price.output_per_mtok,
            "cache_read_cost_per_mtok": price.cache_read_per_mtok,
            "cache_write_cost_per_mtok": price.cache_write_per_mtok,
            "context_limit": table.context_limit(model, settings.default_context_limit),
        }

    # ------------------------------------------------------ static bundle ----
    static_dir = settings.static_dir
    if static_dir and static_dir.is_dir():
        assets = static_dir / "_astro"
        if assets.is_dir():
            app.mount("/_astro", StaticFiles(directory=str(assets)), name="astro-assets")

        @app.get("/{full_path:path}", include_in_schema=False)
        def spa(full_path: str):
            candidate = (static_dir / full_path).resolve()
            if full_path and candidate.is_file() and str(candidate).startswith(str(static_dir.resolve())):
                return FileResponse(str(candidate))
            for fallback in (f"{full_path}.html", f"{full_path}/index.html"):
                page = (static_dir / fallback).resolve()
                if (page.is_file() and str(page).startswith(str(static_dir.resolve()))):
                    return FileResponse(str(page))
            index = static_dir / "index.html"
            if index.is_file():
                return FileResponse(str(index))
            return JSONResponse({"detail": "frontend bundle not found"}, status_code=404)
    else:
        @app.get("/", include_in_schema=False)
        def root_hint() -> dict:
            return {
                "detail": "no frontend bundle configured",
                "hint": "set PI_STATS_STATIC_DIR to the Astro dist directory",
                "api": ["/api/health", "/api/filters", "/api/stats/timeseries",
                        "/api/stats/summary", "/api/stats/context-composition",
                        "/api/tables/{dimension}", "/api/sync"],
            }

    return app


def _catalog_state(conn: sqlite3.Connection) -> dict:
    """Public shape of the price-catalogue bookkeeping (meta keys stay internal)."""
    import json

    def meta(key: str, fallback):
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        if row is None:
            return fallback
        try:
            return json.loads(row["value"])
        except json.JSONDecodeError:
            return row["value"]

    return {
        "synced_at": meta("pricing_catalog_synced_at", None),
        "sources": meta("pricing_catalog_sources", []),
        "errors": meta("pricing_catalog_errors", []),
        "prices": conn.execute("SELECT COUNT(*) FROM model_pricing").fetchone()[0],
        "models": conn.execute("SELECT COUNT(*) FROM model_info").fetchone()[0],
    }
