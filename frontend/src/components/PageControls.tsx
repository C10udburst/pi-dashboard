import type { ComponentChildren } from 'preact';
import { Segmented } from './ui';
import type { Bucket } from './charts/MetricCard';

export type { Bucket };

const BUCKETS: { value: Bucket; label: string; title: string }[] = [
  { value: 'hour', label: 'hour', title: 'one bucket per hour (UTC)' },
  { value: 'day', label: 'day', title: 'one bucket per day' },
  { value: 'week', label: 'week', title: 'ISO week buckets' },
  { value: 'month', label: 'month', title: 'monthly rollup' },
];

/** Grain switch plus a slot for page-local controls. */
export function PageControls(props: { bucket: Bucket; onBucket: (bucket: Bucket) => void; children?: ComponentChildren }) {
  return (
    <div class="pagebar">
      <span class="micro">grain</span>
      <Segmented options={BUCKETS} value={props.bucket} onChange={props.onBucket} ariaLabel="time grain" />
      {props.children}
    </div>
  );
}
