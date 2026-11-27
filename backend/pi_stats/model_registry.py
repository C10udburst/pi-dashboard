"""Learn model prices, context windows and gateway names from the agents' config.

Only the agent's own configuration is trusted for statistics (whitelisted fields
— API keys, base URLs and the rest are never touched):

    {root}/{agent}/models.json    providers.{id}.name, models[].{id,name,
                                  contextWindow,maxTokens,cost.*}

`litellm-models.json` is *not* read: an extension generates it from whatever
router it happens to front, so it drifts and says nothing about what the operator
pays. Nothing in the cost or utilisation math may depend on it. Rates for those
models come from the gateway's own `usage.cost` report (learned into
`model_pricing` at `PRIORITY_LOG_DERIVED`) or from the public catalogues.

Cost blocks are USD per million tokens (matches LiteLLM's convention), so a
declared cost becomes a `model_pricing` row at `PRIORITY_LOCAL_CONFIG`; a model
listed without a cost block only contributes its context window and lets the
online catalogs price it.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from .pricing import (
    PRIORITY_LOCAL_CONFIG,
    ModelInfoRecord,
    PricingRecord,
    upsert_all,
)

MODEL_FILES = ("models.json",)
META_GATEWAY_LABELS = "gateway_labels"


def _iter_model_docs(roots: list[Path], files: tuple[str, ...] = MODEL_FILES):
    """Yield (root_label, agent_name, path, parsed doc) for whitelisted configs."""
    for root in roots:
        if not root.is_dir():
            continue
        label = root.name if root.name.startswith(".") else str(root)
        candidates: list[tuple[str, Path]] = [("agent", root / f) for f in files]
        try:
            children = sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith("."))
        except OSError:
            children = []
        for child in children:
            candidates.extend((child.name, child / f) for f in files)
        for agent, path in candidates:
            if not path.is_file():
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
            except (OSError, json.JSONDecodeError):
                continue
            if isinstance(data, dict):
                yield label, agent, path, data


def _cost_block(raw) -> tuple[float, float, float, float] | None:
    """Return (input, output, cache_read, cache_write) per Mtok, or None."""
    if not isinstance(raw, dict):
        return None
    keys_in = ("input", "input_cost_per_mtok", "input_cost_per_token")
    keys_out = ("output", "output_cost_per_mtok", "output_cost_per_token")
    keys_cr = ("cacheRead", "cache_read", "cache_read_input_token_cost")
    keys_cw = ("cacheWrite", "cache_write", "cache_creation_input_token_cost")

    def pick(keys) -> float | None:
        for k in keys:
            if k in raw:
                try:
                    return float(raw[k])
                except (TypeError, ValueError):
                    return None
        return None

    vals = [pick(keys_in), pick(keys_out), pick(keys_cr), pick(keys_cw)]
    if vals[0] is None and vals[1] is None:
        return None
    if any(k.endswith("_per_token") for k in list(raw.keys())):
        vals = [(v * 1_000_000.0 if v is not None else 0.0) for v in vals]
    return tuple(v if v is not None else 0.0 for v in vals)  # type: ignore[return-value]


def _as_int(value) -> int | None:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return int(n) if n > 0 else None


def collect(roots: list[Path]) -> tuple[list[PricingRecord], list[ModelInfoRecord], dict[str, str], dict]:
    """Scan config files; return pricing rows, info rows, gateway labels, stats."""
    records: list[PricingRecord] = []
    infos: list[ModelInfoRecord] = []
    labels: dict[str, str] = {}
    stats = {"files": 0, "models": 0, "priced": 0}

    for label, agent, path, data in _iter_model_docs(roots):
        stats["files"] += 1
        source = f"{label}/{agent}/{path.name}"

        providers = data.get("providers")
        if isinstance(providers, dict):
            for pname, pconf in providers.items():
                if not isinstance(pconf, dict):
                    continue
                display = pconf.get("name")
                if isinstance(display, str) and display.strip():
                    labels[str(pname)] = display.strip()
                models = pconf.get("models")
                if isinstance(models, list):
                    _absorb(models, str(pname), source, records, infos, stats)

        models = data.get("models")
        if isinstance(models, list):
            _absorb(models, None, source, records, infos, stats)

    return records, infos, labels, stats


def _absorb(models: list, provider: str | None, source: str,
            records: list[PricingRecord], infos: list[ModelInfoRecord], stats: dict) -> None:
    for m in models:
        if not isinstance(m, dict):
            continue
        mid = m.get("id") or m.get("name")
        if not isinstance(mid, str) or not mid.strip():
            continue
        mid = mid.strip()
        stats["models"] += 1
        display = m.get("name") if isinstance(m.get("name"), str) else None
        infos.append(
            ModelInfoRecord(
                model_id=mid,
                context_limit=_as_int(m.get("contextWindow") or m.get("maxTokens")),
                max_output=_as_int(m.get("maxTokens")),
                display_name=display[:200] if display else None,
                gateway=provider or (m.get("provider") if isinstance(m.get("provider"), str) else None),
                note=f"from {source}",
            )
        )
        cost = _cost_block(m.get("cost") or m.get("pricing"))
        if cost is not None:
            stats["priced"] += 1
            records.append(
                PricingRecord(
                    pattern=mid,
                    input_per_mtok=cost[0],
                    output_per_mtok=cost[1],
                    cache_read_per_mtok=cost[2],
                    cache_write_per_mtok=cost[3],
                    priority=PRIORITY_LOCAL_CONFIG,
                    note=f"from {source}" + (f" ({provider})" if provider else ""),
                )
            )


def ingest_model_configs(conn: sqlite3.Connection, roots: list[Path]) -> dict:
    """Upsert what the agent configs declare. Returns stats."""
    records, infos, labels, stats = collect(roots)
    upsert_all(conn, records, infos)
    if labels:
        merged = get_gateway_labels(conn)
        merged.update(labels)
        _save_labels(conn, merged)
        conn.commit()
    return stats


def get_gateway_labels(conn: sqlite3.Connection) -> dict[str, str]:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (META_GATEWAY_LABELS,)).fetchone()
    if not row:
        return {}
    try:
        val = json.loads(row["value"])
        return val if isinstance(val, dict) else {}
    except (json.JSONDecodeError, TypeError):
        return {}


def _save_labels(conn: sqlite3.Connection, labels: dict[str, str]) -> None:
    conn.execute(
        "INSERT INTO meta (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (META_GATEWAY_LABELS, json.dumps(labels, sort_keys=True)),
    )
