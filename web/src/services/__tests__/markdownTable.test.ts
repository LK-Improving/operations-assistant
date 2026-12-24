import { describe, expect, it } from 'vitest';
import { parseMarkdownTable, splitMarkdownTableRow } from '@/services/markdownTable';

describe('markdownTable parser', () => {
  it('parses GFM pipe table with auto right-aligned numeric columns', () => {
    const lines = [
      '| 排名 | 日期 | 访客数 | 支付买家数 | 转化率 | GMV(元) |',
      '|---|---|---|---|---|---|',
      '| 1 | 2026-12-14 | 16,224 | 815 | 5.02% | 152,770 |',
      '| 2 | 2026-12-12 | 15,699 | 788 | 5.02% | 147,674 |',
      '',
      '观察',
    ];

    const parsed = parseMarkdownTable(lines, 0);
    expect(parsed).not.toBeNull();
    expect(parsed?.nextIndex).toBe(4);
    expect(parsed?.table.headers).toEqual(['排名', '日期', '访客数', '支付买家数', '转化率', 'GMV(元)']);
    expect(parsed?.table.alignments).toEqual(['right', 'left', 'right', 'right', 'right', 'right']);
    expect(parsed?.table.numericColumns).toEqual([true, false, true, true, true, true]);
    expect(parsed?.table.rows).toHaveLength(2);
    expect(parsed?.table.rows[0]).toEqual(['1', '2026-12-14', '16,224', '815', '5.02%', '152,770']);
  });

  it('respects explicit alignment markers and handles tables without outer pipes', () => {
    const lines = [
      '渠道 | 占比 | 状态',
      ':--- | :---: | ---:',
      '自然流量 | 53.2% | 正常',
    ];

    const parsed = parseMarkdownTable(lines, 0);
    expect(parsed).not.toBeNull();
    expect(parsed?.table.alignments).toEqual(['left', 'center', 'right']);
    expect(parsed?.table.rows).toEqual([['自然流量', '53.2%', '正常']]);
  });

  it('handles escaped pipes and pads or trims uneven rows', () => {
    expect(splitMarkdownTableRow('| a \\| b | c |')).toEqual(['a | b', 'c']);
    const lines = [
      '| 字段 | 说明 |',
      '| --- | --- |',
      '| UV | 访客 \\| 去重 | 多余列 |',
      '| GMV |',
    ];
    const parsed = parseMarkdownTable(lines, 0);
    expect(parsed?.table.rows).toEqual([
      ['UV', '访客 | 去重'],
      ['GMV', ''],
    ]);
  });

  it('does not treat plain pipe text without a separator row as a table', () => {
    expect(parseMarkdownTable(['指标 A | 指标 B', '普通说明文字'], 0)).toBeNull();
    expect(parseMarkdownTable(['| 单行 |'], 0)).toBeNull();
  });

  it('supports header-only streaming tables before body rows arrive', () => {
    const lines = ['| 日期 | UV |', '| --- | --- |'];
    const parsed = parseMarkdownTable(lines, 0);
    expect(parsed).not.toBeNull();
    expect(parsed?.table.rows).toEqual([]);
    expect(parsed?.nextIndex).toBe(2);
  });
});
