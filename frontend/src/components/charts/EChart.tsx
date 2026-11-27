import { useEffect, useRef, useState } from 'preact/hooks';
import { createChart, type ChartHandle, type ChartOption } from '../../lib/charts';
import { useTheme } from '../../hooks';
import { Empty } from '../ui';

/**
 * Owns one ECharts instance.
 *
 * `createChart` registers a ResizeObserver and re-reads the palette when the
 * theme changes; the caller supplies a finished option, so colours are already
 * resolved by the time they reach ECharts.
 */
export function EChart(props: {
  option: ChartOption | null;
  height?: number;
  loading?: boolean;
  emptyMessage?: string;
}) {
  const host = useRef<HTMLDivElement | null>(null);
  const handle = useRef<ChartHandle | null>(null);
  const optionRef = useRef<ChartOption>(props.option ?? {});
  const [broken, setBroken] = useState<string | null>(null);
  const { theme } = useTheme();

  // Keep the newest option where the theme-change callback can find it.
  if (props.option) optionRef.current = props.option;

  useEffect(() => {
    if (!host.current) return;
    try {
      handle.current = createChart(host.current, () => optionRef.current);
    } catch (error) {
      setBroken(error instanceof Error ? error.message : String(error));
    }
    return () => {
      handle.current?.dispose();
      handle.current = null;
    };
  }, []);

  useEffect(() => {
    if (!handle.current || !props.option) return;
    try {
      handle.current.render(props.option);
    } catch (error) {
      setBroken(error instanceof Error ? error.message : String(error));
    }
  }, [props.option, theme]);

  const height = `${props.height ?? 220}px`;

  if (broken) {
    return (
      <div class="empty" style={`height:${height};line-height:${height}`}>
        chart failed: {broken.slice(0, 80)}
      </div>
    );
  }

  return (
    <div style={`position:relative;height:${height}`}>
      <div ref={host} style="position:absolute;inset:0" />
      {props.option && props.loading && (
        <div style="position:absolute;inset:0;display:flex;align-items:center;justify-content:center;pointer-events:none">
          <span class="pill">loading…</span>
        </div>
      )}
      {!props.option && !props.loading && (
        <div style="position:absolute;inset:0;display:flex;align-items:center;justify-content:center">
          <Empty>{props.emptyMessage ?? 'no data'}</Empty>
        </div>
      )}
    </div>
  );
}
