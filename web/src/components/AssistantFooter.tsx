import React, { useState } from 'react';
import { Check, Copy, RefreshCw } from 'lucide-react';
import { formatDurationMs } from '@/services/messageParser';
import type { AssistantMessageMeta } from '@/types/uiBlocks';

interface Props {
  copyText: string;
  meta: AssistantMessageMeta;
  canRegenerate?: boolean;
  onRegenerate?: () => void;
}

/**
 * 细节修复 #4：每条助手消息底部增加轻量操作与元信息行
 * - 左侧：复制 + 重新生成
 * - 右侧：节点耗时 / Token 占位（仅在服务端返回真实 Token 时显示，缺失时隐藏不造假）
 */
export const AssistantFooter: React.FC<Props> = ({
  copyText,
  meta,
  canRegenerate,
  onRegenerate,
}) => {
  const [copied, setCopied] = useState(false);

  if (meta.status === 'streaming') return null;

  const durationText = formatDurationMs(meta.durationMs);
  const hasValidTokens =
    typeof meta.totalTokens === 'number' &&
    Number.isFinite(meta.totalTokens) &&
    meta.totalTokens > 0;

  const metaParts: string[] = [];
  if (durationText) {
    metaParts.push(`耗时 ${durationText}`);
  }
  if (hasValidTokens) {
    metaParts.push(`${meta.totalTokens!.toLocaleString('zh-CN')} tokens`);
  }

  async function handleCopy() {
    if (!copyText.trim()) return;
    try {
      await navigator.clipboard.writeText(copyText);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      // 忽略剪贴板权限拒绝
    }
  }

  return (
    <div
      data-component="assistant-footer"
      className="pt-xs border-t border-border-subtle/70 flex items-center justify-between gap-md"
    >
      <div className="flex items-center gap-sm">
        <button
          type="button"
          onClick={handleCopy}
          disabled={!copyText.trim()}
          className="inline-flex items-center gap-xs px-xs py-xs rounded text-on-surface-muted hover:text-on-surface hover:bg-surface-subtle disabled:opacity-45 transition-colors duration-state-change whitespace-nowrap"
        >
          {copied ? (
            <Check className="w-[14px] h-[14px] text-success" aria-hidden="true" />
          ) : (
            <Copy className="w-[14px] h-[14px]" aria-hidden="true" />
          )}
          <span className="font-label text-label-sm">{copied ? '已复制' : '复制'}</span>
        </button>

        {canRegenerate && onRegenerate ? (
          <button
            type="button"
            onClick={onRegenerate}
            className="inline-flex items-center gap-xs px-xs py-xs rounded text-on-surface-muted hover:text-on-surface hover:bg-surface-subtle transition-colors duration-state-change whitespace-nowrap"
          >
            <RefreshCw className="w-[14px] h-[14px]" aria-hidden="true" />
            <span className="font-label text-label-sm">重新生成</span>
          </button>
        ) : null}
      </div>

      {metaParts.length > 0 ? (
        <span
          data-testid="assistant-meta-line"
          className="font-mono text-label-sm text-on-surface-muted tabular-nums whitespace-nowrap"
        >
          {metaParts.join(' · ')}
        </span>
      ) : null}
    </div>
  );
};
