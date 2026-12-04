/** Typed client for the FastAPI endpoints. Same origin: no base URL, no CORS. */

export interface FilterParams {
  start?: string | null;
  end?: string | null;
  agents?: string[];
  gateways?: string[];
  models?: string[];
  paths?: string[];
}

export interface FacetItem {
  value: string;
  count: number;
  label?: string;
}

export interface MetricMeta {
  key: string;
  label: string;
  unit: string;
  groupable: boolean;
  /** usage is attributed per tool call only for these metrics */
  tool_groupable: boolean;
  /** ratio or average: groups are shown on their own, never folded into a total */
  average: boolean;
}

export interface FiltersPayload {
  agents: FacetItem[];
  gateways: FacetItem[];
  models: FacetItem[];
  paths: FacetItem[];
  min_date: string | null;
  max_date: string | null;
  gateway_labels: Record<string, string>;
  metrics: MetricMeta[];
  groups: string[];
}

export interface Series {
  key: string;
  label: string;
  total: number;
  data: number[];
}

export interface MetricBlock {
  key: string;
  label: string;
  unit: string;
  group_by: string | null;
  /** why a grouping came back empty, e.g. tokens cannot be split by role */
  note: string | null;
  /** groups left out of the chart because only the top N are plotted */
  omitted_groups: number;
  total: number;
  series: Series[];
}

export interface TimeseriesPayload {
  bucket: string;
  buckets: string[];
  metrics: Record<string, MetricBlock>;
}

export interface KpiItem {
  key: string;
  label: string;
  unit: string;
  value: number;
  previous: number;
  delta_pct: number | null;
}

export interface CompositionCategory {
  /** category path: `agent_messages`, `tools/bash`, `tools/mcp/organizeer/list_tasks` */
  key: string;
  /** last path segment */
  segment: string;
  label: string;
  parent: string | null;
  depth: number;
  tokens: number;
  pct: number;
  calls: number;
}

export interface CompositionPayload {
  mode: string;
  sessions: number;
  mean_prompt_tokens: number;
  context_limit: number;
  total_tokens: number;
  used_tokens: number;
  categories: CompositionCategory[];
}

export interface TableRow {
  key: string;
  label: string;
  calls: number;
  call_share: number;
  errors: number;
  error_rate: number;
  args_chars: number;
  result_chars: number;
  result_per_call: number;
  attributed_tokens: number;
  attributed_cost: number;
  attributed_cost_share: number;
  tokens: number;
  cost: number;
  cost_share: number;
  cache_hit_rate: number;
  sessions: number;
  tool_kinds: number;
  avg_duration_ms: number;
  p95_duration_ms: number;
  last_used_at: string | null;
  sparkline: { buckets: string[]; values: number[] };
}

export interface TablePayload {
  dimension: string;
  sort_by: string;
  order: string;
  buckets: string[];
  /** every matching row, before paging */
  total_rows: number;
  offset: number;
  limit: number;
  row_count: number;
  rows: TableRow[];
}

export interface PricingRow {
  model_pattern: string;
  input_cost_per_mtok: number;
  output_cost_per_mtok: number;
  cache_read_cost_per_mtok: number;
  cache_write_cost_per_mtok: number;
  priority: number;
  note: string | null;
}

export interface ResolvedPricing {
  model: string;
  known: boolean;
  matched_pattern: string | null;
  input_cost_per_mtok: number;
  output_cost_per_mtok: number;
  cache_read_cost_per_mtok: number;
  cache_write_cost_per_mtok: number;
  context_limit: number;
}

export interface CatalogState {
  /** unix seconds of the last catalogue fetch, null when never fetched */
  synced_at: number | null;
  sources: string[];
  errors: string[];
  prices: number;
  models: number;
}

export interface HealthPayload {
  status: string;
  version: string;
  roots: string[];
  db_path: string;
  static_dir: string | null;
  poll_interval: number;
  scheduler: string | null;
  counts: { sessions: number; events: number; files: number; last_parsed: number | null };
  last_sync: Record<string, unknown> & {
    scanned?: number;
    ingested?: number;
    resumed?: number;
    skipped?: number;
    removed?: number;
    errors?: number;
    duration_ms?: number;
  };
}

export interface SessionRow {
  session_uuid: string;
  agent_name: string;
  /** root word, e.g. "pi" or "omp" */
  source_label: string;
  /** composite identity shown in tables: `pi/agent`, `omp/agent`, `pi/web` */
  agent_label: string;
  source_root: string;
  resolved_disk_path: string;
  llm_gateway: string | null;
  primary_model: string | null;
  title: string | null;
  started_at: string | null;
  ended_at: string | null;
  turn_count: number;
  user_turn_count: number;
  tool_call_count: number;
  total_tokens: number;
  cost_usd: number;
}

export function toParams(f: FilterParams, extra?: Record<string, string | number | undefined>): URLSearchParams {
  const p = new URLSearchParams();
  if (f.start) p.set('start_date', f.start);
  if (f.end) p.set('end_date', f.end);
  if (f.agents?.length) p.set('agent', f.agents.join(','));
  if (f.gateways?.length) p.set('gateway', f.gateways.join(','));
  if (f.models?.length) p.set('model', f.models.join(','));
  if (f.paths?.length) p.set('path', f.paths.join(','));
  for (const [k, v] of Object.entries(extra ?? {})) {
    if (v !== undefined && v !== '') p.set(k, String(v));
  }
  return p;
}

async function getJSON<T>(path: string, params?: URLSearchParams, signal?: AbortSignal): Promise<T> {
  const url = params && params.toString() ? `${path}?${params.toString()}` : path;
  const res = await fetch(url, { signal, headers: { accept: 'application/json' } });
  if (!res.ok) {
    const body = await res.text().catch(() => '');
    throw new Error(`${res.status} ${res.statusText} — ${body.slice(0, 240)}`);
  }
  return (await res.json()) as T;
}

export const api = {
  health: (signal?: AbortSignal) => getJSON<HealthPayload>('/api/health', undefined, signal),
  filters: (signal?: AbortSignal) => getJSON<FiltersPayload>('/api/filters', undefined, signal),
  timeseries: (
    f: FilterParams,
    metrics: string[],
    bucket = 'day',
    groupBy = 'none',
    signal?: AbortSignal,
  ) =>
    getJSON<TimeseriesPayload>(
      '/api/stats/timeseries',
      toParams(f, { metrics: metrics.join(','), bucket, group_by: groupBy }),
      signal,
    ),
  summary: (f: FilterParams, signal?: AbortSignal) =>
    getJSON<Record<string, KpiItem>>('/api/stats/summary', toParams(f), signal),
  composition: (f: FilterParams, mode: string, includeHeadroom = true, signal?: AbortSignal) =>
    getJSON<CompositionPayload>(
      '/api/stats/context-composition',
      toParams(f, { mode, include_headroom: String(includeHeadroom) }),
      signal,
    ),
  table: (
    dimension: string,
    f: FilterParams,
    sortBy = 'calls',
    order: 'asc' | 'desc' = 'desc',
    bucket = 'day',
    limit = 0,
    offset = 0,
    signal?: AbortSignal,
  ) =>
    getJSON<TablePayload>(
      `/api/tables/${dimension}`,
      toParams(f, {
        sort_by: sortBy,
        order,
        bucket,
        limit: limit || undefined,
        offset: offset || undefined,
      }),
      signal,
    ),
  sessions: (f: FilterParams, limit = 40, offset = 0, signal?: AbortSignal) =>
    getJSON<{ total: number; rows: SessionRow[] }>(
      '/api/sessions',
      toParams(f, { limit, offset }),
      signal,
    ),
  pricing: (query?: string, limit = 400, signal?: AbortSignal) =>
    getJSON<{ rows: PricingRow[]; gateway_labels: Record<string, string>; catalog: CatalogState }>(
      '/api/pricing',
      toParams({}, { query, limit }),
      signal,
    ),
  pricingResolved: (model: string, signal?: AbortSignal) =>
    getJSON<ResolvedPricing>(`/api/pricing/resolved/${encodeURIComponent(model)}`, undefined, signal),
  setPricing: (pattern: string, payload: Omit<PricingRow, 'model_pattern'>) =>
    fetch(`/api/pricing/${encodeURIComponent(pattern)}`, {
      method: 'PUT',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify(payload),
    }).then(async (r) => {
      if (!r.ok) throw new Error(`${r.status} ${await r.text().catch(() => '')}`);
      return (await r.json()) as { ok: boolean; pattern: string };
    }),
  deletePricing: (pattern: string) =>
    fetch(`/api/pricing/${encodeURIComponent(pattern)}`, { method: 'DELETE' }).then(async (r) => {
      if (!r.ok) throw new Error(`${r.status} ${await r.text().catch(() => '')}`);
      return (await r.json()) as { ok: boolean; deleted: number };
    }),
  /** `force` re-reads every session file instead of only the ones that changed. */
  sync: (force = false) =>
    fetch(`/api/sync${force ? '?force=true' : ''}`, {
      method: 'POST',
      headers: { accept: 'application/json' },
    }).then(async (r) => {
      if (!r.ok) throw new Error(`sync failed: ${r.status} ${(await r.text().catch(() => '')).slice(0, 160)}`);
      return (await r.json()) as Record<string, unknown>;
    }),
};
