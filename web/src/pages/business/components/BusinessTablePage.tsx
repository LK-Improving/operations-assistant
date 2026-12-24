import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertCircle,
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Eye,
  Loader2,
  MessageSquarePlus,
  RefreshCw,
  RotateCcw,
  Search,
  Sparkles,
  Upload,
  X,
} from 'lucide-react';
import { Link, useLocation } from 'umi';
import { useWorkbench } from '@/context/WorkbenchContext';
import {
  fetchDatasetFacets,
  listDatasets,
  queryDatasetBrowser,
  seedEcommerceDataset,
  type ApiClientOptions,
} from '@/services/api';
import type { AttachmentRef, DatasetFacetOption, DatasetQueryResponse } from '@/types/protocol';
import {
  BUSINESS_MODULES,
  findDatasetForAlias,
  formatBusinessCellValue,
  getBadgeToneClass,
  isCoreBusinessDataset,
  type BusinessModuleKey,
  type SearchFieldConfig,
} from '../config';
import {
  buildDatasetFilters,
  countActiveSearchFields,
  extractInitialValuesFromSearch,
  mergeSelectOptions,
  type DateRangeFieldValue,
  type RangeFieldValue,
  type SearchFormValues,
} from '../filterBuilder';
import { ImportTableModal } from './ImportTableModal';
import { RecordDetailDrawer } from './RecordDetailDrawer';

interface BusinessTablePageProps {
  moduleKey: BusinessModuleKey;
  icon: React.ComponentType<{ className?: string }>;
}

function buildPageNumbers(current: number, total: number): Array<number | 'ellipsis'> {
  if (total <= 7) {
    return Array.from({ length: total }, (_, idx) => idx + 1);
  }
  const pages: Array<number | 'ellipsis'> = [1];
  const left = Math.max(2, current - 1);
  const right = Math.min(total - 1, current + 1);
  if (left > 2) pages.push('ellipsis');
  for (let p = left; p <= right; p += 1) pages.push(p);
  if (right < total - 1) pages.push('ellipsis');
  pages.push(total);
  return pages;
}

export const BusinessTablePage: React.FC<BusinessTablePageProps> = ({ moduleKey, icon: Icon }) => {
  const config = BUSINESS_MODULES[moduleKey];
  const location = useLocation();
  const { connection, goToLogin, mountAttachmentsToNewSession } = useWorkbench();
  const apiOpts = useMemo<ApiClientOptions>(
    () => ({ apiBase: connection.apiBase, token: connection.token }),
    [connection.apiBase, connection.token],
  );

  // 底层数据集解析状态
  const [allDatasets, setAllDatasets] = useState<AttachmentRef[]>([]);
  const [loadingDatasets, setLoadingDatasets] = useState(true);
  const [seeding, setSeeding] = useState(false);
  const [importOpen, setImportOpen] = useState(false);
  const [notice, setNotice] = useState<{ tone: 'ok' | 'error'; text: string } | null>(null);

  // 按字段名称查询表单状态（draft 与 applied 分离，支持回车或点查询生效）
  const [formValues, setFormValues] = useState<SearchFormValues>(() =>
    extractInitialValuesFromSearch(location.search, config.searchFields),
  );
  const [appliedValues, setAppliedValues] = useState<SearchFormValues>(() =>
    extractInitialValuesFromSearch(location.search, config.searchFields),
  );
  const [showMoreFilters, setShowMoreFilters] = useState(false);

  // 排序、分页与结果
  const [sortBy, setSortBy] = useState<string>(config.defaultSortBy ?? '');
  const [sortDir, setSortDir] = useState<'asc' | 'desc'>(config.defaultSortDir ?? 'asc');
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [jumpInput, setJumpInput] = useState('');
  const [queryRes, setQueryRes] = useState<DatasetQueryResponse | null>(null);
  const [loadingRows, setLoadingRows] = useState(false);

  // 分类枚举值与计数
  const [facets, setFacets] = useState<Record<string, DatasetFacetOption[]>>({});
  const [totalTableRows, setTotalTableRows] = useState<number>(0);

  // 详情抽屉
  const [detailRow, setDetailRow] = useState<Record<string, unknown> | null>(null);

  // 监听 URL 参数变化（跨模块点击跳转如 订单 -> 用户管理?user_id=U00001）
  useEffect(() => {
    const initial = extractInitialValuesFromSearch(location.search, config.searchFields);
    setFormValues(initial);
    setAppliedValues(initial);
    setPage(1);
    const hasSecondary = config.searchFields.some(
      (f) => !f.primary && initial[f.key] !== undefined,
    );
    if (hasSecondary) setShowMoreFilters(true);
  }, [config.searchFields, location.search]);

  const loadDatasets = useCallback(async () => {
    if (!apiOpts.token.trim()) return;
    setLoadingDatasets(true);
    try {
      const res = await listDatasets(apiOpts);
      setAllDatasets(res.datasets);
    } catch (err) {
      setNotice({
        tone: 'error',
        text: err instanceof Error ? err.message : '加载业务数据目录失败，请稍后重试。',
      });
    } finally {
      setLoadingDatasets(false);
    }
  }, [apiOpts]);

  useEffect(() => {
    void loadDatasets();
  }, [loadDatasets]);

  const activeDataset = useMemo(
    () => findDatasetForAlias(allDatasets, config.tableAlias),
    [allDatasets, config.tableAlias],
  );

  // 加载分类下拉选项与快捷状态标签统计
  useEffect(() => {
    if (!activeDataset || !apiOpts.token.trim() || config.facetColumns.length === 0) {
      setFacets({});
      return;
    }
    let cancelled = false;
    fetchDatasetFacets(apiOpts, activeDataset.attachment_id, {
      columns: config.facetColumns,
      max_values: 50,
    })
      .then((res) => {
        if (cancelled) return;
        setFacets(res.facets);
        setTotalTableRows(res.total_table_rows);
      })
      .catch(() => {
        // 下拉选项具备内置兜底，统计加载失败不阻断列表查询
      });
    return () => {
      cancelled = true;
    };
  }, [activeDataset, apiOpts, config.facetColumns]);

  const colTypeMapRef = useRef<Record<string, string>>({});
  useEffect(() => {
    const map: Record<string, string> = {};
    const metaCols = activeDataset?.metadata?.columns_schema;
    if (Array.isArray(metaCols)) {
      for (const col of metaCols as Array<{ name?: string; type?: string }>) {
        if (col?.name && col?.type) map[col.name] = col.type;
      }
    }
    for (const col of queryRes?.table_columns ?? []) {
      map[col.name] = col.type;
    }
    colTypeMapRef.current = map;
  }, [activeDataset, queryRes?.table_columns]);

  const knownColumns = useMemo(() => {
    const names = new Set<string>();
    const preview = activeDataset?.metadata?.columns_preview;
    if (Array.isArray(preview)) {
      for (const c of preview) names.add(String(c));
    }
    for (const c of queryRes?.table_columns ?? []) names.add(c.name);
    return names;
  }, [activeDataset, queryRes?.table_columns]);
  const knownColumnsRef = useRef<Set<string>>(knownColumns);
  knownColumnsRef.current = knownColumns;

  const executeQuery = useCallback(
    async (overrideValues?: SearchFormValues, overridePage?: number) => {
      if (!activeDataset || !apiOpts.token.trim()) {
        setQueryRes(null);
        return;
      }
      setLoadingRows(true);
      try {
        const filters = buildDatasetFilters(
          config.searchFields,
          overrideValues ?? appliedValues,
          colTypeMapRef.current,
        );
        const safeSortBy =
          sortBy && (knownColumnsRef.current.size === 0 || knownColumnsRef.current.has(sortBy))
            ? sortBy
            : undefined;
        const res = await queryDatasetBrowser(apiOpts, activeDataset.attachment_id, {
          page: overridePage ?? page,
          page_size: pageSize,
          sort_by: safeSortBy,
          sort_dir: sortDir,
          filters,
        });
        setQueryRes(res);
        setTotalTableRows(res.total_table_rows);
      } catch (err) {
        setNotice({
          tone: 'error',
          text: err instanceof Error ? err.message : `查询${config.title}数据失败，请检查筛选条件。`,
        });
      } finally {
        setLoadingRows(false);
      }
    },
    [
      activeDataset,
      apiOpts,
      appliedValues,
      config.searchFields,
      config.title,
      page,
      pageSize,
      sortBy,
      sortDir,
    ],
  );

  useEffect(() => {
    if (activeDataset) {
      void executeQuery();
    }
  }, [activeDataset, executeQuery]);

  async function handleSeedBusinessData() {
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
            ? `已初始化业务演示数据（涵盖订单、明细、退款、商品、用户共 ${res.total_tables} 个模块）。`
            : '业务演示数据均已就绪。',
      });
      await loadDatasets();
    } catch (err) {
      setNotice({
        tone: 'error',
        text: err instanceof Error ? err.message : '初始化业务数据失败，请稍后重试。',
      });
    } finally {
      setSeeding(false);
    }
  }

  function handleSearchSubmit(e: React.FormEvent) {
    e.preventDefault();
    setNotice(null);
    setAppliedValues({ ...formValues });
    setPage(1);
  }

  function handleResetFilters() {
    setNotice(null);
    setFormValues({});
    setAppliedValues({});
    setPage(1);
  }

  function handleQuickTabClick(value: string) {
    if (!config.quickTabs) return;
    const key = config.quickTabs.column;
    const next: SearchFormValues = { ...formValues };
    if (value) {
      next[key] = value;
    } else {
      delete next[key];
    }
    setFormValues(next);
    setAppliedValues(next);
    setPage(1);
  }

  function handleToggleSort(column: string) {
    if (sortBy === column) {
      if (sortDir === 'desc') {
        setSortDir('asc');
      } else {
        setSortBy('');
        setSortDir('asc');
      }
    } else {
      setSortBy(column);
      setSortDir('desc');
    }
    setPage(1);
  }

  function handleAnalyzeInAssistant(includeAllCore: boolean) {
    if (includeAllCore) {
      const coreRefs = allDatasets.filter(isCoreBusinessDataset);
      if (coreRefs.length > 0) {
        mountAttachmentsToNewSession(coreRefs);
        return;
      }
    }
    if (activeDataset) {
      mountAttachmentsToNewSession([activeDataset]);
    }
  }

  const primaryFields = useMemo(
    () => config.searchFields.filter((f) => f.primary),
    [config.searchFields],
  );
  const secondaryFields = useMemo(
    () => config.searchFields.filter((f) => !f.primary),
    [config.searchFields],
  );
  const visibleFields = showMoreFilters ? config.searchFields : primaryFields;

  const activeFilterCount = useMemo(
    () => countActiveSearchFields(config.searchFields, appliedValues),
    [appliedValues, config.searchFields],
  );
  const secondaryActiveCount = useMemo(
    () => countActiveSearchFields(secondaryFields, appliedValues),
    [appliedValues, secondaryFields],
  );

  const quickTabCounts = useMemo(() => {
    const map: Record<string, number> = {};
    if (!config.quickTabs) return map;
    for (const item of facets[config.quickTabs.column] ?? []) {
      map[item.value] = item.count;
    }
    return map;
  }, [config.quickTabs, facets]);

  const activeQuickTabValue = config.quickTabs
    ? String(appliedValues[config.quickTabs.column] ?? '')
    : '';

  const totalFiltered = queryRes?.total_filtered_rows ?? 0;
  const totalPages = Math.max(1, Math.ceil(totalFiltered / pageSize));
  const rangeStart = totalFiltered === 0 ? 0 : (page - 1) * pageSize + 1;
  const rangeEnd = Math.min(totalFiltered, page * pageSize);

  function renderFieldControl(field: SearchFieldConfig) {
    if (field.type === 'text') {
      const val = typeof formValues[field.key] === 'string' ? (formValues[field.key] as string) : '';
      return (
        <input
          id={`field-${field.key}`}
          type="text"
          value={val}
          onChange={(e) => setFormValues((prev) => ({ ...prev, [field.key]: e.target.value }))}
          placeholder={field.placeholder ?? `请输入${field.label}`}
          className="w-full h-[36px] px-md rounded border border-border-subtle bg-surface text-body-sm text-on-surface placeholder:text-on-surface-muted/70 focus:outline-none focus:border-primary focus:ring-2 focus:ring-primary/15"
        />
      );
    }

    if (field.type === 'select') {
      const val = typeof formValues[field.key] === 'string' ? (formValues[field.key] as string) : '';
      const options = mergeSelectOptions(field, facets);
      return (
        <select
          id={`field-${field.key}`}
          value={val}
          onChange={(e) => setFormValues((prev) => ({ ...prev, [field.key]: e.target.value }))}
          className="w-full h-[36px] px-sm rounded border border-border-subtle bg-surface text-body-sm text-on-surface focus:outline-none focus:border-primary focus:ring-2 focus:ring-primary/15"
        >
          <option value="">全部{field.label}</option>
          {options.map((opt) => (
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
            className="flex-1 min-w-0 h-[36px] px-xs rounded border border-border-subtle bg-surface text-body-sm text-on-surface focus:outline-none focus:border-primary"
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
            className="flex-1 min-w-0 h-[36px] px-xs rounded border border-border-subtle bg-surface text-body-sm text-on-surface focus:outline-none focus:border-primary"
          />
        </div>
      );
    }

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
          className="flex-1 min-w-0 h-[36px] px-sm rounded border border-border-subtle bg-surface text-body-sm text-on-surface focus:outline-none focus:border-primary"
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
          className="flex-1 min-w-0 h-[36px] px-sm rounded border border-border-subtle bg-surface text-body-sm text-on-surface focus:outline-none focus:border-primary"
        />
      </div>
    );
  }

  return (
    <div className="flex-1 min-h-0 flex flex-col overflow-hidden bg-canvas-bg">
      {/* 页面头部 */}
      <div className="px-2xl py-lg bg-surface border-b border-border-subtle flex flex-wrap items-center justify-between gap-md shrink-0">
        <div className="flex items-center gap-md min-w-0">
          <div className="w-9 h-9 rounded-md bg-primary-container text-primary flex items-center justify-center shrink-0">
            <Icon className="w-5 h-5" />
          </div>
          <div className="min-w-0">
            <div className="flex items-center gap-sm flex-wrap">
              <h1 className="m-0 font-headline text-headline-lg text-on-surface leading-tight">
                {config.title}
              </h1>
              {activeDataset ? (
                <span className="px-sm py-[2px] rounded-full bg-surface-subtle text-on-surface-muted font-label text-label-sm tabular-nums">
                  共 {(totalTableRows || Number(activeDataset.metadata?.row_count || 0)).toLocaleString('zh-CN')} 条记录
                </span>
              ) : null}
            </div>
            <p className="m-0 mt-[2px] font-body text-body-sm text-on-surface-muted">
              {config.subtitle}
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-sm">
          <button
            type="button"
            onClick={() => setImportOpen(true)}
            className="inline-flex items-center gap-xs px-md py-sm rounded border border-border-subtle bg-surface hover:bg-surface-subtle text-on-surface font-label text-label-md transition-colors"
          >
            <Upload className="w-4 h-4" aria-hidden="true" />
            <span>导入{config.recordName}数据</span>
          </button>

          {activeDataset ? (
            <button
              type="button"
              onClick={() => handleAnalyzeInAssistant(true)}
              className="inline-flex items-center gap-xs px-md py-sm rounded bg-primary text-on-primary hover:bg-primary-hover font-label text-label-md transition-colors"
            >
              <MessageSquarePlus className="w-4 h-4" aria-hidden="true" />
              <span>AI 助手分析</span>
            </button>
          ) : null}
        </div>
      </div>

      {/* 顶部消息提示 */}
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

      {/* 主内容区 */}
      <div className="flex-1 min-h-0 flex flex-col gap-md p-lg overflow-hidden">
        {loadingDatasets && !activeDataset ? (
          <div className="flex-1 bg-surface border border-border-subtle rounded-md flex items-center justify-center gap-sm text-body-md text-on-surface-muted">
            <Loader2 className="w-5 h-5 animate-spin text-primary" aria-hidden="true" />
            <span>正在加载{config.title}数据…</span>
          </div>
        ) : !activeDataset ? (
          <div className="flex-1 bg-surface border border-border-subtle rounded-md p-3xl flex flex-col items-center justify-center text-center gap-md">
            <div className="w-12 h-12 rounded-full bg-primary-container text-primary flex items-center justify-center">
              <Icon className="w-6 h-6" />
            </div>
            <div>
              <h2 className="m-0 font-headline text-headline-md text-on-surface">
                尚未接入「{config.title}」业务数据
              </h2>
              <p className="m-0 mt-xs font-body text-body-sm text-on-surface-muted max-w-[460px]">
                您可以一键初始化电商示例业务数据（含订单、明细、退款、商品与用户 5 个管理模块），或直接导入您本地的 Excel / CSV 业务文件。
              </p>
            </div>
            <div className="flex flex-wrap items-center justify-center gap-sm pt-xs">
              <button
                type="button"
                disabled={seeding}
                onClick={() => void handleSeedBusinessData()}
                className="inline-flex items-center gap-xs px-lg py-sm rounded bg-primary text-on-primary hover:bg-primary-hover font-label text-label-md disabled:opacity-55"
              >
                {seeding ? (
                  <Loader2 className="w-4 h-4 animate-spin" aria-hidden="true" />
                ) : (
                  <Sparkles className="w-4 h-4" aria-hidden="true" />
                )}
                <span>一键初始化示例业务数据</span>
              </button>
              <button
                type="button"
                onClick={() => setImportOpen(true)}
                className="inline-flex items-center gap-xs px-lg py-sm rounded border border-border-subtle bg-surface hover:bg-surface-subtle text-on-surface font-label text-label-md"
              >
                <Upload className="w-4 h-4" aria-hidden="true" />
                <span>手动导入表格文件</span>
              </button>
            </div>
          </div>
        ) : (
          <>
            {/* 1. 标准业务字段名称查询卡片 */}
            <form
              onSubmit={handleSearchSubmit}
              className="bg-surface border border-border-subtle rounded-md shadow-sm px-lg py-md shrink-0"
            >
              <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-4 gap-x-lg gap-y-md">
                {visibleFields.map((field) => (
                  <div key={field.key} className="flex flex-col gap-xs min-w-0">
                    <label
                      htmlFor={`field-${field.key}`}
                      className="font-label text-label-sm text-on-surface-muted"
                    >
                      {field.label}
                      {field.unit ? `（${field.unit}）` : ''}
                    </label>
                    {renderFieldControl(field)}
                  </div>
                ))}
              </div>

              <div className="mt-md pt-sm border-t border-border-subtle/70 flex flex-wrap items-center justify-between gap-sm">
                <div className="flex items-center gap-sm">
                  {secondaryFields.length > 0 ? (
                    <button
                      type="button"
                      onClick={() => setShowMoreFilters((prev) => !prev)}
                      className="inline-flex items-center gap-1 px-sm py-xs rounded text-label-md text-primary hover:bg-primary-container/60 transition-colors"
                    >
                      <span>{showMoreFilters ? '收起更多条件' : '展开更多条件'}</span>
                      {!showMoreFilters && secondaryActiveCount > 0 ? (
                        <span className="px-1.5 py-[1px] rounded-full bg-primary text-on-primary text-[11px] font-mono">
                          {secondaryActiveCount}
                        </span>
                      ) : null}
                      <ChevronDown
                        className={`w-3.5 h-3.5 transition-transform ${
                          showMoreFilters ? 'rotate-180' : ''
                        }`}
                        aria-hidden="true"
                      />
                    </button>
                  ) : null}
                  {activeFilterCount > 0 ? (
                    <span className="font-body text-body-sm text-on-surface-muted">
                      已应用 <strong className="text-on-surface">{activeFilterCount}</strong> 项筛选条件
                    </span>
                  ) : null}
                </div>

                <div className="flex items-center gap-sm">
                  <button
                    type="button"
                    onClick={handleResetFilters}
                    disabled={loadingRows && activeFilterCount === 0}
                    className="inline-flex items-center gap-xs px-md py-xs rounded border border-border-subtle bg-surface hover:bg-surface-subtle text-on-surface font-label text-label-md transition-colors"
                  >
                    <RotateCcw className="w-3.5 h-3.5" aria-hidden="true" />
                    <span>重置</span>
                  </button>
                  <button
                    type="submit"
                    disabled={loadingRows}
                    className="inline-flex items-center gap-xs px-lg py-xs rounded bg-primary text-on-primary hover:bg-primary-hover font-label text-label-md transition-colors disabled:opacity-55"
                  >
                    {loadingRows ? (
                      <Loader2 className="w-3.5 h-3.5 animate-spin" aria-hidden="true" />
                    ) : (
                      <Search className="w-3.5 h-3.5" aria-hidden="true" />
                    )}
                    <span>查询</span>
                  </button>
                </div>
              </div>
            </form>

            {/* 2. 业务数据列表卡片 */}
            <section className="flex-1 min-h-0 bg-surface border border-border-subtle rounded-md shadow-sm flex flex-col overflow-hidden">
              {/* 列表顶栏：快捷状态筛选标签 + 记录数 + 刷新 */}
              <div className="px-lg py-sm border-b border-border-subtle flex flex-wrap items-center justify-between gap-sm shrink-0">
                {config.quickTabs ? (
                  <div className="flex items-center gap-xs flex-wrap" role="tablist">
                    <button
                      type="button"
                      role="tab"
                      aria-selected={activeQuickTabValue === ''}
                      onClick={() => handleQuickTabClick('')}
                      className={`inline-flex items-center gap-xs px-md py-xs rounded font-label text-label-md transition-colors ${
                        activeQuickTabValue === ''
                          ? 'bg-primary text-on-primary'
                          : 'text-on-surface-muted hover:bg-surface-subtle hover:text-on-surface'
                      }`}
                    >
                      <span>{config.quickTabs.allLabel}</span>
                      {totalTableRows > 0 ? (
                        <span
                          className={`font-mono text-[11px] tabular-nums ${
                            activeQuickTabValue === '' ? 'text-on-primary/80' : 'text-on-surface-muted'
                          }`}
                        >
                          {totalTableRows.toLocaleString('zh-CN')}
                        </span>
                      ) : null}
                    </button>

                    {config.quickTabs.items.map((tab) => {
                      const active = activeQuickTabValue === tab.value;
                      const cnt = quickTabCounts[tab.value];
                      return (
                        <button
                          key={tab.value}
                          type="button"
                          role="tab"
                          aria-selected={active}
                          onClick={() => handleQuickTabClick(tab.value)}
                          className={`inline-flex items-center gap-xs px-md py-xs rounded font-label text-label-md transition-colors ${
                            active
                              ? 'bg-primary text-on-primary'
                              : 'text-on-surface-muted hover:bg-surface-subtle hover:text-on-surface'
                          }`}
                        >
                          <span>{tab.label}</span>
                          {typeof cnt === 'number' ? (
                            <span
                              className={`font-mono text-[11px] tabular-nums ${
                                active ? 'text-on-primary/80' : 'text-on-surface-muted'
                              }`}
                            >
                              {cnt.toLocaleString('zh-CN')}
                            </span>
                          ) : null}
                        </button>
                      );
                    })}
                  </div>
                ) : (
                  <div className="font-headline text-headline-sm text-on-surface">
                    {config.recordName}列表
                  </div>
                )}

                <div className="flex items-center gap-md">
                  <span className="font-body text-body-sm text-on-surface-muted tabular-nums">
                    筛选命中 <strong className="text-on-surface">{totalFiltered.toLocaleString('zh-CN')}</strong> 条
                  </span>
                  <button
                    type="button"
                    onClick={() => void executeQuery()}
                    disabled={loadingRows}
                    title="刷新列表"
                    className="inline-flex items-center gap-1 px-sm py-xs rounded border border-border-subtle bg-surface hover:bg-surface-subtle text-label-sm text-on-surface-muted hover:text-on-surface disabled:opacity-45"
                  >
                    <RefreshCw
                      className={`w-3.5 h-3.5 ${loadingRows ? 'animate-spin' : ''}`}
                      aria-hidden="true"
                    />
                    <span>刷新</span>
                  </button>
                </div>
              </div>

              {/* 表格主体 */}
              <div className="flex-1 min-h-0 overflow-auto relative">
                {loadingRows ? (
                  <div className="absolute inset-0 bg-surface/70 flex items-center justify-center z-10 text-body-sm text-on-surface-muted gap-xs">
                    <Loader2 className="w-4 h-4 animate-spin text-primary" aria-hidden="true" />
                    <span>正在查询数据…</span>
                  </div>
                ) : null}

                {!queryRes || queryRes.rows.length === 0 ? (
                  <div className="py-3xl text-center">
                    <p className="m-0 font-body text-body-md text-on-surface-muted">
                      {loadingRows ? '' : `未找到符合条件的${config.recordName}记录`}
                    </p>
                    {!loadingRows && activeFilterCount > 0 ? (
                      <button
                        type="button"
                        onClick={handleResetFilters}
                        className="mt-md px-md py-xs rounded border border-border-subtle bg-surface hover:bg-surface-subtle text-label-md text-primary"
                      >
                        清空筛选条件
                      </button>
                    ) : null}
                  </div>
                ) : (
                  <table className="w-full border-collapse text-left">
                    <thead className="sticky top-0 bg-surface-subtle border-b border-border-subtle z-[1]">
                      <tr>
                        {config.columns.map((col) => {
                          const canSort = Boolean(col.sortable && col.column);
                          const isSorted = canSort && sortBy === col.column;
                          return (
                            <th
                              key={col.key}
                              onClick={canSort && col.column ? () => handleToggleSort(col.column!) : undefined}
                              className={`px-md py-sm font-label text-label-sm text-on-surface-muted whitespace-nowrap select-none ${
                                col.align === 'right' ? 'text-right' : 'text-left'
                              } ${canSort ? 'cursor-pointer hover:text-on-surface' : ''}`}
                            >
                              <span
                                className={`inline-flex items-center gap-1 ${
                                  col.align === 'right' ? 'justify-end' : ''
                                }`}
                              >
                                <span>{col.label}</span>
                                {canSort ? (
                                  isSorted ? (
                                    sortDir === 'asc' ? (
                                      <ArrowUp className="w-3 h-3 text-primary" />
                                    ) : (
                                      <ArrowDown className="w-3 h-3 text-primary" />
                                    )
                                  ) : (
                                    <ArrowUpDown className="w-3 h-3 opacity-35" />
                                  )
                                ) : null}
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
                      {queryRes.rows.map((row, rIdx) => {
                        const pk = String(row[config.primaryKeyColumn] ?? rIdx);
                        return (
                          <tr
                            key={pk}
                            className="border-b border-border-subtle/60 last:border-b-0 hover:bg-primary-container/20 transition-colors"
                          >
                            {config.columns.map((col) => {
                              const rawVal = col.compute
                                ? col.compute(row)
                                : col.column
                                  ? row[col.column]
                                  : null;
                              const formatted = formatBusinessCellValue(
                                rawVal,
                                col.format,
                                col.valueMap,
                              );
                              const link = col.linkTo ? col.linkTo(row) : null;
                              const isPrimaryKey = col.column === config.primaryKeyColumn;

                              return (
                                <td
                                  key={col.key}
                                  className={`px-md py-sm text-body-sm text-on-surface whitespace-nowrap ${
                                    col.align === 'right' ? 'text-right' : 'text-left'
                                  } ${formatted.isMono ? 'font-mono text-mono-sm tabular-nums' : ''}`}
                                >
                                  {formatted.badge ? (
                                    <span
                                      className={`inline-flex items-center px-sm py-[2px] rounded-full border font-label text-label-sm ${getBadgeToneClass(
                                        formatted.badge.tone,
                                      )}`}
                                    >
                                      {formatted.badge.label}
                                    </span>
                                  ) : isPrimaryKey ? (
                                    <button
                                      type="button"
                                      onClick={() => setDetailRow(row)}
                                      className="font-mono text-mono-sm text-primary hover:underline text-left bg-transparent border-0 p-0 cursor-pointer"
                                    >
                                      {formatted.text}
                                    </button>
                                  ) : link ? (
                                    <Link
                                      to={link.to}
                                      title={link.title}
                                      className="text-primary hover:underline no-underline"
                                    >
                                      {formatted.text}
                                    </Link>
                                  ) : (
                                    formatted.text
                                  )}
                                </td>
                              );
                            })}
                            <td className="px-md py-sm text-right whitespace-nowrap">
                              <button
                                type="button"
                                onClick={() => setDetailRow(row)}
                                className="inline-flex items-center gap-1 px-sm py-[3px] rounded border border-border-subtle bg-surface hover:bg-primary-container/60 hover:border-primary/30 text-label-sm text-on-surface hover:text-primary transition-colors"
                              >
                                <Eye className="w-3.5 h-3.5" aria-hidden="true" />
                                <span>详情</span>
                              </button>
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                )}
              </div>

              {/* 底部分页栏 */}
              <div className="px-lg py-sm border-t border-border-subtle bg-canvas-bg/50 flex flex-wrap items-center justify-between gap-sm shrink-0 text-label-sm text-on-surface-muted">
                <div className="flex items-center gap-md flex-wrap">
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

                <div className="flex items-center gap-xs flex-wrap font-mono">
                  <button
                    type="button"
                    disabled={page <= 1 || loadingRows}
                    onClick={() => setPage((p) => Math.max(1, p - 1))}
                    className="inline-flex items-center gap-0.5 px-sm py-[3px] rounded border border-border-subtle bg-surface hover:bg-surface-subtle text-on-surface disabled:opacity-40"
                  >
                    <ChevronLeft className="w-3.5 h-3.5" aria-hidden="true" />
                    <span className="font-label">上一页</span>
                  </button>

                  {buildPageNumbers(page, totalPages).map((item, idx) =>
                    item === 'ellipsis' ? (
                      <span key={`e-${idx}`} className="px-xs text-on-surface-muted">
                        …
                      </span>
                    ) : (
                      <button
                        key={item}
                        type="button"
                        disabled={loadingRows}
                        onClick={() => setPage(item)}
                        className={`min-w-[28px] px-xs py-[3px] rounded border text-center tabular-nums ${
                          item === page
                            ? 'bg-primary text-on-primary border-primary'
                            : 'bg-surface border-border-subtle text-on-surface hover:bg-surface-subtle'
                        }`}
                      >
                        {item}
                      </button>
                    ),
                  )}

                  <button
                    type="button"
                    disabled={page >= totalPages || loadingRows}
                    onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                    className="inline-flex items-center gap-0.5 px-sm py-[3px] rounded border border-border-subtle bg-surface hover:bg-surface-subtle text-on-surface disabled:opacity-40"
                  >
                    <span className="font-label">下一页</span>
                    <ChevronRight className="w-3.5 h-3.5" aria-hidden="true" />
                  </button>

                  {totalPages > 1 ? (
                    <form
                      onSubmit={(e) => {
                        e.preventDefault();
                        const target = Number(jumpInput);
                        if (Number.isInteger(target) && target >= 1 && target <= totalPages) {
                          setPage(target);
                          setJumpInput('');
                        }
                      }}
                      className="inline-flex items-center gap-xs ml-xs font-label"
                    >
                      <span>跳至</span>
                      <input
                        type="number"
                        min={1}
                        max={totalPages}
                        value={jumpInput}
                        onChange={(e) => setJumpInput(e.target.value)}
                        className="w-[52px] px-xs py-[2px] rounded border border-border-subtle bg-surface text-on-surface font-mono text-center"
                      />
                      <span>页</span>
                    </form>
                  ) : null}
                </div>
              </div>
            </section>
          </>
        )}
      </div>

      {/* 业务详情抽屉 */}
      <RecordDetailDrawer
        open={Boolean(detailRow)}
        title={`${config.recordName}详情${
          detailRow && detailRow[config.primaryKeyColumn]
            ? ` · ${String(detailRow[config.primaryKeyColumn])}`
            : ''
        }`}
        subtitle={`来自「${config.title}」业务台账`}
        row={detailRow}
        columns={config.columns}
        moduleKey={moduleKey}
        allDatasets={allDatasets}
        apiOpts={apiOpts}
        onClose={() => setDetailRow(null)}
      />

      {/* 导入业务数据弹窗 */}
      <ImportTableModal
        open={importOpen}
        apiOpts={apiOpts}
        fixedAlias={config.tableAlias}
        fixedGroup="ecommerce_demo"
        title={`导入${config.recordName}数据`}
        subtitle={`上传新的 ${config.recordName} Excel 或 CSV 文件后，将自动更新到「${config.title}」模块中。`}
        onClose={() => setImportOpen(false)}
        onImported={async (created) => {
          setNotice({
            tone: 'ok',
            text: `已导入「${created.filename}」到${config.title}。`,
          });
          await loadDatasets();
        }}
      />
    </div>
  );
};
