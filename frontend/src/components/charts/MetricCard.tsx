import { useMemo, useState } from 'preact/hooks';
import { api, type MetricBlock } from '../../lib/api';
import { metricOption, type ChartKind } from '../../lib/charts';
import { formatValue } from '../../lib/format';
import { toApiFilters } from '../../lib/filters';
import { useApi, useFilters, useTheme } from '../../hooks';
import { useQueryKey } from '../../hooks/facets';
import { Card, Empty, Segmented } from '../ui';
import { EChart } from './EChart';

export type Bucket = 'day' | 'week' | 'month';

const KINDS: { value: ChartKind; label: string; title: string }[] = [
  { value: 'heatmap', label: 'heat', title: 'calendar heatmap (all history)' },
  { value: 'line', label: 'line', title: 'line over the selected range' },
  { value: 'bar', label: 'bar', title: 'stacked bars over the selected range' },
];

const GROUPS: { value: string; label: string; title: string }[] = [
  { value: 'none', label: 'total', title: 'single series' },
  { value: 'model', label: 'model', title: 'split by model (top 10)' },
  { value: 'gateway', label: 'gateway', title: 'split by LLM gateway' },
  { value: 'tool', label: 'tool', title: 'split by tool name' },
  { value: 'role', label: 'role', title: 'split by message role' },
  { value: 'agent', label: 'agent', title: 'split by agent' },
  { value: 'path', label: 'project', title: 'split by working directory' },
];

/**
 * One metric, one card, one request.  The card owns its own view state (chart
 * kind, optional split) so switching a view never refetches the others.
 */
export function MetricCard(props: {
  metric: string;
  label: string;
  unit: string;
  bucket: Bucket;
  groupable?: boolean;
  height?: number;
  initialKind?: ChartKind;
}) {
  const [kind, setKind] = useState<ChartKind>(props.initialKind ?? 'heatmap');
  const [group, setGroup] = useState('none');
  const filters = useFilters();
  const apiFilters = toApiFilters(filters);
  const queryKey = useQueryKey();
  const { theme } = useTheme();

  const request = useApi(
    (signal) => api.timeseries(apiFilters, [props.metric], props.bucket, group, signal),
    `${queryKey}|${props.metric}|${props.bucket}|${group}`,
  );

  const block: MetricBlock | null = request.data?.metrics?.[props.metric] ?? null;

  const option = useMemo(() => {
    if (!block) return null;
    const buckets = request.data?.buckets ?? [];
    if (!block.series.length || !buckets.length) return null;
    return metricOption(kind as ChartKind, buckets, block.series, {
      label: props.label,
      unit: props.unit,
      start: filters.start,
      end: filters.end,
    });
    // theme is a dependency: the option carries literal palette colours
  }, [block, request.data?.buckets, kind, props.label, props.unit, filters.start, filters.end, theme]);

  const split = group !== 'none';
  const groups = props.groupable === false ? [GROUPS[0]] : GROUPS;

  return (
    <Card
      title={props.label}
      subtitle={
        block && (
          <span class="num" title="total over the selected range">
            {formatValue(block.total, block.unit)}
          </span>
        )
      }
      tools={
        <>
          <Segmented options={KINDS} value={kind} onChange={setKind} ariaLabel="chart type" />
          <Segmented options={groups} value={group} onChange={setGroup} ariaLabel="split series" />
        </>
      }
      bodyClass={split ? '' : ''}
    >
      {request.error ? (
        <Empty>{request.error}</Empty>
      ) : (
        <EChart option={option} height={props.height ?? 200} loading={request.loading} />
      )}
    </Card>
  );
}
