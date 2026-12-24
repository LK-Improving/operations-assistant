import React, { useRef, useState } from 'react';
import { Loader2, Paperclip, Play, Square, Trash2, X } from 'lucide-react';
import type { AttachmentRef } from '@/types/protocol';

const RAW_MAX_UPLOAD_MB = Number(process.env.UMI_APP_MAX_UPLOAD_MB || '20');
const MAX_UPLOAD_MB =
  Number.isFinite(RAW_MAX_UPLOAD_MB) && RAW_MAX_UPLOAD_MB > 0 ? Math.floor(RAW_MAX_UPLOAD_MB) : 20;
const MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024;
const ACCEPTED_TYPES = '.csv,.tsv,.xlsx,.parquet,.pdf,.docx,.txt,.md,.png,.jpg,.jpeg,.gif,.webp,.bmp';

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes}B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)}KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)}MB`;
}

interface Props {
  value: string;
  onChange: (next: string) => void;
  onSubmit: () => void;
  onStop?: () => void;
  onResumePaused?: () => void;
  onUploadFile?: (file: File) => Promise<void>;
  onDeleteAttachment?: (attachmentId: string) => Promise<void>;
  onClientNotice?: (text: string) => void;
  attachments: AttachmentRef[];
  onRemoveAttachment: (attachmentId: string) => void;
  busy: boolean;
  uploading: boolean;
  isPaused: boolean;
  hasPendingApproval: boolean;
}

/**
 * 底部独立圆角卡片输入框（支持点击/拖拽上传 CSV/TSV/Excel/文档/图片、大小预检及移除/删除附件）
 */
export const ChatComposer: React.FC<Props> = ({
  value,
  onChange,
  onSubmit,
  onStop,
  onResumePaused,
  onUploadFile,
  onDeleteAttachment,
  onClientNotice,
  attachments,
  onRemoveAttachment,
  busy,
  uploading,
  isPaused,
  hasPendingApproval,
}) => {
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [composing, setComposing] = useState(false);
  const [dragging, setDragging] = useState(false);

  const canSend = Boolean(value.trim()) && !busy && !hasPendingApproval;

  function handleKeyDown(event: React.KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === 'Enter' && !event.shiftKey && !composing) {
      event.preventDefault();
      if (canSend) onSubmit();
    }
  }

  async function processFile(file: File | undefined) {
    if (!file || !onUploadFile) return;
    if (file.size === 0) {
      onClientNotice?.('上传文件不能为空。');
      return;
    }
    if (file.size > MAX_UPLOAD_BYTES) {
      onClientNotice?.(
        `文件超过单文件 ${MAX_UPLOAD_MB} MB 同步分析上限（当前 ${formatBytes(file.size)}）。`,
      );
      return;
    }
    await onUploadFile(file);
  }

  async function handleFileChange(event: React.ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = '';
    await processFile(file);
  }

  function handleDragOver(event: React.DragEvent<HTMLDivElement>) {
    if (busy || uploading || hasPendingApproval) return;
    event.preventDefault();
    if (!dragging) setDragging(true);
  }

  function handleDragLeave(event: React.DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setDragging(false);
  }

  async function handleDrop(event: React.DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setDragging(false);
    if (busy || uploading || hasPendingApproval) return;
    const file = event.dataTransfer.files?.[0];
    await processFile(file);
  }

  return (
    <div
      data-component="chat-composer-dock"
      className="shrink-0 pt-md pb-lg px-lg bg-canvas-bg/85 border-t border-border-subtle"
    >
      <div style={{ maxWidth: '840px' }} className="w-full mx-auto">
        {isPaused && !busy ? (
          <div className="mb-sm flex items-center justify-between gap-md rounded-md border border-border-subtle bg-surface px-md py-xs text-body-sm">
            <span className="text-on-surface-muted">
              当前会话已暂停，可直接继续生成，或在下方补充要求后继续。
            </span>
            {onResumePaused ? (
              <button
                type="button"
                onClick={onResumePaused}
                className="inline-flex items-center gap-xs px-md py-[4px] rounded bg-primary-container text-on-primary-container hover:bg-primary hover:text-on-primary transition-colors duration-state-change whitespace-nowrap font-label text-label-md"
              >
                <Play className="w-3.5 h-3.5" aria-hidden="true" />
                <span>继续生成</span>
              </button>
            ) : null}
          </div>
        ) : null}

        {/* 独立圆角卡片容器（支持拖拽上传） */}
        <div
          data-component="chat-composer-card"
          onDragOver={handleDragOver}
          onDragLeave={handleDragLeave}
          onDrop={(e) => void handleDrop(e)}
          style={{
            boxShadow: '0 2px 8px rgba(18, 49, 40, 0.06)',
          }}
          className={`border rounded-md bg-surface p-md transition-all duration-state-change ${
            dragging
              ? 'border-primary border-dashed bg-primary-container/30 ring-2 ring-primary/20'
              : 'border-[#D1D5DB] focus-within:border-primary focus-within:ring-2 focus-within:ring-primary/10'
          }`}
        >
          {attachments.length > 0 ? (
            <div className="mb-sm flex flex-wrap items-center gap-xs">
              {attachments.map((att) => {
                const meta = att.metadata ?? {};
                const sheetCount =
                  typeof meta.sheet_count === 'number' ? meta.sheet_count : undefined;
                const rowCount = typeof meta.row_count === 'number' ? meta.row_count : undefined;
                const detailText = [
                  formatBytes(att.size_bytes),
                  sheetCount ? `${sheetCount} Sheet` : '',
                  rowCount !== undefined ? `${rowCount} 行` : '',
                ]
                  .filter(Boolean)
                  .join(' · ');
                return (
                  <span
                    key={att.attachment_id}
                    title={`${att.filename}（${detailText}）`}
                    className="inline-flex items-center gap-xs px-sm py-[3px] rounded-full bg-primary-container text-on-primary-container font-label text-label-sm"
                  >
                    <Paperclip className="w-3 h-3 shrink-0" aria-hidden="true" />
                    <span className="max-w-[170px] truncate">{att.filename}</span>
                    {detailText ? (
                      <span className="font-mono text-[10px] text-on-primary-container/75">
                        {detailText}
                      </span>
                    ) : null}
                    <button
                      type="button"
                      title="仅移除本次引用"
                      aria-label={`移除附件 ${att.filename}`}
                      onClick={() => onRemoveAttachment(att.attachment_id)}
                      className="p-[1px] rounded-full hover:bg-primary/10"
                    >
                      <X className="w-3 h-3" aria-hidden="true" />
                    </button>
                    {onDeleteAttachment ? (
                      <button
                        type="button"
                        title="从服务器彻底删除附件"
                        aria-label={`删除附件 ${att.filename}`}
                        onClick={() => void onDeleteAttachment(att.attachment_id)}
                        className="p-[1px] rounded-full text-error/80 hover:text-error hover:bg-error-container"
                      >
                        <Trash2 className="w-3 h-3" aria-hidden="true" />
                      </button>
                    ) : null}
                  </span>
                );
              })}
            </div>
          ) : null}

          <textarea
            rows={2}
            value={value}
            disabled={hasPendingApproval}
            onChange={(event) => onChange(event.target.value)}
            onKeyDown={handleKeyDown}
            onCompositionStart={() => setComposing(true)}
            onCompositionEnd={() => setComposing(false)}
            aria-label="输入运营问题"
            placeholder={
              hasPendingApproval
                ? '请先在上方审批卡片中批准或拒绝待确认操作…'
                : dragging
                  ? `松开即可上传表格或文档附件（≤ ${MAX_UPLOAD_MB} MB）…`
                  : '输入运营问题，或拖入 CSV / .xlsx 表格进行分析'
            }
            className="w-full border-0 p-0 resize-none bg-transparent text-body-md text-on-surface placeholder:text-on-surface-muted focus:outline-none focus:ring-0 disabled:opacity-60"
          />

          <div className="pt-sm mt-sm border-t border-border-subtle flex items-center justify-between gap-md">
            {/* 左侧工具按钮 */}
            <div className="flex items-center gap-sm">
              <input
                ref={fileInputRef}
                type="file"
                accept={ACCEPTED_TYPES}
                className="hidden"
                onChange={(e) => void handleFileChange(e)}
              />
              <button
                type="button"
                disabled={busy || uploading || hasPendingApproval}
                onClick={() => fileInputRef.current?.click()}
                className="inline-flex items-center gap-xs px-sm py-xs rounded text-on-surface-muted hover:bg-surface-subtle hover:text-on-surface disabled:opacity-50 transition-colors duration-state-change whitespace-nowrap"
              >
                {uploading ? (
                  <Loader2 className="w-[15px] h-[15px] animate-spin" aria-hidden="true" />
                ) : (
                  <Paperclip className="w-[15px] h-[15px]" aria-hidden="true" />
                )}
                <span className="font-label text-label-md">
                  {uploading ? '上传校验中…' : '上传表格/附件'}
                </span>
              </button>
              <span className="hidden sm:inline font-label text-[11px] text-on-surface-muted">
                CSV / XLSX ≤ {MAX_UPLOAD_MB}MB
              </span>
            </div>

            {/* 右侧发送 / 暂停按钮 */}
            <div className="flex items-center gap-sm">
              {busy && onStop ? (
                <button
                  type="button"
                  onClick={onStop}
                  className="inline-flex items-center justify-center gap-xs px-lg py-xs rounded bg-error-container text-error border border-error-border hover:bg-error hover:text-on-error transition-colors duration-state-change whitespace-nowrap"
                >
                  <Square className="w-3.5 h-3.5 fill-current" aria-hidden="true" />
                  <span className="font-label text-label-lg">暂停</span>
                </button>
              ) : (
                <button
                  type="button"
                  disabled={!canSend}
                  onClick={onSubmit}
                  className="inline-flex items-center justify-center px-lg py-xs rounded bg-primary text-on-primary hover:bg-primary-hover disabled:opacity-45 transition-colors duration-state-change whitespace-nowrap focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40"
                >
                  <span className="font-label text-label-lg">
                    {isPaused ? '补充并继续' : '发送'}
                  </span>
                </button>
              )}
            </div>
          </div>
        </div>

        <div className="mt-xs flex justify-end">
          <span className="font-label text-label-sm text-on-surface-muted whitespace-nowrap">
            Enter 发送 · Shift+Enter 换行
          </span>
        </div>
      </div>
    </div>
  );
};
