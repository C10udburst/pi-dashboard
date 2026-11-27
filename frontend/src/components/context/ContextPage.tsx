import { useMemo, useState } from 'preact/hooks';
import { api, type CatalogState, type CompositionCategory, type CompositionPayload } from '../../lib/api';
import { treemapOption } from '../../lib/charts';
import { toApiFilters } from '../../lib/filters';
import { fmtInt, fmtPct, formatValue } from '../../lib/format';
import { palette } from '../../lib/theme';
import { useApi, useFilters } from '../../hooks';
import { useQueryKey } from '../../hooks/facets';
import { Card, Empty, Segmented, Skeleton } from '../ui';
import { EChart } from '../charts/EChart';
import { rowColor, ShareBar } from '../table/atoms';

/**
 * Context composition island.
 *
 * "avg turn" averages every session's mean turn footprint, "peak session" uses
 * each session's largest turn — the two answers a context-engineer actually
 * wants: what a turn usually costs and what it costs at worst.
 */

const MODES = [
  { value: 'avg_turn', label: 'avg turn', title: 'mean footprint per session' },
  { value: 'peak_session', label: 'peak', title: 'largest turn of each session' },
];

export function ContextPage() {
  const [mode, setMode] = useState('avg_turn');
  const [headroom, setHeadroom] = useState(true);

  const apiFilters = toApiFilters(useFilters());
  const queryKey = useQueryKey();
  const request = useApi(
    (signal) => api.composition(apiFilters, mode, headroom, signal),
    `${queryKey}|ctx|${mode}|${headroom}`,
  );

  const data = request.data as CompositionPayload | null;
  const categories = data?.categories ?? [];

  return (
    <>
      <Card
        title="Context window footprint"
        subtitle={data ? `${fmtInt(data.sessions)} sessions · ${mode === 'peak_session' ? 'largest turn' : 'mean turn'}` : undefined}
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
            <UtilisationNote data={data} />
          </div>
        )}
      </Card>

      <Card
        title="Composition"
        subtitle={data ? `${formatValue(data.used_tokens, 'tokens')} of ${formatValue(data.context_limit, 'tokens')} window` : undefined}
      >
        {request.error ? (
          <Empty>{request.error}</Empty>
        ) : !data ? (
          <Skeleton rows={8} />
        ) : (
          <div class="grid grid-2">
            <ContextTreemap categories={categories} />
            <ContextBreakdown categories={categories} />
          </div>
        )}
      </Card>
    </>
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
      <span class="tag">headroom</span> is unfilled window, not measured content.
    </div>
  );
}

function ContextTreemap(props: { categories: CompositionCategory[] }) {
  const pal = palette();
  const option = useMemo(() => {
    if (!props.categories.length) return null;
    return treemapOption(props.categories, pal);
  }, [props.categories, pal]);

  return <EChart option={option} height={320} emptyMessage="no composition for these filters" />;
}

function ContextBreakdown(props: { categories: CompositionCategory[] }) {
  const rows = props.categories.filter((category) => category.tokens > 0);
  if (!rows.length) return <Empty>nothing accounted for</Empty>;
  return (
    <div style="display:flex;flex-direction:column;gap:4px;min-width:0">
      {rows.map((category) => (
        <div key={category.key} style="min-width:0">
          <div style="display:flex;align-items:baseline;gap:8px">
            <span class="dot" style={{ background: rowColor(category.key) }} aria-hidden="true" />
            <span style="flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title={category.key}>
              {category.label}
            </span>
            <span class="num micro">{formatValue(category.tokens, 'tokens')}</span>
            <span class="num micro" style="width:46px">
              {fmtPct(category.pct, 1)}
            </span>
          </div>
          <ShareBar ratio={category.pct / 100} color={rowColor(category.key)} />
          {category.children && category.children.length > 0 && (
            <div style="margin:3px 0 0 13px;display:flex;flex-direction:column;gap:2px">
              {category.children.slice(0, 8).map((child) => (
                <div
                  key={child.key}
                  style="display:flex;align-items:baseline;gap:8px"
                  title={`${child.label}: ${fmtInt(child.tokens)} tokens${child.calls ? ` · ${fmtInt(child.calls)} calls` : ''}`}
                >
                  <span class="micro" style="flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">
                    {child.label}
                  </span>
                  <span class="num micro">{formatValue(child.tokens, 'tokens')}</span>
                  <span class="num micro" style="width:46px">
                    {fmtPct(child.pct, 1)}
                  </span>
                </div>
              ))}
            </div>
          )}
        </div>
      ))}
    </div>
  );
}
