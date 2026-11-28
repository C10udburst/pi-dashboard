import { useState } from 'preact/hooks';
import { KpiStrip } from '../kpi/KpiStrip';
import { MetricCard, type Bucket } from '../charts/MetricCard';
import { PageControls } from '../PageControls';
import { usePrefs } from '../../hooks';
import type { ChartKind } from '../../lib/charts';

/**
 * Overview island: KPI strip over a grid of per-metric cards.  Each card fetches
 * its own single-metric series, so the page paints progressively instead of
 * waiting for one fat request.
 */

interface Spec {
  metric: string;
  label: string;
  unit: string;
  /** the shape the metric answers in: totals, or split by a dimension */
  kind: ChartKind;
  group: string;
  height?: number;
  groupable?: boolean;
}

/**
 * Every card opens on the view that makes its metric readable: a calendar for
 * volume, a split by whoever produced it for cost and tool behaviour.
 */
const CARDS: Spec[] = [
  { metric: 'tokens', label: 'Tokens', unit: 'tokens', kind: 'heatmap', group: 'none' },
  { metric: 'cost', label: 'Cost', unit: 'usd', kind: 'line', group: 'model' },
  { metric: 'input_tokens', label: 'Input tokens', unit: 'tokens', kind: 'bar', group: 'path' },
  { metric: 'output_tokens', label: 'Output tokens', unit: 'tokens', kind: 'bar', group: 'role' },
  { metric: 'cache_read_tokens', label: 'Cache read tokens', unit: 'tokens', kind: 'bar', group: 'gateway' },
  { metric: 'cache_write_tokens', label: 'Cache write tokens', unit: 'tokens', kind: 'bar', group: 'gateway' },
  {
    metric: 'cache_hit_rate',
    label: 'Cache hit rate',
    unit: 'percent',
    kind: 'line',
    group: 'none',
    groupable: false,
  },
  { metric: 'tool_calls', label: 'Tool calls', unit: 'count', kind: 'line', group: 'tool' },
  { metric: 'tool_errors', label: 'Tool errors', unit: 'count', kind: 'bar', group: 'tool' },
  { metric: 'tool_error_rate', label: 'Tool error rate', unit: 'percent', kind: 'line', group: 'tool' },
  { metric: 'tool_duration_avg', label: 'Tool duration (avg)', unit: 'ms', kind: 'bar', group: 'tool' },
  { metric: 'llm_duration_avg', label: 'LLM latency (avg)', unit: 'ms', kind: 'line', group: 'gateway' },
  { metric: 'messages', label: 'Messages', unit: 'count', kind: 'bar', group: 'role' },
  { metric: 'user_messages', label: 'User turns', unit: 'count', kind: 'bar', group: 'path' },
  { metric: 'sessions', label: 'Active sessions', unit: 'count', kind: 'heatmap', group: 'none', groupable: false },
  { metric: 'compactions', label: 'Compactions', unit: 'count', kind: 'bar', group: 'path' },
];

export function OverviewPage() {
  const { prefs } = usePrefs();
  const [bucket, setBucket] = useState<Bucket>(prefs.grain);
  return (
    <>
      <KpiStrip />
      <PageControls bucket={bucket} onBucket={setBucket} />
      <div class="grid grid-2">
        {CARDS.map((spec) => (
          <MetricCard
            key={spec.metric}
            metric={spec.metric}
            label={spec.label}
            unit={spec.unit}
            bucket={bucket}
            initialKind={spec.kind}
            initialGroup={spec.group}
            groupable={spec.groupable}
            height={spec.height ?? 200}
          />
        ))}
      </div>
    </>
  );
}
