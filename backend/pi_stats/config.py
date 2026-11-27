"""Runtime configuration resolved from CLI flags, then environment, then defaults.

Any number of agent homes can be scanned. Explicit ones come from
`--extra-agent` (aliases `--root`, `--pi-dir`, `--omp-dir`) and `PI_STATS_ROOTS`;
the built-in defaults are `/data/.pi` + `/data/.omp` in a container and
`~/.pi` + `~/.omp` otherwise, switchable off with `--no-default-agents` or
`PI_STATS_DEFAULT_AGENTS=0`.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000
DEFAULT_POLL_INTERVAL = 60.0
CONTAINER_DATA_DIR = Path("/data")
CONTAINER_DB_PATH = Path("/db/pi-stats.db")


def _split_paths(raw: str | None) -> list[Path]:
    if not raw:
        return []
    return [Path(p).expanduser() for p in raw.replace(";", os.pathsep).split(os.pathsep) if p.strip()]


def default_agent_homes() -> list[Path]:
    """The homes every pi/omp install writes to, container layout first."""
    if CONTAINER_DATA_DIR.is_dir():
        mounted = [p for p in (CONTAINER_DATA_DIR / ".pi", CONTAINER_DATA_DIR / ".omp") if p.is_dir()]
        return mounted or [CONTAINER_DATA_DIR]
    home = Path.home()
    return [home / ".pi", home / ".omp"]


def resolve_roots(explicit: list[Path | str] | tuple[Path | str, ...] = (),
                  *, include_defaults: bool = True) -> list[Path]:
    """Explicit directories first, then the built-in agent homes.

    Order is preserved and duplicates dropped: a root's basename becomes its
    label in the UI, so the same directory must not appear twice.
    """
    out: list[Path] = []
    for raw in [*explicit, *_split_paths(os.environ.get("PI_STATS_ROOTS"))]:
        path = Path(str(raw)).expanduser()
        if path not in out:
            out.append(path)
    if include_defaults and _env_bool("PI_STATS_DEFAULT_AGENTS", True):
        for path in default_agent_homes():
            if path not in out:
                out.append(path)
    return out


def _default_roots() -> list[Path]:
    return resolve_roots()


def _default_db_path() -> Path:
    raw = os.environ.get("PI_STATS_DB_PATH")
    if raw:
        return Path(raw).expanduser()
    if CONTAINER_DATA_DIR.is_dir() or Path("/db").is_dir():
        return CONTAINER_DB_PATH
    return Path("~/.local/share/pi-stats/pi-stats.db").expanduser()


def _default_static_dir() -> Path | None:
    raw = os.environ.get("PI_STATS_STATIC_DIR")
    if raw:
        return Path(raw).expanduser()
    packaged = Path(__file__).resolve().parent / "frontend"
    return packaged if packaged.is_dir() else None


def _env_float(name: str, fallback: float) -> float:
    try:
        return float(os.environ[name])
    except (KeyError, ValueError):
        return fallback


def _env_int(name: str, fallback: int) -> int:
    try:
        return int(os.environ[name])
    except (KeyError, ValueError):
        return fallback


def _env_bool(name: str, fallback: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return fallback
    return raw.strip().lower() not in ("0", "false", "no", "off")


def _default_pricing_urls() -> list[str]:
    raw = os.environ.get("PI_STATS_PRICING_URLS")
    if raw:
        return [p.strip() for p in raw.replace(";", ",").split(",") if p.strip()]
    from .price_sources import DEFAULT_URLS

    return list(DEFAULT_URLS)


@dataclass(slots=True)
class Settings:
    roots: list[Path] = field(default_factory=_default_roots)
    db_path: Path = field(default_factory=_default_db_path)
    static_dir: Path | None = field(default_factory=_default_static_dir)
    host: str = field(default_factory=lambda: os.environ.get("PI_STATS_HOST", DEFAULT_HOST))
    port: int = field(default_factory=lambda: _env_int("PI_STATS_PORT", DEFAULT_PORT))
    poll_interval: float = field(
        default_factory=lambda: _env_float("PI_STATS_POLL_INTERVAL", DEFAULT_POLL_INTERVAL)
    )
    default_context_limit: int = field(
        default_factory=lambda: _env_int("PI_STATS_CONTEXT_LIMIT", 128_000)
    )
    refresh_pricing: bool = field(default_factory=lambda: _env_bool("PI_STATS_REFRESH_PRICING", True))
    pricing_urls: list[str] = field(default_factory=_default_pricing_urls)
    sync_on_startup: bool = field(default_factory=lambda: _env_bool("PI_STATS_SYNC_ON_STARTUP", True))
    cors_origins: list[str] = field(
        default_factory=lambda: [
            o.strip()
            for o in os.environ.get(
                "PI_STATS_CORS_ORIGINS", "http://localhost:4321,http://127.0.0.1:4321"
            ).split(",")
            if o.strip()
        ]
    )

    @property
    def existing_roots(self) -> list[Path]:
        return [p for p in self.roots if p.is_dir()]

    def describe(self) -> str:
        return (
            f"roots={','.join(str(p) for p in self.existing_roots) or '-'} "
            f"db={self.db_path} static={self.static_dir or '-'} "
            f"poll={self.poll_interval}s pricing={'on' if self.refresh_pricing else 'off'}"
        )
