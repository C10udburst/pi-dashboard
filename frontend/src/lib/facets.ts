/**
 * Page-wide facet catalogue.
 *
 * Astro islands are separate mount roots, so this lives in a module singleton
 * (with a shared in-flight promise) rather than in React-style context.
 */

import { api, type FacetItem, type FiltersPayload, type MetricMeta } from './api';
import { setBounds } from './filters';

let cached: FiltersPayload | null = null;
let inflight: Promise<FiltersPayload | null> | null = null;
const listeners = new Set<(payload: FiltersPayload | null) => void>();

export interface FacetOptions {
  items: FacetItem[];
  total: number;
}

const FIELD: Record<string, keyof FiltersPayload> = {
  agents: 'agents',
  gateways: 'gateways',
  models: 'models',
  paths: 'paths',
};

export function labelsFor(kind: string): Record<string, string> {
  if (kind !== 'gateways' || !cached) return {};
  return cached.gateway_labels ?? {};
}

export function getFacets(kind: string): FacetItem[] {
  if (!cached) return [];
  const field = FIELD[kind];
  const items = (field ? (cached[field] as FacetItem[]) : []) ?? [];
  if (kind !== 'gateways') return items;
  const labels = cached.gateway_labels ?? {};
  return items.map((item) => ({ ...item, label: labels[item.value] ?? item.value }));
}

/** What the UI may offer for a metric; undefined until the catalogue arrives. */
export function metricMeta(key: string): MetricMeta | undefined {
  return cached?.metrics.find((m) => m.key === key);
}

export function getFacetPayload(): FiltersPayload | null {
  return cached;
}

export function subscribeFacets(fn: (payload: FiltersPayload | null) => void): () => void {
  listeners.add(fn);
  if (cached) fn(cached);
  return () => listeners.delete(fn);
}

export function loadFacets(): Promise<FiltersPayload | null> {
  if (cached) return Promise.resolve(cached);
  if (!inflight) {
    inflight = api
      .filters()
      .then((payload) => {
        cached = payload;
        setBounds(payload);
        for (const fn of listeners) fn(payload);
        return payload as FiltersPayload | null;
      })
      .catch(() => {
        inflight = null; // a later interaction may retry
        for (const fn of listeners) fn(null);
        return null;
      });
  }
  return inflight;
}

/** Reset for tests / after a sync that changes the available facets. */
export function invalidateFacets(): void {
  cached = null;
  inflight = null;
}
