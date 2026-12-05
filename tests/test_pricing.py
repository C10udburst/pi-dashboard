"""Pricing: nothing is hardcoded, priority decides, unknown stays unknown."""

from __future__ import annotations

import json

from pi_stats.price_sources import parse_litellm, parse_openrouter, refresh
from pi_stats.pricing import (
    PRIORITY_LITELLM,
    PRIORITY_LOCAL_CONFIG,
    PRIORITY_MANUAL,
    PricingRecord,
    PricingTable,
    upsert_all,
)
from pi_stats.model_registry import collect


def _row(conn, pattern):
    return conn.execute(
        "SELECT * FROM model_pricing WHERE model_pattern = ?", (pattern,)
    ).fetchone()


def test_empty_table_has_no_invented_prices(conn, pricing):
    assert conn.execute("SELECT count(*) c FROM model_pricing").fetchone()["c"] == 0
    price = pricing.price_for("gpt-9-turbo")
    assert price.known is False
    assert price.cost(1_000_000, 1_000_000) == 0.0


def test_higher_priority_source_wins(conn):
    upsert_all(conn, [PricingRecord("claude-x", 5, 25, 0.5, 6.25, priority=PRIORITY_LITELLM)])
    upsert_all(conn, [PricingRecord("claude-x", 1, 2, 0.1, 1.25, priority=PRIORITY_LOCAL_CONFIG)])
    upsert_all(conn, [PricingRecord("claude-x", 7, 8, 0.9, 9.9, priority=PRIORITY_LITELLM)])
    row = _row(conn, "claude-x")
    assert row["input_cost_per_mtok"] == 1 and row["priority"] == PRIORITY_LOCAL_CONFIG

    upsert_all(conn, [PricingRecord("claude-x", 3, 4, 0.3, 4.5, priority=PRIORITY_MANUAL)])
    assert _row(conn, "claude-x")["input_cost_per_mtok"] == 3


def test_exact_id_beats_glob_and_longest_glob_wins(conn):
    upsert_all(conn, [
        PricingRecord("*flash*", 9, 9, 9, 9, priority=PRIORITY_LITELLM),
        PricingRecord("qwen3-*", 2, 8, 0.2, 2, priority=PRIORITY_LITELLM),
        PricingRecord("qwen3.8-flash-next", 0, 0, 0, 0, priority=PRIORITY_LOCAL_CONFIG),
    ])
    table = PricingTable.load(conn)
    assert table.price_for("qwen3.8-flash-next").pattern == "qwen3.8-flash-next"
    assert table.price_for("qwen3-coder").pattern == "qwen3-*"
    assert table.price_for("anything-flash-lite").pattern == "*flash*"
    assert table.price_for("totally-unknown").known is False


def test_provider_prefix_and_tag_are_stripped_for_lookup(conn):
    upsert_all(conn, [PricingRecord("gpt-4o", 2.5, 10, 1.25, 2.5)])
    table = PricingTable.load(conn)
    assert table.price_for("azure/gpt-4o").known is True
    assert table.price_for("gpt-4o:2024-11").known is True


def test_bare_id_falls_back_to_namespaced_catalog_row(conn):
    # A local gateway serves the bare id; catalogues key it provider/model.
    upsert_all(conn, [
        PricingRecord("openrouter/qwen/qwen4-35b-a3b", 0.06, 0.36, 0.003, 0.0),
        PricingRecord("qwen/qwen4-35b-a3b", 0.06, 0.36, 0.003, 0.0),
    ])
    table = PricingTable.load(conn)
    price = table.price_for("qwen4-35b-a3b")
    assert price.known is True
    assert price.pattern == "qwen/qwen4-35b-a3b"  # fewest path segments win
    assert price.cost(1_000_000, 0) == 0.06


def test_exact_and_manual_rows_outrank_bare_fallback(conn):
    upsert_all(conn, [PricingRecord("qwen/qwen4-35b-a3b", 0.06, 0.36, 0.003, 0.0)])
    upsert_all(conn, [PricingRecord("qwen4-35b-a3b", 0, 0, 0, 0,
                                    priority=PRIORITY_LOCAL_CONFIG)])
    table = PricingTable.load(conn)
    assert table.price_for("qwen4-35b-a3b").pattern == "qwen4-35b-a3b"


def test_litellm_catalog_is_per_token_scaled():
    doc = {
        "claude-test": {
            "input_cost_per_token": 3e-06,
            "output_cost_per_token": 1.5e-05,
            "cache_read_input_token_cost": 3e-07,
            "cache_creation_input_token_cost": 3.75e-06,
            "max_input_tokens": 200000,
            "max_output_tokens": 64000,
        },
        "no-cost-entry": {"max_input_tokens": 100},
    }
    records, infos = parse_litellm(doc)
    assert [r.pattern for r in records] == ["claude-test"]
    assert records[0].input_per_mtok == 3.0
    assert records[0].output_per_mtok == 15.0
    assert records[0].cache_read_per_mtok == 0.3
    assert records[0].cache_write_per_mtok == 3.75
    assert infos[0].context_limit == 200000 and infos[0].max_output == 64000


def test_openrouter_catalog_stores_prefixed_and_bare_ids():
    doc = {"data": [{
        "id": "vendor/model-1",
        "name": "Vendor Model 1",
        "context_length": 131072,
        "pricing": {"prompt": "0.00000006", "completion": "0.00000018",
                    "input_cache_read": "0.000000012"},
    }]}
    records, infos = parse_openrouter(doc)
    assert {r.pattern for r in records} == {"vendor/model-1", "openrouter/vendor/model-1"}
    assert records[0].input_per_mtok == 0.06
    assert records[0].output_per_mtok == 0.18
    assert records[0].cache_read_per_mtok == 0.012
    assert infos[0].context_limit == 131072 and infos[0].gateway == "openrouter"


def test_refresh_tolerates_a_failing_source():
    def fake_fetch(url, timeout=20.0):
        if "openrouter" in url:
            raise OSError("dns down")
        return {"m": {"input_cost_per_token": 1e-06, "output_cost_per_token": 2e-06}}

    result = refresh(
        ["https://raw.githubusercontent.com/BerriAI/litellm/x.json",
         "https://openrouter.ai/api/v1/models"],
        fetch=fake_fetch,
    )
    assert len(result.records) == 1
    assert len(result.errors) == 1 and "dns down" in result.errors[0]
    assert result.sources == ["https://raw.githubusercontent.com/BerriAI/litellm/x.json"]


def test_local_models_json_contributes_limits_and_declared_costs(tmp_path):
    agent = tmp_path / ".pi" / "web"
    agent.mkdir(parents=True)
    (agent / "models.json").write_text(json.dumps({
        "providers": {
            "llm": {
                "name": "EVO-X2 LLM Gateway",
                "apiKey": "SECRET-DO-NOT-READ",
                "baseUrl": "https://example.invalid/v1",
                "models": [
                    {"id": "local-1", "name": "Local One", "contextWindow": 262144},
                    {"id": "local-2", "contextWindow": 32768,
                     "cost": {"input": 0.1, "output": 0.4, "cacheRead": 0.01, "cacheWrite": 0}},
                ],
            }
        }
    }), encoding="utf-8")
    (agent / "litellm-models.json").write_text(json.dumps({
        "models": [{"id": "routed/x", "contextWindow": 131072, "provider": "openrouter",
                    "cost": {"input": 0.6, "output": 2.4, "cacheRead": 0.06, "cacheWrite": 0}}]
    }), encoding="utf-8")

    records, infos, labels, stats = collect([tmp_path / ".pi"])

    # litellm-models.json is extension output: no prices, no context windows.
    assert {i.model_id for i in infos} == {"local-1", "local-2"}
    assert {r.pattern for r in records} == {"local-2"}   # local-1 declares no cost
    assert labels == {"llm": "EVO-X2 LLM Gateway"}
    assert stats["priced"] == 1
    # secrets never travel anywhere
    from dataclasses import asdict

    blob = json.dumps([asdict(r) for r in records] + [asdict(i) for i in infos] + [labels])
    assert "SECRET" not in blob and "example.invalid" not in blob


def test_ingest_model_configs_persists(conn, tmp_path):
    agent = tmp_path / ".pi" / "agent"
    agent.mkdir(parents=True)
    (agent / "models.json").write_text(json.dumps(
        {"providers": {"gw": {"name": "Home GW", "models": [
            {"id": "m1", "contextWindow": 65536, "cost": {"input": 1, "output": 2}}]}}}),
        encoding="utf-8")

    from pi_stats.model_registry import get_gateway_labels, ingest_model_configs

    ingest_model_configs(conn, [tmp_path / ".pi"])
    conn.commit()
    assert _row(conn, "m1")["input_cost_per_mtok"] == 1
    assert PricingTable.load(conn).context_limit("m1", 4096) == 65536
    assert PricingTable.load(conn).context_limit("missing", 4096) == 4096
    assert get_gateway_labels(conn) == {"gw": "Home GW"}
