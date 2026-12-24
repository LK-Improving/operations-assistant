import type { AttachmentRef, OperationsView, TablePreviewItem } from './protocol';

export type UiBlockType =
  | 'tool_trace'
  | 'kpi_strip'
  | 'breakdown_bars'
  | 'citations'
  | 'approval_card'
  | 'table_preview';

export interface ToolTraceStep {
  id: string;
  toolName: string;
  label: string;
  arguments?: Record<string, unknown>;
  status: 'running' | 'success' | 'error' | 'denied' | 'pending_approval';
  durationMs?: number;
  errorCode?: string | null;
  detail?: string;
}

export interface ToolTraceBlock {
  id: string;
  type: 'tool_trace';
  runId?: string;
  placement?: 'before_text' | 'after_text';
  defaultExpanded?: boolean;
  steps: ToolTraceStep[];
  totalDurationMs?: number;
}

export interface KpiDelta {
  label: string;
  tone: 'positive' | 'negative' | 'neutral';
}

export interface KpiItem {
  key: string;
  label: string;
  value: string;
  delta?: KpiDelta;
}

export interface KpiStripGroup {
  key: string;
  title: string;
  subtitle?: string;
  items: KpiItem[];
}

export interface KpiStripBlock {
  id: string;
  type: 'kpi_strip';
  runId?: string;
  groups: KpiStripGroup[];
}

export interface BreakdownBarItem {
  key: string;
  label: string;
  valueLabel: string;
  ratio: number; // 0..100
  polarity?: 'positive' | 'negative' | 'neutral';
  subtext?: string;
}

export interface BreakdownBarsBlock {
  id: string;
  type: 'breakdown_bars';
  runId?: string;
  title: string;
  comparisonLabel?: string;
  overallChangeLabel?: string;
  overallPolarity?: 'positive' | 'negative' | 'neutral';
  sourceLabel?: string;
  status: 'ok' | 'insufficient';
  message?: string;
  items: BreakdownBarItem[];
  footnote?: string;
  defaultExpanded?: boolean;
}

export interface CitationItem {
  id: string; // e.g. "S1"
  citationId?: string; // e.g. "S1a2b3c4d5e"
  docId?: string;
  chunkId?: string;
  title: string;
  source?: string;
  excerpt?: string;
  content?: string;
  score?: number | null;
}

export interface CitationsBlock {
  id: string;
  type: 'citations';
  runId?: string;
  items: CitationItem[];
}

export type ApprovalStatus =
  | 'pending'
  | 'approved'
  | 'rejected'
  | 'publishing'
  | 'failed'
  | 'expired';

export interface ApprovalCardBlock {
  id: string;
  type: 'approval_card';
  runId?: string;
  approvalId: string;
  sessionId: string;
  toolCallId?: string;
  toolName: string;
  title?: string;
  description?: string;
  arguments: Record<string, unknown>;
  requestedBy?: string;
  requiredRoles?: string[];
  status: ApprovalStatus;
  reportId?: string;
  reportStatus?: string;
  approveLabel?: string;
  reviewerId?: string;
  reviewComment?: string;
  submitting?: boolean;
  errorMessage?: string;
}

export interface TablePreviewBlock {
  id: string;
  type: 'table_preview';
  runId?: string;
  tables: TablePreviewItem[];
}

export type UiBlock =
  | ToolTraceBlock
  | KpiStripBlock
  | BreakdownBarsBlock
  | CitationsBlock
  | ApprovalCardBlock
  | TablePreviewBlock;

export interface AssistantMessageMeta {
  runId?: string;
  durationMs?: number;
  totalTokens?: number;
  promptTokens?: number;
  completionTokens?: number;
  node?: string;
  totalSteps?: number;
  traceId?: string;
  status: 'streaming' | 'completed' | 'paused' | 'awaiting_approval' | 'error';
  pausedReason?: string;
}

export interface UserMessage {
  id: string;
  role: 'user';
  text: string;
  attachments?: AttachmentRef[];
  createdAt: number;
}

export interface AssistantMessage {
  id: string;
  role: 'assistant';
  text: string;
  blocks: UiBlock[];
  meta: AssistantMessageMeta;
  createdAt: number;
}

export type ChatMessage = UserMessage | AssistantMessage;

export type SessionStatus = 'ready' | 'running' | 'awaiting_approval' | 'paused' | 'error';

export interface ChatSession {
  id: string;
  title: string;
  subtitle: string;
  status: SessionStatus;
  messages: ChatMessage[];
  operations: OperationsView;
  updatedAt: number;
  createdAt: number;
}

export interface AuthUserMeta {
  userId: string;
  tenantId: string;
  roles: string[];
  expiresAt?: number;
}

export interface ConnectionConfig {
  apiBase: string;
  token: string;
  workspaceName: string;
  dataModeLabel: string;
  authUser?: AuthUserMeta | null;
}
