"""Token counting.

Real token totals come from the session logs themselves (`usage.input`,
`usage.cacheRead`, `usage.cacheWrite`, `usage.output`), so the tokenizer here is
only needed to (a) fill gaps when a log has no usage block and (b) split a known
turn total across context categories.  tiktoken is optional: when its BPE data
is unavailable (offline container, no cache) we fall back to a character ratio.
"""

from __future__ import annotations

import os
import re
from functools import lru_cache

FALLBACK_CHARS_PER_TOKEN = 3.6
_WORD_RE = re.compile(r"\w+|[^\w\s]", re.UNICODE)

_cached_state: dict[str, object] = {"tried": False, "encoding": None}


def _try_tiktoken():
    if _cached_state["tried"]:
        return _cached_state["encoding"]
    _cached_state["tried"] = True
    try:  # optional dependency, optional network
        os.environ.setdefault("TIKTOKEN_CACHE_DIR", str(_cache_dir()))
        import tiktoken  # type: ignore

        _cached_state["encoding"] = tiktoken.get_encoding("cl100k_base")
    except Exception:
        _cached_state["encoding"] = None
    return _cached_state["encoding"]


def _cache_dir():
    from pathlib import Path

    base = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    d = base / "pi-stats" / "tiktoken"
    d.mkdir(parents=True, exist_ok=True)
    return d


def tokenizer_backend() -> str:
    return "tiktoken:cl100k_base" if _try_tiktoken() else f"heuristic:{FALLBACK_CHARS_PER_TOKEN}c/tok"


@lru_cache(maxsize=8192)
def count_tokens(text: str) -> int:
    if not text:
        return 0
    enc = _try_tiktoken()
    if enc is not None:
        try:
            return int(len(enc.encode(text, disallowed_special=())))
        except Exception:
            pass
    return estimate_tokens(text)


def estimate_tokens(text: str) -> int:
    """Whitespace/word heuristic: ~1 token per word plus punctuation, ~4 chars/token floor."""
    if not text:
        return 0
    words = len(_WORD_RE.findall(text))
    by_chars = len(text) / FALLBACK_CHARS_PER_TOKEN
    return max(1, int(round(max(words * 1.25, by_chars * 0.9))))


def allocate(total: int, weights: dict[str, float]) -> dict[str, int]:
    """Split `total` tokens over categories proportionally to weights, losslessly.

    Largest-remainder rounding keeps the parts summing exactly to `total` so the
    treemap and the KPI strip never disagree by a token.
    """
    keys = [k for k in weights if weights[k] > 0]
    if total <= 0 or not keys:
        return {}
    total_w = float(sum(weights[k] for k in keys))
    if total_w <= 0:
        return {}
    exact = {k: total * (float(weights[k]) / total_w) for k in keys}
    floors = {k: int(exact[k]) for k in keys}
    remainder = total - sum(floors.values())
    order = sorted(keys, key=lambda k: (exact[k] - floors[k], k), reverse=True)
    for k in order[:remainder]:
        floors[k] += 1
    return {k: v for k, v in floors.items() if v}
