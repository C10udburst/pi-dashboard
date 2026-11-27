"""Root resolution: explicit agent homes plus the built-in defaults."""

from __future__ import annotations

from pathlib import Path

import pytest

from pi_stats.cli import build_parser, settings_from_args
from pi_stats.config import default_agent_homes, resolve_roots


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ("PI_STATS_ROOTS", "PI_STATS_DEFAULT_AGENTS"):
        monkeypatch.delenv(name, raising=False)


def parse(*argv):
    return settings_from_args(build_parser().parse_args(list(argv)))


def test_defaults_are_the_builtin_homes():
    assert resolve_roots() == default_agent_homes()


def test_explicit_roots_come_first_and_keep_order(tmp_path):
    other = tmp_path / "team-agent"
    roots = resolve_roots([other, tmp_path], include_defaults=False)
    assert roots == [other, tmp_path]


def test_duplicates_are_dropped(tmp_path):
    roots = resolve_roots([tmp_path, str(tmp_path)], include_defaults=False)
    assert roots == [tmp_path]


def test_no_default_agents_keeps_only_explicit(tmp_path):
    settings = parse("--extra-agent", str(tmp_path), "--no-default-agents")
    assert settings.roots == [tmp_path]


def test_extra_agent_adds_to_the_defaults(tmp_path):
    settings = parse("--extra-agent", str(tmp_path))
    assert settings.roots[0] == tmp_path
    assert Path.home() / ".pi" in settings.roots


def test_environment_roots_are_additive(tmp_path, monkeypatch):
    monkeypatch.setenv("PI_STATS_ROOTS", str(tmp_path))
    assert resolve_roots(include_defaults=False) == [tmp_path]
    assert resolve_roots()[0] == tmp_path


def test_environment_can_switch_defaults_off(tmp_path, monkeypatch):
    monkeypatch.setenv("PI_STATS_DEFAULT_AGENTS", "0")
    assert resolve_roots() == []


def test_no_default_agents_without_explicit_scans_nothing():
    assert parse("--no-default-agents").roots == []
