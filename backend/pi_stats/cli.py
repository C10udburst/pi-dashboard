"""`pi-stats` command line: configure, optionally sync once, then serve."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from . import __version__
from .config import Settings, resolve_roots


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="pi-stats",
        description="Analytics dashboard for pi / omp agent session logs.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("--pi-dir", action="append", default=[], metavar="DIR",
                   help="alias for --extra-agent pointing at a .pi style home (repeatable)")
    p.add_argument("--omp-dir", action="append", default=[], metavar="DIR",
                   help="alias for --extra-agent pointing at an .omp style home (repeatable)")
    p.add_argument("--extra-agent", action="append", default=[], metavar="DIR",
                   help="an additional agent home to scan (repeatable); "
                        "any directory holding {agent}/sessions/{cwd}/*.jsonl")
    p.add_argument("--agent-dir", action="append", default=[], metavar="DIR",
                   help="alias of --extra-agent")
    p.add_argument("--no-default-agents", action="store_true",
                   help="skip the built-in ~/.pi and ~/.omp homes; scan only what is passed in")
    p.add_argument("--root", action="append", default=[], metavar="DIR",
                   help="any directory containing {agent}/sessions/{path}/*.jsonl (repeatable)")
    p.add_argument("--db-path", metavar="FILE", help="SQLite database path")
    p.add_argument("--static-dir", metavar="DIR",
                   help="Astro build output to serve at / (same port as the API)")
    p.add_argument("--host", help="bind address (default 127.0.0.1, or PI_STATS_HOST)")
    p.add_argument("--port", type=int, help="bind port (default 8000, or PI_STATS_PORT)")
    p.add_argument("--poll-interval", type=float, metavar="SECONDS",
                   help="0 disables background polling")
    p.add_argument("--context-limit", type=int, metavar="TOKENS",
                   help="fallback context window for models no catalogue knows")
    p.add_argument("--pricing-url", action="append", default=[], metavar="URL",
                   help="override the public price catalogues (repeatable)")
    p.add_argument("--no-pricing-refresh", action="store_true",
                   help="never contact the price catalogues (offline mode)")
    p.add_argument("--no-sync-on-startup", action="store_true",
                   help="serve immediately and wait for the first poll / POST /api/sync")
    p.add_argument("--cors-origin", action="append", default=[], metavar="ORIGIN",
                   help="extra CORS origin, e.g. the Astro dev server (repeatable)")
    p.add_argument("--sync-only", action="store_true",
                   help="run one ingest pass, print stats and exit")
    p.add_argument("--reparse", action="store_true",
                   help="with --sync-only, re-ingest every file regardless of mtime")
    p.add_argument("--log-level", default="info",
                   choices=["debug", "info", "warning", "error"])
    p.add_argument("--version", action="version", version=f"pi-stats {__version__}")
    return p


def settings_from_args(args: argparse.Namespace) -> Settings:
    s = Settings()
    explicit = [*args.extra_agent, *args.agent_dir, *args.root, *args.pi_dir, *args.omp_dir]
    if explicit or args.no_default_agents:
        s.roots = resolve_roots(explicit, include_defaults=not args.no_default_agents)
    if args.db_path:
        s.db_path = Path(args.db_path).expanduser()
    if args.static_dir:
        s.static_dir = Path(args.static_dir).expanduser()
    if args.host:
        s.host = args.host
    if args.port:
        s.port = args.port
    if args.poll_interval is not None:
        s.poll_interval = max(args.poll_interval, 0.0)
    if args.context_limit:
        s.default_context_limit = args.context_limit
    if args.pricing_url:
        s.pricing_urls = args.pricing_url
    if args.no_pricing_refresh:
        s.refresh_pricing = False
    if args.no_sync_on_startup:
        s.sync_on_startup = False
    if args.cors_origin:
        s.cors_origins = [*s.cors_origins, *args.cors_origin]
    return s


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    settings = settings_from_args(args)
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper()),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    log = logging.getLogger("pi_stats")

    if not settings.existing_roots:
        log.warning(
            "no session roots found (looked at: %s); pass --extra-agent DIR, or --no-default-agents "
            "with explicit roots",
            ", ".join(str(p) for p in settings.roots) or "nothing",
        )
    log.info("roots: %s", ", ".join(str(p) for p in settings.existing_roots) or "-")
    log.info("database: %s", settings.db_path)

    if args.sync_only:
        from .db import bootstrap
        from .sync import sync

        conn = bootstrap(settings.db_path)
        stats = sync(
            conn,
            settings.existing_roots,
            default_context_limit=settings.default_context_limit,
            refresh_catalogs=settings.refresh_pricing,
            catalog_urls=tuple(settings.pricing_urls),
            force=args.reparse,
        )
        import json

        print(json.dumps(stats.as_dict(), indent=2))
        return 1 if stats.errors and not stats.ingested else 0

    import uvicorn

    from .server import create_app

    app = create_app(settings)
    log.info("serving on http://%s:%d (API docs at /api/docs)", settings.host, settings.port)
    if settings.static_dir:
        log.info("frontend bundle: %s", settings.static_dir)
    uvicorn.run(app, host=settings.host, port=settings.port, log_level=args.log_level)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
