/**
 * Trees built from flat, path-shaped keys.
 *
 * Two producers feed this: the context composition (`tools/mcp/organizeer/list_tasks`)
 * and the dimension tables (a tool name, or a working directory). Both are flat
 * rows whose key encodes a path, so grouping is a property of the data rather
 * than a fixed list of buckets — an MCP server that appears tomorrow shows up
 * as its own branch with no code change.
 */

export interface TreeNode {
  /** full path from the root, `/`-separated */
  path: string;
  /** last segment, what the row or tile is called */
  segment: string;
  depth: number;
  /** summed metrics of this node and everything below it */
  values: Record<string, number>;
  /** denominators for averaged metrics (metric key → weight) */
  weights: Record<string, number>;
  children: TreeNode[];
  /** how many source rows contributed */
  rows: number;
}

export interface TreeMetric {
  key: string;
  label: string;
  unit: string;
  /** set when the row value is an average that must be weighted by another column */
  weight?: string;
  title?: string;
}

interface RawRow {
  key: string;
}

function emptyAccum(specs: TreeMetric[]): { values: Record<string, number>; weights: Record<string, number> } {
  const values: Record<string, number> = {};
  const weights: Record<string, number> = {};
  for (const spec of specs) {
    values[spec.key] = 0;
    if (spec.weight) weights[spec.key] = 0;
  }
  return { values, weights };
}

function add(
  target: { values: Record<string, number>; weights: Record<string, number> },
  row: Record<string, unknown>,
  specs: TreeMetric[],
): void {
  for (const spec of specs) {
    const raw = Number(row[spec.key] ?? 0);
    if (spec.weight) {
      const w = Number(row[spec.weight] ?? 0);
      target.values[spec.key] += raw * w;
      target.weights[spec.key] += w;
    } else {
      target.values[spec.key] += Number.isFinite(raw) ? raw : 0;
    }
  }
}

/** Resolve one averaged metric for display. */
export function metricValue(node: TreeNode, spec: TreeMetric): number {
  if (spec.weight) {
    const w = node.weights[spec.key] ?? 0;
    return w > 0 ? node.values[spec.key] / w : 0;
  }
  return node.values[spec.key] ?? 0;
}

/**
 * Build a tree from rows whose `segments()` split the key into a path.
 * Nodes are created for every intermediate path, so a branch that has no row of
 * its own still aggregates its children.
 */
export function buildTree<T extends RawRow>(
  rows: T[],
  segments: (row: T) => string[],
  specs: TreeMetric[],
): TreeNode {
  const root: TreeNode = {
    path: '',
    segment: 'all',
    depth: -1,
    ...emptyAccum(specs),
    children: [],
    rows: 0,
  };
  const index = new Map<string, TreeNode>();
  index.set('', root);

  for (const row of rows) {
    const parts = segments(row).filter((part) => part !== '');
    const path = parts.join('/');
    // walk down, creating any missing ancestor, and add the row to every node
    let node = root;
    const trail: string[] = [];
    for (const part of parts) {
      trail.push(part);
      const nextPath = trail.join('/');
      let next = index.get(nextPath);
      if (!next) {
        next = {
          path: nextPath,
          segment: part,
          depth: trail.length - 1,
          ...emptyAccum(specs),
          children: [],
          rows: 0,
        };
        index.set(nextPath, next);
        node.children.push(next);
      }
      node = next;
    }
    add(node, row as unknown as Record<string, unknown>, specs);
    node.rows += 1;
    // ancestors accumulate through the same walk so averages stay weighted
    let climb: TreeNode | undefined = node;
    while (climb && climb !== root) {
      const parentPath = climb.path.includes('/') ? climb.path.replace(/\/[^/]*$/, '') : '';
      const parent = index.get(parentPath);
      if (!parent) break;
      for (const spec of specs) {
        const raw = Number((row as unknown as Record<string, unknown>)[spec.key] ?? 0);
        if (spec.weight) {
          const w = Number((row as unknown as Record<string, unknown>)[spec.weight] ?? 0);
          parent.values[spec.key] += raw * w;
          parent.weights[spec.key] += w;
        } else {
          parent.values[spec.key] += Number.isFinite(raw) ? raw : 0;
        }
      }
      parent.rows += 1;
      climb = parent;
    }
  }
  return root;
}

/** Sort children by a metric, descending, names as the tie-break. */
export function sortTree(node: TreeNode, spec: TreeMetric): void {
  node.children.sort((a, b) => metricValue(b, spec) - metricValue(a, spec) || a.segment.localeCompare(b.segment));
  for (const child of node.children) sortTree(child, spec);
}

/** Join single-child chains, so `/home/user/x` is not five rows deep. */
export function compressTree(node: TreeNode): void {  // used by the project tree only
  for (const child of node.children) compressTree(child);
  node.children = node.children.map((child) => {
    let current = child;
    while (current.children.length === 1 && current.rows === 0) {
      const only = current.children[0];
      current = {
        ...only,
        segment: `${current.segment}/${only.segment}`,
        depth: child.depth,
      };
    }
    return current;
  });
}

export interface FlatNode {
  node: TreeNode;
  depth: number;
  expanded: boolean;
  hasChildren: boolean;
}

/** Depth-first list of the nodes the panel should draw. */
export function flattenTree(root: TreeNode, collapsed: Set<string>): FlatNode[] {
  const out: FlatNode[] = [];
  const walk = (node: TreeNode, depth: number) => {
    for (const child of node.children) {
      const hasChildren = child.children.length > 0;
      const isCollapsed = collapsed.has(child.path);
      out.push({ node: child, depth, expanded: hasChildren && !isCollapsed, hasChildren });
      if (!isCollapsed) walk(child, depth + 1);
    }
  };
  walk(root, 0);
  return out;
}

export interface TreemapNode {
  name: string;
  value: number;
  path: string;
  children?: TreemapNode[];
}

/** Nested treemap data: leaves carry the metric, branches carry the sum. */
export function treemapData(node: TreeNode, spec: TreeMetric, min = 0): TreemapNode[] {
  const children = node.children
    .map((child) => {
      const kids = child.children.length ? treemapData(child, spec, min) : [];
      const value = metricValue(child, spec);
      if (kids.length) return { name: child.segment, value: 0, path: child.path, children: kids };
      return value > min ? { name: child.segment, value, path: child.path } : null;
    })
    .filter((entry): entry is TreemapNode => entry !== null);
  return children;
}

/** `mcp__server__tool` → `mcp / server / tool`; anything else stays a single segment. */
export function toolSegments(name: string): string[] {
  const raw = name.trim();
  if (raw.startsWith('mcp__')) {
    const parts = raw.slice(5).split('__').filter(Boolean);
    return parts.length ? ['mcp', ...parts] : ['mcp', raw];
  }
  if (raw.startsWith('mcp:') || raw.startsWith('mcp/')) {
    const parts = raw.slice(4).split(/[:/]/).filter(Boolean);
    return parts.length ? ['mcp', ...parts] : ['mcp', raw];
  }
  return [raw];
}

/** Split a working directory into segments, on either separator, keeping drives. */
export function pathSegments(path: string): string[] {
  const normalised = path.replace(/\\/g, '/');
  const parts = normalised.split('/').filter(Boolean);
  if (!parts.length) return [path || '/'];
  // `/home/dev/x` reads better rooted than as a bare `home` branch
  return normalised.startsWith('/') ? ['/', ...parts] : parts;
}
