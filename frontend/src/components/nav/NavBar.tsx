import { useState } from 'preact/hooks';
import { api } from '../../lib/api';
import { preserveQuery } from '../../lib/filters';
import { refreshFacetsAfterSync, useSynced } from '../../hooks';
import { SettingsModal } from '../settings/SettingsModal';
import { IconGear, IconSync } from '../ui/icons';

/**
 * Header island: brand, section links (carrying the active filters), and two
 * icon actions — ingest now, and the settings modal that holds the palette and
 * every other presentation default.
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
          {note.slice(0, 44)}
        </span>
      )}
      <button
        type="button"
        class="iconbtn"
        aria-busy={running}
        disabled={running}
        title="rescan the session roots now"
        aria-label="rescan session roots now"
        onClick={run}
      >
        <IconSync class={running ? 'spin' : undefined} />
      </button>
    </>
  );
}

export function NavBar(props: { active: string }) {
  const synced = useSynced();
  // `#settings` deep-links the modal (handy for links and for headless checks)
  const [settingsOpen, setSettingsOpen] = useState(
    () => typeof location !== 'undefined' && location.hash === '#settings',
  );

  const openSettings = () => {
    setSettingsOpen(true);
    history.replaceState(null, '', `${location.pathname}${location.search}#settings`);
  };

  const closeSettings = () => {
    setSettingsOpen(false);
    history.replaceState(null, '', `${location.pathname}${location.search}`);
  };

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
        <span class="micro navrev" title="increments after every ingest">
          rev {synced}
        </span>
        <SyncButton />
        <button
          type="button"
          class="iconbtn"
          title="settings: theme, charts, tables, refresh"
          aria-label="open settings"
          aria-haspopup="dialog"
          aria-expanded={settingsOpen}
          onClick={openSettings}
        >
          <IconGear />
        </button>
      </span>
      <SettingsModal open={settingsOpen} onClose={closeSettings} />
    </>
  );
}
