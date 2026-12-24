import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertCircle,
  BookOpen,
  CheckCircle2,
  Eye,
  FileSpreadsheet,
  FileText,
  Loader2,
  Pencil,
  Plus,
  RefreshCw,
  RotateCcw,
  ShieldAlert,
  Trash2,
  Upload,
  X,
} from 'lucide-react';
import { useWorkbench } from '@/context/WorkbenchContext';
import {
  ApiHttpError,
  createKnowledgeBase,
  deleteKnowledgeBase,
  deleteKnowledgeDocument,
  disableKnowledgeDocument,
  listDocumentChunks,
  listKnowledgeBases,
  listKnowledgeDocuments,
  publishKnowledgeDocument,
  retryKnowledgeDocument,
  updateKnowledgeBase,
  uploadKnowledgeDocument,
} from '@/services/api';
import type {
  DocumentStatus,
  KnowledgeBase,
  KnowledgeChunk,
  KnowledgeDocument,
} from '@/types/protocol';

const STATUS_TABS: Array<{ key: 'all' | DocumentStatus; label: string }> = [
  { key: 'all', label: '全部' },
  { key: 'published', label: '已发布' },
  { key: 'indexed', label: '待发布' },
  { key: 'parsing', label: '解析中' },
  { key: 'disabled', label: '已下架' },
  { key: 'failed', label: '失败' },
];

function statusBadge(status: DocumentStatus): { label: string; className: string } {
  switch (status) {
    case 'published':
      return {
        label: '已发布',
        className: 'bg-success-container text-on-success-container border-success/20',
      };
    case 'indexed':
      return {
        label: '已索引',
        className: 'bg-primary-container text-on-primary-container border-primary/20',
      };
    case 'parsing':
      return {
        label: '解析中',
        className: 'bg-warning-container text-on-warning-container border-warning-border',
      };
    case 'disabled':
      return {
        label: '已下架',
        className: 'bg-surface-subtle text-on-surface-muted border-border-subtle',
      };
    case 'failed':
      return {
        label: '失败',
        className: 'bg-error-container text-error border-error-border',
      };
    default:
      return {
        label: '已上传',
        className: 'bg-surface-subtle text-on-surface-muted border-border-subtle',
      };
  }
}

function formatBytes(size: number): string {
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / (1024 * 1024)).toFixed(2)} MB`;
}

function docIcon(ext: string) {
  if (ext === '.xlsx') {
    return <FileSpreadsheet className="w-4 h-4 text-primary shrink-0" aria-hidden="true" />;
  }
  return <FileText className="w-4 h-4 text-primary shrink-0" aria-hidden="true" />;
}

export default function KnowledgePage() {
  const { connection, goToLogin } = useWorkbench();
  const fileInputRef = useRef<HTMLInputElement>(null);

  const [bases, setBases] = useState<KnowledgeBase[]>([]);
  const [selectedKbId, setSelectedKbId] = useState<string>('');
  const [docs, setDocs] = useState<KnowledgeDocument[]>([]);
  const [statusFilter, setStatusFilter] = useState<'all' | DocumentStatus>('all');
  const [searchText, setSearchText] = useState('');

  const [loadingBases, setLoadingBases] = useState(false);
  const [loadingDocs, setLoadingDocs] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [busyDocId, setBusyDocId] = useState<string | null>(null);
  const [confirmDeleteDocId, setConfirmDeleteDocId] = useState<string | null>(null);
  const [notice, setNotice] = useState<{
    tone: 'error' | 'warning' | 'success';
    text: string;
    needsConfig?: boolean;
  } | null>(null);

  // 新建知识库弹窗
  const [createOpen, setCreateOpen] = useState(false);
  const [newKbName, setNewKbName] = useState('');
  const [newKbDesc, setNewKbDesc] = useState('');
  const [newKbRoles, setNewKbRoles] = useState('');
  const [creating, setCreating] = useState(false);

  // 编辑知识库弹窗
  const [editingKb, setEditingKb] = useState<KnowledgeBase | null>(null);
  const [editKbName, setEditKbName] = useState('');
  const [editKbDesc, setEditKbDesc] = useState('');
  const [savingEdit, setSavingEdit] = useState(false);

  // 切片查看抽屉
  const [chunksDoc, setChunksDoc] = useState<KnowledgeDocument | null>(null);
  const [chunks, setChunks] = useState<KnowledgeChunk[]>([]);
  const [chunksTotal, setChunksTotal] = useState(0);
  const [chunksLoading, setChunksLoading] = useState(false);

  const apiOpts = useMemo(
    () => ({ apiBase: connection.apiBase, token: connection.token }),
    [connection.apiBase, connection.token],
  );

  const handleApiError = useCallback((err: unknown, fallback: string) => {
    if (err instanceof ApiHttpError) {
      if (err.status === 401) {
        setNotice({ tone: 'warning', text: err.message, needsConfig: true });
        return;
      }
      if (err.status === 403) {
        setNotice({
          tone: 'warning',
          text: `${err.message}（请退出后使用 admin 账号重新登录）`,
          needsConfig: true,
        });
        return;
      }
      setNotice({ tone: 'error', text: err.message });
      return;
    }
    setNotice({ tone: 'error', text: err instanceof Error ? err.message : fallback });
  }, []);

  const loadBases = useCallback(async () => {
    if (!apiOpts.token.trim()) return;
    setLoadingBases(true);
    try {
      const list = await listKnowledgeBases(apiOpts);
      setBases(list);
      setSelectedKbId((prev) => {
        if (prev && list.some((b) => b.kb_id === prev)) return prev;
        return list[0]?.kb_id ?? '';
      });
    } catch (err) {
      handleApiError(err, '加载知识库列表失败');
    } finally {
      setLoadingBases(false);
    }
  }, [apiOpts, handleApiError]);

  const loadDocs = useCallback(
    async (kbId: string) => {
      if (!apiOpts.token.trim() || !kbId) {
        setDocs([]);
        return;
      }
      setLoadingDocs(true);
      try {
        const list = await listKnowledgeDocuments(apiOpts, kbId, {
          status: statusFilter === 'all' ? undefined : statusFilter,
          q: searchText.trim() || undefined,
        });
        setDocs(list);
      } catch (err) {
        handleApiError(err, '加载文档列表失败');
      } finally {
        setLoadingDocs(false);
      }
    },
    [apiOpts, handleApiError, searchText, statusFilter],
  );

  useEffect(() => {
    void loadBases();
  }, [loadBases]);

  useEffect(() => {
    if (selectedKbId) {
      void loadDocs(selectedKbId);
    } else {
      setDocs([]);
    }
  }, [selectedKbId, loadDocs]);

  const selectedKb = useMemo(
    () => bases.find((b) => b.kb_id === selectedKbId) ?? null,
    [bases, selectedKbId],
  );

  async function handleCreateKb(event: React.FormEvent) {
    event.preventDefault();
    if (!newKbName.trim()) return;
    setCreating(true);
    setNotice(null);
    try {
      const roles = newKbRoles
        .split(',')
        .map((r) => r.trim().toLowerCase())
        .filter(Boolean);
      const created = await createKnowledgeBase(apiOpts, {
        name: newKbName.trim(),
        description: newKbDesc.trim(),
        allowed_roles: roles,
      });
      setCreateOpen(false);
      setNewKbName('');
      setNewKbDesc('');
      setNewKbRoles('');
      setNotice({ tone: 'success', text: `已创建知识库「${created.name}」。` });
      await loadBases();
      setSelectedKbId(created.kb_id);
    } catch (err) {
      handleApiError(err, '创建知识库失败');
    } finally {
      setCreating(false);
    }
  }

  function openEditKb(kb: KnowledgeBase) {
    setEditingKb(kb);
    setEditKbName(kb.name);
    setEditKbDesc(kb.description || '');
  }

  async function handleUpdateKb(event: React.FormEvent) {
    event.preventDefault();
    if (!editingKb || !editKbName.trim()) return;
    setSavingEdit(true);
    setNotice(null);
    try {
      const updated = await updateKnowledgeBase(apiOpts, editingKb.kb_id, {
        name: editKbName.trim(),
        description: editKbDesc.trim(),
      });
      setEditingKb(null);
      setNotice({ tone: 'success', text: `已更新知识库「${updated.name}」。` });
      await loadBases();
    } catch (err) {
      handleApiError(err, '更新知识库失败');
    } finally {
      setSavingEdit(false);
    }
  }

  async function handleDeleteKb(kb: KnowledgeBase) {
    if (kb.doc_count > 0) {
      const ok = window.confirm(
        `知识库「${kb.name}」包含 ${kb.doc_count} 篇文档，确认强制级联删除全部文档及向量吗？`,
      );
      if (!ok) return;
    } else {
      const ok = window.confirm(`确认删除知识库「${kb.name}」吗？`);
      if (!ok) return;
    }
    setNotice(null);
    try {
      await deleteKnowledgeBase(apiOpts, kb.kb_id, kb.doc_count > 0);
      setNotice({ tone: 'success', text: `已删除知识库「${kb.name}」。` });
      await loadBases();
    } catch (err) {
      handleApiError(err, '删除知识库失败');
    }
  }

  async function handleFileSelected(event: React.ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = '';
    if (!file || !selectedKbId) return;
    setUploading(true);
    setNotice(null);
    try {
      const doc = await uploadKnowledgeDocument(apiOpts, selectedKbId, file);
      if (doc.status === 'failed') {
        setNotice({
          tone: 'error',
          text: `文档「${doc.title}」解析或向量化失败：${doc.error_message || doc.error_code || '请检查配置后重试'}`,
        });
      } else {
        setNotice({
          tone: 'success',
          text: `文档「${doc.title}」已索引（${doc.chunk_count} 个切片），当前为待发布状态，点击「发布」后对助手生效。`,
        });
      }
      await Promise.all([loadBases(), loadDocs(selectedKbId)]);
    } catch (err) {
      handleApiError(err, '文档上传失败');
    } finally {
      setUploading(false);
    }
  }

  async function runDocAction(
    doc: KnowledgeDocument,
    action: 'publish' | 'disable' | 'retry' | 'delete',
  ) {
    setBusyDocId(doc.doc_id);
    setNotice(null);
    try {
      if (action === 'publish') {
        await publishKnowledgeDocument(apiOpts, doc.doc_id);
        setNotice({ tone: 'success', text: `已发布「${doc.title}」，助手现在可检索引用该文档。` });
      } else if (action === 'disable') {
        await disableKnowledgeDocument(apiOpts, doc.doc_id);
        setNotice({ tone: 'success', text: `已下架「${doc.title}」，已同步移出生效向量库与稀疏索引。` });
      } else if (action === 'retry') {
        const retried = await retryKnowledgeDocument(apiOpts, doc.doc_id);
        if (retried.status === 'failed') {
          setNotice({
            tone: 'error',
            text: `重试失败：${retried.error_message || retried.error_code || '未知错误'}`,
          });
        } else {
          setNotice({
            tone: 'success',
            text: `重试成功，「${retried.title}」已索引（${retried.chunk_count} 个切片）。`,
          });
        }
      } else if (action === 'delete') {
        await deleteKnowledgeDocument(apiOpts, doc.doc_id);
        setConfirmDeleteDocId(null);
        setNotice({ tone: 'success', text: `已删除「${doc.title}」及相关切片、向量与原文件。` });
      }
      await Promise.all([loadBases(), loadDocs(selectedKbId)]);
    } catch (err) {
      handleApiError(err, '文档操作失败');
    } finally {
      setBusyDocId(null);
    }
  }

  async function openChunksDrawer(doc: KnowledgeDocument) {
    setChunksDoc(doc);
    setChunks([]);
    setChunksTotal(0);
    setChunksLoading(true);
    try {
      const res = await listDocumentChunks(apiOpts, doc.doc_id, { limit: 100, offset: 0 });
      setChunks(res.chunks ?? []);
      setChunksTotal(res.total ?? 0);
    } catch (err) {
      handleApiError(err, '读取切片失败');
      setChunksDoc(null);
    } finally {
      setChunksLoading(false);
    }
  }

  if (!connection.token.trim()) {
    return (
      <div className="flex-1 min-h-0 overflow-y-auto p-2xl bg-canvas-bg">
        <div style={{ maxWidth: '640px' }} className="w-full mx-auto">
          <section className="bg-surface border border-border-subtle rounded-md shadow-sm p-2xl flex flex-col items-center text-center gap-md">
            <div className="w-11 h-11 rounded-md bg-warning-container text-warning flex items-center justify-center">
              <ShieldAlert className="w-5 h-5" aria-hidden="true" />
            </div>
            <h1 className="m-0 font-headline text-headline-lg text-on-surface">
              请先配置访问令牌
            </h1>
            <p className="m-0 font-body text-body-md text-on-surface-muted leading-relaxed">
              知识库全部接口受 Bearer 鉴权与租户隔离保护。查看已发布知识库可使用访客令牌；新建、上传、发布、下架、重试与删除操作需使用{' '}
              <code className="px-xs py-[1px] rounded-sm bg-surface-subtle font-mono text-mono-sm text-on-surface">
                admin
              </code>{' '}
              角色 JWT。
            </p>
            <button
              type="button"
              onClick={goToLogin}
              className="inline-flex items-center gap-xs px-lg py-sm rounded bg-primary text-on-primary hover:bg-primary-hover transition-colors duration-state-change font-label text-label-lg"
            >
              <span>前往登录</span>
            </button>
          </section>
        </div>
      </div>
    );
  }

  return (
    <div className="flex-1 min-h-0 min-w-0 p-lg flex gap-lg overflow-hidden bg-canvas-bg">
      {/* 左侧知识库列表 */}
      <aside
        aria-label="知识库列表"
        style={{ width: '260px', minWidth: '240px' }}
        className="h-full bg-surface border border-border-subtle rounded-md shadow-sm flex flex-col overflow-hidden shrink-0"
      >
        <div className="px-lg py-md border-b border-border-subtle flex items-center justify-between gap-sm shrink-0">
          <div className="flex items-center gap-xs">
            <BookOpen className="w-4 h-4 text-primary" aria-hidden="true" />
            <span className="font-headline text-headline-sm text-on-surface">知识库</span>
          </div>
          <button
            type="button"
            onClick={() => setCreateOpen(true)}
            className="inline-flex items-center gap-1 px-sm py-xs rounded bg-primary text-on-primary hover:bg-primary-hover transition-colors duration-state-change font-label text-label-sm"
          >
            <Plus className="w-3.5 h-3.5" aria-hidden="true" />
            <span>新建</span>
          </button>
        </div>

        <div className="flex-1 min-h-0 overflow-y-auto p-sm flex flex-col gap-xs">
          {loadingBases ? (
            <div className="p-lg flex items-center justify-center gap-xs text-body-sm text-on-surface-muted">
              <Loader2 className="w-4 h-4 animate-spin" aria-hidden="true" />
              <span>加载中…</span>
            </div>
          ) : bases.length === 0 ? (
            <div className="p-lg text-center text-body-sm text-on-surface-muted leading-relaxed">
              当前租户暂无可见知识库。
              <br />
              使用 admin 令牌点击右上角「新建」。
            </div>
          ) : (
            bases.map((kb) => {
              const active = kb.kb_id === selectedKbId;
              return (
                <div
                  key={kb.kb_id}
                  onClick={() => setSelectedKbId(kb.kb_id)}
                  role="button"
                  tabIndex={0}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' || e.key === ' ') setSelectedKbId(kb.kb_id);
                  }}
                  className={`group rounded-md px-md py-sm border transition-colors duration-state-change cursor-pointer flex flex-col gap-xs ${
                    active
                      ? 'bg-primary-container border-primary/25 text-on-primary-container'
                      : 'bg-surface border-transparent hover:bg-surface-subtle text-on-surface'
                  }`}
                >
                  <div className="flex items-center justify-between gap-xs">
                    <span className="font-headline text-headline-sm truncate">{kb.name}</span>
                    <div className="flex items-center gap-[2px] opacity-0 group-hover:opacity-100 focus-within:opacity-100 transition-opacity shrink-0">
                      <button
                        type="button"
                        aria-label={`编辑知识库 ${kb.name}`}
                        onClick={(e) => {
                          e.stopPropagation();
                          openEditKb(kb);
                        }}
                        className="p-[3px] rounded text-on-surface-muted hover:text-primary hover:bg-surface/80"
                      >
                        <Pencil className="w-3.5 h-3.5" aria-hidden="true" />
                      </button>
                      <button
                        type="button"
                        aria-label={`删除知识库 ${kb.name}`}
                        onClick={(e) => {
                          e.stopPropagation();
                          void handleDeleteKb(kb);
                        }}
                        className="p-[3px] rounded text-on-surface-muted hover:text-error hover:bg-error-container/60"
                      >
                        <Trash2 className="w-3.5 h-3.5" aria-hidden="true" />
                      </button>
                    </div>
                  </div>
                  <div className="flex items-center justify-between gap-xs font-label text-label-sm text-on-surface-muted tabular-nums">
                    <span>
                      已发布 {kb.published_doc_count}/{kb.doc_count} 篇
                    </span>
                    <span>{kb.chunk_count} 片</span>
                  </div>
                  {kb.embedding_model ? (
                    <div className="font-mono text-mono-sm text-on-surface-muted truncate">
                      {kb.embedding_model} · {kb.embedding_dims ?? '?'}d
                    </div>
                  ) : null}
                </div>
              );
            })
          )}
        </div>
      </aside>

      {/* 右侧文档管理工作区 */}
      <section className="flex-1 min-w-0 h-full bg-surface border border-border-subtle rounded-md shadow-sm flex flex-col overflow-hidden">
        {/* 头部操作栏 */}
        <div className="px-xl py-md border-b border-border-subtle flex flex-wrap items-center justify-between gap-md shrink-0">
          <div className="min-w-0">
            <div className="flex items-center gap-xs min-w-0">
              <h1 className="m-0 font-headline text-headline-md text-on-surface truncate">
                {selectedKb ? selectedKb.name : '文档管理'}
              </h1>
              {selectedKb ? (
                <button
                  type="button"
                  aria-label="编辑当前知识库"
                  onClick={() => openEditKb(selectedKb)}
                  className="p-xs rounded text-on-surface-muted hover:text-primary hover:bg-surface-subtle transition-colors duration-state-change shrink-0"
                >
                  <Pencil className="w-3.5 h-3.5" aria-hidden="true" />
                </button>
              ) : null}
            </div>
            <p className="m-0 mt-xs font-label text-label-sm text-on-surface-muted truncate">
              {selectedKb
                ? `${selectedKb.description || '支持 .txt / .md / .pdf / .docx / .xlsx（单文件同步上限 5 MB）'} · 可见角色：${selectedKb.allowed_roles.length > 0 ? selectedKb.allowed_roles.join(', ') : '同租户全员'}`
                : '请选择或创建一个知识库开始管理文档'}
            </p>
          </div>

          <div className="flex items-center gap-sm shrink-0">
            <input
              ref={fileInputRef}
              type="file"
              accept=".txt,.md,.pdf,.docx,.xlsx"
              className="hidden"
              onChange={(e) => void handleFileSelected(e)}
            />
            <button
              type="button"
              disabled={!selectedKbId || loadingDocs}
              onClick={() => {
                void loadBases();
                if (selectedKbId) void loadDocs(selectedKbId);
              }}
              className="inline-flex items-center gap-xs px-md py-xs rounded border border-border-subtle bg-surface text-on-surface hover:bg-surface-subtle disabled:opacity-50 font-label text-label-md"
            >
              <RefreshCw
                className={`w-3.5 h-3.5 ${loadingDocs ? 'animate-spin' : ''}`}
                aria-hidden="true"
              />
              <span>刷新</span>
            </button>
            <button
              type="button"
              disabled={!selectedKbId || uploading}
              onClick={() => fileInputRef.current?.click()}
              className="inline-flex items-center gap-xs px-md py-xs rounded bg-primary text-on-primary hover:bg-primary-hover disabled:opacity-50 transition-colors duration-state-change font-label text-label-md"
            >
              {uploading ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin" aria-hidden="true" />
              ) : (
                <Upload className="w-3.5 h-3.5" aria-hidden="true" />
              )}
              <span>{uploading ? '解析入库中…' : '上传文档'}</span>
            </button>
          </div>
        </div>

        {/* 提示条 */}
        {notice ? (
          <div className="px-xl pt-md shrink-0">
            <div
              className={`rounded-md border px-md py-sm flex items-center justify-between gap-md text-body-sm ${
                notice.tone === 'success'
                  ? 'bg-success-container border-success/25 text-on-success-container'
                  : notice.tone === 'warning'
                    ? 'bg-warning-container/70 border-warning-border text-on-warning-container'
                    : 'bg-error-container border-error-border text-error'
              }`}
            >
              <div className="flex items-center gap-sm min-w-0">
                {notice.tone === 'success' ? (
                  <CheckCircle2 className="w-4 h-4 shrink-0" aria-hidden="true" />
                ) : (
                  <AlertCircle className="w-4 h-4 shrink-0" aria-hidden="true" />
                )}
                <span className="break-words">{notice.text}</span>
              </div>
              <div className="flex items-center gap-sm shrink-0">
                {notice.needsConfig ? (
                  <button
                    type="button"
                    onClick={goToLogin}
                    className="px-sm py-[2px] rounded bg-primary text-on-primary text-label-sm"
                  >
                    重新登录
                  </button>
                ) : null}
                <button
                  type="button"
                  onClick={() => setNotice(null)}
                  className="text-label-sm opacity-80 hover:opacity-100"
                >
                  关闭
                </button>
              </div>
            </div>
          </div>
        ) : null}

        {/* 筛选条 */}
        <div className="px-xl py-md flex flex-wrap items-center justify-between gap-md shrink-0">
          <div className="flex flex-wrap items-center gap-xs">
            {STATUS_TABS.map((tab) => (
              <button
                key={tab.key}
                type="button"
                onClick={() => setStatusFilter(tab.key)}
                className={`px-md py-xs rounded-full border font-label text-label-sm transition-colors ${
                  statusFilter === tab.key
                    ? 'bg-primary text-on-primary border-primary'
                    : 'bg-surface text-on-surface-muted border-border-subtle hover:bg-surface-subtle'
                }`}
              >
                {tab.label}
              </button>
            ))}
          </div>
          <input
            type="text"
            value={searchText}
            onChange={(e) => setSearchText(e.target.value)}
            placeholder="按标题或文件名筛选"
            className="w-56 rounded border border-border-subtle bg-canvas-bg px-md py-xs text-body-sm text-on-surface placeholder:text-on-surface-muted focus:outline-none focus:border-primary focus:ring-2 focus:ring-primary/15"
          />
        </div>

        {/* 文档表格 */}
        <div className="flex-1 min-h-0 overflow-auto px-xl pb-xl">
          {!selectedKbId ? (
            <div className="h-full flex items-center justify-center text-body-md text-on-surface-muted">
              暂无选中的知识库
            </div>
          ) : loadingDocs && docs.length === 0 ? (
            <div className="h-40 flex items-center justify-center gap-sm text-body-sm text-on-surface-muted">
              <Loader2 className="w-4 h-4 animate-spin" aria-hidden="true" />
              <span>正在加载文档…</span>
            </div>
          ) : docs.length === 0 ? (
            <div className="h-52 rounded-md border border-dashed border-border-subtle bg-canvas-bg flex flex-col items-center justify-center gap-sm text-center p-xl">
              <Upload className="w-6 h-6 text-on-surface-muted" aria-hidden="true" />
              <div className="font-body text-body-md text-on-surface-muted">
                当前筛选下暂无文档。点击右上角「上传文档」导入运营规则或表格规范。
              </div>
              <div className="font-label text-label-sm text-on-surface-muted">
                入库后默认进入「已索引」状态，点击「发布」才会同步写入助手生效视图。
              </div>
            </div>
          ) : (
            <table className="w-full border-collapse text-left">
              <thead>
                <tr className="border-b border-border-subtle text-label-sm font-label text-on-surface-muted">
                  <th className="py-sm pr-md font-medium">文档</th>
                  <th className="py-sm px-md font-medium">状态</th>
                  <th className="py-sm px-md font-medium">切片数</th>
                  <th className="py-sm px-md font-medium">向量模型</th>
                  <th className="py-sm px-md font-medium">体积</th>
                  <th className="py-sm pl-md font-medium text-right">操作</th>
                </tr>
              </thead>
              <tbody>
                {docs.map((doc) => {
                  const badge = statusBadge(doc.status);
                  const isBusy = busyDocId === doc.doc_id;
                  return (
                    <tr
                      key={doc.doc_id}
                      className="border-b border-border-subtle/70 hover:bg-canvas-bg/70 transition-colors"
                    >
                      <td className="py-md pr-md max-w-[300px]">
                        <div className="flex items-start gap-sm min-w-0">
                          {docIcon(doc.file_ext)}
                          <div className="min-w-0">
                            <div className="font-headline text-headline-sm text-on-surface truncate">
                              {doc.title}
                            </div>
                            <div className="font-mono text-mono-sm text-on-surface-muted truncate">
                              {doc.filename}
                            </div>
                            {doc.status === 'failed' && doc.error_message ? (
                              <div className="mt-xs rounded bg-error-container border border-error-border px-xs py-[2px] font-label text-label-sm text-error break-words">
                                {doc.error_code ? `[${doc.error_code}] ` : ''}
                                {doc.error_message}
                              </div>
                            ) : null}
                          </div>
                        </div>
                      </td>
                      <td className="py-md px-md whitespace-nowrap">
                        <span
                          className={`inline-flex items-center px-sm py-[2px] rounded-full border font-label text-label-sm ${badge.className}`}
                        >
                          {badge.label}
                        </span>
                      </td>
                      <td className="py-md px-md font-mono text-mono-sm text-on-surface tabular-nums whitespace-nowrap">
                        {doc.chunk_count}
                      </td>
                      <td className="py-md px-md font-mono text-mono-sm text-on-surface-muted whitespace-nowrap">
                        {doc.embedding_model
                          ? `${doc.embedding_model} (${doc.embedding_dims ?? '?'}d)`
                          : '—'}
                      </td>
                      <td className="py-md px-md font-mono text-mono-sm text-on-surface-muted tabular-nums whitespace-nowrap">
                        {formatBytes(doc.size_bytes)}
                      </td>
                      <td className="py-md pl-md whitespace-nowrap text-right">
                        <div className="inline-flex items-center justify-end gap-xs">
                          {doc.chunk_count > 0 ? (
                            <button
                              type="button"
                              onClick={() => void openChunksDrawer(doc)}
                              className="inline-flex items-center gap-1 px-sm py-[3px] rounded border border-border-subtle bg-surface text-on-surface hover:bg-surface-subtle font-label text-label-sm"
                            >
                              <Eye className="w-3.5 h-3.5" aria-hidden="true" />
                              <span>切片</span>
                            </button>
                          ) : null}
                          {doc.status === 'indexed' || doc.status === 'disabled' ? (
                            <button
                              type="button"
                              disabled={isBusy}
                              onClick={() => void runDocAction(doc, 'publish')}
                              className="px-sm py-[3px] rounded bg-primary text-on-primary hover:bg-primary-hover disabled:opacity-50 font-label text-label-sm"
                            >
                              发布
                            </button>
                          ) : null}
                          {doc.status === 'published' ? (
                            <button
                              type="button"
                              disabled={isBusy}
                              onClick={() => void runDocAction(doc, 'disable')}
                              className="px-sm py-[3px] rounded border border-warning-border bg-warning-container text-on-warning-container hover:opacity-90 disabled:opacity-50 font-label text-label-sm"
                            >
                              下架
                            </button>
                          ) : null}
                          {doc.status === 'failed' ? (
                            <button
                              type="button"
                              disabled={isBusy}
                              onClick={() => void runDocAction(doc, 'retry')}
                              className="inline-flex items-center gap-1 px-sm py-[3px] rounded border border-primary/30 bg-primary-container text-on-primary-container disabled:opacity-50 font-label text-label-sm"
                            >
                              <RotateCcw className="w-3 h-3" aria-hidden="true" />
                              <span>重试</span>
                            </button>
                          ) : null}
                          {confirmDeleteDocId === doc.doc_id ? (
                            <div className="inline-flex items-center gap-xs">
                              <button
                                type="button"
                                disabled={isBusy}
                                onClick={() => void runDocAction(doc, 'delete')}
                                className="px-sm py-[3px] rounded bg-error text-on-error font-label text-label-sm"
                              >
                                确认删除
                              </button>
                              <button
                                type="button"
                                onClick={() => setConfirmDeleteDocId(null)}
                                className="px-xs py-[3px] rounded text-on-surface-muted font-label text-label-sm"
                              >
                                取消
                              </button>
                            </div>
                          ) : (
                            <button
                              type="button"
                              disabled={isBusy || doc.status === 'parsing'}
                              aria-label={`删除 ${doc.title}`}
                              onClick={() => setConfirmDeleteDocId(doc.doc_id)}
                              className="p-[5px] rounded text-on-surface-muted hover:text-error hover:bg-error-container/60 disabled:opacity-40"
                            >
                              <Trash2 className="w-3.5 h-3.5" aria-hidden="true" />
                            </button>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </div>
      </section>

      {/* 新建知识库弹窗 */}
      {createOpen ? (
        <div
          role="dialog"
          aria-modal="true"
          aria-labelledby="create-kb-title"
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/30 backdrop-blur-[1px] p-lg"
          onMouseDown={(e) => {
            if (e.target === e.currentTarget) setCreateOpen(false);
          }}
        >
          <div className="w-full max-w-[440px] bg-surface border border-border-subtle rounded-md shadow-xl overflow-hidden">
            <header className="px-xl py-md border-b border-border-subtle flex items-center justify-between">
              <h2 id="create-kb-title" className="m-0 font-headline text-headline-md text-on-surface">
                新建知识库
              </h2>
              <button
                type="button"
                aria-label="关闭弹窗"
                onClick={() => setCreateOpen(false)}
                className="p-xs rounded text-on-surface-muted hover:bg-surface-subtle"
              >
                <X className="w-4 h-4" aria-hidden="true" />
              </button>
            </header>
            <form onSubmit={(e) => void handleCreateKb(e)} className="p-xl flex flex-col gap-md">
              <div>
                <label
                  htmlFor="kb-name"
                  className="block font-label text-label-md text-on-surface mb-xs"
                >
                  名称
                </label>
                <input
                  id="kb-name"
                  type="text"
                  required
                  value={newKbName}
                  onChange={(e) => setNewKbName(e.target.value)}
                  placeholder="例如：运营口径与规则库"
                  className="w-full rounded border border-border-subtle bg-surface px-md py-sm text-body-sm focus:outline-none focus:border-primary focus:ring-2 focus:ring-primary/15"
                />
              </div>
              <div>
                <label
                  htmlFor="kb-desc"
                  className="block font-label text-label-md text-on-surface mb-xs"
                >
                  简介（可选）
                </label>
                <textarea
                  id="kb-desc"
                  rows={2}
                  value={newKbDesc}
                  onChange={(e) => setNewKbDesc(e.target.value)}
                  placeholder="说明收录的业务规则、指标规范或 SOP 范围"
                  className="w-full rounded border border-border-subtle bg-surface px-md py-sm text-body-sm focus:outline-none focus:border-primary focus:ring-2 focus:ring-primary/15"
                />
              </div>
              <div>
                <label
                  htmlFor="kb-roles"
                  className="block font-label text-label-md text-on-surface mb-xs"
                >
                  可见角色（逗号分隔，留空代表同租户全员）
                </label>
                <input
                  id="kb-roles"
                  type="text"
                  value={newKbRoles}
                  onChange={(e) => setNewKbRoles(e.target.value)}
                  placeholder="如：user,admin 或留空"
                  className="w-full rounded border border-border-subtle bg-surface px-md py-sm text-body-sm focus:outline-none focus:border-primary focus:ring-2 focus:ring-primary/15"
                />
              </div>
              <footer className="pt-sm border-t border-border-subtle flex justify-end gap-sm">
                <button
                  type="button"
                  onClick={() => setCreateOpen(false)}
                  className="px-lg py-xs rounded border border-border-subtle bg-surface text-on-surface font-label text-label-md"
                >
                  取消
                </button>
                <button
                  type="submit"
                  disabled={creating || !newKbName.trim()}
                  className="px-lg py-xs rounded bg-primary text-on-primary hover:bg-primary-hover disabled:opacity-50 font-label text-label-md"
                >
                  {creating ? '创建中…' : '创建知识库'}
                </button>
              </footer>
            </form>
          </div>
        </div>
      ) : null}

      {/* 编辑知识库弹窗 */}
      {editingKb ? (
        <div
          role="dialog"
          aria-modal="true"
          aria-labelledby="edit-kb-title"
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/30 backdrop-blur-[1px] p-lg"
          onMouseDown={(e) => {
            if (e.target === e.currentTarget) setEditingKb(null);
          }}
        >
          <div className="w-full max-w-[440px] bg-surface border border-border-subtle rounded-md shadow-xl overflow-hidden">
            <header className="px-xl py-md border-b border-border-subtle flex items-center justify-between">
              <h2 id="edit-kb-title" className="m-0 font-headline text-headline-md text-on-surface">
                编辑知识库
              </h2>
              <button
                type="button"
                aria-label="关闭弹窗"
                onClick={() => setEditingKb(null)}
                className="p-xs rounded text-on-surface-muted hover:bg-surface-subtle"
              >
                <X className="w-4 h-4" aria-hidden="true" />
              </button>
            </header>
            <form onSubmit={(e) => void handleUpdateKb(e)} className="p-xl flex flex-col gap-md">
              <div>
                <label
                  htmlFor="kb-edit-name"
                  className="block font-label text-label-md text-on-surface mb-xs"
                >
                  名称
                </label>
                <input
                  id="kb-edit-name"
                  type="text"
                  required
                  autoFocus
                  value={editKbName}
                  onChange={(e) => setEditKbName(e.target.value)}
                  placeholder="请输入知识库名称"
                  className="w-full rounded border border-border-subtle bg-surface px-md py-sm text-body-sm focus:outline-none focus:border-primary focus:ring-2 focus:ring-primary/15"
                />
              </div>
              <div>
                <label
                  htmlFor="kb-edit-desc"
                  className="block font-label text-label-md text-on-surface mb-xs"
                >
                  简介（可选）
                </label>
                <textarea
                  id="kb-edit-desc"
                  rows={2}
                  value={editKbDesc}
                  onChange={(e) => setEditKbDesc(e.target.value)}
                  placeholder="说明收录的文档范围"
                  className="w-full rounded border border-border-subtle bg-surface px-md py-sm text-body-sm focus:outline-none focus:border-primary focus:ring-2 focus:ring-primary/15"
                />
              </div>
              <footer className="pt-sm border-t border-border-subtle flex justify-end gap-sm">
                <button
                  type="button"
                  onClick={() => setEditingKb(null)}
                  className="px-lg py-xs rounded border border-border-subtle bg-surface text-on-surface font-label text-label-md"
                >
                  取消
                </button>
                <button
                  type="submit"
                  disabled={savingEdit || !editKbName.trim()}
                  className="px-lg py-xs rounded bg-primary text-on-primary hover:bg-primary-hover disabled:opacity-50 font-label text-label-md"
                >
                  {savingEdit ? '保存中…' : '保存修改'}
                </button>
              </footer>
            </form>
          </div>
        </div>
      ) : null}

      {/* 切片查看抽屉 */}
      {chunksDoc ? (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="文档切片预览"
          className="fixed inset-0 z-50 flex justify-end bg-black/25 backdrop-blur-[1px]"
          onMouseDown={(e) => {
            if (e.target === e.currentTarget) setChunksDoc(null);
          }}
        >
          <div className="w-full max-w-[640px] h-full bg-surface border-l border-border-subtle shadow-xl flex flex-col">
            <header className="px-xl py-md border-b border-border-subtle flex items-center justify-between gap-md shrink-0">
              <div className="min-w-0">
                <h2 className="m-0 font-headline text-headline-md text-on-surface truncate">
                  切片列表 · {chunksDoc.title}
                </h2>
                <p className="m-0 mt-xs font-label text-label-sm text-on-surface-muted tabular-nums">
                  共 {chunksTotal} 个切片 · 当前展示 {chunks.length} 条
                </p>
              </div>
              <button
                type="button"
                aria-label="关闭切片面板"
                onClick={() => setChunksDoc(null)}
                className="p-xs rounded text-on-surface-muted hover:bg-surface-subtle"
              >
                <X className="w-5 h-5" aria-hidden="true" />
              </button>
            </header>

            <div className="flex-1 min-h-0 overflow-y-auto p-xl flex flex-col gap-md">
              {chunksLoading ? (
                <div className="py-2xl flex items-center justify-center gap-sm text-on-surface-muted">
                  <Loader2 className="w-4 h-4 animate-spin" aria-hidden="true" />
                  <span>加载切片中…</span>
                </div>
              ) : chunks.length === 0 ? (
                <div className="py-2xl text-center text-on-surface-muted">暂无切片</div>
              ) : (
                chunks.map((chunk) => (
                  <article
                    key={chunk.chunk_id}
                    className="rounded-md border border-border-subtle bg-canvas-bg p-md flex flex-col gap-xs"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-sm">
                      <div className="flex items-center gap-xs min-w-0">
                        <span className="px-xs py-[1px] rounded-sm bg-primary-container text-on-primary-container font-mono text-mono-sm tabular-nums">
                          #{chunk.chunk_index + 1}
                        </span>
                        <span className="font-label text-label-sm text-on-surface-muted truncate">
                          {chunk.source || chunk.title}
                        </span>
                      </div>
                      <span className="font-mono text-mono-sm text-on-surface-muted tabular-nums">
                        {chunk.char_count} 字
                      </span>
                    </div>
                    <pre className="m-0 p-sm rounded bg-surface border border-border-subtle font-body text-body-sm text-on-surface whitespace-pre-wrap break-words leading-relaxed">
                      {chunk.content}
                    </pre>
                  </article>
                ))
              )}
            </div>
          </div>
        </div>
      ) : null}
    </div>
  );
}
