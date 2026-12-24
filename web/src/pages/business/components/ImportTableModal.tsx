import React, { useRef, useState } from 'react';
import { FileSpreadsheet, Loader2, Upload, X } from 'lucide-react';
import { importDataset, type ApiClientOptions } from '@/services/api';
import type { AttachmentRef } from '@/types/protocol';

interface ImportTableModalProps {
  open: boolean;
  apiOpts: ApiClientOptions;
  /** 若从指定业务模块（如订单管理）打开，自动绑定内部表别名，无需业务用户填写英文别名 */
  fixedAlias?: string;
  fixedGroup?: string;
  title?: string;
  subtitle?: string;
  onClose: () => void;
  onImported: (created: AttachmentRef) => void | Promise<void>;
}

export const ImportTableModal: React.FC<ImportTableModalProps> = ({
  open,
  apiOpts,
  fixedAlias,
  fixedGroup,
  title = '导入业务数据表',
  subtitle = '支持上传 Excel (.xlsx) 或 CSV / TSV / Parquet 数据文件，系统将自动识别字段名称。',
  onClose,
  onImported,
}) => {
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [groupName, setGroupName] = useState(fixedGroup ?? '');
  const [description, setDescription] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (!open) return null;

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!file) {
      setError('请先选择需要导入的表格文件。');
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      const created = await importDataset(apiOpts, {
        file,
        table_alias: fixedAlias || undefined,
        dataset_group: (fixedGroup ?? groupName).trim() || undefined,
        description: description.trim() || undefined,
        persistent: true,
      });
      setFile(null);
      setDescription('');
      if (!fixedGroup) setGroupName('');
      await onImported(created);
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
                accept=".csv,.tsv,.parquet,.xlsx"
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
                  <span className="font-body text-[12px]">支持 .xlsx、.csv、.tsv、.parquet</span>
                </div>
              )}
            </div>
          </div>

          {!fixedGroup ? (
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
                placeholder="例如：销售台账、门店统计、客户档案"
                className="w-full rounded border border-border-subtle bg-surface px-md py-sm text-body-sm focus:outline-none focus:border-primary focus:ring-2 focus:ring-primary/15"
              />
            </div>
          ) : null}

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
              placeholder="简要说明数据来源或统计口径，方便团队查找"
              className="w-full rounded border border-border-subtle bg-surface px-md py-sm text-body-sm focus:outline-none focus:border-primary focus:ring-2 focus:ring-primary/15"
            />
          </div>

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
