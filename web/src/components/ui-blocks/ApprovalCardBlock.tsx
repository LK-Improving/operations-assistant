import React, { useMemo, useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  ClipboardCheck,
  Clock,
  FileText,
  Loader2,
  XCircle,
} from 'lucide-react';
import { ProseRenderer } from '@/components/ProseRenderer';
import { summarizeArgumentsInline } from '@/services/messageParser';
import type { ApprovalCardBlock as ApprovalCardBlockData } from '@/types/uiBlocks';
import type { UiBlockActionContext } from './registry';

interface Props {
  block: ApprovalCardBlockData;
  context?: UiBlockActionContext;
}

function formatParamValue(value: unknown): string {
  if (value === null || value === undefined) return '—';
  if (typeof value === 'string') return value;
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
}

export const ApprovalCardBlock: React.FC<Props> = ({ block, context }) => {
  const [paramsExpanded, setParamsExpanded] = useState(false);
  const [previewExpanded, setPreviewExpanded] = useState(false);
  const [comment, setComment] = useState('');

  const isPublishReport = block.toolName === 'publish_operations_report';
  const reportTitle =
    typeof block.arguments?.title === 'string' ? block.arguments.title.trim() : '';
  const periodLabel =
    typeof block.arguments?.period_label === 'string' ? block.arguments.period_label.trim() : '';
  const targetChannel =
    typeof block.arguments?.target_channel === 'string'
      ? block.arguments.target_channel.trim()
      : '';
  const markdownPreview =
    typeof block.arguments?.content_markdown === 'string'
      ? block.arguments.content_markdown
      : '';

  const paramEntries = useMemo(
    () =>
      Object.entries(block.arguments ?? {}).filter(
        ([key]) => !(isPublishReport && key === 'content_markdown'),
      ),
    [block.arguments, isPublishReport],
  );
  const inlinePreview = useMemo(
    () =>
      summarizeArgumentsInline(
        isPublishReport
          ? {
              period_label: periodLabel,
              target_channel: targetChannel,
            }
          : (block.arguments ?? {}),
      ),
    [block.arguments, isPublishReport, periodLabel, targetChannel],
  );

  const containerStyle =
    block.status === 'approved'
      ? 'bg-success-container/70 border-success/40'
      : block.status === 'rejected' || block.status === 'failed'
        ? 'bg-error-container/70 border-error-border'
        : block.status === 'expired'
          ? 'bg-surface-subtle border-border-subtle'
          : 'bg-warning-container/40 border-warning-border';

  const statusBadge =
    block.status === 'approved' ? (
      <span className="inline-flex items-center gap-1 px-sm py-[2px] rounded-full bg-success-container text-on-success-container font-label text-label-sm">
        <CheckCircle2 className="w-3.5 h-3.5 text-success" aria-hidden="true" />
        {isPublishReport ? '已发布' : '已批准'}
      </span>
    ) : block.status === 'rejected' ? (
      <span className="inline-flex items-center gap-1 px-sm py-[2px] rounded-full bg-error-container text-error font-label text-label-sm">
        <XCircle className="w-3.5 h-3.5 text-error" aria-hidden="true" />
        已拒绝
      </span>
    ) : block.status === 'publishing' ? (
      <span className="inline-flex items-center gap-1 px-sm py-[2px] rounded-full bg-warning-container text-on-warning-container font-label text-label-sm">
        <Loader2 className="w-3.5 h-3.5 animate-spin text-warning" aria-hidden="true" />
        发布执行中（只读）
      </span>
    ) : block.status === 'failed' ? (
      <span className="inline-flex items-center gap-1 px-sm py-[2px] rounded-full bg-error-container text-error font-label text-label-sm">
        <AlertTriangle className="w-3.5 h-3.5 text-error" aria-hidden="true" />
        发布失败（只读）
      </span>
    ) : block.status === 'expired' ? (
      <span className="inline-flex items-center gap-1 px-sm py-[2px] rounded-full bg-surface-subtle text-on-surface-muted font-label text-label-sm">
        <Clock className="w-3.5 h-3.5" aria-hidden="true" />
        已过期
      </span>
    ) : (
      <span className="inline-flex items-center gap-1 px-sm py-[2px] rounded-full bg-warning-container text-on-warning-container font-label text-label-sm">
        待人工审批
      </span>
    );

  const headerTitle =
    block.title ||
    (isPublishReport && reportTitle
      ? `发布《${reportTitle}》`
      : `执行受控操作：${block.toolName}`);

  const defaultDesc =
    block.status === 'approved'
      ? isPublishReport
        ? '管理员已批准并幂等写入运营复盘报告库，状态已锁定不可重复提交。'
        : '已批准执行，引擎已按人工确认继续后续流程。'
      : block.status === 'rejected'
        ? '已拒绝本次操作，未对正式发布表产生写入。'
        : block.status === 'publishing'
          ? '该发布操作处于执行中或结果不明状态，系统已锁定为只读，严禁盲目重试。'
          : block.status === 'failed'
            ? '批准后执行发布失败，状态已锁定为只读。如需重发请人工排查后重新发起审批。'
            : block.status === 'expired'
              ? '审批单已过期，无法再执行。'
              : block.description ||
                (isPublishReport
                  ? '该操作将正式发布运营复盘报告至数据库，需管理员核对周期、目标与正文后批准。'
                  : '该工具涉及受控操作，需人工确认参数后方可执行。');

  const approveText = block.approveLabel || (isPublishReport ? '批准发布' : '批准执行');

  return (
    <article
      data-ui-block="approval_card"
      data-approval-status={block.status}
      className={`border rounded-md p-lg w-full transition-colors duration-state-change ${containerStyle}`}
    >
      <header className="flex items-start justify-between gap-md mb-xs">
        <div className="flex items-center gap-sm min-w-0">
          {block.status === 'approved' ? (
            <CheckCircle2 className="w-[18px] h-[18px] text-success shrink-0" aria-hidden="true" />
          ) : block.status === 'rejected' || block.status === 'failed' ? (
            <XCircle className="w-[18px] h-[18px] text-error shrink-0" aria-hidden="true" />
          ) : block.status === 'publishing' ? (
            <Loader2 className="w-[18px] h-[18px] text-warning animate-spin shrink-0" aria-hidden="true" />
          ) : (
            <ClipboardCheck className="w-[18px] h-[18px] text-warning shrink-0" aria-hidden="true" />
          )}
          <h3 className="font-headline text-headline-sm text-on-surface m-0 truncate">
            {headerTitle}
          </h3>
        </div>
        <div className="shrink-0">{statusBadge}</div>
      </header>

      <div className="flex flex-col gap-sm">
        <p className="m-0 font-body text-body-sm text-on-surface-muted leading-relaxed">
          {defaultDesc}
        </p>

        {/* 元信息行：周期 / 目标 / 工具名 / 角色 / 报告 ID */}
        <div className="flex flex-wrap items-center gap-x-md gap-y-xs font-label text-label-sm text-on-surface-muted">
          {periodLabel ? (
            <span>
              统计周期：<span className="font-mono text-on-surface">{periodLabel}</span>
            </span>
          ) : null}
          {targetChannel ? (
            <span>
              写入目标：<span className="font-mono text-on-surface">{targetChannel}</span>
            </span>
          ) : null}
          <span>
            工具：<span className="font-mono text-on-surface">{block.toolName}</span>
          </span>
          {block.reportId ? (
            <span>
              报告 ID：<span className="font-mono text-on-surface">{block.reportId}</span>
            </span>
          ) : null}
          {isPublishReport ? (
            <span>
              审批角色：<span className="font-mono text-on-surface">admin</span>
            </span>
          ) : block.requiredRoles && block.requiredRoles.length > 0 ? (
            <span>
              所需角色：
              <span className="font-mono text-on-surface">{block.requiredRoles.join(', ')}</span>
            </span>
          ) : null}
          {block.requestedBy ? (
            <span>
              发起方：<span className="font-mono text-on-surface">{block.requestedBy}</span>
            </span>
          ) : null}
          {block.reviewerId ? (
            <span>
              审批人：<span className="font-mono text-on-surface">{block.reviewerId}</span>
            </span>
          ) : null}
        </div>

        {block.reviewComment ? (
          <div className="text-body-sm text-on-surface bg-surface/70 border border-border-subtle rounded px-md py-xs">
            审批备注：{block.reviewComment}
          </div>
        ) : null}

        {/* 可折叠报告正文预览 */}
        {isPublishReport && markdownPreview ? (
          <div className="rounded border border-border-subtle/80 bg-surface/80 overflow-hidden">
            <button
              type="button"
              aria-expanded={previewExpanded}
              onClick={() => setPreviewExpanded((prev) => !prev)}
              className="w-full px-md py-xs flex items-center justify-between gap-sm text-left hover:bg-surface transition-colors duration-state-change"
            >
              <div className="flex items-center gap-xs min-w-0">
                <FileText className="w-3.5 h-3.5 text-primary shrink-0" aria-hidden="true" />
                <span className="font-label text-label-sm font-semibold text-on-surface shrink-0">
                  报告正文预览（{markdownPreview.length} 字符）
                </span>
              </div>
              <ChevronDown
                className={`w-4 h-4 text-on-surface-muted shrink-0 transition-transform duration-state-change ${
                  previewExpanded ? 'rotate-180' : 'rotate-0'
                }`}
                aria-hidden="true"
              />
            </button>
            {previewExpanded ? (
              <div className="px-md py-sm border-t border-border-subtle/80 bg-surface max-h-[280px] overflow-y-auto">
                <ProseRenderer text={markdownPreview} streaming={false} />
              </div>
            ) : null}
          </div>
        ) : null}

        {/* 可折叠参数摘要（不输出原始裸 JSON 块） */}
        <div className="rounded border border-border-subtle/80 bg-surface/80 overflow-hidden">
          <button
            type="button"
            aria-expanded={paramsExpanded}
            onClick={() => setParamsExpanded((prev) => !prev)}
            className="w-full px-md py-xs flex items-center justify-between gap-sm text-left hover:bg-surface transition-colors duration-state-change"
          >
            <div className="flex items-center gap-sm min-w-0">
              <span className="font-label text-label-sm font-semibold text-on-surface shrink-0">
                参数摘要（{paramEntries.length} 项）
              </span>
              {!paramsExpanded && inlinePreview ? (
                <span className="font-mono text-mono-sm text-on-surface-muted truncate">
                  {inlinePreview}
                </span>
              ) : null}
            </div>
            <ChevronDown
              className={`w-4 h-4 text-on-surface-muted shrink-0 transition-transform duration-state-change ${
                paramsExpanded ? 'rotate-180' : 'rotate-0'
              }`}
              aria-hidden="true"
            />
          </button>

          {paramsExpanded ? (
            <div className="px-md py-sm border-t border-border-subtle/80 bg-surface">
              {paramEntries.length === 0 ? (
                <span className="font-label text-label-sm text-on-surface-muted">无附加参数</span>
              ) : (
                <dl className="m-0 grid grid-cols-1 sm:grid-cols-2 gap-x-lg gap-y-xs">
                  {paramEntries.map(([key, val]) => (
                    <div key={key} className="flex flex-col min-w-0">
                      <dt className="font-label text-label-sm text-on-surface-muted">{key}</dt>
                      <dd className="m-0 font-mono text-mono-sm text-on-surface break-all tabular-nums">
                        {formatParamValue(val)}
                      </dd>
                    </div>
                  ))}
                </dl>
              )}
            </div>
          ) : null}
        </div>

        {block.errorMessage ? (
          <div className="rounded bg-error-container border border-error-border px-md py-xs text-body-sm text-error">
            {block.errorMessage}
          </div>
        ) : null}

        {block.status === 'pending' ? (
          <div className="pt-xs flex flex-col gap-sm">
            <input
              type="text"
              value={comment}
              disabled={block.submitting}
              onChange={(e) => setComment(e.target.value)}
              placeholder="可选：填写审批意见或拒绝原因..."
              aria-label="审批意见"
              className="w-full rounded border border-border-subtle bg-surface px-md py-xs text-body-sm text-on-surface placeholder:text-on-surface-muted focus:outline-none focus:border-primary"
            />
            <footer className="flex items-center gap-sm">
              <button
                type="button"
                disabled={block.submitting || !context?.onApprove}
                onClick={() => context?.onApprove?.(block, comment.trim() || undefined)}
                className="inline-flex items-center justify-center gap-xs px-lg py-xs rounded bg-primary text-on-primary hover:bg-primary-hover disabled:opacity-55 transition-colors duration-state-change whitespace-nowrap focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40"
              >
                {block.submitting ? (
                  <Loader2 className="w-3.5 h-3.5 animate-spin" aria-hidden="true" />
                ) : null}
                <span className="font-label text-label-md">{approveText}</span>
              </button>
              <button
                type="button"
                disabled={block.submitting || !context?.onReject}
                onClick={() => context?.onReject?.(block, comment.trim() || undefined)}
                className="inline-flex items-center justify-center px-lg py-xs rounded bg-surface text-on-surface border border-border-subtle hover:bg-surface-subtle disabled:opacity-55 transition-colors duration-state-change whitespace-nowrap focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/30"
              >
                <span className="font-label text-label-md">拒绝</span>
              </button>
            </footer>
          </div>
        ) : null}
      </div>
    </article>
  );
};
