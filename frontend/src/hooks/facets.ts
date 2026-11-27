/** Facet catalogue + a stable query key for the data hooks. */

import { useEffect, useState } from 'preact/hooks';
import type { FacetItem } from '../lib/api';
import { getFacets, loadFacets, subscribeFacets } from '../lib/facets';
import { useFilters, usePrefs, useSynced } from './index';

export function useFacets(kind: 'agents' | 'gateways' | 'models' | 'paths'): FacetItem[] {
  const [items, setItems] = useState<FacetItem[]>(() => getFacets(kind));
  useEffect(() => {
    void loadFacets();
    return subscribeFacets(() => setItems(getFacets(kind)));
  }, [kind]);
  return items;
}

/**
 * Serialised identity of "what data should be on screen": filters plus the sync
 * counter, so an ingest refreshes every card without a manual reload.
 */
export function useQueryKey(): string {
  const filters = useFilters();
  const synced = useSynced();
  const { prefs } = usePrefs();
  return `${prefs.refreshAfterSync ? synced : 0}|${JSON.stringify(filters)}`;
}
