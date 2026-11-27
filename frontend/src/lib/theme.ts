/**
 * Theme handling for the 14 schemes declared in `frontend/globals.css`.
 *
 * The active scheme is published as `data-scheme` so CSS can grade surfaces in
 * the right direction (mix toward black when dark, toward text when light), and
 * ECharts re-reads the raw tokens whenever the theme changes.
 */

export interface ThemeEntry {
  id: string;
  label: string;
  dark: boolean;
  /** swatch triple for the settings picker, mirroring globals.css */
  bg: string;
  text: string;
  accent: string;
}

export const THEMES: ThemeEntry[] = [
  { id: 'dark', label: 'dark', dark: true, bg: '#1a1a1a', text: '#e8e8e8', accent: '#a4c2f4' },
  { id: 'light', label: 'light', dark: false, bg: '#ffffff', text: '#1a1a1a', accent: '#245bce' },
  { id: 'slate', label: 'slate', dark: true, bg: '#161b26', text: '#e3e8f2', accent: '#8ccfe0' },
  { id: 'pine', label: 'pine', dark: true, bg: '#19201f', text: '#e6ede8', accent: '#acccb7' },
  { id: 'ember', label: 'ember', dark: true, bg: '#1f1a16', text: '#ede4da', accent: '#e8b27a' },
  { id: 'dusk', label: 'dusk', dark: true, bg: '#1e1a24', text: '#ebe6f0', accent: '#cdb4f0' },
  { id: 'zenburn', label: 'zenburn', dark: true, bg: '#3f3f3f', text: '#dcdccc', accent: '#f0dfaf' },
  { id: 'contrast-dark', label: 'contrast', dark: true, bg: '#000000', text: '#ffffff', accent: '#ffd60a' },
  { id: 'mist', label: 'mist', dark: false, bg: '#f4f8f7', text: '#202e2b', accent: '#1e6559' },
  { id: 'sand', label: 'sand', dark: false, bg: '#faf6ee', text: '#2e2a22', accent: '#7a4f10' },
  { id: 'lilac', label: 'lilac', dark: false, bg: '#f8f6fc', text: '#2b2635', accent: '#6a43a8' },
  { id: 'rose', label: 'rose', dark: false, bg: '#fcf7f8', text: '#34282e', accent: '#914360' },
  { id: 'contrast-light', label: 'contrast+', dark: false, bg: '#ffffff', text: '#000000', accent: '#0034a0' },
];


const STORAGE_KEY = 'pi-stats:theme';
export const DEFAULT_THEME = 'dark';

export interface Palette {
  bg: string;
  panel: string;
  hover: string;
  border: string;
  text: string;
  muted: string;
  dim: string;
  accent: string;
  danger: string;
  dark: boolean;
}

/** Islands are also server-rendered at build time, so every browser read is guarded. */
const browser = typeof document !== 'undefined';

function cssVar(name: string): string {
  if (!browser) return '';
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

export function currentTheme(): string {
  if (!browser) return DEFAULT_THEME;
  return document.documentElement.dataset.theme || DEFAULT_THEME;
}

export function isDark(theme = currentTheme()): boolean {
  return THEMES.find((t) => t.id === theme)?.dark ?? false;
}

export function applyTheme(id: string): void {
  const root = document.documentElement;
  root.dataset.theme = id;
  root.classList.toggle('dark', isDark(id));
  // `color-scheme` is what the theme sheet actually declares; mirror it for CSS.
  const declared = getComputedStyle(root).colorScheme || '';
  root.dataset.scheme = declared.includes('dark') || isDark(id) ? 'dark' : 'light';
  try {
    localStorage.setItem(STORAGE_KEY, id);
  } catch {
    /* private mode: theme just won't persist */
  }
  document.dispatchEvent(new CustomEvent('theme:change', { detail: { theme: id } }));
}

export function initTheme(): void {
  let saved: string | null = null;
  try {
    saved = localStorage.getItem(STORAGE_KEY);
  } catch {
    saved = null;
  }
  const probe = saved && THEMES.some((t) => t.id === saved) ? saved : DEFAULT_THEME;
  // Apply without announcing, then announce on real changes.
  const root = document.documentElement;
  root.dataset.theme = probe;
  root.classList.toggle('dark', isDark(probe));
  const declared = getComputedStyle(root).colorScheme || '';
  root.dataset.scheme = declared.includes('dark') || isDark(probe) ? 'dark' : 'light';
  try {
    localStorage.setItem(STORAGE_KEY, probe);
  } catch {
    /* ignore */
  }
}

export function onThemeChange(cb: () => void): () => void {
  if (!browser) return () => {};
  const handler = () => cb();
  document.addEventListener('theme:change', handler);
  return () => document.removeEventListener('theme:change', handler);
}

export function palette(): Palette {
  const dark = browser ? document.documentElement.dataset.scheme === 'dark' : isDark();
  return {
    bg: cssVar('--l2-work') || cssVar('--bg') || '#1a1a1a',
    panel: cssVar('--l3-card') || cssVar('--bg-panel') || '#242424',
    hover: cssVar('--bg-hover') || '#2e2e2e',
    border: cssVar('--hairline') || cssVar('--border') || '#454545',
    text: cssVar('--text') || '#e8e8e8',
    muted: cssVar('--text-muted') || '#b7b7b7',
    dim: cssVar('--text-dim') || '#a4a4a4',
    accent: cssVar('--accent') || '#a4c2f4',
    danger: cssVar('--danger') || '#d0454b',
    dark,
  };
}

/* ------------------------------------------------------------ colour maths -- */

function parseHex(input: string): [number, number, number] | null {
  const value = input.trim();
  const m = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(value);
  if (!m) return null;
  let hex = m[1];
  if (hex.length === 3) hex = hex.split('').map((c) => c + c).join('');
  const num = parseInt(hex, 16);
  return [(num >> 16) & 255, (num >> 8) & 255, num & 255];
}

function rgbToHsl(r: number, g: number, b: number): [number, number, number] {
  const rn = r / 255;
  const gn = g / 255;
  const bn = b / 255;
  const max = Math.max(rn, gn, bn);
  const min = Math.min(rn, gn, bn);
  const l = (max + min) / 2;
  if (max === min) return [0, 0, l];
  const d = max - min;
  const s = l > 0.5 ? d / (2 - max - min) : d / (max + min);
  let h = 0;
  if (max === rn) h = ((gn - bn) / d + (gn < bn ? 6 : 0)) / 6;
  else if (max === gn) h = ((bn - rn) / d + 2) / 6;
  else h = ((rn - gn) / d + 4) / 6;
  return [h * 360, s, l];
}

/**
 * Comma form, always.  ECharts parses colours itself and does not accept the
 * space-separated CSS Color 4 syntax — it silently falls back to black.
 */
function hsl(h: number, s: number, l: number): string {
  return `hsl(${Math.round(((h % 360) + 360) % 360)}, ${Math.round(s * 100)}%, ${Math.round(l * 100)}%)`;
}

/**
 * Categorical palette anchored on the theme accent so charts match the surface
 * they sit on instead of shipping ECharts' default rainbow.
 */
export function seriesColors(count: number, pal: Palette): string[] {
  const rgb = parseHex(pal.accent) ?? [120, 150, 220];
  const [hue, sat] = rgbToHsl(rgb[0], rgb[1], rgb[2]);
  const baseSat = Math.max(0.32, Math.min(sat, 0.7));
  const out: string[] = [];
  for (let i = 0; i < count; i += 1) {
    const step = i === 0 ? 0 : (i % 2 === 1 ? 1 : -1) * Math.ceil(i / 2) * 31;
    const lift = pal.dark ? 0.5 + (i % 3) * 0.07 : 0.44 - (i % 3) * 0.06;
    out.push(hsl(hue + step, baseSat, lift));
  }
  return out;
}

export function singleSeriesColor(pal: Palette): string {
  return pal.accent;
}

/** Heat ramp: quiet surface -> accent, matching GitHub's calendar idiom. */
export function heatRamp(pal: Palette, steps = 7): string[] {
  const out: string[] = [];
  const rgb = parseHex(pal.accent) ?? [120, 150, 220];
  const [hue, sat] = rgbToHsl(rgb[0], rgb[1], rgb[2]);
  for (let i = 0; i < steps; i += 1) {
    const t = steps === 1 ? 1 : i / (steps - 1);
    const light = pal.dark ? 0.2 + t * 0.5 : 0.95 - t * 0.6;
    const saturation = 0.12 + t * Math.max(sat, 0.35);
    out.push(hsl(hue, saturation, light));
  }
  return out;
}
