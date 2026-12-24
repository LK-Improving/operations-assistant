import React, { useMemo, useState } from 'react';
import { AlertCircle, CheckCircle2, ChevronDown, Clock, Loader2, ShieldAlert } from 'lucide-react';
import { formatDurationMs, formatToolStepDescription } from '@/services/messageParser';
import type { ToolTraceBlock as ToolTraceBlockData } from '@/types/uiBlocks';

interface Props {
  block: ToolTraceBlockData;
}

export const ToolTraceBlock: React.FC<Props> = ({ block }) => {
  const [expanded, setExpanded] = useState(Boolean(block.defaultExpanded));

  const summary = useMemo(() => {
    const steps = block.steps;
    if (steps.length === 0) return '暂无工具执行记录';
    const running = steps.find((s) => s.status === 'running');
    const pendingApproval = steps.find((s) => s.status === 'pending_approval');

    // 合并同名工具的计数，保持单行精炼
    const counts = new Map<string, number>();
    const labels = new Map<string, string>();
    for (const step of steps) {
      counts.set(step.toolName, (counts.get(step.toolName) ?? 0) + 1);
      if (!labels.has(step.toolName)) {
        labels.set(step.toolName, step.label);
      }
    }
    const chain = Array.from(counts.entries())
      .map(([name, count]) => {
        const label = labels.get(name) ?? name;
        return count > 1 ? `${label} ×${count}` : label;
      })
      .join(' · ');

    if (running) {
      return `正在执行：${running.label}…`;
    }
    if (pendingApproval) {
      return `已暂停等待人工审批：${pendingApproval.label}`;
    }

    const sumMs =
      block.totalDurationMs ??
      steps.reduce((acc, step) => acc + (typeof step.durationMs === 'number' ? step.durationMs : 0), 0);
    const durText = sumMs > 0 ? formatDurationMs(sumMs) : null;
    return `已完成 ${steps.length} 步：${chain}${durText ? `（耗时 ${durText}）` : ''}`;
  }, [block.steps, block.totalDurationMs]);

  if (block.steps.length === 0) return null;

  const hasRunning = block.steps.some((s) => s.status === 'running');
  const hasPending = block.steps.some((s) => s.status === 'pending_approval');
  const hasError = block.steps.some((s) => s.status === 'error' || s.status === 'denied');

  return (
    <div
      data-ui-block="tool_trace"
      className="bg-surface-subtle rounded-md border border-border-subtle overflow-hidden"
    >
      <button
        type="button"
        aria-expanded={expanded}
        onClick={() => setExpanded((prev) => !prev)}
        className="w-full px-md py-sm flex items-center justify-between gap-sm text-left hover:bg-canvas-bg/80 transition-colors duration-state-change"
      >
        <div className="flex items-center gap-sm min-w-0">
          {hasRunning ? (
            <Loader2 className="w-[16px] h-[16px] text-primary animate-spin shrink-0" aria-hidden="true" />
          ) : hasPending ? (
            <Clock className="w-[16px] h-[16px] text-warning shrink-0" aria-hidden="true" />
          ) : hasError ? (
            <AlertCircle className="w-[16px] h-[16px] text-error shrink-0" aria-hidden="true" />
          ) : (
            <CheckCircle2 className="w-[16px] h-[16px] text-success shrink-0" aria-hidden="true" />
          )}
          <span className="font-label text-label-md text-on-surface leading-snug truncate">
            {summary}
          </span>
        </div>
        <ChevronDown
          className={`w-[16px] h-[16px] text-on-surface-muted shrink-0 transition-transform duration-state-change ${
            expanded ? 'rotate-180' : 'rotate-0'
          }`}
          aria-hidden="true"
        />
      </button>

      {expanded ? (
        <div className="px-md pb-md pt-xs border-t border-border-subtle flex flex-col gap-xs bg-surface/50">
          {block.steps.map((step, index) => {
            const dur = formatDurationMs(step.durationMs);
            return (
              <div
                key={step.id || `${step.toolName}-${index}`}
                className="flex items-center justify-between gap-md text-body-sm text-on-surface-muted py-[2px]"
              >
                <span className="min-w-0 truncate">
                  {index + 1}. {step.detail || formatToolStepDescription(step)}
                </span>
                <span className="shrink-0 inline-flex items-center gap-xs font-mono text-mono-sm tabular-nums">
                  {step.status === 'running' ? (
                    <span className="text-primary">执行中</span>
                  ) : step.status === 'pending_approval' ? (
                    <span className="text-warning">待审批</span>
                  ) : step.status === 'denied' ? (
                    <span className="inline-flex items-center gap-1 text-error">
                      <ShieldAlert className="w-3.5 h-3.5" aria-hidden="true" />
                      权限拒绝
                    </span>
                  ) : step.status === 'error' ? (
                    <span className="text-error">{step.errorCode || '失败'}</span>
                  ) : (
                    <span className="text-success">{dur ?? '完成'}</span>
                  )}
                </span>
              </div>
            );
          })}
        </div>
      ) : null}
    </div>
  );
};
