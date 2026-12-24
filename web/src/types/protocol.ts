export type DayLabel = string;

export interface DailyMetric {
  day: DayLabel;
  metric_date?: string | null;
  visitors: number;
  paying_buyers: number;
  paid_orders?: number | null;
  gmv_yuan: number;
  cancelled_yuan?: number | null;
  test_order_yuan?: number | null;
  refund_yuan?: number | null;
  net_gmv_yuan?: number | null;
  conversion_pct: number;
  source: string;
  previous_day?: string | null;
  visitors_change_pct?: number | null;
  buyers_change_pct?: number | null;
  gmv_change_pct?: number | null;
  net_gmv_change_pct?: number | null;
  conversion_change_pp?: number | null;
}

export interface TokenUsage {
  prompt_tokens?: number;
  completion_tokens?: number;
  total_tokens?: number;
  llm_calls?: number;
}

export interface ConversionView {
  status: 'ok' | 'insufficient' | 'not_requested';
  current_day: string | null;
  baseline_day: string | null;
  overall_change: number | null;
  mix_effect: number | null;
  rate_effect: number | null;
  interaction: number | null;
  overall_change_label: string | null;
  mix_effect_label: string | null;
  rate_effect_label: string | null;
  interaction_label: string | null;
  source: string | null;
  message: string;
}

export interface OperationsView {
  source: string;
  metrics: DailyMetric[];
  conversion: ConversionView;
}

export const emptyOperationsView: OperationsView = {
  source: '',
  metrics: [],
  conversion: {
    status: 'not_requested',
    current_day: null,
    baseline_day: null,
    overall_change: null,
    mix_effect: null,
    rate_effect: null,
    interaction: null,
    overall_change_label: null,
    mix_effect_label: null,
    rate_effect_label: null,
    interaction_label: null,
    source: null,
    message: '',
  },
};

export interface AttachmentRef {
  attachment_id: string;
  filename: string;
  content_type: string;
  kind: 'image' | 'table' | 'document' | 'text' | 'binary';
  size_bytes: number;
  sha256?: string;
  storage_uri: string;
  session_id?: string | null;
  owner_user_id?: string;
  owner_tenant_id?: string;
  allowed_roles?: string[];
  metadata?: Record<string, unknown>;
  created_at?: string;
}

export interface ApprovalRecord {
  approval_id: string;
  session_id: string;
  checkpoint_id?: string | null;
  tool_call_id: string;
  tool_name: string;
  arguments: Record<string, unknown>;
  requested_by?: string;
  required_roles?: string[];
  status: 'pending' | 'approved' | 'rejected' | 'expired';
  reviewer_id?: string | null;
  review_comment?: string | null;
  created_at?: string;
  resolved_at?: string | null;
}

export interface ApprovalDetailResponse extends ApprovalRecord {
  report_id?: string | null;
  report_status?: 'pending_approval' | 'publishing' | 'published' | 'rejected' | 'failed' | string | null;
  report_error_code?: string | null;
  report_error_message?: string | null;
  report_published_at?: string | null;
}

export interface OpsReportDTO {
  id: string;
  tenant_id: string;
  session_id: string;
  approval_id: string | null;
  idempotency_key: string;
  title: string;
  period_label: string;
  target_channel: string;
  content_markdown: string;
  citations: Record<string, unknown>[];
  metrics_snapshot: Record<string, unknown>;
  status: 'pending_approval' | 'publishing' | 'published' | 'rejected' | 'failed' | string;
  error_code: string | null;
  error_message: string | null;
  created_by: string;
  approved_by: string | null;
  review_comment: string | null;
  created_at: string;
  updated_at: string;
  published_at: string | null;
}

export interface OpsReportListResponse {
  total: number;
  limit: number;
  offset: number;
  items: OpsReportDTO[];
}

export interface SessionSnapshotResponse {
  session_id: string;
  checkpoint_id: string;
  parent_checkpoint_id: string | null;
  graph_name: string;
  user_id: string;
  status: string;
  created_at: string;
  state_summary: Record<string, unknown>;
  pending_approval: ApprovalRecord | null;
}

export interface ToolMetricsReceipt {
  day: DayLabel;
  visitors: number;
  paying_buyers: number;
  gmv_yuan: number;
  conversion_pct: number;
  previous_day?: string;
  gmv_change_pct?: number;
  conversion_change_pp?: number;
  source?: string;
}

export interface SSEAgentEnvelope {
  type?: string;
  scope?: string;
  run_id?: string;
  data?: Record<string, unknown>;
  trace_id?: string;
  session_id?: string;
  node?: string | null;
  timestamp?: number;
}

export type DocumentStatus =
  | 'uploaded'
  | 'parsing'
  | 'indexed'
  | 'published'
  | 'disabled'
  | 'failed';

export interface KnowledgeBase {
  kb_id: string;
  tenant_id: string;
  name: string;
  description: string;
  allowed_roles: string[];
  embedding_model: string;
  embedding_dims: number | null;
  doc_count: number;
  published_doc_count: number;
  chunk_count: number;
  created_by: string;
  created_at: string;
  updated_at: string;
}

export interface KnowledgeDocument {
  doc_id: string;
  kb_id: string;
  tenant_id: string;
  title: string;
  filename: string;
  file_ext: string;
  content_type: string;
  size_bytes: number;
  sha256: string;
  allowed_roles: string[];
  status: DocumentStatus;
  chunk_count: number;
  embedding_model: string | null;
  embedding_dims: number | null;
  index_version: number;
  error_code: string | null;
  error_message: string | null;
  uploaded_by: string;
  published_by: string | null;
  published_at: string | null;
  disabled_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface KnowledgeChunk {
  chunk_id: string;
  doc_id: string;
  kb_id: string;
  chunk_index: number;
  title: string;
  source: string;
  content: string;
  char_count: number;
  status: string;
  allowed_roles: string[];
  metadata: Record<string, unknown>;
  created_at: string;
}

export interface KnowledgeChunksResponse {
  doc_id: string;
  doc_title: string;
  status: string;
  total: number;
  limit: number;
  offset: number;
  chunks: KnowledgeChunk[];
}

export interface KnowledgeSearchHit {
  citation_id: string;
  doc_id: string;
  kb_id: string;
  kb_name: string;
  chunk_id: string;
  chunk_index: number;
  doc_title: string;
  doc_status: string;
  source: string;
  vector_score: number | null;
  bm25_score: number | null;
  fused_score: number;
  rerank_score: number | null;
  vector_rank: number | null;
  bm25_rank: number | null;
  content: string;
  metadata: Record<string, unknown>;
}

export interface KnowledgeSearchRequest {
  kb_id?: string | null;
  query: string;
  top_k?: number;
  include_indexed?: boolean;
  use_rerank?: boolean | null;
}

export interface KnowledgeSearchResponse {
  query: string;
  kb_id: string | null;
  include_indexed: boolean;
  embedding_model: string;
  embedding_dims: number;
  reranker_model?: string;
  backend: string;
  top_k_applied: number;
  bm25_candidates: number;
  vector_candidates: number;
  elapsed_ms: number;
  hits: KnowledgeSearchHit[];
}

export interface KnowledgeEvalCaseInput {
  query: string;
  expected_doc_id?: string | null;
  expected_doc_title?: string | null;
  expected_chunk_id?: string | null;
  expected_keywords?: string[];
}

export interface KnowledgeEvalRequest {
  kb_id?: string | null;
  top_k?: number;
  include_indexed?: boolean;
  use_rerank?: boolean | null;
  cases: KnowledgeEvalCaseInput[];
}

export interface KnowledgeEvalModeSummary {
  mode: 'hybrid' | 'vector' | 'bm25' | string;
  label: string;
  hit_rate_at_k: number;
  mrr_at_k: number;
  hit_count: number;
  total_cases: number;
}

export interface KnowledgeEvalCaseResult {
  query: string;
  expected_summary: string;
  hit: boolean;
  first_hit_rank: number | null;
  reciprocal_rank: number;
  vector_rank: number | null;
  bm25_rank: number | null;
  matched_chunk_id: string | null;
  matched_doc_title: string | null;
  top_hit_title: string | null;
  top_hit_chunk_id: string | null;
  top_hit_snippet: string;
  elapsed_ms: number;
}

export interface KnowledgeEvalResponse {
  kb_id: string | null;
  top_k: number;
  include_indexed: boolean;
  use_rerank: boolean;
  embedding_model: string;
  embedding_dims: number;
  reranker_model?: string;
  backend: string;
  total_cases: number;
  hit_count: number;
  hit_rate_at_k: number;
  mrr_at_k: number;
  avg_latency_ms: number;
  elapsed_ms: number;
  mode_comparison: KnowledgeEvalModeSummary[];
  cases: KnowledgeEvalCaseResult[];
}

export interface KnowledgeEvalPresetResponse {
  kb_id: string | null;
  available_doc_titles?: string[];
  cases: KnowledgeEvalCaseInput[];
}

export interface CitationItemDTO {
  id: string;
  citation_id?: string;
  doc_id?: string;
  chunk_id?: string;
  title: string;
  source?: string;
  excerpt?: string;
  content?: string;
  score?: number | null;
}

export interface CitationsView {
  items: CitationItemDTO[];
  invalid_citations?: string[];
}

export interface DataSourceStatus {
  dialect: string;
  connected: boolean;
  label: string;
  latest_metric_date: string | null;
  total_days: number;
  app_env: string;
  llm_mock_mode: boolean;
  rag_enabled: boolean;
  embedding_model: string | null;
  embedding_dims: number | null;
}

export interface MetricsOverviewResponse {
  found: boolean;
  source: string;
  day: string;
  metric_date: string | null;
  previous_date: string | null;
  visitors: number | null;
  paying_buyers: number | null;
  paid_orders: number | null;
  gmv_yuan: number | null;
  cancelled_yuan: number | null;
  test_order_yuan: number | null;
  refund_yuan: number | null;
  net_gmv_yuan: number | null;
  conversion_pct: number | null;
  visitors_change_pct: number | null;
  buyers_change_pct: number | null;
  gmv_change_pct: number | null;
  net_gmv_change_pct: number | null;
  conversion_change_pp: number | null;
  yoy_gmv_change_pct: number | null;
  yoy_net_gmv_change_pct: number | null;
  message: string;
}

export interface MetricsTrendPoint {
  metric_date: string;
  visitors: number;
  paying_buyers: number;
  paid_orders: number;
  gmv_yuan: number;
  cancelled_yuan: number;
  test_order_yuan: number;
  refund_yuan: number;
  net_gmv_yuan: number;
  conversion_pct: number;
}

export interface MetricsTrendSummary {
  total_visitors: number;
  total_paying_buyers: number;
  total_paid_orders: number;
  total_gmv_yuan: number;
  total_refund_yuan: number;
  total_net_gmv_yuan: number;
  weighted_conversion_pct: number | null;
  prev_period_net_gmv_change_pct: number | null;
  prev_period_conversion_change_pp: number | null;
}

export interface MetricsTrendResponse {
  source: string;
  range_start: string;
  range_end: string;
  days: number;
  points: MetricsTrendPoint[];
  summary: MetricsTrendSummary;
}

export interface ChannelMetricRow {
  channel: string;
  visitors: number;
  paying_buyers: number;
  paid_orders: number;
  gmv_yuan: number;
  cancelled_yuan: number;
  test_order_yuan: number;
  refund_yuan: number;
  net_gmv_yuan: number;
  visitor_share_pct: number;
  conversion_pct: number;
}

export interface ChannelBreakdownResponse {
  found: boolean;
  source: string;
  day: string;
  metric_date: string | null;
  compare_date: string | null;
  attribution_note: string;
  visitors: number | null;
  paying_buyers: number | null;
  gmv_yuan: number | null;
  net_gmv_yuan: number | null;
  channels: ChannelMetricRow[];
  conversion_analysis: ConversionView | null;
  message: string;
}

export interface MetricsImportResult {
  imported_days: number;
  imported_channel_rows: number;
  range_start: string | null;
  range_end: string | null;
  source: string;
  tenant_id: string;
}

export interface KnowledgeStatsResponse {
  scope: 'all' | 'published_only' | string;
  kb_count: number;
  total: number;
  published: number;
  indexed: number;
  uploading_or_parsing: number;
  disabled: number;
  failed: number;
  by_status: Record<string, number>;
}

export interface TablePreviewItem {
  attachment_id: string;
  filename: string;
  sheet_name?: string | null;
  engine: string;
  sql_executed: string;
  total_table_rows: number;
  columns: string[];
  row_count: number;
  truncated: boolean;
  duration_ms: number;
  rows: Record<string, unknown>[];
}

export interface TablePreviewView {
  tables: TablePreviewItem[];
}

export interface LoginResponse {
  access_token: string;
  token_type: 'bearer';
  expires_in: number;
  expires_at: number;
  user_id: string;
  tenant_id: string;
  tenant_roles: string[];
}

export type DatasetFilterOp =
  | 'eq'
  | 'neq'
  | 'gt'
  | 'gte'
  | 'lt'
  | 'lte'
  | 'contains'
  | 'in'
  | 'is_null'
  | 'not_null';

export interface DatasetFilterCondition {
  column: string;
  op: DatasetFilterOp;
  value?: string | number | boolean | null;
}

export interface DatasetColumnMeta {
  name: string;
  type: string;
}

export interface DatasetListResponse {
  count: number;
  groups: string[];
  datasets: AttachmentRef[];
}

export interface DatasetQueryResponse {
  attachment_id: string;
  filename: string;
  table_alias?: string | null;
  sheet_name?: string | null;
  sheet_names: string[];
  table_columns: DatasetColumnMeta[];
  columns: string[];
  rows: Record<string, unknown>[];
  total_filtered_rows: number;
  total_table_rows: number;
  page: number;
  page_size: number;
  duration_ms: number;
  sql_executed: string;
}

export interface DatasetFacetOption {
  value: string;
  count: number;
}

export interface DatasetFacetsResponse {
  attachment_id: string;
  sheet_name?: string | null;
  sheet_names: string[];
  table_columns: DatasetColumnMeta[];
  total_table_rows: number;
  facets: Record<string, DatasetFacetOption[]>;
}

export type BusinessResourceName = 'users' | 'products' | 'orders' | 'order_items' | 'refunds';

export interface BusinessStatusResponse {
  dialect: string;
  label: string;
  counts: Record<BusinessResourceName, number>;
  total_records: number;
  initialized: boolean;
}

export interface BusinessSeedResponse {
  dialect: string;
  created_tables: string[];
  skipped_tables: string[];
  counts: Record<BusinessResourceName, number>;
  total_records: number;
}

export interface BusinessQueryResponse {
  resource: BusinessResourceName;
  dialect: string;
  table_columns: DatasetColumnMeta[];
  columns: string[];
  rows: Record<string, unknown>[];
  total_filtered_rows: number;
  total_table_rows: number;
  page: number;
  page_size: number;
  duration_ms: number;
}

export interface BusinessFacetsResponse {
  resource: BusinessResourceName;
  dialect: string;
  table_columns: DatasetColumnMeta[];
  total_table_rows: number;
  facets: Record<string, DatasetFacetOption[]>;
}

export interface BusinessRecordDetailResponse {
  resource: BusinessResourceName;
  record: Record<string, unknown>;
  related: {
    customer: Record<string, unknown> | null;
    order: Record<string, unknown> | null;
    product: Record<string, unknown> | null;
    items: Array<Record<string, unknown>>;
    product_map: Record<string, Record<string, unknown>>;
    refunds: Array<Record<string, unknown>>;
    recent_orders: Array<Record<string, unknown>>;
  };
}

export interface BusinessImportResponse {
  resource: BusinessResourceName;
  imported_rows: number;
  total_table_rows: number;
  dialect: string;
}

export interface SeedEcommerceResponse {
  dataset_group: string;
  total_tables: number;
  created_count: number;
  skipped_aliases: string[];
  datasets: AttachmentRef[];
}

export interface JoinPreviewResponse {
  engine: string;
  table_name: string;
  table_aliases?: string[];
  table_row_counts?: Record<string, number>;
  table_schemas?: Record<string, DatasetColumnMeta[]>;
  columns: string[];
  row_count: number;
  total_table_rows: number;
  truncated: boolean;
  duration_ms: number;
  rows: Record<string, unknown>[];
  sql_executed: string;
}
