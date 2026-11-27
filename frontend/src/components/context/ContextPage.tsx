import { useMemo, useState } from 'preact/hooks';
import { api, type CatalogState, type CompositionCategory, type CompositionPayload } from '../../lib/api';
import { hierarchyTreemapOption, treeColorMap } from '../../lib/charts';
import { toApiFilters } from '../../lib/filters';
import { fmtInt, fmtPct, formatValue } from '../../lib/format';
import { palette, seriesColors } from '../../lib/theme';
import {
  buildTree,
  flattenTree,
  metricValue,
  sortTree,
  treemapData,
  type TreeMetric,
  type TreeNode,
} from '../../lib/tree';
import { useApi, useFilters, usePrefs } from '../../hooks';
import { useQueryKey } from '../../hooks/facets';
import { Card, Empty, Segmented, Skeleton } from '../ui';
import { EChart } from '../charts/EChart';
import { ShareBar } from '../table/atoms';

/**
 * Context composition island.
 *
 * "avg turn" averages every session's mean turn footprint, "peak session" uses
 * each session's largest turn — the two answers a context-engineer actually
 * wants: what a turn usually costs and what it costs at worst.
 *
 * Categories arrive as paths (`tools/mcp/organizeer/list_tasks`), so the treemap
 * and the breakdown share one tree built from the data itself.
 */

const MODES = [
  { value: 'avg_turn', label: 'avg turn', title: 'mean footprint per session' },
  { value: 'peak_session', label: 'peak', title: 'largest turn of each session' },
];

const SPECS: TreeMetric[] = [
  { key: 'tokens', label: 'tokens', unit: 'tokens' },
  { key: 'calls', label: 'calls', unit: 'count' },
];

const TOKENS = SPECS[0];

/** Segments that read better as words than as identifiers. */
const SEGMENT_LABEL: Record<string, string> = {
  unused_headroom: 'unused headroom',
  agents_md: 'AGENTS.md',
};

export function ContextPage() {
  const { prefs } = usePrefs();
  const [mode, setMode] = useState('avg_turn');
  const [headroom, setHeadroom] = useState(prefs.contextHeadroom);

  const apiFilters = toApiFilters(useFilters());
  const queryKey = useQueryKey();
  const request = useApi(
    (signal) => api.composition(apiFilters, mode, headroom, signal),
    `${queryKey}|ctx|${mode}|${headroom}`,
  );

  const data = request.data as CompositionPayload | null;
  const tree = useMemo(() => buildCompositionTree(data?.categories ?? []), [data]);

  return (
    <>
      <Card
        title="Context window footprint"
        subtitle={
          data
            ? `${fmtInt(data.sessions)} sessions · ${mode === 'peak_session' ? 'largest turn' : 'mean turn'}`
            : undefined
        }
        tools={
          <>
            <Segmented options={MODES} value={mode} onChange={setMode} ariaLabel="aggregation mode" />
            <label class="btn" title="show the unused part of the window as one block">
              <input
                type="checkbox"
                checked={headroom}
                onChange={() => setHeadroom(!headroom)}
                style="margin:0"
              />
              headroom
            </label>
          </>
        }
      >
        {request.error ? (
          <Empty>{request.error}</Empty>
        ) : !data ? (
          <Skeleton rows={6} />
        ) : (
          <div class="grid grid-2">
            <UsageSummary data={data} />
            {prefs.notes && <UtilisationNote data={data} />}
          </div>
        )}
      </Card>

      <Card
        title="Composition"
        subtitle={
          data
            ? `${formatValue(data.used_tokens, 'tokens')} of ${formatValue(
                data.context_limit,
                'tokens',
              )} window`
            : undefined
        }
      >
        {request.error ? (
          <Empty>{request.error}</Empty>
        ) : !data ? (
          <Skeleton rows={8} />
        ) : tree.children.length === 0 ? (
          <Empty>no composition for these filters</Empty>
        ) : (
          <div class="grid grid-2">
            <CompositionTreemap tree={tree} />
            <CompositionBreakdown tree={tree} />
          </div>
        )}
      </Card>
    </>
  );
}

/**
 * Only leaf categories are fed to the tree — the payload already rolls parents
 * up, and adding both would count a branch twice.
 */
function buildCompositionTree(categories: CompositionCategory[]): TreeNode {
  const parents = new Set(categories.map((c) => c.parent).filter(Boolean) as string[]);
  const leaves = categories
    .filter((c) => !parents.has(c.key) && c.tokens > 0)
    .map((c) => ({ key: c.key, tokens: c.tokens, calls: c.calls }));
  const tree = buildTree(
    leaves,
    (row) => row.key.split('/'),
    SPECS,
  );
  sortTree(tree, TOKENS);
  return tree;
}

function CompositionTreemap(props: { tree: TreeNode }) {
  const option = useMemo(
    () =>
      hierarchyTreemapOption(treemapData(props.tree, TOKENS), {
        unit: 'tokens',
        metricLabel: 'tokens',
        detail: (path) => {
          const node = findNode(props.tree, path);
          return node && node.values.calls ? `calls ${fmtInt(node.values.calls)}` : null;
        },
        dimPaths: ['unused_headroom'],
      }),
    [props.tree],
  );
  return <EChart option={option} height={320} emptyMessage="nothing accounted for" />;
}

function findNode(node: TreeNode, path: string): TreeNode | null {
  if (node.path === path) return node;
  for (const child of node.children) {
    const hit = findNode(child, path);
    if (hit) return hit;
  }
  return null;
}

function CompositionBreakdown(props: { tree: TreeNode }) {
  const [collapsed, setCollapsed] = useState<Set<string>>(() => new Set());
  const pal = palette();
  const branchColors = useMemo(
    () => seriesColors(Math.max(props.tree.children.length, 6), pal),
    [props.tree, pal],
  );
  const rows = useMemo(() => flattenTree(props.tree, collapsed), [props.tree, collapsed]);
  const colors = useMemo(() => treeColorMap(props.tree, branchColors, pal.dark), [props.tree, branchColors, pal.dark]);

  if (!rows.length) return <Empty>nothing accounted for</Empty>;

  const toggle = (path: string) =>
    setCollapsed((prev) => {
      const next = new Set(prev);
      if (next.has(path)) next.delete(path);
      else next.add(path);
      return next;
    });

  return (
    <div class="treerows">
      {rows.map((row) => {
        const color = colors.get(row.node.path) ?? pal.border;
        const tokens = metricValue(row.node, TOKENS);
        const pct = props.tree.values.tokens
          ? (tokens / props.tree.values.tokens) * 100
          : 0;
        return (
          <div
            key={row.node.path}
            class="treerow"
            style={{ paddingLeft: `${row.depth * 14}px` }}
            title={`${row.node.path}: ${fmtInt(Math.round(tokens))} tokens${
              row.node.values.calls ? ` · ${fmtInt(row.node.values.calls)} calls` : ''
            }`}
          >
            <button
              type="button"
              class={`treefold ${row.hasChildren ? '' : 'is-leaf'}`}
              onClick={() => row.hasChildren && toggle(row.node.path)}
              aria-label={row.hasChildren ? `${row.expanded ? 'collapse' : 'expand'} ${row.node.segment}` : row.node.segment}
            >
              {row.hasChildren ? (row.expanded ? '▾' : '▸') : '·'}
            </button>
            <span class="dot" style={{ background: color }} aria-hidden="true" />
            <span class="treename">{SEGMENT_LABEL[row.node.segment] ?? row.node.segment}</span>
            <span class="num micro">{formatValue(Math.round(tokens), 'tokens')}</span>
            <span class="num micro treepct">{fmtPct(pct, 1)}</span>
            <ShareBar ratio={pct / 100} color={color} />
          </div>
        );
      })}
    </div>
  );
}

function UsageSummary(props: { data: CompositionPayload }) {
  const { data } = props;
  const cells: { label: string; value: string; title: string }[] = [
    {
      label: 'prompt tokens',
      value: formatValue(data.mean_prompt_tokens, 'tokens'),
      title: 'tokens the gateway billed as prompt for the averaged turns',
    },
    {
      label: 'context limit',
      value: formatValue(data.context_limit, 'tokens'),
      title: 'window learned from the model catalogue (default when unknown)',
    },
    {
      label: 'accounted',
      value: formatValue(data.used_tokens, 'tokens'),
      title: 'sum of the categories below',
    },
    {
      label: 'utilisation',
      value: data.context_limit ? fmtPct((data.used_tokens / data.context_limit) * 100, 1) : '—',
      title: 'accounted tokens / context limit',
    },
  ];
  return (
    <div class="kpi-grid">
      {cells.map((cell) => (
        <div class="kpi" key={cell.label} title={cell.title}>
          <div class="kpi-label">{cell.label}</div>
          <div class="kpi-value num">{cell.value}</div>
        </div>
      ))}
    </div>
  );
}

function UtilisationNote(props: { data: CompositionPayload }) {
  const biggest = [...props.data.categories].sort((a, b) => b.tokens - a.tokens)[0];
  return (
    <div class="micro" style="line-height:1.55;padding:2px 2px 0">
      Token totals come from the session log's own <span class="tag">usage</span> counters; categories
      split that total by the character weight of the replayed context, so the parts always sum to the
      logged prompt tokens.{' '}
      {biggest && (
        <>
          The largest single consumer here is <span class="tag">{biggest.label}</span> at{' '}
          {fmtPct(biggest.pct, 1)}.
        </>
      )}{' '}
      <span class="tag">headroom</span> is unfilled window, not measured content. Expand{' '}
      <span class="tag">tools</span> to see each tool, with MCP calls grouped under their server.
    </div>
  );
}
