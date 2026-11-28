/**
 * ECharts wrappers: one Canvas renderer, tree-shaken to the four chart types
 * the dashboard uses, re-coloured from the active CSS theme.
 */

import * as echarts from 'echarts/core';
import { BarChart, HeatmapChart, LineChart, TreemapChart } from 'echarts/charts';
import {
  CalendarComponent,
  DatasetComponent,
  GridComponent,
  LegendComponent,
  TooltipComponent,
  VisualMapComponent,
} from 'echarts/components';
import { CanvasRenderer } from 'echarts/renderers';
import type { Series } from './api';
import type { TreeNode, TreemapNode } from './tree';
import { fmtBucket, fmtDate, fmtInt, fmtPct, formatValue } from './format';
import { heatRamp, onThemeChange, palette, seriesColors, type Palette } from './theme';

/** Public alias for the fully-resolved ECharts option objects this module builds. */
export type ChartOption = Option;


echarts.use([
  BarChart,
  HeatmapChart,
  LineChart,
  TreemapChart,
  CalendarComponent,
  DatasetComponent,
  GridComponent,
  LegendComponent,
  TooltipComponent,
  VisualMapComponent,
  CanvasRenderer,
]);

export type ChartKind = 'heatmap' | 'line' | 'bar';
type Option = Record<string, unknown>;

const MONO = 'ui-monospace, SFMono-Regular, JetBrains Mono, Menlo, Consolas, monospace';

export function formatUnit(value: number, unit: string): string {
  return formatValue(value, unit);
}

function tooltipStyle(pal: Palette): Option {
  return {
    backgroundColor: pal.panel,
    borderColor: pal.border,
    borderWidth: 1,
    borderRadius: 4,
    padding: [5, 8],
    textStyle: { color: pal.text, fontSize: 11, fontFamily: MONO },
    extraCssText: 'box-shadow:none;',
  };
}

function axisBase(pal: Palette) {
  return {
    axisLine: { lineStyle: { color: pal.border } },
    axisTick: { show: false },
    axisLabel: { color: pal.dim, fontSize: 10, fontFamily: MONO, hideOverlap: true },
    splitLine: {
      show: true,
      lineStyle: { color: pal.border, type: 'dashed' as const, opacity: 0.55 },
    },
  };
}

/* --------------------------------------------------------------- calendar -- */

function calendarOption(
  buckets: string[],
  values: number[],
  meta: { label: string; unit: string; start?: string | null; end?: string | null },
  pal: Palette,
): Option {
  // The calendar holds one cell per day, so hourly buckets fold into theirs.
  // Counts accumulate; a ratio averages the hours that logged a value, because
  // ratios never add up to something a reader can trust.
  const ratio = meta.unit === 'percent';
  const cells = new Map<string, { sum: number; logged: number }>();
  buckets.forEach((bucket, index) => {
    const day = (bucket ?? '').slice(0, 10);
    if (day.length !== 10) return;
    const value = Number(values[index]) || 0;
    const cell = cells.get(day) ?? { sum: 0, logged: 0 };
    cell.sum += value;
    if (value !== 0) cell.logged += 1;
    cells.set(day, cell);
  });
  const pairs = Array.from(cells, ([day, cell]): [string, number] => [
    day,
    ratio && cell.logged > 0 ? cell.sum / cell.logged : cell.sum,
  ]).sort((a, b) => a[0].localeCompare(b[0]));
  const numeric = pairs.map((p) => p[1]).filter((v) => v > 0);
  const max = numeric.length ? Math.max(...numeric) : 1;
  const dates = pairs.map((p) => p[0]).sort();
  const first = meta.start ?? dates[0] ?? `${new Date().getFullYear()}-01-01`;
  const last = meta.end ?? dates[dates.length - 1] ?? new Date().toISOString().slice(0, 10);
  const daySpan = Math.max(
    1,
    Math.round((new Date(last).getTime() - new Date(first).getTime()) / 86_400_000) + 1,
  );
  const startYear = Number(first.slice(0, 4));
  const endYear = Number(last.slice(0, 4));
  const multiYear = endYear > startYear;
  // Never pad to a whole calendar year: a 7-day selection draws 7 cells. Only
  // windows wider than a year get year-shaped ranges.
  const narrow = daySpan <= 372;
  const calendarRange: [string, string] | [number, number] = narrow
    ? [first, last]
    : [startYear, endYear];
  const cellSize: number | 'auto' = daySpan <= 10 ? 30 : daySpan <= 60 ? 20 : 'auto';

  return {
    animation: false,
    tooltip: {
      ...tooltipStyle(pal),
      formatter: (params: { value: [string, number] }) =>
        `${fmtDate(params.value[0])}<br/><b style="font-size:12px">${formatUnit(
          params.value[1],
          meta.unit,
        )}</b> ${meta.label.toLowerCase()}`,
    },
    visualMap: {
      show: true,
      type: 'continuous',
      min: 0,
      max,
      calculable: false,
      orient: 'horizontal',
      right: 8,
      bottom: 0,
      itemWidth: 8,
      itemHeight: 70,
      textStyle: { color: pal.dim, fontSize: 9, fontFamily: MONO },
      formatter: (value: number) => formatUnit(value, meta.unit),
      inRange: { color: heatRamp(pal) },
    },
    calendar: {
      top: 26,
      left: daySpan <= 60 ? 30 : 34,
      right: 12,
      bottom: 26,
      range: calendarRange,
      orient: 'vertical' as const,
      cellSize,
      gap: 3,
      splitLine: { show: false },
      itemStyle: {
        color: pal.dark ? 'rgba(255,255,255,0.045)' : 'rgba(0,0,0,0.05)',
        borderWidth: 0,
        borderColor: 'transparent',
      },
      yearLabel: {
        show: !narrow,
        color: pal.muted,
        fontSize: 10,
        fontFamily: MONO,
        margin: 6,
        position: 'left',
      },
      monthLabel: {
        show: daySpan > 40,   // one month needs no month name
        color: pal.dim,
        fontSize: 9,
        fontFamily: MONO,
        nameMap: 'EN',
        margin: 5,
      },
      dayLabel: {
        firstDay: 1,
        color: pal.dim,
        fontSize: 9,
        fontFamily: MONO,
        nameMap: ['S', 'M', 'T', 'W', 'T', 'F', 'S'],
        margin: 5,
      },
      guide: { show: false },
    },
    series: [
      {
        type: 'heatmap',
        coordinateSystem: 'calendar',
        data: pairs,
        progressive: 0,
        itemStyle: { borderWidth: 0, borderRadius: 2 },
        emphasis: { itemStyle: { borderColor: pal.text, borderWidth: 1 } },
      },
    ],
  };
}

/* ------------------------------------------------------------ line / bar --- */

function cartesianOption(
  kind: 'line' | 'bar',
  buckets: string[],
  series: Series[],
  meta: { label: string; unit: string },
  pal: Palette,
): Option {
  const colors = series.length === 1 ? [pal.accent] : seriesColors(series.length, pal);
  const stacked = kind === 'bar' && series.length > 1;
  const manyBuckets = buckets.length > 60;

  const seriesDefs = series.map((s, index) => {
    const color = colors[index % colors.length];
    if (kind === 'line') {
      return {
        name: s.label,
        type: 'line',
        data: s.data,
        symbol: 'none',
        smooth: false,
        sampling: buckets.length > 120 ? 'lttb' : undefined,
        lineStyle: { width: series.length === 1 ? 1.6 : 1.2, color },
        itemStyle: { color },
        areaStyle:
          series.length === 1
            ? { color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
                { offset: 0, color: `${color}` },
                { offset: 1, color: 'transparent' },
              ]), opacity: 0.16 }
            : undefined,
        // focus:'series' + an axis tooltip blurs *every* line away on hover, so
        // highlight the hovered line instead of dimming the rest.
        emphasis: { focus: 'none', lineStyle: { width: 2.2 }, itemStyle: { opacity: 1 } },
        blur: { lineStyle: { opacity: 1 }, itemStyle: { opacity: 1 } },
      };
    }
    return {
      name: s.label,
      type: 'bar',
      data: s.data,
      stack: stacked ? 'total' : undefined,
      barMaxWidth: stacked ? 14 : Math.max(3, Math.min(18, Math.floor(600 / Math.max(buckets.length, 1)))),
      barGap: '12%',
      itemStyle: { color, borderRadius: kind === 'bar' && !stacked ? [2, 2, 0, 0] : 0 },
      emphasis: { focus: 'none', itemStyle: { borderColor: pal.text, borderWidth: 1 } },
      blur: { itemStyle: { opacity: 1 } },
    };
  });

  return {
    animation: false,
    grid: { top: series.length > 1 ? 26 : 12, left: 52, right: 14, bottom: 22, containLabel: false },
    legend:
      series.length > 1
        ? {
            type: 'scroll',
            top: 0,
            right: 0,
            left: 0,
            itemWidth: 8,
            itemHeight: 8,
            textStyle: { color: pal.muted, fontSize: 10, fontFamily: MONO },
            pageTextStyle: { color: pal.dim, fontSize: 9 },
            inactiveColor: pal.dim,
          }
        : { show: false },
    tooltip: {
      ...tooltipStyle(pal),
      trigger: 'axis',
      axisPointer: { type: kind === 'bar' ? 'shadow' : 'line', lineStyle: { color: pal.border } },
      formatter: (params: unknown) => formatAxisTooltip(params as TooltipParam[], meta.unit, pal),
    },
    dataZoom: manyBuckets
      ? [
          { type: 'inside', start: Math.max(0, 100 - Math.min(100, (60 / buckets.length) * 100)), end: 100 },
        ]
      : undefined,
    xAxis: {
      type: 'category',
      data: buckets,
      boundaryGap: kind === 'bar',
      ...axisBase(pal),
      splitLine: { show: false },
      axisLabel: {
        color: pal.dim,
        fontSize: 10,
        fontFamily: MONO,
        hideOverlap: true,
        formatter: (value: string) => fmtBucket(value),
      },
    },
    yAxis: {
      type: 'value',
      ...axisBase(pal),
      axisLine: { show: false },
      axisLabel: {
        color: pal.dim,
        fontSize: 10,
        fontFamily: MONO,
        formatter: (value: number) => formatUnit(value, meta.unit),
      },
    },
    series: seriesDefs,
  };
}

interface TooltipParam {
  axisValueLabel?: string;
  seriesName?: string;
  value?: number;
  color?: string;
  marker?: string;
}

function formatAxisTooltip(params: TooltipParam[], unit: string, pal: Palette): string {
  if (!Array.isArray(params) || !params.length) return '';
  const head = params[0]?.axisValueLabel ?? '';
  const shown = params.filter((p) => (p.value ?? 0) !== 0);
  const rows = shown
    .slice(0, 12)
    .map(
      (p) =>
        `<div style="display:flex;gap:6px;align-items:center">${p.marker ?? ''}` +
        `<span style="color:${pal.muted}">${p.seriesName ?? ''}</span>` +
        `<b style="margin-left:auto">${formatUnit(Number(p.value ?? 0), unit)}</b></div>`,
    )
    .join('');
  const hidden = Math.max(shown.length - 12, 0);
  return `<div style="min-width:180px">` +
    `<div style="color:${pal.dim};font-size:10px;margin-bottom:2px">${head}</div>` +
    (rows || `<span style="color:${pal.dim}">no activity</span>`) +
    (hidden > 0 ? `<div style="color:${pal.dim};font-size:10px">+${hidden} more</div>` : '') +
    `</div>`;
}

/* ---------------------------------------------------------------- treemap -- */

/**
 * Recursive treemap over path-shaped nodes (see lib/tree).  Colour identifies
 * the top-level branch, shading separates siblings, so an MCP server and its
 * tools read as one family without any hard-coded category list.
 */
export function hierarchyTreemapOption(
  nodes: TreemapNode[],
  meta: {
    unit: string;
    metricLabel: string;
    detail?: (path: string) => string | null;
    /** paths that are not content (unused window): flat fill, dim ink */
    dimPaths?: string[];
  },
): Option {
  const pal = palette();
  const paletteColors = seriesColors(Math.max(nodes.length, 6), pal);

  const total = (list: TreemapNode[]): number =>
    list.reduce((acc, node) => acc + (node.children?.length ? total(node.children) : node.value), 0);
  const grand = total(nodes) || 1;

  type Styled = Record<string, unknown>;
  const style = (list: TreemapNode[], color: string, depth: number): Styled[] =>
    list.map((node, index) => {
      const own = node.children?.length ? color : shade(color, (index + 1) / (list.length + 1), pal.dark);
      const value = node.children?.length ? total(node.children) : node.value;
      const entry: Styled = {
        name: node.name,
        value,
        path: node.path,
        pct: (value / grand) * 100,
        itemStyle: { color: own },
      };
      if (node.children?.length) entry.children = style(node.children, color, depth + 1);
      return entry;
    });

  const dim = new Set(meta.dimPaths ?? []);
  const dimStyle = { color: pal.border, opacity: 0.28 };
  const data = nodes.map((node, index) => {
    const color = paletteColors[index % paletteColors.length];
    if (dim.has(node.path)) {
      return { name: node.name, value: node.children?.length ? total(node.children) : node.value,
               path: node.path, pct: (node.value / grand) * 100, itemStyle: dimStyle,
               label: { color: pal.muted }, upperLabel: { color: pal.muted } };
    }
    if (node.children?.length) {
      return { name: node.name, value: total(node.children), path: node.path,
               pct: (total(node.children) / grand) * 100,
               itemStyle: { color }, children: style(node.children, color, 1) };
    }
    return { name: node.name, value: node.value, path: node.path,
             pct: (node.value / grand) * 100, itemStyle: { color } };
  });

  return {
    animation: false,
    tooltip: {
      ...tooltipStyle(pal),
      formatter: (params: {
        name: string;
        value: number;
        treePathInfo?: { name: string }[];
        data?: { pct?: number };
      }) => {
        const path = (params.treePathInfo ?? []).slice(1, -1).map((p) => p.name).join(' › ');
        const extra = (params as { data?: { path?: string } }).data?.path ?? params.name;
        const detail = meta.detail?.(extra);
        return `<div style="min-width:160px">${
          path ? `<div style="color:${pal.dim};font-size:10px">${path}</div>` : ''
        }<div style="font-size:12px;margin:1px 0 3px"><b>${params.name}</b></div>
        <div style="display:flex;justify-content:space-between;gap:10px"><span style="color:${
          pal.muted
        }">${meta.metricLabel.toLowerCase()}</span><b>${formatUnit(
          Number(params.value ?? 0),
          meta.unit,
        )}</b></div>
        ${
          params.data?.pct !== undefined
            ? `<div style="display:flex;justify-content:space-between;gap:10px"><span style="color:${
                pal.muted
              }">share</span><b>${fmtPct(params.data.pct, 2)}</b></div>`
            : ''
        }${
          detail
            ? `<div style="display:flex;justify-content:space-between;gap:10px"><span style="color:${
                pal.muted
              }">${detail.split(' ')[0]}</span><b>${detail.split(' ').slice(1).join(' ')}</b></div>`
            : ''
        }</div>`;
      },
    },
    series: [
      {
        type: 'treemap',
        name: meta.metricLabel,
        data,
        left: 2,
        right: 2,
        top: 2,
        bottom: 22,
        roam: false,
        nodeClick: 'zoomToNode',
        zoomToNodeRatio: 0.18,
        squareRatio: 0.8 * 0.62,
        breadcrumb: {
          show: true,
          height: 15,
          bottom: 2,
          left: 4,
          right: 4,
          emptyItemWidth: 18,
          itemStyle: {
            color: pal.panel,
            borderColor: pal.border,
            borderWidth: 1,
            textStyle: { color: pal.muted, fontSize: 10, fontFamily: MONO },
          },
        },
        label: {
          show: true,
          formatter: (params: { name: string; data?: { pct?: number } }) => {
            const pct = params.data?.pct;
            return pct === undefined ? params.name : `{t|${params.name}}\n{p|${fmtPct(pct, 1)}}`;
          },
          fontFamily: MONO,
          fontSize: 11,
          padding: [4, 5],
          overflow: 'truncate',
          rich: {
            t: { color: pal.dark ? '#111' : '#fff', fontSize: 11, fontWeight: 600 },
            p: { color: pal.dark ? '#222' : '#f4f4f4', fontSize: 10, opacity: 0.8 },
          },
        },
        upperLabel: {
          show: true,
          height: 17,
          distance: 0,
          fontFamily: MONO,
          fontSize: 10,
          color: pal.text,
          overflow: 'truncate',
          // the strip has its own style scope, so no `{t|…}` rich markup here
          formatter: (params: { name: string }) => params.name,
        },
        itemStyle: { borderWidth: 1, gapWidth: 2, borderColor: pal.bg, borderRadius: 3 },
        levels: [
          { itemStyle: { borderWidth: 0, gapWidth: 3, borderRadius: 4 } },
          {
            itemStyle: { borderWidth: 1, gapWidth: 2, borderColor: pal.bg, borderRadius: 3 },
            upperLabel: { show: true, height: 17, color: pal.text },
          },
          {
            itemStyle: { borderWidth: 1, gapWidth: 2, borderColor: pal.bg, borderRadius: 2 },
            upperLabel: { show: true, height: 15, color: pal.text },
          },
          { itemStyle: { borderWidth: 1, gapWidth: 1, borderColor: pal.bg }, upperLabel: { show: false } },
        ],
      },
    ],
  };
}

/**
 * Colour per node path: top-level branches take palette slots, descendants take
 * a shade of their parent. Rows and tiles must agree, so both ask for this map.
 */
export function treeColorMap(root: TreeNode | null, slots: string[], dark: boolean): Map<string, string> {
  const out = new Map<string, string>();
  if (!root) return out;
  const walk = (node: TreeNode, color: string) => {
    const kids = node.children;
    kids.forEach((child, index) => {
      const own = kids.length > 1 ? shade(color, (index + 1) / (kids.length + 1), dark) : color;
      out.set(child.path, own);
      walk(child, own);
    });
  };
  root.children.forEach((child, index) => {
    const base = slots[index % slots.length];
    out.set(child.path, base);
    walk(child, base);
  });
  return out;
}

/** Lighter/darker variant of a palette colour, used to separate siblings. */
export function shade(hslColor: string, ratio: number, dark: boolean): string {
  const match = /hsl\(\s*([\d.]+)[\s,]+([\d.]+)%[\s,]+([\d.]+)%\s*\)/.exec(hslColor);
  if (!match) return hslColor;
  const [, h, s, l] = match.map(Number);
  const step = ((ratio % 1) - 0.5) * 26;
  const light = Math.max(dark ? 26 : 22, Math.min(dark ? 84 : 82, l + step));
  return `hsl(${h} ${s * (0.8 + ratio * 0.2)}% ${light}%)`;
}

/* --------------------------------------------------------------- instance -- */

export interface ChartHandle {
  render: (option: Option) => void;
  dispose: () => void;
  resize: () => void;
}

export function createChart(el: HTMLElement, build: () => Option): ChartHandle {
  const chart = echarts.init(el, undefined, { renderer: 'canvas' });
  chart.setOption(build());

  const ro = new ResizeObserver(() => chart.resize());
  ro.observe(el);

  const rerender = () => chart.setOption(build(), { notMerge: true });
  const offTheme = onThemeChange(rerender);
  const onVisible = () => chart.resize();
  window.addEventListener('resize', onVisible);

  return {
    render: (option: Option) => chart.setOption(option, { notMerge: true }),
    resize: () => chart.resize(),
    dispose: () => {
      ro.disconnect();
      offTheme();
      window.removeEventListener('resize', onVisible);
      chart.dispose();
    },
  };
}

/** Heatmap is always a calendar, clamped to the selected window (see calendarOption). */
export function metricOption(
  kind: ChartKind,
  buckets: string[],
  series: Series[],
  meta: { label: string; unit: string; start?: string | null; end?: string | null },
): Option {
  const pal = palette();
  if (kind === 'heatmap') return calendarOption(buckets, sumSeries(series), meta, pal);
  return cartesianOption(kind, buckets, series, meta, pal);
}

function sumSeries(series: Series[]): number[] {
  if (!series.length) return [];
  const length = Math.max(...series.map((s) => s.data.length));
  const out = new Array<number>(length).fill(0);
  for (const s of series) {
    s.data.forEach((value, index) => {
      out[index] += Number(value) || 0;
    });
  }
  return out;
}
