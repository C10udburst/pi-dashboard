import { useEffect, useMemo, useState } from 'preact/hooks';
import { api, type TableRow } from '../../lib/api';
import { preserveQuery, setFilters, toApiFilters } from '../../lib/filters';
import { fmtInt, formatValue } from '../../lib/format';
import { getFacetPayload } from '../../lib/facets';
import { useApi, useFilters, usePrefs } from '../../hooks';
import { useQueryKey } from '../../hooks/facets';
import { Card, Empty, Segmented, Skeleton } from '../ui';
import { PageControls, type Bucket } from '../PageControls';
import { columnsFor, type Dimension } from './columns';
import { SparklineTable } from './SparklineTable';
import { TREE_CONFIG, TreePanel } from './TreePanel';

const TITLES: Record<Dimension, string> = {
  tools: 'Tool usage',
  models: 'Models',
  gateways: 'LLM gateways',
  projects: 'Projects',
  agents: 'Agents',
};

const ENTITY_HINT: Record<Dimension, string> = {
  tools: 'tool name',
  models: 'model',
  gateways: 'gateway',
  projects: 'project',
  agents: 'agent',
};

const NOTES: Record<Dimension, string> = {
  tools:
    'a row is one tool: calls, failures, argument and result volume, plus the turn tokens and cost attributed to those calls',
  models:
    'a row is one model id as reported by the session log; cost is provider-reported where available, otherwise catalog-derived',
  gateways: 'a row is one llm_gateway label; gateway names come from the agent model config',
  projects: 'a row is one working directory the agent ran in',
  agents: 'a row is one agent tree under a session root (~/.pi, ~/.omp)',
};

const PAGE_SIZES = [
  { value: '25', label: '25', title: '25 rows per page' },
  { value: '100', label: '100', title: '100 rows per page' },
  { value: '0', label: 'all', title: 'one page with every row' },
];

const VIEWS = [
  { value: 'table', label: 'table', title: 'flat table, sorted and paged' },
  { value: 'tree', label: 'tree', title: 'grouped tree with a treemap' },
];

/** The filter key a dimension maps onto in the shared filter store. */
const DIMENSION_FILTER: Partial<Record<Dimension, 'models' | 'gateways' | 'paths' | 'agents'>> = {
  models: 'models',
  gateways: 'gateways',
  projects: 'paths',
  agents: 'agents',
};

/** Scope the overview to a single row: keep the range, replace that one facet. */
export function openOverview(dimension: Dimension, value: string) {
  const field = DIMENSION_FILTER[dimension];
  if (!field) return;
  setFilters({ [field]: [value] });
  window.location.href = preserveQuery('/overview');
}

export function DataTablePage(props: { dimension: Dimension }) {
  const dimension = props.dimension;
  const { prefs } = usePrefs();
  const [bucket, setBucket] = useState<Bucket>(prefs.grain);
  const [sortBy, setSortBy] = useState('calls');
  const [order, setOrder] = useState<'asc' | 'desc'>('desc');
  const [pageSize, setPageSize] = useState(String(prefs.tableLimit));
  const [offset, setOffset] = useState(0);
  const [query, setQuery] = useState('');
  const [view, setView] = useState<'table' | 'tree'>('table');

  const filters = useFilters();
  const apiFilters = toApiFilters(filters);
  const queryKey = useQueryKey();
  const treeCapable = Boolean(TREE_CONFIG[dimension]);
  // a tree over one page would be a lie: it always aggregates every row
  const limit = view === 'tree' ? 0 : Number(pageSize);

  const request = useApi(
    (signal) => api.table(dimension, apiFilters, sortBy, order, bucket, limit, offset, signal),
    `${queryKey}|${dimension}|${sortBy}|${order}|${bucket}|${limit}|${view === 'tree' ? 0 : offset}`,
  );

  // any change of scope, sort or view lands on the first page
  useEffect(() => {
    setOffset(0);
  }, [queryKey, dimension, sortBy, order, pageSize, view]);

  const gatewayLabels = dimension === 'gateways' ? (getFacetPayload()?.gateway_labels ?? {}) : {};
  const renderOptions = { shareBars: prefs.shareBars, sparklines: prefs.sparklines };
  const columns = useMemo(
    () =>
      columnsFor(dimension, {
        gatewayLabels,
        shareBars: prefs.shareBars,
        sparklines: prefs.sparklines,
        onPick: openOverview,
      }),
    [dimension, gatewayLabels, prefs.shareBars, prefs.sparklines],
  );

  const rows = request.data?.rows ?? [];
  const totalRows = request.data?.total_rows ?? 0;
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
            {fmtInt(totalRows)} rows
            {view === 'table' && limit > 0 ? ` · page ${Math.floor(offset / limit) + 1}` : ''}
            {' · sorted by '}
            <span class="tag">{request.data.sort_by}</span> {request.data.order}
          </span>
        ) : undefined
      }
      tools={
        <>
          {treeCapable && (
            <Segmented
              options={VIEWS}
              value={view}
              onChange={(next) => setView(next as 'table' | 'tree')}
              ariaLabel="view"
            />
          )}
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
          {view === 'table' && (
            <Segmented options={PAGE_SIZES} value={pageSize} onChange={setPageSize} ariaLabel="rows per page" />
          )}
        </>
      }
    >
      <PageControls bucket={bucket} onBucket={setBucket}>
        {prefs.notes && (
          <span class="micro" title={NOTES[dimension]}>
            {NOTES[dimension]}
          </span>
        )}
        {DIMENSION_FILTER[dimension] && (
          <span class="micro">
            <span class="tag">tip</span> click a {ENTITY_HINT[dimension]} to open the overview scoped to it
          </span>
        )}
      </PageControls>

      {request.error ? (
        <Empty>{request.error}</Empty>
      ) : request.loading && !request.data ? (
        <Skeleton rows={8} />
      ) : view === 'tree' ? (
        <TreePanel dimension={dimension} rows={visible} />
      ) : (
        <SparklineTable<TableRow>
          columns={columns}
          renderOptions={renderOptions}
          rows={visible}
          rowKey={(row) => row.key}
          sortBy={sortBy}
          order={order}
          onSort={onSort}
        />
      )}

      {view === 'table' && visible.length > 0 && (
        <div class="pagebar" style="margin-top:6px">
          <TablePager
            offset={offset}
            limit={limit}
            total={totalRows}
            loaded={rows.length}
            filtered={query.trim() ? visible.length : null}
            onPage={(next) => setOffset(next)}
          />
          <ShownTotals rows={visible} />
        </div>
      )}
    </Card>
  );
}

/**
 * Offset paging over the server's sorted result. `total_rows` counts every
 * matching row, so the footer can say which slice is on screen.
 */
function TablePager(props: {
  offset: number;
  limit: number;
  total: number;
  loaded: number;
  filtered: number | null;
  onPage: (offset: number) => void;
}) {
  const { offset, limit, total } = props;
  if (limit <= 0) {
    return (
      <span class="micro num" title="one page holds every row">
        {fmtInt(props.filtered ?? total)} of {fmtInt(total)} rows shown
      </span>
    );
  }
  const pages = Math.max(1, Math.ceil(total / limit));
  const page = Math.floor(offset / limit) + 1;
  const from = total === 0 ? 0 : offset + 1;
  const to = Math.min(offset + props.loaded, total);
  return (
    <span class="pager">
      <button
        type="button"
        class="btn"
        disabled={page <= 1}
        onClick={() => props.onPage(Math.max(0, offset - limit))}
        aria-label="previous page"
      >
        ‹
      </button>
      <span class="micro num">
        {fmtInt(from)}–{fmtInt(to)} of {fmtInt(total)}
        {props.filtered !== null && ` · ${fmtInt(props.filtered)} matched by find`}
      </span>
      <button
        type="button"
        class="btn"
        disabled={page >= pages}
        onClick={() => props.onPage(Math.min((pages - 1) * limit, offset + limit))}
        aria-label="next page"
      >
        ›
      </button>
    </span>
  );
}

/** Footer for the visible slice — deliberately not a claim about all rows. */
function ShownTotals(props: { rows: TableRow[] }) {
  const sum = (pick: (row: TableRow) => number) => props.rows.reduce((acc, row) => acc + (pick(row) || 0), 0);
  const tokens = sum((row) => row.tokens || row.attributed_tokens);
  const cost = sum((row) => row.cost || row.attributed_cost);
  const calls = sum((row) => row.calls);
  const errors = sum((row) => row.errors);
  return (
    <span class="micro">
      visible slice{' '}
      <span class="num">{fmtInt(calls)} calls</span> · <span class="num">{fmtInt(errors)} errors</span> ·{' '}
      <span class="num">{formatValue(tokens, 'tokens')}</span> · <span class="num">{formatValue(cost, 'usd')}</span>
    </span>
  );
}
