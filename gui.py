#!/usr/bin/env python3
"""Quick launcher: build the bundle, serve it, open an app window.

    python gui.py                      # from a checkout (needs npm for the first build)
    nix run .#gui                      # same thing, bundle already compiled
    python gui.py --port 9000 --extra-agent ~/work/.pi

The logic lives in pi_stats.gui; this file only makes it runnable from the
repository root without installing anything.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "backend"))

from pi_stats.gui import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
