import { useMemo, useState } from 'preact/hooks';
import { api, type TableRow } from '../../lib/api';
import { toApiFilters } from '../../lib/filters';
import { fmtInt, formatValue } from '../../lib/format';
import { getFacetPayload } from '../../lib/facets';
import { useApi, useFilters } from '../../hooks';
import { useQueryKey } from '../../hooks/facets';
import { Card, Empty, Segmented, Skeleton } from '../ui';
import { PageControls, type Bucket } from '../PageControls';
import { columnsFor, type Dimension } from './columns';
import { SparklineTable } from './SparklineTable';

const TITLES: Record<Dimension, string> = {
  tools: 'Tool usage',
  models: 'Models',
  gateways: 'LLM gateways',
  projects: 'Projects',
  agents: 'Agents',
};

const NOTES: Record<Dimension, string> = {
  tools:
    'a row is one tool: calls, failures, argument and result volume, plus the turn tokens and cost attributed to those calls',
  models: 'a row is one model id as reported by the session log; cost is provider-reported where available, otherwise catalog-derived',
  gateways: 'a row is one llm_gateway label; gateway names come from the agent model config',
  projects: 'a row is one working directory the agent ran in',
  agents: 'a row is one agent tree under a session root (~/.pi, ~/.omp)',
};

const LIMITS = [
  { value: '25', label: '25', title: 'top 25 rows' },
  { value: '100', label: '100', title: 'top 100 rows' },
  { value: '0', label: 'all', title: 'every row (sparklines still per bucket)' },
];

export function DataTablePage(props: { dimension: Dimension }) {
  const dimension = props.dimension;
  const [bucket, setBucket] = useState<Bucket>('day');
  const [sortBy, setSortBy] = useState('calls');
  const [order, setOrder] = useState<'asc' | 'desc'>('desc');
  const [limit, setLimit] = useState('100');
  const [query, setQuery] = useState('');

  const filters = useFilters();
  const apiFilters = toApiFilters(filters);
  const queryKey = useQueryKey();
  const request = useApi(
    (signal) => api.table(dimension, apiFilters, sortBy, order, bucket, Number(limit), signal),
    `${queryKey}|${dimension}|${sortBy}|${order}|${bucket}|${limit}`,
  );

  const gatewayLabels = dimension === 'gateways' ? (getFacetPayload()?.gateway_labels ?? {}) : {};
  const columns = useMemo(() => columnsFor(dimension, gatewayLabels), [dimension, gatewayLabels]);

  const rows = request.data?.rows ?? [];
  const visible = useMemo(() => {
    const needle = query.trim().toLowerCase();
    if (!needle) return rows;
    return rows.filter((row) => `${row.key} ${row.label}`.toLowerCase().includes(needle));
  }, [rows, query]);

  const onSort = (key: string) => {
    if (key === sortBy) setOrder(order === 'desc' ? 'asc' : 'desc');
    else {
      setSortBy(key);
      setOrder(key === 'label' || key === 'last_used_at' ? 'asc' : 'desc');
    }
  };

  return (
    <Card
      title={TITLES[dimension]}
      subtitle={
        request.data ? (
          <span>
            {fmtInt(request.data.total_rows)} rows · showing {fmtInt(visible.length)} · sorted by{' '}
            <span class="tag">{request.data.sort_by}</span> {request.data.order}
          </span>
        ) : undefined
      }
      tools={
        <>
          <span class="field">
            <span class="micro">find</span>
            <input
              type="search"
              value={query}
              placeholder={dimension}
              aria-label={`filter ${dimension} rows`}
              onInput={(event) => setQuery((event.target as HTMLInputElement).value)}
              style="border:0;background:transparent;color:inherit;font:inherit;width:96px"
            />
          </span>
          <Segmented options={LIMITS} value={limit} onChange={setLimit} ariaLabel="row limit" />
        </>
      }
    >
      <PageControls bucket={bucket} onBucket={setBucket}>
        <span class="micro" title={NOTES[dimension]}>
          {NOTES[dimension]}
        </span>
      </PageControls>

      {request.error ? (
        <Empty>{request.error}</Empty>
      ) : request.loading && !request.data ? (
        <Skeleton rows={8} />
      ) : (
        <SparklineTable<TableRow>
          columns={columns}
          rows={visible}
          rowKey={(row) => row.key}
          sortBy={sortBy}
          order={order}
          onSort={onSort}
        />
      )}

      {visible.length > 0 && <ShownTotals rows={visible} dimension={dimension} />}
    </Card>
  );
}

/** Footer for the visible slice — deliberately not a claim about all rows. */
function ShownTotals(props: { rows: TableRow[]; dimension: Dimension }) {
  const sum = (pick: (row: TableRow) => number) => props.rows.reduce((acc, row) => acc + (pick(row) || 0), 0);
  const tokens = sum((row) => row.tokens || row.attributed_tokens);
  const cost = sum((row) => row.cost || row.attributed_cost);
  const calls = sum((row) => row.calls);
  const errors = sum((row) => row.errors);
  return (
    <div class="pagebar" style="margin-top:6px">
      <span class="micro">visible slice</span>
      <span class="micro num">{fmtInt(calls)} calls</span>
      <span class="micro num">{fmtInt(errors)} errors</span>
      <span class="micro num">{formatValue(tokens, 'tokens')} tokens</span>
      <span class="micro num">{formatValue(cost, 'usd')}</span>
      <span class="spacer" />
      <span class="micro">shares in the table are relative to all rows, not this slice</span>
    </div>
  );
}
