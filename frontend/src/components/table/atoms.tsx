import { entityColor, fmtChars, fmtInt, fmtMs, fmtPct, formatValue, hashHue, truncate } from '../../lib/format';
import { isDark, palette } from '../../lib/theme';
import type { TableRow } from '../../lib/api';

/** Table atoms drawn with SVG/JSX — no strings, no innerHTML. */

export interface SparklineProps {
  values: number[];
  width?: number;
  height?: number;
  color?: string;
  title?: string;
}

/** Compact bar sparkline; the tallest bucket sets the scale. */
export function Sparkline(props: SparklineProps) {
  const values = props.values ?? [];
  const width = props.width ?? 104;
  const height = props.height ?? 22;
  if (!values.length) return <svg class="spark" width={width} height={height} aria-hidden="true" />;

  const max = Math.max(...values.map((v) => (Number.isFinite(v) ? v : 0)), 0);
  const step = width / values.length;
  const barWidth = Math.max(1, step - 1);
  const stroke = props.color ?? palette().accent;

  return (
    <svg
      class="spark"
      width={width}
      height={height}
      viewBox={`0 0 ${width} ${height}`}
      role="img"
      aria-label={props.title ?? 'per-bucket trend'}
    >
      {max <= 0 ? (
        <line x1="0" y1={height - 1} x2={width} y2={height - 1} stroke={palette().border} strokeWidth="1" />
      ) : (
        values.map((value, index) => {
          const ratio = Math.max(0, value) / max;
          const barHeight = Math.max(ratio > 0 ? 1.5 : 0, ratio * (height - 2));
          return (
            <rect
              key={index}
              x={index * step}
              y={height - barHeight}
              width={barWidth}
              height={barHeight}
              fill={stroke}
              opacity={0.35 + ratio * 0.65}
            />
          );
        })
      )}
    </svg>
  );
}

/** 3px share bar behind a numeric cell. */
export function ShareBar(props: { ratio: number; color?: string; enabled?: boolean }) {
  if (props.enabled === false) return null;
  const ratio = Math.max(0, Math.min(1, props.ratio || 0));
  return (
    <span class="metricbar" title={`${fmtPct(ratio * 100, 1)} of total`}>
      <span
        style={{
          position: 'absolute',
          inset: '0 auto 0 0',
          width: `${ratio * 100}%`,
          background: props.color ?? palette().accent,
        }}
      />
    </span>
  );
}

/**
 * Row identity.  When `onPick` is given the name becomes a link: the dimension
 * has a matching filter, so clicking it opens the overview scoped to this row.
 */
export function EntityCell(props: {
  value: string;
  label?: string;
  onPick?: (value: string) => void;
  pickTitle?: string;
}) {
  const dark = isDark();
  const text = props.label ?? props.value;
  const dot = <span class="dot" style={{ background: entityColor(props.value, dark) }} aria-hidden="true" />;

  if (!props.onPick) {
    return (
      <span class="entity">
        {dot}
        <span class="ellipsis" title={props.value}>
          {truncate(text, 42)}
        </span>
      </span>
    );
  }

  return (
    <span class="entity">
      {dot}
      <button
        type="button"
        class="entitylink"
        title={props.pickTitle ?? `overview filtered to ${props.value}`}
        onClick={() => props.onPick?.(props.value)}
      >
        <span class="ellipsis" title={props.value}>
          {truncate(text, 42)}
        </span>
      </button>
    </span>
  );
}

export function ErrorPill(props: { errors: number; rate: number }) {
  const tone = props.errors === 0 ? 'pill' : props.rate >= 0.25 ? 'pill pill-danger' : 'pill pill-warn';
  return (
    <span class={tone} title={`${fmtInt(props.errors)} failed calls`}>
      {props.errors === 0 ? '—' : fmtPct(props.rate * 100, props.rate < 0.1 ? 2 : 1)}
    </span>
  );
}

/** Consistent colour for a row's share bar, keyed by the row identity. */
export function rowColor(key: string): string {
  const hue = hashHue(key);
  const dark = isDark();
  return `hsl(${hue} ${dark ? 55 : 45}% ${dark ? 62 : 46}%)`;
}

export function valueCell(row: TableRow, column: string): number {
  const value = (row as unknown as Record<string, unknown>)[column];
  return typeof value === 'number' ? value : 0;
}

export { fmtChars, fmtInt, fmtMs, fmtPct, formatValue };
