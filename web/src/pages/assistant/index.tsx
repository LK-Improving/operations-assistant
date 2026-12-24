import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertCircle,
  PanelLeftClose,
  PanelLeftOpen,
  Paperclip,
  Sparkles,
} from 'lucide-react';
import { AssistantFooter } from '@/components/AssistantFooter';
import { ProseRenderer } from '@/components/ProseRenderer';
import { UiBlockList, type UiBlockActionContext } from '@/components/ui-blocks';
import { useWorkbench } from '@/context/WorkbenchContext';
import {
  ApiHttpError,
  cancelSessionRun,
  deleteAttachment,
  fetchApprovalDetail,
  streamChat,
  streamResumeApproval,
  uploadAttachment,
  type StreamEventHandlers,
} from '@/services/api';
import {
  accumulateResumeMeta,
  buildBreakdownBarsBlock,
  buildCitationsBlock,
  buildKpiStripBlock,
  buildTablePreviewBlock,
  extractTokenUsage,
  formatToolLabel,
  mergeSessionOperations,
  mergeTurnCitations,
  normalizeApprovalRunStatus,
  parseKnowledgeCitations,
  parseMetricsReceipt,
  parsePublishReportReceipt,
  parseTablePreviewReceipt,
  resolveSyncedApprovalState,
  resolveTurnTokenUsage,
  sanitizeAssistantText,
  shouldAcceptTurnCitations,
  shouldAcceptTurnOperations,
  shouldAcceptTurnTables,
  type AccumulableTurnMeta,
  type TokenUsageSummary,
} from '@/services/messageParser';
import type {
  AttachmentRef,
  CitationsView,
  OperationsView,
  TablePreviewItem,
  TablePreviewView,
  ToolMetricsReceipt,
} from '@/types/protocol';
import type {
  ApprovalCardBlock,
  AssistantMessage,
  CitationItem,
  SessionStatus,
  ToolTraceBlock,
  ToolTraceStep,
  UiBlock,
  UserMessage,
} from '@/types/uiBlocks';
import { ChatComposer } from './components/ChatComposer';
import { HistorySidebar } from './components/HistorySidebar';

const QUICK_PROMPTS = [
  {
    title: '昨日经营总览',
    prompt: '昨天的运营数据怎么样？',
    hint: '查询 UV、支付买家、GMV 与转化率',
  },
  {
    title: '转化率异动归因',
    prompt: '为什么今天转化率下降？',
    hint: '触发分渠道数据与转化率贡献拆解',
  },
  {
    title: '今日 GMV 表现',
    prompt: '今天的 GMV 表现如何？',
    hint: '快速核对今日成交额与环比变动',
  },
  {
    title: '知识库口径问答',
    prompt: '净成交 GMV 统计口径是什么？',
    hint: '检索已发布规则并附带 [S1] 来源引用',
  },
];

function makeId(prefix: string): string {
  if (typeof crypto !== 'undefined' && crypto.randomUUID) {
    return `${prefix}-${crypto.randomUUID()}`;
  }
  return `${prefix}-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
}

function sessionStatusBadge(status: SessionStatus): { label: string; dotClass: string; pillClass: string } {
  switch (status) {
    case 'running':
      return {
        label: '分析中',
        dotClass: 'bg-primary animate-pulse',
        pillClass: 'bg-primary-container text-on-primary-container',
      };
    case 'awaiting_approval':
      return {
        label: '待审批',
        dotClass: 'bg-warning',
        pillClass: 'bg-warning-container text-on-warning-container',
      };
    case 'paused':
      return {
        label: '已暂停',
        dotClass: 'bg-outline',
        pillClass: 'bg-surface-subtle text-on-surface-muted',
      };
    case 'error':
      return {
        label: '连接异常',
        dotClass: 'bg-error',
        pillClass: 'bg-error-container text-error',
      };
    default:
      return {
        label: '就绪',
        dotClass: 'bg-success',
        pillClass: 'bg-success-container text-on-success-container',
      };
  }
}

export default function AssistantWorkbenchPage() {
  const {
    connection,
    goToLogin,
    sessions,
    activeSession,
    selectSession,
    createNewSession,
    deleteSession,
    updateSession,
    consumePendingMountAttachments,
  } = useWorkbench();

  const [historyOpen, setHistoryOpen] = useState(true);
  const [draft, setDraft] = useState('');
  const [attachmentsBySession, setAttachmentsBySession] = useState<Record<string, AttachmentRef[]>>({});
  useEffect(() => {
    const pending = consumePendingMountAttachments();
    if (!pending) return;
    setAttachmentsBySession((prev) => {
      const existing = prev[pending.sessionId] ?? [];
      const seen = new Set(existing.map((a) => a.attachment_id));
      const merged = [...existing];
      for (const ref of pending.refs) {
        if (!seen.has(ref.attachment_id)) {
          merged.push(ref);
          seen.add(ref.attachment_id);
        }
      }
      return { ...prev, [pending.sessionId]: merged };
    });
  }, [consumePendingMountAttachments]);
  const pendingAttachments = attachmentsBySession[activeSession.id] ?? [];
  const setPendingAttachments = useCallback((next: React.SetStateAction<AttachmentRef[]>) => {
    const id = activeSession.id;
    setAttachmentsBySession((prev) => ({
      ...prev,
      [id]: typeof next === 'function' ? next(prev[id] ?? []) : next,
    }));
  }, [activeSession.id]);
  const [uploading, setUploading] = useState(false);
  const [notice, setNotice] = useState<{ text: string; needsConfig?: boolean } | null>(null);
  const [busySessionId, setBusySessionId] = useState<string | null>(null);

  const abortRef = useRef<AbortController | null>(null);
  const streamEndRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
    };
  }, []);

  const isBusy = busySessionId !== null;
  const isCurrentSessionBusy = busySessionId === activeSession.id;

  const hasPendingApproval = useMemo(() => {
    return activeSession.messages.some(
      (msg) =>
        msg.role === 'assistant' &&
        msg.blocks.some((b) => b.type === 'approval_card' && b.status === 'pending'),
    );
  }, [activeSession.messages]);

  useEffect(() => {
    streamEndRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' });
  }, [activeSession.id, activeSession.messages.length]);

  const pendingApprovalIdsKey = useMemo(() => {
    const ids: string[] = [];
    for (const msg of activeSession.messages) {
      if (msg.role !== 'assistant') continue;
      for (const b of msg.blocks) {
        if (b.type === 'approval_card' && (b.status === 'pending' || b.status === 'publishing')) {
          ids.push(b.approvalId);
        }
      }
    }
    return ids.sort().join(',');
  }, [activeSession.messages]);

  useEffect(() => {
    if (!connection.token.trim() || !pendingApprovalIdsKey || isCurrentSessionBusy) return;
    const approvalIds = pendingApprovalIdsKey.split(',').filter(Boolean);
    let cancelled = false;
    const sync = async () => {
      for (const aid of approvalIds) {
        try {
          const detail = await fetchApprovalDetail(
            { apiBase: connection.apiBase, token: connection.token },
            activeSession.id,
            aid,
          );
          if (cancelled || !detail) continue;
          const synced = resolveSyncedApprovalState(detail);
          updateSession(activeSession.id, (prev) => {
            let changed = false;
            const nextMessages = prev.messages.map((m) => {
              if (m.role !== 'assistant') return m;
              const nextBlocks = m.blocks.map((b) => {
                if (b.type !== 'approval_card' || b.approvalId !== aid) return b;
                if (
                  b.status === synced.status &&
                  b.reportId === synced.reportId &&
                  b.errorMessage === synced.errorMessage
                ) {
                  return b;
                }
                changed = true;
                return {
                  ...b,
                  status: synced.status,
                  reportId: synced.reportId ?? b.reportId,
                  reportStatus: synced.reportStatus ?? b.reportStatus,
                  reviewerId: synced.reviewerId ?? b.reviewerId,
                  reviewComment: synced.reviewComment ?? b.reviewComment,
                  errorMessage: synced.errorMessage,
                  submitting: false,
                };
              });
              return changed ? { ...m, blocks: nextBlocks } : m;
            });
            if (!changed) return prev;
            const stillHasPending = nextMessages.some(
              (m) =>
                m.role === 'assistant' &&
                m.blocks.some((b) => b.type === 'approval_card' && b.status === 'pending'),
            );
            return {
              ...prev,
              status:
                !stillHasPending && prev.status === 'awaiting_approval' ? 'ready' : prev.status,
              messages: nextMessages,
            };
          });
        } catch {
          // 忽略网络抖动，保留当前本地展示态
        }
      }
    };
    void sync();
    return () => {
      cancelled = true;
    };
  }, [
    activeSession.id,
    connection.apiBase,
    connection.token,
    isCurrentSessionBusy,
    pendingApprovalIdsKey,
    updateSession,
  ]);

  const mutateAssistantMessage = useCallback(
    (
      sessionId: string,
      assistantMsgId: string,
      mutator: (msg: AssistantMessage) => AssistantMessage,
      sessionPatch?: Partial<{
        status: SessionStatus;
        subtitle: string;
        operations: OperationsView;
      }>,
      operationsUpdater?: (prev: OperationsView) => OperationsView,
    ) => {
      updateSession(sessionId, (prev) => ({
        ...prev,
        ...sessionPatch,
        ...(operationsUpdater ? { operations: operationsUpdater(prev.operations) } : {}),
        updatedAt: Date.now(),
        messages: prev.messages.map((m) =>
          m.id === assistantMsgId && m.role === 'assistant' ? mutator(m) : m,
        ),
      }));
    },
    [updateSession],
  );

  const runTurnStream = useCallback(
    async (opts: {
      sessionId: string;
      assistantMsgId: string;
      initialSteps?: ToolTraceStep[];
      initialApprovals?: ApprovalCardBlock[];
      initialRawText?: string;
      initialMeta?: AccumulableTurnMeta;
      execute: (handlers: StreamEventHandlers, signal: AbortSignal) => Promise<void>;
    }) => {
      const { sessionId, assistantMsgId, execute } = opts;
      const controller = new AbortController();
      abortRef.current = controller;
      setBusySessionId(sessionId);
      setNotice(null);

      const startedAt = performance.now();
      let rawText = opts.initialRawText ?? '';
      let toolSteps: ToolTraceStep[] = [...(opts.initialSteps ?? [])];
      let approvals: ApprovalCardBlock[] = [...(opts.initialApprovals ?? [])];
      const receiptsByDay: Record<string, ToolMetricsReceipt> = {};
      let knownCitations: CitationItem[] = [];
      let authoritativeCitations: CitationsView | null = null;
      let streamingTables: TablePreviewItem[] = [];
      let authoritativeTables: TablePreviewView | null = null;
      let turnOps: OperationsView | null = null;
      let currentRunId: string | undefined;
      let authoritativeUsage: TokenUsageSummary | null = null;
      let fallbackUsage: TokenUsageSummary = {};
      let lastNode: string | undefined;
      let traceId: string | undefined;
      let serverDurationMs: number | undefined;
      let totalSteps: number | undefined;
      let terminalStatus: AssistantMessage['meta']['status'] = 'completed';
      let pausedReason: string | undefined;

      const buildBlocks = (cleanText: string): UiBlock[] => {
        const blocks: UiBlock[] = [];
        const runTag = currentRunId ? { runId: currentRunId } : {};
        if (toolSteps.length > 0) {
          const sumMs = toolSteps.reduce(
            (acc, s) => acc + (typeof s.durationMs === 'number' ? s.durationMs : 0),
            0,
          );
          const traceBlock: ToolTraceBlock = {
            id: `${assistantMsgId}-trace`,
            type: 'tool_trace',
            ...runTag,
            placement: 'before_text',
            defaultExpanded: false,
            steps: [...toolSteps],
            totalDurationMs: sumMs > 0 ? sumMs : undefined,
          };
          blocks.push(traceBlock);
        }
        if (turnOps) {
          const kpi = buildKpiStripBlock(turnOps, receiptsByDay);
          if (kpi) blocks.push({ ...kpi, id: `${assistantMsgId}-kpi`, ...runTag });
          const breakdown = buildBreakdownBarsBlock(turnOps);
          if (breakdown) {
            blocks.push({ ...breakdown, id: `${assistantMsgId}-breakdown`, ...runTag });
          }
        }
        const citations = buildCitationsBlock(cleanText, knownCitations, authoritativeCitations);
        if (citations) {
          blocks.push({ ...citations, id: `${assistantMsgId}-citations`, ...runTag });
        }
        const tablePreview = buildTablePreviewBlock(streamingTables, authoritativeTables);
        if (tablePreview) {
          blocks.push({ ...tablePreview, id: `${assistantMsgId}-tables`, ...runTag });
        }
        for (const approval of approvals) {
          blocks.push({ ...approval, ...runTag });
        }
        return blocks;
      };

      const flush = (isStreaming: boolean, sessionStatusOverride?: SessionStatus) => {
        const clean = sanitizeAssistantText(rawText, isStreaming);
        const blocks = buildBlocks(clean);
        const computedDuration = isStreaming
          ? undefined
          : (serverDurationMs ?? Math.round(performance.now() - startedAt));
        const hasPending = approvals.some((a) => a.status === 'pending');

        let resolvedSessionStatus: SessionStatus = sessionStatusOverride ?? 'running';
        if (!isStreaming) {
          if (hasPending || terminalStatus === 'awaiting_approval') {
            resolvedSessionStatus = 'awaiting_approval';
          } else if (terminalStatus === 'paused') {
            resolvedSessionStatus = 'paused';
          } else if (terminalStatus === 'error') {
            resolvedSessionStatus = 'error';
          } else {
            resolvedSessionStatus = 'ready';
          }
        }

        const subtitle =
          resolvedSessionStatus === 'running'
            ? '分析中'
            : resolvedSessionStatus === 'awaiting_approval'
              ? '待人工审批'
              : resolvedSessionStatus === 'paused'
                ? '已暂停'
                : turnOps?.conversion.status === 'ok'
                  ? '转化率拆解'
                  : turnOps && turnOps.metrics.length > 0
                    ? '数据分析'
                    : '已回复';

        const effectiveUsage = resolveTurnTokenUsage(authoritativeUsage, fallbackUsage);
        const mergedMeta = accumulateResumeMeta(opts.initialMeta, computedDuration, effectiveUsage);
        const turnOpsSnapshot = turnOps;

        mutateAssistantMessage(
          sessionId,
          assistantMsgId,
          (prev) => ({
            ...prev,
            text: clean,
            blocks,
            meta: {
              ...prev.meta,
              runId: currentRunId ?? prev.meta.runId,
              status: isStreaming ? 'streaming' : terminalStatus,
              durationMs: mergedMeta.durationMs ?? prev.meta.durationMs,
              totalTokens: mergedMeta.totalTokens ?? prev.meta.totalTokens,
              promptTokens: mergedMeta.promptTokens ?? prev.meta.promptTokens,
              completionTokens: mergedMeta.completionTokens ?? prev.meta.completionTokens,
              node: lastNode ?? prev.meta.node,
              totalSteps: totalSteps ?? prev.meta.totalSteps,
              traceId: traceId ?? prev.meta.traceId,
              pausedReason: pausedReason ?? prev.meta.pausedReason,
            },
          }),
          {
            status: resolvedSessionStatus,
            subtitle,
          },
          turnOpsSnapshot
            ? (prevOps) => mergeSessionOperations(prevOps, turnOpsSnapshot)
            : undefined,
        );
      };

      const handlers: StreamEventHandlers = {
        onRunStart: (_data, tid) => {
          if (tid) {
            currentRunId = tid;
            traceId = tid;
          }
          flush(true, 'running');
        },
        onNodeEnd: (data) => {
          if (typeof data.node === 'string') lastNode = data.node;
        },
        onToolCall: (data) => {
          const id = data.tool_call_id || makeId('tc');
          const existingIdx = toolSteps.findIndex((s) => s.id === id);
          const nextStep: ToolTraceStep = {
            id,
            toolName: data.tool_name,
            label: formatToolLabel(data.tool_name),
            arguments: data.arguments,
            status: 'running',
          };
          if (existingIdx >= 0) {
            toolSteps[existingIdx] = nextStep;
          } else {
            toolSteps = [...toolSteps, nextStep];
          }
          flush(true, 'running');
        },
        onToolResult: (data) => {
          const idx = toolSteps.findIndex(
            (s) =>
              (data.tool_call_id && s.id === data.tool_call_id) ||
              (s.toolName === data.tool_name && s.status !== 'success'),
          );
          if (idx >= 0) {
            toolSteps = toolSteps.map((s, i) =>
              i === idx
                ? {
                    ...s,
                    status: data.ok ? 'success' : 'error',
                    durationMs: data.duration_ms,
                    errorCode: data.error_code ?? null,
                  }
                : s,
            );
          } else {
            toolSteps = [
              ...toolSteps,
              {
                id: data.tool_call_id || makeId('tc'),
                toolName: data.tool_name,
                label: formatToolLabel(data.tool_name),
                status: data.ok ? 'success' : 'error',
                durationMs: data.duration_ms,
                errorCode: data.error_code ?? null,
              },
            ];
          }

          if (data.ok && data.tool_name === 'get_metrics') {
            const parsed = parseMetricsReceipt(data.result);
            if (parsed) receiptsByDay[parsed.day] = parsed;
          } else if (data.ok && data.tool_name === 'search_knowledge_base') {
            const docs = parseKnowledgeCitations(data.result);
            if (docs.length > 0) {
              knownCitations = mergeTurnCitations(knownCitations, docs);
            }
          } else if (data.ok && data.tool_name === 'query_table') {
            const tableItem = parseTablePreviewReceipt(data.result);
            if (tableItem) {
              streamingTables = [...streamingTables, tableItem].slice(-3);
            }
          } else if (data.tool_name === 'publish_operations_report') {
            const receipt = parsePublishReportReceipt(data.result);
            if (receipt) {
              approvals = approvals.map((a) => {
                if (a.toolCallId && data.tool_call_id && a.toolCallId !== data.tool_call_id) {
                  return a;
                }
                if (receipt.status === 'published') {
                  return {
                    ...a,
                    status: 'approved',
                    reportId: receipt.reportId ?? a.reportId,
                    reportStatus: 'published',
                    errorMessage: undefined,
                  };
                }
                if (receipt.status === 'publishing') {
                  return {
                    ...a,
                    status: 'publishing',
                    reportId: receipt.reportId ?? a.reportId,
                    reportStatus: 'publishing',
                    errorMessage: receipt.message || '发布执行中或结果不明，严禁盲重试。',
                  };
                }
                if (receipt.status === 'rejected') {
                  return {
                    ...a,
                    status: 'rejected',
                    reportId: receipt.reportId ?? a.reportId,
                    reportStatus: 'rejected',
                    errorMessage: undefined,
                  };
                }
                return {
                  ...a,
                  status: 'failed',
                  reportId: receipt.reportId ?? a.reportId,
                  reportStatus: 'failed',
                  errorMessage: receipt.message || receipt.errorCode || '发布失败，请人工排查。',
                };
              });
            }
          }
          flush(true, 'running');
        },
        onPermissionDenied: (data) => {
          const toolCallId = String(data.tool_call_id ?? '');
          const toolName = String(data.tool_name ?? '');
          toolSteps = toolSteps.map((s) =>
            (toolCallId && s.id === toolCallId) || s.toolName === toolName
              ? { ...s, status: 'denied' }
              : s,
          );
          setNotice({ text: String(data.reason || `当前身份无权调用工具 ${toolName}`) });
          flush(true, 'running');
        },
        onApprovalRequired: (data) => {
          terminalStatus = 'awaiting_approval';
          toolSteps = toolSteps.map((s) =>
            s.id === data.tool_call_id ? { ...s, status: 'pending_approval' } : s,
          );
          const card: ApprovalCardBlock = {
            id: `approval-${data.approval_id}`,
            type: 'approval_card',
            approvalId: data.approval_id,
            sessionId,
            toolCallId: data.tool_call_id,
            toolName: data.tool_name,
            arguments: data.arguments,
            requestedBy: data.requested_by,
            requiredRoles: data.required_roles,
            status: 'pending',
          };
          const exists = approvals.findIndex((a) => a.approvalId === data.approval_id);
          if (exists >= 0) {
            approvals[exists] = card;
          } else {
            approvals = [...approvals, card];
          }
          flush(false, 'awaiting_approval');
        },
        onApprovalResolved: (data) => {
          approvals = approvals.map((a) =>
            a.approvalId === data.approval_id
              ? {
                  ...a,
                  status: a.toolName === 'publish_operations_report' && data.decision === 'approved'
                    ? 'publishing'
                    : data.decision,
                  reviewerId: data.reviewer_id,
                  reviewComment: data.comment || undefined,
                  submitting: false,
                  errorMessage: undefined,
                }
              : a,
          );
          flush(true, 'running');
        },
        onTextDelta: (accumulatedRaw) => {
          rawText = accumulatedRaw;
          flush(true, 'running');
        },
        onTextDone: (content, usage) => {
          rawText = content;
          const parsedUsage = extractTokenUsage(usage);
          fallbackUsage = {
            totalTokens:
              parsedUsage.totalTokens !== undefined
                ? (fallbackUsage.totalTokens ?? 0) + parsedUsage.totalTokens
                : fallbackUsage.totalTokens,
            promptTokens:
              parsedUsage.promptTokens !== undefined
                ? (fallbackUsage.promptTokens ?? 0) + parsedUsage.promptTokens
                : fallbackUsage.promptTokens,
            completionTokens:
              parsedUsage.completionTokens !== undefined
                ? (fallbackUsage.completionTokens ?? 0) + parsedUsage.completionTokens
                : fallbackUsage.completionTokens,
          };
          flush(true, 'running');
        },
        onOperations: (view, meta) => {
          if (!shouldAcceptTurnOperations(currentRunId, meta)) {
            return;
          }
          turnOps = view;
          flush(true, 'running');
        },
        onCitations: (view, meta) => {
          if (!shouldAcceptTurnCitations(currentRunId, meta)) {
            return;
          }
          authoritativeCitations = view;
          flush(true, 'running');
        },
        onTablePreview: (view, meta) => {
          if (!shouldAcceptTurnTables(currentRunId, meta)) {
            return;
          }
          authoritativeTables = view;
          flush(true, 'running');
        },
        onRunPaused: (data) => {
          terminalStatus = 'paused';
          pausedReason = data.reason;
          if (data.partial_text && !rawText) {
            rawText = data.partial_text;
          }
          flush(false, 'paused');
        },
        onError: (message) => {
          terminalStatus = 'error';
          setNotice({ text: message });
          flush(false, 'error');
        },
        onRunEnd: (data) => {
          serverDurationMs = data.duration_ms;
          totalSteps = data.total_steps;
          const runEndUsage = extractTokenUsage(data.usage);
          if (runEndUsage.totalTokens !== undefined) {
            authoritativeUsage = runEndUsage;
          }
          terminalStatus = normalizeApprovalRunStatus(data.status);
          if (data.final_answer && !rawText) {
            rawText = data.final_answer;
          }
          flush(false);
        },
      };

      try {
        await execute(handlers, controller.signal);
        flush(false);
      } catch (error) {
        if (error instanceof DOMException && error.name === 'AbortError') {
          terminalStatus = 'paused';
          flush(false, 'paused');
          return;
        }
        const msg = error instanceof Error ? error.message : '连接中断，请重试。';
        const needsConfig = msg.includes('访问令牌') || msg.includes('401');
        setNotice({ text: msg, needsConfig });
        terminalStatus = 'error';
        flush(false, 'error');
      } finally {
        abortRef.current = null;
        setBusySessionId(null);
      }
    },
    [mutateAssistantMessage],
  );

  const sendMessage = useCallback(
    async (explicitText?: string, options?: { resumePaused?: boolean }) => {
      const text = (explicitText ?? draft).trim();
      const resumePaused = Boolean(options?.resumePaused);
      if (isBusy) return;
      if (!resumePaused && !text) return;
      if (hasPendingApproval) {
        setNotice({ text: '当前会话存在待人工审批任务，请先在审批卡片中处理。' });
        return;
      }
      if (!connection.token.trim()) {
        goToLogin();
        return;
      }

      const sessionId = activeSession.id;
      const attachmentsToSend = pendingAttachments.length > 0 ? [...pendingAttachments] : undefined;
      const assistantMsgId = makeId('asst');
      const now = Date.now();

      if (!explicitText) setDraft('');
      setPendingAttachments([]);

      const userMsg: UserMessage | null = text
        ? {
            id: makeId('usr'),
            role: 'user',
            text,
            attachments: attachmentsToSend,
            createdAt: now,
          }
        : null;

      const assistantPlaceholder: AssistantMessage = {
        id: assistantMsgId,
        role: 'assistant',
        text: '',
        blocks: [],
        meta: { status: 'streaming' },
        createdAt: now + 1,
      };

      updateSession(sessionId, (prev) => ({
        ...prev,
        title:
          prev.messages.length === 0 && text
            ? text.length > 18
              ? `${text.slice(0, 18)}…`
              : text
            : prev.title,
        status: 'running',
        subtitle: '分析中',
        updatedAt: now,
        messages: [...prev.messages, ...(userMsg ? [userMsg] : []), assistantPlaceholder],
      }));

      await runTurnStream({
        sessionId,
        assistantMsgId,
        execute: (handlers, signal) =>
          streamChat(
            { apiBase: connection.apiBase, token: connection.token },
            {
              session_id: sessionId,
              message: text || undefined,
              resume_paused: resumePaused || undefined,
              attachments: attachmentsToSend,
            },
            handlers,
            signal,
          ),
      });
    },
    [
      activeSession.id,
      connection.apiBase,
      connection.token,
      draft,
      hasPendingApproval,
      isBusy,
      goToLogin,
      pendingAttachments,
      setPendingAttachments,
      runTurnStream,
      updateSession,
    ],
  );

  const handleStop = useCallback(async () => {
    if (!isCurrentSessionBusy) return;
    try {
      await cancelSessionRun(
        { apiBase: connection.apiBase, token: connection.token },
        activeSession.id,
        'user_clicked_pause',
      );
    } catch {
      abortRef.current?.abort();
    }
  }, [activeSession.id, connection.apiBase, connection.token, isCurrentSessionBusy]);

  const handleUploadFile = useCallback(
    async (file: File) => {
      if (!connection.token.trim()) {
        goToLogin();
        return;
      }
      setUploading(true);
      setNotice(null);
      try {
        const ref = await uploadAttachment(
          { apiBase: connection.apiBase, token: connection.token },
          file,
          activeSession.id,
        );
        setPendingAttachments((prev) => [...prev, ref]);
      } catch (error) {
        if (error instanceof ApiHttpError && error.code === 'FILES_USER_REQUIRED') {
          setNotice({
            text: '当前身份无权上传附件，请退出后使用 user/admin 账号重新登录。',
            needsConfig: true,
          });
        } else {
          setNotice({
            text: error instanceof Error ? error.message : '附件上传失败',
          });
        }
      } finally {
        setUploading(false);
      }
    },
    [activeSession.id, connection.apiBase, connection.token, goToLogin],
  );

  const handleDeleteAttachment = useCallback(
    async (attachmentId: string) => {
      try {
        await deleteAttachment(
          { apiBase: connection.apiBase, token: connection.token },
          attachmentId,
        );
        setPendingAttachments((prev) => prev.filter((item) => item.attachment_id !== attachmentId));
      } catch (error) {
        setNotice({
          text: error instanceof Error ? error.message : '删除附件失败',
          needsConfig: error instanceof ApiHttpError && (error.status === 401 || error.code === 'FILES_USER_REQUIRED'),
        });
      }
    },
    [connection.apiBase, connection.token, setPendingAttachments],
  );

  const handleApprovalDecision = useCallback(
    async (block: ApprovalCardBlock, approved: boolean, comment?: string) => {
      if (isBusy) return;
      if (!connection.token.trim()) {
        goToLogin();
        return;
      }

      const targetMsg = activeSession.messages.find(
        (m): m is AssistantMessage =>
          m.role === 'assistant' &&
          m.blocks.some((b) => b.type === 'approval_card' && b.approvalId === block.approvalId),
      );
      if (!targetMsg) return;

      const existingTrace = targetMsg.blocks.find(
        (b): b is ToolTraceBlock => b.type === 'tool_trace',
      );
      const existingApprovals = targetMsg.blocks
        .filter((b): b is ApprovalCardBlock => b.type === 'approval_card')
        .map((a) =>
          a.approvalId === block.approvalId
            ? { ...a, submitting: true, errorMessage: undefined }
            : a,
        );

      mutateAssistantMessage(activeSession.id, targetMsg.id, (prev) => ({
        ...prev,
        blocks: prev.blocks.map((b) =>
          b.type === 'approval_card' && b.approvalId === block.approvalId
            ? { ...b, submitting: true, errorMessage: undefined }
            : b,
        ),
      }));

      try {
        await runTurnStream({
          sessionId: activeSession.id,
          assistantMsgId: targetMsg.id,
          initialSteps: existingTrace?.steps ?? [],
          initialApprovals: existingApprovals,
          initialRawText: targetMsg.text,
          initialMeta: {
            durationMs: targetMsg.meta.durationMs,
            totalTokens: targetMsg.meta.totalTokens,
            promptTokens: targetMsg.meta.promptTokens,
            completionTokens: targetMsg.meta.completionTokens,
          },
          execute: async (handlers, signal) => {
            try {
              await streamResumeApproval(
                { apiBase: connection.apiBase, token: connection.token },
                {
                  session_id: activeSession.id,
                  approved,
                  approval_id: block.approvalId,
                  comment,
                  stream: true,
                },
                handlers,
                signal,
              );
            } catch (err) {
              const message =
                err instanceof ApiHttpError && err.code === 'APPROVAL_PERMISSION_DENIED'
                  ? '当前身份无权审批发布报告（仅限 admin），请使用管理员账号重新登录。'
                  : err instanceof Error
                    ? err.message
                    : '审批提交失败';
              mutateAssistantMessage(activeSession.id, targetMsg.id, (prev) => ({
                ...prev,
                blocks: prev.blocks.map((b) =>
                  b.type === 'approval_card' && b.approvalId === block.approvalId
                    ? { ...b, submitting: false, errorMessage: message }
                    : b,
                ),
              }));
              throw err;
            }
          },
        });
      } catch {
        // 错误已呈现在卡片内与顶部提示条
      }
    },
    [
      activeSession.id,
      activeSession.messages,
      connection.apiBase,
      connection.token,
      isBusy,
      mutateAssistantMessage,
      goToLogin,
      runTurnStream,
    ],
  );

  const blockActionContext = useMemo<UiBlockActionContext>(
    () => ({
      onApprove: (block, comment) => handleApprovalDecision(block, true, comment),
      onReject: (block, comment) => handleApprovalDecision(block, false, comment),
    }),
    [handleApprovalDecision],
  );

  const badge = sessionStatusBadge(activeSession.status);

  return (
    <div className="flex-1 min-h-0 min-w-0 p-lg flex gap-lg overflow-hidden bg-canvas-bg">
      {/* 3A. 左侧会话历史栏（宽 220px，可折叠） */}
      {historyOpen ? (
        <HistorySidebar
          sessions={sessions}
          activeSessionId={activeSession.id}
          disabled={isBusy}
          onSelect={(id) => {
            selectSession(id);
            setNotice(null);
          }}
          onNewChat={() => {
            createNewSession();
            setNotice(null);
          }}
          onDelete={(id) => {
            void deleteSession(id);
          }}
        />
      ) : null}

      {/* 3B. 中间 AI 对话主区域（占满剩余宽度，内部居中 max-width: 840px） */}
      <section
        aria-label="AI 对话工作区"
        className="flex-1 min-w-0 h-full bg-surface border border-border-subtle rounded-md shadow-sm flex flex-col overflow-hidden"
      >
        {/* 对话顶部栏（彻底无裸露 Token 输入框） */}
        <div className="px-xl py-md border-b border-border-subtle flex items-center justify-between gap-md shrink-0">
          <div className="flex items-center gap-md min-w-0">
            <button
              id="btn-toggle-history"
              type="button"
              aria-label={historyOpen ? '收起会话历史' : '展开会话历史'}
              onClick={() => setHistoryOpen((prev) => !prev)}
              className="p-xs rounded text-on-surface-muted hover:bg-surface-subtle hover:text-on-surface transition-colors duration-state-change"
            >
              {historyOpen ? (
                <PanelLeftClose className="w-[18px] h-[18px]" aria-hidden="true" />
              ) : (
                <PanelLeftOpen className="w-[18px] h-[18px]" aria-hidden="true" />
              )}
            </button>
            <h1 className="m-0 font-headline text-headline-md text-on-surface truncate">
              {activeSession.title}
            </h1>
            <span
              className={`inline-flex items-center gap-xs px-sm py-[3px] rounded-full whitespace-nowrap ${badge.pillClass}`}
            >
              <span
                role="status"
                aria-label={badge.label}
                className={`inline-block w-[7px] h-[7px] rounded-full ${badge.dotClass}`}
              />
              <span className="font-label text-label-sm">{badge.label}</span>
            </span>
          </div>

          <span className="hidden sm:inline font-mono text-mono-sm text-on-surface-muted truncate">
            会话 {activeSession.id.slice(0, 8)}
          </span>
        </div>

        {/* 轻量错误或配置提示条 */}
        {notice ? (
          <div className="px-xl pt-md shrink-0">
            <div
              style={{ maxWidth: '840px' }}
              className="mx-auto rounded-md bg-warning-container/60 border border-warning-border px-md py-sm flex items-center justify-between gap-md text-body-sm text-on-warning-container"
            >
              <div className="flex items-center gap-sm min-w-0">
                <AlertCircle className="w-4 h-4 text-warning shrink-0" aria-hidden="true" />
                <span className="truncate">{notice.text}</span>
              </div>
              <div className="flex items-center gap-sm shrink-0">
                {notice.needsConfig ? (
                  <button
                    type="button"
                    onClick={goToLogin}
                    className="inline-flex items-center gap-xs px-sm py-[2px] rounded bg-primary text-on-primary text-label-sm hover:bg-primary-hover"
                  >
                    <span>重新登录</span>
                  </button>
                ) : null}
                <button
                  type="button"
                  onClick={() => setNotice(null)}
                  className="text-label-sm text-on-warning-container/80 hover:text-on-warning-container"
                >
                  关闭
                </button>
              </div>
            </div>
          </div>
        ) : null}

        {/* 对话流（居中 840px） */}
        <div className="flex-1 min-h-0 px-xl py-xl overflow-y-auto">
          <div style={{ maxWidth: '840px' }} className="w-full mx-auto flex flex-col gap-xl">
            {activeSession.messages.length === 0 ? (
              <div className="py-2xl flex flex-col items-center text-center gap-lg">
                <div className="w-11 h-11 rounded-md bg-primary-container text-on-primary-container flex items-center justify-center border border-primary/15">
                  <Sparkles className="w-5 h-5" aria-hidden="true" />
                </div>
                <div className="max-w-lg">
                  <h2 className="m-0 font-headline text-headline-lg text-on-surface">
                    今天想分析哪项运营指标？
                  </h2>
                  <p className="m-0 mt-sm font-body text-body-md text-on-surface-muted">
                    所有核心指标与转化率贡献均直接来自服务端工具回执投影，严格受证据约束，不输出原始 JSON 代码块。
                  </p>
                </div>

                {!connection.token.trim() ? (
                  <button
                    type="button"
                    onClick={goToLogin}
                    className="inline-flex items-center gap-xs px-lg py-sm rounded bg-primary text-on-primary hover:bg-primary-hover transition-colors duration-state-change text-label-lg"
                  >
                    <span>前往登录</span>
                  </button>
                ) : null}

                <div className="w-full grid grid-cols-1 sm:grid-cols-2 gap-md text-left pt-sm">
                  {QUICK_PROMPTS.map((item) => (
                    <button
                      key={item.title}
                      type="button"
                      disabled={isBusy}
                      onClick={() => void sendMessage(item.prompt)}
                      className="bg-canvas-bg hover:bg-primary-container/60 border border-border-subtle hover:border-primary/30 rounded-md p-lg transition-colors duration-state-change flex flex-col gap-xs"
                    >
                      <span className="font-headline text-headline-sm text-on-surface">
                        {item.title}
                      </span>
                      <span className="font-body text-body-sm text-primary">
                        “{item.prompt}”
                      </span>
                      <span className="font-label text-label-sm text-on-surface-muted mt-xs">
                        {item.hint}
                      </span>
                    </button>
                  ))}
                </div>
              </div>
            ) : (
              activeSession.messages.map((message, index) => {
                if (message.role === 'user') {
                  return (
                    <div key={message.id} className="flex justify-end">
                      <div className="bg-primary text-on-primary rounded-md px-lg py-md max-w-[78%] shadow-sm flex flex-col gap-xs">
                        <p className="m-0 font-body text-body-md text-on-primary whitespace-pre-wrap break-words">
                          {message.text}
                        </p>
                        {message.attachments && message.attachments.length > 0 ? (
                          <div className="flex flex-wrap gap-xs pt-xs border-t border-on-primary/15">
                            {message.attachments.map((att) => (
                              <span
                                key={att.attachment_id}
                                className="inline-flex items-center gap-1 px-sm py-[2px] rounded-full bg-on-primary/15 text-on-primary font-label text-label-sm"
                              >
                                <Paperclip className="w-3 h-3" aria-hidden="true" />
                                {att.filename}
                              </span>
                            ))}
                          </div>
                        ) : null}
                      </div>
                    </div>
                  );
                }

                // 助手消息：通过动态组件注册表（ui_blocks）按需渲染
                const beforeTextBlocks = message.blocks.filter(
                  (b) => b.type === 'tool_trace' && b.placement !== 'after_text',
                );
                const afterTextBlocks = message.blocks.filter(
                  (b) => !(b.type === 'tool_trace' && b.placement !== 'after_text'),
                );

                // 找到紧邻的上一条用户提问，支持重新生成
                let precedingUserText: string | undefined;
                for (let i = index - 1; i >= 0; i -= 1) {
                  const candidate = activeSession.messages[i];
                  if (candidate.role === 'user') {
                    precedingUserText = candidate.text;
                    break;
                  }
                }
                const isLastAssistant = index === activeSession.messages.length - 1;

                return (
                  <div
                    key={message.id}
                    data-role="assistant-turn"
                    className="flex flex-col gap-md w-full"
                  >
                    <UiBlockList blocks={beforeTextBlocks} context={blockActionContext} />

                    <ProseRenderer
                      text={message.text}
                      streaming={message.meta.status === 'streaming'}
                    />

                    <UiBlockList blocks={afterTextBlocks} context={blockActionContext} />

                    <AssistantFooter
                      copyText={message.text}
                      meta={message.meta}
                      canRegenerate={
                        isLastAssistant &&
                        !isBusy &&
                        !hasPendingApproval &&
                        Boolean(precedingUserText)
                      }
                      onRegenerate={
                        precedingUserText
                          ? () => void sendMessage(precedingUserText)
                          : undefined
                      }
                    />
                  </div>
                );
              })
            )}
            <div ref={streamEndRef} />
          </div>
        </div>

        {/* 底部独立圆角卡片输入框（细节修复 #1） */}
        <ChatComposer
          value={draft}
          onChange={setDraft}
          onSubmit={() =>
            void sendMessage(undefined, {
              resumePaused: activeSession.status === 'paused',
            })
          }
          onStop={() => void handleStop()}
          onResumePaused={() => void sendMessage('', { resumePaused: true })}
          onUploadFile={handleUploadFile}
          onDeleteAttachment={handleDeleteAttachment}
          onClientNotice={(msg) => setNotice({ text: msg })}
          attachments={pendingAttachments}
          onRemoveAttachment={(id) =>
            setPendingAttachments((prev) => prev.filter((item) => item.attachment_id !== id))
          }
          busy={isCurrentSessionBusy}
          uploading={uploading}
          isPaused={activeSession.status === 'paused'}
          hasPendingApproval={hasPendingApproval}
        />
      </section>
    </div>
  );
}
