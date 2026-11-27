import { api, type KpiItem } from '../../lib/api';
import { toApiFilters } from '../../lib/filters';
import { formatValue } from '../../lib/format';
import { useApi, useFilters } from '../../hooks';
import { useQueryKey } from '../../hooks/facets';
import { Skeleton } from '../ui';

/** Metrics whose fall is good, so the delta colour has to flip. */
const LOWER_IS_BETTER = new Set(['tool_error_rate', 'cost', 'llm_duration_avg', 'tool_duration_avg']);

export const DEFAULT_KPIS = [
  'tokens',
  'cost',
  'cache_hit_rate',
  'tool_error_rate',
  'tool_calls',
  'messages',
  'sessions',
  'llm_duration_avg',
];

export function KpiStrip() {
  const filters = toApiFilters(useFilters());
  const queryKey = useQueryKey();
  const request = useApi((signal) => api.summary(filters, signal), `${queryKey}|summary`);

  if (request.loading && !request.data) {
    return (
      <section class="kpi-grid" aria-label="key metrics">
        {DEFAULT_KPIS.map((key) => (
          <div class="kpi" key={key}>
            <Skeleton rows={2} />
          </div>
        ))}
      </section>
    );
  }

  const items = request.data ? Object.values(request.data) : [];

  return (
    <section class="kpi-grid" aria-label="key metrics">
      {items.map((item) => (
        <KpiCard key={item.key} item={item} />
      ))}
    </section>
  );
}

function KpiCard({ item }: { item: KpiItem }) {
  const coverage = item.key === '_cost_coverage';
  const delta = item.delta_pct;
  const better = delta === null ? null : LOWER_IS_BETTER.has(item.key) ? delta < 0 : delta > 0;

  return (
    <div class="kpi" title={coverage ? 'share of tokens with a known price' : `${item.label} — previous equal window: ${formatValue(item.previous, item.unit)}`}>
      <div class="kpi-label">{item.label}</div>
      <div class="kpi-value num">{formatValue(item.value, item.unit)}</div>
      <div class="kpi-foot">
        {coverage ? (
          <span class="micro">priced tokens</span>
        ) : delta === null ? (
          <span class="micro">no previous window</span>
        ) : (
          <span class={`pill ${better ? 'pill-ok' : 'pill-warn'}`}>
            {delta > 0 ? '▲' : '▼'} {Math.abs(delta).toFixed(1)}%
          </span>
        )}
      </div>
    </div>
  );
}
