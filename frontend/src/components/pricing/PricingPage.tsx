import { useState } from 'preact/hooks';
import { api, type CatalogState, type PricingRow, type ResolvedPricing } from '../../lib/api';
import { fmtInt } from '../../lib/format';
import { useApi, useSynced } from '../../hooks';
import { Card, Empty, Pill, Skeleton } from '../ui';

/**
 * Pricing island: where every rate on the dashboard came from, and how to
 * override one.  Nothing here is hardcoded in the backend — the ladder is
 * provider report → rates learned from those reports → agent config → public
 * catalogues → *unknown* (shown as unpriced tokens, never as a guess).
 */

const PRIORITY_LABEL: { min: number; label: string; tone: 'accent' | 'ok' | 'warn' | 'default' }[] = [
  { min: 100, label: 'manual override', tone: 'accent' },
  { min: 40, label: 'learned from usage.cost', tone: 'ok' },
  { min: 30, label: 'agent models.json', tone: 'ok' },
  { min: 20, label: 'openrouter catalogue', tone: 'default' },
  { min: 10, label: 'litellm catalogue', tone: 'default' },
  { min: 0, label: 'unknown priority', tone: 'warn' },
];

function sourceOf(priority: number) {
  return PRIORITY_LABEL.find((entry) => priority >= entry.min) ?? PRIORITY_LABEL[PRIORITY_LABEL.length - 1];
}

export function PricingPage() {
  const synced = useSynced();
  const [query, setQuery] = useState('');
  const request = useApi((signal) => api.pricing(query || undefined, 400, signal), `pricing|${query}|${synced}`);

  return (
    <>
      <div class="grid grid-2">
        <CatalogCard catalog={request.data?.catalog ?? null} loading={request.loading} />
        <ResolverCard />
      </div>

      <Card
        title="Price table"
        subtitle={request.data ? `${fmtInt(request.data.rows.length)} patterns` : undefined}
        tools={
          <span class="field">
            <span class="micro">pattern</span>
            <input
              type="search"
              value={query}
              placeholder="claude, gpt-4o, groq/…"
              aria-label="search price patterns"
              onInput={(event) => setQuery((event.target as HTMLInputElement).value)}
              style="border:0;background:transparent;color:inherit;font:inherit;width:150px"
            />
          </span>
        }
      >
        {request.error ? (
          <Empty>{request.error}</Empty>
        ) : !request.data ? (
          <Skeleton rows={10} />
        ) : (
          <PriceTable rows={request.data.rows} onChanged={request.reload} />
        )}
      </Card>
    </>
  );
}

function CatalogCard(props: { catalog: CatalogState | null; loading: boolean }) {
  const catalog = (props.catalog ?? {}) as { synced_at?: number; sources?: string[]; errors?: string[] };
  const syncedAt = catalog.synced_at ? new Date(catalog.synced_at * 1000) : null;
  const errors = catalog.errors ?? [];
  return (
    <Card
      title="Public catalogues"
      subtitle={syncedAt ? syncedAt.toLocaleString() : 'never fetched'}
      tools={<Pill tone={errors.length ? 'warn' : 'ok'}>{errors.length ? `${errors.length} source errors` : 'sources ok'}</Pill>}
    >
      {props.loading && !props.catalog ? (
        <Skeleton rows={3} />
      ) : (
        <div style="display:flex;flex-direction:column;gap:5px">
          <div class="micro" style="line-height:1.55">
            Rates are per million tokens, converted from the per-token values the catalogues publish.
            An unpriced model contributes <span class="tag">0</span> cost and its tokens are counted as
            unpriced, so a missing price stays visible instead of being invented.
          </div>
          {(catalog.sources ?? []).map((source) => (
            <code class="micro" key={source} style="word-break:break-all">
              {source}
            </code>
          ))}
          {errors.map((error) => (
            <Pill key={error} tone="danger" title={error}>
              {error.slice(0, 80)}
            </Pill>
          ))}
        </div>
      )}
    </Card>
  );
}

function ResolverCard() {
  const [model, setModel] = useState('');
  const [result, setResult] = useState<ResolvedPricing | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const resolve = async () => {
    if (!model.trim()) return;
    setBusy(true);
    setError(null);
    try {
      setResult(await api.pricingResolved(model.trim()));
    } catch (cause) {
      setResult(null);
      setError(cause instanceof Error ? cause.message : String(cause));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card
      title="What would this model cost?"
      subtitle="resolves a model id exactly the way the parser does"
      tools={
        <button type="button" class="btn" onClick={resolve} disabled={busy || !model.trim()}>
          {busy ? 'resolving…' : 'resolve'}
        </button>
      }
    >
      <div style="display:flex;flex-direction:column;gap:6px">
        <input
          class="ms-search"
          style="width:100%"
          type="search"
          value={model}
          placeholder="model id as it appears in the session log"
          aria-label="model id to resolve"
          onInput={(event) => setModel((event.target as HTMLInputElement).value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter') void resolve();
          }}
        />
        {error && <Pill tone="danger">{error}</Pill>}
        {!result && !error && <Empty>enter a model id</Empty>}
        {result && (
          <div class="kpi-grid">
            <Cell
              label="priced"
              value={result.known ? 'yes' : 'no'}
              title={result.known ? `matched ${result.matched_pattern ?? ''}` : 'no pattern matched — cost stays 0 and tokens count as unpriced'}
            />
            <Cell label="matched pattern" value={result.matched_pattern ?? '—'} title="the pattern the resolver picked" />
            <Cell label="input /Mtok" value={money(result.input_cost_per_mtok)} title="" />
            <Cell label="output /Mtok" value={money(result.output_cost_per_mtok)} title="" />
            <Cell label="cache read /Mtok" value={money(result.cache_read_cost_per_mtok)} title="" />
            <Cell label="cache write /Mtok" value={money(result.cache_write_cost_per_mtok)} title="" />
            <Cell label="context limit" value={fmtInt(result.context_limit)} title="from model_info, else the configured default" />
          </div>
        )}
      </div>
    </Card>
  );
}

function PriceTable(props: { rows: PricingRow[]; onChanged: () => void }) {
  const [pending, setPending] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);

  const remove = async (pattern: string) => {
    setPending(pattern);
    try {
      const done = await api.deletePricing(pattern);
      setNote(done.ok ? `deleted ${pattern}` : `${pattern} was already gone`);
      props.onChanged();
    } catch (cause) {
      setNote(cause instanceof Error ? cause.message : String(cause));
    } finally {
      setPending(null);
    }
  };

  return (
    <div style="display:flex;flex-direction:column;gap:6px;min-width:0">
      <OverrideForm onSaved={() => { setNote('override saved'); props.onChanged(); }} />
      {note && <span class="micro">{note}</span>}
      <div class="tablewrap">
        <table class="tbl">
          <thead>
            <tr>
              <th>pattern</th>
              <th>source</th>
              <th style={{ width: 90 }}>input</th>
              <th style={{ width: 90 }}>output</th>
              <th style={{ width: 96 }}>cache read</th>
              <th style={{ width: 96 }}>cache write</th>
              <th style={{ width: 60 }}>prio</th>
              <th style={{ width: 60 }} title="no sort for the action column">
                &nbsp;
              </th>
            </tr>
          </thead>
          <tbody>
            {props.rows.length === 0 ? (
              <Empty colSpan={8}>no patterns match</Empty>
            ) : (
              props.rows.map((row) => {
                const source = sourceOf(row.priority);
                return (
                  <tr key={row.model_pattern}>
                    <td title={row.note ?? row.model_pattern}>
                      <code>{row.model_pattern}</code>
                    </td>
                    <td>
                      <Pill tone={source.tone} title={row.note ?? ''}>
                        {source.label}
                      </Pill>
                    </td>
                    <td class="num">{money(row.input_cost_per_mtok)}</td>
                    <td class="num">{money(row.output_cost_per_mtok)}</td>
                    <td class="num">{money(row.cache_read_cost_per_mtok)}</td>
                    <td class="num">{money(row.cache_write_cost_per_mtok)}</td>
                    <td class="num">{row.priority}</td>
                    <td>
                      {row.priority >= 100 ? (
                        <button
                          type="button"
                          class="btn"
                          title={`delete override ${row.model_pattern}`}
                          disabled={pending === row.model_pattern}
                          onClick={() => void remove(row.model_pattern)}
                        >
                          {pending === row.model_pattern ? '…' : 'del'}
                        </button>
                      ) : null}
                    </td>
                  </tr>
                );
              })
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function OverrideForm(props: { onSaved: () => void }) {
  const [pattern, setPattern] = useState('');
  const [input, setInput] = useState('0');
  const [output, setOutput] = useState('0');
  const [cacheRead, setCacheRead] = useState('0');
  const [cacheWrite, setCacheWrite] = useState('0');
  const [status, setStatus] = useState<string | null>(null);

  const save = async () => {
    if (!pattern.trim()) return;
    try {
      await api.setPricing(pattern.trim(), {
        input_cost_per_mtok: Number(input) || 0,
        output_cost_per_mtok: Number(output) || 0,
        cache_read_cost_per_mtok: Number(cacheRead) || 0,
        cache_write_cost_per_mtok: Number(cacheWrite) || 0,
        priority: 100,
        note: 'manual override from the dashboard',
      });
      setStatus(`saved ${pattern.trim()}`);
      props.onSaved();
    } catch (cause) {
      setStatus(cause instanceof Error ? cause.message : String(cause));
    }
  };

  return (
    <div style="display:flex;flex-wrap:wrap;gap:6px;align-items:center">
      <span class="field" style={{ width: '220px' }}>
        <span class="micro">override</span>
        <input
          type="text"
          value={pattern}
          placeholder="model id or glob"
          aria-label="price pattern to override"
          onInput={(event) => setPattern((event.target as HTMLInputElement).value)}
          style="border:0;background:transparent;color:inherit;font:inherit;width:100%"
        />
      </span>
      <RateField label="in" value={input} onChange={setInput} />
      <RateField label="out" value={output} onChange={setOutput} />
      <RateField label="cache r" value={cacheRead} onChange={setCacheRead} />
      <RateField label="cache w" value={cacheWrite} onChange={setCacheWrite} />
      <button type="button" class="btn btn-primary" onClick={() => void save()} disabled={!pattern.trim()}>
        save
      </button>
      {status && <span class="micro">{status}</span>}
    </div>
  );
}

function RateField(props: { label: string; value: string; onChange: (value: string) => void }) {
  return (
    <span class="field">
      <span class="micro">{props.label}</span>
      <input
        type="number"
        step="0.01"
        value={props.value}
        aria-label={`${props.label} USD per million tokens`}
        onInput={(event) => props.onChange((event.target as HTMLInputElement).value)}
        style="border:0;background:transparent;color:inherit;font:inherit;width:56px"
      />
    </span>
  );
}

function Cell(props: { label: string; value: string; title?: string }) {
  return (
    <div class="kpi" title={props.title}>
      <div class="kpi-label">{props.label}</div>
      <div class="kpi-value num" style={{ fontSize: '13px' }}>
        {props.value}
      </div>
    </div>
  );
}

function money(value: number): string {
  if (!value) return '$0';
  if (value >= 1000) return `$${fmtInt(value)}`;
  return `$${value.toFixed(value < 1 ? 4 : 2)}`;
}
