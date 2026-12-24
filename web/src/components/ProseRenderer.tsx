import React from 'react';
import { parseMarkdownTable, type TableColumnAlign } from '@/services/markdownTable';

interface Props {
  text: string;
  streaming?: boolean;
}

const ALIGN_CLASS: Record<TableColumnAlign, string> = {
  left: 'text-left',
  center: 'text-center',
  right: 'text-right',
};

/**
 * 渲染经过 JSON 围栏清洗后的可读分析正文：
 * - 支持段落、标题、表格、无序/有序列表、**加粗**、`行内代码`
 * - 自动将 [S1] / [S2] 渲染为绿色来源微胶囊
 * - 数字与百分比自动启用 tabular-nums
 */
function renderInline(line: string, keyPrefix: string): React.ReactNode[] {
  const tokenRe = /(\*\*[^*]+\*\*|`[^`]+`|\[S\d+\])/g;
  const parts = line.split(tokenRe);
  return parts.map((part, idx) => {
    const key = `${keyPrefix}-${idx}`;
    if (part.startsWith('**') && part.endsWith('**') && part.length > 4) {
      return (
        <strong key={key} className="font-semibold text-on-surface tabular-nums">
          {part.slice(2, -2)}
        </strong>
      );
    }
    if (part.startsWith('`') && part.endsWith('`') && part.length > 2) {
      return (
        <code
          key={key}
          className="px-[5px] py-[1px] rounded-sm bg-surface-subtle text-on-surface font-mono text-mono-sm"
        >
          {part.slice(1, -1)}
        </code>
      );
    }
    if (/^\[S\d+\]$/.test(part)) {
      return (
        <span
          key={key}
          className="inline-flex items-center px-[5px] mx-[2px] rounded-sm bg-success-container text-on-success-container font-mono text-mono-sm align-baseline"
        >
          {part}
        </span>
      );
    }
    return <React.Fragment key={key}>{part}</React.Fragment>;
  });
}

export const ProseRenderer: React.FC<Props> = ({ text, streaming }) => {
  if (!text.trim()) {
    if (!streaming) return null;
    return (
      <div className="px-xs py-xs flex items-center gap-sm text-body-sm text-on-surface-muted">
        <span className="inline-block w-2 h-2 rounded-full bg-primary/60 animate-pulse" />
        <span>正在整理已验证结果…</span>
      </div>
    );
  }

  const lines = text.split('\n');
  const elements: React.ReactNode[] = [];
  let listItems: { key: string; content: string; ordered: boolean }[] = [];
  let inCodeFence = false;
  let codeLang = '';
  let codeLines: string[] = [];

  const flushCode = (flushKey: string) => {
    if (codeLines.length === 0 && !codeLang) return;
    elements.push(
      <div
        key={flushKey}
        className="rounded-md border border-border-subtle bg-surface-subtle overflow-hidden"
      >
        {codeLang ? (
          <div className="px-md py-[4px] border-b border-border-subtle font-mono text-[11px] uppercase text-on-surface-muted bg-canvas-bg/60">
            {codeLang}
          </div>
        ) : null}
        <pre className="m-0 px-md py-sm overflow-x-auto font-mono text-mono-sm text-on-surface leading-relaxed">
          <code>{codeLines.join('\n')}</code>
        </pre>
      </div>,
    );
    codeLang = '';
    codeLines = [];
  };

  const flushList = (flushKey: string) => {
    if (listItems.length === 0) return;
    const isOrdered = listItems[0].ordered;
    const Tag = isOrdered ? 'ol' : 'ul';
    elements.push(
      <Tag
        key={flushKey}
        className={`m-0 pl-xl flex flex-col gap-xs font-body text-body-md text-on-surface leading-relaxed ${
          isOrdered ? 'list-decimal' : 'list-disc'
        }`}
      >
        {listItems.map((item) => (
          <li key={item.key} className="tabular-nums">
            {renderInline(item.content, item.key)}
          </li>
        ))}
      </Tag>,
    );
    listItems = [];
  };

  for (let index = 0; index < lines.length; index += 1) {
    const rawLine = lines[index];
    const trimmed = rawLine.trim();
    if (trimmed.startsWith('```')) {
      flushList(`list-code-${index}`);
      if (!inCodeFence) {
        inCodeFence = true;
        codeLang = trimmed.slice(3).trim();
        codeLines = [];
      } else {
        inCodeFence = false;
        flushCode(`code-${index}`);
      }
      continue;
    }
    if (inCodeFence) {
      codeLines.push(rawLine);
      continue;
    }

    const line = trimmed;
    if (!line) {
      flushList(`list-empty-${index}`);
      continue;
    }

    const parsedTable = parseMarkdownTable(lines, index);
    if (parsedTable) {
      flushList(`list-tbl-${index}`);
      const { table, nextIndex } = parsedTable;
      elements.push(
        <div
          key={`tbl-${index}`}
          className="my-xs rounded-md border border-border-subtle bg-surface overflow-x-auto"
        >
          <table className="w-full border-collapse text-left">
            <thead className="bg-surface-subtle/80 border-b border-border-subtle">
              <tr>
                {table.headers.map((header, colIdx) => (
                  <th
                    key={`th-${index}-${colIdx}`}
                    className={`px-md py-sm font-label text-label-sm font-semibold text-on-surface-muted whitespace-nowrap ${
                      ALIGN_CLASS[table.alignments[colIdx]]
                    }`}
                  >
                    {renderInline(header, `th-${index}-${colIdx}`)}
                  </th>
                ))}
              </tr>
            </thead>
            {table.rows.length > 0 ? (
              <tbody>
                {table.rows.map((row, rowIdx) => (
                  <tr
                    key={`tr-${index}-${rowIdx}`}
                    className="border-b border-border-subtle/60 last:border-b-0 hover:bg-primary-container/20 transition-colors duration-state-change"
                  >
                    {row.map((cell, colIdx) => {
                      const isNumeric = table.numericColumns[colIdx];
                      return (
                        <td
                          key={`td-${index}-${rowIdx}-${colIdx}`}
                          className={`px-md py-sm whitespace-nowrap tabular-nums text-on-surface ${
                            ALIGN_CLASS[table.alignments[colIdx]]
                          } ${isNumeric ? 'font-mono text-mono-sm' : 'font-body text-body-sm'}`}
                        >
                          {renderInline(cell, `td-${index}-${rowIdx}-${colIdx}`)}
                        </td>
                      );
                    })}
                  </tr>
                ))}
              </tbody>
            ) : null}
          </table>
        </div>,
      );
      index = nextIndex - 1;
      continue;
    }

    const headingMatch = /^(#{1,4})\s+(.+)$/.exec(line);
    if (headingMatch) {
      flushList(`list-h-${index}`);
      const level = headingMatch[1].length;
      const headingClass =
        level <= 2
          ? 'font-headline text-headline-md text-on-surface m-0 mt-xs'
          : 'font-headline text-headline-sm text-on-surface m-0 mt-xs';
      elements.push(
        <div key={`h-${index}`} className={headingClass}>
          {renderInline(headingMatch[2], `h-${index}`)}
        </div>,
      );
      continue;
    }

    const bulletMatch = /^[-*•]\s+(.+)$/.exec(line);
    if (bulletMatch) {
      if (listItems.length > 0 && listItems[0].ordered) {
        flushList(`list-sw-${index}`);
      }
      listItems.push({ key: `li-${index}`, content: bulletMatch[1], ordered: false });
      continue;
    }

    const orderedMatch = /^\d+[.)]\s+(.+)$/.exec(line);
    if (orderedMatch) {
      if (listItems.length > 0 && !listItems[0].ordered) {
        flushList(`list-sw-${index}`);
      }
      listItems.push({ key: `oli-${index}`, content: orderedMatch[1], ordered: true });
      continue;
    }

    flushList(`list-p-${index}`);
    elements.push(
      <p
        key={`p-${index}`}
        className="m-0 font-body text-body-md text-on-surface leading-relaxed tabular-nums break-words"
      >
        {renderInline(line, `p-${index}`)}
      </p>,
    );
  }

  flushList('list-end');
  if (inCodeFence || codeLines.length > 0) {
    flushCode('code-end');
  }

  return <div className="flex flex-col gap-sm px-xs">{elements}</div>;
};
