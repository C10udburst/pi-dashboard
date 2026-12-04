"""JSONL session parsing: events, context replay and context composition.

Every assistant message carries the authoritative token usage of the request
that produced it.  To learn *what filled* that request we replay the session in
order, keeping an ordered bag of context items (system prompt sections, user
text, agent text, tool args, tool results) with compaction and context-edit
semantics applied, then split the known prompt-token total over those items by
character weight.  Totals therefore stay exact; only the split is modelled.

A session log only ever grows at the end, so the fold is written as a resumable
reducer (`SessionParser`): `ResumeState` carries everything a later pass needs —
context bag, running totals, price samples, tool calls still waiting for their
result — and `sync` stores it beside the byte offset it belongs to.  The next
pass proves the prefix is untouched (`tail_proof`) and replays only what was
appended since.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from .db import CATEGORIES, json_dump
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
# Bytes just below a checkpoint offset that get rehashed before trusting it.
TAIL_WINDOW = 8192
# Bumped whenever the checkpoint layout changes; old rows are then re-parsed.
STATE_FORMAT = 1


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
    """One contribution to the prompt.  Never mutated after creation, so a
    resumed pass can share the bag it was serialized from."""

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
    # Set on tool-call rows: lets a result that arrives after a checkpoint
    # update the row that is already stored instead of duplicating it.
    tool_call_id: str = ""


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
class TurnFold:
    """Per-turn composition stats as running sums.

    A fold rather than a list of turns: a resumed parse continues the sums, and
    a long session stops accumulating one dict per turn in memory.
    """

    turns: int = 0
    sum_prompt: int = 0
    sum_total: int = 0
    best_prompt: int = 0
    best_total: int = 0
    best_alloc: dict[str, int] = field(default_factory=dict)
    best_tools: dict[str, int] = field(default_factory=dict)
    alloc_sums: dict[str, float] = field(default_factory=dict)
    tool_sums: dict[str, float] = field(default_factory=dict)

    def add(self, prompt_tokens: int, total_tokens: int,
            alloc: dict[str, int], tools: dict[str, int]) -> None:
        self.turns += 1
        self.sum_prompt += prompt_tokens
        self.sum_total += total_tokens
        for k, v in alloc.items():
            self.alloc_sums[k] = self.alloc_sums.get(k, 0.0) + v
        for k, v in tools.items():
            self.tool_sums[k] = self.tool_sums.get(k, 0.0) + v
        if prompt_tokens > self.best_prompt:
            self.best_prompt = prompt_tokens
            self.best_total = total_tokens
            self.best_alloc = dict(alloc)
            self.best_tools = dict(tools)


@dataclass(slots=True)
class ResumeState:
    """Everything a later parse needs to continue at `offset` in one log.

    The offset is only trustworthy together with `tail_hash` (a digest of the
    bytes right below it) and `pricing` (the price table the prefix was priced
    with); `terminated` says the last consumed line ended with a newline, so a
    half-written tail is re-read instead of being treated as history.
    """

    offset: int = 0
    last_id: str = ""
    tail_hash: str = ""
    pricing: str = ""
    terminated: bool = True
    # --- session header / running totals ---
    session_uuid: str = ""
    header_cwd: str = ""
    started_at: str | None = None
    title: str | None = None
    model: str | None = None
    gateway: str | None = None
    last_ts: str | None = None
    parse_errors: int = 0
    turn_count: int = 0
    user_turn_count: int = 0
    tool_call_count: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float = 0.0
    model_tokens: dict[str, int] = field(default_factory=dict)
    gateway_tokens: dict[str, int] = field(default_factory=dict)
    samples: dict[str, PriceSample] = field(default_factory=dict)
    turns: TurnFold = field(default_factory=TurnFold)
    items: list[CtxItem] = field(default_factory=list)
    open_calls: dict[str, EventRow] = field(default_factory=dict)


def dump_state(st: ResumeState) -> str:
    """Serialize a fold.  Context items become 5-tuples: they dominate the size."""
    return json_dump({
        "format": STATE_FORMAT,
        "offset": st.offset,
        "lastId": st.last_id,
        "hash": st.tail_hash,
        "pricing": st.pricing,
        "terminated": bool(st.terminated),
        "uuid": st.session_uuid,
        "cwd": st.header_cwd,
        "started": st.started_at,
        "title": st.title,
        "model": st.model,
        "gateway": st.gateway,
        "lastTs": st.last_ts,
        "errors": st.parse_errors,
        "turnCount": st.turn_count,
        "userTurns": st.user_turn_count,
        "toolCalls": st.tool_call_count,
        "in": st.input_tokens,
        "out": st.output_tokens,
        "cr": st.cache_read_tokens,
        "cw": st.cache_write_tokens,
        "cost": st.cost_usd,
        "modelTokens": st.model_tokens,
        "gatewayTokens": st.gateway_tokens,
        "samples": {m: asdict(s) for m, s in st.samples.items()},
        "fold": asdict(st.turns),
        "items": [
            [i.entry_id or "", i.category, i.chars, i.tool or "", i.section or ""]
            for i in st.items
        ],
        "openCalls": {cid: asdict(row) for cid, row in st.open_calls.items()},
    })


def load_state(blob: str | None) -> ResumeState | None:
    """Inverse of `dump_state`; anything unexpected means "parse from scratch"."""
    if not blob:
        return None
    try:
        d = json.loads(blob)
        if d.get("format") != STATE_FORMAT or int(d["offset"]) < 0:
            return None
        st = ResumeState(
            offset=int(d["offset"]),
            last_id=str(d.get("lastId") or ""),
            tail_hash=str(d.get("hash") or ""),
            pricing=str(d.get("pricing") or ""),
            terminated=bool(d.get("terminated")),
            session_uuid=str(d.get("uuid") or ""),
            header_cwd=str(d.get("cwd") or ""),
            started_at=d.get("started"),
            title=d.get("title"),
            model=d.get("model"),
            gateway=d.get("gateway"),
            last_ts=d.get("lastTs"),
            parse_errors=int(d.get("errors") or 0),
            turn_count=int(d.get("turnCount") or 0),
            user_turn_count=int(d.get("userTurns") or 0),
            tool_call_count=int(d.get("toolCalls") or 0),
            input_tokens=int(d.get("in") or 0),
            output_tokens=int(d.get("out") or 0),
            cache_read_tokens=int(d.get("cr") or 0),
            cache_write_tokens=int(d.get("cw") or 0),
            cost_usd=float(d.get("cost") or 0.0),
            model_tokens={str(k): int(v) for k, v in (d.get("modelTokens") or {}).items()},
            gateway_tokens={str(k): int(v) for k, v in (d.get("gatewayTokens") or {}).items()},
        )
        st.samples = {str(m): PriceSample(**v) for m, v in (d.get("samples") or {}).items()}
        st.turns = TurnFold(**(d.get("fold") or {}))
        st.items = [
            CtxItem(e or None, c, int(n), t or None, s or None)
            for e, c, n, t, s in (d.get("items") or [])
        ]
        st.open_calls = {str(c): EventRow(**r) for c, r in (d.get("openCalls") or {}).items()}
        return st
    except Exception:
        return None


def tail_proof(path: Path | str, offset: int, window: int = TAIL_WINDOW) -> str:
    """Digest of the bytes ending at `offset` — the cheap "prefix unchanged" test.

    It cannot see an edit further up the file, so it rests on the append-only
    shape of a session log; a hand-edited history is what `--reparse` is for.
    """
    length = min(offset, window)
    with Path(path).open("rb") as fh:
        fh.seek(max(0, offset - window))
        return hashlib.sha256(fh.read(length)).hexdigest()[:32]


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


def seal_state(st: ResumeState, path: Path | str, pricing_fp: str) -> str:
    """Pin the proof of `st.offset` to the fold and serialize it for storage."""
    st.pricing = pricing_fp
    st.tail_hash = tail_proof(path, st.offset) if st.offset else ""
    return dump_state(st)


def _iter_lines(path: Path, start: int = 0) -> Iterable[tuple[int, str, bool]]:
    """(bytes consumed, text, newline-terminated) for every line at/after `start`.

    Binary mode on purpose: text iteration forbids `tell()`, and the byte offset
    is what a checkpoint points at.
    """
    with path.open("rb") as fh:
        if start:
            fh.seek(start)
        offset = start
        for raw in fh:
            offset += len(raw)
            yield offset, raw.decode("utf-8", errors="replace"), raw.endswith(b"\n")


class SessionParser:
    """Fold a session log into events and totals, from scratch or from a state."""

    max_bytes = 96 * 1024 * 1024

    def __init__(
        self,
        pricing: PricingTable,
        *,
        fallback_uuid: str = "",
        fallback_date: str = "",
        default_context_limit: int = 128_000,
        state: ResumeState | None = None,
    ):
        self.pricing = pricing
        self.fallback_date = fallback_date
        self.default_context_limit = default_context_limit
        self.resumed = state is not None
        self.st = state if state is not None else ResumeState(session_uuid=fallback_uuid)
        self.replay = ContextReplay()
        self.replay.items = list(self.st.items)
        self.events: list[EventRow] = []
        # toolCallId -> row still waiting for its result; on a resumed pass the
        # restored ones already live in the database, so closing them is an
        # update (`merged`) rather than another insert.
        self.pending: dict[str, EventRow] = dict(self.st.open_calls)
        self.stored: set[str] = set(self.st.open_calls)
        self.merged: dict[str, EventRow] = {}

    def run(self, path: Path) -> None:
        size = path.stat().st_size
        if size > self.max_bytes:
            raise ValueError(f"{path} is larger than {self.max_bytes / 1048576.0} MB")
        st = self.st
        if st.offset > size:
            raise ValueError(f"{path} shrank below its checkpoint at {st.offset} bytes")
        for consumed, line, terminated in _iter_lines(path, st.offset):
            if line.strip():
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    st.parse_errors += 1
                    obj = None
                if isinstance(obj, dict):
                    self.fold(obj)
                    st.last_id = str(obj.get("id") or st.last_id)
            st.offset = consumed
            st.terminated = terminated

    def fold(self, obj: dict) -> None:  # noqa: C901 - one branch per log entry type
        st = self.st
        etype = obj.get("type")
        ts = obj.get("timestamp")
        entry_id = obj.get("id")
        if ts:
            st.last_ts = ts

        if etype == "session":
            st.session_uuid = obj.get("id") or st.session_uuid
            st.header_cwd = obj.get("cwd") or st.header_cwd
            st.started_at = ts or st.started_at
            return

        if etype == "model_change":
            st.model = obj.get("modelId") or st.model
            st.gateway = obj.get("provider") or st.gateway
            return

        if etype == "session_info":
            name = obj.get("name")
            if name:
                st.title = str(name)[:300]
            return

        if etype == "compaction":
            summary = obj.get("summary") or ""
            self.replay.compact(len(summary) if isinstance(summary, str) else 0,
                                obj.get("firstKeptEntryId"))
            usage = obj.get("usage") if isinstance(obj.get("usage"), dict) else None
            if usage:
                row = _usage_event(ts, "compaction", st.model, st.gateway, usage, self.pricing)
                if row:
                    self.events.append(row)
                    st.input_tokens += row.input_tokens
                    st.output_tokens += row.output_tokens
                    st.cache_read_tokens += row.cache_read_tokens
                    st.cache_write_tokens += row.cache_write_tokens
                    st.cost_usd += row.cost_usd
                    if row.model:
                        st.model_tokens[row.model] = st.model_tokens.get(row.model, 0) + (
                            row.input_tokens + row.output_tokens + row.cache_read_tokens
                            + row.cache_write_tokens)
                        if row.llm_gateway:
                            st.gateway_tokens[row.llm_gateway] = st.gateway_tokens.get(
                                row.llm_gateway, 0) + row.input_tokens + row.output_tokens
            return

        if etype == "context_edit":
            target = obj.get("targetId")
            if target:
                if obj.get("replacement") in (None, ""):
                    self.replay.drop(target)
                else:
                    self.replay.drop(target)
                    self.replay.append(
                        CtxItem(entry_id, "injected_context",
                                chars=len(str(obj.get("replacement"))))
                    )
            return

        if etype != "message":
            return

        msg = obj.get("message")
        if not isinstance(msg, dict):
            return
        role = msg.get("role")
        bucket = date_bucket(ts, self.fallback_date)

        if role == "system":
            sections = msg.get("sections")
            if isinstance(sections, dict) and sections:
                for section, text in sections.items():
                    category = SECTION_CATEGORY.get(section, "system_prompt")
                    chars = len(text) if isinstance(text, str) else 0
                    if chars == 0:
                        continue
                    self.replay.replace_section(
                        section, CtxItem(entry_id, category, chars, section=section)
                    )
            else:
                chars, images = _text_of(msg.get("content"))
                if chars or images:
                    self.replay.append(CtxItem(entry_id, "injected_context", chars + images * 1600))
            self.events.append(EventRow(timestamp=ts or "", date_bucket=bucket, event_type="message",
                                        role="system", model=st.model, llm_gateway=st.gateway))
            return

        if role == "user":
            chars, images = _text_of(msg.get("content"))
            self.replay.append(CtxItem(entry_id, "user_messages", chars + images * 1600))
            st.user_turn_count += 1
            self.events.append(EventRow(timestamp=ts or "", date_bucket=bucket, event_type="message",
                                        role="user", model=st.model, llm_gateway=st.gateway))
            return

        if role == "assistant":
            self._assistant(msg, ts, entry_id, bucket)
            return

        if role == "toolResult":
            self._tool_result(msg, ts, entry_id, bucket)
            return

    def _assistant(self, msg: dict, ts: str | None, entry_id: str | None, bucket: str) -> None:
        st = self.st
        st.turn_count += 1
        model = msg.get("model") or st.model
        gateway = msg.get("provider") or st.gateway
        st.model, st.gateway = model, gateway

        agent_chars = 0
        calls: list[tuple[str, str, int]] = []
        for b in _blocks(msg.get("content")):
            btype = b.get("type")
            if btype == "toolCall":
                n = _args_chars(b)
                name = b.get("name") or "unknown"
                calls.append((str(b.get("id") or f"{entry_id}-{len(calls)}"), name, n))
            elif btype == "text":
                agent_chars += len(b.get("text") or "") + len(b.get("thoughtSignature") or "")
            elif btype == "thinking":
                agent_chars += len(b.get("thinking") or "") + len(b.get("thinkingSignature") or "")

        if agent_chars:
            self.replay.append(CtxItem(entry_id, "agent_messages", agent_chars))
        for _cid, cname, cn in calls:
            if cn:
                self.replay.append(CtxItem(entry_id, tool_category(cname), cn, tool=cname))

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
        price = self.pricing.price_for(model)
        if reported_total > 0:
            cost, cost_source = reported_total, SOURCE_PROVIDER
            sample = st.samples.setdefault(model or "?", PriceSample())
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

        st.input_tokens += inp
        st.output_tokens += out
        st.cache_read_tokens += cr
        st.cache_write_tokens += cw
        st.cost_usd += cost
        if model:
            st.model_tokens[model] = st.model_tokens.get(model, 0) + total_tokens
        if gateway:
            st.gateway_tokens[gateway] = st.gateway_tokens.get(gateway, 0) + total_tokens

        self.events.append(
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
            alloc = allocate(prompt_tokens, self.replay.weights())
            st.turns.add(prompt_tokens, total_tokens, alloc,
                         allocate(prompt_tokens, self.replay.tool_weights()))

        # One merged tool_call row per invocation; the originating turn's
        # tokens/cost are split across its calls by argument size.
        if calls:
            st.tool_call_count += len(calls)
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
                    tool_call_id=cid,
                )
                self.pending[cid] = row
                self.events.append(row)

    def _tool_result(self, msg: dict, ts: str | None, entry_id: str | None, bucket: str) -> None:
        chars, images = _text_of(msg.get("content"))
        name = msg.get("toolName") or "unknown"
        total_chars = chars + images * 1600
        self.replay.append(CtxItem(entry_id, tool_category(name), total_chars, tool=name))
        cid = str(msg.get("toolCallId") or "")
        row = self.pending.pop(cid, None)
        if row is not None:
            row.result_chars = total_chars
            row.is_error = 1 if msg.get("isError") else 0
            row.duration_ms = int(msg.get("durationMs") or 0)
            row.timestamp = row.timestamp or ts or ""
            if cid in self.stored:
                # the call row was written by an earlier pass: merge into it
                self.merged[cid] = row
        else:
            self.events.append(
                EventRow(
                    timestamp=ts or "",
                    date_bucket=bucket,
                    event_type="tool_call",
                    role="tool",
                    tool_name=name,
                    result_chars=total_chars,
                    is_error=1 if msg.get("isError") else 0,
                    duration_ms=int(msg.get("durationMs") or 0),
                    tool_call_id=cid,
                )
            )

    def result(self, path: Path) -> ParsedSession:
        st = self.st
        # what the next pass resumes with: the context bag and the open calls
        st.items = list(self.replay.items)
        st.open_calls = dict(self.pending)
        primary_model = primary_of(st.model_tokens) or st.model
        composition = build_composition(
            st.turns,
            context_limit=self.pricing.context_limit(primary_model, self.default_context_limit),
        )
        self.events.sort(key=lambda e: (e.timestamp or "", 0 if e.event_type == "message" else 1))
        return ParsedSession(
            session_uuid=st.session_uuid or path.stem,
            started_at=st.started_at,
            ended_at=st.last_ts,
            started_date=date_bucket(st.started_at, self.fallback_date),
            resolved_disk_path=st.header_cwd or "",
            primary_model=primary_model,
            llm_gateway=primary_of(st.gateway_tokens) or st.gateway,
            title=st.title,
            turn_count=st.turn_count,
            user_turn_count=st.user_turn_count,
            tool_call_count=st.tool_call_count,
            input_tokens=st.input_tokens,
            output_tokens=st.output_tokens,
            cache_read_tokens=st.cache_read_tokens,
            cache_write_tokens=st.cache_write_tokens,
            total_tokens=st.input_tokens + st.output_tokens + st.cache_read_tokens
            + st.cache_write_tokens,
            cost_usd=st.cost_usd,
            events=self.events,
            composition=composition,
            price_samples=st.samples,
            parse_errors=st.parse_errors,
            appended=self.resumed,
            merged_calls=list(self.merged.values()),
            state=st,
        )


@dataclass(slots=True)
class ParsedSession:
    """What one log contributed.

    With `appended` the totals describe the whole session while `events` holds
    only the lines read this pass, and `merged_calls` are already-stored rows a
    late tool result completed.
    """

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
    appended: bool = False
    merged_calls: list[EventRow] = field(default_factory=list)
    state: ResumeState | None = None


def parse_session_file(
    path: Path | str,
    pricing: PricingTable,
    *,
    fallback_uuid: str = "",
    fallback_date: str = "",
    default_context_limit: int = 128_000,
    max_file_mb: float = 96.0,
    resume: ResumeState | None = None,
) -> ParsedSession:
    """Parse a session log, continuing from `resume` when given a valid state."""
    path = Path(path)
    parser = SessionParser(
        pricing,
        fallback_uuid=fallback_uuid,
        fallback_date=fallback_date,
        default_context_limit=default_context_limit,
        state=resume,
    )
    parser.max_bytes = int(max_file_mb * 1024 * 1024)
    parser.run(path)
    return parser.result(path)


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


def build_composition(fold: TurnFold, *, context_limit: int) -> Composition:
    """Turn the running per-turn fold into peak and average context splits."""
    comp = Composition(
        max_context_limit=context_limit,
        peak_prompt_tokens=max(fold.best_prompt, 0),
        peak_total_tokens=max(fold.best_total, 0),
        peak=fold.best_alloc,
        peak_tool_outputs=fold.best_tools,
        turns_with_usage=fold.turns,
    )
    if fold.turns:
        n = fold.turns
        comp.avg_prompt_tokens = fold.sum_prompt / n
        comp.avg_turn_tokens = fold.sum_total / n
        comp.avg = {k: v / n for k, v in fold.alloc_sums.items()}
        comp.avg_tool_outputs = {k: v / n for k, v in fold.tool_sums.items()}
    for cat in CATEGORIES:
        comp.peak.setdefault(cat, 0)
        comp.avg.setdefault(cat, 0.0)
    return comp
