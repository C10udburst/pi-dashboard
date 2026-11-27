import { useMemo, useState } from 'preact/hooks';
import type { TableRow } from '../../lib/api';
import { hierarchyTreemapOption, treeColorMap } from '../../lib/charts';
import { formatValue } from '../../lib/format';
import { palette, seriesColors } from '../../lib/theme';
import {
  buildTree,
  compressTree,
  flattenTree,
  metricValue,
  pathSegments,
  sortTree,
  toolSegments,
  treemapData,
  type TreeMetric,
  type TreeNode,
} from '../../lib/tree';
import { Card, Empty, Segmented } from '../ui';
import { EChart } from '../charts/EChart';
import { ShareBar } from './atoms';
import type { Dimension } from './columns';

/**
 * Tree view over a dimension table.
 *
 * Tools group the way the context view does — MCP calls nest under their server —
 * and projects group by working-directory segment. Both come out of the key
 * itself, so a tool or directory that appears tomorrow needs no change here.
 */

export interface TreeConfig {
  specs: TreeMetric[];
  defaultMetric: string;
  segments: (row: TableRow) => string[];
  /** merge single-child chains (directories), or keep every level (tools) */
  compress: boolean;
  note: string;
}

export const TREE_CONFIG: Partial<Record<Dimension, TreeConfig>> = {
  tools: {
    specs: [
      { key: 'calls', label: 'calls', unit: 'count', title: 'tool calls in range' },
      { key: 'errors', label: 'errors', unit: 'count', title: 'calls that returned an error' },
      { key: 'attributed_tokens', label: 'tokens', unit: 'tokens', title: 'turn tokens attributed to these calls' },
      { key: 'attributed_cost', label: 'cost', unit: 'usd', title: 'turn cost attributed to these calls' },
      {
        key: 'avg_duration_ms',
        label: 'avg time',
        unit: 'ms',
        weight: 'calls',
        title: 'mean tool duration, weighted by calls',
      },
    ],
    defaultMetric: 'calls',
    segments: (row) => toolSegments(row.key),
    compress: false,
    note: 'mcp tools are grouped under their server; tokens and cost are the parent turn’s usage attributed to each call',
  },
  projects: {
    specs: [
      { key: 'calls', label: 'calls', unit: 'count', title: 'tool calls run in this directory tree' },
      { key: 'tokens', label: 'tokens', unit: 'tokens', title: 'tokens billed in this directory tree' },
      { key: 'cost', label: 'cost', unit: 'usd', title: 'cost in this directory tree' },
      {
        key: 'sessions',
        label: 'sessions',
        unit: 'count',
        title: 'sessions summed per directory: a session that changed directory counts in each',
      },
      { key: 'errors', label: 'errors', unit: 'count', title: 'calls that returned an error' },
    ],
    defaultMetric: 'tokens',
    segments: (row) => pathSegments(row.key),
    compress: true,
    note: 'paths are grouped by segment; a parent holds everything below it, so a session that changed directory is counted in each branch',
  },
};

export function TreePanel(props: { dimension: Dimension; rows: TableRow[] }) {
  const config = TREE_CONFIG[props.dimension];
  const [metricKey, setMetricKey] = useState(config?.defaultMetric ?? 'calls');
  const [collapsed, setCollapsed] = useState<Set<string>>(() => new Set());

  const spec = useMemo(
    () => config?.specs.find((entry) => entry.key === metricKey) ?? config?.specs[0],
    [config, metricKey],
  );

  const tree = useMemo(() => {
    if (!config || !spec) return null;
    const built = buildTree(props.rows, config.segments, config.specs);
    if (config.compress) compressTree(built);
    sortTree(built, spec);
    return built;
  }, [props.rows, config, spec]);

  if (!config || !spec || !tree || tree.children.length === 0) {
    return <Empty>nothing to group for these filters</Empty>;
  }

  const pal = palette();
  const slots = seriesColors(Math.max(tree.children.length, 6), pal);
  // same family colours as the tiles above
  const colors = treeColorMap(tree, slots, pal.dark);
  const rows = flattenTree(tree, collapsed);
  const total = metricValue(tree, spec);

  const toggle = (path: string) =>
    setCollapsed((prev) => {
      const next = new Set(prev);
      if (next.has(path)) next.delete(path);
      else next.add(path);
      return next;
    });

  return (
    <>
      <div class="pagebar" style="margin-bottom:6px">
        <span class="micro">sized by</span>
        <Segmented
          options={config.specs.map((entry) => ({ value: entry.key, label: entry.label, title: entry.title }))}
          value={spec.key}
          onChange={setMetricKey}
          ariaLabel="tree metric"
        />
        <span class="spacer" />
        <span class="micro num">{formatValue(total, spec.unit)} total</span>
        <button type="button" class="btn" onClick={() => setCollapsed(new Set())}>
          expand all
        </button>
        <button
          type="button"
          class="btn"
          title="collapse everything but the first level"
          onClick={() => setCollapsed(new Set(tree.children.filter((c) => c.children.length).map((c) => c.path)))}
        >
          collapse
        </button>
        <span class="micro">{config.note}</span>
      </div>

      <EChart
        option={hierarchyTreemapOption(treemapData(tree, spec), {
          unit: spec.unit,
          metricLabel: spec.label,
          detail: (path) => secondary(findNode(tree, path), spec),
        })}
        height={280}
        emptyMessage="nothing to group"
      />

      <div class="treerows" style="margin-top:8px">
        <div class="treerows" style="border-bottom:1px solid var(--hairline);padding-bottom:3px">
          <div class="treerow">
            <span class="treefold" aria-hidden="true" />
            <span class="dot" style={{ background: 'transparent' }} aria-hidden="true" />
            <span class="treename micro">group</span>
            {config.specs.map((entry) => (
              <span class="micro treeslot" key={entry.key} title={entry.title}>
                {entry.label}
              </span>
            ))}
            <span class="micro treepct">share</span>
            <span class="metricbar" style={{ visibility: 'hidden' }} />
          </div>
        </div>
        {rows.map((row) => {
          const color = colors.get(row.node.path) ?? pal.accent;
          const value = metricValue(row.node, spec);
          const share = total > 0 ? value / total : 0;
          return (
            <div
              key={row.node.path}
              class="treerow"
              style={{ paddingLeft: `${row.depth * 14}px` }}
              title={`${row.node.path} · ${config.specs
                .map((entry) => `${entry.label} ${formatValue(metricValue(row.node, entry), entry.unit)}`)
                .join(' · ')}`}
            >
              <button
                type="button"
                class={`treefold ${row.hasChildren ? '' : 'is-leaf'}`}
                onClick={() => row.hasChildren && toggle(row.node.path)}
                aria-label={row.hasChildren ? `toggle ${row.node.segment}` : row.node.segment}
              >
                {row.hasChildren ? (row.expanded ? '▾' : '▸') : '·'}
              </button>
              <span class="dot" style={{ background: color }} aria-hidden="true" />
              <span class="treename">{row.node.segment}</span>
              {config.specs.map((entry) => (
                <span class="num micro treeslot" key={entry.key}>
                  {formatValue(metricValue(row.node, entry), entry.unit)}
                </span>
              ))}
              <span class="num micro treepct">{fmtShare(share)}</span>
              <ShareBar ratio={share} color={color} />
            </div>
          );
        })}
      </div>
    </>
  );
}

function fmtShare(ratio: number): string {
  return `${(ratio * 100).toFixed(ratio > 0.001 && ratio < 0.01 ? 2 : 1)}%`;
}

function findNode(node: TreeNode, path: string): TreeNode | null {
  if (node.path === path) return node;
  for (const child of node.children) {
    const hit = findNode(child, path);
    if (hit) return hit;
  }
  return null;
}

/** Second line of the tooltip: the next most useful metric on that node. */
function secondary(node: TreeNode | null, active: TreeMetric): string | null {
  if (!node) return null;
  const other = Object.entries(node.values).find(([key]) => key !== active.key && (node.values[key] ?? 0) > 0);
  if (!other) return null;
  const weight = node.weights[other[0]] ?? 0;
  const value = weight > 0 ? other[1] / weight : other[1];
  return `${other[0]} ${formatValue(value, 'count')}`;
}

function topLevelIndex(root: TreeNode, path: string): number {
  const head = path.split('/')[0];
  const index = root.children.findIndex((child) => child.segment === head);
  return index < 0 ? 0 : index;
}
