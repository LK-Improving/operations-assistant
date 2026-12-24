export type TableColumnAlign = 'left' | 'center' | 'right';

export interface MarkdownTableData {
  headers: string[];
  alignments: TableColumnAlign[];
  numericColumns: boolean[];
  rows: string[][];
}

const NUMERIC_CELL_RE = /^[+-]?[¥$€]?\d[\d,.]*(?:\s*(?:%|pp|万|亿|元|笔|人))?$/i;
const SEPARATOR_CELL_RE = /^:?-{1,}:?$/;
const EMPTY_PLACEHOLDER_RE = /^(?:—|-|–|N\/A)$/i;

/**
 * 切分 Markdown 表格单行，支持首尾可选管道符与转义 `\|`。
 */
export function splitMarkdownTableRow(rawLine: string): string[] {
  const line = rawLine.trim();
  const cells: string[] = [];
  let current = '';

  for (let i = 0; i < line.length; i += 1) {
    const ch = line[i];
    if (ch === '\\' && line[i + 1] === '|') {
      current += '|';
      i += 1;
      continue;
    }
    if (ch === '|') {
      cells.push(current.trim());
      current = '';
      continue;
    }
    current += ch;
  }
  cells.push(current.trim());

  if (line.startsWith('|')) {
    cells.shift();
  }
  if (line.endsWith('|') && !(line.length >= 2 && line[line.length - 2] === '\\')) {
    cells.pop();
  }
  return cells;
}

function parseSeparatorAlignments(rawLine: string): TableColumnAlign[] | null {
  const trimmed = rawLine.trim();
  if (!trimmed.includes('|')) return null;
  const cells = splitMarkdownTableRow(trimmed);
  if (cells.length === 0) return null;
  if (cells.length === 1 && !trimmed.startsWith('|') && !trimmed.endsWith('|')) return null;

  const alignments: Array<TableColumnAlign | null> = [];
  for (const cell of cells) {
    if (!SEPARATOR_CELL_RE.test(cell)) return null;
    const left = cell.startsWith(':');
    const right = cell.endsWith(':');
    if (left && right) {
      alignments.push('center');
    } else if (right) {
      alignments.push('right');
    } else if (left) {
      alignments.push('left');
    } else {
      alignments.push(null);
    }
  }
  return alignments as TableColumnAlign[];
}

function isNumericColumn(rows: string[][], colIdx: number): boolean {
  let matched = 0;
  for (const row of rows) {
    const cell = (row[colIdx] ?? '').trim();
    if (!cell || EMPTY_PLACEHOLDER_RE.test(cell)) continue;
    if (!NUMERIC_CELL_RE.test(cell)) return false;
    matched += 1;
  }
  return matched > 0;
}

function normalizeRow(cells: string[], columnCount: number): string[] {
  if (cells.length === columnCount) return cells;
  if (cells.length > columnCount) return cells.slice(0, columnCount);
  return [...cells, ...Array.from({ length: columnCount - cells.length }, () => '')];
}

/**
 * 从 lines[startIndex] 尝试解析 GFM Markdown 表格；
 * 成功返回结构化表格数据及下一待处理行索引，否则返回 null。
 */
export function parseMarkdownTable(
  lines: string[],
  startIndex: number,
): { table: MarkdownTableData; nextIndex: number } | null {
  if (startIndex + 1 >= lines.length) return null;

  const headerLine = lines[startIndex].trim();
  const separatorLine = lines[startIndex + 1].trim();
  if (!headerLine.includes('|') || !separatorLine.includes('|')) return null;

  const rawAlignments = parseSeparatorAlignments(separatorLine);
  if (!rawAlignments) return null;

  const headers = splitMarkdownTableRow(headerLine);
  if (headers.length === 0 || headers.length !== rawAlignments.length) return null;
  if (headers.length === 1 && !headerLine.startsWith('|') && !headerLine.endsWith('|')) {
    return null;
  }

  const rows: string[][] = [];
  let cursor = startIndex + 2;
  while (cursor < lines.length) {
    const candidate = lines[cursor].trim();
    if (!candidate || candidate.startsWith('```') || !candidate.includes('|')) break;
    if (/^(#{1,4})\s+/.test(candidate)) break;
    const rawCells = splitMarkdownTableRow(candidate);
    if (rawCells.length === 0) break;
    rows.push(normalizeRow(rawCells, headers.length));
    cursor += 1;
  }

  const numericColumns = headers.map((_, idx) => isNumericColumn(rows, idx));
  const alignments: TableColumnAlign[] = rawAlignments.map((explicit, idx) => {
    if (explicit) return explicit;
    return numericColumns[idx] ? 'right' : 'left';
  });

  return {
    table: { headers, alignments, numericColumns, rows },
    nextIndex: cursor,
  };
}
