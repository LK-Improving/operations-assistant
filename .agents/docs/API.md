# HTTP 与 SSE 接口契约 (`.agents/docs/API.md`)

> 本文档为 `lk-agent-runtime` HTTP/SSE 接口字段、请求头、事件流与错误码的唯一文档来源，与 `server/` 实现及运行时 `/openapi.json` 保持同步。

## 1. 通用约定

- **基础路由前缀**：`/api/v1`（系统探针 `/health` 位于根路径）。
- **HTTP 认证**（`server/auth.py`、`server/middleware.py`、`server/dependencies.py`）
  - 仅 `GET /health` 匿名开放。业务、SSE、附件、Swagger 和 OpenAPI 均要求单个 `Authorization: Bearer <token>`。客户端应通过 HTTPS 发送凭证，原生 EventSource 无法携带此头时用 fetch 流式读取。禁止将凭证放入 URL。
  - 外部身份服务验证登录、租户成员关系和该租户的角色后，使用专用 RSA 私钥签发短期访问令牌。此服务仅用本地公钥验签，不保管私钥，不提供注册、登录或签发端点。
  - 仅接受 RS256。必填 `iss` 和单一字符串 `aud` 必须精确匹配配置。必填 `exp` 和可选 `nbf`、`iat` 使用整数 Unix 秒，按请求开始时间校验。
  - 必填 `sub`、`tenant_id` 为 1 至 128 字符的可打印标识，无首尾空白。每枚令牌仅绑定一个租户。必填 `tenant_roles` 为非空字符串数组，仅接受 `guest`、`user`、`admin`，映射到 RuntimeContext.roles。签发方须从可信成员记录生成，不能从客户端资料复制。切换租户需重新签发。
  - `platform_roles` 和通用 `roles` 一律忽略。平台管理员没有隐含的租户角色。旧 `X-User-Id`、`X-User-Roles`、`X-Tenant-Id` 不生效。`X-Session-Id` 仅用于定位。身份认证不保证会话、审批或附件归属隔离。
  - 本地 Mock 也要求 Bearer 凭证，仅允许回环客户端，身份固定为 `mock/local_guest`，角色为 `guest`。配置见 README。所有模式均在读取请求体、会话加锁和开流之前认证。
  - **本地开发登录例外（默认关闭）**：仅当 `APP_ENV` 为 `dev`/`test`、`AUTH_MODE=jwt` 且显式设置 `AUTH_DEV_LOGIN_ENABLED=true` 时，挂载回环地址限定的以下端点，均使用 `AUTH_JWT_PRIVATE_KEY_PATH` 签发短期 RS256 JWT（生产环境默认不挂载且禁止启用，启动 fail-closed 报错）：
    - `POST /api/v1/auth/login`：请求体 `{username, password}`，返回 `{access_token, token_type, expires_in, expires_at, user_id, tenant_id, tenant_roles}`；支持主账号（`AUTH_DEV_LOGIN_USERNAME`/`PASSWORD`/`ROLES`）与额外测试账号（`AUTH_DEV_LOGIN_EXTRA_ACCOUNTS`）；凭证错误返回 `401 INVALID_CREDENTIALS`。
    - `POST /api/v1/auth/guest`：无请求体，在 `AUTH_DEV_GUEST_LOGIN_ENABLED=true`（默认开启）时免密签发固定 `user_id="guest"`、`tenant_roles=["guest"]` 的只读访客短期 JWT；关闭时返回 `403 GUEST_LOGIN_DISABLED`。
- **同会话并发锁中间件**（`server/middleware.py`）：
  - 保护路径前缀：`/api/v1/chat`、`/api/v1/resume`（写方法 `POST`/`PUT`/`PATCH`/`DELETE`）。
  - 注意：`POST /api/v1/sessions/{session_id}/cancel` **不受**写锁拦截，确保客户端在 SSE 流推送期间点击暂停能立即触达后端取消管理器，并在流收尾后由中间件 `finally` 立即释放会话锁。
  - 会话锁优先使用 JSON 正文的非空 `session_id`，与实际写入目标一致。正文未指定时依次检查 `X-Session-Id` 和查询参数。查询参数仅用于锁定位。
  - 响应头：`X-Session-Lock: acquired`（成功持锁）或 `X-Session-Lock: conflict`（并发冲突）。

---

## 2. 系统健康检查

### `GET /health`
- **200 响应** 仅返回 `{"status":"ok"}`，不再公开会话、扩展或环境信息。

---

## 3. 对话、主动暂停与会话管理（`server/chat.py`）

### `POST /api/v1/chat`（SSE 流式，支持暂停后无缝续跑）
- **请求体（`ChatRequest`）**：
  - `message: str | None`（当 `resume_paused=false` 时必填且非空；当 `resume_paused=true` 直接续跑时可省略或为空字符串；也可在 `resume_paused=true` 时传入补充要求追加进 `AgentState` 微调续跑）
  - `session_id: str | None`（可选，同会话自动加载最新 Checkpoint；`resume_paused=true` 时需指向处于 `paused` 状态的会话）
  - `resume_paused: bool = false`（是否从 `paused` 暂停断点无损续跑：直接继续或带补充要求继续，均不重复调用已完成工具）
  - `attachments: list[dict] | None`（可选，仅接受 `AttachmentRef` 引用，必须包含 `attachment_id` 与 `attachment://` 前缀 `storage_uri`，严禁内联 Base64）
  - `max_steps: int | None`（可选，`1..50`）
- **成功响应**：`200 OK`，`Content-Type: text/event-stream`，响应头含 `Cache-Control: no-cache, no-transform`、`X-Accel-Buffering: no`、`X-Session-Id`、`X-Trace-Id`、`X-Session-Lock: acquired`。
- **SSE 帧格式**（`core/events.py` `AgentEvent.to_sse()`）：
  ```text
  event: <EventType>
  data: {"type":"...","data":{...},"trace_id":"...","session_id":"...","node":null,"timestamp":0.0}
  ```
- **SSE `EventType` 枚举**：`run_start`、`node_start`、`node_end`、`thinking`、`text_delta`、`text_done`、`tool_call`、`tool_result`、`permission_denied`、`approval_required`、`approval_resolved`、`run_paused`、`max_steps_fallback`、`error`、`run_end`。
- **暂停收尾事件约定**：收到 `/cancel` 信号后，内核安全保存已完成工具结果与半截文本并落盘 `status="paused"` 的 Checkpoint，随后按序发送 `run_paused`（含 `checkpoint_id`、`reason`、`resume_node`、`partial_text`、`remaining_tool_calls_count`、`step`）与 `run_end`（`status="paused"`），最后立即释放 `SessionLockManager` 锁。
- 如果工具已启动但取消或断连导致结果未知，`run_paused.reason` 为 `tool_outcome_unknown`。直接续跑会保持暂停，不会重发该调用。请先核实外部操作结果，再通过 `message` 补充指令。
- 同一暂停快照只有一次续跑可以占用。过期快照返回 `error` 和 `run_end(status="error")`。结果未知时直接续跑复用原断点，不覆盖后续进度。
- 审批后同批工具尚未全部完成，若步级写入失败但暂停快照保存成功，`reason` 为 `checkpoint_failed`，直接续跑只继续未执行的工具。

### `POST /api/v1/chat/sync`（同步 JSON）
- **请求体**：同 `ChatRequest`（同样支持 `resume_paused` 续跑）。
- **200 响应（`ChatSyncResponse`）**：`session_id`、`trace_id`、`status`、`answer`、`total_steps`、`checkpoint_id`、`pending_approval`、`operations`（保留为**会话级**聚合投影，向后兼容），以及新增可选字段：
  - `turn_operations: OperationsView | null`（**单轮作用域**投影，仅含本轮用户消息之后的回执；未调工具时 `metrics=[]`、`conversion.status="not_requested"`）
  - `usage: dict[str, int] | null`（本轮全部 LLM 调用累加的 `prompt_tokens`、`completion_tokens`、`total_tokens`、`llm_calls`；仅在模型真实上报且 `total_tokens > 0` 时返回，Mock 或未上报时为 `null`）
- **流结束附加帧（`POST /api/v1/chat`）**：在最后一帧 `run_end` 之前依次追加：
  1. `event: operations`：信封 `{"type":"operations","scope":"turn","run_id":"<trace_id>","trace_id":"<trace_id>","session_id":"<session_id>","data": OperationsView}`（**严格单轮作用域**，未调工具返回空 `metrics=[]`）。
  2. `event: citations`：信封 `{"type":"citations","scope":"turn","run_id":"<trace_id>","trace_id":"<trace_id>","session_id":"<session_id>","data":{"items":[...],"invalid_citations":[...]}}`（**严格单轮作用域**，仅保留本轮 `search_knowledge_base` 真实返回并经核验的 `[S1]`/`[S<10hex>]` 来源；未检索时下发 `items: []`，防止跨轮引用胶囊串台）。
  3. `event: table_preview`：信封 `{"type":"table_preview","scope":"turn","run_id":"<trace_id>","trace_id":"<trace_id>","session_id":"<session_id>","data":{"tables":[...]}}`（**严格单轮作用域**，仅保留本轮 `query_table` 成功回执；未查表时下发 `tables: []`，防止跨轮表格预览串台）。
  - `run_end` 仍是最后一帧；若本轮存在模型真实上报的 Token，将在 `run_end.data.usage` 中返回多步累计总量（`prompt_tokens`、`completion_tokens`、`total_tokens`、`llm_calls`）。
- **同步接口附加字段（`POST /api/v1/chat/sync`）**：同步返回 `turn_citations: CitationsView | null`、`turn_tables: TablePreviewView | null`。
- **真流式与受控替换**：`operations_agent` 实时透传 `text_delta`；末尾触发证据守卫或引用角标核验改写时，下发带 `replaced: true` 的 `text_done`（保留末步模型上报的 `usage`），客户端以 `text_done.content` 覆盖已流式显示的草稿。
- **核心业务关系库管理（PostgreSQL 16，`/api/v1/business`）**：
  - `GET /api/v1/business/status`：返回当前租户 5 张核心业务表（`users` / `products` / `orders` / `order_items` / `refunds`）记录数与存储方言。
  - `POST /api/v1/business/seed`：幂等初始化当前租户 5 张核心电商业务表到 PostgreSQL（要求 `user`/`admin`）。
  - `POST /api/v1/business/{resource}/query`：服务端多条件 `AND` 筛选、关键词搜索、排序与分页（`resource` 支持 `users` / `products` / `orders` / `order_items` / `refunds`，强租户隔离）。
  - `POST /api/v1/business/{resource}/facets`：分类字段去重值及计数统计（供前端下拉与状态标签计数）。
  - `GET /api/v1/business/{resource}/{record_id}`：查询单条记录及跨表关联上下文（如订单关联客户、商品明细与退款单）。
  - `POST /api/v1/business/{resource}/import`：导入 `.csv/.tsv/.xlsx` 按主键增量 upsert 写入核心业务表（要求 `user`/`admin`）。
- **用户临时上传数据表（DuckDB，`extensions/files` 启用时挂载 `/api/v1/datasets`）**：
  - `GET /api/v1/datasets`：列出当前租户可见的表格数据集（支持 `dataset_group`、`q` 筛选）。
  - `POST /api/v1/datasets/import`：导入 `.csv/.tsv/.parquet/.xlsx`（支持 `table_alias`、`dataset_group`、`description`、`persistent=true` 免 TTL 清理；要求 `user`/`admin`）。
  - `POST /api/v1/datasets/seed-ecommerce`：幂等一键导入 5 表电商关联测试集（`users` / `products` / `orders` / `order_items` / `refunds`；要求 `user`/`admin`）。
  - `PATCH /api/v1/datasets/{attachment_id}` / `DELETE /api/v1/datasets/{attachment_id}`：更新别名/分组/说明或删除表及 Parquet 缓存。
  - `POST /api/v1/datasets/{attachment_id}/query`：服务端多条件 `AND` 筛选（`eq`/`neq`/`gt`/`gte`/`lt`/`lte`/`contains`/`in`/`is_null`/`not_null`）、全表关键词搜索、列排序与分页浏览。
  - `POST /api/v1/datasets/{attachment_id}/facets`：获取指定或自动识别低基数分类列的去重枚举值与计数（供业务管理页中文下拉筛选与状态标签计数，强租户隔离）。
  - `POST /api/v1/datasets/join-preview`：受控多表只读 JOIN SQL 试查（强租户隔离、`sqlglot` AST 白名单仅放行本次挂载 `alias` + CTE、资源限额前移）。

### `GET /api/v1/sessions/{session_id}/operations`
- **用途**：读取**会话级**聚合 `OperationsView`（供概览页与历史核对）。前端用它渲染指标卡和转化率贡献，不解析回答里的 Markdown。
- **200 响应**：`source`、`metrics[]`（`day`、`visitors`、`paying_buyers`、`gmv_yuan`、`conversion_pct`、`source`，以及可选环比字段 `previous_day`、`gmv_change_pct`、`conversion_change_pp`）、`conversion`（`status` 为 `ok`、`insufficient` 或 `not_requested`；成功时含对比日期、三项效应的比例值和既有展示标签）。
- **404**：会话没有 Checkpoint。

### `POST /api/v1/sessions/{session_id}/cancel`（显式暂停在途生成）
- **用途**：供客户端点击“暂停”按钮时立即触发后端取消信号，避免弱网或代理下的断流感知延迟。
- **请求体（可选 `CancelSessionRequest`）**：`{"reason": "..."}`（支持空 Body）。
- **200 响应（`CancelSessionResponse`）**：
  - 在途任务存在时：`{"session_id": "...", "cancelled": true, "status": "cancelling", "checkpoint_id": null, "message": "..."}`。
  - 无在途任务但会话存在时（幂等）：`{"session_id": "...", "cancelled": false, "status": "<latest_status>", "checkpoint_id": "...", "message": "..."}`。
- **404 响应**：会话不存在且无在途任务时返回 `SESSION_NOT_FOUND`。

### `GET /api/v1/sessions/{session_id}`
- **200 响应**：`session_id`、`checkpoint_id`、`parent_checkpoint_id`、`graph_name`、`user_id`、`status`、`created_at`、`state_summary`（含 `is_paused`、`paused_node`、`paused_partial_text`、`paused_remaining_tool_calls`）、`pending_approval`。

### `DELETE /api/v1/sessions/{session_id}`
- **200 响应**：`{"session_id": "...", "deleted_checkpoints": <int>}`。

---

## 4. 人工审批恢复与复盘报告（`server/resume.py`、`server/api/reports.py`）

> **M4 租户隔离、会话归属人隔离与双层 RBAC**：`server/chat.py`（对话读写/续跑/快照/运营投影/取消/删除及在途取消信号）同时强制核验 `tenant_id == ctx.tenant_id` 与会话不可变归属人 `session_owner_user_id == ctx.user_id`，跨租户或同租户非归属人（含 `guest`/其他成员）统一返回 `404`；`server/resume.py`（审批查询与恢复）允许同租户归属人或同租户 `admin` 访问，其余统一返回 `404`。`publish_operations_report` 允许 `user`/`admin` 发起（`guest`/`mock` 禁用），**严格限定仅 `admin` 可批准/拒绝/执行发布**（默认 `REPORTS_REQUIRE_FOUR_EYES=false`，设 `true` 可启用发起人与审批人分离）。

### `GET /api/v1/approvals/{session_id}`
- **200 响应**：`ApprovalRecord`（`approval_id`、`session_id`、`checkpoint_id`、`tool_call_id`、`tool_name`、`arguments`、`requested_by`、`required_roles`、`status`、`reviewer_id`、`review_comment`、`created_at`、`resolved_at`）。
- **404**：无待审批任务或跨租户访问（`NO_PENDING_APPROVAL`）。

### `GET /api/v1/approvals/{session_id}/{approval_id}`
- **用途**：供前端刷新/切换会话/服务重启后回查指定审批单终态及关联报告状态，将 `approved`/`rejected`/`publishing`/`failed`/`expired` 锁定为只读态。
- **200 响应**：`ApprovalRecord` 附加可选字段 `report_id`、`report_status`、`report_error_code`、`report_error_message`、`report_published_at`。跨租户或不存在统一返回 `404 APPROVAL_NOT_FOUND`。

### `POST /api/v1/resume`
- **请求体（`ResumeRequest`）**：
  - `session_id: str`（必填）
  - `approved: bool`（必填，`true` 批准执行 / `false` 拒绝执行）
  - `approval_id: str | None`（可选，传入时必须与当前挂起审批单一致）
  - `comment: str | None`（可选）
  - `edited_arguments: dict | None`（可选，批准时覆盖挂起工具入参；**`publish_operations_report` 禁用，`edited_arguments is not None`（含 `{}`）返回 `400 EDITED_ARGUMENTS_FORBIDDEN`**）
  - `stream: bool = true`（`true` 返回 SSE 事件流，响应头含 `X-Session-Id`、`X-Approval-Id`；`false` 返回 `ResumeSyncResponse` JSON）
  - `max_steps: int | None`（可选，`1..50`）
- **鉴权与单轮帧**：打开流前校验 `tenant_id`（不匹配 `404`）与审批人角色（`publish_operations_report` 仅 `admin`，否则 `403 APPROVAL_PERMISSION_DENIED`）。SSE 模式在 `run_end` 前补发绑定恢复 `run_id` 的单轮 `operations`、`citations`、`table_preview` 帧，并在 `run_end.data.usage` 返回本次恢复消耗的 Token（同步模式返回 `turn_operations` / `turn_citations` / `turn_tables` / `usage`）。
- **审批与执行分离**：`approval_resolved` 仅确认审批决定；`publish_operations_report` 通过 `ops_reports` 的 `UNIQUE(tenant_id, idempotency_key)` + `UNIQUE(tenant_id, approval_id)` 与 `pending_approval → publishing → published / failed` 原子认领状态机保证严格一次发布（`replayed=true` 幂等回放，`publishing` 返回 `REPORT_OUTCOME_UNKNOWN`，`failed` 返回 `REPORT_PREVIOUS_FAILED`，严禁自动盲重试）。拒绝分支同步更新 `ops_reports.status = 'rejected'`。

### `GET /api/v1/reports` & `GET /api/v1/reports/{report_id}`
- **权限**：仅限 `user` 或 `admin`（`AUTH_MODE=mock` 固定 `guest` 返回 `403 REPORTS_USER_REQUIRED`）；SQL 强制 `tenant_id = ctx.tenant_id`，跨租户/不存在返回 `404 REPORT_NOT_FOUND`。
- `GET /api/v1/reports?status=&session_id=&limit=20&offset=0`：返回 `{total, limit, offset, items: OpsReportDTO[]}`（按 `created_at DESC`）。
- `GET /api/v1/reports/{report_id}`：返回单条 `OpsReportDTO`（含 `citations`、`metrics_snapshot`、`status`、`error_code`、`error_message`、`created_by`、`approved_by`、`review_comment`、`published_at`）。

---

## 5. 附件管理（`server/api/files.py`，仅 `extensions/files` 存在时挂载）

### `POST /api/v1/files/upload`
- **权限**：仅限 `user` 或 `admin` 角色（`AUTH_MODE=mock` 固定 `guest` 返回 `403 FILES_USER_REQUIRED`）。
- **请求格式**：`multipart/form-data`，字段 `file`（必填，默认同步上限 **10 MB**）与 `session_id`（可选）。执行魔数、ZIP 炸弹（条目 ≤ 500、解压 ≤ 50 MB、膨胀比 ≤ 100）、行列/Sheet 上限（≤ 20 Sheet、≤ 100,000 行、≤ 100 列）及解析超时（10s）校验，拒收旧版 `.xls`。
- **201 响应（`AttachmentRef`）**：`attachment_id`、`filename`、`content_type`、`kind`（`image|table|document|text|binary`）、`size_bytes`、`sha256`、`storage_uri`（固定 `attachment://<id>`）、`session_id`、`owner_user_id`、`owner_tenant_id`、`allowed_roles`、`metadata`（仅精简 Schema / Sheet 清单 / 前 5 行预览，严禁整表或 Base64）、`created_at`。

### `GET /api/v1/files`
- **查询参数**：`session_id`（可选）。
- **200 响应**：`{"count": <int>, "attachments": [AttachmentRef, ...]}`（强制 `owner_tenant_id == ctx.tenant_id`，`admin` 亦不可跨租户）。

### `GET /api/v1/files/{attachment_id}` / `DELETE /api/v1/files/{attachment_id}`
- `GET` 返回单个 `AttachmentRef`；`DELETE` 仅限 `user`/`admin`（同租户本人或同租户 `admin`）并返回 `{"attachment_id": "...", "deleted": true}`。跨租户一律返回 `404`，同租户无权返回 `403`。

---

## 6. 知识库管理与检索调试（`server/api/knowledge.py`）

> 全部路由强制 Bearer 认证（`dependencies=protected, responses=errors`），统一仅使用 `GET`、`POST`、`DELETE`（免改 CORS `allow_methods`）。SQL 层强制 `tenant_id = ctx.tenant_id`；跨租户资源或非 `admin` 访问未发布文档一律返回 `404`。  
> 写操作与 `include_indexed=true` 草稿预览**仅限 `admin` 角色**；`AUTH_MODE=mock`（固定 `roles=("guest",)`）调用写接口严格返回 `403 KNOWLEDGE_ADMIN_REQUIRED`。本地开发可通过 `scripts/dev_issue_jwt.py` 签发短期 `admin` JWT。

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `POST` | `/api/v1/knowledge/bases` | `admin` | 新建知识库（`name`, `description?`, `allowed_roles?`）→ `201` |
| `GET` | `/api/v1/knowledge/bases` | 全部租户角色 | 列出当前租户可见知识库及文档/切片统计 → `200` |
| `GET` | `/api/v1/knowledge/bases/{kb_id}` | 全部租户角色 | 知识库详情（跨租户/无权 `404`）→ `200` |
| `POST` | `/api/v1/knowledge/bases/{kb_id}` | `admin` | 修改知识库名称/简介（`name`, `description?`）→ `200`；重名 `409 KB_NAME_EXISTS` |
| `DELETE` | `/api/v1/knowledge/bases/{kb_id}?force=false` | `admin` | 删除知识库；非空默认 `409 KB_NOT_EMPTY`，`force=true` 级联清理 → `200` |
| `POST` | `/api/v1/knowledge/bases/{kb_id}/documents` | `admin` | 上传文档（`multipart/form-data`: `file`, `title?`, `allowed_roles?`），支持 `.txt/.md/.pdf/.docx/.xlsx`（同步上限 `KB_MAX_UPLOAD_MB=5`）；解析/向量化失败落 `failed` 返回 `201` 含脱敏错误 |
| `GET` | `/api/v1/knowledge/bases/{kb_id}/documents` | 全部租户角色 | 列出文档（`status?`, `q?`）；非 `admin` 仅可见 `published` |
| `GET` | `/api/v1/knowledge/documents/{doc_id}` | 全部租户角色 | 文档详情与脱敏失败原因；非 `admin` 不可见草稿 |
| `GET` | `/api/v1/knowledge/documents/{doc_id}/chunks` | 全部租户角色 | 分页切片列表（`limit=50` 最大 `200`, `offset=0`） |
| `POST` | `/api/v1/knowledge/documents/{doc_id}/publish` | `admin` | 发布（`indexed`/`disabled` → `published`）：先写生效 Qdrant，再提交 DB，再更新 BM25，最后清理 staging |
| `POST` | `/api/v1/knowledge/documents/{doc_id}/disable` | `admin` | 下架（`published` → `disabled`）：先更新 DB 并移除 BM25，再物理删除生效 Qdrant |
| `POST` | `/api/v1/knowledge/documents/{doc_id}/retry` | `admin` | 失败重试（`failed` → `parsing` → `indexed`），`index_version+1` |
| `DELETE` | `/api/v1/knowledge/documents/{doc_id}` | `admin` | 删除 DB + 双 Qdrant + BM25 + 本地原文件（`parsing` 中返回 `409 DOCUMENT_BUSY`） |
| `POST` | `/api/v1/knowledge/search` | 全部租户角色（`include_indexed=true` 仅 `admin`） | 混合检索调试：返回 `vector_score`、`bm25_score`、`fused_score`、`rerank_score`、`citation_id`（`S<10hex>`）、`doc_status` 及切片原文 |
| `GET` | `/api/v1/knowledge/eval-presets` | 全部租户角色 | 按当前租户/角色可见的已发布知识库自动推荐评测用例（`kb_id?`, `limit=8`） |
| `POST` | `/api/v1/knowledge/evaluate` | 全部租户角色（`include_indexed=true` 仅 `admin`） | 批量检索质量评测：返回真实 `hit_rate_at_k`（命中率@K）、`mrr_at_k`（MRR@K）、三路召回对比（混合 RRF / 纯向量 / 纯 BM25）及逐题命中排名明细 |
| `GET` | `/api/v1/knowledge/stats` | 全部租户角色 | 按 `tenant_id` 汇总文档状态计数；非 `admin` 仅返回 `published` 计数（`scope: "published_only"`），`admin` 返回全量状态计数（`scope: "all"`） |

---

## 7. 运营指标与数据源状态（`server/api/metrics.py`）

> 全部路由强制 Bearer 认证（`dependencies=protected, responses=errors`），仅使用 `GET` / `POST`。SQL 层强制 `tenant_id = ctx.tenant_id`；`POST /import` 仅限 `admin` 角色。无数据时如实返回 `found=false` 或空数组，严禁回退 Mock。

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/api/v1/metrics/status` | 全部租户角色 | 脱敏数据源状态（`dialect`、`connected`、`label`、`latest_metric_date`、`total_days`、`app_env`、`llm_mock_mode`、`rag_enabled`、`embedding_model`、`embedding_dims`）；严禁暴露连接串/账号/密钥 |
| `GET` | `/api/v1/metrics/overview?date=` | 全部租户角色 | 单日核心指标及 DoD/YoY 对比（支持 `今天`/`昨天`/`前天`/`YYYY-MM-DD`，不传定位当前租户最新录入日）；缺失基线为 `null` |
| `GET` | `/api/v1/metrics/trend?days=30&start_date=&end_date=` | 全部租户角色 | 趋势序列与汇总（`days` 范围 `1..90`）；区间转化率按 `sum(paying_buyers)/sum(visitors)` 加权计算 |
| `GET` | `/api/v1/metrics/channels?date=&compare_date=` | 全部租户角色 | 4 渠道互斥归因明细（含取消/刷单测试/退款/净成交字段），存在基线日时同步计算 `conversion_analysis` |
| `POST` | `/api/v1/metrics/import` | `admin` | 上传 UTF-8 CSV（`multipart/form-data`: `file` ≤5 MB、可选 `anchor_date`），执行净成交公式与渠道闭合对账后幂等 upsert；非 `admin` 返回 `403 METRICS_ADMIN_REQUIRED` |

---

## 8. 统一错误码表

> FastAPI `HTTPException` 返回 `{"detail": {"error": "...", "message": "..."}}`。中间件错误码位于顶层 `error`，只有会话锁冲突包含 `session_id`。

| HTTP 状态码 | 错误码 (`error`) | 触发场景 |
| --- | --- | --- |
| `400` | `INLINE_BASE64_FORBIDDEN` | 对话 `attachments` 中夹带 Base64 / `data:URI` |
| `400` | `INVALID_ATTACHMENT_REF` | `attachments` 缺少 `attachment_id` 或非法 `storage_uri` |
| `400` | `APPROVAL_ID_MISMATCH` | `/resume` 传入的 `approval_id` 与当前挂起审批单不匹配 |
| `400` | `EMPTY_FILE` / `INVALID_ATTACHMENT` | 上传空文件或非法附件元数据 |
| `401` | `UNAUTHENTICATED` | 凭证缺失、重复或无效，返回 `WWW-Authenticate: Bearer` |
| `401` | `INVALID_CREDENTIALS` | 仅 `dev/test` 启用 `AUTH_DEV_LOGIN_ENABLED=true` 时的 `POST /api/v1/auth/login` 账号或密码错误 |
| `403` | `GUEST_LOGIN_DISABLED` | 仅 `dev/test` 启用本地登录但关闭 `AUTH_DEV_GUEST_LOGIN_ENABLED=false` 时的 `POST /api/v1/auth/guest` |
| `503` | `AUTH_UNAVAILABLE` | 未运行 ASGI lifespan，认证组件不可用 |
| `403` | `APPROVAL_PERMISSION_DENIED` | 审批人角色不满足挂起工具所需 `roles` |
| `403` | `ATTACHMENT_FORBIDDEN` | 跨用户访问或删除无权附件 |
| `404` | `SESSION_NOT_FOUND` | 查询、取消或续跑不存在的会话 Checkpoint |
| `404` | `NO_PENDING_APPROVAL` | 会话无待人工审批任务 |
| `404` | `ATTACHMENT_NOT_FOUND` | 附件不存在 |
| `409` | `SESSION_CONCURRENT_CONFLICT` | 同 `session_id` 已有在途写/流式请求 |
| `409` | `PENDING_APPROVAL_EXISTS` | 会话处于挂起审批状态时直接发起新对话 |
| `409` | `SESSION_NOT_PAUSED` | 对非 `paused` 状态会话传 `resume_paused=true` |
| `413` | `FILE_TOO_LARGE` / `KB_FILE_TOO_LARGE` | 附件或知识库文档超过大小上限 |
| `400` | `UNSUPPORTED_FILE_TYPE` / `INVALID_DOCUMENT_ROLES` / `INVALID_KB_CONFIG` | 知识库上传格式/魔数不合法、角色越界或名称为空 |
| `403` | `KNOWLEDGE_ADMIN_REQUIRED` | 非 `admin` 调用知识库写接口或 `include_indexed=true` 预览 |
| `403` | `METRICS_ADMIN_REQUIRED` | 非 `admin` 调用 `/api/v1/metrics/import` 导入指标 |
| `400` | `INVALID_DATE` / `INVALID_ENCODING` / `METRICS_VALIDATION_ERROR` / `METRICS_CONSISTENCY_ERROR` | 运营指标日期非法、CSV 编码错误、缺列或净成交/渠道闭合对账失败 |
| `503` | `METRICS_UNAVAILABLE` | 运营指标服务尚未初始化 |
| `404` | `KB_NOT_FOUND` / `DOCUMENT_NOT_FOUND` | 知识库或文档不存在（跨租户/无权同样返回 `404`） |
| `409` | `KB_NAME_EXISTS` / `KB_NOT_EMPTY` / `INVALID_DOCUMENT_STATE` / `DOCUMENT_BUSY` / `EMBEDDING_MODEL_MISMATCH` / `EMBEDDING_DIMENSION_MISMATCH` | 知识库重名/非空、状态机冲突或向量模型/维度不一致 |
| `502` | `INDEX_SYNC_FAILED` / `EMBEDDING_UNAVAILABLE` | Qdrant 同步或 Embedding 服务调用异常 |
| `503` | `RAG_UNAVAILABLE` | 未启用 `rag` 扩展或知识库服务尚未完成初始化 |
| `403` | `FILES_USER_REQUIRED` | 非 `user`/`admin`（如 `AUTH_MODE=mock` 下的 `guest`）调用附件上传或删除接口 |
| `422` | `UNSUPPORTED_FILE_TYPE` / `INVALID_FILE_MAGIC` / `INVALID_ENCODING` / `ZIP_BOMB_REJECTED` / `TABLE_LIMIT_EXCEEDED` / `TABLE_PARSE_TIMEOUT` / `EMPTY_TABLE` | 附件格式/魔数不合法、旧版 `.xls`、ZIP 炸弹或表格超限/解析超时 |
| `400` | `TOO_MANY_ATTACHMENTS` | 单次对话挂载附件超过 5 个上限 |
| `400` | `EDITED_ARGUMENTS_FORBIDDEN` | 对 `publish_operations_report` 的 `/resume` 请求传入 `edited_arguments`（含空字典 `{}`） |
| `403` | `REPORTS_USER_REQUIRED` | 非 `user`/`admin`（如 `AUTH_MODE=mock` 下的 `guest`）查询 `/api/v1/reports*` |
| `404` | `APPROVAL_NOT_FOUND` / `REPORT_NOT_FOUND` | 审批单或复盘报告不存在（跨租户同样返回 `404`） |
| `503` | `REPORTS_UNAVAILABLE` | 运营复盘报告服务尚未初始化 |
| `422` | `VALIDATION_ERROR` | 请求体校验失败（如 `resume_paused=false` 时 `message` 为空） |
