import { useEffect, useRef, useState } from 'preact/hooks';
import { useFilters } from '../../hooks';
import { useFacets } from '../../hooks/facets';
import { getFilters, PRESET_LIST, setFilters, type Preset } from '../../lib/filters';
import { truncate } from '../../lib/format';
import { Pill } from '../ui';

const KIND_LABEL: Record<FacetKind, string> = {
  agents: 'Agent',
  gateways: 'Gateway',
  models: 'Model',
  paths: 'Project',
};

export type FacetKind = 'agents' | 'gateways' | 'models' | 'paths';

/** Multi-select dropdown over a facet; empty selection means "no constraint". */
export function MultiSelect(props: { kind: FacetKind }) {
  const kind = props.kind;
  const items = useFacets(kind);
  const filters = useFilters();
  const selected = filters[kind];
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const root = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!open) return;
    const onDocClick = (event: MouseEvent) => {
      if (root.current && !root.current.contains(event.target as Node)) setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpen(false);
    };
    document.addEventListener('click', onDocClick);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('click', onDocClick);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]);

  const visible = query
    ? items.filter((item) =>
        `${item.value} ${item.label ?? ''}`.toLowerCase().includes(query.toLowerCase()),
      )
    : items;
  const chosen = new Set(selected);

  const toggle = (value: string) => {
    const next = new Set(chosen);
    if (next.has(value)) next.delete(value);
    else next.add(value);
    setFilters({ [kind]: Array.from(next) });
  };

  const preview =
    selected.length === 0
      ? 'all'
      : selected.length === 1
        ? truncate(selected[0], 18)
        : `+${selected.length - 1}`;

  return (
    <div class="ms" ref={root}>
      <button
        type="button"
        class="ms-toggle"
        data-count={selected.length}
        aria-expanded={open}
        onClick={() => setOpen((value) => !value)}
      >
        <span class="ms-label">{KIND_LABEL[kind]}</span>
        <span class="ms-preview micro">{preview}</span>
        {selected.length > 0 && <span class="ms-count">{selected.length}</span>}
        <span class="caret">▾</span>
      </button>

      {open && (
        <div class="ms-panel" style="display:block" role="dialog" aria-label={`${KIND_LABEL[kind]} filter`}>
          <input
            class="ms-search"
            type="search"
            autoFocus
            placeholder={`filter ${KIND_LABEL[kind].toLowerCase()}…`}
            value={query}
            onInput={(event) => setQuery((event.target as HTMLInputElement).value)}
          />
          <div class="ms-list" role="listbox" aria-multiselectable="true">
            {visible.length === 0 && <div class="empty">no matches</div>}
            {visible.map((item) => (
              <button
                key={item.value}
                type="button"
                class="ms-item"
                role="option"
                aria-checked={chosen.has(item.value)}
                onClick={() => toggle(item.value)}
              >
                <span class="ms-box" />
                <span title={item.value}>{truncate(item.label ?? item.value, 46)}</span>
                <span class="ms-n">{item.count}</span>
              </button>
            ))}
          </div>
          <div class="ms-foot">
            <button type="button" class="btn" onClick={() => setFilters({ [kind]: visible.map((i) => i.value) })}>
              select all
            </button>
            <button type="button" class="btn" onClick={() => setFilters({ [kind]: [] })}>
              clear
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

const PRESET_LABEL: Record<Preset, string> = {
  '7d': '7d',
  '30d': '30d',
  '90d': '90d',
  ytd: 'ytd',
  all: 'all',
  custom: 'custom',
};

export function RangePicker() {
  const filters = useFilters();
  return (
    <>
      <span class="seg" role="group" aria-label="date range">
        {PRESET_LIST.map((preset) => (
          <button
            key={preset}
            type="button"
            aria-pressed={filters.preset === preset}
            title={preset === 'custom' ? 'pick exact dates' : `${preset} ending at the newest session`}
            onClick={() => setFilters({ preset })}
          >
            {PRESET_LABEL[preset]}
          </button>
        ))}
      </span>
      {filters.preset === 'custom' && (
        <span class="field">
          <input
            type="date"
            value={filters.start ?? ''}
            onChange={(event) => setFilters({ start: (event.target as HTMLInputElement).value })}
          />
          <span class="muted">→</span>
          <input
            type="date"
            value={filters.end ?? ''}
            onChange={(event) => setFilters({ end: (event.target as HTMLInputElement).value })}
          />
        </span>
      )}
    </>
  );
}

export function ActiveChips() {
  const filters = useFilters();
  const entries: { kind: FacetKind; value: string }[] = [
    ...filters.agents.map((value) => ({ kind: 'agents' as FacetKind, value })),
    ...filters.gateways.map((value) => ({ kind: 'gateways' as FacetKind, value })),
    ...filters.models.map((value) => ({ kind: 'models' as FacetKind, value })),
    ...filters.paths.map((value) => ({ kind: 'paths' as FacetKind, value })),
  ];

  const remove = (kind: FacetKind, value: string) =>
    setFilters({ [kind]: getFilters()[kind].filter((item) => item !== value) });

  const range = filters.preset === 'custom' ? `${filters.start ?? '?'} → ${filters.end ?? '?'}` : filters.preset;

  return (
    <div class="chips">
      {entries.length === 0 && <Pill>no facet filters</Pill>}
      {entries.map((entry) => (
        <span key={`${entry.kind}:${entry.value}`} class="chip" title={`${KIND_LABEL[entry.kind]}: ${entry.value}`}>
          {truncate(entry.value, 24)}
          <button type="button" aria-label={`remove ${entry.value}`} onClick={() => remove(entry.kind, entry.value)}>
            ×
          </button>
        </span>
      ))}
      <Pill tone="accent" title="date range">
        {range}
      </Pill>
      {entries.length > 0 && (
        <button
          type="button"
          class="btn"
          onClick={() => setFilters({ agents: [], gateways: [], models: [], paths: [] })}
        >
          reset facets
        </button>
      )}
    </div>
  );
}

export function FilterBar() {
  return (
    <div class="filterbar">
      <RangePicker />
      <MultiSelect kind="agents" />
      <MultiSelect kind="gateways" />
      <MultiSelect kind="models" />
      <MultiSelect kind="paths" />
      <ActiveChips />
    </div>
  );
}
