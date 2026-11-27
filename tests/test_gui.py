"""Launcher helpers: browser discovery and bundle selection (no processes)."""

from __future__ import annotations

import stat

from pi_stats import gui


def make_fake(tmp_path, name: str):
    binary = tmp_path / name
    binary.write_text("#!/bin/sh\nexit 0\n")
    binary.chmod(binary.stat().st_mode | stat.S_IEXEC)
    return binary


def test_finds_chromium_family_browsers_on_path(tmp_path, monkeypatch):
    monkeypatch.setattr(gui, "EXTRA_DIRS", [])
    brave = make_fake(tmp_path, "brave")
    make_fake(tmp_path, "nvim")  # not a browser
    monkeypatch.setenv("PATH", str(tmp_path))

    assert gui.find_browsers() == [brave]


def test_preference_order_is_stable(tmp_path, monkeypatch):
    monkeypatch.setattr(gui, "EXTRA_DIRS", [])
    make_fake(tmp_path, "chromium")
    make_fake(tmp_path, "brave")
    monkeypatch.setenv("PATH", str(tmp_path))

    found = [p.name for p in gui.find_browsers()]
    assert found == ["chromium", "brave"]  # chromium family order, not discovery order


def test_extra_dirs_are_searched_when_path_is_empty(tmp_path, monkeypatch):
    browser = make_fake(tmp_path, "google-chrome")
    monkeypatch.setattr(gui, "EXTRA_DIRS", [str(tmp_path)])
    monkeypatch.setenv("PATH", str(tmp_path / "nowhere"))

    assert gui.find_browsers() == [browser]


def test_existing_static_bundle_is_used_without_npm(tmp_path, monkeypatch):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "index.html").write_text("<html></html>")
    monkeypatch.setattr(gui.shutil, "which", lambda _name: None)

    assert gui.prepare_bundle(bundle, rebuild=False) == bundle


def test_no_build_never_compiles_but_still_serves_a_bundle(tmp_path, monkeypatch):
    dist = tmp_path / "frontend" / "dist"
    dist.mkdir(parents=True)
    (dist / "index.html").write_text("<html></html>")
    (tmp_path / "frontend" / "package.json").write_text("{}")
    (tmp_path / "backend").mkdir()
    monkeypatch.setattr(gui, "repo_root", lambda: tmp_path)
    monkeypatch.setattr(gui.shutil, "which", lambda _name: "/bin/npm")

    assert gui.prepare_bundle(None, rebuild=False, allow_build=False) == dist


def test_no_build_without_any_bundle_is_api_only(tmp_path, monkeypatch):
    (tmp_path / "frontend").mkdir()
    (tmp_path / "frontend" / "package.json").write_text("{}")
    (tmp_path / "backend").mkdir()
    monkeypatch.setattr(gui, "repo_root", lambda: tmp_path)

    assert gui.prepare_bundle(None, rebuild=False, allow_build=False) is None


def test_missing_bundle_without_npm_is_api_only(tmp_path, monkeypatch):
    (tmp_path / "frontend").mkdir()
    (tmp_path / "frontend" / "package.json").write_text("{}")
    (tmp_path / "backend").mkdir()
    monkeypatch.setattr(gui, "repo_root", lambda: tmp_path)
    monkeypatch.setattr(gui.shutil, "which", lambda _name: None)

    assert gui.prepare_bundle(None, rebuild=False) is None


def test_health_wait_gives_up_on_an_unreachable_port():
    assert gui.wait_until_healthy("http://127.0.0.1:1/api/health", timeout=0.4) is False


def test_browser_none_opens_nothing(monkeypatch):
    called = []
    monkeypatch.setattr(gui.subprocess, "Popen", lambda *a, **k: called.append(a))
    assert gui.open_browser("http://127.0.0.1:1", browser="none", profile=None) is False
    assert called == []


def test_explicit_missing_browser_falls_back_to_detection(tmp_path, monkeypatch):  # noqa: E501
    brave = make_fake(tmp_path, "brave")
    monkeypatch.setattr(gui, "EXTRA_DIRS", [])
    monkeypatch.setenv("PATH", str(tmp_path))
    launched = []
    monkeypatch.setattr(gui.subprocess, "Popen", lambda argv, **_k: launched.append(argv))

    assert gui.open_browser("http://127.0.0.1:8000", browser="nsbrowser", profile="/tmp/p") is True
    assert launched[0][0] == str(brave)
    assert "--app=http://127.0.0.1:8000" in launched[0]
    assert "--user-data-dir=/tmp/p" in launched[0]
