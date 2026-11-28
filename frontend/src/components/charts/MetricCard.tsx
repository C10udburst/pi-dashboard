import { useMemo, useState } from 'preact/hooks';
import { api, type MetricBlock } from '../../lib/api';
import { metricOption, type ChartKind } from '../../lib/charts';
import { formatValue } from '../../lib/format';
import { toApiFilters } from '../../lib/filters';
import { useApi, useFilters, useTheme } from '../../hooks';
import { metricMeta } from '../../lib/facets';
import { useQueryKey } from '../../hooks/facets';
import { Card, Empty, Segmented } from '../ui';
import { EChart } from './EChart';

export type Bucket = 'hour' | 'day' | 'week' | 'month';

const KINDS: { value: ChartKind; label: string; title: string }[] = [
  { value: 'heatmap', label: 'heat', title: 'calendar heatmap over the selected range' },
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
  /** the view this metric reads best in, decided by the page's card spec */
  initialKind?: ChartKind;
  initialGroup?: string;
}) {
  const [kind, setKind] = useState<ChartKind>(props.initialKind ?? 'line');
  const [group, setGroup] = useState(props.initialGroup ?? 'none');
  // A calendar cell holds one summed value per day, so heat has nothing to split.
  const onKind = (next: ChartKind) => {
    setKind(next);
    if (next === 'heatmap') setGroup('none');
  };
  const canSplit = props.groupable !== false && kind !== 'heatmap';
  const changeGroup = (next: string) => setGroup(kind === 'heatmap' ? 'none' : next);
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

  // Offer only splits this metric can actually answer: a chip that returns
  // nothing is worse than no chip.
  const meta = metricMeta(props.metric);
  const offered = GROUPS.filter((option) => {
    if (option.value === 'none') return true;
    if (option.value === 'tool') return meta?.tool_groupable ?? false;
    return meta ? meta.groupable : true;
  });
  const split = canSplit && group !== 'none';
  const groups = canSplit ? offered : [GROUPS[0]];

  return (
    <Card
      title={props.label}
      subtitle={
        block && (
          <>
            <span class="num" title="total over the selected range">
              {formatValue(block.total, block.unit)}
            </span>
            {block.omitted_groups > 0 && (
              <span class="micro" title={`${block.omitted_groups} more groups are not plotted`}>
                top {block.series.length} of {block.series.length + block.omitted_groups}
              </span>
            )}
          </>
        )
      }
      tools={
        <>
          <Segmented options={KINDS} value={kind} onChange={onKind} ariaLabel="chart type" />
          <Segmented options={groups} value={canSplit ? group : 'none'} onChange={changeGroup}
                     ariaLabel="split series" />
        </>
      }
      bodyClass={split ? '' : ''}
    >
      {request.error ? (
        <Empty>{request.error}</Empty>
      ) : block?.note ? (
        <Empty>{block.note}</Empty>
      ) : (
        <EChart option={option} height={props.height ?? 200} loading={request.loading} />
      )}
    </Card>
  );
}
