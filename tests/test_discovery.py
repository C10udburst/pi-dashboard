"""Discovery: agent names, filename parsing, lossy path decoding."""

from __future__ import annotations

from pathlib import Path

from pi_stats.discovery import (
    decode_encoded_dir,
    discover_files,
    find_session_dirs,
    parse_filename,
    source_root_label,
)


def test_discover_reads_agent_and_encoded_path(tmp_path: Path):
    root = tmp_path / ".pi"
    sess = root / "web" / "sessions" / "--home-dev-proj--"
    sess.mkdir(parents=True)
    (sess / "2026-01-05T10-00-00-000Z_01a2b3c4-d5e6-7f80-91ab-cdef01234567.jsonl").write_text(
        "{}\n", encoding="utf-8"
    )
    (root / "web" / "settings.json").write_text("{}", encoding="utf-8")

    found = discover_files([root])
    assert len(found) == 1
    d = found[0]
    assert d.agent_name == "web"
    assert d.source_root == ".pi"
    assert d.encoded_path == "--home-dev-proj--"
    assert d.session_uuid == "01a2b3c4-d5e6-7f80-91ab-cdef01234567"
    assert d.session_date == "2026-01-05"


def test_root_without_agent_layer_defaults_to_agent(tmp_path: Path):
    root = tmp_path / ".omp"
    sess = root / "sessions" / "-tmp"
    sess.mkdir(parents=True)
    (sess / "2026-03-01T09-00-00-000Z_uuid.jsonl").write_text("{}\n", encoding="utf-8")

    found = discover_files([root])
    assert found[0].agent_name == "agent"
    assert found[0].encoded_path == "-tmp"


def test_find_session_dirs_ignores_unrelated_trees(tmp_path: Path):
    root = tmp_path / ".pi"
    (root / "agent" / "sessions").mkdir(parents=True)
    (root / "agent" / "cache" / "stuff").mkdir(parents=True)
    (root / "logs").mkdir(parents=True)

    pairs = find_session_dirs(root)
    assert [a for a, _ in pairs] == ["agent"]


def test_decode_naive_when_nothing_exists():
    assert decode_encoded_dir("--home-dev-project--", probe=False) == "/home/dev/project"
    assert decode_encoded_dir("-tmp", probe=False) == "/tmp"


def test_decode_probes_the_real_filesystem(tmp_path):
    (tmp_path / "home" / "dev" / "x2-nixos").mkdir(parents=True)
    (tmp_path / "home" / "dev" / "x2" / "nixos").mkdir(parents=True)

    # "-" is ambiguous: the reading whose directory really exists wins.
    assert decode_encoded_dir("--home-dev-x2-nixos--", base=tmp_path) == "/home/dev/x2-nixos"


def test_decode_falls_back_to_naive_split(tmp_path):
    assert decode_encoded_dir("--home-dev-gone--", base=tmp_path) == "/home/dev/gone"


def test_parse_filename_without_uuid():
    uuid, date = parse_filename(Path("2026-01-05T10-00-00-000Z_my-session.jsonl"))
    assert uuid == "my-session"
    assert date == "2026-01-05"


def test_source_root_label():
    assert source_root_label(Path("/home/dev/.pi")) == ".pi"
    assert source_root_label(Path("/mnt/logs")) == "/mnt/logs"
