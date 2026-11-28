import type { ComponentChildren } from 'preact';
import { usePainted } from '../../hooks';

/** Small presentation primitives shared by every page. */

export interface CardProps {
  title?: string;
  subtitle?: ComponentChildren;
  tools?: ComponentChildren;
  children: ComponentChildren;
  className?: string;
  bodyClass?: string;
}

export function Card(props: CardProps) {
  const { title, subtitle, tools, children, className = '', bodyClass = '' } = props;
  return (
    <section class={`card ${className}`.trim()}>
      {(title || tools !== undefined) && (
        <header class="card-head">
          {title && <span class="card-title">{title}</span>}
          {subtitle && <span class="card-sub">{subtitle}</span>}
          {tools !== undefined && <span class="card-tools">{tools}</span>}
        </header>
      )}
      <div class={`card-body ${bodyClass}`.trim()}>{children}</div>
    </section>
  );
}

export type Tone = 'default' | 'accent' | 'ok' | 'warn' | 'danger';

const TONE_CLASS: Record<Tone, string> = {
  default: 'pill',
  accent: 'pill pill-accent',
  ok: 'pill pill-ok',
  warn: 'pill pill-warn',
  danger: 'pill pill-danger',
};

export function Pill(props: { tone?: Tone; title?: string; children: ComponentChildren }) {
  return (
    <span class={TONE_CLASS[props.tone ?? 'default']} title={props.title}>
      {props.children}
    </span>
  );
}

export interface SegmentOption<T extends string> {
  value: T;
  label: string;
  title?: string;
}

export function Segmented<T extends string>(props: {
  options: SegmentOption<T>[];
  value: T;
  onChange: (value: T) => void;
  ariaLabel?: string;
}) {
  // `value` often comes from localStorage or the URL, which the server never
  // saw: highlight it once the page is live, or the markup keeps its default.
  const painted = usePainted();
  return (
    <span class="seg" role="group" aria-label={props.ariaLabel}>
      {props.options.map((option) => (
        <button
          type="button"
          title={option.title}
          aria-pressed={painted && props.value === option.value}
          onClick={() => props.onChange(option.value)}
        >
          {option.label}
        </button>
      ))}
    </span>
  );
}

export function Empty(props: { children: ComponentChildren; colSpan?: number }) {
  if (props.colSpan) {
    return (
      <tr>
        <td colspan={props.colSpan}>
          <div class="empty">{props.children}</div>
        </td>
      </tr>
    );
  }
  return <div class="empty">{props.children}</div>;
}

export function Skeleton(props: { rows?: number }) {
  const rows = props.rows ?? 1;
  return (
    <div>
      {Array.from({ length: rows }, (_unused, index) => (
        <div key={index} class="skel" style="height:14px;margin:4px 0" />
      ))}
    </div>
  );
}

export function ErrorNote(props: { message: string }) {
  return (
    <div class="pill pill-danger" title={props.message}>
      {props.message.slice(0, 90)}
    </div>
  );
}
