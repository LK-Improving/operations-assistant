import React, { useState } from 'react';
import { ChevronDown, ChevronRight, Code2, Table2 } from 'lucide-react';
import type { TablePreviewItem } from '@/types/protocol';
import type { TablePreviewBlock as TablePreviewBlockData } from '@/types/uiBlocks';
import type { UiBlockActionContext } from './registry';

function formatCell(value: unknown): { text: string; isNumber: boolean } {
  if (value === null || value === undefined) {
    return { text: '—', isNumber: false };
  }
  if (typeof value === 'number') {
    return {
      text: Number.isInteger(value)
        ? value.toLocaleString('zh-CN')
        : value.toLocaleString('zh-CN', { maximumFractionDigits: 4 }),
      isNumber: true,
    };
  }
  if (typeof value === 'boolean') {
    return { text: value ? 'true' : 'false', isNumber: false };
  }
  return { text: String(value), isNumber: false };
}

const SingleTableCard: React.FC<{ table: TablePreviewItem }> = ({ table }) => {
  const [expanded, setExpanded] = useState(false);
  const [sqlOpen, setSqlOpen] = useState(false);
  const columns =
    table.columns.length > 0
      ? table.columns
      : table.rows[0]
        ? Object.keys(table.rows[0])
        : [];

  return (
    <div className="bg-surface border border-border-subtle rounded-md shadow-sm overflow-hidden">
      <div
        className={`px-lg py-sm bg-canvas-bg/70 flex flex-wrap items-center justify-between gap-sm ${
          expanded || (sqlOpen && table.sql_executed) ? 'border-b border-border-subtle' : ''
        }`}
      >
        <div className="flex items-center gap-sm min-w-0 flex-wrap">
          <Table2 className="w-4 h-4 text-primary shrink-0" aria-hidden="true" />
          <span className="font-headline text-headline-sm text-on-surface truncate">
            {table.filename}
          </span>
          {table.sheet_name ? (
            <span className="px-xs py-[1px] rounded bg-primary-container text-on-primary-container font-label text-label-sm">
              Sheet: {table.sheet_name}
            </span>
          ) : null}
          <span className="px-xs py-[1px] rounded bg-surface-subtle text-on-surface-muted font-mono text-[11px]">
            {table.engine}
          </span>
        </div>

        <div className="flex items-center gap-sm text-[12px] font-mono text-on-surface-muted">
          <span>
            返回 {table.row_count} / 总计 {table.total_table_rows.toLocaleString('zh-CN')} 行
          </span>
          {table.truncated ? (
            <span className="px-xs py-[1px] rounded bg-warning-container text-on-warning-container font-label text-[11px]">
              已截断
            </span>
          ) : null}
          {table.duration_ms > 0 ? <span>{Math.round(table.duration_ms)}ms</span> : null}
          <button
            type="button"
            aria-expanded={expanded}
            onClick={() => setExpanded((prev) => !prev)}
            className="inline-flex items-center gap-1 px-xs py-[2px] rounded border border-border-subtle bg-surface text-on-surface-muted hover:text-on-surface hover:bg-surface-subtle font-label text-[11px]"
          >
            <span>{expanded ? '收起表格' : '展开表格'}</span>
            {expanded ? (
              <ChevronDown className="w-3 h-3" aria-hidden="true" />
            ) : (
              <ChevronRight className="w-3 h-3" aria-hidden="true" />
            )}
          </button>
          {table.sql_executed ? (
            <button
              type="button"
              onClick={() => setSqlOpen((prev) => !prev)}
              className="inline-flex items-center gap-1 px-xs py-[2px] rounded border border-border-subtle bg-surface text-on-surface-muted hover:text-on-surface hover:bg-surface-subtle font-label text-[11px]"
            >
              <Code2 className="w-3 h-3" aria-hidden="true" />
              <span>SQL</span>
              {sqlOpen ? (
                <ChevronDown className="w-3 h-3" aria-hidden="true" />
              ) : (
                <ChevronRight className="w-3 h-3" aria-hidden="true" />
              )}
            </button>
          ) : null}
        </div>
      </div>

      {sqlOpen && table.sql_executed ? (
        <pre
          className={`m-0 px-lg py-sm bg-surface-subtle overflow-x-auto font-mono text-mono-sm text-on-surface whitespace-pre-wrap break-all ${
            expanded ? 'border-b border-border-subtle' : ''
          }`}
        >
          <code>{table.sql_executed}</code>
        </pre>
      ) : null}

      {expanded ? (
        columns.length === 0 || table.rows.length === 0 ? (
          <div className="px-lg py-md font-body text-body-sm text-on-surface-muted">
            查询执行成功，未返回匹配行。
          </div>
        ) : (
          <div className="overflow-x-auto max-h-[340px]">
            <table className="w-full border-collapse text-left">
              <thead className="sticky top-0 bg-surface-subtle/95 border-b border-border-subtle">
                <tr>
                  {columns.map((col) => (
                    <th
                      key={col}
                      className="px-md py-xs font-label text-label-sm text-on-surface-muted whitespace-nowrap"
                    >
                      {col}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {table.rows.map((row, idx) => (
                  <tr
                    key={idx}
                    className="border-b border-border-subtle/60 last:border-b-0 hover:bg-primary-container/25"
                  >
                    {columns.map((col) => {
                      const cell = formatCell(row[col]);
                      return (
                        <td
                          key={col}
                          className={`px-md py-xs font-mono text-mono-sm text-on-surface whitespace-nowrap ${
                            cell.isNumber ? 'text-right tabular-nums' : ''
                          }`}
                        >
                          {cell.text}
                        </td>
                      );
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )
      ) : null}
    </div>
  );
};

export const TablePreviewBlock: React.FC<{
  block: TablePreviewBlockData;
  context?: UiBlockActionContext;
}> = ({ block }) => {
  if (!block.tables || block.tables.length === 0) return null;
  return (
    <div data-block-type="table_preview" className="flex flex-col gap-md w-full">
      {block.tables.map((table, idx) => (
        <SingleTableCard key={`${table.attachment_id}-${table.sheet_name ?? 'default'}-${idx}`} table={table} />
      ))}
    </div>
  );
};
