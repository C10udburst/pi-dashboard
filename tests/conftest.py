"""Shared fixtures: a synthetic pi session log plus an isolated database."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from pi_stats import db as dbmod  # noqa: E402
from pi_stats.pricing import PricingTable  # noqa: E402


def line(**kwargs) -> str:
    return json.dumps(kwargs, ensure_ascii=False)


def text_block(text: str) -> dict:
    return {"type": "text", "text": text}


def usage(inp=0, out=0, cr=0, cw=0, total=None, cost_total=0.0, from_provider=False) -> dict:
    return {
        "input": inp,
        "output": out,
        "cacheRead": cr,
        "cacheWrite": cw,
        "reasoning": 0,
        "totalTokens": total if total is not None else inp + cr + cw + out,
        "cost": {
            "input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0,
            "total": cost_total, "totalFromProvider": from_provider,
        },
    }


def assistant_msg(*, ts, mid, content, model="test-model", provider="testgw", use=None) -> str:
    return line(
        type="message", id=mid, parentId=None, timestamp=ts,
        message={
            "role": "assistant", "content": list(content), "api": "openai-completions",
            "provider": provider, "model": model,
            "usage": use or usage(inp=100, out=20), "stopReason": "stop",
            "durationMs": 1200, "thinkingLevel": "low",
        },
    )


def tool_call(call_id: str, name: str, args: dict) -> dict:
    return {"type": "toolCall", "id": call_id, "name": name, "arguments": args}


def build_session() -> list[str]:
    """Ten-line log: system prompt, two tool calls, a compaction, an edit."""
    return [
        line(type="session", version=3, id="sess-1",
             timestamp="2026-01-05T10:00:00.000Z", cwd="/home/dev/project"),
        line(type="model_change", id="m1", parentId=None,
             timestamp="2026-01-05T10:00:00.100Z", provider="testgw", modelId="test-model"),
        line(type="message", id="sys1", parentId="m1", timestamp="2026-01-05T10:00:00.200Z",
             message={"role": "system", "content": "", "sections": {
                 "preamble": "P" * 1000, "tools": "T" * 200,
                 "project_context": "A" * 500}}),
        line(type="message", id="u1", parentId="sys1", timestamp="2026-01-05T10:00:01.000Z",
             message={"role": "user", "content": [text_block("do the thing")],
                      "timestamp": 1}),
        assistant_msg(
            ts="2026-01-05T10:00:05.000Z", mid="a1",
            content=[{"type": "thinking", "thinking": "think" * 10},
                     tool_call("c1", "bash", {"command": "ls -la"}),
                     tool_call("c2", "read", {"path": "/home/dev/project/x"})],
            use=usage(inp=1000, out=60),
        ),
        line(type="message", id="r1", parentId="a1", timestamp="2026-01-05T10:00:06.000Z",
             message={"role": "toolResult", "toolCallId": "c1", "toolName": "bash",
                      "content": [text_block("R" * 800)], "isError": False,
                      "durationMs": 12, "timestamp": 6}),
        line(type="message", id="r2", parentId="r1", timestamp="2026-01-05T10:00:06.100Z",
             message={"role": "toolResult", "toolCallId": "c2", "toolName": "read",
                      "content": [text_block("F" * 400)], "isError": True,
                      "errorMessage": "no such file", "durationMs": 3, "timestamp": 7}),
        assistant_msg(
            ts="2026-01-05T10:00:10.000Z", mid="a2",
            content=[text_block("done " * 40)], use=usage(inp=250, out=80, cr=1100),
        ),
        line(type="compaction", id="cmp", parentId="a2", timestamp="2026-01-05T10:00:11.000Z",
             summary="S" * 900, firstKeptEntryId="a2", tokensBefore=3000,
             usage=usage(inp=1200, out=100)),
        line(type="message", id="u2", parentId="cmp", timestamp="2026-01-05T10:00:12.000Z",
             message={"role": "user", "content": [text_block("and now the rest")],
                      "timestamp": 12}),
        assistant_msg(
            ts="2026-01-05T10:00:20.000Z", mid="a3",
            content=[text_block("fin")], use=usage(inp=900, out=10, cr=1400),
        ),
    ]


@pytest.fixture
def session_dir(tmp_path: Path) -> Path:
    root = tmp_path / ".pi" / "agent" / "sessions" / "--home-dev-project--"
    root.mkdir(parents=True)
    target = root / "2026-01-05T10-00-00-000Z_sess-1.jsonl"
    target.write_text("\n".join(build_session()) + "\n", encoding="utf-8")
    return tmp_path / ".pi"


@pytest.fixture
def conn(tmp_path: Path):
    connection = dbmod.bootstrap(tmp_path / "db" / "test.db")
    yield connection
    connection.close()


@pytest.fixture
def pricing(conn) -> PricingTable:
    return PricingTable.load(conn)
