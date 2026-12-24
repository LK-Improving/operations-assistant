import React, { useMemo, useState } from 'react';
import { ChevronDown, ChevronUp } from 'lucide-react';
import type {
  KpiDelta,
  KpiStripBlock as KpiStripBlockData,
  KpiStripGroup,
} from '@/types/uiBlocks';

interface Props {
  block: KpiStripBlockData;
}

const MULTI_DAY_TABLE_THRESHOLD = 3;
const COMPACT_SCROLL_ROW_THRESHOLD = 8;

function deltaToneClass(tone: KpiDelta['tone']): string {
  if (tone === 'positive') {
    return 'bg-success-container text-success';
  }
  if (tone === 'negative') {
    return 'bg-error-container text-error';
  }
  return 'bg-surface-subtle text-on-surface-muted';
}

function extractGroupDate(group: KpiStripGroup): string {
  if (group.key) return group.key;
  const cleanedTitle = group.title.replace(/^整体指标\s*[·・]\s*/, '').trim();
  if (cleanedTitle && cleanedTitle !== '整体指标') return cleanedTitle;
  return group.subtitle?.split(' · ')[0]?.trim() || '—';
}

function extractGroupSource(group: KpiStripGroup): string {
  const parts = group.subtitle?.split(' · ') ?? [];
  return parts.length > 1 ? parts.slice(1).join(' · ').trim() : '';
}

const SingleOrPairCards: React.FC<{ groups: KpiStripGroup[] }> = ({ groups }) => (
  <div data-ui-block="kpi_strip" className="flex flex-col gap-md">
    {groups.map((group) => (
      <article
        key={group.key}
        className="bg-surface border border-border-subtle rounded-md px-lg py-md"
      >
        <header className="flex items-center justify-between gap-sm mb-sm">
          <h2 className="font-headline text-headline-sm text-on-surface m-0">{group.title}</h2>
          {group.subtitle ? (
            <span className="font-label text-label-sm text-on-surface-muted whitespace-nowrap">
              {group.subtitle}
            </span>
          ) : null}
        </header>

        <div className="grid grid-cols-2 sm:grid-cols-4 gap-md">
          {group.items.map((item) => (
            <div
              key={item.key}
              className="bg-canvas-bg rounded px-md py-md border border-border-subtle flex flex-col min-w-0"
            >
              <div className="font-label text-label-sm text-on-surface-muted truncate">
                {item.label}
              </div>
              <div className="font-mono text-[20px] leading-[26px] font-bold tracking-[-0.3px] text-on-surface tabular-nums mt-xs truncate">
                {item.value}
              </div>
              {item.delta ? (
                <div className="mt-xs">
                  <span
                    className={`inline-flex items-center px-[6px] py-[2px] rounded-sm whitespace-nowrap ${deltaToneClass(
                      item.delta.tone,
                    )}`}
                  >
                    <span className="font-mono text-mono-sm tabular-nums">{item.delta.label}</span>
                  </span>
                </div>
              ) : null}
            </div>
          ))}
        </div>
      </article>
    ))}
  </div>
);

const MultiDayCompactTable: React.FC<{ groups: KpiStripGroup[] }> = ({ groups }) => {
  const [collapsed, setCollapsed] = useState(false);
  const [showAll, setShowAll] = useState(false);

  const meta = useMemo(() => {
    const columns: Array<{ key: string; label: string; hasDelta: boolean }> = [];
    const colIndex = new Map<string, number>();
    const sources = new Set<string>();

    const rows = groups.map((group) => {
      const dateLabel = extractGroupDate(group);
      const source = extractGroupSource(group);
      if (source) sources.add(source);

      const cellsByKey = new Map(group.items.map((item) => [item.key, item]));
      for (const item of group.items) {
        const existingIdx = colIndex.get(item.key);
        if (existingIdx === undefined) {
          colIndex.set(item.key, columns.length);
          columns.push({ key: item.key, label: item.label, hasDelta: Boolean(item.delta) });
        } else if (item.delta) {
          columns[existingIdx].hasDelta = true;
        }
      }

      return { key: group.key, dateLabel, source, cellsByKey };
    });

    const firstDate = rows[0]?.dateLabel;
    const lastDate = rows[rows.length - 1]?.dateLabel;
    const rangeLabel =
      firstDate && lastDate && firstDate !== lastDate ? `${firstDate} ~ ${lastDate}` : firstDate;
    const uniqueSources = Array.from(sources);

    return {
      columns,
      rows,
      rangeLabel,
      commonSource: uniqueSources.length === 1 ? uniqueSources[0] : null,
      showSourceCol: uniqueSources.length > 1,
    };
  }, [groups]);

  const canExpandRows = meta.rows.length > COMPACT_SCROLL_ROW_THRESHOLD;
  const scrollLimited = canExpandRows && !showAll;

  return (
    <article
      data-ui-block="kpi_strip"
      data-layout="compact-table"
      className="bg-surface border border-border-subtle rounded-md overflow-hidden"
    >
      <header className="px-lg py-sm bg-canvas-bg/70 border-b border-border-subtle flex flex-wrap items-center justify-between gap-sm">
        <div className="flex flex-wrap items-center gap-sm min-w-0">
          <h2 className="font-headline text-headline-sm text-on-surface m-0">多日核心指标</h2>
          <span className="px-xs py-[1px] rounded-sm bg-primary-container text-on-primary-container font-mono text-[11px] font-medium tabular-nums">
            {groups.length} 天
          </span>
          {meta.rangeLabel ? (
            <span className="font-mono text-mono-sm text-on-surface-muted tabular-nums">
              {meta.rangeLabel}
            </span>
          ) : null}
        </div>

        <div className="flex items-center gap-sm shrink-0">
          {meta.commonSource ? (
            <span className="font-label text-label-sm text-on-surface-muted whitespace-nowrap">
              {meta.commonSource}
            </span>
          ) : null}
          <button
            type="button"
            aria-expanded={!collapsed}
            onClick={() => setCollapsed((prev) => !prev)}
            className="inline-flex items-center gap-xs px-xs py-[2px] rounded text-on-surface-muted hover:text-on-surface hover:bg-surface-subtle transition-colors duration-state-change whitespace-nowrap"
          >
            <span className="font-label text-label-sm">{collapsed ? '展开' : '收起'}</span>
            {collapsed ? (
              <ChevronDown className="w-[15px] h-[15px]" aria-hidden="true" />
            ) : (
              <ChevronUp className="w-[15px] h-[15px]" aria-hidden="true" />
            )}
          </button>
        </div>
      </header>

      {!collapsed ? (
        <>
          <div className={`overflow-x-auto ${scrollLimited ? 'max-h-[296px] overflow-y-auto' : ''}`}>
            <table className="w-full border-collapse text-left">
              <thead className="sticky top-0 z-[1] bg-surface-subtle border-b border-border-subtle">
                <tr>
                  <th className="px-md py-xs font-label text-label-sm font-semibold text-on-surface-muted whitespace-nowrap">
                    日期
                  </th>
                  {meta.columns.map((col) => (
                    <th
                      key={col.key}
                      className="px-md py-xs font-label text-label-sm font-semibold text-on-surface-muted text-right whitespace-nowrap"
                    >
                      {col.label}
                    </th>
                  ))}
                  {meta.showSourceCol ? (
                    <th className="px-md py-xs font-label text-label-sm font-semibold text-on-surface-muted text-right whitespace-nowrap">
                      来源
                    </th>
                  ) : null}
                </tr>
              </thead>
              <tbody>
                {meta.rows.map((row) => (
                  <tr
                    key={row.key}
                    className="border-b border-border-subtle/60 last:border-b-0 hover:bg-primary-container/20 transition-colors duration-state-change"
                  >
                    <td className="px-md py-xs font-mono text-mono-sm font-medium text-on-surface whitespace-nowrap tabular-nums">
                      {row.dateLabel}
                    </td>
                    {meta.columns.map((col) => {
                      const item = row.cellsByKey.get(col.key);
                      return (
                        <td
                          key={col.key}
                          className="px-md py-xs text-right whitespace-nowrap"
                        >
                          <div className="inline-flex items-center justify-end gap-xs">
                            <span className="font-mono text-mono-sm font-semibold text-on-surface tabular-nums">
                              {item?.value ?? '—'}
                            </span>
                            {col.hasDelta ? (
                              item?.delta ? (
                                <span
                                  className={`inline-flex items-center justify-center min-w-[62px] px-[5px] py-[1px] rounded-sm font-mono text-[11px] leading-[16px] tabular-nums ${deltaToneClass(
                                    item.delta.tone,
                                  )}`}
                                >
                                  {item.delta.label}
                                </span>
                              ) : (
                                <span className="inline-block min-w-[62px]" aria-hidden="true" />
                              )
                            ) : null}
                          </div>
                        </td>
                      );
                    })}
                    {meta.showSourceCol ? (
                      <td className="px-md py-xs text-right font-label text-label-sm text-on-surface-muted whitespace-nowrap">
                        {row.source || '—'}
                      </td>
                    ) : null}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {canExpandRows ? (
            <footer className="px-lg py-xs bg-canvas-bg/50 border-t border-border-subtle flex items-center justify-between gap-sm">
              <span className="font-label text-label-sm text-on-surface-muted tabular-nums">
                {showAll
                  ? `已展开全部 ${meta.rows.length} 天`
                  : `共 ${meta.rows.length} 天，表内滚动查看全部`}
              </span>
              <button
                type="button"
                onClick={() => setShowAll((prev) => !prev)}
                className="font-label text-label-sm text-primary hover:text-primary-hover transition-colors duration-state-change whitespace-nowrap px-xs py-[2px] rounded hover:bg-primary-container/50"
              >
                {showAll ? '恢复紧凑视图' : `展开全部 ${meta.rows.length} 天`}
              </button>
            </footer>
          ) : null}
        </>
      ) : null}
    </article>
  );
};

export const KpiStripBlock: React.FC<Props> = ({ block }) => {
  if (!block.groups || block.groups.length === 0) return null;

  if (block.groups.length >= MULTI_DAY_TABLE_THRESHOLD) {
    return <MultiDayCompactTable groups={block.groups} />;
  }

  return <SingleOrPairCards groups={block.groups} />;
};
