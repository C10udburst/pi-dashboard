"""Model pricing + metadata lookup — nothing hardcoded.

Prices come from, in priority order:

1. the gateway's own report (`usage.cost.total`), used verbatim at parse time;
2. rates learned from the gateway's own `usage.cost` ratios, replayed onto
   turns it never priced;
3. the agent's own config (`models.json` only — extension-generated routings
   such as `litellm-models.json` are deliberately ignored), i.e. what the
   operator actually pays (0 for self-hosted weights, per-token rates for
   routed ones);
4. live public catalogs (LiteLLM price list, OpenRouter model list) fetched by
   `price_sources.py` and cached in `model_pricing`;
5. nothing — an unpriced model costs 0 and its tokens land in "unpriced tokens"
   so the UI can show cost coverage instead of a fabricated number.

Context window limits come from `model_info`, learned from the same catalogues.
"""

from __future__ import annotations

import fnmatch
import hashlib
import sqlite3
import time
from dataclasses import dataclass

PRIORITY_MANUAL = 100
# pi's own `usage.cost` arithmetic: ground truth for what was actually billed,
# so it outranks a config file that may lag a price change or a promotion.
PRIORITY_LOG_DERIVED = 40
PRIORITY_LOCAL_CONFIG = 30
PRIORITY_OPENROUTER = 20
PRIORITY_LITELLM = 10

SOURCE_PROVIDER = "provider"
SOURCE_CATALOG = "catalog"
SOURCE_UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class Price:
    input_per_mtok: float = 0.0
    output_per_mtok: float = 0.0
    cache_read_per_mtok: float = 0.0
    cache_write_per_mtok: float = 0.0
    pattern: str | None = None
    known: bool = False

    def cost(
        self,
        input_tokens: int,
        output_tokens: int,
        cache_read: int = 0,
        cache_write: int = 0,
    ) -> float:
        return (
            input_tokens * self.input_per_mtok
            + output_tokens * self.output_per_mtok
            + cache_read * self.cache_read_per_mtok
            + cache_write * self.cache_write_per_mtok
        ) / 1_000_000.0


UNKNOWN_PRICE = Price(known=False)


@dataclass(slots=True)
class PricingRecord:
    """One row destined for `model_pricing`, costs in USD per million tokens."""

    pattern: str
    input_per_mtok: float
    output_per_mtok: float
    cache_read_per_mtok: float
    cache_write_per_mtok: float
    priority: int = PRIORITY_LITELLM
    note: str = ""

    def upsert(self) -> tuple[str, tuple]:
        keep = "excluded.priority >= model_pricing.priority"
        sql = f"""INSERT INTO model_pricing (model_pattern, input_cost_per_mtok,
                    output_cost_per_mtok, cache_read_cost_per_mtok,
                    cache_write_cost_per_mtok, priority, note)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(model_pattern) DO UPDATE SET
                    input_cost_per_mtok = CASE WHEN {keep} THEN excluded.input_cost_per_mtok ELSE model_pricing.input_cost_per_mtok END,
                    output_cost_per_mtok = CASE WHEN {keep} THEN excluded.output_cost_per_mtok ELSE model_pricing.output_cost_per_mtok END,
                    cache_read_cost_per_mtok = CASE WHEN {keep} THEN excluded.cache_read_cost_per_mtok ELSE model_pricing.cache_read_cost_per_mtok END,
                    cache_write_cost_per_mtok = CASE WHEN {keep} THEN excluded.cache_write_cost_per_mtok ELSE model_pricing.cache_write_cost_per_mtok END,
                    priority = CASE WHEN {keep} THEN excluded.priority ELSE model_pricing.priority END,
                    note = CASE WHEN {keep} THEN excluded.note ELSE model_pricing.note END"""
        return sql, (
            self.pattern.strip(),
            self.input_per_mtok,
            self.output_per_mtok,
            self.cache_read_per_mtok,
            self.cache_write_per_mtok,
            self.priority,
            self.note[:200],
        )


@dataclass(slots=True)
class ModelInfoRecord:
    """Context window / display metadata for one concrete model id."""

    model_id: str
    context_limit: int | None = None
    max_output: int | None = None
    display_name: str | None = None
    gateway: str | None = None
    note: str = ""

    def upsert(self) -> tuple[str, tuple]:
        sql = """INSERT INTO model_info (model_id, context_limit, max_output, display_name,
                    gateway, note, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(model_id) DO UPDATE SET
                    context_limit = COALESCE(excluded.context_limit, model_info.context_limit),
                    max_output = COALESCE(excluded.max_output, model_info.max_output),
                    display_name = COALESCE(excluded.display_name, model_info.display_name),
                    gateway = COALESCE(excluded.gateway, model_info.gateway),
                    note = excluded.note,
                    updated_at = excluded.updated_at"""
        return sql, (
            self.model_id.strip(),
            self.context_limit,
            self.max_output,
            (self.display_name or None),
            self.gateway,
            self.note[:200],
            time.time(),
        )


def upsert_all(conn: sqlite3.Connection, records: list[PricingRecord],
               infos: list[ModelInfoRecord] | None = None) -> tuple[int, int]:
    for rec in records:
        sql, params = rec.upsert()
        conn.execute(sql, params)
    for info in infos or []:
        sql, params = info.upsert()
        conn.execute(sql, params)
    conn.commit()
    return len(records), len(infos or [])


def pricing_fingerprint(conn: sqlite3.Connection) -> str:
    """Identity of the live price table, to invalidate checkpoints on a price change.

    Rows already in `events` were costed with the table of their own run, so a
    resumed read is only comparable while that table still says the same thing.
    """
    digest = hashlib.sha1()
    for row in conn.execute(
        "SELECT model_pattern, input_cost_per_mtok, output_cost_per_mtok,"
        " cache_read_cost_per_mtok, cache_write_cost_per_mtok, priority"
        " FROM model_pricing ORDER BY model_pattern"
    ):
        digest.update(repr(tuple(row)).encode())
        digest.update(b"\x00")
    return digest.hexdigest()[:16]


def name_variants(key: str) -> list[str]:
    """Provider-prefix / tag strippings used to recover a lookup hit."""
    out: list[str] = []
    if "/" in key:
        out.append(key.split("/", 1)[1])
    if ":" in key:
        out.append(key.split(":", 1)[0])
    if "/" in key and ":" in key:
        out.append(key.split("/", 1)[1].split(":", 1)[0])
    return out


def _bare_index(keys) -> dict[str, str]:
    """Map `provider/model` catalogue ids onto their bare name (last segment).

    Sessions may log the bare id a local gateway serves (`qwen4-35b-a3b`) while
    catalogues key it namespaced (`qwen/qwen4-35b-a3b`); stripping only ever ran
    in the other direction. Fewer path segments win a collision, then alpha.
    """
    out: dict[str, str] = {}
    for key in keys:
        if "/" not in key:
            continue
        bare = key.rsplit("/", 1)[1]
        prev = out.get(bare)
        if prev is None or (key.count("/"), key) < (prev.count("/"), prev):
            out[bare] = key
    return out


class PricingTable:
    """Exact model ids win over fnmatch patterns; longest pattern wins next."""

    def __init__(self, exact: dict[str, Price], patterns: list[tuple[str, Price]],
                 limits: dict[str, int]):
        self.exact = exact
        self.patterns = patterns
        self.limits = limits
        self._bare = _bare_index(exact)
        self._cache: dict[str, Price] = {}

    @classmethod
    def load(cls, conn: sqlite3.Connection) -> "PricingTable":
        exact: dict[str, Price] = {}
        globs: list[tuple[str, Price]] = []
        for r in conn.execute("SELECT * FROM model_pricing").fetchall():
            price = Price(
                input_per_mtok=r["input_cost_per_mtok"],
                output_per_mtok=r["output_cost_per_mtok"],
                cache_read_per_mtok=r["cache_read_cost_per_mtok"],
                cache_write_per_mtok=r["cache_write_cost_per_mtok"],
                pattern=r["model_pattern"],
                known=True,
            )
            key = r["model_pattern"].lower()
            if any(c in r["model_pattern"] for c in "*?["):
                globs.append((key, price))
            elif key not in exact:
                exact[key] = price
        globs.sort(key=lambda p: len(p[0]), reverse=True)
        limits = {
            r["model_id"].lower(): int(r["context_limit"])
            for r in conn.execute(
                "SELECT model_id, context_limit FROM model_info WHERE context_limit IS NOT NULL"
            ).fetchall()
        }
        return cls(exact, globs, limits)

    def price_for(self, model: str | None) -> Price:
        key = (model or "").lower().strip()
        if not key:
            return UNKNOWN_PRICE
        hit = self._cache.get(key)
        if hit is not None:
            return hit
        price = self.exact.get(key)
        if price is None:
            for pattern, cand in self.patterns:  # longest glob first
                if fnmatch.fnmatchcase(key, pattern):
                    price = cand
                    break
        if price is None:
            for variant in name_variants(key):
                price = self.exact.get(variant)
                if price is not None:
                    break
        if price is None:
            namespaced = self._bare.get(key)
            if namespaced:
                price = self.exact[namespaced]
        price = price or UNKNOWN_PRICE
        self._cache[key] = price
        return price

    def context_limit(self, model: str | None, fallback: int = 0) -> int:
        key = (model or "").lower().strip()
        if key:
            limit = self.limits.get(key)
            if limit:
                return int(limit)
            for variant in name_variants(key):
                limit = self.limits.get(variant)
                if limit:
                    return int(limit)
            namespaced = self._bare.get(key)
            if namespaced:
                limit = self.limits.get(namespaced)
                if limit:
                    return int(limit)
        return int(fallback)

    def has_price(self, model: str | None) -> bool:
        return self.price_for(model).known
