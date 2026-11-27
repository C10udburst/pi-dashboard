"""Runtime configuration resolved from CLI flags, then environment, then defaults."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000
DEFAULT_POLL_INTERVAL = 60.0


def _split_paths(raw: str | None) -> list[Path]:
    if not raw:
        return []
    return [Path(p).expanduser() for p in raw.split(os.pathsep) if p.strip()]


def _default_roots() -> list[Path]:
    """`~/.pi` and `~/.omp` when present, otherwise nothing."""
    home = Path.home()
    return [p for p in (home / ".pi", home / ".omp") if p.is_dir()]


def _default_pricing_urls() -> list[str]:
    from .price_sources import DEFAULT_URLS

    return list(DEFAULT_URLS)


def _env_float(name: str, fallback: float) -> float:
    raw = os.environ.get(name)
    if not raw:
        return fallback
    try:
        return float(raw)
    except ValueError:
        return fallback


def _env_int(name: str, fallback: int) -> int:
    raw = os.environ.get(name)
    if not raw:
        return fallback
    try:
        return int(raw)
    except ValueError:
        return fallback


def _env_bool(name: str, fallback: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return fallback
    return raw.strip().lower() not in ("0", "false", "no", "off")


def _env_list(name: str, fallback: tuple[str, ...]) -> list[str]:
    raw = os.environ.get(name)
    if not raw:
        return list(fallback)
    return [p.strip() for p in raw.replace(";", ",").split(",") if p.strip()]


@dataclass(slots=True)
class Settings:
    roots: list[Path] = field(default_factory=_default_roots)
    db_path: Path = field(
        default_factory=lambda: Path(
            os.environ.get("PI_STATS_DB_PATH", "~/.local/share/pi-stats/pi-stats.db")
        ).expanduser()
    )
    static_dir: Path | None = field(
        default_factory=lambda: (
            Path(os.environ["PI_STATS_STATIC_DIR"]).expanduser()
            if os.environ.get("PI_STATS_STATIC_DIR")
            else None
        )
    )
    host: str = field(default_factory=lambda: os.environ.get("PI_STATS_HOST", DEFAULT_HOST))
    port: int = field(default_factory=lambda: _env_int("PI_STATS_PORT", DEFAULT_PORT))
    poll_interval: float = field(
        default_factory=lambda: _env_float("PI_STATS_POLL_INTERVAL", DEFAULT_POLL_INTERVAL)
    )
    default_context_limit: int = field(
        default_factory=lambda: _env_int("PI_STATS_CONTEXT_LIMIT", 128_000)
    )
    refresh_pricing: bool = field(default_factory=lambda: _env_bool("PI_STATS_REFRESH_PRICING", True))
    pricing_urls: list[str] = field(default_factory=lambda: _default_pricing_urls())
    sync_on_startup: bool = field(default_factory=lambda: _env_bool("PI_STATS_SYNC_ON_STARTUP", True))
    cors_origins: list[str] = field(default_factory=lambda: _env_list(
        "PI_STATS_CORS_ORIGINS",
        ("http://localhost:4321", "http://127.0.0.1:4321"),
    ))

    @property
    def existing_roots(self) -> list[Path]:
        return [p for p in self.roots if p.is_dir()]
