import React, { useEffect, useRef, useState } from 'react';
import { FileSpreadsheet, Loader2, Upload, X } from 'lucide-react';
import {
  importBusinessResource,
  importDataset,
  type ApiClientOptions,
} from '@/services/api';
import type {
  AttachmentRef,
  BusinessImportResponse,
  BusinessResourceName,
} from '@/types/protocol';

interface ImportTableModalProps {
  open: boolean;
  apiOpts: ApiClientOptions;
  /** 指定后直接写入 PostgreSQL 核心业务表；未指定时上传至自定义临时表格（DuckDB） */
  businessResource?: BusinessResourceName;
  title?: string;
  subtitle?: string;
  onClose: () => void;
  onImported?: (created: AttachmentRef) => void | Promise<void>;
  onBusinessImported?: (result: BusinessImportResponse) => void | Promise<void>;
}

export const ImportTableModal: React.FC<ImportTableModalProps> = ({
  open,
  apiOpts,
  businessResource,
  title = '导入数据表',
  subtitle = '支持上传 Excel (.xlsx) 或 CSV / TSV 文件。',
  onClose,
  onImported,
  onBusinessImported,
}) => {
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [groupName, setGroupName] = useState('');
  const [description, setDescription] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !submitting) onClose();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [onClose, open, submitting]);

  if (!open) return null;

  const acceptExts = businessResource ? '.csv,.tsv,.xlsx' : '.csv,.tsv,.parquet,.xlsx';

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!file) {
      setError('请先选择需要导入的表格文件。');
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      if (businessResource) {
        const res = await importBusinessResource(apiOpts, businessResource, file);
        setFile(null);
        await onBusinessImported?.(res);
      } else {
        const created = await importDataset(apiOpts, {
          file,
          dataset_group: groupName.trim() || undefined,
          description: description.trim() || undefined,
          persistent: false,
        });
        setFile(null);
        setGroupName('');
        setDescription('');
        await onImported?.(created);
      }
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : '导入数据表失败，请检查文件格式后重试。');
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="import-table-modal-title"
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/30 backdrop-blur-[1px] p-lg"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget && !submitting) onClose();
      }}
    >
      <div className="w-full max-w-[460px] bg-surface border border-border-subtle rounded-md shadow-xl overflow-hidden">
        <header className="px-xl py-md border-b border-border-subtle flex items-center justify-between gap-md">
          <h2
            id="import-table-modal-title"
            className="m-0 font-headline text-headline-md text-on-surface"
          >
            {title}
          </h2>
          <button
            type="button"
            disabled={submitting}
            aria-label="关闭弹窗"
            onClick={onClose}
            className="p-xs rounded text-on-surface-muted hover:bg-surface-subtle disabled:opacity-40"
          >
            <X className="w-4 h-4" aria-hidden="true" />
          </button>
        </header>

        <form onSubmit={(e) => void handleSubmit(e)} className="p-xl flex flex-col gap-md">
          <p className="m-0 font-body text-body-sm text-on-surface-muted">{subtitle}</p>

          <div>
            <label className="block font-label text-label-md text-on-surface mb-xs">
              选择表格文件
            </label>
            <div
              onClick={() => fileInputRef.current?.click()}
              className="rounded-md border border-dashed border-border-subtle bg-canvas-bg/70 hover:border-primary/50 hover:bg-primary-container/20 transition-colors p-lg text-center cursor-pointer"
            >
              <input
                ref={fileInputRef}
                type="file"
                accept={acceptExts}
                onChange={(e) => {
                  setFile(e.target.files?.[0] ?? null);
                  setError(null);
                }}
                className="hidden"
              />
              {file ? (
                <div className="inline-flex items-center gap-sm text-on-surface">
                  <FileSpreadsheet className="w-5 h-5 text-primary shrink-0" aria-hidden="true" />
                  <span className="font-label text-label-lg truncate max-w-[300px]">
                    {file.name}
                  </span>
                  <span className="font-mono text-mono-sm text-on-surface-muted">
                    ({(file.size / 1024).toFixed(1)} KB)
                  </span>
                </div>
              ) : (
                <div className="flex flex-col items-center gap-xs text-on-surface-muted">
                  <Upload className="w-5 h-5 text-primary" aria-hidden="true" />
                  <span className="font-label text-label-md text-on-surface">
                    点击选择 Excel / CSV 文件
                  </span>
                  <span className="font-body text-[12px]">
                    {businessResource ? '支持 .xlsx、.csv、.tsv（按主键增量更新入库）' : '支持 .xlsx、.csv、.tsv、.parquet'}
                  </span>
                </div>
              )}
            </div>
          </div>

          {!businessResource ? (
            <>
              <div>
                <label
                  htmlFor="import-table-group"
                  className="block font-label text-label-md text-on-surface mb-xs"
                >
                  业务分类（可选）
                </label>
                <input
                  id="import-table-group"
                  type="text"
                  value={groupName}
                  onChange={(e) => setGroupName(e.target.value)}
                  placeholder="例如：销售台账、临时报表、客户清单"
                  className="w-full rounded border border-border-subtle bg-surface px-md py-sm text-body-sm focus:outline-none focus:border-primary focus:ring-2 focus:ring-primary/15"
                />
              </div>
              <div>
                <label
                  htmlFor="import-table-desc"
                  className="block font-label text-label-md text-on-surface mb-xs"
                >
                  业务说明（可选）
                </label>
                <input
                  id="import-table-desc"
                  type="text"
                  value={description}
                  onChange={(e) => setDescription(e.target.value)}
                  placeholder="简要说明文件来源或分析用途"
                  className="w-full rounded border border-border-subtle bg-surface px-md py-sm text-body-sm focus:outline-none focus:border-primary focus:ring-2 focus:ring-primary/15"
                />
              </div>
            </>
          ) : null}

          {error ? (
            <div className="rounded bg-error-container border border-error-border px-md py-sm text-body-sm text-error">
              {error}
            </div>
          ) : null}

          <footer className="pt-sm border-t border-border-subtle flex justify-end gap-sm">
            <button
              type="button"
              disabled={submitting}
              onClick={onClose}
              className="px-lg py-xs rounded border border-border-subtle bg-surface text-on-surface hover:bg-surface-subtle font-label text-label-md disabled:opacity-50"
            >
              取消
            </button>
            <button
              type="submit"
              disabled={submitting || !file}
              className="inline-flex items-center gap-xs px-lg py-xs rounded bg-primary text-on-primary hover:bg-primary-hover disabled:opacity-50 font-label text-label-md"
            >
              {submitting ? <Loader2 className="w-4 h-4 animate-spin" aria-hidden="true" /> : null}
              <span>{submitting ? '导入中…' : '确认导入'}</span>
            </button>
          </footer>
        </form>
      </div>
    </div>
  );
};
