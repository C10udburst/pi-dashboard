import { useState } from 'preact/hooks';
import { api } from '../../lib/api';
import { preserveQuery } from '../../lib/filters';
import { THEMES, applyTheme } from '../../lib/theme';
import { refreshFacetsAfterSync, useSynced, useTheme } from '../../hooks';

/**
 * Header island: brand, section links (carrying the active filters), palette
 * picker and the manual ingest button.
 */

const LINKS: { path: string; label: string }[] = [
  { path: '/overview', label: 'Overview' },
  { path: '/context', label: 'Context' },
  { path: '/tools', label: 'Tools' },
  { path: '/models', label: 'Models' },
  { path: '/gateways', label: 'Gateways' },
  { path: '/projects', label: 'Projects' },
  { path: '/agents', label: 'Agents' },
  { path: '/pricing', label: 'Pricing' },
];

function ThemePicker() {
  const { theme } = useTheme();
  return (
    <span class="seg" role="group" aria-label="colour theme">
      {THEMES.map((entry) => (
        <button
          key={entry.id}
          type="button"
          title={`${entry.label} palette (${entry.dark ? 'dark' : 'light'} scheme)`}
          aria-pressed={theme === entry.id}
          onClick={() => applyTheme(entry.id)}
        >
          {entry.label}
        </button>
      ))}
    </span>
  );
}

function SyncButton() {
  const [running, setRunning] = useState(false);
  const [note, setNote] = useState<string | null>(null);

  const run = async () => {
    if (running) return;
    setRunning(true);
    setNote(null);
    try {
      const result = await api.sync();
      refreshFacetsAfterSync();
      document.dispatchEvent(new CustomEvent('pi-stats:synced', { detail: result }));
      const parsed = Number(result.ingested ?? 0);
      const errors = Number(result.errors ?? 0);
      setNote(
        errors > 0
          ? `sync: ${errors} file error${errors === 1 ? '' : 's'}`
          : parsed > 0
            ? `${parsed} file${parsed === 1 ? '' : 's'} re-parsed · ${Math.round(Number(result.duration_ms ?? 0))}ms`
            : `up to date (${result.scanned ?? 0} files)`,
      );
    } catch (error) {
      setNote(error instanceof Error ? error.message : 'sync failed');
    } finally {
      setRunning(false);
      window.setTimeout(() => setNote(null), 8000);
    }
  };

  return (
    <>
      {note && (
        <span class="micro" title={note}>
          {note.slice(0, 48)}
        </span>
      )}
      <button
        type="button"
        class="btn btn-primary"
        aria-busy={running}
        disabled={running}
        title="rescan the session roots now"
        onClick={run}
      >
        {running ? 'syncing…' : 'sync'}
      </button>
    </>
  );
}

export function NavBar(props: { active: string }) {
  const synced = useSynced();
  return (
    <>
      <a class="brand" href={preserveQuery('/')} aria-label="pi stats home">
        pi&nbsp;stats<span class="sub">agent telemetry</span>
      </a>
      {LINKS.map((link) => (
        <a
          key={link.path}
          class="navlink"
          href={preserveQuery(link.path)}
          aria-current={props.active === link.path ? 'page' : undefined}
        >
          {link.label}
        </a>
      ))}
      <span class="nav-right">
        <span class="micro" title="increments after every ingest">
          rev {synced}
        </span>
        <ThemePicker />
        <SyncButton />
      </span>
    </>
  );
}
