import type { ComponentChildren } from 'preact';
import { Empty } from '../ui';
import type { ColumnRenderOptions } from './columns';

/**
 * Sortable, dense data table.
 *
 * Column definitions live in `columns.tsx`; this component only knows how to
 * render a header (with sort affordances) and a body.
 */

export interface Column<T> {
  id: string;
  label: string;
  title?: string;
  /** `false` = not sortable; omit when the sort key equals the id. */
  sortKey?: string | false;
  align?: 'left' | 'right';
  width?: number;
  render: (row: T, options: ColumnRenderOptions) => ComponentChildren;
}

export interface SparklineTableProps<T> {
  columns: Column<T>[];
  rows: T[];
  renderOptions?: ColumnRenderOptions;
  rowKey: (row: T) => string;
  sortBy: string;
  order: 'asc' | 'desc';
  onSort: (sortKey: string) => void;
  emptyMessage?: string;
  caption?: string;
}

export function SparklineTable<T>(props: SparklineTableProps<T>) {
  const { columns, rows, sortBy, order } = props;

  const toggle = (column: Column<T>) => {
    if (column.sortKey === false) return;
    props.onSort(column.sortKey ?? column.id);
  };

  return (
    <div class="tablewrap">
      <table class="tbl">
        {props.caption && <caption style="text-align:left;padding:4px 6px">{props.caption}</caption>}
        <thead>
          <tr>
            {columns.map((column) => {
              const active = sortBy === (column.sortKey ?? column.id);
              const sortable = column.sortKey !== false;
              return (
                <th
                  key={column.id}
                  title={column.title ?? column.label}
                  style={{ width: column.width ? `${column.width}px` : undefined }}
                  aria-sort={active ? (order === 'asc' ? 'ascending' : 'descending') : 'none'}
                >
                  {sortable ? (
                    <button
                      type="button"
                      class={`sortbtn ${active ? 'active' : ''}`.trim()}
                      onClick={() => toggle(column)}
                    >
                      {column.label}
                      <span class="caret" aria-hidden="true">
                        {active ? (order === 'asc' ? '▲' : '▼') : '↕'}
                      </span>
                    </button>
                  ) : (
                    column.label
                  )}
                </th>
              );
            })}
          </tr>
        </thead>
        <tbody>
          {rows.length === 0 ? (
            <Empty colSpan={columns.length}>no rows for the current filters</Empty>
          ) : (
            rows.map((row) => (
              <tr key={props.rowKey(row)}>
                {columns.map((column) => (
                  <td
                    key={column.id}
                    class={column.align === 'right' ? 'num' : undefined}
                  >
                    {column.render(row, props.renderOptions ?? {})}
                  </td>
                ))}
              </tr>
            ))
          )}
        </tbody>
      </table>
    </div>
  );
}
