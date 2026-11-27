"""Aggregation queries behind the API.

Everything filters events by date bucket + agent + gateway + model + project
path and reads only indexed columns, so the dashboard never re-parses JSONL.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from .db import CATEGORIES

WEEK_FMT = "%Y-W%V"


@dataclass(slots=True)
class Filters:
    start_date: str | None = None
    end_date: str | None = None
    agents: list[str] = field(default_factory=list)
    gateways: list[str] = field(default_factory=list)
    models: list[str] = field(default_factory=list)
    paths: list[str] = field(default_factory=list)

    @classmethod
    def parse(cls, start_date=None, end_date=None, agent=None, gateway=None,
              model=None, path=None) -> "Filters":
        def multi(value) -> list[str]:
            if value is None:
                return []
            if isinstance(value, (list, tuple, set)):
                items = list(value)
            else:
                items = str(value).split(",")
            return [str(v).strip() for v in items if str(v).strip()]

        return cls(
            start_date=(start_date or None),
            end_date=(end_date or None),
            agents=multi(agent),
            gateways=multi(gateway),
            models=multi(model),
            paths=multi(path),
        )


def where(f: Filters, alias: str = "e") -> tuple[str, list]:
    clauses: list[str] = []
    params: list = []
    if f.start_date:
        clauses.append(f"{alias}.date_bucket >= ?")
        params.append(f.start_date)
    if f.end_date:
        clauses.append(f"{alias}.date_bucket <= ?")
        params.append(f.end_date)
    for column, values in (
        ("agent_name", f.agents),
        ("llm_gateway", f.gateways),
        ("model", f.models),
        ("resolved_disk_path", f.paths),
    ):
        if values:
            placeholders = ",".join("?" * len(values))
            clauses.append(f"{alias}.{column} IN ({placeholders})")
            params.extend(values)
    return (" AND ".join(clauses), params)


# --- metric registry ---------------------------------------------------------


@dataclass(frozen=True)
class Metric:
    key: str
    label: str
    expr: str            # SQL aggregate over the filtered rows
    condition: str       # extra WHERE restricting the metric's rows
    unit: str = "count"  # count | tokens | usd | ms | percent
    denominator: str | None = None  # for percent metrics (SQL aggregate)
    groupable: bool = True


_ALL = "1=1"
_MESSAGE = "e.event_type = 'message'"
_ASSISTANT = "e.event_type = 'message' AND e.role = 'assistant'"
_TOOL = "e.event_type = 'tool_call'"

METRICS: dict[str, Metric] = {
    m.key: m
    for m in [
        Metric("tool_calls", "Tool calls", "COUNT(*)", _TOOL),
        Metric("tool_errors", "Tool call errors", "COALESCE(SUM(e.is_error), 0)", _TOOL),
        Metric("tool_error_rate", "Tool error rate",
               "COALESCE(SUM(e.is_error), 0)", _TOOL, "percent", "COUNT(*)"),
        Metric("messages", "Messages", "COUNT(*)", _MESSAGE),
        Metric("user_messages", "User messages", "COUNT(*)", f"{_MESSAGE} AND e.role = 'user'"),
        Metric("assistant_messages", "Assistant messages", "COUNT(*)", _ASSISTANT),
        Metric("tokens", "Total tokens",
               "COALESCE(SUM(e.input_tokens + e.output_tokens + e.cache_read_tokens"
               " + e.cache_write_tokens), 0)", _MESSAGE, "tokens"),
        Metric("input_tokens", "Input tokens", "COALESCE(SUM(e.input_tokens), 0)",
               _MESSAGE, "tokens"),
        Metric("output_tokens", "Output tokens", "COALESCE(SUM(e.output_tokens), 0)",
               _MESSAGE, "tokens"),
        Metric("cache_read_tokens", "Cache read tokens", "COALESCE(SUM(e.cache_read_tokens), 0)",
               _MESSAGE, "tokens"),
        Metric("cache_write_tokens", "Cache write tokens", "COALESCE(SUM(e.cache_write_tokens), 0)",
               _MESSAGE, "tokens"),
        Metric("cache_hit_rate", "Cache hit rate", "COALESCE(SUM(e.cache_read_tokens), 0)",
               _MESSAGE, "percent",
               "COALESCE(SUM(e.input_tokens + e.cache_read_tokens + e.cache_write_tokens), 0)"),
        Metric("cost", "Cost", "COALESCE(SUM(e.cost_usd), 0)", _MESSAGE, "usd"),
        Metric("sessions", "Active sessions", "COUNT(DISTINCT e.session_uuid)", _ALL),
        Metric("tool_duration_avg", "Tool duration (avg)",
               "COALESCE(AVG(NULLIF(e.duration_ms, 0)), 0)", f"{_TOOL} AND e.duration_ms > 0", "ms",
               groupable=False),
        Metric("tool_duration_sum", "Tool time", "COALESCE(SUM(e.duration_ms), 0)", _TOOL, "ms"),
        Metric("llm_duration_avg", "LLM latency (avg)",
               "COALESCE(AVG(NULLIF(e.duration_ms, 0)), 0)",
               f"{_ASSISTANT} AND e.duration_ms > 0", "ms", groupable=False),
        Metric("attributed_tokens", "Attributed tokens",
               "COALESCE(SUM(e.attributed_tokens), 0)", _TOOL, "tokens"),
        Metric("attributed_cost", "Attributed cost",
               "COALESCE(SUM(e.attributed_cost_usd), 0)", _TOOL, "usd"),
    ]
}

GROUPS: dict[str, tuple[str, str]] = {
    "none": (None, None),
    "model": ("e.model", "model"),
    "gateway": ("e.llm_gateway", "llm_gateway"),
    "tool": ("e.tool_name", "tool_name"),
    "role": ("e.role", "role"),
    "agent": ("e.agent_name", "agent_name"),
    "path": ("e.resolved_disk_path", "resolved_disk_path"),
}

BUCKET_FORMATS = {
    "day": "%Y-%m-%d",
    "week": WEEK_FMT,
    "month": "%Y-%m",
}


def bucketize(mode: str) -> str:
    """SQL expression turning `date_bucket` into a day/week/month label."""
    if mode == "month":
        return "substr(e.date_bucket, 1, 7)"
    if mode == "week":
        return f"strftime('{WEEK_FMT}', e.date_bucket)"
    return "e.date_bucket"


def _date_range(f: Filters) -> tuple[date, date] | None:
    if not (f.start_date and f.end_date):
        return None
    try:
        start = datetime.strptime(f.start_date, "%Y-%m-%d").date()
        end = datetime.strptime(f.end_date, "%Y-%m-%d").date()
    except ValueError:
        return None
    if end < start:
        start, end = end, start
    return start, end


def _axis(mode: str, span: tuple[date, date] | None, present: list[str]) -> list[str]:
    """Dense bucket axis; missing days still show up as zeros on the heatmap."""
    if span is None:
        return sorted(set(present))
    start, end = span
    labels: list[str] = []
    cur = start
    if mode == "month":
        while cur <= end:
            labels.append(cur.strftime("%Y-%m"))
            cur = (cur.replace(day=1) + timedelta(days=32)).replace(day=1)
        return sorted(set(labels))
    if mode == "week":
        seen: set[str] = set()
        while cur <= end:
            label = cur.strftime(WEEK_FMT)
            if label not in seen:
                seen.add(label)
                labels.append(label)
            cur += timedelta(days=1)
        return labels
    while cur <= end:
        labels.append(cur.strftime("%Y-%m-%d"))
        cur += timedelta(days=1)
    return labels


def timeseries(
    conn: sqlite3.Connection,
    f: Filters,
    metrics: list[str],
    *,
    bucket: str = "day",
    group_by: str = "none",
    top: int = 10,
) -> dict:
    """Per-bucket values for each metric, optionally split by a dimension."""
    base_sql, base_params = where(f)
    mode = bucket if bucket in BUCKET_FORMATS else "day"
    group_col, _ = GROUPS.get(group_by, GROUPS["none"])
    axis = _axis(mode, _date_range(f), [
        r["b"] for r in conn.execute(
            f"SELECT {bucketize(mode)} AS b FROM events e WHERE {base_sql or '1=1'}"
            f" GROUP BY 1 ORDER BY 1", base_params
        ).fetchall()
    ])

    out: dict[str, dict] = {}
    for key in metrics:
        metric = METRICS.get(key)
        if metric is None:
            continue
        cond = metric.condition
        sql_cond = f"{base_sql} AND {cond}" if base_sql else cond
        if group_col is None or not metric.groupable:
            rows = conn.execute(
                f"""SELECT {bucketize(mode)} AS b,
                           {metric.expr} AS v,
                           {metric.denominator or '0'} AS d
                    FROM events e WHERE {sql_cond} GROUP BY b""",
                base_params,
            ).fetchall()
            by_bucket = {r["b"]: r for r in rows}
            values = [_metric_value(metric, by_bucket.get(b)) for b in axis]
            out[key] = {
                "key": key,
                "label": metric.label,
                "unit": metric.unit,
                "group_by": None if group_col is None or not metric.groupable else group_by,
                "total": _metric_total(conn, base_sql, base_params, metric),
                "series": [{"key": "all", "label": metric.label,
                            "total": series_total(metric, values,
                                                  _metric_total(conn, base_sql, base_params, metric)),
                            "data": values}],
            }
            continue

        rows = conn.execute(
            f"""SELECT {bucketize(mode)} AS b, {group_col} AS k,
                       {metric.expr} AS v, {metric.denominator or '0'} AS d
                FROM events e WHERE {sql_cond} AND {group_col} IS NOT NULL
                GROUP BY b, k""",
            base_params,
        ).fetchall()
        totals: dict[str, float] = {}
        per_key: dict[str, dict[str, float]] = {}
        for r in rows:
            value = _metric_value(metric, r)
            k = r["k"] or "unknown"
            per_key.setdefault(k, {})[r["b"]] = value
            totals[k] = totals.get(k, 0.0) + value

        ranked = sorted(totals.items(), key=lambda kv: kv[1], reverse=True)
        keep = [k for k, _ in ranked[: max(top, 1)]]
        rest = [k for k, _ in ranked[max(top, 1):]]
        series = [
            {"key": k, "label": k, "total": round(totals[k], 4),
             "data": [round(per_key[k].get(b, 0.0), 4) for b in axis]}
            for k in keep
        ]
        if rest:
            merged = {b: round(sum(per_key[k].get(b, 0.0) for k in rest), 4) for b in axis}
            series.append({"key": "__other__", "label": f"Other ({len(rest)})",
                           "total": round(sum(totals[k] for k in rest), 4),
                           "data": [merged.get(b, 0.0) for b in axis]})
        out[key] = {
            "key": key,
            "label": metric.label,
            "unit": metric.unit,
            "group_by": group_by,
            "total": _metric_total(conn, base_sql, base_params, metric),
            "series": series,
        }
    return {"bucket": mode, "buckets": axis, "metrics": out}


def series_total(metric: Metric, values: list[float], overall: float) -> float:
    """Percent metrics aggregate as the overall ratio, not a sum of ratios."""
    return overall if metric.unit == "percent" else round(sum(values), 4)


def _metric_value(metric: Metric, row) -> float:
    if row is None:
        return 0.0
    raw = float(row["v"] or 0.0)
    if metric.denominator:
        den = float(row["d"] or 0.0)
        return round(raw / den * 100.0, 4) if den > 0 else 0.0
    return round(raw, 6)


def _metric_total(conn: sqlite3.Connection, base_sql: str, base_params: list,
                  metric: Metric) -> float:
    cond = metric.condition
    sql_cond = f"{base_sql} AND {cond}" if base_sql else cond
    denom = metric.denominator
    row = conn.execute(
        f"""SELECT {metric.expr} AS v, {denom or '0'} AS d
            FROM events e WHERE {sql_cond}""",
        base_params,
    ).fetchone()
    return _metric_value(metric, row)


def summary(conn: sqlite3.Connection, f: Filters, metrics: list[str] | None = None) -> dict:
    """KPI strip values plus the previous-period comparison."""
    keys = metrics or ["tokens", "cost", "cache_hit_rate", "tool_error_rate", "tool_calls",
                       "messages", "sessions", "llm_duration_avg"]
    base_sql, base_params = where(f)
    out: dict[str, dict] = {}
    for key in keys:
        metric = METRICS.get(key)
        if metric is None:
            continue
        current = _metric_total(conn, base_sql, base_params, metric)
        prev_sql, prev_params = _previous_period(conn, f)
        previous = _metric_total(conn, prev_sql, prev_params, metric) if prev_sql else 0.0
        delta = None
        if previous:
            delta = round((current - previous) / previous * 100.0, 2)
        out[key] = {
            "key": key,
            "label": metric.label,
            "unit": metric.unit,
            "value": current,
            "previous": previous,
            "delta_pct": delta,
        }
    coverage = conn.execute(
        f"""SELECT COALESCE(SUM(CASE WHEN e.cost_source <> 'unknown' THEN
                       e.input_tokens + e.output_tokens + e.cache_read_tokens + e.cache_write_tokens
                       ELSE 0 END), 0) AS priced,
                   COALESCE(SUM(e.input_tokens + e.output_tokens + e.cache_read_tokens
                       + e.cache_write_tokens), 0) AS total
            FROM events e
            WHERE {base_sql or '1=1'} AND e.event_type = 'message'""",
        base_params,
    ).fetchone()
    total_tokens = float(coverage["total"] or 0)
    out["_cost_coverage"] = {
        "key": "_cost_coverage",
        "label": "Priced tokens",
        "unit": "percent",
        "value": round(float(coverage["priced"] or 0) / total_tokens * 100.0, 2) if total_tokens else 0.0,
        "previous": 0.0,
        "delta_pct": None,
    }
    return out


def _previous_period(conn: sqlite3.Connection, f: Filters) -> tuple[str, list] | tuple[None, None]:
    """Same-length window immediately before the selected range."""
    if not (f.start_date and f.end_date):
        return None, None
    try:
        start = datetime.strptime(f.start_date, "%Y-%m-%d").date()
        end = datetime.strptime(f.end_date, "%Y-%m-%d").date()
    except ValueError:
        return None, None
    span = (end - start).days + 1
    prev = Filters(
        start_date=(start - timedelta(days=span)).strftime("%Y-%m-%d"),
        end_date=(start - timedelta(days=1)).strftime("%Y-%m-%d"),
        agents=f.agents, gateways=f.gateways, models=f.models, paths=f.paths,
    )
    return where(prev)


# --- dimension tables --------------------------------------------------------

DIMENSIONS: dict[str, tuple[str, str]] = {
    # dimension -> (event column, row filter)
    "tools": ("e.tool_name", _TOOL),
    "models": ("e.model", _ASSISTANT),
    "gateways": ("e.llm_gateway", _ASSISTANT),
    "projects": ("e.resolved_disk_path", _ALL),
    "agents": ("e.agent_name", _ALL),
}


def dimension_table(conn: sqlite3.Connection, dimension: str, f: Filters,
                    *, sort_by: str = "calls", order: str = "desc",
                    bucket: str = "day", limit: int | None = None) -> dict:
    if dimension not in DIMENSIONS:
        raise KeyError(dimension)
    col, row_filter = DIMENSIONS[dimension]
    base_sql, base_params = where(f)
    cond = f"{base_sql} AND {row_filter}" if base_sql else row_filter
    mode = bucket if bucket in BUCKET_FORMATS else "day"

    rows = conn.execute(
        f"""SELECT {col} AS key,
                   COUNT(*) AS calls,
                   COALESCE(SUM(e.is_error), 0) AS errors,
                   COALESCE(SUM(e.args_chars), 0) AS args_chars,
                   COALESCE(SUM(e.result_chars), 0) AS result_chars,
                   COALESCE(SUM(e.attributed_tokens), 0) AS attributed_tokens,
                   COALESCE(SUM(e.attributed_cost_usd), 0) AS attributed_cost,
                   COALESCE(SUM(e.input_tokens), 0) AS input_tokens,
                   COALESCE(SUM(e.output_tokens), 0) AS output_tokens,
                   COALESCE(SUM(e.cache_read_tokens), 0) AS cache_read_tokens,
                   COALESCE(SUM(e.cache_write_tokens), 0) AS cache_write_tokens,
                   COALESCE(SUM(e.cost_usd), 0) AS cost_usd,
                   COUNT(DISTINCT e.session_uuid) AS sessions,
                   COUNT(DISTINCT CASE WHEN e.event_type = 'tool_call' THEN e.tool_name END) AS tool_kinds,
                   COALESCE(AVG(NULLIF(e.duration_ms, 0)), 0) AS avg_duration_ms,
                   MAX(e.timestamp) AS last_used_at
            FROM events e WHERE {cond} AND {col} IS NOT NULL
            GROUP BY key""",
        base_params,
    ).fetchall()

    # p95 of the latency distribution, computed in SQLite with a tile window.
    p95: dict[str, float] = {}
    if dimension in ("tools", "models", "gateways"):
        for r in conn.execute(
            f"""SELECT k, MIN(duration_ms) AS p95 FROM (
                    SELECT {col} AS k, e.duration_ms AS duration_ms,
                           NTILE(20) OVER (PARTITION BY {col} ORDER BY e.duration_ms) AS tile
                    FROM events e
                    WHERE {cond} AND e.duration_ms > 0 AND {col} IS NOT NULL)
                WHERE tile = 20 GROUP BY k""",
            base_params,
        ).fetchall():
            p95[r["k"] or "unknown"] = float(r["p95"] or 0.0)

    axis = _axis(mode, _date_range(f), [
        r["b"] for r in conn.execute(
            f"SELECT {bucketize(mode)} AS b FROM events e WHERE {cond} GROUP BY 1",
            base_params,
        ).fetchall()
    ])
    spark: dict[str, dict[str, int]] = {}
    for r in conn.execute(
        f"""SELECT {bucketize(mode)} AS b, {col} AS k, COUNT(*) AS n,
                   COALESCE(SUM(e.is_error), 0) AS errs
            FROM events e WHERE {cond} AND {col} IS NOT NULL GROUP BY b, k""",
        base_params,
    ).fetchall():
        spark.setdefault(r["k"] or "unknown", {})[r["b"]] = int(r["n"] or 0)

    total_calls = sum(int(r["calls"] or 0) for r in rows) or 1
    total_cost = sum(float(r["cost_usd"] or 0) for r in rows) or 0.0
    total_attr_cost = sum(float(r["attributed_cost"] or 0) for r in rows) or 0.0
    items = []
    for r in rows:
        key = r["key"] or "unknown"
        calls = int(r["calls"] or 0)
        errors = int(r["errors"] or 0)
        tokens = (int(r["input_tokens"] or 0) + int(r["output_tokens"] or 0)
                  + int(r["cache_read_tokens"] or 0) + int(r["cache_write_tokens"] or 0))
        cache_denom = (int(r["input_tokens"] or 0) + int(r["cache_read_tokens"] or 0)
                       + int(r["cache_write_tokens"] or 0))
        items.append({
            "key": key,
            "label": key.split("/")[-1] if dimension in ("models", "gateways") else key,
            "calls": calls,
            "call_share": round(calls / total_calls * 100.0, 2),
            "errors": errors,
            "error_rate": round(errors / calls * 100.0, 2) if calls else 0.0,
            "args_chars": int(r["args_chars"] or 0),
            "result_chars": int(r["result_chars"] or 0),
            "result_per_call": round(int(r["result_chars"] or 0) / calls, 1) if calls else 0.0,
            "attributed_tokens": int(r["attributed_tokens"] or 0),
            "attributed_cost": round(float(r["attributed_cost"] or 0.0), 6),
            "attributed_cost_share": (round(float(r["attributed_cost"] or 0.0) / total_attr_cost
                                            * 100.0, 2) if total_attr_cost else 0.0),
            "tokens": tokens,
            "cost": round(float(r["cost_usd"] or 0.0), 6),
            "cost_share": round(float(r["cost_usd"] or 0.0) / total_cost * 100.0, 2) if total_cost else 0.0,
            "cache_hit_rate": (round(int(r["cache_read_tokens"] or 0) / cache_denom * 100.0, 2)
                               if cache_denom else 0.0),
            "sessions": int(r["sessions"] or 0),
            "tool_kinds": int(r["tool_kinds"] or 0),
            "avg_duration_ms": round(float(r["avg_duration_ms"] or 0.0), 1),
            "p95_duration_ms": p95.get(key, 0.0),
            "last_used_at": r["last_used_at"],
            "sparkline": {"buckets": axis, "values": [spark.get(key, {}).get(b, 0) for b in axis]},
        })

    sortable = {"key", "calls", "call_share", "errors", "error_rate", "args_chars",
                "result_chars", "result_per_call", "attributed_tokens", "attributed_cost",
                "attributed_cost_share", "tokens", "cost", "cost_share", "cache_hit_rate",
                "sessions", "avg_duration_ms", "p95_duration_ms", "last_used_at"}
    sort_key = sort_by if sort_by in sortable else "calls"
    items.sort(key=lambda d: (d[sort_key] is None, d[sort_key]),
               reverse=(order.lower() == "desc"))
    if limit:
        items = items[:limit]
    return {"dimension": dimension, "sort_by": sort_key, "order": order.lower(),
            "buckets": axis, "total_rows": len(items), "rows": items}


# --- context composition -----------------------------------------------------

CONTEXT_LABELS = {
    "system_prompt": "Base system prompt",
    "agents_md": "AGENTS.md / project rules",
    "injected_context": "Injected context",
    "user_messages": "User messages",
    "agent_messages": "Agent messages",
    "tool_calls": "Tool call arguments",
    "tool_outputs": "Tool outputs",
}

_PEAK_COLS = {c: f"peak_{c}" for c in CATEGORIES}
_AVG_COLS = {c: f"avg_{c}" for c in CATEGORIES}


def context_composition(
    conn: sqlite3.Connection,
    f: Filters,
    *,
    mode: str = "avg_turn",
    include_headroom: bool = True,
) -> dict:
    """Average context-window footprint across all matching sessions."""
    cols = _AVG_COLS if mode != "peak_session" else _PEAK_COLS
    select = ", ".join(
        [f"AVG({cols[c]}) AS {c}" for c in CATEGORIES]
        + ["AVG(avg_prompt_tokens) AS avg_prompt" if mode != "peak_session"
           else "AVG(peak_prompt_tokens) AS avg_prompt",
           "AVG(max_context_limit) AS context_limit",
           "COUNT(*) AS sessions"]
    )
    base_sql, base_params = where(f, alias="s")
    row = conn.execute(
        f"""SELECT {select} FROM session_context_composition s
            WHERE {base_sql or '1=1'}""",
        base_params,
    ).fetchone()

    values = {c: float(row[c] or 0.0) for c in CATEGORIES} if row else {c: 0.0 for c in CATEGORIES}
    total = sum(values.values())
    headroom = 0.0
    limit = float(row["context_limit"] or 0.0) if row and row["context_limit"] else 0.0
    prompt = float(row["avg_prompt"] or 0.0) if row else 0.0
    if include_headroom and limit > total:
        headroom = limit - total

    children = _tool_output_children(conn, f, mode)
    tool_total = sum(v["tokens"] for v in children.values())
    categories = []
    for key in CATEGORIES:
        tokens = values[key]
        entry = {
            "key": key,
            "label": CONTEXT_LABELS[key],
            "tokens": round(tokens, 2),
            "pct": round(tokens / total * 100.0, 2) if total else 0.0,
        }
        if key == "tool_outputs" and children:
            entry["children"] = [
                {"key": f"tool:{name}", "label": name, "tokens": round(v["tokens"], 2),
                 "pct": round(v["tokens"] / tool_total * 100.0, 2) if tool_total else 0.0,
                 "calls": v["calls"]}
                for name, v in sorted(children.items(), key=lambda kv: -kv[1]["tokens"])
            ]
        categories.append(entry)
    if headroom > 0:
        grand = total + headroom
        for entry in categories:
            entry["pct"] = round(entry["tokens"] / grand * 100.0, 2) if grand else 0.0
        categories.append({
            "key": "unused_headroom", "label": "Unused headroom",
            "tokens": round(headroom, 2),
            "pct": round(headroom / grand * 100.0, 2) if grand else 0.0,
        })

    return {
        "mode": mode if mode in ("avg_turn", "peak_session") else "avg_turn",
        "sessions": int(row["sessions"] or 0) if row else 0,
        "mean_prompt_tokens": round(prompt, 2),
        "context_limit": round(limit, 0),
        "total_tokens": round(total + headroom, 2),
        "used_tokens": round(total, 2),
        "categories": categories,
    }


def _tool_output_children(conn: sqlite3.Connection, f: Filters, mode: str) -> dict[str, dict]:
    """Merge the per-session tool breakdown into averaged sub-blocks."""
    json_col = "avg_tool_outputs_json" if mode != "peak_session" else "peak_tool_outputs_json"
    base_sql, base_params = where(f, alias="s")
    counts = _tool_call_counts(conn, f)
    acc: dict[str, float] = {}
    seen = 0
    for r in conn.execute(
        f"""SELECT s.{json_col} AS j, COUNT(*) OVER () AS n
            FROM session_context_composition s WHERE {base_sql or '1=1'}""",
        base_params,
    ).fetchall():
        try:
            data = json.loads(r["j"] or "{}")
        except json.JSONDecodeError:
            continue
        seen += 1
        for name, tokens in data.items():
            acc[name] = acc.get(name, 0.0) + float(tokens or 0.0)
    n = seen or 1
    return {
        name: {"tokens": tokens / n, "calls": counts.get(name, 0)}
        for name, tokens in acc.items()
    }


def _tool_call_counts(conn: sqlite3.Connection, f: Filters) -> dict[str, int]:
    base_sql, base_params = where(f)
    return {
        r["tool_name"]: int(r["n"])
        for r in conn.execute(
            f"""SELECT e.tool_name, COUNT(*) AS n FROM events e
                WHERE {base_sql or '1=1'} AND e.event_type = 'tool_call'
                GROUP BY e.tool_name""",
            base_params,
        ).fetchall()
    }


# --- filter catalogue --------------------------------------------------------


def available_filters(conn: sqlite3.Connection) -> dict:
    def distinct(column: str, table: str = "sessions") -> list[dict]:
        rows = conn.execute(
            f"SELECT {column} AS v, COUNT(*) AS n FROM {table} WHERE {column} IS NOT NULL"
            f" AND {column} <> '' GROUP BY 1 ORDER BY n DESC"
        ).fetchall()
        return [{"value": r["v"], "count": int(r["n"])} for r in rows]

    span = conn.execute(
        "SELECT MIN(date_bucket) AS mn, MAX(date_bucket) AS mx FROM events"
    ).fetchone()
    gateways = distinct("llm_gateway")
    labels = {}
    try:
        from .model_registry import get_gateway_labels

        labels = get_gateway_labels(conn)
    except Exception:  # pragma: no cover
        labels = {}
    for g in gateways:
        g["label"] = labels.get(g["value"], g["value"])
    return {
        "agents": distinct("agent_name"),
        "gateways": gateways,
        "models": distinct("primary_model"),
        "paths": distinct("resolved_disk_path"),
        "min_date": span["mn"] if span else None,
        "max_date": span["mx"] if span else None,
        "gateway_labels": labels,
        "metrics": [{"key": m.key, "label": m.label, "unit": m.unit,
                     "groupable": m.groupable} for m in METRICS.values()],
        "groups": [k for k in GROUPS if k != "none"],
    }
