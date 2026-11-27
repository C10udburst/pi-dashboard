/**
 * User preferences: persisted in localStorage, read by every island.
 *
 * Anything that changes what the *server* computes (roots, DB path, catalogue
 * refresh) stays a CLI/env flag; this holds presentation defaults only.
 */

import { DEFAULT_THEME, THEMES, applyTheme, isDark } from './theme';

const STORAGE_KEY = 'pi-stats:prefs';

export type Grain = 'day' | 'week' | 'month';
export type ChartKindPref = 'heatmap' | 'line' | 'bar';
export type DateDisplay = 'local' | 'utc';

export interface Prefs {
  theme: string;
  grain: Grain;
  chartKind: ChartKindPref;
  sessionsPerPage: number;
  tableLimit: number;
  shareBars: boolean;
  sparklines: boolean;
  notes: boolean;
  contextHeadroom: boolean;
  dateDisplay: DateDisplay;
  healthPollSeconds: number;
  refreshAfterSync: boolean;
}

export const DEFAULT_PREFS: Prefs = {
  theme: DEFAULT_THEME,
  grain: 'day',
  chartKind: 'heatmap',
  sessionsPerPage: 50,
  tableLimit: 100,
  shareBars: true,
  sparklines: true,
  notes: true,
  contextHeadroom: true,
  dateDisplay: 'local',
  healthPollSeconds: 30,
  refreshAfterSync: true,
};

const GRAINS: readonly string[] = ['day', 'week', 'month'];
const KINDS: readonly string[] = ['heatmap', 'line', 'bar'];
const PAGE_SIZES: readonly number[] = [25, 50, 200];
const TABLE_LIMITS: readonly number[] = [25, 100, 0];
const BOOLEANS = ['shareBars', 'sparklines', 'notes', 'contextHeadroom', 'refreshAfterSync'] as const;

let prefs: Prefs = { ...DEFAULT_PREFS };
const listeners = new Set<(prefs: Prefs) => void>();

function read(): Partial<Prefs> {
  if (typeof localStorage === 'undefined') return {};
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    const parsed = raw ? (JSON.parse(raw) as unknown) : null;
    return parsed && typeof parsed === 'object' ? (parsed as Partial<Prefs>) : {};
  } catch {
    return {};
  }
}

function write(): void {
  if (typeof localStorage === 'undefined') return;
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(prefs));
  } catch {
    /* private mode: settings simply won't survive the reload */
  }
}

/** Validate whatever came out of storage, so a stale or hand-edited value can't wedge the UI. */
function coerce(input: Prefs): Prefs {
  const out: Prefs = { ...DEFAULT_PREFS };
  const themeIds = new Set(THEMES.map((theme) => theme.id));
  out.theme = themeIds.has(input.theme) ? input.theme : DEFAULT_PREFS.theme;
  out.grain = (GRAINS as readonly Prefs['grain'][]).includes(input.grain) ? input.grain : DEFAULT_PREFS.grain;
  out.chartKind = (KINDS as readonly Prefs['chartKind'][]).includes(input.chartKind)
    ? input.chartKind
    : DEFAULT_PREFS.chartKind;
  out.sessionsPerPage = PAGE_SIZES.includes(input.sessionsPerPage)
    ? input.sessionsPerPage
    : DEFAULT_PREFS.sessionsPerPage;
  out.tableLimit = TABLE_LIMITS.includes(input.tableLimit) ? input.tableLimit : DEFAULT_PREFS.tableLimit;
  out.dateDisplay = input.dateDisplay === 'utc' ? 'utc' : 'local';
  out.healthPollSeconds =
    Number.isFinite(input.healthPollSeconds) && input.healthPollSeconds >= 0
      ? Math.min(3600, Math.round(input.healthPollSeconds))
      : DEFAULT_PREFS.healthPollSeconds;
  for (const key of BOOLEANS) out[key] = typeof input[key] === 'boolean' ? input[key] : DEFAULT_PREFS[key];
  return out;
}

export function initPrefs(): Prefs {
  prefs = coerce({ ...DEFAULT_PREFS, ...read() });
  applyTheme(prefs.theme);
  return prefs;
}

export function getPrefs(): Prefs {
  return prefs;
}

export function setPrefs(patch: Partial<Prefs>): Prefs {
  const previousTheme = prefs.theme;
  prefs = coerce({ ...prefs, ...patch });
  write();
  if (prefs.theme !== previousTheme) applyTheme(prefs.theme);
  for (const fn of listeners) fn(prefs);
  return prefs;
}

export function resetPrefs(): Prefs {
  prefs = { ...DEFAULT_PREFS };
  write();
  applyTheme(prefs.theme);
  for (const fn of listeners) fn(prefs);
  return prefs;
}

export function subscribePrefs(fn: (prefs: Prefs) => void): () => void {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

export function isDarkPref(): boolean {
  return isDark(prefs.theme);
}
