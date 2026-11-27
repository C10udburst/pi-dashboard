"""Parser: event extraction, context replay, composition math."""

from __future__ import annotations

import json

from pi_stats.parser import parse_session_file


def test_session_header_and_counters(session_dir, pricing):
    path = next(session_dir.glob("*/sessions/*/*.jsonl"))
    parsed = parse_session_file(path, pricing, fallback_uuid="sess-1", fallback_date="2026-01-05")

    assert parsed.session_uuid == "sess-1"
    assert parsed.resolved_disk_path == "/home/dev/project"
    assert parsed.started_date == "2026-01-05"
    assert parsed.primary_model == "test-model"
    assert parsed.llm_gateway == "testgw"
    assert parsed.turn_count == 3          # a1, a2, a3
    assert parsed.user_turn_count == 2
    assert parsed.tool_call_count == 2
    assert parsed.input_tokens == 1000 + 250 + 900 + 1200   # incl. the compaction request
    assert parsed.cache_read_tokens == 1100 + 1400


def test_tool_calls_merge_their_results(session_dir, pricing):
    path = next(session_dir.glob("*/sessions/*/*.jsonl"))
    parsed = parse_session_file(path, pricing)
    calls = [e for e in parsed.events if e.event_type == "tool_call"]

    assert [c.tool_name for c in calls] == ["bash", "read"]
    assert calls[0].result_chars == 800 and calls[0].is_error == 0
    assert calls[1].result_chars == 400 and calls[1].is_error == 1
    # args chars are the serialized arguments of the originating toolCall block
    assert calls[0].args_chars == len(json.dumps({"command": "ls -la"}, separators=(",", ":")))
    # the turn's tokens are split across its two calls and reassemble exactly
    assert calls[0].attributed_tokens + calls[1].attributed_tokens == 1060


def test_message_events_cover_every_role(session_dir, pricing):
    path = next(session_dir.glob("*/sessions/*/*.jsonl"))
    parsed = parse_session_file(path, pricing)
    roles = [e.role for e in parsed.events if e.event_type == "message"]
    assert len(roles) == 7  # the compaction summary is itself an LLM request

    assert roles.count("system") == 1
    assert roles.count("user") == 2
    assert roles.count("assistant") == 3
    assert roles.count("compaction") == 1
    # events come out ordered by timestamp
    stamps = [e.timestamp for e in parsed.events]
    assert stamps == sorted(stamps)


def test_composition_splits_prompt_tokens_losslessly(session_dir, pricing):
    path = next(session_dir.glob("*/sessions/*/*.jsonl"))
    parsed = parse_session_file(path, pricing)
    comp = parsed.composition

    assert comp.peak_prompt_tokens == 2300            # a3: 900 input + 1400 cache read
    assert sum(comp.peak.values()) == comp.peak_prompt_tokens
    assert comp.peak["system_prompt"] > 0
    assert comp.peak["agents_md"] > 0
    assert comp.turns_with_usage == 3
    assert comp.avg_prompt_tokens > 0
    # the peak turn ran after compaction, so its transcript-level tool
    # breakdown is empty; the averaged turn still carries both tools
    assert parsed.composition.peak_tool_outputs == {}
    tools = parsed.composition.avg_tool_outputs
    assert set(tools) == {"bash", "read"}
    assert tools["bash"] > tools["read"]


def test_system_prompt_survives_compaction(session_dir, pricing):
    path = next(session_dir.glob("*/sessions/*/*.jsonl"))
    parsed = parse_session_file(path, pricing)
    # The last turn (a3) runs after the compaction entry and still carries the
    # system prompt plus project rules; only the transcript was collapsed.
    assert parsed.composition.peak["system_prompt"] > 0
    assert parsed.composition.peak["agents_md"] > 0
    assert parsed.composition.peak["tool_outputs"] == 0     # results were compacted away
    assert parsed.composition.peak["injected_context"] > 0  # the summary took their place


def test_gateway_reported_total_is_used_verbatim(tmp_path, pricing):
    from conftest import assistant_msg, line

    root = tmp_path / ".pi" / "agent" / "sessions" / "--home-dev-x--"
    root.mkdir(parents=True)
    f = root / "2026-02-01T00-00-00-000Z_ab.jsonl"
    f.write_text(
        "\n".join(
            [
                line(type="session", version=3, id="ab",
                     timestamp="2026-02-01T00:00:00.000Z", cwd="/home/dev/x"),
                assistant_msg(ts="2026-02-01T00:00:01.000Z", mid="a1",
                              content=[{"type": "text", "text": "hi"}],
                              use={"input": 10, "output": 5, "cacheRead": 0, "cacheWrite": 0,
                                   "totalTokens": 15,
                                   "cost": {"input": 0, "output": 0, "cacheRead": 0,
                                            "cacheWrite": 0, "total": 0.42,
                                            "totalFromProvider": True}}),
            ]
        ),
        encoding="utf-8",
    )
    parsed = parse_session_file(f, pricing)
    assert parsed.cost_usd == 0.42
    assert parsed.events[0].cost_source == "provider"


def test_unpriced_model_reports_unknown_source(tmp_path, pricing):
    from conftest import assistant_msg, line

    root = tmp_path / ".pi" / "agent" / "sessions" / "--home-dev-y--"
    root.mkdir(parents=True)
    f = root / "2026-02-02T00-00-00-000Z_cd.jsonl"
    f.write_text(
        "\n".join(
            [
                line(type="session", version=3, id="cd",
                     timestamp="2026-02-02T00:00:00.000Z", cwd="/home/dev/y"),
                assistant_msg(ts="2026-02-02T00:00:01.000Z", mid="a1",
                              content=[{"type": "text", "text": "hi"}]),
            ]
        ),
        encoding="utf-8",
    )
    parsed = parse_session_file(f, pricing)
    assert parsed.cost_usd == 0.0
    assert parsed.events[0].cost_source == "unknown"
