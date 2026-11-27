import type { TableRow } from '../../lib/api';
import { fmtChars, fmtInt, fmtPct, formatValue, relTime } from '../../lib/format';
import { EntityCell, ErrorPill, rowColor, ShareBar, Sparkline } from './atoms';
import type { Column } from './SparklineTable';

/**
 * Column sets per table dimension.  `sortKey` mirrors the API's `sort_by`
 * vocabulary; `false` means the column is derived and cannot be sorted
 * server-side.
 */

export type Dimension = 'tools' | 'models' | 'gateways' | 'projects' | 'agents';

const ENTITY_LABEL: Record<Dimension, string> = {
  tools: 'tool',
  models: 'model',
  gateways: 'gateway',
  projects: 'project',
  agents: 'agent',
};

function entityColumn(dimension: Dimension, labels: Record<string, string>): Column<TableRow> {
  return {
    id: 'label',
    label: ENTITY_LABEL[dimension],
    sortKey: 'label',
    render: (row) => (
      <EntityCell value={row.key} label={labels[row.key] ?? row.label} gatewayLabels={labels} />
    ),
  };
}

const calls: Column<TableRow> = {
  id: 'calls',
  label: 'calls',
  title: 'invocations inside the selected range',
  align: 'right',
  width: 96,
  render: (row) => (
    <>
      <span title={`${fmtPct(row.call_share, 1)} of all calls`}>{fmtInt(row.calls)}</span>
      <ShareBar ratio={row.call_share / 100} color={rowColor(row.key)} />
    </>
  ),
};

const errors: Column<TableRow> = {
  id: 'error_rate',
  label: 'errors',
  title: 'failed calls / calls',
  align: 'right',
  width: 74,
  render: (row) => <ErrorPill errors={row.errors} rate={row.error_rate / 100} />,
};

const tokens: Column<TableRow> = {
  id: 'tokens',
  label: 'tokens',
  title: 'input + output + cache tokens attributed to this row',
  align: 'right',
  width: 92,
  render: (row) => formatValue(row.tokens, 'tokens'),
};

const cost: Column<TableRow> = {
  id: 'cost',
  label: 'cost',
  title: 'USD; the bar is the share of total cost',
  align: 'right',
  width: 104,
  render: (row) => (
    <>
      <span title={`${fmtPct(row.cost_share, 1)} of total cost`}>{formatValue(row.cost, 'usd')}</span>
      <ShareBar ratio={row.cost_share / 100} color={rowColor(row.key)} />
    </>
  ),
};

const attributedTokens: Column<TableRow> = {
  id: 'attributed_tokens',
  label: 'attr tokens',
  title: 'turn tokens distributed across the turn’s tool calls by argument size',
  align: 'right',
  width: 100,
  render: (row) => formatValue(row.attributed_tokens, 'tokens'),
};

const attributedCost: Column<TableRow> = {
  id: 'attributed_cost',
  label: 'attr cost',
  title: 'turn cost distributed the same way',
  align: 'right',
  width: 96,
  render: (row) => (
    <>
      <span title={`${fmtPct(row.attributed_cost_share, 1)} of total cost`}>
        {formatValue(row.attributed_cost, 'usd')}
      </span>
      <ShareBar ratio={row.attributed_cost_share / 100} color={rowColor(row.key)} />
    </>
  ),
};

const payloadIn: Column<TableRow> = {
  id: 'args_chars',
  label: 'args',
  title: 'characters of tool-call arguments',
  align: 'right',
  width: 84,
  render: (row) => fmtChars(row.args_chars),
};

const payloadOut: Column<TableRow> = {
  id: 'result_chars',
  label: 'results',
  title: 'characters returned by the tool',
  align: 'right',
  width: 84,
  render: (row) => fmtChars(row.result_chars),
};

const perCall: Column<TableRow> = {
  id: 'result_per_call',
  label: 'res/call',
  title: 'result characters per call',
  align: 'right',
  width: 84,
  render: (row) => fmtChars(row.result_per_call),
};

const cacheHit: Column<TableRow> = {
  id: 'cache_hit_rate',
  label: 'cache hit',
  title: 'cache-read tokens / (input + cache-read + cache-write)',
  align: 'right',
  width: 84,
  render: (row) => (row.cache_hit_rate > 0 ? fmtPct(row.cache_hit_rate, 1) : '—'),
};

const avgDuration: Column<TableRow> = {
  id: 'avg_duration_ms',
  label: 'avg',
  title: 'mean duration per call',
  align: 'right',
  width: 78,
  render: (row) => (row.avg_duration_ms > 0 ? formatValue(row.avg_duration_ms, 'ms') : '—'),
};

const p95Duration: Column<TableRow> = {
  id: 'p95_duration_ms',
  label: 'p95',
  title: '95th percentile duration',
  align: 'right',
  width: 78,
  render: (row) => (row.p95_duration_ms > 0 ? formatValue(row.p95_duration_ms, 'ms') : '—'),
};

const sessions: Column<TableRow> = {
  id: 'sessions',
  label: 'sessions',
  align: 'right',
  width: 74,
  render: (row) => fmtInt(row.sessions),
};

const lastUsed: Column<TableRow> = {
  id: 'last_used_at',
  label: 'last used',
  sortKey: 'last_used_at',
  width: 104,
  render: (row) => <span class="micro">{relTime(row.last_used_at)}</span>,
};

const trend: Column<TableRow> = {
  id: 'sparkline',
  label: 'trend',
  sortKey: false,
  width: 112,
  render: (row) => (
    <Sparkline
      values={row.sparkline?.values ?? []}
      color={rowColor(row.key)}
      title={`per-bucket calls (${row.sparkline?.buckets?.length ?? 0} buckets)`}
    />
  ),
};

const EXTRA: Record<Dimension, Column<TableRow>[]> = {
  tools: [errors, avgDuration, p95Duration, payloadIn, payloadOut, perCall, attributedTokens, attributedCost],
  models: [cacheHit, avgDuration, p95Duration],
  gateways: [cacheHit, avgDuration, p95Duration],
  projects: [avgDuration],
  agents: [avgDuration],
};

export function columnsFor(dimension: Dimension, gatewayLabels: Record<string, string> = {}): Column<TableRow>[] {
  const head: Column<TableRow>[] = [entityColumn(dimension, gatewayLabels), calls];
  const tail: Column<TableRow>[] = [sessions, lastUsed, trend];

  if (dimension === 'tools') {
    return [...head, ...EXTRA.tools, tokens, cost, ...tail];
  }
  return [...head, tokens, cost, ...EXTRA[dimension], ...tail];
}

/** Columns the header may sort; keeps the API's sort_by vocabulary in one place. */
export const SORTABLE: Record<Dimension, string[]> = {
  tools: [
    'label',
    'calls',
    'error_rate',
    'avg_duration_ms',
    'p95_duration_ms',
    'args_chars',
    'result_chars',
    'result_per_call',
    'attributed_tokens',
    'attributed_cost',
    'tokens',
    'cost',
    'sessions',
    'last_used_at',
  ],
  models: ['label', 'calls', 'tokens', 'cost', 'cache_hit_rate', 'avg_duration_ms', 'p95_duration_ms', 'sessions', 'last_used_at'],
  gateways: ['label', 'calls', 'tokens', 'cost', 'cache_hit_rate', 'avg_duration_ms', 'p95_duration_ms', 'sessions', 'last_used_at'],
  projects: ['label', 'calls', 'tokens', 'cost', 'avg_duration_ms', 'sessions', 'last_used_at'],
  agents: ['label', 'calls', 'tokens', 'cost', 'avg_duration_ms', 'sessions', 'last_used_at'],
};
