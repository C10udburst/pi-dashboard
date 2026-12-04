import { useEffect, useState } from 'preact/hooks';
import { api, type HealthPayload } from '../../lib/api';
import { subscribeFacets } from '../../lib/facets';
import { fmtInt, truncate } from '../../lib/format';
import { refreshFacetsAfterSync, SYNCED_EVENT, usePrefs, useSynced } from '../../hooks';
import { Pill } from '../ui';
import { IconSync } from '../ui/icons';

/** Footer island: a live read of /api/health plus what the last ingest did. */
export function StatusStrip() {
  const synced = useSynced();
  const { prefs } = usePrefs();
  const [health, setHealth] = useState<HealthPayload | null>(null);
  const [error, setError] = useState<string | null>(null);
  const bounds = useCatalogBounds();

  useEffect(() => {
    const load = () =>
      api
        .health()
        .then((value) => {
          setHealth(value);
          setError(null);
        })
        .catch((cause: unknown) => setError(cause instanceof Error ? cause.message : String(cause)));
    load();
    const seconds = prefs.healthPollSeconds;
    if (!seconds) return;
    const timer = window.setInterval(load, seconds * 1000);
    return () => window.clearInterval(timer);
  }, [synced, prefs.healthPollSeconds]);

  const counts = health?.counts;
  const last = health?.last_sync ?? {};

  return (
    <div class="status" aria-live="polite">
      <Pill tone={error ? 'danger' : 'ok'} title={error ?? health?.db_path ?? ''}>
        {error ? 'api error' : 'api ok'}
      </Pill>
      <Pill title="background scan backend">{health?.scheduler ?? 'not running'}</Pill>
      <Stat label="sessions" value={counts?.sessions} />
      <Stat label="events" value={counts?.events} />
      <Stat label="files" value={counts?.files} />
      {bounds && (
        <span class="micro" title="date range held in the database">
          {bounds[0]} → {bounds[1]}
        </span>
      )}
      <span class="micro" title={(health?.roots ?? []).join('\n')}>
        roots {health?.roots.length ?? 0}
      </span>
      <span class="micro">poll {health ? `${health.poll_interval}s` : '—'}</span>
      {last.scanned !== undefined && (
        <span class="micro" title="previous ingest; continued files were read from where the last one stopped">
          last sync {last.scanned} scanned{last.ingested ? ` · ${last.ingested} parsed` : ''}
          {last.resumed ? ` · ${last.resumed} continued` : ''}
          {last.errors ? ` · ${last.errors} errors` : ''}
        </span>
      )}
      <ForceIngest />
      <span class="spacer" />
      <span class="micro">v{health?.version ?? '—'}</span>
      <span class="micro" title={health?.static_dir ?? ''}>
        {health?.static_dir ? 'ui: bundle' : 'ui: none'}
      </span>
    </div>
  );
}

/**
 * Pull the session logs again right now, ignoring the mtime+size shortcut and
 * the stored read positions the background scan uses — the answer to "the file
 * changed and nothing moved", and the fix for a hand-edited log.
 */
function ForceIngest() {
  const [running, setRunning] = useState(false);
  const [note, setNote] = useState<string | null>(null);

  const run = async () => {
    if (running) return;
    setRunning(true);
    setNote(null);
    try {
      const result = await api.sync(true);
      refreshFacetsAfterSync();
      document.dispatchEvent(new CustomEvent(SYNCED_EVENT, { detail: result }));
      const parsed = Number(result.ingested ?? 0);
      const errors = Number(result.errors ?? 0);
      setNote(
        errors > 0
          ? `re-read with ${errors} file error${errors === 1 ? '' : 's'}`
          : `re-read ${result.scanned ?? 0} file${Number(result.scanned) === 1 ? '' : 's'},`
            + ` ${parsed} parsed · ${Math.round(Number(result.duration_ms ?? 0))}ms`,
      );
    } catch (cause) {
      setNote(cause instanceof Error ? cause.message : 'force re-read failed');
    } finally {
      setRunning(false);
      window.setTimeout(() => setNote(null), 12_000);
    }
  };

  return (
    <>
      <button
        type="button"
        class="btn"
        disabled={running}
        aria-busy={running}
        title="re-parse every session file now, even the ones that look unchanged"
        onClick={run}
      >
        <IconSync class={running ? 'spin' : undefined} />
        {running ? 'reading…' : 'force re-read'}
      </button>
      {note && (
        <span class="micro" title={note}>
          {truncate(note, 52)}
        </span>
      )}
    </>
  );
}

function Stat(props: { label: string; value: number | null | undefined }) {
  return (
    <span class="micro">
      <span class="kpi-label">{props.label}</span> {props.value === undefined ? '—' : fmtInt(props.value)}
    </span>
  );
}

/** min/max date of the whole catalogue, independent of the active filters. */
function useCatalogBounds(): [string, string] | null {
  const [bounds, setBounds] = useState<[string, string] | null>(null);
  useEffect(
    () =>
      subscribeFacets((payload) =>
        setBounds(
          payload?.min_date && payload?.max_date ? [payload.min_date, payload.max_date] : null,
        ),
      ),
    [],
  );
  return bounds;
}
