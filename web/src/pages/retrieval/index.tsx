import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AlertCircle,
  BarChart3,
  CheckCircle2,
  FileText,
  Layers,
  Loader2,
  Play,
  Plus,
  RefreshCw,
  Search,
  Sparkles,
  Trash2,
} from 'lucide-react';
import { AssistantFooter } from '@/components/AssistantFooter';
import {
  defaultUiBlockRegistry,
  REGISTERED_CORE_BLOCK_TYPES,
  UiBlockList,
  type UiBlockActionContext,
} from '@/components/ui-blocks';
import { useWorkbench } from '@/context/WorkbenchContext';
import {
  ApiHttpError,
  evaluateKnowledgeRetrieval,
  fetchKnowledgeEvalPresets,
  fetchSessionOperations,
  fetchSessionSnapshot,
  listKnowledgeBases,
  searchKnowledge,
} from '@/services/api';
import type {
  KnowledgeBase,
  KnowledgeEvalResponse,
  KnowledgeSearchResponse,
  OperationsView,
  SessionSnapshotResponse,
} from '@/types/protocol';
import type { ApprovalCardBlock, ApprovalStatus, UiBlock } from '@/types/uiBlocks';

interface EditableEvalCase {
  id: string;
  query: string;
  expectedDocTitle: string;
  expectedKeywordsText: string;
}

function makeEvalRowId(): string {
  return `eval-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
}

function formatPct(value: number): string {
  if (!Number.isFinite(value)) return '0.0%';
  return `${(value * 100).toFixed(1)}%`;
}

function formatScore(value: number | null): string {
  if (typeof value !== 'number' || !Number.isFinite(value)) return '—';
  return value.toFixed(4);
}

/**
 * 检索调试与动态组件注册表（ui_blocks）双 Tab 页面：
 * - Tab 1（默认）：真实混合检索调试（向量分 / 关键词分 / 融合分 / 切片原文 / 可选 indexed 预览）
 * - Tab 2：既有会话投影检验与 ui_blocks 联调沙箱
 */
export default function RetrievalDebugPage() {
  const { connection, activeSession, goToLogin } = useWorkbench();
  const [activeTab, setActiveTab] = useState<'rag' | 'eval' | 'sandbox'>('rag');

  // --- Tab 1: 知识检索调试 ---
  const [bases, setBases] = useState<KnowledgeBase[]>([]);
  const [selectedKbId, setSelectedKbId] = useState<string>('');
  const [query, setQuery] = useState('');
  const [topK, setTopK] = useState(5);
  const [includeIndexed, setIncludeIndexed] = useState(false);
  const [useRerank, setUseRerank] = useState(true);
  const [searching, setSearching] = useState(false);
  const [ragError, setRagError] = useState<{ text: string; needsConfig?: boolean } | null>(null);
  const [searchResult, setSearchResult] = useState<KnowledgeSearchResponse | null>(null);

  // --- Tab 2: 评测指标（Hit@K / MRR@K）---
  const [evalKbId, setEvalKbId] = useState<string>('');
  const [evalTopK, setEvalTopK] = useState(5);
  const [evalUseRerank, setEvalUseRerank] = useState(true);
  const [availableDocTitles, setAvailableDocTitles] = useState<string[]>([]);
  const [evalCases, setEvalCases] = useState<EditableEvalCase[]>([]);
  const [loadingPresets, setLoadingPresets] = useState(false);
  const [presetsLoadedOnce, setPresetsLoadedOnce] = useState(false);
  const [evaluating, setEvaluating] = useState(false);
  const [evalError, setEvalError] = useState<string | null>(null);
  const [evalResult, setEvalResult] = useState<KnowledgeEvalResponse | null>(null);

  // --- Tab 3: 既有会话投影与沙箱 ---
  const [snapshot, setSnapshot] = useState<SessionSnapshotResponse | null>(null);
  const [ops, setOps] = useState<OperationsView | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [sandboxApprovalStatus, setSandboxApprovalStatus] = useState<ApprovalStatus>('pending');
  const [sandboxComment, setSandboxComment] = useState<string | undefined>(undefined);

  const apiOpts = useMemo(
    () => ({ apiBase: connection.apiBase, token: connection.token }),
    [connection.apiBase, connection.token],
  );

  useEffect(() => {
    if (!apiOpts.token.trim()) {
      setBases([]);
      return;
    }
    listKnowledgeBases(apiOpts)
      .then((list) => setBases(list))
      .catch(() => {
        // 检索表单内会呈现详细错误，这里静默忽略下拉加载失败
      });
  }, [apiOpts]);

  const loadEvalPresets = useCallback(
    async (kbOverride?: string) => {
      if (!apiOpts.token.trim()) return;
      const targetKb = kbOverride !== undefined ? kbOverride : evalKbId;
      setLoadingPresets(true);
      setEvalError(null);
      try {
        const res = await fetchKnowledgeEvalPresets(apiOpts, {
          kbId: targetKb || undefined,
          limit: 8,
        });
        setAvailableDocTitles(res.available_doc_titles ?? []);
        setEvalCases(
          res.cases.map((item) => ({
            id: makeEvalRowId(),
            query: item.query,
            expectedDocTitle: item.expected_doc_title || '',
            expectedKeywordsText: (item.expected_keywords ?? []).join(', '),
          })),
        );
        setPresetsLoadedOnce(true);
      } catch (err) {
        setEvalError(err instanceof Error ? err.message : '加载推荐评测用例失败');
      } finally {
        setLoadingPresets(false);
      }
    },
    [apiOpts, evalKbId],
  );

  useEffect(() => {
    if (activeTab === 'eval' && !presetsLoadedOnce && apiOpts.token.trim()) {
      void loadEvalPresets();
    }
  }, [activeTab, apiOpts.token, loadEvalPresets, presetsLoadedOnce]);

  async function handleRunEvaluation() {
    if (!apiOpts.token.trim()) {
      goToLogin();
      return;
    }
    const payloadCases = evalCases
      .map((row) => ({
        query: row.query.trim(),
        expected_doc_title: row.expectedDocTitle.trim() || undefined,
        expected_keywords: row.expectedKeywordsText
          .split(/[,，、;；]+/)
          .map((kw) => kw.trim())
          .filter(Boolean),
      }))
      .filter((c) => c.query.length > 0);

    if (payloadCases.length === 0) {
      setEvalError('请至少填写 1 条有效评测问题和期望文档/关键词。');
      return;
    }

    setEvaluating(true);
    setEvalError(null);
    try {
      const res = await evaluateKnowledgeRetrieval(apiOpts, {
        kb_id: evalKbId || undefined,
        top_k: evalTopK,
        use_rerank: evalUseRerank,
        cases: payloadCases,
      });
      setEvalResult(res);
    } catch (err) {
      setEvalResult(null);
      setEvalError(err instanceof Error ? err.message : '检索评测失败');
    } finally {
      setEvaluating(false);
    }
  }

  async function handleSearch(event: React.FormEvent) {
    event.preventDefault();
    if (!apiOpts.token.trim()) {
      goToLogin();
      return;
    }
    const cleaned = query.trim();
    if (!cleaned) return;
    setSearching(true);
    setRagError(null);
    try {
      const res = await searchKnowledge(apiOpts, {
        kb_id: selectedKbId || undefined,
        query: cleaned,
        top_k: topK,
        include_indexed: includeIndexed,
        use_rerank: useRerank,
      });
      setSearchResult(res);
    } catch (err) {
      setSearchResult(null);
      if (err instanceof ApiHttpError && (err.status === 401 || err.status === 403)) {
        setRagError({
          text:
            err.status === 403
              ? `${err.message}（预览未发布 indexed 文档仅限 admin JWT，取消勾选可检索已发布内容）`
              : err.message,
          needsConfig: true,
        });
      } else {
        setRagError({ text: err instanceof Error ? err.message : '检索失败' });
      }
    } finally {
      setSearching(false);
    }
  }

  async function inspectActiveSession() {
    if (!connection.token.trim()) {
      goToLogin();
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const [snapRes, opsRes] = await Promise.all([
        fetchSessionSnapshot(apiOpts, activeSession.id),
        fetchSessionOperations(apiOpts, activeSession.id),
      ]);
      setSnapshot(snapRes);
      setOps(opsRes);
    } catch (err) {
      setError(err instanceof Error ? err.message : '拉取会话状态失败');
      setSnapshot(null);
      setOps(null);
    } finally {
      setLoading(false);
    }
  }

  const sandboxBlocks = useMemo<UiBlock[]>(
    () => [
      {
        id: 'sandbox-trace',
        type: 'tool_trace',
        defaultExpanded: false,
        totalDurationMs: 1200,
        steps: [
          {
            id: 's1',
            toolName: 'get_metrics',
            label: '查询核心指标 (get_metrics)',
            arguments: { day: '昨天' },
            status: 'success',
            durationMs: 800,
          },
          {
            id: 's2',
            toolName: 'search_knowledge_base',
            label: '检索运营知识库 (search_knowledge_base)',
            arguments: { query: '运营指标口径规范' },
            status: 'success',
            durationMs: 400,
          },
        ],
      },
      {
        id: 'sandbox-kpi',
        type: 'kpi_strip',
        groups: [
          {
            key: 'yesterday',
            title: '整体指标（联调预览）',
            subtitle: '昨天 · 沙箱样例',
            items: [
              { key: 'uv', label: 'UV', value: '12,000', delta: { label: '+12.4%', tone: 'positive' } },
              { key: 'buyers', label: '支付买家', value: '600', delta: { label: '+18.0%', tone: 'positive' } },
              { key: 'gmv', label: 'GMV', value: '¥108,000', delta: { label: '↑35.0%', tone: 'positive' } },
              { key: 'cvr', label: '转化率', value: '5.0%', delta: { label: '↑1.0pp', tone: 'positive' } },
            ],
          },
        ],
      },
      {
        id: 'sandbox-breakdown',
        type: 'breakdown_bars',
        title: '转化率贡献拆解',
        comparisonLabel: '今天 对比 昨天',
        overallChangeLabel: '整体变化 负0.5个百分点',
        overallPolarity: 'negative',
        sourceLabel: '沙箱样例',
        status: 'ok',
        defaultExpanded: true,
        items: [
          {
            key: 'mix',
            label: '流量占比效应',
            valueLabel: '负0.75个百分点',
            ratio: 100,
            polarity: 'negative',
            subtext: '各渠道访客结构权重变化带来的整体转化率变动',
          },
          {
            key: 'rate',
            label: '渠道转化率效应',
            valueLabel: '正0.17个百分点',
            ratio: 22.7,
            polarity: 'positive',
            subtext: '各渠道自身支付转化率变化带来的贡献',
          },
          {
            key: 'interaction',
            label: '交叉项',
            valueLabel: '正0.08个百分点',
            ratio: 10.7,
            polarity: 'positive',
            subtext: '流量占比与渠道转化率同时变动的协同影响',
          },
        ],
        footnote: '效应由服务端计算，页面不重新分解。',
      },
      {
        id: 'sandbox-citations',
        type: 'citations',
        items: [
          {
            id: 'S1',
            title: '净成交统计口径规范',
            source: '运营指标口径规范 v2.4',
            content: '支付转化率 = 昨日去重支付买家数 / 昨日全站独立访客（UV），按自然日 00:00–24:00 统计。',
          },
          {
            id: 'S2',
            title: '渠道转化归因说明',
            source: '大促净成交核算细则',
            content: 'GMV 含满减与优惠券抵扣前应付总额，复盘报告写入正式报表前需由运营负责人审批确认。',
          },
        ],
      },
      {
        id: 'sandbox-approval',
        type: 'approval_card',
        approvalId: 'apr_sandbox_demo',
        sessionId: activeSession.id,
        toolName: 'publish_daily_report',
        title: '发布《昨日运营复盘报告》',
        description: '需人工确认后写入正式运营日报表',
        requestedBy: 'ops_analyst',
        requiredRoles: ['admin'],
        arguments: {
          stat_date: '昨天',
          target_table: 'ops_daily_report_prod',
          gmv_yuan: 108000,
          conversion_pct: 5.0,
        },
        status: sandboxApprovalStatus,
        reviewerId: sandboxApprovalStatus === 'pending' ? undefined : 'admin_reviewer',
        reviewComment: sandboxComment,
      },
    ],
    [activeSession.id, sandboxApprovalStatus, sandboxComment],
  );

  const sandboxActions = useMemo<UiBlockActionContext>(
    () => ({
      onApprove: (_block: ApprovalCardBlock, comment?: string) => {
        setSandboxApprovalStatus('approved');
        setSandboxComment(comment || '核对无误，批准发布。');
      },
      onReject: (_block: ApprovalCardBlock, comment?: string) => {
        setSandboxApprovalStatus('rejected');
        setSandboxComment(comment || '暂不写入，需复核渠道口径。');
      },
    }),
    [],
  );

  return (
    <div className="flex-1 min-h-0 overflow-y-auto p-2xl bg-canvas-bg">
      <div style={{ maxWidth: '960px' }} className="w-full mx-auto flex flex-col gap-lg">
        {/* 顶部 Tab 切换 */}
        <div className="flex items-center gap-xs border-b border-border-subtle pb-sm">
          <button
            type="button"
            onClick={() => setActiveTab('rag')}
            className={`inline-flex items-center gap-xs px-lg py-xs rounded font-label text-label-md transition-colors ${
              activeTab === 'rag'
                ? 'bg-primary text-on-primary'
                : 'text-on-surface-muted hover:bg-surface-subtle hover:text-on-surface'
            }`}
          >
            <Search className="w-4 h-4" aria-hidden="true" />
            <span>知识检索调试</span>
          </button>
          <button
            type="button"
            onClick={() => setActiveTab('eval')}
            className={`inline-flex items-center gap-xs px-lg py-xs rounded font-label text-label-md transition-colors ${
              activeTab === 'eval'
                ? 'bg-primary text-on-primary'
                : 'text-on-surface-muted hover:bg-surface-subtle hover:text-on-surface'
            }`}
          >
            <BarChart3 className="w-4 h-4" aria-hidden="true" />
            <span>评测指标（Hit@5 / MRR@5）</span>
          </button>
          <button
            type="button"
            onClick={() => setActiveTab('sandbox')}
            className={`inline-flex items-center gap-xs px-lg py-xs rounded font-label text-label-md transition-colors ${
              activeTab === 'sandbox'
                ? 'bg-primary text-on-primary'
                : 'text-on-surface-muted hover:bg-surface-subtle hover:text-on-surface'
            }`}
          >
            <Layers className="w-4 h-4" aria-hidden="true" />
            <span>会话状态与 ui_blocks 沙箱</span>
          </button>
        </div>

        {activeTab === 'rag' ? (
          <>
            {/* 查询配置卡片 */}
            <section className="bg-surface border border-border-subtle rounded-md shadow-sm p-xl flex flex-col gap-md">
              <div>
                <h1 className="m-0 font-headline text-headline-md text-on-surface">
                  混合检索调试（BM25 + 语义向量 + RRF）
                </h1>
                <p className="m-0 mt-xs font-label text-label-sm text-on-surface-muted">
                  直接观测 Top-K 命中切片、来源文档名与三路分数（向量分 / 关键词分 / 融合分）。默认仅查已发布生效视图。
                </p>
              </div>

              <form onSubmit={(e) => void handleSearch(e)} className="flex flex-col gap-md">
                <div className="flex flex-wrap gap-md">
                  <select
                    aria-label="选择知识库"
                    value={selectedKbId}
                    onChange={(e) => setSelectedKbId(e.target.value)}
                    className="w-56 rounded border border-border-subtle bg-surface px-md py-sm text-body-sm text-on-surface focus:outline-none focus:border-primary"
                  >
                    <option value="">全部可见知识库</option>
                    {bases.map((kb) => (
                      <option key={kb.kb_id} value={kb.kb_id}>
                        {kb.name}（已发布 {kb.published_doc_count}）
                      </option>
                    ))}
                  </select>

                  <input
                    type="text"
                    value={query}
                    onChange={(e) => setQuery(e.target.value)}
                    placeholder="输入检索词或同义改写问题，例如：退款扣减后的成交额怎么算？"
                    className="flex-1 min-w-[260px] rounded border border-border-subtle bg-surface px-md py-sm text-body-sm text-on-surface placeholder:text-on-surface-muted focus:outline-none focus:border-primary focus:ring-2 focus:ring-primary/15"
                  />

                  <button
                    type="submit"
                    disabled={searching || !query.trim()}
                    className="inline-flex items-center gap-xs px-lg py-sm rounded bg-primary text-on-primary hover:bg-primary-hover disabled:opacity-50 font-label text-label-md whitespace-nowrap"
                  >
                    {searching ? (
                      <Loader2 className="w-4 h-4 animate-spin" aria-hidden="true" />
                    ) : (
                      <Search className="w-4 h-4" aria-hidden="true" />
                    )}
                    <span>执行检索</span>
                  </button>
                </div>

                <div className="flex flex-wrap items-center gap-xl text-label-sm font-label text-on-surface-muted">
                  <label className="inline-flex items-center gap-xs">
                    <span>Top-K</span>
                    <input
                      type="number"
                      min={1}
                      max={20}
                      value={topK}
                      onChange={(e) => setTopK(Math.max(1, Math.min(20, Number(e.target.value) || 5)))}
                      className="w-16 rounded border border-border-subtle bg-canvas-bg px-sm py-[2px] font-mono text-mono-sm text-on-surface tabular-nums"
                    />
                  </label>

                  <label className="inline-flex items-center gap-xs cursor-pointer select-none">
                    <input
                      type="checkbox"
                      checked={includeIndexed}
                      onChange={(e) => setIncludeIndexed(e.target.checked)}
                      className="rounded border-border-subtle text-primary focus:ring-primary"
                    />
                    <span>包含未发布（indexed）预览（仅 admin）</span>
                  </label>

                  <label className="inline-flex items-center gap-xs cursor-pointer select-none">
                    <input
                      type="checkbox"
                      checked={useRerank}
                      onChange={(e) => setUseRerank(e.target.checked)}
                      className="rounded border-border-subtle text-primary focus:ring-primary"
                    />
                    <span>启用语义精排（Rerank）</span>
                  </label>
                </div>
              </form>

              {ragError ? (
                <div className="rounded bg-warning-container/70 border border-warning-border px-md py-sm flex items-center justify-between gap-md text-body-sm text-on-warning-container">
                  <div className="flex items-center gap-sm min-w-0">
                    <AlertCircle className="w-4 h-4 shrink-0" aria-hidden="true" />
                    <span className="break-words">{ragError.text}</span>
                  </div>
                  {ragError.needsConfig ? (
                    <button
                      type="button"
                      onClick={goToLogin}
                      className="inline-flex items-center gap-xs px-sm py-[2px] rounded bg-primary text-on-primary text-label-sm shrink-0"
                    >
                      <span>重新登录</span>
                    </button>
                  ) : null}
                </div>
              ) : null}
            </section>

            {/* 检索结果区 */}
            {searchResult ? (
              <section className="flex flex-col gap-md">
                <div className="rounded-md bg-surface border border-border-subtle px-lg py-sm flex flex-wrap items-center justify-between gap-md font-label text-label-sm text-on-surface-muted tabular-nums">
                  <div className="flex flex-wrap items-center gap-md">
                    <span>命中 {searchResult.hits.length} 条</span>
                    <span>BM25 候选 {searchResult.bm25_candidates}</span>
                    <span>向量候选 {searchResult.vector_candidates}</span>
                    <span>耗时 {searchResult.elapsed_ms.toFixed(1)} ms</span>
                  </div>
                  <div className="font-mono text-mono-sm">
                    {searchResult.backend} · {searchResult.embedding_model} ({searchResult.embedding_dims}d)
                    {searchResult.reranker_model ? ` · rerank: ${searchResult.reranker_model}` : ''}
                  </div>
                </div>

                {searchResult.hits.length === 0 ? (
                  <div className="rounded-md border border-dashed border-border-subtle bg-surface p-2xl text-center text-body-md text-on-surface-muted">
                    未检索到符合权限与状态范围的切片。请确认文档是否已发布或切换知识库重试。
                  </div>
                ) : (
                  searchResult.hits.map((hit, idx) => (
                    <article
                      key={hit.chunk_id}
                      className="rounded-md border border-border-subtle bg-surface shadow-sm p-lg flex flex-col gap-sm"
                    >
                      <div className="flex flex-wrap items-start justify-between gap-md">
                        <div className="flex flex-wrap items-center gap-xs min-w-0">
                          <span className="px-xs py-[1px] rounded-sm bg-success-container text-on-success-container font-mono text-mono-sm">
                            [S{idx + 1}]
                          </span>
                          <span className="font-mono text-mono-sm text-on-surface-muted">
                            {hit.citation_id}
                          </span>
                          <FileText className="w-4 h-4 text-primary shrink-0" aria-hidden="true" />
                          <h2 className="m-0 font-headline text-headline-sm text-on-surface">
                            {hit.doc_title}
                          </h2>
                          <span
                            className={`px-sm py-[1px] rounded-full border font-label text-label-sm ${
                              hit.doc_status === 'published'
                                ? 'bg-success-container text-on-success-container border-success/20'
                                : 'bg-warning-container text-on-warning-container border-warning-border'
                            }`}
                          >
                            {hit.doc_status === 'published' ? '已发布' : '待发布预览'}
                          </span>
                        </div>
                        <span className="font-label text-label-sm text-on-surface-muted">
                          {hit.kb_name ? `${hit.kb_name} · ` : ''}
                          {hit.source}
                        </span>
                      </div>

                      {/* 三路分数条 */}
                      <div className="grid grid-cols-3 sm:grid-cols-4 gap-sm">
                        <div className="rounded bg-canvas-bg border border-border-subtle px-md py-xs">
                          <div className="font-label text-label-sm text-on-surface-muted">向量分</div>
                          <div className="font-mono text-mono-sm text-on-surface tabular-nums">
                            {formatScore(hit.vector_score)}
                            {hit.vector_rank ? ` (#${hit.vector_rank})` : ''}
                          </div>
                        </div>
                        <div className="rounded bg-canvas-bg border border-border-subtle px-md py-xs">
                          <div className="font-label text-label-sm text-on-surface-muted">关键词分 (BM25)</div>
                          <div className="font-mono text-mono-sm text-on-surface tabular-nums">
                            {formatScore(hit.bm25_score)}
                            {hit.bm25_rank ? ` (#${hit.bm25_rank})` : ''}
                          </div>
                        </div>
                        <div className="rounded bg-primary-container/60 border border-primary/20 px-md py-xs">
                          <div className="font-label text-label-sm text-on-primary-container">融合分 (RRF)</div>
                          <div className="font-mono text-mono-sm text-on-primary-container tabular-nums">
                            {formatScore(hit.fused_score)}
                          </div>
                        </div>
                        {typeof hit.rerank_score === 'number' ? (
                          <div className="rounded bg-canvas-bg border border-border-subtle px-md py-xs">
                            <div className="font-label text-label-sm text-on-surface-muted">Rerank 分</div>
                            <div className="font-mono text-mono-sm text-on-surface tabular-nums">
                              {formatScore(hit.rerank_score)}
                            </div>
                          </div>
                        ) : null}
                      </div>

                      <pre className="m-0 p-md rounded bg-canvas-bg border border-border-subtle font-body text-body-sm text-on-surface whitespace-pre-wrap break-words leading-relaxed">
                        {hit.content}
                      </pre>
                    </article>
                  ))
                )}
              </section>
            ) : null}
          </>
        ) : activeTab === 'eval' ? (
          <>
            {/* Tab 2：检索质量评测（Hit@K / MRR@K + 三路召回对比） */}
            <section className="bg-surface border border-border-subtle rounded-md shadow-sm p-xl flex flex-col gap-md">
              <div className="flex flex-wrap items-start justify-between gap-md">
                <div>
                  <h1 className="m-0 font-headline text-headline-md text-on-surface">
                    检索质量评测（命中率@{evalTopK} &amp; MRR@{evalTopK}）
                  </h1>
                  <p className="m-0 mt-xs font-label text-label-sm text-on-surface-muted">
                    使用真实知识库批量执行评测，对比「混合检索 RRF / 纯语义向量 / 纯 BM25」在 Top-{evalTopK} 的命中率与首位倒数排名均值。
                  </p>
                </div>

                <div className="flex flex-wrap items-center gap-sm">
                  <button
                    type="button"
                    disabled={loadingPresets || evaluating}
                    onClick={() => void loadEvalPresets()}
                    className="inline-flex items-center gap-xs px-md py-xs rounded border border-border-subtle bg-surface text-on-surface hover:bg-surface-subtle disabled:opacity-50 font-label text-label-sm"
                  >
                    {loadingPresets ? (
                      <Loader2 className="w-3.5 h-3.5 animate-spin" aria-hidden="true" />
                    ) : (
                      <Sparkles className="w-3.5 h-3.5 text-primary" aria-hidden="true" />
                    )}
                    <span>刷新推荐评测集</span>
                  </button>
                  <button
                    type="button"
                    disabled={evaluating || evalCases.length === 0}
                    onClick={() => void handleRunEvaluation()}
                    className="inline-flex items-center gap-xs px-lg py-xs rounded bg-primary text-on-primary hover:bg-primary-hover disabled:opacity-50 font-label text-label-md"
                  >
                    {evaluating ? (
                      <Loader2 className="w-4 h-4 animate-spin" aria-hidden="true" />
                    ) : (
                      <Play className="w-4 h-4" aria-hidden="true" />
                    )}
                    <span>{evaluating ? '评测运行中…' : '运行评测'}</span>
                  </button>
                </div>
              </div>

              <div className="flex flex-wrap items-center gap-lg text-label-sm font-label text-on-surface-muted">
                <select
                  aria-label="评测知识库范围"
                  value={evalKbId}
                  onChange={(e) => {
                    const nextKb = e.target.value;
                    setEvalKbId(nextKb);
                    void loadEvalPresets(nextKb);
                  }}
                  className="w-60 rounded border border-border-subtle bg-surface px-md py-xs text-body-sm text-on-surface focus:outline-none focus:border-primary"
                >
                  <option value="">全部可见知识库</option>
                  {bases.map((kb) => (
                    <option key={kb.kb_id} value={kb.kb_id}>
                      {kb.name}（已发布 {kb.published_doc_count}）
                    </option>
                  ))}
                </select>

                <label className="inline-flex items-center gap-xs">
                  <span>Top-K</span>
                  <input
                    type="number"
                    min={1}
                    max={20}
                    value={evalTopK}
                    onChange={(e) =>
                      setEvalTopK(Math.max(1, Math.min(20, Number(e.target.value) || 5)))
                    }
                    className="w-16 rounded border border-border-subtle bg-canvas-bg px-sm py-[2px] font-mono text-mono-sm text-on-surface tabular-nums"
                  />
                </label>

                <label className="inline-flex items-center gap-xs cursor-pointer select-none">
                  <input
                    type="checkbox"
                    checked={evalUseRerank}
                    onChange={(e) => setEvalUseRerank(e.target.checked)}
                    className="rounded border-border-subtle text-primary focus:ring-primary"
                  />
                  <span>启用语义精排（Rerank）</span>
                </label>
              </div>

              <datalist id="eval-available-doc-titles">
                {availableDocTitles.map((title) => (
                  <option key={title} value={title} />
                ))}
              </datalist>

              {/* 可编辑评测用例表 */}
              <div className="rounded border border-border-subtle overflow-hidden">
                <div className="bg-canvas-bg px-md py-xs border-b border-border-subtle flex items-center justify-between gap-sm">
                  <span className="font-label text-label-sm text-on-surface-muted">
                    评测用例清单（共 {evalCases.length} 题 · 「期望文档标题」选填，不限文档请留空；关键词忽略空格差异）
                  </span>
                  <button
                    type="button"
                    onClick={() =>
                      setEvalCases((prev) => [
                        ...prev,
                        { id: makeEvalRowId(), query: '', expectedDocTitle: '', expectedKeywordsText: '' },
                      ])
                    }
                    className="inline-flex items-center gap-xs px-sm py-[2px] rounded text-primary hover:bg-primary/10 font-label text-label-sm shrink-0"
                  >
                    <Plus className="w-3.5 h-3.5" aria-hidden="true" />
                    <span>添加用例</span>
                  </button>
                </div>

                {evalCases.length > 0 ? (
                  <div className="hidden md:grid md:grid-cols-[28px_1fr_190px_190px_32px] gap-sm px-md py-xs bg-canvas-bg/60 border-b border-border-subtle font-label text-[11px] text-on-surface-muted">
                    <span>#</span>
                    <span>查询问题</span>
                    <span>期望文档标题（选填，下拉可选）</span>
                    <span>期望关键词（逗号分隔，忽略空格）</span>
                    <span />
                  </div>
                ) : null}

                {evalCases.length === 0 ? (
                  <div className="p-lg text-center text-body-sm text-on-surface-muted">
                    {loadingPresets
                      ? '正在基于已发布文档生成推荐评测用例…'
                      : '暂无评测用例，可点击「刷新推荐评测集」或「添加用例」。'}
                  </div>
                ) : (
                  <div className="divide-y divide-border-subtle max-h-[280px] overflow-y-auto">
                    {evalCases.map((row, idx) => (
                      <div
                        key={row.id}
                        className="px-md py-sm grid grid-cols-1 md:grid-cols-[28px_1fr_190px_190px_32px] gap-sm items-center bg-surface"
                      >
                        <span className="font-mono text-mono-sm text-on-surface-muted tabular-nums">
                          #{idx + 1}
                        </span>
                        <input
                          type="text"
                          value={row.query}
                          placeholder="输入测试问题，例如：公网IP是什么？"
                          onChange={(e) => {
                            const val = e.target.value;
                            setEvalCases((prev) =>
                              prev.map((item) => (item.id === row.id ? { ...item, query: val } : item)),
                            );
                          }}
                          className="rounded border border-border-subtle bg-canvas-bg px-sm py-xs text-body-sm text-on-surface focus:outline-none focus:border-primary"
                        />
                        <input
                          type="text"
                          list="eval-available-doc-titles"
                          value={row.expectedDocTitle}
                          placeholder={
                            availableDocTitles[0]
                              ? `留空不限，如：${availableDocTitles[0]}`
                              : '留空不限文档标题'
                          }
                          onChange={(e) => {
                            const val = e.target.value;
                            setEvalCases((prev) =>
                              prev.map((item) =>
                                item.id === row.id ? { ...item, expectedDocTitle: val } : item,
                              ),
                            );
                          }}
                          className="rounded border border-border-subtle bg-canvas-bg px-sm py-xs text-body-sm text-on-surface focus:outline-none focus:border-primary"
                        />
                        <input
                          type="text"
                          value={row.expectedKeywordsText}
                          placeholder="期望关键词（忽略空格）"
                          onChange={(e) => {
                            const val = e.target.value;
                            setEvalCases((prev) =>
                              prev.map((item) =>
                                item.id === row.id
                                  ? { ...item, expectedKeywordsText: val }
                                  : item,
                              ),
                            );
                          }}
                          className="rounded border border-border-subtle bg-canvas-bg px-sm py-xs text-body-sm text-on-surface focus:outline-none focus:border-primary"
                        />
                        <button
                          type="button"
                          aria-label={`删除第 ${idx + 1} 条评测用例`}
                          onClick={() =>
                            setEvalCases((prev) => prev.filter((item) => item.id !== row.id))
                          }
                          className="p-xs rounded text-on-surface-muted hover:text-error hover:bg-error-container/60"
                        >
                          <Trash2 className="w-4 h-4" aria-hidden="true" />
                        </button>
                      </div>
                    ))}
                  </div>
                )}
              </div>

              {evalError ? (
                <div className="rounded bg-warning-container/70 border border-warning-border px-md py-sm flex items-center gap-sm text-body-sm text-on-warning-container">
                  <AlertCircle className="w-4 h-4 shrink-0" aria-hidden="true" />
                  <span className="break-words">{evalError}</span>
                </div>
              ) : null}
            </section>

            {/* 评测结果展示区 */}
            {evalResult ? (
              <section className="flex flex-col gap-md">
                {/* 1. 核心指标卡：Hit@K / MRR@K / 平均耗时 */}
                <div className="grid grid-cols-1 sm:grid-cols-3 gap-md">
                  <div className="rounded-md border border-primary/25 bg-surface shadow-sm p-lg">
                    <div className="font-label text-label-sm text-on-surface-muted">
                      命中率@{evalResult.top_k}（Hit@{evalResult.top_k}）
                    </div>
                    <div className="mt-xs font-headline text-[28px] leading-[34px] font-semibold text-primary tabular-nums">
                      {formatPct(evalResult.hit_rate_at_k)}
                    </div>
                    <div className="mt-xs font-label text-label-sm text-on-surface-muted tabular-nums">
                      命中 {evalResult.hit_count} / {evalResult.total_cases} 题 · Top-{evalResult.top_k} 内命中相关切片占比
                    </div>
                  </div>

                  <div className="rounded-md border border-border-subtle bg-surface shadow-sm p-lg">
                    <div className="font-label text-label-sm text-on-surface-muted">
                      MRR@{evalResult.top_k}（平均倒数排名）
                    </div>
                    <div className="mt-xs font-headline text-[28px] leading-[34px] font-semibold text-on-surface tabular-nums">
                      {evalResult.mrr_at_k.toFixed(4)}
                    </div>
                    <div className="mt-xs font-label text-label-sm text-on-surface-muted">
                      越接近 1.0 表示正确答案越稳居第 1 位（mean of 1/rank）
                    </div>
                  </div>

                  <div className="rounded-md border border-border-subtle bg-surface shadow-sm p-lg">
                    <div className="font-label text-label-sm text-on-surface-muted">
                      平均单题检索耗时
                    </div>
                    <div className="mt-xs font-headline text-[28px] leading-[34px] font-semibold text-on-surface tabular-nums">
                      {evalResult.avg_latency_ms.toFixed(1)} ms
                    </div>
                    <div className="mt-xs font-mono text-mono-sm text-on-surface-muted truncate">
                      {evalResult.backend} · {evalResult.embedding_model} ({evalResult.embedding_dims}d)
                      {evalResult.reranker_model ? ` + ${evalResult.reranker_model}` : ''}
                    </div>
                  </div>
                </div>

                {/* 2. 三路召回对比条（混合 vs 纯向量 vs 纯 BM25） */}
                <div className="rounded-md border border-border-subtle bg-surface shadow-sm p-lg flex flex-col gap-md">
                  <div className="flex flex-wrap items-center justify-between gap-sm">
                    <h2 className="m-0 font-headline text-headline-sm text-on-surface">
                      三路召回对比（同批次真实结果）
                    </h2>
                    <span className="font-label text-label-sm text-on-surface-muted tabular-nums">
                      总耗时 {evalResult.elapsed_ms.toFixed(1)} ms
                    </span>
                  </div>

                  <div className="flex flex-col gap-sm">
                    {evalResult.mode_comparison.map((item) => (
                      <div
                        key={item.mode}
                        className={`rounded border p-md flex flex-col gap-xs ${
                          item.mode === 'hybrid'
                            ? 'border-primary/30 bg-primary-container/25'
                            : 'border-border-subtle bg-canvas-bg'
                        }`}
                      >
                        <div className="flex flex-wrap items-center justify-between gap-sm">
                          <span className="font-label text-label-md font-medium text-on-surface">
                            {item.label}
                          </span>
                          <div className="flex items-center gap-lg font-mono text-mono-sm tabular-nums">
                            <span>
                              Hit@{evalResult.top_k}: <strong>{formatPct(item.hit_rate_at_k)}</strong> ({item.hit_count}/{item.total_cases})
                            </span>
                            <span>
                              MRR@{evalResult.top_k}: <strong>{item.mrr_at_k.toFixed(4)}</strong>
                            </span>
                          </div>
                        </div>
                        <div className="grid grid-cols-1 sm:grid-cols-2 gap-md pt-xs">
                          <div>
                            <div className="h-2 rounded-full bg-border-subtle/60 overflow-hidden">
                              <div
                                className="h-full rounded-full bg-primary transition-all"
                                style={{ width: `${Math.max(2, Math.round(item.hit_rate_at_k * 100))}%` }}
                              />
                            </div>
                            <div className="mt-1 font-label text-[11px] text-on-surface-muted">
                              Hit@{evalResult.top_k}
                            </div>
                          </div>
                          <div>
                            <div className="h-2 rounded-full bg-border-subtle/60 overflow-hidden">
                              <div
                                className="h-full rounded-full bg-sidebar-bg transition-all"
                                style={{ width: `${Math.max(2, Math.round(item.mrr_at_k * 100))}%` }}
                              />
                            </div>
                            <div className="mt-1 font-label text-[11px] text-on-surface-muted">
                              MRR@{evalResult.top_k}
                            </div>
                          </div>
                        </div>
                      </div>
                    ))}
                  </div>
                </div>

                {/* 3. 逐题命中与排名明细 */}
                <div className="rounded-md border border-border-subtle bg-surface shadow-sm overflow-hidden">
                  <div className="px-lg py-md border-b border-border-subtle flex items-center justify-between">
                    <h2 className="m-0 font-headline text-headline-sm text-on-surface">
                      逐题命中与倒数排名明细
                    </h2>
                    <span className="font-label text-label-sm text-on-surface-muted">
                      展示混合首位命中排名、RR 及单路排名对比
                    </span>
                  </div>
                  <div className="overflow-x-auto">
                    <table className="w-full border-collapse text-left">
                      <thead>
                        <tr className="bg-canvas-bg border-b border-border-subtle font-label text-label-sm text-on-surface-muted">
                          <th className="px-md py-sm font-medium">查询问题与期望目标</th>
                          <th className="px-md py-sm font-medium whitespace-nowrap">混合排名</th>
                          <th className="px-md py-sm font-medium whitespace-nowrap">RR@{evalResult.top_k}</th>
                          <th className="px-md py-sm font-medium whitespace-nowrap">向量 / BM25</th>
                          <th className="px-md py-sm font-medium">Top-1 命中预览</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-border-subtle text-body-sm">
                        {evalResult.cases.map((c, idx) => (
                          <tr key={`${c.query}-${idx}`} className="align-top hover:bg-canvas-bg/60">
                            <td className="px-md py-sm max-w-[300px]">
                              <div className="font-medium text-on-surface">{c.query}</div>
                              <div className="mt-1 font-label text-[12px] text-on-surface-muted">
                                {c.expected_summary}
                              </div>
                            </td>
                            <td className="px-md py-sm whitespace-nowrap">
                              <span
                                className={`inline-flex items-center px-sm py-[2px] rounded-full border font-mono text-mono-sm tabular-nums ${
                                  c.hit
                                    ? 'bg-success-container text-on-success-container border-success/20'
                                    : 'bg-error-container text-error border-error-border'
                                }`}
                              >
                                {c.first_hit_rank ? `#${c.first_hit_rank}` : '未命中'}
                              </span>
                            </td>
                            <td className="px-md py-sm font-mono text-mono-sm text-on-surface tabular-nums whitespace-nowrap">
                              {c.reciprocal_rank.toFixed(4)}
                            </td>
                            <td className="px-md py-sm font-mono text-mono-sm text-on-surface-muted tabular-nums whitespace-nowrap">
                              {c.vector_rank ? `#${c.vector_rank}` : '—'} /{' '}
                              {c.bm25_rank ? `#${c.bm25_rank}` : '—'}
                            </td>
                            <td className="px-md py-sm max-w-[320px]">
                              <div className="font-label text-[12px] font-medium text-on-surface truncate">
                                {c.top_hit_title || '无命中'}
                                {c.top_hit_chunk_id ? (
                                  <span className="ml-xs font-mono text-on-surface-muted">
                                    ({c.top_hit_chunk_id})
                                  </span>
                                ) : null}
                              </div>
                              {c.top_hit_snippet ? (
                                <div className="mt-1 text-[12px] text-on-surface-muted line-clamp-2">
                                  {c.top_hit_snippet}
                                </div>
                              ) : null}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              </section>
            ) : null}
          </>
        ) : (
          <>
            {/* 既有 Tab 2：实时会话投影检验 */}
            <section className="bg-surface border border-border-subtle rounded-md shadow-sm p-xl flex flex-col gap-md">
              <div className="flex flex-wrap items-center justify-between gap-md">
                <div>
                  <h1 className="m-0 font-headline text-headline-md text-on-surface">
                    会话状态与业务投影检验
                  </h1>
                  <p className="m-0 mt-xs font-label text-label-sm text-on-surface-muted font-mono">
                    当前会话 ID：{activeSession.id}
                  </p>
                </div>
                <button
                  type="button"
                  disabled={loading}
                  onClick={() => void inspectActiveSession()}
                  className="inline-flex items-center gap-xs px-md py-xs rounded bg-primary text-on-primary hover:bg-primary-hover disabled:opacity-55 transition-colors duration-state-change font-label text-label-md"
                >
                  <RefreshCw className={`w-4 h-4 ${loading ? 'animate-spin' : ''}`} aria-hidden="true" />
                  <span>拉取实时状态</span>
                </button>
              </div>

              {error ? (
                <div className="rounded bg-warning-container/50 border border-warning-border px-md py-sm text-body-sm text-on-warning-container">
                  {error}
                </div>
              ) : null}

              {snapshot ? (
                <div className="grid grid-cols-1 sm:grid-cols-3 gap-md">
                  <div className="rounded border border-border-subtle bg-canvas-bg p-md">
                    <div className="font-label text-label-sm text-on-surface-muted">Checkpoint 状态</div>
                    <div className="font-mono text-mono-md text-on-surface mt-xs">{snapshot.status}</div>
                  </div>
                  <div className="rounded border border-border-subtle bg-canvas-bg p-md">
                    <div className="font-label text-label-sm text-on-surface-muted">图名称 / 身份</div>
                    <div className="font-mono text-mono-sm text-on-surface mt-xs truncate">
                      {snapshot.graph_name} · {snapshot.user_id}
                    </div>
                  </div>
                  <div className="rounded border border-border-subtle bg-canvas-bg p-md">
                    <div className="font-label text-label-sm text-on-surface-muted">已投影指标天数</div>
                    <div className="font-mono text-mono-md text-on-surface mt-xs tabular-nums">
                      {ops?.metrics.length ?? 0} 天 · 转化拆解 {ops?.conversion.status ?? '—'}
                    </div>
                  </div>
                </div>
              ) : null}
            </section>

            {/* 动态组件注册表（ui_blocks）交互式沙箱 */}
            <section className="bg-surface border border-border-subtle rounded-md shadow-sm p-xl flex flex-col gap-md">
              <div className="flex flex-wrap items-center justify-between gap-md pb-md border-b border-border-subtle">
                <div className="flex items-center gap-sm">
                  <Layers className="w-[18px] h-[18px] text-primary" aria-hidden="true" />
                  <div>
                    <h2 className="m-0 font-headline text-headline-md text-on-surface">
                      动态组件注册表（ui_blocks）联调预览
                    </h2>
                    <p className="m-0 mt-xs font-label text-label-sm text-on-surface-muted">
                      已注册 {defaultUiBlockRegistry.listTypes().length} 类核心块：{REGISTERED_CORE_BLOCK_TYPES.join(' / ')}
                    </p>
                  </div>
                </div>

                <div className="flex items-center gap-xs">
                  {(['pending', 'approved', 'rejected'] as ApprovalStatus[]).map((state) => (
                    <button
                      key={state}
                      type="button"
                      onClick={() => {
                        setSandboxApprovalStatus(state);
                        setSandboxComment(
                          state === 'pending'
                            ? undefined
                            : state === 'approved'
                              ? '核对无误，批准发布。'
                              : '口径待复核，暂不写入。',
                        );
                      }}
                      className={`px-sm py-[3px] rounded border text-label-sm font-mono transition-colors ${
                        sandboxApprovalStatus === state
                          ? 'bg-primary text-on-primary border-primary'
                          : 'bg-surface text-on-surface-muted border-border-subtle hover:bg-surface-subtle'
                      }`}
                    >
                      {state}
                    </button>
                  ))}
                </div>
              </div>

              <div className="flex flex-col gap-md">
                <UiBlockList blocks={sandboxBlocks} context={sandboxActions} />
                <AssistantFooter
                  copyText="联调沙箱示例正文：展示无 Token 时隐藏与有 Token 时展示的元信息行。"
                  meta={{ status: 'completed', durationMs: 1200, totalTokens: 842 }}
                />
                <div className="inline-flex items-center gap-xs text-label-sm text-on-surface-muted">
                  <CheckCircle2 className="w-3.5 h-3.5 text-success" aria-hidden="true" />
                  <span>注：此页面仅用于注册表组件联调，真实对话页严格仅渲染服务端返回数据。</span>
                </div>
              </div>
            </section>
          </>
        )}
      </div>
    </div>
  );
}
