/** Hooks binding the URL-synced filter store and the sync broadcast into Preact. */

import { useEffect, useState } from 'preact/hooks';
import { api } from '../lib/api';
import { initClient } from '../lib/client';
import {
  getFilters,
  onChange,
  setFilters as commitFilters,
  toApiFilters,
  type FilterState,
} from '../lib/filters';
import { invalidateFacets, loadFacets } from '../lib/facets';
import { currentTheme, isDark, onThemeChange } from '../lib/theme';
import { getPrefs, resetPrefs, setPrefs, subscribePrefs, type Prefs } from '../lib/prefs';

export const SYNCED_EVENT = 'pi-stats:synced';

// Astro hydrates an island as soon as its chunk arrives, which can beat the
// page's bootstrap script: read the URL and localStorage before rendering.
initClient();

/**
 * False for the server render and the hydration pass, true from the next one on.
 *
 * Preact never diffs props while hydrating, so an attribute the server could not
 * know (it has neither the URL nor localStorage) would keep its server-rendered
 * value for good — which is how a picker saved as `90d` kept showing `30d`, and
 * then refused to repaint. Such attributes are painted on the second pass.
 */
export function usePainted(): boolean {
  const [painted, setPainted] = useState(false);
  useEffect(() => setPainted(true), []);
  return painted;
}

/** Live view of the persisted presentation preferences. */
export function usePrefs(): {
  prefs: Prefs;
  set: (patch: Partial<Prefs>) => void;
  reset: () => void;
} {
  const [prefs, setState] = useState<Prefs>(getPrefs);
  useEffect(() => subscribePrefs(setState), []);
  return { prefs, set: setPrefs, reset: resetPrefs };
}

export function setFilters(patch: Partial<FilterState>): void {
  commitFilters(patch);
}

export function useFilters(): FilterState {
  const [state, setState] = useState<FilterState>(getFilters);
  useEffect(() => {
    // The server-rendered markup can only show the default window; publish the
    // stored one before subscribing (attributes need `usePainted`, though).
    setState(getFilters());
    return onChange(setState);
  }, []);
  return state;
}

/** Filter object in the shape the API expects (recomputed on change). */
export function useApiFilters() {
  const state = useFilters();
  return toApiFilters(state);
}

export function useTheme(): { theme: string; dark: boolean } {
  const [theme, setTheme] = useState(currentTheme);
  useEffect(() => onThemeChange(() => setTheme(currentTheme())), []);
  return { theme, dark: isDark(theme) };
}

export function useSynced(): number {
  const [tick, setTick] = useState(0);
  useEffect(() => {
    const handler = () => setTick((n) => n + 1);
    document.addEventListener(SYNCED_EVENT, handler);
    return () => document.removeEventListener(SYNCED_EVENT, handler);
  }, []);
  return tick;
}

export interface AsyncState<T> {
  data: T | null;
  error: string | null;
  loading: boolean;
  reload: () => void;
}

/**
 * Fetch with cancellation.  `key` is a stable string (usually the serialised
 * query) so a filter change aborts the previous request instead of racing it.
 * The fetcher receives a fresh AbortController each run.
 */
export function useApi<T>(
  fetcher: (signal: AbortSignal) => Promise<T>,
  key: string,
): AsyncState<T> {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [nonce, setNonce] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    let active = true;
    setLoading(true);
    let promise: Promise<T>;
    try {
      promise = fetcher(controller.signal);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause));
      setLoading(false);
      return () => controller.abort();
    }
    promise
      .then((value) => {
        if (!active) return;
        setData(value);
        setError(null);
      })
      .catch((cause: unknown) => {
        if (!active || controller.signal.aborted) return;
        setError(cause instanceof Error ? cause.message : String(cause));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
      controller.abort();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, nonce]);

  return { data, error, loading, reload: () => setNonce((n) => n + 1) };
}

/** Refetch the facet catalogue after an ingest changed the available values. */
export function refreshFacetsAfterSync(): void {
  invalidateFacets();
  void loadFacets();
}

export { loadFacets };
export { api };
