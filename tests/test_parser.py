"""Parser: event extraction, context replay, composition math."""

from __future__ import annotations

import json

import pytest

from pi_stats.parser import dump_state, load_state, parse_session_file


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
    assert not any(k.startswith("tools/") for k, v in parsed.composition.peak.items() if v)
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


def test_tool_context_paths_name_the_tool(session_dir, pricing):
    path = next(session_dir.glob("*/sessions/*/*.jsonl"))
    parsed = parse_session_file(path, pricing)
    tools = {k: v for k, v in parsed.composition.avg.items() if k.startswith("tools/")}

    assert set(tools) == {"tools/bash", "tools/read"}
    assert all(v > 0 for v in tools.values())


def test_mcp_calls_nest_under_their_server(tmp_path, pricing):
    """`mcp__{server}__{tool}` becomes `tools/mcp/{server}/{tool}`."""
    from conftest import assistant_msg, line, text_block, tool_call, usage

    root = tmp_path / ".pi" / "agent" / "sessions" / "--home-dev-project--"
    root.mkdir(parents=True)
    log = [
        line(type="session", version=3, id="sess-mcp",
             timestamp="2026-01-05T10:00:00.000Z", cwd="/home/dev/project"),
        assistant_msg(ts="2026-01-05T10:00:01.000Z", mid="a1",
                      content=[tool_call("m1", "mcp__organizeer__list_tasks", {"q": "today"}),
                               tool_call("m2", "mcp__context7__resolve-library-id",
                                         {"libraryName": "preact"}),
                               tool_call("b1", "bash", {"command": "pwd"})],
                      use=usage(inp=500, out=30)),
        line(type="message", id="r1", parentId="a1", timestamp="2026-01-05T10:00:02.000Z",
             message={"role": "toolResult", "toolCallId": "m1",
                      "toolName": "mcp__organizeer__list_tasks",
                      "content": [text_block("T" * 600)], "isError": False, "durationMs": 40}),
        line(type="message", id="r2", parentId="r1", timestamp="2026-01-05T10:00:02.100Z",
             message={"role": "toolResult", "toolCallId": "m2",
                      "toolName": "mcp__context7__resolve-library-id",
                      "content": [text_block("C" * 300)], "isError": False, "durationMs": 90}),
        line(type="message", id="r3", parentId="r2", timestamp="2026-01-05T10:00:02.200Z",
             message={"role": "toolResult", "toolCallId": "b1", "toolName": "bash",
                      "content": [text_block("/home/dev/project")], "isError": False,
                      "durationMs": 5}),
    ]
    path = root / "2026-01-05T10-00-00-000Z_sess-mcp.jsonl"
    path.write_text("\n".join(log) + "\n", encoding="utf-8")

    parsed = parse_session_file(path, pricing)
    tools = {k: v for k, v in parsed.composition.peak.items() if k.startswith("tools/")}

    assert set(tools) == {
        "tools/mcp/organizeer/list_tasks",
        "tools/mcp/context7/resolve-library-id",
        "tools/bash",
    }
    # a prompt's split follows what was in context at that turn, so the ordering
    # here is the argument size: context7 25 chars > bash 18 > organizeer 13
    assert (tools["tools/mcp/context7/resolve-library-id"] > tools["tools/bash"]
            > tools["tools/mcp/organizeer/list_tasks"] > 0)
    # results stay keyed by the verbatim tool name for the per-tool breakdown
    assert set(parsed.composition.avg_tool_outputs) == {
        "mcp__organizeer__list_tasks", "mcp__context7__resolve-library-id", "bash",
    }


def test_state_round_trips_to_the_byte_it_stopped_at(session_dir, pricing):
    """Continuing at the end of a log must add nothing."""
    path = next(session_dir.glob("*/sessions/*/*.jsonl"))
    parsed = parse_session_file(path, pricing)
    assert parsed.state.offset == path.stat().st_size

    again = parse_session_file(path, pricing, resume=load_state(dump_state(parsed.state)))

    assert again.appended is True
    assert again.events == []
    assert again.turn_count == parsed.turn_count
    assert again.total_tokens == parsed.total_tokens
    assert again.cost_usd == parsed.cost_usd
    assert again.composition.peak == parsed.composition.peak
    assert again.composition.avg == parsed.composition.avg


def test_continuing_a_partial_log_equals_one_pass(tmp_path, pricing):
    """A fold resumed after the first five lines matches a single pass over all eleven."""
    from conftest import build_session

    root = tmp_path / ".pi" / "agent" / "sessions" / "--home-dev-project--"
    root.mkdir(parents=True)
    lines = build_session()
    head = root / "2026-01-05T10-00-00-000Z_sess-1.jsonl"
    head.write_text("\n".join(lines[:5]) + "\n", encoding="utf-8")
    whole = root / "2026-01-05T10-00-00-000Z_sess-2.jsonl"
    whole.write_text("\n".join(lines) + "\n", encoding="utf-8")

    first = parse_session_file(head, pricing)
    tail = parse_session_file(whole, pricing, resume=load_state(dump_state(first.state)))
    single = parse_session_file(whole, pricing)

    assert tail.turn_count == single.turn_count == 3
    assert tail.total_tokens == single.total_tokens
    assert tail.cost_usd == pytest.approx(single.cost_usd)
    assert tail.composition.peak == pytest.approx(single.composition.peak)
    assert tail.composition.avg == pytest.approx(single.composition.avg)
    assert tail.composition.peak_tool_outputs == single.composition.peak_tool_outputs
    # the calls opened before the cut ride along in the state and are merged
    # from there, so they never come back as extra events
    assert sorted(c.tool_call_id for c in tail.merged_calls) == ["c1", "c2"]
    assert len(single.events) - len(first.events) == len(tail.events)
