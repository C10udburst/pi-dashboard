"""Live pricing catalogs (LiteLLM price list, OpenRouter model list).

Both sources publish per-token rates; the database stores USD per *million*
tokens, so every value is scaled by 1e6 on the way in.  Failures are non-fatal:
an offline container keeps the rows cached by the last successful sync and
surfaces the error string through the API instead of silently mis-pricing.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from .pricing import (
    PRIORITY_LITELLM,
    PRIORITY_OPENROUTER,
    ModelInfoRecord,
    PricingRecord,
)

LITELLM_CATALOG_URL = (
    "https://raw.githubusercontent.com/BerriAI/litellm/main/"
    "model_prices_and_context_window.json"
)
OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models"
USER_AGENT = "pi-stats/1.0 (+https://github.com/C10udburst/pi-dashboard)"
DEFAULT_URLS: tuple[str, ...] = (LITELLM_CATALOG_URL, OPENROUTER_MODELS_URL)
PER_MTOP = 1_000_000.0


@dataclass(slots=True)
class FetchResult:
    records: list[PricingRecord] = field(default_factory=list)
    infos: list[ModelInfoRecord] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)


def fetch_json(url: str, timeout: float = 20.0) -> object:
    req = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (urls are operator-configured)
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _num(value) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_int(value) -> int | None:
    n = _num(value)
    return int(n) if n and n > 0 else None


def parse_litellm(doc: object) -> tuple[list[PricingRecord], list[ModelInfoRecord]]:
    """`model_prices_and_context_window.json`: per-token rates + max_input_tokens."""
    if not isinstance(doc, dict):
        return [], []
    records: list[PricingRecord] = []
    infos: list[ModelInfoRecord] = []
    for key, entry in doc.items():
        if not isinstance(key, str) or not isinstance(entry, dict):
            continue
        inp = _num(entry.get("input_cost_per_token"))
        outp = _num(entry.get("output_cost_per_token"))
        if inp is None and outp is None:
            continue
        records.append(
            PricingRecord(
                pattern=key,
                input_per_mtok=(inp or 0.0) * PER_MTOP,
                output_per_mtok=(outp or 0.0) * PER_MTOP,
                cache_read_per_mtok=(_num(entry.get("cache_read_input_token_cost")) or 0.0) * PER_MTOP,
                cache_write_per_mtok=(_num(entry.get("cache_creation_input_token_cost")) or 0.0) * PER_MTOP,
                priority=PRIORITY_LITELLM,
                note="litellm catalog",
            )
        )
        limit = _as_int(entry.get("max_input_tokens"))
        if limit and "*" not in key:
            infos.append(
                ModelInfoRecord(
                    model_id=key,
                    context_limit=limit,
                    max_output=_as_int(entry.get("max_output_tokens")),
                    gateway=entry.get("litellm_provider")
                    if isinstance(entry.get("litellm_provider"), str)
                    else None,
                    note="litellm catalog",
                )
            )
    return records, infos


def parse_openrouter(doc: object) -> tuple[list[PricingRecord], list[ModelInfoRecord]]:
    """`/api/v1/models`: ids are stored with and without the `openrouter/` prefix."""
    if not isinstance(doc, dict):
        return [], []
    models = doc.get("data")
    if not isinstance(models, list):
        return [], []
    records: list[PricingRecord] = []
    infos: list[ModelInfoRecord] = []
    for m in models:
        if not isinstance(m, dict):
            continue
        mid = m.get("id")
        pricing = m.get("pricing")
        if not isinstance(mid, str) or not isinstance(pricing, dict):
            continue
        inp = _num(pricing.get("prompt"))
        outp = _num(pricing.get("completion"))
        if inp is None and outp is None:
            continue
        limit = _as_int(m.get("context_length"))
        i_mtok = (inp or 0.0) * PER_MTOP
        o_mtok = (outp or 0.0) * PER_MTOP
        cr = (_num(pricing.get("input_cache_read")) or 0.0) * PER_MTOP
        cw = (_num(pricing.get("input_cache_write")) or 0.0) * PER_MTOP
        for pattern in sorted({f"openrouter/{mid}", mid}):
            records.append(
                PricingRecord(
                    pattern=pattern,
                    input_per_mtok=i_mtok,
                    output_per_mtok=o_mtok,
                    cache_read_per_mtok=cr,
                    cache_write_per_mtok=cw,
                    priority=PRIORITY_OPENROUTER,
                    note="openrouter catalog",
                )
            )
        infos.append(
            ModelInfoRecord(
                model_id=mid,
                context_limit=limit,
                display_name=m.get("name") if isinstance(m.get("name"), str) else None,
                gateway="openrouter",
                note="openrouter catalog",
            )
        )
    return records, infos


def refresh(
    urls: tuple[str, ...] | list[str] = DEFAULT_URLS,
    *,
    timeout: float = 20.0,
    fetch=fetch_json,
) -> FetchResult:
    """Fetch and parse every configured catalog URL, tolerating partial failure."""
    result = FetchResult()
    for url in urls:
        try:
            doc = fetch(url, timeout)
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            result.errors.append(f"{url}: {type(exc).__name__}: {exc}")
            continue
        records, infos = (
            parse_openrouter(doc) if "openrouter" in url else parse_litellm(doc)
        )
        if not records:
            result.errors.append(f"{url}: no parsable price entries")
            continue
        result.records.extend(records)
        result.infos.extend(infos)
        result.sources.append(url)
    return result
