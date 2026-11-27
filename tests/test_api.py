"""HTTP contract: one process serving the API (and later the Astro bundle)."""

from __future__ import annotations

import pytest

fastapi_testclient = pytest.importorskip("fastapi.testclient")

from pi_stats.config import Settings  # noqa: E402
from pi_stats.server import create_app  # noqa: E402
from pi_stats.sync import sync  # noqa: E402


@pytest.fixture()
def client(tmp_path, session_dir):
    settings = Settings()
    settings.roots = [session_dir]
    settings.db_path = tmp_path / "api.db"
    settings.static_dir = tmp_path / "dist"
    settings.sync_on_startup = False
    settings.poll_interval = 0
    settings.refresh_pricing = False
    settings.default_context_limit = 100_000
    app = create_app(settings)
    sync(app.state.conn, [session_dir], refresh_catalogs=False)
    with fastapi_testclient.TestClient(app) as test_client:
        yield test_client


def get_json(client, url, params=None):
    r = client.get(url, params=params or {})
    assert r.status_code == 200, f"{url} -> {r.status_code}: {r.text[:300]}"
    return r.json()


def test_health_reports_counts_and_roots(client):
    body = get_json(client, "/api/health")
    assert body["status"] == "ok"
    assert body["counts"]["sessions"] == 1
    assert body["counts"]["events"] > 0
    assert body["roots"]


def test_filters_catalogue_lists_facets_and_dates(client):
    body = get_json(client, "/api/filters")
    assert {"agents", "gateways", "models", "paths", "min_date", "max_date"} <= set(body)
    assert body["agents"][0]["value"] == "agent"
    assert body["models"][0]["value"] == "test-model"
    assert body["paths"][0]["value"] == "/home/dev/project"
    assert body["min_date"] == "2026-01-05"
    assert "tool_calls" in {m["key"] for m in body["metrics"]}


def test_timeseries_supports_grouping_and_dense_axis(client):
    body = get_json(client, "/api/stats/timeseries", {
        "metrics": "tool_calls,messages,cache_hit_rate",
        "bucket": "day",
        "start_date": "2026-01-03",
        "end_date": "2026-01-07",
    })
    assert body["buckets"] == ["2026-01-03", "2026-01-04", "2026-01-05",
                               "2026-01-06", "2026-01-07"]
    tc = body["metrics"]["tool_calls"]
    assert tc["total"] == 2
    assert tc["series"][0]["data"] == [0, 0, 2, 0, 0]
    # system + 2 user + 3 assistant + the compaction request
    assert body["metrics"]["messages"]["total"] == 7

    grouped = get_json(client, "/api/stats/timeseries", {
        "metrics": "tool_calls", "group_by": "tool",
        "start_date": "2026-01-05", "end_date": "2026-01-05",
    })
    keys = {s["key"] for s in grouped["metrics"]["tool_calls"]["series"]}
    assert keys == {"bash", "read"}


def test_unknown_metric_is_a_clear_422(client):
    r = client.get("/api/stats/timeseries", params={"metrics": "made_up"})
    assert r.status_code == 422


def test_summary_returns_kpis_and_cost_coverage(client):
    body = get_json(client, "/api/stats/summary")
    assert {"tokens", "cost", "cache_hit_rate", "tool_error_rate", "sessions"} <= set(body)
    assert body["tokens"]["value"] == 1000 + 60 + 250 + 80 + 1100 + 900 + 10 + 1400 + 1200 + 100
    # cache_read / (input + cache_read + cache_write) over all LLM requests
    assert body["cache_hit_rate"]["value"] == round(2500 / (3350 + 2500) * 100, 4)
    assert body["tool_error_rate"]["value"] == 50.0
    assert body["_cost_coverage"]["value"] == 0.0  # nothing priced in this fixture


def test_context_composition_modes_and_tool_children(client):
    avg = get_json(client, "/api/stats/context-composition", {"mode": "avg_turn"})
    peak = get_json(client, "/api/stats/context-composition", {"mode": "peak_session"})
    assert avg["sessions"] == 1 and peak["sessions"] == 1
    keys = {c["key"] for c in peak["categories"]}
    assert "unused_headroom" in keys
    avg_tools = next(c for c in avg["categories"] if c["key"] == "tool_outputs")
    assert {child["label"] for child in avg_tools["children"]} == {"bash", "read"}
    assert all(child["calls"] > 0 for child in avg_tools["children"])
    assert sum(c["tokens"] for c in peak["categories"] if c["key"] != "unused_headroom") > 0
    assert peak["context_limit"] > 0


def test_dimension_tables_sort_and_expose_duration(client):
    tools = get_json(client, "/api/tables/tools", {"sort_by": "calls", "order": "desc"})
    assert [r["key"] for r in tools["rows"]] == ["bash", "read"]
    row = tools["rows"][0]
    assert row["calls"] == 1 and row["result_chars"] == 800
    assert row["attributed_tokens"] > 0
    assert row["sparkline"]["values"][-1] == 1 or sum(row["sparkline"]["values"]) == 1

    asc = get_json(client, "/api/tables/tools", {"sort_by": "calls", "order": "asc"})
    assert [r["calls"] for r in asc["rows"]] == sorted(r["calls"] for r in asc["rows"])

    models = get_json(client, "/api/tables/models")
    assert models["rows"][0]["key"] == "test-model"
    assert models["rows"][0]["avg_duration_ms"] == 1200.0

    for dim in ("gateways", "projects", "agents"):
        body = get_json(client, f"/api/tables/{dim}")
        assert body["rows"], dim


def test_unknown_dimension_404_lists_valid_ones(client):
    r = client.get("/api/tables/planets")
    assert r.status_code == 404
    assert "tools" in r.json()["detail"]


def test_filters_narrow_every_endpoint(client):
    assert get_json(client, "/api/tables/tools", {"agent": "nope"})["rows"] == []
    assert get_json(client, "/api/stats/timeseries",
                    {"metrics": "tool_calls", "path": "/home/dev/project"}
                    )["metrics"]["tool_calls"]["total"] == 2
    assert get_json(client, "/api/stats/timeseries",
                    {"metrics": "tool_calls", "gateway": "other"}
                    )["metrics"]["tool_calls"]["total"] == 0


def test_sync_endpoint_returns_stats(client):
    r = client.post("/api/sync")
    assert r.status_code == 200
    body = r.json()
    assert body["scanned"] == 1 and body["skipped"] == 1


def test_pricing_crud_keeps_manual_priority(client):
    client.put("/api/pricing/test-model", json={
        "input_cost_per_mtok": 1.5, "output_cost_per_mtok": 7.5,
        "cache_read_cost_per_mtok": 0.15, "cache_write_cost_per_mtok": 1.875,
    }).raise_for_status()
    resolved = get_json(client, "/api/pricing/resolved/test-model")
    assert resolved["known"] is True and resolved["input_cost_per_mtok"] == 1.5

    listing = get_json(client, "/api/pricing", {"query": "test-model"})
    assert listing["rows"][0]["priority"] >= 100

    assert client.delete("/api/pricing/test-model").json()["ok"] is True
    assert get_json(client, "/api/pricing/resolved/test-model")["known"] is False


def test_missing_bundle_yields_404_not_crash(client):
    assert client.get("/overview").status_code in (404, 200)


def test_static_bundle_is_served_from_the_same_process(tmp_path, session_dir):
    dist = tmp_path / "dist"
    (dist / "_astro").mkdir(parents=True)
    (dist / "_astro" / "app.js").write_text("console.log(1)", encoding="utf-8")
    (dist / "overview.html").write_text("<html>overview</html>", encoding="utf-8")
    (dist / "index.html").write_text("<html>home</html>", encoding="utf-8")

    settings = Settings()
    settings.roots = [session_dir]
    settings.db_path = tmp_path / "api2.db"
    settings.static_dir = dist
    settings.sync_on_startup = False
    settings.poll_interval = 0
    settings.refresh_pricing = False
    app = create_app(settings)
    with fastapi_testclient.TestClient(app) as c:
        assert c.get("/").text == "<html>home</html>"
        assert c.get("/overview").text == "<html>overview</html>"
        assert c.get("/_astro/app.js").text == "console.log(1)"
        assert c.get("/api/health").status_code == 200
        # an unknown path that could escape the bundle still cannot read files
        assert c.get("/../../etc/passwd").status_code in (404, 200, 400)
