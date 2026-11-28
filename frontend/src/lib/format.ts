const NF = new Intl.NumberFormat('en-US');

export function fmtInt(n: number | null | undefined): string {
  if (n === null || n === undefined || Number.isNaN(n)) return '—';
  return NF.format(Math.round(n));
}

/** 1.2k / 3.4M / 1.1B — keeps the KPI strip on one line. */
export function fmtCompact(n: number | null | undefined, dp = 1): string {
  if (n === null || n === undefined || Number.isNaN(n)) return '—';
  const abs = Math.abs(n);
  if (abs < 1000) return NF.format(Math.round(n * 100) / 100).toString();
  const units: [number, string][] = [
    [1e9, 'B'],
    [1e6, 'M'],
    [1e3, 'k'],
  ];
  for (const [size, suffix] of units) {
    if (abs >= size) return `${(n / size).toFixed(dp)}${suffix}`;
  }
  return NF.format(n);
}

export function fmtUsd(v: number | null | undefined): string {
  if (v === null || v === undefined || Number.isNaN(v)) return '—';
  const abs = Math.abs(v);
  if (abs === 0) return '$0.00';
  if (abs >= 10000) return `$${fmtCompact(v, 2)}`;
  if (abs >= 1) return `$${v.toFixed(2)}`;
  if (abs >= 0.01) return `$${v.toFixed(4)}`;
  return `$${v.toFixed(6)}`;
}

export function fmtPct(v: number | null | undefined, dp = 1): string {
  if (v === null || v === undefined || Number.isNaN(v)) return '—';
  return `${v.toFixed(dp)}%`;
}

export function fmtMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || Number.isNaN(ms)) return '—';
  if (ms < 1000) return `${Math.round(ms)}ms`;
  if (ms < 60000) return `${(ms / 1000).toFixed(ms < 10000 ? 2 : 1)}s`;
  if (ms < 3600000) return `${(ms / 60000).toFixed(1)}m`;
  return `${(ms / 3600000).toFixed(1)}h`;
}

/** Payload sizes are character counts in the logs; label them as such. */
export function fmtChars(n: number | null | undefined): string {
  if (n === null || n === undefined || Number.isNaN(n)) return '—';
  if (n < 1000) return `${fmtInt(n)}`;
  return fmtCompact(n, n < 10000 ? 1 : 0);
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

export function fmtDate(bucket: string | null | undefined): string {
  if (!bucket) return '—';
  const parts = bucket.split('-');
  if (parts.length === 3) return `${MONTHS[Number(parts[1]) - 1]} ${Number(parts[2])}`;
  if (parts.length === 2) return `${MONTHS[Number(parts[1]) - 1]} ${parts[0]}`;
  return bucket;
}

/**
 * Label for a bucket as the API spells it: `YYYY-MM-DD`, `YYYY-MM`, `YYYY-Www`
 * or, at the hourly grain, `YYYY-MM-DD HH` (UTC, the grain SQLite buckets in).
 */
export function fmtBucket(bucket: string | null | undefined): string {
  if (!bucket) return '—';
  const hour = /^(\d{4})-(\d{2})-(\d{2}) (\d{2})$/.exec(bucket);
  if (hour) return `${MONTHS[Number(hour[2]) - 1]} ${Number(hour[3])} ${hour[4]}h`;
  if (bucket.includes('-W')) return bucket;
  return fmtDate(bucket);
}

/** Set from preferences: render timestamps in UTC instead of the browser zone. */
let utcDates = false;

export function setDisplayUtc(value: boolean): void {
  utcDates = value;
}

export function displayUtc(): boolean {
  return utcDates;
}

export function fmtDateTime(iso: string | null | undefined): string {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  const hh = `${utcDates ? d.getUTCHours() : d.getHours()}`.padStart(2, '0');
  const mm = `${utcDates ? d.getUTCMinutes() : d.getMinutes()}`.padStart(2, '0');
  const month = utcDates ? d.getUTCMonth() : d.getMonth();
  const day = utcDates ? d.getUTCDate() : d.getDate();
  return `${MONTHS[month]} ${day}, ${hh}:${mm}${utcDates ? 'Z' : ''}`;
}

export function relTime(iso: string | null | undefined): string {
  if (!iso) return '—';
  const then = new Date(iso).getTime();
  if (Number.isNaN(then)) return String(iso);
  const diff = Date.now() - then;
  const mins = Math.round(diff / 60000);
  if (mins < 1) return 'just now';
  if (mins < 60) return `${mins}m ago`;
  const hours = Math.round(mins / 60);
  if (hours < 24) return `${hours}h ago`;
  const days = Math.round(hours / 24);
  if (days < 31) return `${days}d ago`;
  const months = Math.round(days / 30);
  if (months < 18) return `${months}mo ago`;
  return `${Math.round(days / 365)}y ago`;
}

/** Deterministic hue so an entity keeps its colour across pages and reloads. */
export function hashHue(value: string): number {
  let h = 2166136261;
  for (let i = 0; i < value.length; i += 1) {
    h ^= value.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return Math.abs(h) % 360;
}

export function entityColor(key: string, dark: boolean): string {
  const hue = hashHue(key);
  const light = dark ? 66 : 42;
  const sat = dark ? 46 : 58;
  return `hsl(${hue} ${sat}% ${light}%)`;
}

export function todayISO(): string {
  return new Date().toISOString().slice(0, 10);
}

export function shiftDays(iso: string, days: number): string {
  const d = new Date(`${iso}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + days);
  return d.toISOString().slice(0, 10);
}

export function dayDiff(a: string, b: string): number {
  const da = new Date(`${a}T00:00:00Z`).getTime();
  const db = new Date(`${b}T00:00:00Z`).getTime();
  return Math.round((db - da) / 86400000);
}

export function truncate(value: string, max: number): string {
  return value.length > max ? `${value.slice(0, max - 1)}…` : value;
}

export function basename(path: string): string {
  const trimmed = path.replace(/\/+$/, '');
  const idx = trimmed.lastIndexOf('/');
  return idx >= 0 ? trimmed.slice(idx + 1) || trimmed : trimmed;
}

/** One formatter for every unit the API reports. */
export function formatValue(value: number | null | undefined, unit: string): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '—';
  switch (unit) {
    case 'usd':
      return fmtUsd(value);
    case 'ms':
      return fmtMs(value);
    case 'percent':
      return fmtPct(value, 2);
    case 'tokens':
      return fmtCompact(value);
    default:
      return Math.abs(value) >= 10000 ? fmtCompact(value) : fmtInt(value);
  }
}
