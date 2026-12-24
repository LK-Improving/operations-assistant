import type {
  ApprovalDetailResponse,
  ApprovalRecord,
  AttachmentRef,
  BusinessFacetsResponse,
  BusinessImportResponse,
  BusinessQueryResponse,
  BusinessRecordDetailResponse,
  BusinessResourceName,
  BusinessSeedResponse,
  BusinessStatusResponse,
  ChannelBreakdownResponse,
  CitationsView,
  DataSourceStatus,
  DatasetFacetsResponse,
  DatasetFilterCondition,
  DatasetListResponse,
  DatasetQueryResponse,
  JoinPreviewResponse,
  KnowledgeBase,
  KnowledgeChunksResponse,
  KnowledgeDocument,
  KnowledgeEvalPresetResponse,
  KnowledgeEvalRequest,
  KnowledgeEvalResponse,
  KnowledgeSearchRequest,
  KnowledgeSearchResponse,
  KnowledgeStatsResponse,
  LoginResponse,
  MetricsImportResult,
  MetricsOverviewResponse,
  MetricsTrendResponse,
  OperationsView,
  OpsReportDTO,
  OpsReportListResponse,
  SeedEcommerceResponse,
  SessionSnapshotResponse,
  SSEAgentEnvelope,
  TablePreviewView,
} from '@/types/protocol';

export interface OperationsFrameMeta {
  runId?: string;
  traceId?: string;
  scope?: string;
}

export interface StreamEventHandlers {
  onRunStart?: (data: Record<string, unknown>, traceId?: string) => void;
  onNodeStart?: (data: Record<string, unknown>) => void;
  onNodeEnd?: (data: Record<string, unknown>) => void;
  onToolCall?: (data: {
    tool_call_id: string;
    tool_name: string;
    arguments: Record<string, unknown>;
  }) => void;
  onToolResult?: (data: {
    tool_call_id: string;
    tool_name: string;
    ok: boolean;
    error_code?: string | null;
    result: string;
    duration_ms?: number;
  }) => void;
  onPermissionDenied?: (data: Record<string, unknown>) => void;
  onApprovalRequired?: (data: {
    approval_id: string;
    checkpoint_id?: string;
    tool_call_id: string;
    tool_name: string;
    arguments: Record<string, unknown>;
    requested_by?: string;
    required_roles?: string[];
  }) => void;
  onApprovalResolved?: (data: {
    approval_id: string;
    decision: 'approved' | 'rejected';
    tool_call_id?: string;
    tool_name?: string;
    arguments?: Record<string, unknown>;
    reviewer_id?: string;
    comment?: string | null;
  }) => void;
  onTextDelta?: (accumulatedRaw: string, delta: string) => void;
  onTextDone?: (content: string, usage?: unknown, resumedFromPause?: boolean) => void;
  onOperations?: (view: OperationsView, meta?: OperationsFrameMeta) => void;
  onCitations?: (view: CitationsView, meta?: OperationsFrameMeta) => void;
  onTablePreview?: (view: TablePreviewView, meta?: OperationsFrameMeta) => void;
  onRunPaused?: (data: {
    checkpoint_id?: string;
    reason?: string;
    resume_node?: string;
    partial_text?: string;
    remaining_tool_calls_count?: number;
    step?: number;
  }) => void;
  onMaxStepsFallback?: (data: Record<string, unknown>) => void;
  onError?: (message: string, code?: string) => void;
  onRunEnd?: (data: {
    status: string;
    checkpoint_id?: string | null;
    total_steps?: number;
    final_answer?: string;
    duration_ms?: number;
    usage?: unknown;
  }) => void;
}

export interface ApiClientOptions {
  apiBase: string;
  token: string;
}

function resolveUrl(apiBase: string, endpoint: string): string {
  const cleanBase = apiBase.trim().replace(/\/$/, '');
  return `${cleanBase}${endpoint}`;
}

function authHeaders(token: string, extra?: Record<string, string>): Record<string, string> {
  return {
    Authorization: `Bearer ${token.trim()}`,
    ...extra,
  };
}

async function parseErrorDetail(response: Response): Promise<string> {
  if (response.status === 401) {
    return '登录已过期，请重新登录。';
  }
  try {
    const json = (await response.json()) as {
      detail?: { error?: string; message?: string } | string;
      error?: string;
      message?: string;
    };
    if (json.detail && typeof json.detail === 'object') {
      return json.detail.message || json.detail.error || `请求失败（${response.status}）`;
    }
    if (typeof json.detail === 'string') return json.detail;
    if (json.message) return json.message;
    if (json.error) return json.error;
  } catch {
    // ignore non-JSON body
  }
  return `请求失败（HTTP ${response.status}）`;
}

export function consumeSseFrame(
  block: string,
  handlers: StreamEventHandlers,
  accumulatedDeltas: string,
): string {
  const lines = block.split('\n');
  let eventName = 'message';
  const dataLines: string[] = [];

  for (const line of lines) {
    if (line.startsWith('event:')) {
      eventName = line.slice(6).trim();
    } else if (line.startsWith('data:')) {
      dataLines.push(line.slice(5).trimStart());
    }
  }

  const rawData = dataLines.join('\n').trim();
  if (!rawData) return accumulatedDeltas;

  let payload: SSEAgentEnvelope;
  try {
    payload = JSON.parse(rawData) as SSEAgentEnvelope;
  } catch {
    return accumulatedDeltas;
  }

  const effectiveEvent = eventName !== 'message' ? eventName : payload.type || 'message';
  const body = (payload.data ?? {}) as Record<string, unknown>;

  switch (effectiveEvent) {
    case 'run_start':
      handlers.onRunStart?.(body, payload.trace_id);
      return accumulatedDeltas;
    case 'node_start':
      handlers.onNodeStart?.(body);
      return accumulatedDeltas;
    case 'node_end':
      handlers.onNodeEnd?.(body);
      return accumulatedDeltas;
    case 'tool_call':
      handlers.onToolCall?.({
        tool_call_id: String(body.tool_call_id ?? ''),
        tool_name: String(body.tool_name ?? 'tool'),
        arguments:
          body.arguments && typeof body.arguments === 'object'
            ? (body.arguments as Record<string, unknown>)
            : {},
      });
      return accumulatedDeltas;
    case 'tool_result':
      handlers.onToolResult?.({
        tool_call_id: String(body.tool_call_id ?? ''),
        tool_name: String(body.tool_name ?? 'tool'),
        ok: Boolean(body.ok),
        error_code: body.error_code ? String(body.error_code) : null,
        result: String(body.result ?? ''),
        duration_ms: typeof body.duration_ms === 'number' ? body.duration_ms : undefined,
      });
      return accumulatedDeltas;
    case 'permission_denied':
      handlers.onPermissionDenied?.(body);
      return accumulatedDeltas;
    case 'approval_required':
      handlers.onApprovalRequired?.({
        approval_id: String(body.approval_id ?? ''),
        checkpoint_id: body.checkpoint_id ? String(body.checkpoint_id) : undefined,
        tool_call_id: String(body.tool_call_id ?? ''),
        tool_name: String(body.tool_name ?? ''),
        arguments:
          body.arguments && typeof body.arguments === 'object'
            ? (body.arguments as Record<string, unknown>)
            : {},
        requested_by: body.requested_by ? String(body.requested_by) : undefined,
        required_roles: Array.isArray(body.required_roles)
          ? body.required_roles.map(String)
          : undefined,
      });
      return accumulatedDeltas;
    case 'approval_resolved':
      handlers.onApprovalResolved?.({
        approval_id: String(body.approval_id ?? ''),
        decision: body.decision === 'approved' ? 'approved' : 'rejected',
        tool_call_id: body.tool_call_id ? String(body.tool_call_id) : undefined,
        tool_name: body.tool_name ? String(body.tool_name) : undefined,
        arguments:
          body.arguments && typeof body.arguments === 'object'
            ? (body.arguments as Record<string, unknown>)
            : undefined,
        reviewer_id: body.reviewer_id ? String(body.reviewer_id) : undefined,
        comment: typeof body.comment === 'string' ? body.comment : null,
      });
      return accumulatedDeltas;
    case 'text_delta': {
      const delta = String(body.delta ?? '');
      const next = accumulatedDeltas + delta;
      handlers.onTextDelta?.(next, delta);
      return next;
    }
    case 'text_done': {
      const resumed = Boolean(body.resumed_from_pause);
      const content =
        resumed && typeof body.full_content === 'string'
          ? body.full_content
          : String(body.content ?? '');
      handlers.onTextDone?.(content, body.usage, resumed);
      return '';
    }
    case 'operations':
      handlers.onOperations?.(body as unknown as OperationsView, {
        runId: typeof payload.run_id === 'string' ? payload.run_id : undefined,
        traceId: typeof payload.trace_id === 'string' ? payload.trace_id : undefined,
        scope: typeof payload.scope === 'string' ? payload.scope : undefined,
      });
      return accumulatedDeltas;
    case 'citations':
      handlers.onCitations?.(body as unknown as CitationsView, {
        runId: typeof payload.run_id === 'string' ? payload.run_id : undefined,
        traceId: typeof payload.trace_id === 'string' ? payload.trace_id : undefined,
        scope: typeof payload.scope === 'string' ? payload.scope : undefined,
      });
      return accumulatedDeltas;
    case 'table_preview':
      handlers.onTablePreview?.(body as unknown as TablePreviewView, {
        runId: typeof payload.run_id === 'string' ? payload.run_id : undefined,
        traceId: typeof payload.trace_id === 'string' ? payload.trace_id : undefined,
        scope: typeof payload.scope === 'string' ? payload.scope : undefined,
      });
      return accumulatedDeltas;
    case 'run_paused':
      handlers.onRunPaused?.({
        checkpoint_id: body.checkpoint_id ? String(body.checkpoint_id) : undefined,
        reason: body.reason ? String(body.reason) : undefined,
        resume_node: body.resume_node ? String(body.resume_node) : undefined,
        partial_text: typeof body.partial_text === 'string' ? body.partial_text : undefined,
        remaining_tool_calls_count:
          typeof body.remaining_tool_calls_count === 'number'
            ? body.remaining_tool_calls_count
            : undefined,
        step: typeof body.step === 'number' ? body.step : undefined,
      });
      return accumulatedDeltas;
    case 'max_steps_fallback':
      handlers.onMaxStepsFallback?.(body);
      return accumulatedDeltas;
    case 'error': {
      const code = body.code ? String(body.code) : 'ERROR';
      const msg = body.message ? String(body.message) : `执行异常（${code}）`;
      handlers.onError?.(msg, code);
      return accumulatedDeltas;
    }
    case 'run_end':
      handlers.onRunEnd?.({
        status: String(body.status ?? 'completed'),
        checkpoint_id: body.checkpoint_id ? String(body.checkpoint_id) : null,
        total_steps: typeof body.total_steps === 'number' ? body.total_steps : undefined,
        final_answer: typeof body.final_answer === 'string' ? body.final_answer : undefined,
        duration_ms: typeof body.duration_ms === 'number' ? body.duration_ms : undefined,
        usage: body.usage,
      });
      return accumulatedDeltas;
    default:
      return accumulatedDeltas;
  }
}

async function readSseResponse(
  response: Response,
  handlers: StreamEventHandlers,
): Promise<void> {
  if (!response.ok || !response.body) {
    throw await parseStructuredApiError(response);
  }
  const contentType = response.headers.get('content-type') || '';
  if (!contentType.toLowerCase().includes('text/event-stream')) {
    throw new Error('接口未返回 SSE 事件流，请检查后端服务与代理设置。');
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  let deltas = '';

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, '\n');
    const blocks = buffer.split('\n\n');
    buffer = blocks.pop() ?? '';
    for (const block of blocks) {
      if (block.trim()) {
        deltas = consumeSseFrame(block, handlers, deltas);
      }
    }
  }
  if (buffer.trim()) {
    consumeSseFrame(buffer, handlers, deltas);
  }
}

export async function streamChat(
  options: ApiClientOptions,
  payload: {
    session_id: string;
    message?: string;
    resume_paused?: boolean;
    attachments?: AttachmentRef[];
    max_steps?: number;
  },
  handlers: StreamEventHandlers,
  signal?: AbortSignal,
): Promise<void> {
  const response = await fetch(resolveUrl(options.apiBase, '/api/v1/chat'), {
    method: 'POST',
    headers: authHeaders(options.token, { 'Content-Type': 'application/json' }),
    body: JSON.stringify(payload),
    signal,
  });
  await readSseResponse(response, handlers);
}

export async function streamResumeApproval(
  options: ApiClientOptions,
  payload: {
    session_id: string;
    approved: boolean;
    approval_id?: string;
    comment?: string;
    edited_arguments?: Record<string, unknown>;
    stream?: boolean;
  },
  handlers: StreamEventHandlers,
  signal?: AbortSignal,
): Promise<void> {
  const response = await fetch(resolveUrl(options.apiBase, '/api/v1/resume'), {
    method: 'POST',
    headers: authHeaders(options.token, { 'Content-Type': 'application/json' }),
    body: JSON.stringify({ ...payload, stream: true }),
    signal,
  });
  await readSseResponse(response, handlers);
}

export async function cancelSessionRun(
  options: ApiClientOptions,
  sessionId: string,
  reason?: string,
): Promise<{ cancelled: boolean; status: string; message: string }> {
  const response = await fetch(
    resolveUrl(options.apiBase, `/api/v1/sessions/${encodeURIComponent(sessionId)}/cancel`),
    {
      method: 'POST',
      headers: authHeaders(options.token, { 'Content-Type': 'application/json' }),
      body: JSON.stringify(reason ? { reason } : {}),
    },
  );
  if (!response.ok) {
    throw new Error(await parseErrorDetail(response));
  }
  return (await response.json()) as { cancelled: boolean; status: string; message: string };
}

export async function deleteRemoteSession(
  options: ApiClientOptions,
  sessionId: string,
): Promise<void> {
  if (!options.token.trim()) return;
  const response = await fetch(
    resolveUrl(options.apiBase, `/api/v1/sessions/${encodeURIComponent(sessionId)}`),
    {
      method: 'DELETE',
      headers: authHeaders(options.token),
    },
  );
  if (!response.ok && response.status !== 404) {
    throw new Error(await parseErrorDetail(response));
  }
}

export async function fetchSessionSnapshot(
  options: ApiClientOptions,
  sessionId: string,
): Promise<SessionSnapshotResponse> {
  const response = await fetch(
    resolveUrl(options.apiBase, `/api/v1/sessions/${encodeURIComponent(sessionId)}`),
    {
      method: 'GET',
      headers: authHeaders(options.token),
    },
  );
  if (!response.ok) {
    throw new Error(await parseErrorDetail(response));
  }
  return (await response.json()) as SessionSnapshotResponse;
}

export async function fetchSessionOperations(
  options: ApiClientOptions,
  sessionId: string,
): Promise<OperationsView> {
  const response = await fetch(
    resolveUrl(options.apiBase, `/api/v1/sessions/${encodeURIComponent(sessionId)}/operations`),
    {
      method: 'GET',
      headers: authHeaders(options.token),
    },
  );
  if (!response.ok) {
    throw new Error(await parseErrorDetail(response));
  }
  return (await response.json()) as OperationsView;
}

export async function fetchPendingApproval(
  options: ApiClientOptions,
  sessionId: string,
): Promise<ApprovalRecord | null> {
  const response = await fetch(
    resolveUrl(options.apiBase, `/api/v1/approvals/${encodeURIComponent(sessionId)}`),
    {
      method: 'GET',
      headers: authHeaders(options.token),
    },
  );
  if (response.status === 404) return null;
  if (!response.ok) {
    throw new Error(await parseErrorDetail(response));
  }
  return (await response.json()) as ApprovalRecord;
}

export async function uploadAttachment(
  options: ApiClientOptions,
  file: File,
  sessionId: string,
): Promise<AttachmentRef> {
  const form = new FormData();
  form.append('file', file);
  form.append('session_id', sessionId);

  const response = await fetch(resolveUrl(options.apiBase, '/api/v1/files/upload'), {
    method: 'POST',
    headers: authHeaders(options.token),
    body: form,
  });
  if (response.status === 404) {
    throw new Error('后端未启用附件扩展（extensions/files），当前不支持上传。');
  }
  if (!response.ok) {
    throw await parseStructuredApiError(response);
  }
  return (await response.json()) as AttachmentRef;
}

export async function deleteAttachment(
  options: ApiClientOptions,
  attachmentId: string,
): Promise<{ attachment_id: string; deleted: boolean }> {
  const response = await fetch(
    resolveUrl(options.apiBase, `/api/v1/files/${encodeURIComponent(attachmentId)}`),
    {
      method: 'DELETE',
      headers: authHeaders(options.token),
    },
  );
  if (!response.ok) {
    throw await parseStructuredApiError(response);
  }
  return (await response.json()) as { attachment_id: string; deleted: boolean };
}

export async function checkBackendHealth(apiBase: string): Promise<boolean> {
  try {
    const response = await fetch(resolveUrl(apiBase, '/health'), {
      method: 'GET',
    });
    if (!response.ok) return false;
    const data = (await response.json()) as { status?: string };
    return data.status === 'ok';
  } catch {
    return false;
  }
}

export class ApiHttpError extends Error {
  status: number;

  code?: string;

  constructor(message: string, status: number, code?: string) {
    super(message);
    this.name = 'ApiHttpError';
    this.status = status;
    this.code = code;
  }
}

async function parseStructuredApiError(response: Response): Promise<ApiHttpError> {
  if (response.status === 401) {
    return new ApiHttpError('登录已过期，请重新登录。', 401, 'UNAUTHENTICATED');
  }
  try {
    const json = (await response.json()) as {
      detail?: { error?: string; message?: string } | string;
      error?: string;
      message?: string;
    };
    if (json.detail && typeof json.detail === 'object') {
      return new ApiHttpError(
        json.detail.message || json.detail.error || `请求失败（${response.status}）`,
        response.status,
        json.detail.error,
      );
    }
    if (typeof json.detail === 'string') {
      return new ApiHttpError(json.detail, response.status);
    }
    return new ApiHttpError(
      json.message || json.error || `请求失败（HTTP ${response.status}）`,
      response.status,
      json.error,
    );
  } catch {
    return new ApiHttpError(`请求失败（HTTP ${response.status}）`, response.status);
  }
}

export async function listKnowledgeBases(options: ApiClientOptions): Promise<KnowledgeBase[]> {
  const response = await fetch(resolveUrl(options.apiBase, '/api/v1/knowledge/bases'), {
    method: 'GET',
    headers: authHeaders(options.token),
  });
  if (!response.ok) throw await parseStructuredApiError(response);
  const data = (await response.json()) as { count: number; bases: KnowledgeBase[] };
  return data.bases ?? [];
}

export async function createKnowledgeBase(
  options: ApiClientOptions,
  payload: { name: string; description?: string; allowed_roles?: string[] },
): Promise<KnowledgeBase> {
  const response = await fetch(resolveUrl(options.apiBase, '/api/v1/knowledge/bases'), {
    method: 'POST',
    headers: authHeaders(options.token, { 'Content-Type': 'application/json' }),
    body: JSON.stringify(payload),
  });
  if (!response.ok) throw await parseStructuredApiError(response);
  return (await response.json()) as KnowledgeBase;
}

export async function updateKnowledgeBase(
  options: ApiClientOptions,
  kbId: string,
  payload: { name: string; description?: string },
): Promise<KnowledgeBase> {
  const response = await fetch(
    resolveUrl(options.apiBase, `/api/v1/knowledge/bases/${encodeURIComponent(kbId)}`),
    {
      method: 'POST',
      headers: authHeaders(options.token, { 'Content-Type': 'application/json' }),
      body: JSON.stringify(payload),
    },
  );
  if (!response.ok) throw await parseStructuredApiError(response);
  return (await response.json()) as KnowledgeBase;
}

export async function deleteKnowledgeBase(
  options: ApiClientOptions,
  kbId: string,
  force = false,
): Promise<{ kb_id: string; deleted: boolean; deleted_documents: number }> {
  const suffix = force ? '?force=true' : '';
  const response = await fetch(
    resolveUrl(options.apiBase, `/api/v1/knowledge/bases/${encodeURIComponent(kbId)}${suffix}`),
    {
      method: 'DELETE',
      headers: authHeaders(options.token),
    },
  );
  if (!response.ok) throw await parseStructuredApiError(response);
  return (await response.json()) as { kb_id: string; deleted: boolean; deleted_documents: number };
}

export async function listKnowledgeDocuments(
  options: ApiClientOptions,
  kbId: string,
  params?: { status?: string; q?: string },
): Promise<KnowledgeDocument[]> {
  const qs = new URLSearchParams();
  if (params?.status) qs.set('status', params.status);
  if (params?.q) qs.set('q', params.q);
  const query = qs.toString() ? `?${qs.toString()}` : '';
  const response = await fetch(
    resolveUrl(
      options.apiBase,
      `/api/v1/knowledge/bases/${encodeURIComponent(kbId)}/documents${query}`,
    ),
    {
      method: 'GET',
      headers: authHeaders(options.token),
    },
  );
  if (!response.ok) throw await parseStructuredApiError(response);
  const data = (await response.json()) as { count: number; documents: KnowledgeDocument[] };
  return data.documents ?? [];
}

export async function uploadKnowledgeDocument(
  options: ApiClientOptions,
  kbId: string,
  file: File,
  extra?: { title?: string; allowedRoles?: string[] },
): Promise<KnowledgeDocument> {
  const form = new FormData();
  form.append('file', file);
  if (extra?.title?.trim()) form.append('title', extra.title.trim());
  if (extra?.allowedRoles && extra.allowedRoles.length > 0) {
    form.append('allowed_roles', JSON.stringify(extra.allowedRoles));
  }
  const response = await fetch(
    resolveUrl(options.apiBase, `/api/v1/knowledge/bases/${encodeURIComponent(kbId)}/documents`),
    {
      method: 'POST',
      headers: authHeaders(options.token),
      body: form,
    },
  );
  if (!response.ok) throw await parseStructuredApiError(response);
  return (await response.json()) as KnowledgeDocument;
}

export async function listDocumentChunks(
  options: ApiClientOptions,
  docId: string,
  params?: { limit?: number; offset?: number },
): Promise<KnowledgeChunksResponse> {
  const qs = new URLSearchParams();
  if (params?.limit) qs.set('limit', String(params.limit));
  if (params?.offset !== undefined) qs.set('offset', String(params.offset));
  const query = qs.toString() ? `?${qs.toString()}` : '';
  const response = await fetch(
    resolveUrl(options.apiBase, `/api/v1/knowledge/documents/${encodeURIComponent(docId)}/chunks${query}`),
    {
      method: 'GET',
      headers: authHeaders(options.token),
    },
  );
  if (!response.ok) throw await parseStructuredApiError(response);
  return (await response.json()) as KnowledgeChunksResponse;
}

export async function publishKnowledgeDocument(
  options: ApiClientOptions,
  docId: string,
): Promise<KnowledgeDocument> {
  const response = await fetch(
    resolveUrl(options.apiBase, `/api/v1/knowledge/documents/${encodeURIComponent(docId)}/publish`),
    {
      method: 'POST',
      headers: authHeaders(options.token),
    },
  );
  if (!response.ok) throw await parseStructuredApiError(response);
  return (await response.json()) as KnowledgeDocument;
}

export async function disableKnowledgeDocument(
  options: ApiClientOptions,
  docId: string,
): Promise<KnowledgeDocument> {
  const response = await fetch(
    resolveUrl(options.apiBase, `/api/v1/knowledge/documents/${encodeURIComponent(docId)}/disable`),
    {
      method: 'POST',
      headers: authHeaders(options.token),
    },
  );
  if (!response.ok) throw await parseStructuredApiError(response);
  return (await response.json()) as KnowledgeDocument;
}

export async function retryKnowledgeDocument(
  options: ApiClientOptions,
  docId: string,
): Promise<KnowledgeDocument> {
  const response = await fetch(
    resolveUrl(options.apiBase, `/api/v1/knowledge/documents/${encodeURIComponent(docId)}/retry`),
    {
      method: 'POST',
      headers: authHeaders(options.token),
    },
  );
  if (!response.ok) throw await parseStructuredApiError(response);
  return (await response.json()) as KnowledgeDocument;
}

export async function deleteKnowledgeDocument(
  options: ApiClientOptions,
  docId: string,
): Promise<{ doc_id: string; deleted: boolean }> {
  const response = await fetch(
    resolveUrl(options.apiBase, `/api/v1/knowledge/documents/${encodeURIComponent(docId)}`),
    {
      method: 'DELETE',
      headers: authHeaders(options.token),
    },
  );
  if (!response.ok) throw await parseStructuredApiError(response);
  return (await response.json()) as { doc_id: string; deleted: boolean };
}

export async function searchKnowledge(
  options: ApiClientOptions,
  payload: KnowledgeSearchRequest,
): Promise<KnowledgeSearchResponse> {
  const response = await fetch(resolveUrl(options.apiBase, '/api/v1/knowledge/search'), {
    method: 'POST',
    headers: authHeaders(options.token, { 'Content-Type': 'application/json' }),
    body: JSON.stringify(payload),
  });
  if (!response.ok) throw await parseStructuredApiError(response);
  return (await response.json()) as KnowledgeSearchResponse;
}

export async function fetchKnowledgeEvalPresets(
  options: ApiClientOptions,
  params?: { kbId?: string; limit?: number },
): Promise<KnowledgeEvalPresetResponse> {
  const qs = new URLSearchParams();
  if (params?.kbId) qs.set('kb_id', params.kbId);
  if (params?.limit) qs.set('limit', String(params.limit));
  const suffix = qs.toString() ? `?${qs.toString()}` : '';
  const response = await fetch(resolveUrl(options.apiBase, `/api/v1/knowledge/eval-presets${suffix}`), {
    method: 'GET',
    headers: authHeaders(options.token),
  });
  if (!response.ok) throw await parseStructuredApiError(response);
  return (await response.json()) as KnowledgeEvalPresetResponse;
}

export async function evaluateKnowledgeRetrieval(
  options: ApiClientOptions,
  payload: KnowledgeEvalRequest,
): Promise<KnowledgeEvalResponse> {
  const response = await fetch(resolveUrl(options.apiBase, '/api/v1/knowledge/evaluate'), {
    method: 'POST',
    headers: authHeaders(options.token, { 'Content-Type': 'application/json' }),
    body: JSON.stringify(payload),
  });
  if (!response.ok) throw await parseStructuredApiError(response);
  return (await response.json()) as KnowledgeEvalResponse;
}

export async function fetchKnowledgeStats(
  options: ApiClientOptions,
): Promise<KnowledgeStatsResponse> {
  const response = await fetch(resolveUrl(options.apiBase, '/api/v1/knowledge/stats'), {
    method: 'GET',
    headers: authHeaders(options.token),
  });
  if (!response.ok) throw await parseStructuredApiError(response);
  return (await response.json()) as KnowledgeStatsResponse;
}

export async function fetchMetricsStatus(
  options: ApiClientOptions,
): Promise<DataSourceStatus> {
  const response = await fetch(resolveUrl(options.apiBase, '/api/v1/metrics/status'), {
    method: 'GET',
    headers: authHeaders(options.token),
  });
  if (!response.ok) throw await parseStructuredApiError(response);
  return (await response.json()) as DataSourceStatus;
}

export async function fetchMetricsOverview(
  options: ApiClientOptions,
  date?: string,
): Promise<MetricsOverviewResponse> {
  const qs = date?.trim() ? `?date=${encodeURIComponent(date.trim())}` : '';
  const response = await fetch(resolveUrl(options.apiBase, `/api/v1/metrics/overview${qs}`), {
    method: 'GET',
    headers: authHeaders(options.token),
  });
  if (!response.ok) throw await parseStructuredApiError(response);
  return (await response.json()) as MetricsOverviewResponse;
}

export async function fetchMetricsTrend(
  options: ApiClientOptions,
  params?: { days?: number; startDate?: string; endDate?: string },
): Promise<MetricsTrendResponse> {
  const qs = new URLSearchParams();
  if (params?.days) qs.set('days', String(params.days));
  if (params?.startDate) qs.set('start_date', params.startDate);
  if (params?.endDate) qs.set('end_date', params.endDate);
  const query = qs.toString() ? `?${qs.toString()}` : '';
  const response = await fetch(resolveUrl(options.apiBase, `/api/v1/metrics/trend${query}`), {
    method: 'GET',
    headers: authHeaders(options.token),
  });
  if (!response.ok) throw await parseStructuredApiError(response);
  return (await response.json()) as MetricsTrendResponse;
}

export async function fetchMetricsChannels(
  options: ApiClientOptions,
  params?: { date?: string; compareDate?: string },
): Promise<ChannelBreakdownResponse> {
  const qs = new URLSearchParams();
  if (params?.date?.trim()) qs.set('date', params.date.trim());
  if (params?.compareDate?.trim()) qs.set('compare_date', params.compareDate.trim());
  const query = qs.toString() ? `?${qs.toString()}` : '';
  const response = await fetch(resolveUrl(options.apiBase, `/api/v1/metrics/channels${query}`), {
    method: 'GET',
    headers: authHeaders(options.token),
  });
  if (!response.ok) throw await parseStructuredApiError(response);
  return (await response.json()) as ChannelBreakdownResponse;
}

export async function importMetricsCsv(
  options: ApiClientOptions,
  file: File,
  anchorDate?: string,
): Promise<MetricsImportResult> {
  const form = new FormData();
  form.append('file', file);
  if (anchorDate?.trim()) form.append('anchor_date', anchorDate.trim());
  const response = await fetch(resolveUrl(options.apiBase, '/api/v1/metrics/import'), {
    method: 'POST',
    headers: authHeaders(options.token),
    body: form,
  });
  if (!response.ok) throw await parseStructuredApiError(response);
  return (await response.json()) as MetricsImportResult;
}

export async function fetchApprovalDetail(
  options: ApiClientOptions,
  sessionId: string,
  approvalId: string,
): Promise<ApprovalDetailResponse | null> {
  const response = await fetch(
    resolveUrl(
      options.apiBase,
      `/api/v1/approvals/${encodeURIComponent(sessionId)}/${encodeURIComponent(approvalId)}`,
    ),
    {
      method: 'GET',
      headers: authHeaders(options.token),
    },
  );
  if (response.status === 404) return null;
  if (!response.ok) throw await parseStructuredApiError(response);
  return (await response.json()) as ApprovalDetailResponse;
}

export async function listReports(
  options: ApiClientOptions,
  params?: { status?: string; sessionId?: string; limit?: number; offset?: number },
): Promise<OpsReportListResponse> {
  const qs = new URLSearchParams();
  if (params?.status) qs.set('status', params.status);
  if (params?.sessionId) qs.set('session_id', params.sessionId);
  if (params?.limit) qs.set('limit', String(params.limit));
  if (params?.offset !== undefined) qs.set('offset', String(params.offset));
  const query = qs.toString() ? `?${qs.toString()}` : '';
  const response = await fetch(resolveUrl(options.apiBase, `/api/v1/reports${query}`), {
    method: 'GET',
    headers: authHeaders(options.token),
  });
  if (!response.ok) throw await parseStructuredApiError(response);
  return (await response.json()) as OpsReportListResponse;
}

export async function getReport(
  options: ApiClientOptions,
  reportId: string,
): Promise<OpsReportDTO> {
  const response = await fetch(
    resolveUrl(options.apiBase, `/api/v1/reports/${encodeURIComponent(reportId)}`),
    {
      method: 'GET',
      headers: authHeaders(options.token),
    },
  );
  if (!response.ok) throw await parseStructuredApiError(response);
  return (await response.json()) as OpsReportDTO;
}

export async function loginWithPassword(
  apiBase: string,
  username: string,
  password: string,
): Promise<LoginResponse> {
  const response = await fetch(resolveUrl(apiBase, '/api/v1/auth/login'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username: username.trim(), password }),
  });
  if (response.status === 401) {
    throw new ApiHttpError('账号或密码错误，请重试。', 401, 'INVALID_CREDENTIALS');
  }
  if (response.status === 404) {
    throw new ApiHttpError(
      '后端未开启本地开发登录（请在 .env 设置 AUTH_DEV_LOGIN_ENABLED=true 并重启服务）。',
      404,
      'LOGIN_DISABLED',
    );
  }
  if (!response.ok) throw await parseStructuredApiError(response);
  return (await response.json()) as LoginResponse;
}

export async function loginAsGuest(apiBase: string): Promise<LoginResponse> {
  const response = await fetch(resolveUrl(apiBase, '/api/v1/auth/guest'), {
    method: 'POST',
  });
  if (response.status === 403) {
    throw new ApiHttpError('当前环境未开启访客登录。', 403, 'GUEST_LOGIN_DISABLED');
  }
  if (response.status === 404 || response.status === 401) {
    throw new ApiHttpError(
      '后端未开启本地访客登录（请在 .env 设置 AUTH_DEV_LOGIN_ENABLED=true 并重启服务）。',
      response.status,
      'GUEST_LOGIN_UNAVAILABLE',
    );
  }
  if (!response.ok) throw await parseStructuredApiError(response);
  return (await response.json()) as LoginResponse;
}

export async function listDatasets(
  options: ApiClientOptions,
  params?: { dataset_group?: string; q?: string },
): Promise<DatasetListResponse> {
  const qs = new URLSearchParams();
  if (params?.dataset_group) qs.set('dataset_group', params.dataset_group);
  if (params?.q) qs.set('q', params.q);
  const query = qs.toString() ? `?${qs.toString()}` : '';
  const response = await fetch(resolveUrl(options.apiBase, `/api/v1/datasets${query}`), {
    method: 'GET',
    headers: authHeaders(options.token),
  });
  if (!response.ok) throw await parseStructuredApiError(response);
  return (await response.json()) as DatasetListResponse;
}

export async function importDataset(
  options: ApiClientOptions,
  payload: {
    file: File;
    table_alias?: string;
    dataset_group?: string;
    description?: string;
    persistent?: boolean;
  },
): Promise<AttachmentRef> {
  const form = new FormData();
  form.append('file', payload.file);
  if (payload.table_alias?.trim()) form.append('table_alias', payload.table_alias.trim());
  if (payload.dataset_group?.trim()) form.append('dataset_group', payload.dataset_group.trim());
  if (payload.description?.trim()) form.append('description', payload.description.trim());
  form.append('persistent', payload.persistent === false ? 'false' : 'true');
  const response = await fetch(resolveUrl(options.apiBase, '/api/v1/datasets/import'), {
    method: 'POST',
    headers: authHeaders(options.token),
    body: form,
  });
  if (!response.ok) throw await parseStructuredApiError(response);
  return (await response.json()) as AttachmentRef;
}

export async function seedEcommerceDataset(
  options: ApiClientOptions,
): Promise<SeedEcommerceResponse> {
  const response = await fetch(resolveUrl(options.apiBase, '/api/v1/datasets/seed-ecommerce'), {
    method: 'POST',
    headers: authHeaders(options.token),
  });
  if (!response.ok) throw await parseStructuredApiError(response);
  return (await response.json()) as SeedEcommerceResponse;
}

export async function updateDataset(
  options: ApiClientOptions,
  attachmentId: string,
  payload: {
    table_alias?: string;
    dataset_group?: string;
    description?: string;
    persistent?: boolean;
  },
): Promise<AttachmentRef> {
  const response = await fetch(
    resolveUrl(options.apiBase, `/api/v1/datasets/${encodeURIComponent(attachmentId)}`),
    {
      method: 'PATCH',
      headers: {
        ...authHeaders(options.token),
        'Content-Type': 'application/json',
      },
      body: JSON.stringify(payload),
    },
  );
  if (!response.ok) throw await parseStructuredApiError(response);
  return (await response.json()) as AttachmentRef;
}

export async function deleteDataset(
  options: ApiClientOptions,
  attachmentId: string,
): Promise<{ attachment_id: string; deleted: boolean }> {
  const response = await fetch(
    resolveUrl(options.apiBase, `/api/v1/datasets/${encodeURIComponent(attachmentId)}`),
    {
      method: 'DELETE',
      headers: authHeaders(options.token),
    },
  );
  if (!response.ok) throw await parseStructuredApiError(response);
  return (await response.json()) as { attachment_id: string; deleted: boolean };
}

export async function queryDatasetBrowser(
  options: ApiClientOptions,
  attachmentId: string,
  payload: {
    sheet?: string;
    page: number;
    page_size: number;
    sort_by?: string;
    sort_dir?: 'asc' | 'desc';
    search?: string;
    filters: DatasetFilterCondition[];
  },
): Promise<DatasetQueryResponse> {
  const response = await fetch(
    resolveUrl(options.apiBase, `/api/v1/datasets/${encodeURIComponent(attachmentId)}/query`),
    {
      method: 'POST',
      headers: {
        ...authHeaders(options.token),
        'Content-Type': 'application/json',
      },
      body: JSON.stringify(payload),
    },
  );
  if (!response.ok) throw await parseStructuredApiError(response);
  return (await response.json()) as DatasetQueryResponse;
}

export async function fetchDatasetFacets(
  options: ApiClientOptions,
  attachmentId: string,
  payload?: {
    sheet?: string;
    columns?: string[];
    max_values?: number;
  },
): Promise<DatasetFacetsResponse> {
  const response = await fetch(
    resolveUrl(options.apiBase, `/api/v1/datasets/${encodeURIComponent(attachmentId)}/facets`),
    {
      method: 'POST',
      headers: {
        ...authHeaders(options.token),
        'Content-Type': 'application/json',
      },
      body: JSON.stringify(payload ?? {}),
    },
  );
  if (!response.ok) throw await parseStructuredApiError(response);
  return (await response.json()) as DatasetFacetsResponse;
}

export async function runJoinPreview(
  options: ApiClientOptions,
  payload: {
    tables: Array<{ alias: string; attachment_id: string; sheet?: string }>;
    sql: string;
    max_rows?: number;
  },
): Promise<JoinPreviewResponse> {
  const response = await fetch(resolveUrl(options.apiBase, '/api/v1/datasets/join-preview'), {
    method: 'POST',
    headers: {
      ...authHeaders(options.token),
      'Content-Type': 'application/json',
    },
    body: JSON.stringify(payload),
  });
  if (!response.ok) throw await parseStructuredApiError(response);
  return (await response.json()) as JoinPreviewResponse;
}

export async function fetchBusinessStatus(
  options: ApiClientOptions,
): Promise<BusinessStatusResponse> {
  const response = await fetch(resolveUrl(options.apiBase, '/api/v1/business/status'), {
    method: 'GET',
    headers: authHeaders(options.token),
  });
  if (!response.ok) throw await parseStructuredApiError(response);
  return (await response.json()) as BusinessStatusResponse;
}

export async function seedBusinessTables(
  options: ApiClientOptions,
  force = false,
): Promise<BusinessSeedResponse> {
  const response = await fetch(resolveUrl(options.apiBase, '/api/v1/business/seed'), {
    method: 'POST',
    headers: {
      ...authHeaders(options.token),
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({ force }),
  });
  if (!response.ok) throw await parseStructuredApiError(response);
  return (await response.json()) as BusinessSeedResponse;
}

export async function queryBusinessResource(
  options: ApiClientOptions,
  resource: BusinessResourceName,
  payload: {
    page: number;
    page_size: number;
    sort_by?: string;
    sort_dir?: 'asc' | 'desc';
    search?: string;
    filters: DatasetFilterCondition[];
  },
): Promise<BusinessQueryResponse> {
  const response = await fetch(
    resolveUrl(options.apiBase, `/api/v1/business/${encodeURIComponent(resource)}/query`),
    {
      method: 'POST',
      headers: {
        ...authHeaders(options.token),
        'Content-Type': 'application/json',
      },
      body: JSON.stringify(payload),
    },
  );
  if (!response.ok) throw await parseStructuredApiError(response);
  return (await response.json()) as BusinessQueryResponse;
}

export async function fetchBusinessFacets(
  options: ApiClientOptions,
  resource: BusinessResourceName,
  payload?: {
    columns?: string[];
    max_values?: number;
  },
): Promise<BusinessFacetsResponse> {
  const response = await fetch(
    resolveUrl(options.apiBase, `/api/v1/business/${encodeURIComponent(resource)}/facets`),
    {
      method: 'POST',
      headers: {
        ...authHeaders(options.token),
        'Content-Type': 'application/json',
      },
      body: JSON.stringify(payload ?? {}),
    },
  );
  if (!response.ok) throw await parseStructuredApiError(response);
  return (await response.json()) as BusinessFacetsResponse;
}

export async function fetchBusinessRecordDetail(
  options: ApiClientOptions,
  resource: BusinessResourceName,
  recordId: string,
): Promise<BusinessRecordDetailResponse> {
  const response = await fetch(
    resolveUrl(
      options.apiBase,
      `/api/v1/business/${encodeURIComponent(resource)}/${encodeURIComponent(recordId)}`,
    ),
    {
      method: 'GET',
      headers: authHeaders(options.token),
    },
  );
  if (!response.ok) throw await parseStructuredApiError(response);
  return (await response.json()) as BusinessRecordDetailResponse;
}

export async function importBusinessResource(
  options: ApiClientOptions,
  resource: BusinessResourceName,
  file: File,
): Promise<BusinessImportResponse> {
  const form = new FormData();
  form.append('file', file);
  const response = await fetch(
    resolveUrl(options.apiBase, `/api/v1/business/${encodeURIComponent(resource)}/import`),
    {
      method: 'POST',
      headers: authHeaders(options.token),
      body: form,
    },
  );
  if (!response.ok) throw await parseStructuredApiError(response);
  return (await response.json()) as BusinessImportResponse;
}
