import { useState } from 'preact/hooks';
import { api, type SessionRow } from '../../lib/api';
import { toApiFilters } from '../../lib/filters';
import { basename, fmtDateTime, fmtInt, formatValue, relTime, truncate } from '../../lib/format';
import { useApi, useFilters, usePrefs } from '../../hooks';
import { useQueryKey } from '../../hooks/facets';
import { Card, Empty, Pill, Segmented, Skeleton } from '../ui';
import { EntityCell } from '../table/atoms';

/** Sessions island: the newest sessions matching the filters, with drill-down numbers. */

const PAGES = [
  { value: '25', label: '25', title: '25 newest' },
  { value: '50', label: '50', title: '50 newest' },
  { value: '200', label: '200', title: '200 newest' },
];

export function SessionsPage() {
  const { prefs } = usePrefs();
  const [size, setSize] = useState(String(prefs.sessionsPerPage));
  const [offset, setOffset] = useState(0);
  const [query, setQuery] = useState('');

  const apiFilters = toApiFilters(useFilters());
  const queryKey = useQueryKey();
  const request = useApi(
    (signal) => api.sessions(apiFilters, Number(size), offset, signal),
    `sessions|${queryKey}|${size}|${offset}`,
  );

  const rows = request.data?.rows ?? [];
  const total = request.data?.total ?? 0;

  const visible = (() => {
    const needle = query.trim().toLowerCase();
    if (!needle) return rows;
    return rows.filter((row) =>
      `${row.title ?? ''} ${row.primary_model ?? ''} ${row.resolved_disk_path} ${row.agent_name} ${row.llm_gateway ?? ''}`
        .toLowerCase()
        .includes(needle),
    );
  })();

  return (
    <Card
      title="Sessions"
      subtitle={
        request.data ? (
          <span>
            {fmtInt(total)} matching · {fmtInt(offset + 1)}–{fmtInt(Math.min(offset + rows.length, total))}
          </span>
        ) : undefined
      }
      tools={
        <>
          <span class="field">
            <span class="micro">find</span>
            <input
              type="search"
              value={query}
              placeholder="title, model, path…"
              aria-label="filter loaded sessions"
              onInput={(event) => setQuery((event.target as HTMLInputElement).value)}
              style="border:0;background:transparent;color:inherit;font:inherit;width:150px"
            />
          </span>
          <Segmented options={PAGES} value={size} onChange={(value) => { setSize(value); setOffset(0); }} ariaLabel="page size" />
          <button type="button" class="btn" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - Number(size)))}>
            ← prev
          </button>
          <button
            type="button"
            class="btn"
            disabled={offset + rows.length >= total}
            onClick={() => setOffset(offset + Number(size))}
          >
            next →
          </button>
        </>
      }
    >
      {request.error ? (
        <Empty>{request.error}</Empty>
      ) : request.loading && !request.data ? (
        <Skeleton rows={10} />
      ) : (
        <div class="tablewrap">
          <table class="tbl">
            <thead>
              <tr>
                <th style={{ width: 132 }}>started</th>
                <th style={{ width: 74 }}>agent</th>
                <th>project</th>
                <th style={{ width: 120 }}>gateway</th>
                <th style={{ width: 150 }}>model</th>
                <th>title</th>
                <th style={{ width: 64 }} title="assistant turns">
                  turns
                </th>
                <th style={{ width: 74 }} title="tool calls">
                  tools
                </th>
                <th style={{ width: 88 }}>tokens</th>
                <th style={{ width: 84 }}>cost</th>
              </tr>
            </thead>
            <tbody>
              {visible.length === 0 ? (
                <Empty colSpan={10}>no sessions for the current filters</Empty>
              ) : (
                visible.map((row) => <SessionRowView key={row.session_uuid} row={row} />)
              )}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}

/** `pi/agent` vs `omp/…` reads at a glance without a legend. */
function agentTone(label: string): 'accent' | 'default' {
  return label.startsWith('omp') ? 'accent' : 'default';
}

function SessionRowView({ row }: { row: SessionRow }) {
  return (
    <tr>
      <td class="micro" title={fmtDateTime(row.started_at)}>
        {relTime(row.started_at)}
      </td>
      <td>
        <Pill tone={agentTone(row.agent_label)} title={`source root ${row.source_root}`}>
          {row.agent_label}
        </Pill>
      </td>
      <td title={row.resolved_disk_path}>{truncate(basename(row.resolved_disk_path), 30)}</td>
      <td title={row.llm_gateway ?? ''}>{truncate(row.llm_gateway ?? '—', 16)}</td>
      <td>
        <EntityCell value={row.primary_model ?? ''} label={truncate(row.primary_model ?? '—', 22)} />
      </td>
      <td title={row.title ?? ''} style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">
        {row.title ?? <span class="muted">untitled</span>}
      </td>
      <td class="num" title={`${row.user_turn_count} user turns`}>
        {fmtInt(row.turn_count)}
      </td>
      <td class="num">{fmtInt(row.tool_call_count)}</td>
      <td class="num">{formatValue(row.total_tokens, 'tokens')}</td>
      <td class="num">{formatValue(row.cost_usd, 'usd')}</td>
    </tr>
  );
}
