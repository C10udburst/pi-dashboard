import { useEffect, useRef, useState } from 'preact/hooks';
import type { ComponentChildren } from 'preact';
import { api } from '../../lib/api';
import { THEMES } from '../../lib/theme';
import { usePrefs, useSynced } from '../../hooks';
import { Pill, Segmented } from '../ui';
import { IconClose, IconDatabase } from '../ui/icons';

/**
 * Settings modal: every presentation default in one place.
 *
 * Server-side behaviour (session roots, DB path, catalogue refresh) is not here
 * on purpose — that belongs to the CLI/env of the process, not the browser.
 */

export function SettingsModal(props: { open: boolean; onClose: () => void }) {
  const panel = useRef<HTMLDivElement | null>(null);
  const restore = useRef<Element | null>(null);
  const { prefs, set, reset } = usePrefs();
  const health = useHealth(props.open);

  useEffect(() => {
    if (!props.open) return;
    restore.current = document.activeElement;
    panel.current?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        props.onClose();
      }
    };
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('keydown', onKey);
      if (restore.current instanceof HTMLElement) restore.current.focus();
    };
  }, [props.open]);

  if (!props.open) return null;

  return (
    <div
      class="modal-backdrop"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) props.onClose();
      }}
    >
      <div
        class="modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="settings-title"
        tabIndex={-1}
        ref={panel}
      >
        <header class="modal-head">
          <h2 id="settings-title">Settings</h2>
          <span class="spacer" />
          <button type="button" class="iconbtn" title="close" aria-label="close settings" onClick={props.onClose}>
            <IconClose />
          </button>
        </header>

        <div class="modal-body">
          <Section title="Appearance" note="Palette is applied immediately and remembered per browser.">
            <div class="swatches" role="radiogroup" aria-label="colour theme">
              {THEMES.map((theme) => (
                <button
                  key={theme.id}
                  type="button"
                  role="radio"
                  aria-checked={prefs.theme === theme.id}
                  class={`swatch ${prefs.theme === theme.id ? 'active' : ''}`}
                  title={`${theme.label} (${theme.dark ? 'dark' : 'light'} scheme)`}
                  style={{ background: theme.bg, color: theme.text }}
                  onClick={() => set({ theme: theme.id })}
                >
                  <span class="swatch-bars">
                    {[0.55, 0.9, 0.35].map((height, index) => (
                      <span
                        key={index}
                        style={{
                          height: `${Math.round(height * 100)}%`,
                          background: index === 1 ? theme.accent : theme.text,
                          opacity: index === 1 ? 1 : 0.5,
                        }}
                      />
                    ))}
                  </span>
                  <span class="micro">{theme.label}</span>
                </button>
              ))}
            </div>
          </Section>

          <Section title="Charts">
            <Row label="Default chart" hint="starting view for each metric card">
              <Segmented
                options={[
                  { value: 'heatmap', label: 'heat', title: 'calendar heatmap' },
                  { value: 'line', label: 'line', title: 'line over the range' },
                  { value: 'bar', label: 'bar', title: 'bars over the range' },
                ]}
                value={prefs.chartKind}
                onChange={(value) => set({ chartKind: value })}
                ariaLabel="default chart kind"
              />
            </Row>
            <Row label="Time grain" hint="bucket size for trend charts and sparklines">
              <Segmented
                options={[
                  { value: 'day', label: 'day' },
                  { value: 'week', label: 'week' },
                  { value: 'month', label: 'month' },
                ]}
                value={prefs.grain}
                onChange={(value) => set({ grain: value })}
                ariaLabel="default time grain"
              />
            </Row>
            <Row label="Explanatory notes" hint="the small print under card headers">
              <Toggle checked={prefs.notes} onChange={(value) => set({ notes: value })} />
            </Row>
          </Section>

          <Section title="Tables">
            <Row label="Trend column" hint="per-bucket sparkline in each row">
              <Toggle checked={prefs.sparklines} onChange={(value) => set({ sparklines: value })} />
            </Row>
            <Row label="Share bars" hint="3px bar behind cost and call counts">
              <Toggle checked={prefs.shareBars} onChange={(value) => set({ shareBars: value })} />
            </Row>
            <Row label="Table rows" hint="limit asked of /api/tables/{dimension}">
              <Segmented
                options={[
                  { value: '25', label: '25' },
                  { value: '100', label: '100' },
                  { value: '0', label: 'all' },
                ]}
                value={String(prefs.tableLimit)}
                onChange={(value) => set({ tableLimit: Number(value) })}
                ariaLabel="default table row limit"
              />
            </Row>
            <Row label="Sessions per page" hint="sessions list page size">
              <Segmented
                options={[
                  { value: '25', label: '25' },
                  { value: '50', label: '50' },
                  { value: '200', label: '200' },
                ]}
                value={String(prefs.sessionsPerPage)}
                onChange={(value) => set({ sessionsPerPage: Number(value) })}
                ariaLabel="sessions page size"
              />
            </Row>
          </Section>

          <Section title="Context">
            <Row label="Show headroom" hint="draw the unfilled part of the window as a block">
              <Toggle
                checked={prefs.contextHeadroom}
                onChange={(value) => set({ contextHeadroom: value })}
              />
            </Row>
          </Section>

          <Section title="Refresh">
            <Row label="Re-fetch after sync" hint="reload every card when an ingest finishes">
              <Toggle
                checked={prefs.refreshAfterSync}
                onChange={(value) => set({ refreshAfterSync: value })}
              />
            </Row>
            <Row label="Status poll" hint="seconds between /api/health reads (0 = off)">
              <NumberField
                value={prefs.healthPollSeconds}
                min={0}
                max={3600}
                onChange={(value) => set({ healthPollSeconds: value })}
                label="status poll seconds"
              />
            </Row>
          </Section>

          <Section title="Timestamps">
            <Row label="Zone" hint="how event times are shown">
              <Segmented
                options={[
                  { value: 'local', label: 'local' },
                  { value: 'utc', label: 'utc' },
                ]}
                value={prefs.dateDisplay}
                onChange={(value) => {
                  set({ dateDisplay: value });
                  // dates appear inside already-fetched payloads, so redraw once
                  window.location.reload();
                }}
                ariaLabel="timestamp zone"
              />
            </Row>
          </Section>

          <Section title="Data" icon={<IconDatabase />}>
            <KeyValue label="api version" value={health?.version ?? '—'} />
            <KeyValue label="scheduler" value={health?.scheduler ?? 'not running'} />
            <KeyValue label="database" value={health?.db_path ?? '—'} mono />
            <KeyValue label="bundle" value={health?.static_dir ?? 'none'} mono />
            <div style="display:flex;flex-direction:column;gap:2px">
              <span class="kpi-label">roots</span>
              {(health?.roots ?? []).map((root) => (
                <code class="micro" key={root} style="word-break:break-all">
                  {root}
                </code>
              ))}
              {health && health.roots.length === 0 && <Pill tone="warn">no readable session roots</Pill>}
            </div>
          </Section>
        </div>

        <footer class="modal-foot">
          <button type="button" class="btn" onClick={reset} title="restore every default">
            reset defaults
          </button>
          <span class="spacer" />
          <span class="micro">stored in this browser only</span>
          <button type="button" class="btn btn-primary" onClick={props.onClose}>
            done
          </button>
        </footer>
      </div>
    </div>
  );
}

/** Read once when the modal opens; the footer strip owns the repeating poll. */
function useHealth(enabled: boolean) {
  const [health, setHealth] = useState<Awaited<ReturnType<typeof api.health>> | null>(null);
  const synced = useSynced();
  useEffect(() => {
    if (!enabled) return;
    const controller = new AbortController();
    api
      .health(controller.signal)
      .then(setHealth)
      .catch(() => undefined);
    return () => controller.abort();
  }, [enabled, synced]);
  return health;
}

function Section(props: { title: string; note?: string; icon?: ComponentChildren; children: ComponentChildren }) {
  return (
    <section class="modal-section">
      <h3>
        {props.icon}
        {props.title}
      </h3>
      {props.note && <p class="micro modal-note">{props.note}</p>}
      <div class="modal-rows">{props.children}</div>
    </section>
  );
}

function Row(props: { label: string; hint?: string; children: ComponentChildren }) {
  return (
    <div class="row">
      <div class="row-label">
        <span>{props.label}</span>
        {props.hint && <span class="micro">{props.hint}</span>}
      </div>
      <div class="row-control">{props.children}</div>
    </div>
  );
}

function KeyValue(props: { label: string; value: string; mono?: boolean }) {
  return (
    <div class="row">
      <div class="row-label">
        <span>{props.label}</span>
      </div>
      <div class={`row-control ${props.mono ? 'mono' : ''}`.trim()} title={props.value}>
        <span class="micro ellipsis">{props.value}</span>
      </div>
    </div>
  );
}

function Toggle(props: { checked: boolean; onChange: (value: boolean) => void; label?: string }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={props.checked}
      aria-label={props.label}
      class={`switch ${props.checked ? 'on' : ''}`.trim()}
      onClick={() => props.onChange(!props.checked)}
    >
      <span class="knob" />
    </button>
  );
}

function NumberField(props: {
  value: number;
  onChange: (value: number) => void;
  min: number;
  max: number;
  label: string;
}) {
  return (
    <span class="field">
      <input
        type="number"
        value={props.value}
        min={props.min}
        max={props.max}
        step={5}
        aria-label={props.label}
        onInput={(event) => props.onChange(Number((event.target as HTMLInputElement).value))}
        style="border:0;background:transparent;color:inherit;font:inherit;width:52px"
      />
    </span>
  );
}
