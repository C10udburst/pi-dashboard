/**
 * Global filter state, mirrored into the URL so a filter choice survives tab
 * switches, reloads and shared links (and into localStorage so a bare
 * /tools visit keeps yesterday's scope).
 */

import type { FilterParams, FiltersPayload } from './api';

export type Preset = '7d' | '30d' | '90d' | 'ytd' | 'all' | 'custom';

export interface FilterState {
  preset: Preset;
  start: string | null;
  end: string | null;
  agents: string[];
  gateways: string[];
  models: string[];
  paths: string[];
}

const LS_KEY = 'pi-stats:filters';
const PRESETS: Preset[] = ['7d', '30d', '90d', 'ytd', 'all', 'custom'];
const CHANGE = 'filters:change';

let state: FilterState = { preset: '30d', start: null, end: null, agents: [], gateways: [], models: [], paths: [] };
let bounds: { min: string | null; max: string | null } = { min: null, max: null };
const subscribers = new Set<(s: FilterState) => void>();
let lastEmitted = '';

function lsRead(): Partial<FilterState> | null {
  try {
    const raw = localStorage.getItem(LS_KEY);
    return raw ? (JSON.parse(raw) as Partial<FilterState>) : null;
  } catch {
    return null;
  }
}

function lsWrite(s: FilterState): void {
  try {
    localStorage.setItem(LS_KEY, JSON.stringify(s));
  } catch {
    /* ignore */
  }
}

function listParam(params: URLSearchParams, ...names: string[]): string[] {
  for (const name of names) {
    const raw = params.get(name);
    if (raw === null) continue;
    const values = raw
      .split(',')
      .map((v) => decodeURIComponent(v.trim()))
      .filter(Boolean);
    if (values.length) return values;
  }
  return [];
}

function isoDaysAgo(days: number): string {
  const d = new Date();
  d.setUTCDate(d.getUTCDate() - days);
  return d.toISOString().slice(0, 10);
}

export function presetRange(preset: Preset): { start: string | null; end: string | null } {
  const max = bounds.max ?? new Date().toISOString().slice(0, 10);
  switch (preset) {
    case '7d':
      return { start: isoDaysAgo(6), end: max };
    case '30d':
      return { start: isoDaysAgo(29), end: max };
    case '90d':
      return { start: isoDaysAgo(89), end: max };
    case 'ytd':
      return { start: `${new Date().getUTCFullYear()}-01-01`, end: max };
    case 'all':
      return { start: bounds.min ?? '1970-01-01', end: max };
    default:
      return { start: state.start, end: state.end ?? max };
  }
}

function normalize(next: FilterState): FilterState {
  const out: FilterState = { ...next };
  if (out.preset !== 'custom') {
    const range = presetRange(out.preset);
    out.start = range.start;
    out.end = range.end;
  }
  if (out.start && out.end && out.start > out.end) {
    [out.start, out.end] = [out.end, out.start];
  }
  for (const key of ['agents', 'gateways', 'models', 'paths'] as const) {
    out[key] = Array.from(new Set(out[key]));
  }
  return out;
}

function readUrl(): Partial<FilterState> {
  const params = new URLSearchParams(window.location.search);
  const rawPreset = (params.get('range') ?? params.get('preset') ?? '') as Preset;
  const preset = PRESETS.includes(rawPreset) ? rawPreset : null;
  const patch: Partial<FilterState> = {};
  if (preset) patch.preset = preset;
  if (params.has('start') || params.has('from')) {
    patch.start = params.get('start') ?? params.get('from');
    patch.preset = 'custom';
  }
  if (params.has('end') || params.has('to')) {
    patch.end = params.get('end') ?? params.get('to');
    patch.preset = 'custom';
  }
  const agents = listParam(params, 'agent', 'agents');
  const gateways = listParam(params, 'gateway', 'gateways');
  const models = listParam(params, 'model', 'models');
  const paths = listParam(params, 'path', 'paths');
  if (agents.length) patch.agents = agents;
  if (gateways.length) patch.gateways = gateways;
  if (models.length) patch.models = models;
  if (paths.length) patch.paths = paths;
  return patch;
}

function writeUrl(s: FilterState): void {
  const params = new URLSearchParams();
  params.set('range', s.preset);
  if (s.preset === 'custom') {
    if (s.start) params.set('start', s.start);
    if (s.end) params.set('end', s.end);
  }
  if (s.agents.length) params.set('agent', s.agents.join(','));
  if (s.gateways.length) params.set('gateway', s.gateways.join(','));
  if (s.models.length) params.set('model', s.models.join(','));
  if (s.paths.length) params.set('path', s.paths.join(','));
  const query = params.toString();
  const next = `${window.location.pathname}${query ? `?${query}` : ''}`;
  window.history.replaceState({}, '', next);
}

function emit(force = false): void {
  const fingerprint = JSON.stringify(state);
  if (!force && fingerprint === lastEmitted) return;
  lastEmitted = fingerprint;
  lsWrite(state);
  document.dispatchEvent(new CustomEvent(CHANGE, { detail: state }));
  for (const fn of subscribers) {
    try {
      fn(state);
    } catch {
      /* one broken subscriber must not stop the others */
    }
  }
}

export function getFilters(): FilterState {
  return state;
}

export function setFilters(patch: Partial<FilterState>, options: { silentUrl?: boolean } = {}): void {
  state = normalize({ ...state, ...patch });
  if (!options.silentUrl) writeUrl(state);
  emit();
}

export function subscribe(fn: (s: FilterState) => void): () => void {
  subscribers.add(fn);
  fn(state);
  return () => subscribers.delete(fn);
}

export function onChange(fn: (s: FilterState) => void): () => void {
  const handler = (event: Event) => fn((event as CustomEvent<FilterState>).detail);
  document.addEventListener(CHANGE, handler);
  return () => document.removeEventListener(CHANGE, handler);
}

export function toApiFilters(s: FilterState = state): FilterParams {
  return {
    start: s.preset === 'all' ? null : s.start,
    end: s.end,
    agents: s.agents,
    gateways: s.gateways,
    models: s.models,
    paths: s.paths,
  };
}

/** Called once the facet catalogue arrives, so presets clamp to real data. */
export function setBounds(payload: FiltersPayload): void {
  bounds = { min: payload.min_date, max: payload.max_date };
  state = normalize(state);
  writeUrl(state);
  emit(true);
}

export function activeCount(s: FilterState = state): number {
  return s.agents.length + s.gateways.length + s.models.length + s.paths.length;
}

export function initFilters(): void {
  const stored = lsRead() ?? {};
  const fromUrl = readUrl();
  const merged: FilterState = {
    preset: (fromUrl.preset ?? stored.preset ?? '30d') as Preset,
    start: fromUrl.start ?? stored.start ?? null,
    end: fromUrl.end ?? stored.end ?? null,
    agents: fromUrl.agents ?? stored.agents ?? [],
    gateways: fromUrl.gateways ?? stored.gateways ?? [],
    models: fromUrl.models ?? stored.models ?? [],
    paths: fromUrl.paths ?? stored.paths ?? [],
  };
  state = normalize(merged);
  writeUrl(state);
  emit(true);
  window.addEventListener('popstate', () => {
    state = normalize({ ...state, ...readUrl() });
    emit();
  });
}

export const PRESET_LIST = PRESETS;

/** Keep the active filters when moving between pages (each page is its own document). */
export function preserveQuery(path: string): string {
  if (typeof window === 'undefined') return path;
  const params = new URLSearchParams(window.location.search);
  params.delete('page');
  const query = params.toString();
  return query ? `${path}?${query}` : path;
}
