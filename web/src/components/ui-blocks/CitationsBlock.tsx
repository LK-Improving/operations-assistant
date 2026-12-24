import React, { useEffect, useRef, useState } from 'react';
import { FileText, X } from 'lucide-react';
import type { CitationsBlock as CitationsBlockData } from '@/types/uiBlocks';

interface Props {
  block: CitationsBlockData;
}

export const CitationsBlock: React.FC<Props> = ({ block }) => {
  const [openId, setOpenId] = useState<string | null>(null);
  const containerRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!openId) return;
    function handleOutside(event: MouseEvent) {
      if (containerRef.current && !containerRef.current.contains(event.target as Node)) {
        setOpenId(null);
      }
    }
    function handleEsc(event: KeyboardEvent) {
      if (event.key === 'Escape') setOpenId(null);
    }
    document.addEventListener('mousedown', handleOutside);
    document.addEventListener('keydown', handleEsc);
    return () => {
      document.removeEventListener('mousedown', handleOutside);
      document.removeEventListener('keydown', handleEsc);
    };
  }, [openId]);

  if (!block.items || block.items.length === 0) return null;

  const activeItem = openId ? block.items.find((item) => item.id === openId) : undefined;

  return (
    <div
      ref={containerRef}
      data-ui-block="citations"
      className="flex flex-col gap-sm"
    >
      <div className="flex flex-wrap items-center gap-sm">
        {block.items.map((item) => {
          const isOpen = openId === item.id;
          return (
            <button
              key={item.id}
              type="button"
              aria-expanded={isOpen}
              onClick={() => setOpenId((prev) => (prev === item.id ? null : item.id))}
              className={`inline-flex items-center gap-xs px-md py-xs rounded-full transition-colors duration-state-change whitespace-nowrap border ${
                isOpen
                  ? 'bg-primary-container border-primary/30 text-on-primary-container'
                  : 'bg-surface-subtle border-border-subtle hover:bg-primary-container hover:border-primary/20 text-on-surface'
              }`}
            >
              <span className="font-mono text-mono-sm text-on-success-container">[{item.id}]</span>
              <span className="font-label text-label-sm text-on-surface truncate max-w-[200px]">
                {item.title}
              </span>
            </button>
          );
        })}
      </div>

      {/* 点击胶囊后在下方展开完整切片原文卡片 */}
      {activeItem ? (
        <div
          role="region"
          aria-label={`来源详情 ${activeItem.id}`}
          className="rounded-md bg-canvas-bg border border-border-subtle p-md flex flex-col gap-xs shadow-sm"
        >
          <div className="flex items-start justify-between gap-md">
            <div className="flex items-center gap-xs min-w-0 flex-wrap">
              <FileText className="w-4 h-4 text-primary shrink-0" aria-hidden="true" />
              <span className="font-mono text-mono-sm text-on-success-container shrink-0">
                [{activeItem.id}]
              </span>
              <span className="font-headline text-headline-sm text-on-surface truncate">
                {activeItem.title}
              </span>
              {activeItem.source ? (
                <span className="font-label text-label-sm text-on-surface-muted truncate">
                  · {activeItem.source}
                </span>
              ) : null}
              {typeof activeItem.score === 'number' ? (
                <span className="px-xs py-[1px] rounded-sm bg-surface-subtle font-mono text-mono-sm text-on-surface-muted tabular-nums">
                  融合分 {activeItem.score.toFixed(4)}
                </span>
              ) : null}
            </div>
            <button
              type="button"
              aria-label="收起引用原文"
              onClick={() => setOpenId(null)}
              className="p-[2px] rounded text-on-surface-muted hover:text-on-surface hover:bg-surface-subtle shrink-0"
            >
              <X className="w-4 h-4" aria-hidden="true" />
            </button>
          </div>
          {activeItem.citationId ? (
            <div className="font-mono text-mono-sm text-on-surface-muted">
              引用 ID：{activeItem.citationId}
            </div>
          ) : null}
          <pre className="m-0 mt-xs p-sm rounded bg-surface border border-border-subtle font-body text-body-sm text-on-surface whitespace-pre-wrap break-words leading-relaxed max-h-60 overflow-y-auto">
            {activeItem.content || activeItem.excerpt || activeItem.title}
          </pre>
        </div>
      ) : null}
    </div>
  );
};
