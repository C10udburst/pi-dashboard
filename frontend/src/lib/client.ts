/**
 * Client bootstrap shared by every island.
 *
 * Each Astro island imports this module, so initialisation has to be
 * idempotent: the theme is applied before the first paint of a chart, the
 * filter store reads the URL once, and the facet catalogue is fetched a single
 * time for the whole page.
 */

import { initFilters } from './filters';
import { initTheme } from './theme';

let started = false;

export function initClient(): void {
  if (started) return;
  started = true;
  initTheme();
  initFilters();
}

initClient();
