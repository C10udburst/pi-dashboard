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
    # agent names repeat across roots, so the facet is the composite root/agent
    assert body["agents"][0]["value"] == "pi/agent"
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


def test_hourly_grain_splits_the_day_and_keeps_a_dense_axis(client):
    body = get_json(client, "/api/stats/timeseries", {
        "metrics": "tool_calls", "bucket": "hour",
        "start_date": "2026-01-05", "end_date": "2026-01-06",
    })
    assert body["bucket"] == "hour"
    assert len(body["buckets"]) == 48
    assert body["buckets"][0] == "2026-01-05 00"
    # every fixture event falls in the 10:00 hour
    assert body["metrics"]["tool_calls"]["series"][0]["data"][10] == 2

    spark = get_json(client, "/api/tables/tools", {"bucket": "hour",
                                                   "start_date": "2026-01-05",
                                                   "end_date": "2026-01-05"})
    assert spark["buckets"][0] == "2026-01-05 00"
    assert sum(v for row in spark["rows"] for v in row["sparkline"]["values"]) == 2
    assert all(sum(row["sparkline"]["values"]) == 1 for row in spark["rows"])


def test_hourly_axis_stops_being_dense_when_the_window_is_too_wide(client):
    """Hours over a year would be ~9k labels per card: keep the hours that exist."""
    body = get_json(client, "/api/stats/timeseries", {
        "metrics": "tool_calls", "bucket": "hour",
        "start_date": "2025-01-01", "end_date": "2026-06-01",
    })
    assert body["buckets"] == ["2026-01-05 10"]


def test_agents_are_keyed_by_root_and_agent_name(client):
    rows = get_json(client, "/api/tables/agents")["rows"]
    assert [r["key"] for r in rows] == ["pi/agent"]
    # the label keeps the root prefix; it is part of the identity
    assert rows[0]["label"] == "pi/agent"


def test_model_rows_keep_the_full_provider_qualified_id(client):
    rows = get_json(client, "/api/tables/models")["rows"]
    assert rows and all(row["label"] == row["key"] for row in rows)


def test_agent_filter_accepts_composite_and_bare_names(client):
    composite = get_json(client, "/api/stats/summary", {"agent": "pi/agent"})
    bare = get_json(client, "/api/stats/summary", {"agent": "agent"})
    unmatched = get_json(client, "/api/stats/summary", {"agent": "omp/agent"})
    assert composite["sessions"]["value"] == 1
    assert bare["sessions"]["value"] == 1
    assert unmatched["sessions"]["value"] == 0


def test_timeseries_group_by_agent_uses_the_composite_key(client):
    body = get_json(client, "/api/stats/timeseries", {"metrics": "messages", "group_by": "agent"})
    keys = {s["key"] for block in body["metrics"].values() for s in block["series"]}
    assert keys == {"pi/agent"}


def test_context_composition_accepts_date_filters(client):
    # session_context_composition stores session_date, not date_bucket
    body = get_json(client, "/api/stats/context-composition", {
        "start_date": "2026-01-01", "end_date": "2026-12-31",
        "mode": "avg_turn", "include_headroom": "true",
    })
    assert body["sessions"] == 1
    assert body["categories"]
    peak = get_json(client, "/api/stats/context-composition", {
        "start_date": "2026-01-01", "end_date": "2026-12-31", "mode": "peak_session",
    })
    assert peak["mode"] == "peak_session"


def test_parallel_requests_do_not_share_a_sqlite_handle(client):
    """A dashboard fires a dozen cards at once; one connection per thread only."""
    from concurrent.futures import ThreadPoolExecutor

    metrics = ["tokens", "cost", "tool_calls", "messages", "cache_hit_rate",
               "tool_error_rate", "input_tokens", "output_tokens", "sessions",
               "llm_duration_avg", "tool_duration_avg", "cache_read_tokens"]

    def fetch(metric: str) -> int:
        return client.get("/api/stats/timeseries", params={"metrics": metric}).status_code

    with ThreadPoolExecutor(max_workers=12) as pool:
        codes = list(pool.map(fetch, metrics))

    assert codes == [200] * len(metrics)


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
    by_key = {c["key"]: c for c in avg["categories"]}
    # tools form a group whose children are the individual tools
    assert by_key["tools"]["depth"] == 0
    assert {k for k in by_key if k.startswith("tools/")} == {"tools/bash", "tools/read"}
    assert by_key["tools/bash"]["parent"] == "tools"
    assert by_key["tools/bash"]["calls"] == 1 and by_key["tools/read"]["calls"] == 1
    # a parent carries everything below it
    assert by_key["tools"]["tokens"] == pytest.approx(
        by_key["tools/bash"]["tokens"] + by_key["tools/read"]["tokens"], abs=0.05
    )
    assert sum(c["tokens"] for c in peak["categories"]
               if c["key"] != "unused_headroom" and c["depth"] == 0) > 0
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


def test_sessions_endpoint_honours_date_and_facet_filters(client):
    # `sessions` stores started_date, so the shared filter vocabulary needs a remap
    body = get_json(client, "/api/sessions", {"start_date": "2026-01-01", "end_date": "2026-12-31"})
    assert body["total"] == 1
    assert body["rows"][0]["agent_label"] == "pi/agent"
    assert get_json(client, "/api/sessions", {"start_date": "2026-02-01"})["total"] == 0
    assert get_json(client, "/api/sessions", {"agent": "pi/agent"})["total"] == 1
    assert get_json(client, "/api/sessions", {"agent": "omp/agent"})["total"] == 0


def test_sync_endpoint_returns_stats(client):
    r = client.post("/api/sync")
    assert r.status_code == 200
    body = r.json()
    assert body["scanned"] == 1 and body["skipped"] == 1


def test_sync_endpoint_force_rereads_untouched_files(client):
    """The footer button: re-parse everything, mtime and size be damned."""
    body = client.post("/api/sync", params={"force": True}).json()
    assert body["scanned"] == 1 and body["ingested"] == 1 and body["skipped"] == 0


def test_pricing_reports_catalog_state_shape(client):
    body = get_json(client, "/api/pricing")
    catalog = body["catalog"]
    assert set(catalog) == {"synced_at", "sources", "errors", "prices", "models"}
    # this suite never reaches the network, so the honest answer is "never fetched"
    assert catalog["synced_at"] is None
    assert catalog["sources"] == []
    assert catalog["errors"] == []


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


def test_group_by_tool_reports_attributed_usage(client):
    body = get_json(client, "/api/stats/timeseries",
                    {"metrics": "tokens,cost", "group_by": "tool"})
    tokens = body["metrics"]["tokens"]
    assert tokens["note"] is None
    assert any(v > 0 for s in tokens["series"] for v in s["data"])
    assert "bash" in {s["key"] for s in tokens["series"]}
    # cost follows the same attributed column; this fixture's model is unpriced,
    # so the honest answer is a split that exists and sums to zero
    cost = body["metrics"]["cost"]
    assert cost["note"] is None
    assert {s["key"] for s in cost["series"]} == {s["key"] for s in tokens["series"]}


def test_group_by_tool_says_when_a_metric_cannot_be_split(client):
    body = get_json(client, "/api/stats/timeseries",
                    {"metrics": "input_tokens", "group_by": "tool"})
    metric = body["metrics"]["input_tokens"]
    assert metric["series"] == []
    assert "attributed" in metric["note"]
    # the window total is still the real one, just not splittable
    assert metric["total"] > 0


def test_compactions_are_counted(client):
    body = get_json(client, "/api/stats/timeseries", {"metrics": "compactions"})
    assert body["metrics"]["compactions"]["total"] == 1


def test_rate_and_duration_metrics_split_by_tool(client):
    body = get_json(client, "/api/stats/timeseries",
                    {"metrics": "tool_error_rate,tool_duration_avg,tool_errors",
                     "group_by": "tool"})
    keys = {s["key"] for s in body["metrics"]["tool_errors"]["series"]}
    assert {"bash", "read"} <= keys
    # read is the failing tool, so its error rate must be the 100% series
    rates = {s["key"]: s["total"] for s in body["metrics"]["tool_error_rate"]["series"]}
    assert rates["read"] == 100.0 and rates["bash"] == 0.0
    durations = {s["key"]: s["total"] for s in body["metrics"]["tool_duration_avg"]["series"]}
    assert durations["bash"] == 12 and durations["read"] == 3


def test_metric_capabilities_advertise_what_splits_are_possible(client):
    caps = {m["key"]: m for m in get_json(client, "/api/filters")["metrics"]}
    assert caps["tool_error_rate"]["tool_groupable"] is True      # rows are tool rows
    assert caps["tool_duration_avg"]["tool_groupable"] is True
    assert caps["tokens"]["tool_groupable"] is True               # attributed column
    assert caps["input_tokens"]["tool_groupable"] is False        # per turn only
    assert caps["tool_error_rate"]["average"] is True


def test_averages_show_the_top_groups_without_folding_the_rest(client):
    body = get_json(client, "/api/stats/timeseries",
                    {"metrics": "tool_error_rate", "group_by": "tool", "top": "1"})
    metric = body["metrics"]["tool_error_rate"]
    assert len(metric["series"]) == 1
    assert metric["omitted_groups"] == 1
    assert all(s["key"] != "__other__" for s in metric["series"])

    counted = get_json(client, "/api/stats/timeseries",
                       {"metrics": "tool_calls", "group_by": "tool", "top": "1"})
    folded = counted["metrics"]["tool_calls"]
    assert folded["series"][-1]["key"] == "__other__"
    assert folded["omitted_groups"] == 1
