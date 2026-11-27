"""Build the dashboard bundle, start the server, open an app window.

`pi-stats-gui` (also `python gui.py` in a checkout) is the quick way to look at
the dashboard: it builds the Astro bundle when one is missing, starts the API and
static server on one port, prints the URL, and — if a Chromium-family browser is
around — opens `--app=<url>` so it looks like a small desktop app rather than
another browser tab.

Everything the server itself takes (`--port`, `--db-path`, `--extra-agent`, …) is
accepted here too and forwarded unchanged.
"""

from __future__ import annotations

import argparse
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .cli import build_parser, settings_from_args
from .config import Settings

# Chromium-family binaries worth an `--app=` window, most specific first.
BROWSERS = [
    "google-chrome",
    "google-chrome-stable",
    "chromium",
    "chromium-browser",
    "brave",
    "brave-browser",
    "brave-browser-stable",
    "microsoft-edge",
    "microsoft-edge-stable",
    "vivaldi",
    "vivaldi-snapshot",
    "opera",
]

# NixOS keeps system programs out of the usual /usr/bin, so look in the places a
# browser actually lands on each platform.
EXTRA_DIRS = [
    "/run/current-system/sw/bin",
    "/usr/local/bin",
    "/usr/bin",
    "/snap/bin",
    "/var/lib/flatpak/exports/bin",
    str(Path.home() / ".local/bin"),
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
]


def find_browsers() -> list[Path]:
    """Installed Chromium-family browsers, de-duplicated, in preference order."""
    found: list[Path] = []
    for name in BROWSERS:
        which = shutil.which(name)
        candidate = Path(which) if which else None
        if candidate is None:
            for directory in EXTRA_DIRS:
                probe = Path(directory) / name
                if probe.is_file() and os.access(probe, os.X_OK):
                    candidate = probe
                    break
        if candidate is not None and candidate not in found:
            found.append(candidate)
    return found


def repo_root() -> Path:
    """The checkout root when running from source, else the installed prefix."""
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "frontend" / "package.json").is_file() and (parent / "backend").is_dir():
            return parent
    return Path.cwd()


def prepare_bundle(static_dir: Path | None, *, rebuild: bool, allow_build: bool = True,
                   log=print) -> Path | None:
    """Find a compiled bundle, building one from source when allowed and needed.

    Returns the directory to serve, or None when nothing is available (the API
    still works, the browser just gets no UI).
    """
    root = repo_root()
    bundle = root / "frontend" / "dist"
    source_tree = (root / "frontend" / "package.json").is_file()

    if static_dir and static_dir.is_dir() and (static_dir / "index.html").is_file():
        log(f"pi-stats-gui: serving existing bundle {static_dir}", flush=True)
        return static_dir

    if not source_tree:
        log("pi-stats-gui: no bundle shipped with this build; the API runs without a UI")
        return None

    if bundle.is_dir() and (bundle / "index.html").is_file() and not rebuild:
        log(f"pi-stats-gui: serving {bundle} (pass --rebuild to compile it again)", flush=True)
        return bundle

    if not allow_build:
        log("pi-stats-gui: --no-build given and nothing compiled yet; API only")
        return None

    npm = shutil.which("npm")
    if npm is None:
        log("pi-stats-gui: npm not found, cannot compile the frontend; API only")
        return None

    frontend = root / "frontend"
    if not (frontend / "node_modules").is_dir():
        log("pi-stats-gui: npm install (first run, may take a while)")
        subprocess.run([npm, "install", "--no-audit", "--no-fund"], cwd=frontend, check=False)
    log("pi-stats-gui: npm run build")
    result = subprocess.run([npm, "run", "build"], cwd=frontend, check=False)
    if result.returncode != 0:
        log("pi-stats-gui: frontend build failed; starting the API anyway")
        return None
    return bundle


def open_browser(url: str, *, browser: str, profile: str | None, log=print) -> bool:
    """Open an app window. Falls back to xdg-open, then to the printed URL."""
    if browser == "none":
        return False

    candidates: list[Path] = []
    if browser not in ("auto", ""):
        explicit = shutil.which(browser) or (browser if Path(browser).is_file() else "")
        if not explicit:
            log(f"pi-stats-gui: browser '{browser}' not found; trying the usual ones")
        else:
            candidates = [Path(explicit)]
    if not candidates:
        candidates = find_browsers()

    if not candidates:
        opener = shutil.which("xdg-open") or shutil.which("open")
        if opener:
            log(f"pi-stats-gui: no Chromium-family browser found, using {opener}")
            subprocess.Popen([opener, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        log("pi-stats-gui: no browser found — open the URL above yourself")
        return False

    argv = [str(candidates[0]), f"--app={url}"]
    if profile:
        argv.append(f"--user-data-dir={profile}")
    try:
        subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as exc:
        log(f"pi-stats-gui: could not start {candidates[0]}: {exc}")
        return False
    log(f"pi-stats-gui: app window opened with {candidates[0].name}")
    return True


def wait_until_healthy(url: str, timeout: float = 180.0) -> bool:
    """Poll /api/health; the first ingest runs before the server answers."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as response:  # noqa: S310 (fixed local URL)
                if response.status == 200:
                    return True
        except (urllib.error.URLError, OSError):
            time.sleep(0.3)
    return False


def banner(url: str, settings: Settings, *, bundle: Path | None, opened: bool) -> None:
    """Print the address and where everything lives; stdout is line-flushed so a
    piped or journalled run shows it immediately."""
    host_roots = ", ".join(str(p) for p in settings.existing_roots) or "none"
    lines = [
        f"  {url}",
        f"  api      {url}/api/docs",
        f"  db       {settings.db_path}",
        f"  roots    {host_roots}",
        f"  ui       {bundle if bundle else 'not built (API only)'}",
        f"  window   {'app window opened' if opened else 'open the URL above in any browser'}",
    ]
    width = max(len(line) for line in lines) + 2
    box = ["", "┌" + "─" * width + "┐"]
    box += ["│ " + line.ljust(width - 2) + " │" for line in lines]
    box += ["└" + "─" * width + "┘", "  Ctrl-C stops the server", ""]
    print("\n".join(box), flush=True)


def gui_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="pi-stats-gui",
        description="Build, serve and open the pi / omp analytics dashboard.",
        epilog="Any other option is passed straight to the server (see: pi-stats --help).",
    )
    p.add_argument("--browser", default="auto",
                   help="browser binary to open with --app= (default: auto-detect, 'none' to skip)")
    p.add_argument("--no-browser", action="store_true", help="start the server without opening a window")
    p.add_argument("--profile", metavar="DIR",
                   help="throwaway --user-data-dir for the browser window (keeps your profile clean)")
    p.add_argument("--rebuild", action="store_true", help="recompile the Astro bundle even if one exists")
    p.add_argument("--no-build", action="store_true",
                   help="never run npm; still serve an existing bundle, built or compiled before")
    p.add_argument("--list-browsers", action="store_true", help="print detected browsers and exit")
    return p


def main(argv: list[str] | None = None) -> int:
    args, server_argv = gui_parser().parse_known_args(argv if argv is not None else sys.argv[1:])

    if args.list_browsers:
        found = find_browsers()
        for path in found:
            print(path)
        if not found:
            print("no Chromium-family browser found", file=sys.stderr)
            return 1
        return 0

    settings: Settings = settings_from_args(build_parser().parse_args(server_argv))

    bundle = prepare_bundle(settings.static_dir, rebuild=args.rebuild,
                            allow_build=not args.no_build)
    if bundle is not None:
        settings.static_dir = Path(bundle)

    # a port of 0 means "whatever is free": pick it now so the URL is real
    port = settings.port
    if port == 0:
        with socket.socket() as probe:
            probe.bind((settings.host if settings.host != "0.0.0.0" else "127.0.0.1", 0))
            port = probe.getsockname()[1]
    settings.port = port

    display_host = "127.0.0.1" if settings.host in ("0.0.0.0", "::", "") else settings.host
    url = f"http://{display_host}:{port}"
    health = f"{url}/api/health"

    print(f"pi-stats-gui: starting {url}  ({settings.describe()})", flush=True)

    want_browser = not args.no_browser and os.environ.get("PI_STATS_NO_BROWSER") != "1"
    if want_browser:
        worker = threading.Thread(
            target=lambda: _serve_then_open(health, url, args),
            name="open-browser",
            daemon=True,
        )
        worker.start()
        opened = True
    else:
        opened = False

    banner(url, settings, bundle=bundle, opened=opened)

    import uvicorn

    from .server import create_app

    try:
        uvicorn.run(create_app(settings), host=settings.host, port=port, log_level="warning")
    except KeyboardInterrupt:  # pragma: no cover - interactive
        print("pi-stats-gui: stopped")
    return 0


def _serve_then_open(health: str, url: str, args: argparse.Namespace) -> None:
    if not wait_until_healthy(health):
        print("pi-stats-gui: the API did not answer in time; opening the window anyway")
    open_browser(url, browser="none" if args.no_browser else args.browser, profile=args.profile)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
