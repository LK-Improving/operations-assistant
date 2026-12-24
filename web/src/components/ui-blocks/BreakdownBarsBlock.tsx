import React, { useState } from 'react';
import { AlertTriangle, ChevronUp } from 'lucide-react';
import type { BreakdownBarsBlock as BreakdownBarsBlockData } from '@/types/uiBlocks';

interface Props {
  block: BreakdownBarsBlockData;
}

function overallBadgeClass(polarity?: 'positive' | 'negative' | 'neutral'): string {
  if (polarity === 'positive') {
    return 'bg-success-container text-on-success-container';
  }
  if (polarity === 'negative') {
    return 'bg-error-container text-error';
  }
  return 'bg-surface-subtle text-on-surface-muted';
}

function valueTextClass(polarity?: 'positive' | 'negative' | 'neutral'): string {
  if (polarity === 'positive') return 'text-success';
  if (polarity === 'negative') return 'text-error';
  return 'text-on-surface';
}

function barFillClass(polarity?: 'positive' | 'negative' | 'neutral'): string {
  if (polarity === 'negative') return 'bg-[#C2410C]';
  return 'bg-primary';
}

export const BreakdownBarsBlock: React.FC<Props> = ({ block }) => {
  const [expanded, setExpanded] = useState(block.defaultExpanded ?? true);

  const hasSubMetrics = Boolean(
    block.comparisonLabel || block.overallChangeLabel || block.sourceLabel,
  );

  return (
    <article
      data-ui-block="breakdown_bars"
      className="bg-surface border border-border-subtle rounded-md px-lg py-md"
    >
      {/* 细节修复 #3：主标题与副指标分层排版，提升可读性 */}
      <header className="flex flex-col gap-xs">
        <div className="flex items-center justify-between gap-sm">
          <h2 className="font-headline text-headline-sm text-on-surface m-0">
            {block.title || '转化率贡献拆解'}
          </h2>
          <button
            type="button"
            aria-expanded={expanded}
            onClick={() => setExpanded((prev) => !prev)}
            className="inline-flex items-center gap-xs text-on-surface-muted hover:text-on-surface transition-colors duration-state-change whitespace-nowrap px-xs py-[2px] rounded hover:bg-surface-subtle"
          >
            <span className="font-label text-label-sm">{expanded ? '收起' : '展开'}</span>
            <ChevronUp
              className={`w-[15px] h-[15px] transition-transform duration-state-change ${
                expanded ? 'rotate-0' : 'rotate-180'
              }`}
              aria-hidden="true"
            />
          </button>
        </div>

        {hasSubMetrics ? (
          <div className="flex flex-wrap items-center justify-between gap-sm pt-xs border-t border-border-subtle/70">
            <div className="flex flex-wrap items-center gap-sm">
              {block.comparisonLabel ? (
                <span className="inline-flex items-center px-sm py-[2px] rounded-sm bg-surface-subtle text-on-surface-muted font-label text-label-sm">
                  {block.comparisonLabel}
                </span>
              ) : null}
              {block.overallChangeLabel ? (
                <span
                  className={`inline-flex items-center px-sm py-[2px] rounded-sm font-mono text-mono-sm tabular-nums ${overallBadgeClass(
                    block.overallPolarity,
                  )}`}
                >
                  {block.overallChangeLabel}
                </span>
              ) : null}
            </div>
            {block.sourceLabel ? (
              <span className="font-label text-label-sm text-on-surface-muted whitespace-nowrap">
                来源：{block.sourceLabel}
              </span>
            ) : null}
          </div>
        ) : null}
      </header>

      {expanded ? (
        block.status === 'insufficient' ? (
          <div className="mt-md rounded bg-warning-container/40 border border-warning-border px-md py-sm flex items-start gap-sm text-body-sm text-on-warning-container">
            <AlertTriangle className="w-4 h-4 text-warning shrink-0 mt-[2px]" aria-hidden="true" />
            <span>{block.message || '证据不足，不能展示未经验证的转化率分解。'}</span>
          </div>
        ) : (
          <div className="mt-md flex flex-col gap-md">
            {block.items.map((item) => {
              const clamped = Math.max(0, Math.min(100, item.ratio));
              return (
                <div key={item.key} className="flex flex-col gap-xs">
                  <div className="flex items-baseline justify-between gap-md">
                    <span className="font-headline text-headline-sm text-on-surface">
                      {item.label}
                    </span>
                    <span
                      className={`font-mono text-mono-md tabular-nums shrink-0 ${valueTextClass(
                        item.polarity,
                      )}`}
                    >
                      {item.valueLabel}
                    </span>
                  </div>
                  <div
                    className="w-full rounded-full bg-surface-subtle overflow-hidden"
                    style={{ height: '6px' }}
                  >
                    <div
                      className={`h-full rounded-full transition-all duration-surface-enter ${barFillClass(
                        item.polarity,
                      )}`}
                      style={{ width: `${clamped}%` }}
                    />
                  </div>
                  {item.subtext ? (
                    <div className="font-label text-label-sm text-on-surface-muted tabular-nums">
                      {item.subtext}
                    </div>
                  ) : null}
                </div>
              );
            })}

            {block.footnote ? (
              <p className="m-0 pt-xs border-t border-border-subtle/60 font-label text-label-sm text-on-surface-muted">
                {block.footnote}
              </p>
            ) : null}
          </div>
        )
      ) : null}
    </article>
  );
};
