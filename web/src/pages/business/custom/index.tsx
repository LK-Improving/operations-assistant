import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertCircle,
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  Check,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Columns3,
  Edit3,
  Eye,
  FileSpreadsheet,
  Loader2,
  MessageSquarePlus,
  RefreshCw,
  RotateCcw,
  Search,
  Sparkles,
  Table2,
  Trash2,
  Upload,
  X,
} from 'lucide-react';
import { useWorkbench } from '@/context/WorkbenchContext';
import {
  deleteDataset,
  fetchDatasetFacets,
  listDatasets,
  queryDatasetBrowser,
  seedEcommerceDataset,
  updateDataset,
  type ApiClientOptions,
} from '@/services/api';
import type {
  AttachmentRef,
  DatasetColumnMeta,
  DatasetFacetOption,
  DatasetQueryResponse,
} from '@/types/protocol';
import {
  buildCustomTableSchema,
  formatBusinessCellValue,
  getFriendlyTableName,
  isCoreBusinessDataset,
  type SearchFieldConfig,
} from '../config';
import {
  buildDatasetFilters,
  countActiveSearchFields,
  type DateRangeFieldValue,
  type RangeFieldValue,
  type SearchFormValues,
} from '../filterBuilder';
import { ImportTableModal } from '../components/ImportTableModal';
import { RecordDetailDrawer } from '../components/RecordDetailDrawer';

const DEFAULT_VISIBLE_COLS_LIMIT = 10;

function extractMetaColumns(ref: AttachmentRef): DatasetColumnMeta[] {
  const rawSheets = ref.metadata?.sheets;
  if (Array.isArray(rawSheets) && rawSheets[0] && typeof rawSheets[0] === 'object') {
    const first = rawSheets[0] as { columns_schema?: unknown };
    if (Array.isArray(first.columns_schema)) {
      return first.columns_schema as DatasetColumnMeta[];
    }
  }
  if (Array.isArray(ref.metadata?.columns_schema)) {
    return ref.metadata.columns_schema as DatasetColumnMeta[];
  }
  if (Array.isArray(ref.metadata?.columns_preview)) {
    return (ref.metadata.columns_preview as unknown[]).map((name) => ({
      name: String(name),
      type: 'VARCHAR',
    }));
  }
  return [];
}

function formatUploadDate(createdAt?: string | number): string {
  if (!createdAt) return '';
  const ts = typeof createdAt === 'number' ? createdAt * 1000 : Date.parse(String(createdAt));
  if (!Number.isFinite(ts)) return '';
  const d = new Date(ts);
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

export default function CustomTablesManagementPage() {
  const { connection, goToLogin, mountAttachmentsToNewSession } = useWorkbench();
  const apiOpts = useMemo<ApiClientOptions>(
    () => ({ apiBase: connection.apiBase, token: connection.token }),
    [connection.apiBase, connection.token],
  );

  // 列表状态
  const [allDatasets, setAllDatasets] = useState<AttachmentRef[]>([]);
  const [listSearch, setListSearch] = useState('');
  const [loadingList, setLoadingList] = useState(true);
  const [selectedId, setSelectedId] = useState('');
  const [notice, setNotice] = useState<{ tone: 'ok' | 'error'; text: string } | null>(null);

  // 导入 / 编辑 / 初始化
  const [importOpen, setImportOpen] = useState(false);
  const [seeding, setSeeding] = useState(false);
  const [editingRef, setEditingRef] = useState<AttachmentRef | null>(null);
  const [editGroup, setEditGroup] = useState('');
  const [editDesc, setEditDesc] = useState('');
  const [savingEdit, setSavingEdit] = useState(false);

  // 当前表的字段查询与展示状态
  const [activeSheet, setActiveSheet] = useState('');
  const [facets, setFacets] = useState<Record<string, DatasetFacetOption[]>>({});
  const [schemaCols, setSchemaCols] = useState<DatasetColumnMeta[]>([]);
  const [formValues, setFormValues] = useState<SearchFormValues>({});
  const [appliedValues, setAppliedValues] = useState<SearchFormValues>({});
  const [showMoreFilters, setShowMoreFilters] = useState(false);
  const [visibleColNames, setVisibleColNames] = useState<string[]>([]);
  const [colPickerOpen, setColPickerOpen] = useState(false);

  // 分页、排序、查询结果、详情抽屉
  const [sortBy, setSortBy] = useState('');
  const [sortDir, setSortDir] = useState<'asc' | 'desc'>('asc');
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [queryRes, setQueryRes] = useState<DatasetQueryResponse | null>(null);
  const [loadingRows, setLoadingRows] = useState(false);
  const [detailRow, setDetailRow] = useState<Record<string, unknown> | null>(null);

  const loadList = useCallback(async () => {
    if (!apiOpts.token.trim()) return;
    setLoadingList(true);
    try {
      const res = await listDatasets(apiOpts);
      setAllDatasets(res.datasets);
    } catch (err) {
      setNotice({
        tone: 'error',
        text: err instanceof Error ? err.message : '加载自定义数据表清单失败。',
      });
    } finally {
      setLoadingList(false);
    }
  }, [apiOpts]);

  useEffect(() => {
    void loadList();
  }, [loadList]);

  const customDatasets = useMemo(() => {
    const nonCore = allDatasets.filter((d) => !isCoreBusinessDataset(d));
    const q = listSearch.trim().toLowerCase();
    if (!q) return nonCore;
    return nonCore.filter((d) => {
      const name = getFriendlyTableName(d).toLowerCase();
      const desc = String(d.metadata?.description ?? '').toLowerCase();
      const grp = String(d.metadata?.dataset_group ?? '').toLowerCase();
      const cols = ((d.metadata?.columns_preview as string[] | undefined) ?? [])
        .join(' ')
        .toLowerCase();
      return name.includes(q) || desc.includes(q) || grp.includes(q) || cols.includes(q);
    });
  }, [allDatasets, listSearch]);

  const missingCoreCount = useMemo(() => {
    const present = allDatasets.filter(isCoreBusinessDataset).length;
    return Math.max(0, 5 - present);
  }, [allDatasets]);

  useEffect(() => {
    setSelectedId((prev) => {
      if (prev && customDatasets.some((d) => d.attachment_id === prev)) return prev;
      return customDatasets[0]?.attachment_id ?? '';
    });
  }, [customDatasets]);

  const selectedRef = useMemo(
    () => customDatasets.find((d) => d.attachment_id === selectedId) ?? null,
    [customDatasets, selectedId],
  );

  // 切表时重置查询条件、排序、分页和列配置
  useEffect(() => {
    setActiveSheet('');
    setFormValues({});
    setAppliedValues({});
    setShowMoreFilters(false);
    setSortBy('');
    setSortDir('asc');
    setPage(1);
    setColPickerOpen(false);
    setDetailRow(null);
    setFacets({});
    if (selectedRef) {
      const metaCols = extractMetaColumns(selectedRef);
      setSchemaCols(metaCols);
      setVisibleColNames(
        metaCols.length > DEFAULT_VISIBLE_COLS_LIMIT
          ? metaCols.slice(0, DEFAULT_VISIBLE_COLS_LIMIT).map((c) => c.name)
          : metaCols.map((c) => c.name),
      );
    } else {
      setSchemaCols([]);
      setVisibleColNames([]);
    }
  }, [selectedRef]);

  // 自动获取该表分类列的下拉选项与权威列结构
  useEffect(() => {
    if (!selectedRef || !apiOpts.token.trim()) return;
    let cancelled = false;
    fetchDatasetFacets(apiOpts, selectedRef.attachment_id, {
      sheet: activeSheet || undefined,
      max_values: 30,
    })
      .then((res) => {
        if (cancelled) return;
        setFacets(res.facets);
        if (res.table_columns.length > 0) {
          setSchemaCols(res.table_columns);
          setVisibleColNames((prev) => {
            const validPrev = prev.filter((name) =>
              res.table_columns.some((c) => c.name === name),
            );
            if (validPrev.length > 0) return validPrev;
            return res.table_columns.length > DEFAULT_VISIBLE_COLS_LIMIT
              ? res.table_columns.slice(0, DEFAULT_VISIBLE_COLS_LIMIT).map((c) => c.name)
              : res.table_columns.map((c) => c.name);
          });
        }
      })
      .catch(() => {
        // 枚举自动识别失败时仍保留全字段文本/区间查询
      });
    return () => {
      cancelled = true;
    };
  }, [activeSheet, apiOpts, selectedRef]);

  const dynamicSchema = useMemo(
    () => buildCustomTableSchema(schemaCols, facets),
    [facets, schemaCols],
  );

  const colTypeMap = useMemo(() => {
    const map: Record<string, string> = {};
    for (const c of schemaCols) map[c.name] = c.type;
    return map;
  }, [schemaCols]);

  const searchFieldsRef = useRef(dynamicSchema.searchFields);
  searchFieldsRef.current = dynamicSchema.searchFields;
  const colTypeMapRef = useRef(colTypeMap);
  colTypeMapRef.current = colTypeMap;
  const schemaColsLenRef = useRef(schemaCols.length);
  schemaColsLenRef.current = schemaCols.length;

  const runQuery = useCallback(async () => {
    if (!selectedRef || !apiOpts.token.trim()) {
      setQueryRes(null);
      return;
    }
    setLoadingRows(true);
    try {
      const filters = buildDatasetFilters(
        searchFieldsRef.current,
        appliedValues,
        colTypeMapRef.current,
      );
      const res = await queryDatasetBrowser(apiOpts, selectedRef.attachment_id, {
        sheet: activeSheet || undefined,
        page,
        page_size: pageSize,
        sort_by: sortBy || undefined,
        sort_dir: sortDir,
        filters,
      });
      setQueryRes(res);
      if (res.table_columns.length > 0 && schemaColsLenRef.current === 0) {
        setSchemaCols(res.table_columns);
      }
    } catch (err) {
      setNotice({
        tone: 'error',
        text: err instanceof Error ? err.message : '查询表格数据失败，请检查查询条件。',
      });
    } finally {
      setLoadingRows(false);
    }
  }, [activeSheet, apiOpts, appliedValues, page, pageSize, selectedRef, sortBy, sortDir]);

  useEffect(() => {
    if (selectedRef) {
      void runQuery();
    }
  }, [runQuery, selectedRef]);

  async function handleSeedCore() {
    if (!apiOpts.token.trim()) {
      goToLogin();
      return;
    }
    setSeeding(true);
    setNotice(null);
    try {
      const res = await seedEcommerceDataset(apiOpts);
      setNotice({
        tone: 'ok',
        text:
          res.created_count > 0
            ? `已初始化 ${res.created_count} 个标准业务模块数据，可在左侧「业务管理」目录直接查看。`
            : '5 个标准业务模块数据均已就绪。',
      });
      await loadList();
    } catch (err) {
      setNotice({
        tone: 'error',
        text: err instanceof Error ? err.message : '初始化示例数据失败。',
      });
    } finally {
      setSeeding(false);
    }
  }

  async function handleDeleteTable(ref: AttachmentRef) {
    const title = getFriendlyTableName(ref);
    if (!window.confirm(`确定删除数据表「${title}」吗？删除后无法恢复。`)) return;
    try {
      await deleteDataset(apiOpts, ref.attachment_id);
      setNotice({ tone: 'ok', text: `已删除「${title}」。` });
      await loadList();
    } catch (err) {
      setNotice({ tone: 'error', text: err instanceof Error ? err.message : '删除失败。' });
    }
  }

  async function handleSaveEdit(e: React.FormEvent) {
    e.preventDefault();
    if (!editingRef) return;
    setSavingEdit(true);
    try {
      await updateDataset(apiOpts, editingRef.attachment_id, {
        dataset_group: editGroup.trim(),
        description: editDesc.trim(),
      });
      setEditingRef(null);
      setNotice({ tone: 'ok', text: '业务说明已更新。' });
      await loadList();
    } catch (err) {
      setNotice({ tone: 'error', text: err instanceof Error ? err.message : '更新失败。' });
    } finally {
      setSavingEdit(false);
    }
  }

  function handleSearchSubmit(e: React.FormEvent) {
    e.preventDefault();
    setNotice(null);
    setAppliedValues({ ...formValues });
    setPage(1);
  }

  function handleReset() {
    setNotice(null);
    setFormValues({});
    setAppliedValues({});
    setPage(1);
  }

  function toggleSort(colName: string) {
    if (sortBy === colName) {
      if (sortDir === 'desc') setSortDir('asc');
      else {
        setSortBy('');
        setSortDir('asc');
      }
    } else {
      setSortBy(colName);
      setSortDir('desc');
    }
    setPage(1);
  }

  const primaryFields = useMemo(
    () => dynamicSchema.searchFields.filter((f) => f.primary),
    [dynamicSchema.searchFields],
  );
  const secondaryFields = useMemo(
    () => dynamicSchema.searchFields.filter((f) => !f.primary),
    [dynamicSchema.searchFields],
  );
  const visibleFields = showMoreFilters ? dynamicSchema.searchFields : primaryFields;
  const activeFilterCount = useMemo(
    () => countActiveSearchFields(dynamicSchema.searchFields, appliedValues),
    [appliedValues, dynamicSchema.searchFields],
  );

  const displayedColumns = useMemo(() => {
    if (visibleColNames.length === 0) return dynamicSchema.columns;
    const set = new Set(visibleColNames);
    const filtered = dynamicSchema.columns.filter((c) => c.column && set.has(c.column));
    return filtered.length > 0 ? filtered : dynamicSchema.columns;
  }, [dynamicSchema.columns, visibleColNames]);

  const totalFiltered = queryRes?.total_filtered_rows ?? 0;
  const totalPages = Math.max(1, Math.ceil(totalFiltered / pageSize));
  const rangeStart = totalFiltered === 0 ? 0 : (page - 1) * pageSize + 1;
  const rangeEnd = Math.min(totalFiltered, page * pageSize);

  function renderFieldControl(field: SearchFieldConfig) {
    if (field.type === 'select') {
      const val = typeof formValues[field.key] === 'string' ? (formValues[field.key] as string) : '';
      return (
        <select
          id={`custom-field-${field.key}`}
          value={val}
          onChange={(e) => setFormValues((prev) => ({ ...prev, [field.key]: e.target.value }))}
          className="w-full h-[36px] px-sm rounded border border-border-subtle bg-surface text-body-sm text-on-surface focus:outline-none focus:border-primary"
        >
          <option value="">全部{field.label}</option>
          {(field.options ?? []).map((opt) => (
            <option key={opt.value} value={opt.value}>
              {opt.label}
              {typeof opt.count === 'number' ? ` (${opt.count.toLocaleString('zh-CN')})` : ''}
            </option>
          ))}
        </select>
      );
    }

    if (field.type === 'dateRange') {
      const cur = (formValues[field.key] as DateRangeFieldValue | undefined) ?? {};
      return (
        <div className="flex items-center gap-xs">
          <input
            aria-label={`${field.label}开始日期`}
            type="date"
            value={cur.start ?? ''}
            onChange={(e) =>
              setFormValues((prev) => ({
                ...prev,
                [field.key]: { ...cur, start: e.target.value },
              }))
            }
            className="flex-1 min-w-0 h-[36px] px-xs rounded border border-border-subtle bg-surface text-body-sm"
          />
          <span className="text-on-surface-muted text-label-sm shrink-0">至</span>
          <input
            aria-label={`${field.label}结束日期`}
            type="date"
            value={cur.end ?? ''}
            onChange={(e) =>
              setFormValues((prev) => ({
                ...prev,
                [field.key]: { ...cur, end: e.target.value },
              }))
            }
            className="flex-1 min-w-0 h-[36px] px-xs rounded border border-border-subtle bg-surface text-body-sm"
          />
        </div>
      );
    }

    if (field.type === 'numberRange') {
      const cur = (formValues[field.key] as RangeFieldValue | undefined) ?? {};
      return (
        <div className="flex items-center gap-xs">
          <input
            aria-label={`最小${field.label}`}
            type="number"
            step="any"
            value={cur.min ?? ''}
            onChange={(e) =>
              setFormValues((prev) => ({
                ...prev,
                [field.key]: { ...cur, min: e.target.value },
              }))
            }
            placeholder={`最低${field.unit ? `(${field.unit})` : ''}`}
            className="flex-1 min-w-0 h-[36px] px-sm rounded border border-border-subtle bg-surface text-body-sm"
          />
          <span className="text-on-surface-muted text-label-sm shrink-0">~</span>
          <input
            aria-label={`最大${field.label}`}
            type="number"
            step="any"
            value={cur.max ?? ''}
            onChange={(e) =>
              setFormValues((prev) => ({
                ...prev,
                [field.key]: { ...cur, max: e.target.value },
              }))
            }
            placeholder={`最高${field.unit ? `(${field.unit})` : ''}`}
            className="flex-1 min-w-0 h-[36px] px-sm rounded border border-border-subtle bg-surface text-body-sm"
          />
        </div>
      );
    }

    const val = typeof formValues[field.key] === 'string' ? (formValues[field.key] as string) : '';
    return (
      <input
        id={`custom-field-${field.key}`}
        type="text"
        value={val}
        onChange={(e) => setFormValues((prev) => ({ ...prev, [field.key]: e.target.value }))}
        placeholder={field.placeholder ?? `输入${field.label}关键词`}
        className="w-full h-[36px] px-md rounded border border-border-subtle bg-surface text-body-sm placeholder:text-on-surface-muted/70 focus:outline-none focus:border-primary"
      />
    );
  }

  return (
    <div className="flex-1 min-h-0 flex flex-col overflow-hidden bg-canvas-bg">
      {/* 顶部栏 */}
      <div className="px-2xl py-lg bg-surface border-b border-border-subtle flex flex-wrap items-center justify-between gap-md shrink-0">
        <div className="flex items-center gap-md min-w-0">
          <div className="w-9 h-9 rounded-md bg-primary-container text-primary flex items-center justify-center shrink-0">
            <Table2 className="w-5 h-5" aria-hidden="true" />
          </div>
          <div>
            <h1 className="m-0 font-headline text-headline-lg text-on-surface leading-tight">
              自定义数据表
            </h1>
            <p className="m-0 mt-[2px] font-body text-body-sm text-on-surface-muted">
              集中查看与检索团队自行上传的 Excel / CSV 台账，系统自动按表格字段名称生成筛选表单。
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-sm">
          {missingCoreCount > 0 ? (
            <button
              type="button"
              disabled={seeding}
              onClick={() => void handleSeedCore()}
              className="inline-flex items-center gap-xs px-md py-sm rounded border border-border-subtle bg-surface hover:bg-surface-subtle text-on-surface font-label text-label-md disabled:opacity-55"
            >
              {seeding ? (
                <Loader2 className="w-4 h-4 animate-spin" aria-hidden="true" />
              ) : (
                <Sparkles className="w-4 h-4 text-primary" aria-hidden="true" />
              )}
              <span>初始化标准业务数据</span>
            </button>
          ) : null}

          <button
            type="button"
            onClick={() => setImportOpen(true)}
            className="inline-flex items-center gap-xs px-md py-sm rounded border border-border-subtle bg-surface hover:bg-surface-subtle text-on-surface font-label text-label-md"
          >
            <Upload className="w-4 h-4" aria-hidden="true" />
            <span>导入新数据表</span>
          </button>

          {selectedRef ? (
            <button
              type="button"
              onClick={() => mountAttachmentsToNewSession([selectedRef])}
              className="inline-flex items-center gap-xs px-md py-sm rounded bg-primary text-on-primary hover:bg-primary-hover font-label text-label-md"
            >
              <MessageSquarePlus className="w-4 h-4" aria-hidden="true" />
              <span>AI 助手分析</span>
            </button>
          ) : null}
        </div>
      </div>

      {notice ? (
        <div
          className={`mx-2xl mt-md px-md py-sm rounded border flex items-center justify-between gap-sm font-body text-body-sm shrink-0 ${
            notice.tone === 'ok'
              ? 'bg-success-container text-on-success-container border-success/25'
              : 'bg-error-container text-error border-error-border'
          }`}
        >
          <span className="inline-flex items-center gap-xs">
            <AlertCircle className="w-4 h-4 shrink-0" aria-hidden="true" />
            {notice.text}
          </span>
          <button
            type="button"
            onClick={() => setNotice(null)}
            aria-label="关闭提示"
            className="p-1 rounded hover:bg-black/5"
          >
            <X className="w-3.5 h-3.5" aria-hidden="true" />
          </button>
        </div>
      ) : null}

      {/* 主体左右布局：左侧台账目录 + 右侧字段名称查询与列表 */}
      <div className="flex-1 min-h-0 flex overflow-hidden p-lg gap-lg">
        <aside className="w-[270px] min-w-[240px] bg-surface border border-border-subtle rounded-md shadow-sm flex flex-col overflow-hidden shrink-0">
          <div className="p-md border-b border-border-subtle">
            <div className="relative">
              <Search className="w-4 h-4 text-on-surface-muted absolute left-2.5 top-2.5" />
              <input
                type="text"
                value={listSearch}
                onChange={(e) => setListSearch(e.target.value)}
                placeholder="搜索表格名称或说明…"
                className="w-full pl-8 pr-sm py-xs rounded border border-border-subtle bg-canvas-bg text-body-sm focus:outline-none focus:border-primary"
              />
            </div>
          </div>

          <div className="flex-1 min-h-0 overflow-y-auto p-sm flex flex-col gap-xs">
            {loadingList ? (
              <div className="py-xl text-center text-body-sm text-on-surface-muted">
                <Loader2 className="w-4 h-4 animate-spin inline mr-xs" />
                加载中…
              </div>
            ) : customDatasets.length === 0 ? (
              <div className="py-xl px-md text-center text-body-sm text-on-surface-muted">
                暂无自定义数据表。点击右上角「导入新数据表」即可上传 Excel 或 CSV 业务台账。
              </div>
            ) : (
              customDatasets.map((ref) => {
                const selected = ref.attachment_id === selectedId;
                const title = getFriendlyTableName(ref);
                const rowCount =
                  typeof ref.metadata?.row_count === 'number' ? ref.metadata.row_count : undefined;
                const desc =
                  typeof ref.metadata?.description === 'string'
                    ? ref.metadata.description.trim()
                    : '';
                const grp =
                  typeof ref.metadata?.dataset_group === 'string'
                    ? ref.metadata.dataset_group.trim()
                    : '';
                const dateLabel = formatUploadDate(ref.created_at);

                return (
                  <div
                    key={ref.attachment_id}
                    onClick={() => setSelectedId(ref.attachment_id)}
                    className={`p-sm rounded border cursor-pointer transition-colors ${
                      selected
                        ? 'bg-primary-container/60 border-primary/40'
                        : 'bg-surface border-border-subtle hover:bg-surface-subtle/60'
                    }`}
                  >
                    <div className="flex items-start justify-between gap-xs">
                      <div className="inline-flex items-center gap-xs min-w-0">
                        <FileSpreadsheet className="w-4 h-4 text-primary shrink-0" />
                        <span
                          className="font-label text-label-md text-on-surface truncate"
                          title={title}
                        >
                          {title}
                        </span>
                      </div>
                      <span className="inline-flex items-center gap-1 shrink-0">
                        <button
                          type="button"
                          aria-label={`编辑 ${title}`}
                          onClick={(e) => {
                            e.stopPropagation();
                            setEditingRef(ref);
                            setEditGroup(grp);
                            setEditDesc(desc);
                          }}
                          className="p-0.5 rounded text-on-surface-muted hover:text-on-surface hover:bg-black/5"
                        >
                          <Edit3 className="w-3.5 h-3.5" />
                        </button>
                        <button
                          type="button"
                          aria-label={`删除 ${title}`}
                          onClick={(e) => {
                            e.stopPropagation();
                            void handleDeleteTable(ref);
                          }}
                          className="p-0.5 rounded text-on-surface-muted hover:text-error hover:bg-error-container"
                        >
                          <Trash2 className="w-3.5 h-3.5" />
                        </button>
                      </span>
                    </div>

                    {desc ? (
                      <div className="mt-xs text-[12px] text-on-surface-muted line-clamp-2">
                        {desc}
                      </div>
                    ) : null}

                    <div className="mt-xs flex items-center justify-between gap-xs text-[11px] text-on-surface-muted">
                      <span className="tabular-nums">
                        {rowCount !== undefined ? `${rowCount.toLocaleString('zh-CN')} 条记录` : '—'}
                        {grp ? ` · ${grp}` : ''}
                      </span>
                      {dateLabel ? <span className="font-mono">{dateLabel}</span> : null}
                    </div>
                  </div>
                );
              })
            )}
          </div>
        </aside>

        {/* 右侧：字段名称查询 + 业务表格 */}
        <div className="flex-1 min-w-0 flex flex-col gap-md overflow-hidden">
          {!selectedRef ? (
            <div className="flex-1 bg-surface border border-border-subtle rounded-md flex flex-col items-center justify-center gap-md text-center p-2xl">
              <FileSpreadsheet className="w-10 h-10 text-primary/70" aria-hidden="true" />
              <div>
                <h2 className="m-0 font-headline text-headline-md text-on-surface">
                  暂无选中的自定义数据表
                </h2>
                <p className="m-0 mt-xs font-body text-body-sm text-on-surface-muted">
                  点击「导入新数据表」上传 Excel / CSV 台账，或在左侧已有表格中选择查看。
                </p>
              </div>
              <button
                type="button"
                onClick={() => setImportOpen(true)}
                className="inline-flex items-center gap-xs px-lg py-sm rounded bg-primary text-on-primary hover:bg-primary-hover font-label text-label-md"
              >
                <Upload className="w-4 h-4" />
                <span>导入新数据表</span>
              </button>
            </div>
          ) : (
            <>
              {/* 字段名称查询表单 */}
              <form
                onSubmit={handleSearchSubmit}
                className="bg-surface border border-border-subtle rounded-md shadow-sm px-lg py-md shrink-0"
              >
                <div className="mb-sm flex flex-wrap items-center justify-between gap-sm">
                  <div className="flex items-center gap-sm flex-wrap">
                    <h2 className="m-0 font-headline text-headline-md text-on-surface">
                      {getFriendlyTableName(selectedRef)}
                    </h2>
                    {queryRes && queryRes.sheet_names.length > 1 ? (
                      <select
                        aria-label="切换工作表"
                        value={activeSheet || queryRes.sheet_name || ''}
                        onChange={(e) => {
                          setActiveSheet(e.target.value);
                          setFormValues({});
                          setAppliedValues({});
                          setPage(1);
                        }}
                        className="px-sm py-[3px] rounded border border-border-subtle bg-canvas-bg text-label-md text-on-surface"
                      >
                        {queryRes.sheet_names.map((sn) => (
                          <option key={sn} value={sn}>
                            工作表：{sn}
                          </option>
                        ))}
                      </select>
                    ) : null}
                  </div>
                  <span className="font-body text-body-sm text-on-surface-muted">
                    按字段名称输入条件查询
                  </span>
                </div>

                {visibleFields.length > 0 ? (
                  <div
                    className={`grid grid-cols-1 md:grid-cols-2 xl:grid-cols-4 gap-x-lg gap-y-md ${
                      showMoreFilters && visibleFields.length > 8
                        ? 'max-h-[240px] overflow-y-auto pr-xs'
                        : ''
                    }`}
                  >
                    {visibleFields.map((field) => (
                      <div key={field.key} className="flex flex-col gap-xs min-w-0">
                        <label
                          htmlFor={`custom-field-${field.key}`}
                          className="font-label text-label-sm text-on-surface-muted truncate"
                          title={field.label}
                        >
                          {field.label}
                          {field.unit ? `（${field.unit}）` : ''}
                        </label>
                        {renderFieldControl(field)}
                      </div>
                    ))}
                  </div>
                ) : null}

                <div className="mt-md pt-sm border-t border-border-subtle/70 flex flex-wrap items-center justify-between gap-sm">
                  <div className="flex items-center gap-sm">
                    {secondaryFields.length > 0 ? (
                      <button
                        type="button"
                        onClick={() => setShowMoreFilters((p) => !p)}
                        className="inline-flex items-center gap-1 px-sm py-xs rounded text-label-md text-primary hover:bg-primary-container/60"
                      >
                        <span>
                          {showMoreFilters
                            ? '收起更多字段'
                            : `展开更多字段（+${secondaryFields.length}）`}
                        </span>
                        <ChevronDown
                          className={`w-3.5 h-3.5 transition-transform ${
                            showMoreFilters ? 'rotate-180' : ''
                          }`}
                        />
                      </button>
                    ) : null}
                    {activeFilterCount > 0 ? (
                      <span className="font-body text-body-sm text-on-surface-muted">
                        已筛选 <strong className="text-on-surface">{activeFilterCount}</strong> 项
                      </span>
                    ) : null}
                  </div>

                  <div className="flex items-center gap-sm">
                    <button
                      type="button"
                      onClick={handleReset}
                      className="inline-flex items-center gap-xs px-md py-xs rounded border border-border-subtle bg-surface hover:bg-surface-subtle text-on-surface font-label text-label-md"
                    >
                      <RotateCcw className="w-3.5 h-3.5" />
                      <span>重置</span>
                    </button>
                    <button
                      type="submit"
                      disabled={loadingRows}
                      className="inline-flex items-center gap-xs px-lg py-xs rounded bg-primary text-on-primary hover:bg-primary-hover font-label text-label-md disabled:opacity-55"
                    >
                      {loadingRows ? (
                        <Loader2 className="w-3.5 h-3.5 animate-spin" />
                      ) : (
                        <Search className="w-3.5 h-3.5" />
                      )}
                      <span>查询</span>
                    </button>
                  </div>
                </div>
              </form>

              {/* 数据列表卡片 */}
              <section className="flex-1 min-h-0 bg-surface border border-border-subtle rounded-md shadow-sm flex flex-col overflow-hidden">
                <div className="px-lg py-sm border-b border-border-subtle flex flex-wrap items-center justify-between gap-sm shrink-0">
                  <span className="font-body text-body-sm text-on-surface-muted tabular-nums">
                    命中 <strong className="text-on-surface">{totalFiltered.toLocaleString('zh-CN')}</strong>{' '}
                    / 共 {(queryRes?.total_table_rows ?? 0).toLocaleString('zh-CN')} 条记录
                  </span>

                  <div className="flex items-center gap-sm relative">
                    {dynamicSchema.columns.length > 1 ? (
                      <div className="relative">
                        <button
                          type="button"
                          onClick={() => setColPickerOpen((p) => !p)}
                          className="inline-flex items-center gap-1 px-sm py-xs rounded border border-border-subtle bg-surface hover:bg-surface-subtle text-label-sm text-on-surface"
                        >
                          <Columns3 className="w-3.5 h-3.5" />
                          <span>
                            显示列 ({displayedColumns.length}/{dynamicSchema.columns.length})
                          </span>
                        </button>
                        {colPickerOpen ? (
                          <div className="absolute right-0 top-full mt-xs w-[240px] max-h-[300px] overflow-y-auto rounded-md border border-border-subtle bg-surface shadow-lg p-sm z-30">
                            <div className="pb-xs mb-xs border-b border-border-subtle flex items-center justify-between text-label-sm">
                              <span className="text-on-surface-muted">选择展示字段</span>
                              <button
                                type="button"
                                onClick={() =>
                                  setVisibleColNames(
                                    dynamicSchema.columns
                                      .map((c) => c.column)
                                      .filter((c): c is string => Boolean(c)),
                                  )
                                }
                                className="text-primary hover:underline bg-transparent border-0 p-0 cursor-pointer"
                              >
                                全选
                              </button>
                            </div>
                            <div className="flex flex-col gap-1">
                              {dynamicSchema.columns.map((col) => {
                                const name = col.column ?? col.key;
                                const checked = visibleColNames.includes(name);
                                return (
                                  <button
                                    key={name}
                                    type="button"
                                    onClick={() =>
                                      setVisibleColNames((prev) =>
                                        prev.includes(name)
                                          ? prev.length > 1
                                            ? prev.filter((item) => item !== name)
                                            : prev
                                          : [...prev, name],
                                      )
                                    }
                                    className="w-full flex items-center gap-sm px-xs py-1 rounded hover:bg-surface-subtle text-left text-body-sm"
                                  >
                                    <span
                                      className={`w-4 h-4 rounded border flex items-center justify-center shrink-0 ${
                                        checked
                                          ? 'bg-primary border-primary text-on-primary'
                                          : 'border-outline/60 bg-surface'
                                      }`}
                                    >
                                      {checked ? <Check className="w-3 h-3" /> : null}
                                    </span>
                                    <span className="truncate">{col.label}</span>
                                  </button>
                                );
                              })}
                            </div>
                          </div>
                        ) : null}
                      </div>
                    ) : null}

                    <button
                      type="button"
                      onClick={() => void runQuery()}
                      disabled={loadingRows}
                      className="inline-flex items-center gap-1 px-sm py-xs rounded border border-border-subtle bg-surface hover:bg-surface-subtle text-label-sm text-on-surface-muted hover:text-on-surface"
                    >
                      <RefreshCw className={`w-3.5 h-3.5 ${loadingRows ? 'animate-spin' : ''}`} />
                      <span>刷新</span>
                    </button>
                  </div>
                </div>

                <div className="flex-1 min-h-0 overflow-auto relative">
                  {loadingRows ? (
                    <div className="absolute inset-0 bg-surface/70 flex items-center justify-center z-10 text-body-sm text-on-surface-muted gap-xs">
                      <Loader2 className="w-4 h-4 animate-spin text-primary" />
                      <span>正在查询数据…</span>
                    </div>
                  ) : null}

                  {!queryRes || queryRes.rows.length === 0 ? (
                    <div className="py-3xl text-center text-body-sm text-on-surface-muted">
                      {loadingRows ? '' : '当前条件下暂无匹配记录。'}
                    </div>
                  ) : (
                    <table className="w-full border-collapse text-left">
                      <thead className="sticky top-0 bg-surface-subtle border-b border-border-subtle z-[1]">
                        <tr>
                          {displayedColumns.map((col) => {
                            const colName = col.column ?? col.key;
                            const isSorted = sortBy === colName;
                            return (
                              <th
                                key={colName}
                                onClick={() => toggleSort(colName)}
                                className={`px-md py-sm font-label text-label-sm text-on-surface-muted whitespace-nowrap cursor-pointer hover:text-on-surface select-none ${
                                  col.align === 'right' ? 'text-right' : 'text-left'
                                }`}
                              >
                                <span
                                  className={`inline-flex items-center gap-1 ${
                                    col.align === 'right' ? 'justify-end' : ''
                                  }`}
                                >
                                  <span>{col.label}</span>
                                  {isSorted ? (
                                    sortDir === 'asc' ? (
                                      <ArrowUp className="w-3 h-3 text-primary" />
                                    ) : (
                                      <ArrowDown className="w-3 h-3 text-primary" />
                                    )
                                  ) : (
                                    <ArrowUpDown className="w-3 h-3 opacity-35" />
                                  )}
                                </span>
                              </th>
                            );
                          })}
                          <th className="px-md py-sm font-label text-label-sm text-on-surface-muted whitespace-nowrap text-right">
                            操作
                          </th>
                        </tr>
                      </thead>
                      <tbody>
                        {queryRes.rows.map((row, rIdx) => (
                          <tr
                            key={rIdx}
                            className="border-b border-border-subtle/60 last:border-b-0 hover:bg-primary-container/20"
                          >
                            {displayedColumns.map((col) => {
                              const colName = col.column ?? col.key;
                              const formatted = formatBusinessCellValue(row[colName], col.format);
                              return (
                                <td
                                  key={colName}
                                  className={`px-md py-sm text-body-sm text-on-surface whitespace-nowrap ${
                                    col.align === 'right' ? 'text-right' : 'text-left'
                                  } ${formatted.isMono ? 'font-mono text-mono-sm tabular-nums' : ''}`}
                                >
                                  {formatted.text}
                                </td>
                              );
                            })}
                            <td className="px-md py-sm text-right whitespace-nowrap">
                              <button
                                type="button"
                                onClick={() => setDetailRow(row)}
                                className="inline-flex items-center gap-1 px-sm py-[3px] rounded border border-border-subtle bg-surface hover:bg-primary-container/60 hover:border-primary/30 text-label-sm text-on-surface hover:text-primary"
                              >
                                <Eye className="w-3.5 h-3.5" />
                                <span>详情</span>
                              </button>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  )}
                </div>

                {/* 分页栏 */}
                <div className="px-lg py-sm border-t border-border-subtle bg-canvas-bg/50 flex flex-wrap items-center justify-between gap-sm shrink-0 text-label-sm text-on-surface-muted">
                  <div className="flex items-center gap-md">
                    <span className="tabular-nums">
                      显示第 {rangeStart.toLocaleString('zh-CN')} - {rangeEnd.toLocaleString('zh-CN')} 条，共{' '}
                      {totalFiltered.toLocaleString('zh-CN')} 条
                    </span>
                    <div className="inline-flex items-center gap-xs">
                      <span>每页</span>
                      <select
                        value={pageSize}
                        onChange={(e) => {
                          setPageSize(Number(e.target.value));
                          setPage(1);
                        }}
                        className="px-xs py-[2px] rounded border border-border-subtle bg-surface text-on-surface font-mono"
                      >
                        {[20, 50, 100].map((sz) => (
                          <option key={sz} value={sz}>
                            {sz}
                          </option>
                        ))}
                      </select>
                      <span>条</span>
                    </div>
                  </div>

                  <div className="flex items-center gap-sm font-mono">
                    <button
                      type="button"
                      disabled={page <= 1 || loadingRows}
                      onClick={() => setPage((p) => Math.max(1, p - 1))}
                      className="inline-flex items-center gap-0.5 px-sm py-[3px] rounded border border-border-subtle bg-surface hover:bg-surface-subtle text-on-surface disabled:opacity-40"
                    >
                      <ChevronLeft className="w-3.5 h-3.5" />
                      <span className="font-label">上一页</span>
                    </button>
                    <span>
                      第 {page} / {totalPages} 页
                    </span>
                    <button
                      type="button"
                      disabled={page >= totalPages || loadingRows}
                      onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                      className="inline-flex items-center gap-0.5 px-sm py-[3px] rounded border border-border-subtle bg-surface hover:bg-surface-subtle text-on-surface disabled:opacity-40"
                    >
                      <span className="font-label">下一页</span>
                      <ChevronRight className="w-3.5 h-3.5" />
                    </button>
                  </div>
                </div>
              </section>
            </>
          )}
        </div>
      </div>

      {/* 完整记录详情抽屉（展示该表全部字段） */}
      <RecordDetailDrawer
        open={Boolean(detailRow)}
        title={selectedRef ? `${getFriendlyTableName(selectedRef)} · 记录详情` : '记录详情'}
        subtitle="展示该条记录的全部字段信息"
        row={detailRow}
        columns={dynamicSchema.columns}
        apiOpts={apiOpts}
        onClose={() => setDetailRow(null)}
      />

      {/* 导入新表弹窗 */}
      <ImportTableModal
        open={importOpen}
        apiOpts={apiOpts}
        onClose={() => setImportOpen(false)}
        onImported={async (created) => {
          setNotice({ tone: 'ok', text: `已导入「${getFriendlyTableName(created)}」。` });
          await loadList();
          setSelectedId(created.attachment_id);
        }}
      />

      {/* 编辑说明弹窗 */}
      {editingRef ? (
        <div
          role="dialog"
          aria-modal="true"
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/30 backdrop-blur-[1px] p-lg"
          onMouseDown={(e) => {
            if (e.target === e.currentTarget && !savingEdit) setEditingRef(null);
          }}
        >
          <form
            onSubmit={(e) => void handleSaveEdit(e)}
            className="w-full max-w-[420px] bg-surface rounded-md border border-border-subtle shadow-xl overflow-hidden"
          >
            <header className="px-xl py-md border-b border-border-subtle flex items-center justify-between">
              <h2 className="m-0 font-headline text-headline-md text-on-surface">
                编辑表格说明
              </h2>
              <button
                type="button"
                onClick={() => setEditingRef(null)}
                className="p-xs rounded text-on-surface-muted hover:bg-surface-subtle"
              >
                <X className="w-4 h-4" />
              </button>
            </header>
            <div className="p-xl flex flex-col gap-md">
              <div>
                <label className="block font-label text-label-md text-on-surface mb-xs">
                  业务分类
                </label>
                <input
                  type="text"
                  value={editGroup}
                  onChange={(e) => setEditGroup(e.target.value)}
                  placeholder="例如：销售台账、客户档案"
                  className="w-full px-md py-sm rounded border border-border-subtle text-body-sm focus:outline-none focus:border-primary"
                />
              </div>
              <div>
                <label className="block font-label text-label-md text-on-surface mb-xs">
                  业务说明
                </label>
                <textarea
                  rows={2}
                  value={editDesc}
                  onChange={(e) => setEditDesc(e.target.value)}
                  placeholder="补充说明数据来源或统计口径"
                  className="w-full px-md py-sm rounded border border-border-subtle text-body-sm focus:outline-none focus:border-primary"
                />
              </div>
              <div className="flex justify-end gap-sm pt-xs">
                <button
                  type="button"
                  onClick={() => setEditingRef(null)}
                  className="px-lg py-xs rounded border border-border-subtle text-label-md"
                >
                  取消
                </button>
                <button
                  type="submit"
                  disabled={savingEdit}
                  className="px-lg py-xs rounded bg-primary text-on-primary text-label-md disabled:opacity-50"
                >
                  {savingEdit ? '保存中…' : '保存'}
                </button>
              </div>
            </div>
          </form>
        </div>
      ) : null}
    </div>
  );
}
