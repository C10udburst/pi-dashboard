/**
 * Client bootstrap shared by every island.
 *
 * Each Astro island imports this module, so initialisation has to be
 * idempotent: the theme is applied before the first paint of a chart, the
 * filter store reads the URL once, and the facet catalogue is fetched a single
 * time for the whole page.
 */

import { initFilters } from './filters';
import { initPrefs, getPrefs } from './prefs';
import { setDisplayUtc } from './format';

let started = false;

export function initClient(): void {
  // the islands are also server-rendered at build time, where there is no URL
  if (started || typeof window === 'undefined') return;
  started = true;
  const prefs = initPrefs();
  setDisplayUtc(prefs.dateDisplay === 'utc');
  initFilters();
}

initClient();
