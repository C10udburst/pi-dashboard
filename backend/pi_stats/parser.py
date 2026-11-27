"""JSONL session parsing: events, context replay and context composition.

Every assistant message carries the authoritative token usage of the request
that produced it.  To learn *what filled* that request we replay the session in
order, keeping an ordered bag of context items (system prompt sections, user
text, agent text, tool args, tool results) with compaction and context-edit
semantics applied, then split the known prompt-token total over those items by
character weight.  Totals therefore stay exact; only the split is modelled.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from .db import CATEGORIES
from .pricing import SOURCE_CATALOG, SOURCE_PROVIDER, SOURCE_UNKNOWN, PricingTable
from .tokenizer import allocate

# Which context category a system-prompt section belongs to.
SECTION_CATEGORY = {
    "preamble": "system_prompt",
    "tools": "system_prompt",
    "rules": "system_prompt",
    "docs": "system_prompt",
    "cwd": "system_prompt",
    "mcp_servers": "system_prompt",
    "project_context": "agents_md",
}
# Compaction rewrites the transcript but never the system prompt / project rules.
PINNED_CATEGORIES = frozenset({"system_prompt", "agents_md"})
MCP_TOOL_PREFIX = "mcp__"


def tool_category(name: str | None) -> str:
    """Context path for a tool call: `tools/{tool}`, MCP calls nested deeper.

    Paths are `/`-separated so the dashboard can build a tree:
    `tools/mcp/organizeer/list_tasks`. Call and output chars land on the same
    node, so a tool's footprint is the whole conversation cost of using it.
    """
    raw = (name or "unknown").strip() or "unknown"
    if raw.startswith(MCP_TOOL_PREFIX):
        parts = [p for p in raw[len(MCP_TOOL_PREFIX):].split("__") if p]
        provider = parts[0] if parts else "unknown"
        tool = parts[1] if len(parts) > 1 else "call"
        return f"tools/mcp/{_slug(provider)}/{_slug(tool)}"
    if raw.startswith("mcp:") or raw.startswith("mcp/"):
        parts = [p for p in raw[4:].replace(":", "/").split("/") if p]
        provider = parts[0] if parts else "unknown"
        tool = parts[1] if len(parts) > 1 else "call"
        return f"tools/mcp/{_slug(provider)}/{_slug(tool)}"
    return f"tools/{_slug(raw)}"


def _slug(value: str) -> str:
    """Keep a tool name usable as one path segment."""
    return value.replace("/", "-").replace("__", "-").strip() or "unknown"


def iso_to_utc(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        s = ts.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def date_bucket(ts: str | None, fallback: str = "") -> str:
    dt = iso_to_utc(ts)
    return dt.strftime("%Y-%m-%d") if dt else (fallback or "")


@dataclass(slots=True)
class CtxItem:
    entry_id: str | None
    category: str
    chars: int
    tool: str | None = None
    section: str | None = None  # system-prompt sections are replaced, never appended


@dataclass(slots=True)
class EventRow:
    timestamp: str
    date_bucket: str
    event_type: str
    role: str | None = None
    model: str | None = None
    llm_gateway: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float = 0.0
    tool_name: str | None = None
    is_error: int | None = None
    args_chars: int = 0
    result_chars: int = 0
    duration_ms: int = 0
    attributed_tokens: int = 0
    attributed_cost_usd: float = 0.0
    cost_source: str = SOURCE_UNKNOWN


@dataclass(slots=True)
class Composition:
    max_context_limit: int = 0
    peak_total_tokens: int = 0
    peak_prompt_tokens: int = 0
    avg_turn_tokens: float = 0.0
    avg_prompt_tokens: float = 0.0
    peak: dict[str, int] = field(default_factory=dict)
    avg: dict[str, float] = field(default_factory=dict)
    peak_tool_outputs: dict[str, int] = field(default_factory=dict)
    avg_tool_outputs: dict[str, float] = field(default_factory=dict)
    turns_with_usage: int = 0


@dataclass(slots=True)
class PriceSample:
    """Tokens + gateway-computed cost of one model inside a session.

    pi already multiplies its own price table into `usage.cost`, so a session
    that has any non-zero cost lets us recover the effective per-Mtok rate.
    """

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    input_cost: float = 0.0
    output_cost: float = 0.0
    cache_read_cost: float = 0.0
    cache_write_cost: float = 0.0

    @property
    def priced(self) -> bool:
        return (self.input_cost + self.output_cost + self.cache_read_cost
                + self.cache_write_cost) > 0


@dataclass(slots=True)
class ParsedSession:
    session_uuid: str
    started_at: str | None
    ended_at: str | None
    started_date: str
    resolved_disk_path: str
    primary_model: str | None
    llm_gateway: str | None
    title: str | None
    turn_count: int
    user_turn_count: int
    tool_call_count: int
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    total_tokens: int
    cost_usd: float
    events: list[EventRow]
    composition: Composition
    price_samples: dict[str, PriceSample] = field(default_factory=dict)
    parse_errors: int = 0


def _blocks(content: Any) -> list[dict]:
    if isinstance(content, list):
        return [b for b in content if isinstance(b, dict)]
    return []


def _text_of(content: Any) -> tuple[int, int]:
    """(text_chars, image_blocks) for message content."""
    if isinstance(content, str):
        return len(content), 0
    chars = 0
    images = 0
    for b in _blocks(content):
        t = b.get("type")
        if t == "text":
            chars += len(b.get("text") or "")
        elif t == "image":
            images += 1
        elif t == "thinking":
            chars += len(b.get("thinking") or "")
    return chars, images


def _args_chars(block: dict) -> int:
    args = block.get("arguments")
    if args is None:
        return 0
    if isinstance(args, str):
        return len(args)
    try:
        return len(json.dumps(args, separators=(",", ":"), ensure_ascii=False))
    except (TypeError, ValueError):
        return len(str(args))


class ContextReplay:
    """Ordered context bag with pi's compaction / context-edit semantics."""

    def __init__(self) -> None:
        self.items: list[CtxItem] = []

    def append(self, item: CtxItem) -> None:
        self.items.append(item)

    def replace_section(self, section: str, item: CtxItem) -> None:
        """Keep exactly one item per named system-prompt section."""
        self.items = [i for i in self.items if i.section != section]
        self.items.append(item)

    def drop(self, target_id: str) -> None:
        self.items = [i for i in self.items if i.entry_id != target_id]

    def compact(self, summary_chars: int, first_kept_id: str | None) -> None:
        """Collapse history to summary + kept tail; the system prompt survives."""
        idx = -1
        if first_kept_id:
            for i, item in enumerate(self.items):
                if item.entry_id == first_kept_id:
                    idx = i
                    break
        pinned = [i for i in self.items if i.category in PINNED_CATEGORIES]
        tail = self.items[idx:] if idx >= 0 else []
        kept = [i for i in tail if i.category not in PINNED_CATEGORIES] + pinned
        summary: list[CtxItem] = []
        if summary_chars > 0:
            summary.append(CtxItem(entry_id=None, category="injected_context", chars=summary_chars))
        self.items = [*summary, *kept]

    def weights(self) -> dict[str, float]:
        w: dict[str, float] = {}
        for i in self.items:
            w[i.category] = w.get(i.category, 0.0) + max(i.chars, 0)
        return w

    def tool_weights(self) -> dict[str, float]:
        """Output volume per tool, used to attribute a turn's tokens to its calls."""
        w: dict[str, float] = {}
        for i in self.items:
            if i.tool:
                w[i.tool] = w.get(i.tool, 0.0) + max(i.chars, 0)
        return w


def _iter_lines(path: Path) -> Iterable[tuple[int, str]]:
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for n, line in enumerate(fh, 1):
            line = line.strip()
            if line:
                yield n, line


def parse_session_file(
    path: Path | str,
    pricing: PricingTable,
    *,
    fallback_uuid: str = "",
    fallback_date: str = "",
    default_context_limit: int = 128_000,
    max_file_mb: float = 96.0,
) -> ParsedSession:
    path = Path(path)
    if path.stat().st_size > max_file_mb * 1024 * 1024:
        raise ValueError(f"{path} is larger than {max_file_mb} MB")

    replay = ContextReplay()
    events: list[EventRow] = []

    session_uuid = fallback_uuid
    header_cwd: str | None = None
    session_started: str | None = None
    title: str | None = None
    current_model: str | None = None
    current_gateway: str | None = None
    last_ts: str | None = None
    parse_errors = 0

    turn_count = 0
    user_turn_count = 0
    tool_call_count = 0
    tot_in = tot_out = tot_cr = tot_cw = 0
    tot_cost = 0.0
    model_tokens: dict[str, int] = {}
    gateway_tokens: dict[str, int] = {}

    # composition accumulators
    turn_prompts: list[int] = []
    turn_totals: list[int] = []
    per_turn_alloc: list[dict[str, int]] = []
    per_turn_tools: list[dict[str, int]] = []
    best_prompt = -1
    best_alloc: dict[str, int] = {}
    best_tools: dict[str, int] = {}
    best_total = 0

    pending_calls: dict[str, tuple[int, EventRow]] = {}  # toolCallId -> (turn index, row)
    samples: dict[str, PriceSample] = {}

    for _, line in _iter_lines(path):
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            parse_errors += 1
            continue
        if not isinstance(obj, dict):
            continue

        etype = obj.get("type")
        ts = obj.get("timestamp")
        entry_id = obj.get("id")
        if ts:
            last_ts = ts

        if etype == "session":
            session_uuid = obj.get("id") or session_uuid
            header_cwd = obj.get("cwd") or header_cwd
            session_started = ts or session_started
            continue

        if etype == "model_change":
            current_model = obj.get("modelId") or current_model
            current_gateway = obj.get("provider") or current_gateway
            continue

        if etype == "session_info":
            name = obj.get("name")
            if name:
                title = str(name)[:300]
            continue

        if etype == "compaction":
            summary = obj.get("summary") or ""
            replay.compact(len(summary) if isinstance(summary, str) else 0, obj.get("firstKeptEntryId"))
            usage = obj.get("usage") if isinstance(obj.get("usage"), dict) else None
            if usage:
                row = _usage_event(ts, "compaction", current_model, current_gateway,
                                   usage, pricing)
                if row:
                    events.append(row)
                    tot_in += row.input_tokens
                    tot_out += row.output_tokens
                    tot_cr += row.cache_read_tokens
                    tot_cw += row.cache_write_tokens
                    tot_cost += row.cost_usd
                    if row.model:
                        model_tokens[row.model] = model_tokens.get(row.model, 0) + (
                            row.input_tokens + row.output_tokens + row.cache_read_tokens
                            + row.cache_write_tokens)
                        if row.llm_gateway:
                            gateway_tokens[row.llm_gateway] = gateway_tokens.get(
                                row.llm_gateway, 0) + row.input_tokens + row.output_tokens
            continue

        if etype == "context_edit":
            target = obj.get("targetId")
            if target:
                if obj.get("replacement") in (None, ""):
                    replay.drop(target)
                else:
                    replay.drop(target)
                    replay.append(
                        CtxItem(entry_id=target, category="injected_context",
                                chars=len(str(obj.get("replacement"))))
                    )
            continue

        if etype != "message":
            continue

        msg = obj.get("message")
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        bucket = date_bucket(ts, fallback_date)

        if role == "system":
            sections = msg.get("sections")
            if isinstance(sections, dict) and sections:
                for section, text in sections.items():
                    category = SECTION_CATEGORY.get(section, "system_prompt")
                    chars = len(text) if isinstance(text, str) else 0
                    if chars == 0:
                        continue
                    replay.replace_section(
                        section, CtxItem(entry_id, category, chars, section=section)
                    )
            else:
                chars, images = _text_of(msg.get("content"))
                if chars or images:
                    replay.append(CtxItem(entry_id, "injected_context", chars + images * 1600))
            events.append(EventRow(timestamp=ts or "", date_bucket=bucket, event_type="message",
                                   role="system", model=current_model, llm_gateway=current_gateway))
            continue

        if role == "user":
            chars, images = _text_of(msg.get("content"))
            replay.append(CtxItem(entry_id, "user_messages", chars + images * 1600))
            user_turn_count += 1
            events.append(EventRow(timestamp=ts or "", date_bucket=bucket, event_type="message",
                                   role="user", model=current_model, llm_gateway=current_gateway))
            continue

        if role == "assistant":
            turn_count += 1
            model = msg.get("model") or current_model
            gateway = msg.get("provider") or current_gateway
            current_model, current_gateway = model, gateway

            agent_chars = 0
            call_chars = 0
            calls: list[tuple[str, str, int]] = []
            for b in _blocks(msg.get("content")):
                btype = b.get("type")
                if btype == "toolCall":
                    n = _args_chars(b)
                    call_chars += n
                    name = b.get("name") or "unknown"
                    calls.append((str(b.get("id") or f"{entry_id}-{len(calls)}"), name, n))
                elif btype == "text":
                    agent_chars += len(b.get("text") or "") + len(b.get("thoughtSignature") or "")
                elif btype == "thinking":
                    agent_chars += len(b.get("thinking") or "") + len(b.get("thinkingSignature") or "")

            if agent_chars:
                replay.append(CtxItem(entry_id, "agent_messages", agent_chars))
            for _cid, cname, cn in calls:
                if cn:
                    replay.append(CtxItem(entry_id, tool_category(cname), cn, tool=cname))

            usage = msg.get("usage") if isinstance(msg.get("usage"), dict) else {}
            inp = int(usage.get("input") or 0)
            out = int(usage.get("output") or 0)
            cr = int(usage.get("cacheRead") or 0)
            cw = int(usage.get("cacheWrite") or 0)
            prompt_tokens = inp + cr + cw
            reported = usage.get("cost") if isinstance(usage.get("cost"), dict) else {}
            try:
                reported_total = float(reported.get("total") or 0.0)
            except (TypeError, ValueError):
                reported_total = 0.0
            price = pricing.price_for(model)
            if reported_total > 0:
                cost, cost_source = reported_total, SOURCE_PROVIDER
                sample = samples.setdefault(model or "?", PriceSample())
                sample.input_tokens += inp
                sample.output_tokens += out
                sample.cache_read_tokens += cr
                sample.cache_write_tokens += cw
                for key, attr in (("input", "input_cost"), ("output", "output_cost"),
                                  ("cacheRead", "cache_read_cost"), ("cacheWrite", "cache_write_cost")):
                    try:
                        setattr(sample, attr, getattr(sample, attr) + float(reported.get(key) or 0.0))
                    except (TypeError, ValueError):
                        pass
            elif price.known:
                cost, cost_source = price.cost(inp, out, cr, cw), SOURCE_CATALOG
            else:
                cost, cost_source = 0.0, SOURCE_UNKNOWN
            total_tokens = int(usage.get("totalTokens") or (prompt_tokens + out))

            tot_in += inp
            tot_out += out
            tot_cr += cr
            tot_cw += cw
            tot_cost += cost
            if model:
                model_tokens[model] = model_tokens.get(model, 0) + total_tokens
            if gateway:
                gateway_tokens[gateway] = gateway_tokens.get(gateway, 0) + total_tokens

            events.append(
                EventRow(
                    timestamp=ts or "",
                    date_bucket=bucket,
                    event_type="message",
                    role="assistant",
                    model=model,
                    llm_gateway=gateway,
                    input_tokens=inp,
                    output_tokens=out,
                    cache_read_tokens=cr,
                    cache_write_tokens=cw,
                    cost_usd=cost,
                    cost_source=cost_source,
                    is_error=1 if msg.get("errorMessage") else 0,
                    duration_ms=int(msg.get("durationMs") or 0),
                )
            )

            if prompt_tokens > 0:
                weights = replay.weights()
                alloc = allocate(prompt_tokens, weights)
                per_turn_alloc.append(alloc)
                per_turn_tools.append(allocate(prompt_tokens, replay.tool_weights()))
                turn_prompts.append(prompt_tokens)
                turn_totals.append(total_tokens)
                if prompt_tokens > best_prompt:
                    best_prompt = prompt_tokens
                    best_alloc = alloc
                    best_tools = per_turn_tools[-1]
                    best_total = total_tokens

            # One merged tool_call row per invocation; the originating turn's
            # tokens/cost are split across its calls by argument size.
            if calls:
                tool_call_count += len(calls)
                weights = {cid: float(n) for cid, _n, n in calls}
                if sum(weights.values()) <= 0:
                    weights = {cid: 1.0 for cid, _n, _c in calls}
                tok_split = allocate(total_tokens, weights)
                cost_split = _split_float(cost, weights)
                for cid, name, nargs in calls:
                    row = EventRow(
                        timestamp=ts or "",
                        date_bucket=bucket,
                        event_type="tool_call",
                        role="assistant",
                        model=model,
                        llm_gateway=gateway,
                        tool_name=name,
                        args_chars=nargs,
                        attributed_tokens=tok_split.get(cid, 0),
                        attributed_cost_usd=cost_split.get(cid, 0.0),
                        cost_source=cost_source,
                    )
                    pending_calls[cid] = (len(events), row)
                    events.append(row)
            continue

        if role == "toolResult":
            chars, images = _text_of(msg.get("content"))
            name = msg.get("toolName") or "unknown"
            total_chars = chars + images * 1600
            replay.append(CtxItem(entry_id, tool_category(name), total_chars, tool=name))
            cid = str(msg.get("toolCallId") or "")
            holder = pending_calls.pop(cid, None)
            if holder is not None:
                idx, row = holder
                row.result_chars = total_chars
                row.is_error = 1 if msg.get("isError") else 0
                row.duration_ms = int(msg.get("durationMs") or 0)
                row.timestamp = row.timestamp or ts or ""
            else:
                events.append(
                    EventRow(
                        timestamp=ts or "",
                        date_bucket=bucket,
                        event_type="tool_call",
                        role="tool",
                        tool_name=name,
                        result_chars=total_chars,
                        is_error=1 if msg.get("isError") else 0,
                        duration_ms=int(msg.get("durationMs") or 0),
                    )
                )
            continue

    primary_model = primary_of(model_tokens) or current_model
    composition = _build_composition(
        turn_prompts=turn_prompts,
        turn_totals=turn_totals,
        per_turn_alloc=per_turn_alloc,
        per_turn_tools=per_turn_tools,
        best_prompt=best_prompt,
        best_total=best_total,
        best_alloc=best_alloc,
        best_tools=best_tools,
        context_limit=pricing.context_limit(primary_model, default_context_limit),
    )
    events.sort(key=lambda e: (e.timestamp or "", 0 if e.event_type == "message" else 1))

    return ParsedSession(
        session_uuid=session_uuid or path.stem,
        started_at=session_started,
        ended_at=last_ts,
        started_date=date_bucket(session_started, fallback_date),
        resolved_disk_path=header_cwd or "",
        primary_model=primary_model,
        llm_gateway=primary_of(gateway_tokens) or current_gateway,
        title=title,
        turn_count=turn_count,
        user_turn_count=user_turn_count,
        tool_call_count=tool_call_count,
        input_tokens=tot_in,
        output_tokens=tot_out,
        cache_read_tokens=tot_cr,
        cache_write_tokens=tot_cw,
        total_tokens=tot_in + tot_out + tot_cr + tot_cw,
        cost_usd=tot_cost,
        events=events,
        composition=composition,
        price_samples=samples,
        parse_errors=parse_errors,
    )


def _usage_event(ts, kind, model, gateway, usage: dict, pricing: PricingTable) -> EventRow | None:
    inp = int(usage.get("input") or 0)
    out = int(usage.get("output") or 0)
    cr = int(usage.get("cacheRead") or 0)
    cw = int(usage.get("cacheWrite") or 0)
    if not (inp or out or cr or cw):
        return None
    reported = usage.get("cost") if isinstance(usage.get("cost"), dict) else {}
    try:
        total = float(reported.get("total") or 0.0)
    except (TypeError, ValueError):
        total = 0.0
    price = pricing.price_for(model)
    if total > 0:
        cost, source = total, SOURCE_PROVIDER
    elif price.known:
        cost, source = price.cost(inp, out, cr, cw), SOURCE_CATALOG
    else:
        cost, source = 0.0, SOURCE_UNKNOWN
    return EventRow(
        timestamp=ts or "",
        date_bucket=date_bucket(ts),
        event_type="message",
        role=kind,
        model=model,
        llm_gateway=gateway,
        input_tokens=inp,
        output_tokens=out,
        cache_read_tokens=cr,
        cache_write_tokens=cw,
        cost_usd=cost,
        cost_source=source,
    )


def primary_of(counts: dict[str, int]) -> str | None:
    if not counts:
        return None
    return max(counts.items(), key=lambda kv: kv[1])[0]


def _split_float(total: float, weights: dict[str, float]) -> dict[str, float]:
    tw = sum(weights.values())
    if tw <= 0 or total <= 0:
        return {}
    return {k: total * (v / tw) for k, v in weights.items()}


def _build_composition(
    *,
    turn_prompts: list[int],
    turn_totals: list[int],
    per_turn_alloc: list[dict[str, int]],
    per_turn_tools: list[dict[str, int]],
    best_prompt: int,
    best_total: int,
    best_alloc: dict[str, int],
    best_tools: dict[str, int],
    context_limit: int,
) -> Composition:
    comp = Composition(
        max_context_limit=context_limit,
        peak_prompt_tokens=max(best_prompt, 0),
        peak_total_tokens=max(best_total, 0),
        peak=best_alloc,
        peak_tool_outputs=best_tools,
        turns_with_usage=len(turn_prompts),
    )
    if turn_prompts:
        comp.avg_prompt_tokens = sum(turn_prompts) / len(turn_prompts)
        comp.avg_turn_tokens = sum(turn_totals) / len(turn_totals)
        acc: dict[str, float] = {}
        tools: dict[str, float] = {}
        for alloc in per_turn_alloc:
            for k, v in alloc.items():
                acc[k] = acc.get(k, 0.0) + v
        for t in per_turn_tools:
            for k, v in t.items():
                tools[k] = tools.get(k, 0.0) + v
        n = len(turn_prompts)
        comp.avg = {k: v / n for k, v in acc.items()}
        comp.avg_tool_outputs = {k: v / n for k, v in tools.items()}
    for cat in CATEGORIES:
        comp.peak.setdefault(cat, 0)
        comp.avg.setdefault(cat, 0.0)
    return comp
