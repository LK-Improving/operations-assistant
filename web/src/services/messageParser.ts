import type {
  ApprovalDetailResponse,
  CitationsView,
  DailyMetric,
  OperationsView,
  TablePreviewItem,
  TablePreviewView,
  ToolMetricsReceipt,
} from '@/types/protocol';
import type { OperationsFrameMeta } from '@/services/api';
import type {
  ApprovalStatus,
  BreakdownBarItem,
  BreakdownBarsBlock,
  CitationItem,
  CitationsBlock,
  KpiDelta,
  KpiStripBlock,
  KpiStripGroup,
  TablePreviewBlock,
  ToolTraceStep,
} from '@/types/uiBlocks';

const TOOL_LABELS: Record<string, string> = {
  get_metrics: '查询核心指标',
  get_channel_metrics: '查询分渠道指标',
  search_knowledge_base: '检索运营知识库',
  inspect_table: '查看上传表格结构',
  load_skill: '加载业务技能规范',
  recall_user_memory: '检索历史偏好记忆',
  query_table: '查询上传数据表',
  query_table_sql: '查询上传数据表',
  publish_operations_report: '发布运营复盘报告',
};

export function formatToolLabel(toolName: string): string {
  const label = TOOL_LABELS[toolName];
  return label ? `${label} (${toolName})` : toolName;
}

export function formatToolStepDescription(step: ToolTraceStep): string {
  const args = step.arguments ?? {};
  const day = typeof args.day === 'string' ? args.day : undefined;
  if (step.toolName === 'get_metrics') {
    return day ? `调用核心指标汇总（${day}）` : '调用核心指标汇总';
  }
  if (step.toolName === 'get_channel_metrics') {
    return day ? `查询分渠道流量与转化明细（${day}）` : '查询分渠道流量与转化明细';
  }
  if (step.toolName === 'search_knowledge_base') {
    const query = typeof args.query === 'string' ? args.query : '';
    return query ? `检索运营知识库：「${query}」` : '检索运营知识库';
  }
  if (step.toolName === 'inspect_table') {
    const att = typeof args.attachment_id === 'string' ? args.attachment_id : '';
    const sheet = typeof args.sheet === 'string' ? args.sheet : '';
    return sheet ? `查看附件结构（${att} · Sheet: ${sheet}）` : `查看附件结构（${att}）`;
  }
  if (step.toolName === 'query_table') {
    const sheet = typeof args.sheet === 'string' ? args.sheet : '';
    return sheet ? `执行只读 SQL 查询（Sheet: ${sheet}）` : '执行只读 SQL 查询上传表格';
  }
  if (step.toolName === 'publish_operations_report') {
    const title = typeof args.title === 'string' ? args.title : '';
    return title ? `提交待审批复盘报告《${title}》` : '提交待审批复盘报告';
  }
  const argSummary = summarizeArgumentsInline(args);
  return argSummary ? `${step.label} · ${argSummary}` : step.label;
}

export function summarizeArgumentsInline(args: Record<string, unknown>): string {
  const entries = Object.entries(args).filter(([, v]) => v !== undefined && v !== null && v !== '');
  if (entries.length === 0) return '';
  return entries
    .slice(0, 3)
    .map(([k, v]) => {
      const rendered = typeof v === 'string' ? v : JSON.stringify(v);
      return `${k}: ${rendered.length > 28 ? `${rendered.slice(0, 28)}…` : rendered}`;
    })
    .join(' · ');
}

/**
 * 彻底移除后端回答中的原始 JSON 代码块（如 ```json\n{...}\n```），
 * 同时在流式输出阶段隐藏尚未闭合的 JSON 代码块前缀，防止原始 JSON 闪烁。
 */
export function sanitizeAssistantText(raw: string, isStreaming = false): string {
  if (!raw) return '';
  let text = raw.replace(/\r\n/g, '\n');

  // 1. 移除所有闭合的 ```json ... ``` 代码块（不区分大小写）
  text = text.replace(/```[ \t]*json\b[\s\S]*?```[ \t]*\n?/gi, '');

  // 2. 移除未标注语言但内容为纯 JSON 对象或数组的闭合代码块
  text = text.replace(/```[ \t]*\n([\s\S]*?)```[ \t]*\n?/g, (full, inner: string) => {
    const trimmed = inner.trim();
    if (
      (trimmed.startsWith('{') && trimmed.endsWith('}')) ||
      (trimmed.startsWith('[') && trimmed.endsWith(']'))
    ) {
      try {
        JSON.parse(trimmed);
        return '';
      } catch {
        return full;
      }
    }
    return full;
  });

  // 3. 流式阶段：隐藏尚未闭合的 JSON 围栏及其前缀
  if (isStreaming) {
    const unclosedJsonFence = text.search(/```[ \t]*json\b[\s\S]*$/i);
    if (unclosedJsonFence >= 0) {
      text = text.slice(0, unclosedJsonFence);
    } else {
      const unclosedRawJson = text.search(/```[ \t]*\n[ \t]*[\[{][\s\S]*$/);
      if (unclosedRawJson >= 0) {
        text = text.slice(0, unclosedRawJson);
      } else {
        // 避免开头刚流到 "`" / "``" / "```" / "```j" / "```js" / "```jso" 时闪现围栏字符
        text = text.replace(/(?:^|\n)(?:`{1,3}|```[ \t]*(?:j|js|jso|json)?)[ \t]*$/i, '');
      }
    }
  }

  return text.replace(/^\s+/, '').replace(/\n{3,}/g, '\n\n').trimEnd();
}

export function formatDurationMs(durationMs?: number): string | null {
  if (typeof durationMs !== 'number' || !Number.isFinite(durationMs) || durationMs < 0) {
    return null;
  }
  if (durationMs < 1000) {
    return `${Math.round(durationMs)}ms`;
  }
  return `${(durationMs / 1000).toFixed(1)}s`;
}

export interface TokenUsageSummary {
  totalTokens?: number;
  promptTokens?: number;
  completionTokens?: number;
}

export function extractTokenUsage(usage: unknown): TokenUsageSummary {
  if (!usage || typeof usage !== 'object') return {};
  const record = usage as Record<string, unknown>;
  const promptTokens =
    typeof record.prompt_tokens === 'number' && record.prompt_tokens > 0
      ? record.prompt_tokens
      : undefined;
  const completionTokens =
    typeof record.completion_tokens === 'number' && record.completion_tokens > 0
      ? record.completion_tokens
      : undefined;
  let totalTokens =
    typeof record.total_tokens === 'number' && record.total_tokens > 0
      ? record.total_tokens
      : undefined;

  if (totalTokens === undefined && (promptTokens !== undefined || completionTokens !== undefined)) {
    const sum = (promptTokens ?? 0) + (completionTokens ?? 0);
    if (sum > 0) totalTokens = sum;
  }

  return { totalTokens, promptTokens, completionTokens };
}

export function parseMetricsReceipt(rawResult: string): ToolMetricsReceipt | null {
  try {
    const parsed = JSON.parse(rawResult) as Record<string, unknown>;
    if (!parsed || typeof parsed !== 'object' || parsed.found === false) return null;
    if (typeof parsed.day !== 'string' || !parsed.day.trim()) return null;
    if (
      typeof parsed.visitors !== 'number' ||
      typeof parsed.paying_buyers !== 'number' ||
      typeof parsed.gmv_yuan !== 'number' ||
      typeof parsed.conversion_pct !== 'number'
    ) {
      return null;
    }
    return {
      day: parsed.day.trim(),
      visitors: parsed.visitors,
      paying_buyers: parsed.paying_buyers,
      gmv_yuan: parsed.gmv_yuan,
      conversion_pct: parsed.conversion_pct,
      previous_day: typeof parsed.previous_day === 'string' ? parsed.previous_day : undefined,
      gmv_change_pct:
        typeof parsed.gmv_change_pct === 'number' ? parsed.gmv_change_pct : undefined,
      conversion_change_pp:
        typeof parsed.conversion_change_pp === 'number' ? parsed.conversion_change_pp : undefined,
      source: typeof parsed.source === 'string' ? parsed.source : undefined,
    };
  } catch {
    return null;
  }
}

function makeDelta(value: number | undefined, unit: '%' | 'pp'): KpiDelta | undefined {
  if (typeof value !== 'number' || !Number.isFinite(value)) return undefined;
  const rounded = Number(value.toFixed(2));
  if (rounded === 0) {
    return { label: `0${unit}`, tone: 'neutral' };
  }
  const arrow = rounded > 0 ? '↑' : '↓';
  return {
    label: `${arrow}${Math.abs(rounded)}${unit}`,
    tone: rounded > 0 ? 'positive' : 'negative',
  };
}

/**
 * 基于服务端 OperationsView 投影生成 kpi_strip 块；
 * 仅在工具回执或相邻日已验证指标存在时补充环比徽标，绝不虚构任何未验证数字。
 */
export function buildKpiStripBlock(
  view: OperationsView,
  receiptsByDay: Record<string, ToolMetricsReceipt> = {},
): KpiStripBlock | null {
  if (!view.metrics || view.metrics.length === 0) return null;

  const byDay = new Map(view.metrics.map((m) => [m.day, m]));
  const yesterday = byDay.get('昨天');

  const groups: KpiStripGroup[] = view.metrics.map((metric) => {
    const receipt = receiptsByDay[metric.day];
    let uvDelta: KpiDelta | undefined =
      typeof metric.visitors_change_pct === 'number'
        ? makeDelta(metric.visitors_change_pct, '%')
        : undefined;
    let buyersDelta: KpiDelta | undefined =
      typeof metric.buyers_change_pct === 'number'
        ? makeDelta(metric.buyers_change_pct, '%')
        : undefined;

    if (
      uvDelta === undefined &&
      buyersDelta === undefined &&
      metric.day === '今天' &&
      yesterday &&
      yesterday.visitors > 0 &&
      yesterday.paying_buyers > 0
    ) {
      const uvPct = ((metric.visitors / yesterday.visitors) - 1) * 100;
      const buyersPct = ((metric.paying_buyers / yesterday.paying_buyers) - 1) * 100;
      uvDelta = makeDelta(uvPct, '%');
      buyersDelta = makeDelta(buyersPct, '%');
    }

    const gmvChangePct =
      typeof metric.gmv_change_pct === 'number'
        ? metric.gmv_change_pct
        : receipt?.gmv_change_pct;
    const convChangePp =
      typeof metric.conversion_change_pp === 'number'
        ? metric.conversion_change_pp
        : receipt?.conversion_change_pp;
    const gmvDelta = makeDelta(gmvChangePct, '%');
    const convDelta = makeDelta(convChangePp, 'pp');

    const sourceLabel = metric.source || view.source || '未标注来源';
    return {
      key: metric.day,
      title: view.metrics.length > 1 ? `整体指标 · ${metric.day}` : '整体指标',
      subtitle: `${metric.day} · ${sourceLabel}`,
      items: [
        {
          key: 'uv',
          label: 'UV',
          value: metric.visitors.toLocaleString('zh-CN'),
          delta: uvDelta,
        },
        {
          key: 'paying_buyers',
          label: '支付买家',
          value: metric.paying_buyers.toLocaleString('zh-CN'),
          delta: buyersDelta,
        },
        {
          key: 'gmv',
          label: 'GMV',
          value: `¥${metric.gmv_yuan.toLocaleString('zh-CN')}`,
          delta: gmvDelta,
        },
        {
          key: 'conversion_pct',
          label: '转化率',
          value: `${Number(metric.conversion_pct.toFixed(2))}%`,
          delta: convDelta,
        },
      ],
    };
  });

  return {
    id: 'kpi_strip',
    type: 'kpi_strip',
    groups,
  };
}

function polarityOf(val: number | null): 'positive' | 'negative' | 'neutral' {
  if (typeof val !== 'number' || !Number.isFinite(val) || val === 0) return 'neutral';
  return val > 0 ? 'positive' : 'negative';
}

/**
 * 基于服务端 OperationsView.conversion 生成 breakdown_bars 块。
 * 严格遵循服务端计算结果，页面不重新做转化率分解。
 */
export function buildBreakdownBarsBlock(view: OperationsView): BreakdownBarsBlock | null {
  const conv = view.conversion;
  if (!conv || conv.status === 'not_requested') return null;

  if (conv.status === 'insufficient') {
    return {
      id: 'breakdown_bars',
      type: 'breakdown_bars',
      title: '转化率贡献拆解',
      status: 'insufficient',
      message: conv.message || '证据不足，不能展示未经验证的转化率分解。',
      items: [],
      defaultExpanded: true,
    };
  }

  const rawRows: Array<{
    key: string;
    label: string;
    value: number;
    valueLabel: string;
    subtext: string;
  }> = [
    {
      key: 'mix_effect',
      label: '流量占比效应',
      value: Number(conv.mix_effect ?? 0),
      valueLabel: conv.mix_effect_label || '0个百分点',
      subtext: '各渠道访客结构权重变化带来的整体转化率变动',
    },
    {
      key: 'rate_effect',
      label: '渠道转化率效应',
      value: Number(conv.rate_effect ?? 0),
      valueLabel: conv.rate_effect_label || '0个百分点',
      subtext: '各渠道自身支付转化率变化带来的贡献',
    },
    {
      key: 'interaction',
      label: '交叉项',
      value: Number(conv.interaction ?? 0),
      valueLabel: conv.interaction_label || '0个百分点',
      subtext: '流量占比与渠道转化率同时变动的协同影响',
    },
  ];

  const maxAbs = Math.max(...rawRows.map((r) => Math.abs(r.value)), 0.0001);

  const items: BreakdownBarItem[] = rawRows.map((row) => ({
    key: row.key,
    label: row.label,
    valueLabel: row.valueLabel,
    ratio: row.value === 0 ? 4 : Math.max(8, Math.min(100, (Math.abs(row.value) / maxAbs) * 100)),
    polarity: polarityOf(row.value),
    subtext: row.subtext,
  }));

  return {
    id: 'breakdown_bars',
    type: 'breakdown_bars',
    title: '转化率贡献拆解',
    comparisonLabel:
      conv.current_day && conv.baseline_day
        ? `${conv.current_day} 对比 ${conv.baseline_day}`
        : undefined,
    overallChangeLabel: conv.overall_change_label
      ? `整体变化 ${conv.overall_change_label}`
      : undefined,
    overallPolarity: polarityOf(conv.overall_change),
    sourceLabel: conv.source || view.source || '未标注来源',
    status: 'ok',
    items,
    footnote: '效应由服务端依据分渠道回执计算，页面不重新分解。',
    defaultExpanded: true,
  };
}

/**
 * 从 RAG 工具回执中解析结构化来源条目（保留 citation_id、doc_id、chunk_id、score 与完整 content）。
 */
export function parseKnowledgeCitations(rawResult: string): CitationItem[] {
  try {
    const parsed = JSON.parse(rawResult) as unknown;
    const list = Array.isArray(parsed)
      ? parsed
      : parsed && typeof parsed === 'object' && Array.isArray((parsed as Record<string, unknown>).results)
        ? ((parsed as Record<string, unknown>).results as unknown[])
        : [];
    const items: CitationItem[] = [];
    list.forEach((entry, idx) => {
      if (!entry || typeof entry !== 'object') return;
      const row = entry as Record<string, unknown>;
      const markerRaw =
        typeof row.marker === 'string'
          ? row.marker
          : typeof row.id === 'string'
            ? row.id
            : `S${idx + 1}`;
      const id = markerRaw.replace(/^\[|\]$/g, '').toUpperCase();
      const citationId = typeof row.citation_id === 'string' ? row.citation_id.trim() : undefined;
      const docId = typeof row.doc_id === 'string' ? row.doc_id : undefined;
      const chunkId = typeof row.chunk_id === 'string' ? row.chunk_id : undefined;
      const title =
        String(row.title || row.doc_title || row.source || `参考来源 ${id}`).trim();
      const source = typeof row.source === 'string' ? row.source : undefined;
      const content =
        typeof row.content === 'string'
          ? row.content
          : typeof row.snippet === 'string'
            ? row.snippet
            : undefined;
      const excerpt =
        typeof row.snippet === 'string'
          ? row.snippet.slice(0, 240)
          : content
            ? content.slice(0, 240)
            : undefined;
      const score =
        typeof row.score === 'number' && Number.isFinite(row.score) ? row.score : undefined;
      items.push({ id, citationId, docId, chunkId, title, source, excerpt, content, score });
    });
    return items;
  } catch {
    return [];
  }
}

/**
 * 合并单轮内多次 search_knowledge_base 调用返回的来源（按 chunkId/citationId 去重并重编号为 S1..Sn）。
 */
export function mergeTurnCitations(
  existing: CitationItem[],
  incoming: CitationItem[],
): CitationItem[] {
  const seen = new Set<string>();
  const merged: CitationItem[] = [];
  for (const item of [...existing, ...incoming]) {
    const key = item.chunkId || item.citationId || `${item.title}:${item.source ?? ''}:${item.excerpt ?? ''}`;
    if (seen.has(key)) continue;
    seen.add(key);
    merged.push({ ...item, id: `S${merged.length + 1}` });
  }
  return merged;
}

/**
 * 判断 SSE citations 帧是否属于当前单轮 run_id（复用 operations 同等隔离契约）。
 */
export function shouldAcceptTurnCitations(
  currentRunId: string | undefined,
  meta?: OperationsFrameMeta,
): boolean {
  return shouldAcceptTurnOperations(currentRunId, meta);
}

/**
 * 构造单轮 citations 块：
 * - 若服务端已下发权威单轮 `citations` 帧，严格以其结果为准（空 items 返回 null，防跨轮串台）；
 * - 否则在流式阶段仅依据本轮已知 RAG 回执匹配正文中的有效 [S1]/[S2] 角标，不凭空捏造幻觉胶囊。
 */
export function buildCitationsBlock(
  cleanText: string,
  knownCitations: CitationItem[] = [],
  authoritative?: CitationsView | null,
): CitationsBlock | null {
  if (authoritative !== undefined && authoritative !== null) {
    const items = (authoritative.items ?? []).map((item) => ({
      id: item.id.replace(/^\[|\]$/g, '').toUpperCase(),
      citationId: item.citation_id,
      docId: item.doc_id,
      chunkId: item.chunk_id,
      title: item.title,
      source: item.source,
      excerpt: item.excerpt,
      content: item.content,
      score: item.score ?? undefined,
    }));
    if (items.length === 0) return null;
    return {
      id: 'citations',
      type: 'citations',
      items,
    };
  }

  if (knownCitations.length === 0) {
    return null;
  }

  const byId = new Map<string, CitationItem>();
  for (const item of knownCitations) {
    byId.set(item.id.toUpperCase(), item);
  }

  const matches = cleanText.match(/\[(S\d+)\]/g) ?? [];
  const orderedIds: string[] = [];
  for (const token of matches) {
    const id = token.slice(1, -1).toUpperCase();
    if (!orderedIds.includes(id) && byId.has(id)) {
      orderedIds.push(id);
    }
  }

  const finalItems: CitationItem[] =
    orderedIds.length > 0
      ? orderedIds.map((id) => byId.get(id)!).filter(Boolean)
      : knownCitations;

  if (finalItems.length === 0) return null;
  return {
    id: 'citations',
    type: 'citations',
    items: finalItems,
  };
}

/**
 * 判断 SSE operations 帧是否属于当前单轮 run_id：
 * - 显式 scope='session' 的帧不作为单轮消息块挂载；
 * - 若帧携带 runId/traceId 且与 currentRunId 不一致，则严格拒绝，杜绝跨轮串台。
 */
export function shouldAcceptTurnOperations(
  currentRunId: string | undefined,
  meta?: OperationsFrameMeta,
): boolean {
  if (meta?.scope === 'session') return false;
  if (currentRunId) {
    if (meta?.runId && meta.runId !== currentRunId) return false;
    if (meta?.traceId && meta.traceId !== currentRunId) return false;
  }
  return true;
}

/**
 * 将单轮非空 OperationsView 增量合并到会话级投影（仅供 /overview 等概览视图使用），
 * 第 2 轮未调用工具返回空 metrics 时不清空已有概览指标。
 */
export function mergeSessionOperations(
  prev: OperationsView,
  incoming: OperationsView,
): OperationsView {
  if (incoming.metrics.length === 0 && incoming.conversion.status === 'not_requested') {
    return prev;
  }

  const byDay = new Map<string, DailyMetric>();
  for (const item of prev.metrics) {
    byDay.set(item.day, item);
  }
  for (const item of incoming.metrics) {
    byDay.set(item.day, item);
  }

  const preferredOrder = ['前天', '昨天', '今天'];
  const orderedKeys = [
    ...preferredOrder.filter((day) => byDay.has(day)),
    ...Array.from(byDay.keys()).filter((day) => !preferredOrder.includes(day)),
  ];
  const mergedMetrics = orderedKeys
    .map((day) => byDay.get(day))
    .filter((item): item is DailyMetric => Boolean(item));

  const conversion =
    incoming.conversion.status !== 'not_requested' ? incoming.conversion : prev.conversion;
  const source =
    incoming.metrics.length > 0 && incoming.source ? incoming.source : prev.source;

  return {
    source,
    metrics: mergedMetrics,
    conversion,
  };
}

/**
 * 优先使用服务端 run_end 汇总的整轮 Token usage（覆盖末步），避免多步双算；
 * 仅在 run_end 未上报有效 usage 时回退至 text_done 累加值。
 */
export function resolveTurnTokenUsage(
  authoritative: TokenUsageSummary | null,
  fallback: TokenUsageSummary,
): TokenUsageSummary {
  if (authoritative && authoritative.totalTokens !== undefined) {
    return authoritative;
  }
  return fallback;
}

export function shouldAcceptTurnTables(
  currentRunId: string | undefined,
  meta?: OperationsFrameMeta,
): boolean {
  return shouldAcceptTurnOperations(currentRunId, meta);
}

export function parseTablePreviewReceipt(rawResult: string): TablePreviewItem | null {
  try {
    const parsed = JSON.parse(rawResult) as Record<string, unknown>;
    if (!parsed || typeof parsed !== 'object' || parsed.ok !== true) return null;
    const attachmentId = typeof parsed.attachment_id === 'string' ? parsed.attachment_id : '';
    if (!attachmentId) return null;
    const rows = Array.isArray(parsed.rows)
      ? (parsed.rows.filter((r) => r && typeof r === 'object') as Record<string, unknown>[])
      : [];
    const columns = Array.isArray(parsed.columns) ? parsed.columns.map(String) : [];
    return {
      attachment_id: attachmentId,
      filename: typeof parsed.filename === 'string' ? parsed.filename : attachmentId,
      sheet_name: typeof parsed.sheet_name === 'string' ? parsed.sheet_name : null,
      engine: typeof parsed.engine === 'string' ? parsed.engine : 'duckdb',
      sql_executed: typeof parsed.sql_executed === 'string' ? parsed.sql_executed : '',
      total_table_rows: typeof parsed.total_table_rows === 'number' ? parsed.total_table_rows : 0,
      columns,
      row_count: rows.length,
      truncated: Boolean(parsed.truncated),
      duration_ms: typeof parsed.duration_ms === 'number' ? parsed.duration_ms : 0,
      rows,
    };
  } catch {
    return null;
  }
}

export function buildTablePreviewBlock(
  streamingTables: TablePreviewItem[] = [],
  authoritative?: TablePreviewView | null,
): TablePreviewBlock | null {
  if (authoritative !== undefined && authoritative !== null) {
    const tables = authoritative.tables ?? [];
    if (tables.length === 0) return null;
    return {
      id: 'table_preview',
      type: 'table_preview',
      tables,
    };
  }
  if (streamingTables.length === 0) return null;
  return {
    id: 'table_preview',
    type: 'table_preview',
    tables: streamingTables.slice(-3),
  };
}

export function normalizeApprovalRunStatus(
  status: string,
): 'awaiting_approval' | 'paused' | 'error' | 'completed' {
  if (status === 'awaiting_approval' || status === 'waiting_approval') {
    return 'awaiting_approval';
  }
  if (status === 'paused') return 'paused';
  if (status === 'error') return 'error';
  return 'completed';
}

export interface PublishReportReceiptSummary {
  status: 'published' | 'publishing' | 'failed' | 'rejected';
  reportId?: string;
  replayed?: boolean;
  errorCode?: string;
  message?: string;
}

export function parsePublishReportReceipt(rawResult: string): PublishReportReceiptSummary | null {
  if (!rawResult) return null;
  if (rawResult.includes('人工审批已拒绝执行工具')) {
    return { status: 'rejected', message: rawResult };
  }
  try {
    const parsed = JSON.parse(rawResult) as Record<string, unknown>;
    if (!parsed || typeof parsed !== 'object') return null;
    const reportId = typeof parsed.report_id === 'string' ? parsed.report_id : undefined;
    const errorCode = typeof parsed.error_code === 'string' ? parsed.error_code : undefined;
    const message = typeof parsed.message === 'string' ? parsed.message : undefined;
    const rawStatus = typeof parsed.status === 'string' ? parsed.status : '';
    if (parsed.ok === true && rawStatus === 'published') {
      return { status: 'published', reportId, replayed: Boolean(parsed.replayed), message };
    }
    if (rawStatus === 'publishing' || errorCode === 'REPORT_OUTCOME_UNKNOWN') {
      return { status: 'publishing', reportId, errorCode, message };
    }
    if (rawStatus === 'rejected' || errorCode === 'REPORT_ALREADY_REJECTED') {
      return { status: 'rejected', reportId, errorCode, message };
    }
    if (parsed.ok === false || rawStatus === 'failed') {
      return { status: 'failed', reportId, errorCode, message };
    }
    return null;
  } catch {
    return null;
  }
}

export interface AccumulableTurnMeta {
  durationMs?: number;
  totalTokens?: number;
  promptTokens?: number;
  completionTokens?: number;
}

function addOptionalNumber(base?: number, delta?: number): number | undefined {
  const hasBase = typeof base === 'number' && Number.isFinite(base) && base > 0;
  const hasDelta = typeof delta === 'number' && Number.isFinite(delta) && delta > 0;
  if (!hasBase && !hasDelta) return undefined;
  return (hasBase ? base! : 0) + (hasDelta ? delta! : 0);
}

/**
 * 基于恢复前快照 base 单次累加本轮恢复产生的耗时与 Token，绝不在流式 flush 中重复相加。
 */
export function accumulateResumeMeta(
  base: AccumulableTurnMeta | undefined,
  deltaDurationMs: number | undefined,
  deltaUsage: TokenUsageSummary,
): AccumulableTurnMeta {
  if (!base) {
    return {
      durationMs: deltaDurationMs,
      totalTokens: deltaUsage.totalTokens,
      promptTokens: deltaUsage.promptTokens,
      completionTokens: deltaUsage.completionTokens,
    };
  }
  return {
    durationMs: addOptionalNumber(base.durationMs, deltaDurationMs),
    totalTokens: addOptionalNumber(base.totalTokens, deltaUsage.totalTokens),
    promptTokens: addOptionalNumber(base.promptTokens, deltaUsage.promptTokens),
    completionTokens: addOptionalNumber(base.completionTokens, deltaUsage.completionTokens),
  };
}

export function resolveSyncedApprovalState(detail: ApprovalDetailResponse): {
  status: ApprovalStatus;
  reportId?: string;
  reportStatus?: string;
  errorMessage?: string;
  reviewerId?: string;
  reviewComment?: string;
} {
  const reportId = detail.report_id ?? undefined;
  const reportStatus = detail.report_status ?? undefined;
  const reviewerId = detail.reviewer_id ?? undefined;
  const reviewComment = detail.review_comment ?? undefined;

  if (reportStatus === 'publishing') {
    return {
      status: 'publishing',
      reportId,
      reportStatus,
      reviewerId,
      reviewComment,
      errorMessage: '发布正在执行中或上次执行结果不明，已锁定为只读，严禁盲重试。',
    };
  }
  if (reportStatus === 'failed') {
    return {
      status: 'failed',
      reportId,
      reportStatus,
      reviewerId,
      reviewComment,
      errorMessage: detail.report_error_message || detail.report_error_code || '报告发布失败，请人工排查后重新发起审批。',
    };
  }
  if (reportStatus === 'rejected' || detail.status === 'rejected') {
    return { status: 'rejected', reportId, reportStatus, reviewerId, reviewComment };
  }
  if (reportStatus === 'published') {
    return { status: 'approved', reportId, reportStatus, reviewerId, reviewComment };
  }
  if (detail.status === 'approved' && detail.tool_name === 'publish_operations_report') {
    return { status: 'publishing', reportId, reportStatus, reviewerId, reviewComment };
  }
  if (detail.status === 'approved') {
    return { status: 'approved', reportId, reportStatus, reviewerId, reviewComment };
  }
  if (detail.status === 'expired') {
    return { status: 'expired', reportId, reportStatus, reviewerId, reviewComment };
  }
  return { status: 'pending', reportId, reportStatus, reviewerId, reviewComment };
}
