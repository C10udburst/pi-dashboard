"""Session-file discovery plus encoded-path decoding.

Layout expected under every configured root (``~/.pi``, ``~/.omp``, ...):

    {root}/{agent_name}/sessions/{encoded_cwd}/{ts}_{uuid}.jsonl

`{encoded_cwd}` replaces ``/`` with ``-``, which is lossy (`x2-nixos` and
`x2/nixos` encode identically), so decoding probes the filesystem for the real
directory and only falls back to a naive split.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

UUID_RE = re.compile(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", re.I)
DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")
SESSIONS_DIRNAME = "sessions"
MAX_SEARCH_DEPTH = 4


@dataclass(frozen=True, slots=True)
class DiscoveredFile:
    file_path: str
    source_root: str
    agent_name: str
    encoded_path: str
    session_uuid: str
    session_date: str
    file_size: int
    file_mtime: float


def source_root_label(root: Path) -> str:
    """.pi style label for a root: its basename when dotted, else the full path."""
    name = root.name
    return name if name.startswith(".") else str(root)


def root_short_label(source_root: str) -> str:
    """`/.pi` -> `pi`, `/srv/logs/.omp` -> `omp`: the word used in agent ids.

    Agent names alone collide across roots (`agent` exists under both ~/.pi and
    ~/.omp), so tables key rows as `pi/agent`, `omp/agent`, `pi/web`.
    """
    name = source_root.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    return name.lstrip(".") or name


def find_session_dirs(root: Path) -> list[tuple[str, Path]]:
    """Return (agent_name, sessions dir) pairs found below `root`."""
    out: list[tuple[str, Path]] = []
    seen: set[Path] = set()

    def visit(base: Path, agent: str, depth: int) -> None:
        if depth > MAX_SEARCH_DEPTH:
            return
        candidate = base / SESSIONS_DIRNAME
        if candidate.is_dir() and candidate not in seen:
            seen.add(candidate)
            out.append((agent or "agent", candidate))
        if depth == MAX_SEARCH_DEPTH:
            return
        try:
            children = sorted(p for p in base.iterdir() if p.is_dir() and not p.name.startswith("."))
        except OSError:
            return
        for child in children:
            if child.name == SESSIONS_DIRNAME:
                continue
            visit(child, agent if agent else child.name, depth + 1)

    if (root / SESSIONS_DIRNAME).is_dir():
        out.append(("agent", root / SESSIONS_DIRNAME))
    visit(root, "", 1)
    return sorted(set(out))


def decode_encoded_dir(encoded: str, probe: bool = True, base: Path = Path("/")) -> str:
    """Best-effort `/…` path for a hyphen-encoded directory name.

    Prefers the deepest real directory on disk; falls back to the naive
    `--a-b--` -> `/a/b` reading when nothing exists anymore.
    """
    raw = encoded.strip()
    if not raw:
        return ""
    if raw.startswith("--") and raw.endswith("--") and len(raw) > 4:
        body = raw[2:-2]
        absolute = True
    elif raw.startswith("-"):
        body = raw[1:]
        absolute = True
    else:
        body = raw
        absolute = False
    parts = [p for p in body.split("-") if p != ""]
    if not parts:
        return "/" if absolute else ""

    if absolute:
        naive = "/" + "/".join(parts)
        if not probe:
            return naive
        resolved = _probe(parts, base)
        return resolved or naive
    return "/".join(parts)


def _probe(parts: list[str], base: Path) -> str | None:
    """DFS over segment groupings, longest existing directory name first."""

    def rec(idx: int, current: Path) -> list[str] | None:
        if idx >= len(parts):
            return []
        for take in range(len(parts) - idx, 0, -1):
            name = "-".join(parts[idx : idx + take])
            nxt = current / name
            if not nxt.is_dir():
                continue
            rest = rec(idx + take, nxt)
            if rest is not None:
                return [name, *rest]
        return None

    resolved = rec(0, base)
    if resolved is None:
        return None
    return "/" + "/".join(resolved)


def parse_filename(path: Path) -> tuple[str, str]:
    """Extract (session_uuid, session_date) from `{ts}_{uuid}.jsonl`."""
    stem = path.stem
    uuid = ""
    m = UUID_RE.search(stem)
    if m:
        uuid = m.group(1)
    date = ""
    m = DATE_RE.match(stem) or DATE_RE.search(stem)
    if m:
        date = m.group(1)
    if not uuid:
        uuid = stem.split("_")[-1]
    return uuid, date


def discover_files(roots: list[Path]) -> list[DiscoveredFile]:
    found: list[DiscoveredFile] = []
    for root in roots:
        if not root.is_dir():
            continue
        label = source_root_label(root)
        for agent, sessions_dir in find_session_dirs(root):
            try:
                encoded_dirs = sorted(p for p in sessions_dir.iterdir() if p.is_dir())
            except OSError:
                continue
            for enc_dir in encoded_dirs:
                for f in sorted(enc_dir.glob("*.jsonl")):
                    try:
                        st = f.stat()
                    except OSError:
                        continue
                    uuid, date = parse_filename(f)
                    found.append(
                        DiscoveredFile(
                            file_path=str(f),
                            source_root=label,
                            agent_name=agent,
                            encoded_path=enc_dir.name,
                            session_uuid=uuid,
                            session_date=date,
                            file_size=st.st_size,
                            file_mtime=st.st_mtime,
                        )
                    )
    found.sort(key=lambda d: (d.session_date, d.file_path))
    return found
