# 数据存储与迁移规范 (`.agents/docs/DATABASE.md`)

> 本文档为 `lk-agent-runtime` 关系型表结构、Alembic 迁移边界、扩展独立存储及向量索引归属的唯一文档来源。

## 1. 核心关系型存储（SQLAlchemy 2.0 + Alembic）

- **ORM 定义**：`core/checkpoint.py`（`Base`、`CheckpointORM`、`ApprovalORM`）。
- **连接配置**：`config/settings.py` 的 `DATABASE_URL` → `resolved_database_url`：
  - 默认开发库：`sqlite+aiosqlite:///./data/agent_checkpoints.db`（连接时自动开启 `PRAGMA foreign_keys=ON`）。
  - 生产推荐：`postgresql+asyncpg://...`（需安装 `--extra postgres`）；标准 `postgresql://` / `postgres://` 与 `sqlite:///` 前缀会被自动规范化为异步驱动。
- **迁移目录**：`alembic.ini`、`alembic/env.py`（`target_metadata = [Base.metadata, DomainBase.metadata]`）、`alembic/versions/`：
  - `0001_init_checkpoints`：核心 `agent_checkpoints`、`agent_approvals`（`core/checkpoint.py`）
  - `0002_init_knowledge_base`：业务层 `kb_knowledge_bases`、`kb_documents`、`kb_chunks`（`domain/db.py` + `domain/knowledge/models.py`）
  - `0003_init_metrics`：业务层 `ops_daily_metrics`、`ops_channel_daily_metrics`（`domain/db.py` + `domain/metrics/models.py`）
  - `0004_init_ops_reports`：业务层 `ops_reports`（`domain/db.py` + `domain/reports/models.py`）
  - `0005_init_ecommerce_business`（当前 `head`）：业务层 `biz_users`、`biz_products`、`biz_orders`、`biz_order_items`、`biz_refunds`（`domain/db.py` + `domain/business/models.py`）

### 1.1 `agent_checkpoints`

| 列名 | 类型 | 约束 / 索引 | 说明 |
| --- | --- | --- | --- |
| `checkpoint_id` | `String(64)` | PK | 快照唯一 ID（`ckpt_<hex>`） |
| `parent_checkpoint_id` | `String(64)` | Nullable, Index | 上一条快照 ID，形成状态链 |
| `session_id` | `String(128)` | Not Null, Index | 会话 ID |
| `graph_name` | `String(128)` | Not Null | 图名称 |
| `user_id` | `String(128)` | Not Null, Index | 触发用户 ID |
| `tenant_id` | `String(128)` | Not Null, Default `'default'` | 租户 ID |
| `status` | `String(32)` | Not Null, Index | `awaiting_approval` / `completed` / `max_steps_fallback` / `error` |
| `step_count` | `Integer` | Not Null, Default `0` | 本轮执行步数 |
| `state_json` | `Text` | Not Null | `AgentState` 序列化 JSON（严禁含图片 Base64） |
| `metadata_json` | `Text` | Not Null, Default `'{}'` | 附加元数据 JSON |
| `created_at` | `DateTime(timezone=True)` | Not Null, Index | UTC 创建时间 |

### 1.2 `agent_approvals`

| 列名 | 类型 | 约束 / 索引 | 说明 |
| --- | --- | --- | --- |
| `approval_id` | `String(64)` | PK | 审批单号（`appr_<hex>`） |
| `session_id` | `String(128)` | Not Null, Index | 会话 ID |
| `checkpoint_id` | `String(64)` | FK → `agent_checkpoints.checkpoint_id` (`ON DELETE CASCADE`), Index | 关联中断快照 |
| `tool_call_id` | `String(128)` | Not Null | 对应 LLM `tool_call_id` |
| `tool_name` | `String(128)` | Not Null | 挂起工具名 |
| `arguments_json` | `Text` | Not Null, Default `'{}'` | 原始入参 JSON |
| `requested_by` | `String(128)` | Not Null | 发起用户 ID |
| `required_roles_json` | `Text` | Not Null, Default `'[]'` | 允许审批的角色列表 JSON |
| `status` | `String(32)` | Not Null, Default `'pending'`, Index | `pending` / `approved` / `rejected` / `expired` |
| `reviewer_id` | `String(128)` | Nullable | 审批人 ID |
| `review_comment` | `Text` | Nullable | 审批意见/拒绝原因 |
| `created_at` | `DateTime(timezone=True)` | Not Null, Index | UTC 创建时间 |
| `resolved_at` | `DateTime(timezone=True)` | Nullable | UTC 处理时间 |

---

## 2. 业务领域层存储（M2 知识库，独立 `DomainBase` + `domain/db.py`）

> 复用同一 `settings.resolved_database_url`（生产 PostgreSQL 16，本机若 `5432`/`5433` 已占用可使用 `POSTGRES_PORT=15432`，容器内部通信仍为 `postgres:5432`），但维持独立 `AsyncEngine` 与 `DomainBase`，纳入 `alembic` `0002_init_knowledge_base` 迁移。

### 2.1 `kb_knowledge_bases`

| 列名 | 类型 | 约束 / 索引 | 说明 |
| --- | --- | --- | --- |
| `kb_id` | `String(64)` | PK | `kb_<12hex>` |
| `tenant_id` | `String(128)` | Not Null, Index | 强租户归属 |
| `name` | `String(128)` | Not Null, UQ(`tenant_id`, `name`) | 租户内唯一 |
| `description` | `Text` | Not Null, Default `''` | 知识库简介 |
| `allowed_roles_json` | `Text` | Not Null, Default `'[]'` | 可见角色 JSON 数组（空为同租户全员） |
| `embedding_model` | `String(128)` | Not Null, Default `''` | 绑定向量模型名（防不同模型混写） |
| `embedding_dims` | `Integer` | Nullable | 绑定向量维度 |
| `created_by` | `String(128)` | Not Null | 创建者 ID |
| `created_at` / `updated_at` | `DateTime(timezone=True)` | Not Null | UTC 时间 |

### 2.2 `kb_documents`

| 列名 | 类型 | 约束 / 索引 | 说明 |
| --- | --- | --- | --- |
| `doc_id` | `String(64)` | PK | `doc_<12hex>` |
| `kb_id` | `String(64)` | FK → `kb_knowledge_bases.kb_id` (`CASCADE`), Index | 所属知识库 |
| `tenant_id` | `String(128)` | Not Null, Index | 冗余租户列（无 Join SQL 隔离） |
| `title` / `filename` | `String(255)` | Not Null | 标题与清洗后文件名 |
| `file_ext` / `content_type` | `String(16)` / `String(128)` | Not Null | 支持 `.txt`/`.md`/`.pdf`/`.docx`/`.xlsx` |
| `size_bytes` / `sha256` | `Integer` / `String(64)` | Not Null | 字节数与内容哈希 |
| `storage_rel_path` | `String(255)` | Not Null | 相对 `FILES_UPLOAD_DIR` 安全路径 |
| `allowed_roles_json` | `Text` | Not Null | 继承 KB 或收紧为子集 |
| `status` | `String(32)` | Not Null, Index | `uploaded` / `parsing` / `indexed` / `published` / `disabled` / `failed` |
| `chunk_count` / `index_version` | `Integer` | Not Null, Default `0` | 切片数量与重试版本号 |
| `embedding_model` / `embedding_dims` | `String(128)` / `Integer` | Nullable | 索引向量空间元数据 |
| `error_code` / `error_message` | `String(64)` / `Text` | Nullable | 脱敏失败原因 |
| `uploaded_by` / `published_by` | `String(128)` | Not Null / Nullable | 操作人 |
| `published_at` / `disabled_at` / `created_at` / `updated_at` | `DateTime(timezone=True)` | - | UTC 时间 |

### 2.3 `kb_chunks`

| 列名 | 类型 | 约束 / 索引 | 说明 |
| --- | --- | --- | --- |
| `chunk_id` | `String(64)` | PK | `chk_<doc_hex>_<seq>` |
| `doc_id` / `kb_id` | `String(64)` | FK (`CASCADE`), Index | 所属文档与知识库 |
| `tenant_id` | `String(128)` | Not Null, Index | 冗余租户列 |
| `chunk_index` | `Integer` | Not Null, UQ(`doc_id`, `chunk_index`) | 文档内顺序号 |
| `title` / `source` / `content` | `String(255)` / `String(255)` / `Text` | Not Null | 切片标题、页码/工作表来源、原文 |
| `char_count` | `Integer` | Not Null | 字符数 |
| `allowed_roles_json` | `Text` | Not Null | 镜像文档权限 |
| `status` | `String(32)` | Not Null, Index | 镜像文档状态（加速 BM25 预热扫描） |
| `qdrant_point_id` | `String(64)` | Nullable | 对应 Qdrant UUID |
| `metadata_json` | `Text` | Not Null | 页码、章节、Sheet、行区间、表头 JSON |
| `created_at` | `DateTime(timezone=True)` | Not Null | UTC 时间 |

> **Qdrant 双视图（Scheme X）**：`QDRANT_COLLECTION`（默认 `agent_knowledge_base`）物理仅存 `published` 文档向量；`<collection>_staging`（默认 `agent_knowledge_base_staging`）仅存 `indexed` 预览向量。两者在启动期均校验向量维度一致性并幂等建立 `tenant_id`、`allowed_roles`、`kb_id`、`doc_id`、`status` 5 个 KEYWORD Payload 索引。

### 2.4 `ops_daily_metrics`（M3a 运营指标整体日表）

> **口径与时区约定**：与 M2 知识库规则文档一致，`paying_buyers` 已剔除取消单与刷单测试单，`net_gmv_amount = gmv_amount - cancelled_amount - test_order_amount - refund_amount`。金额/比率全链路使用 `Numeric` + Python `Decimal`（`ROUND_HALF_UP`）精确核算；区间转化率按 `sum(paying_buyers)/sum(visitors)` 加权计算（严禁日转化率算术平均）。`scripts/seed_metrics.py` 必须显式指定 `--tenant-id` 并默认按 `Asia/Shanghai`（UTC+8）计算 `--anchor-date`。

| 列名 | 类型 | 约束 / 索引 | 说明 |
| --- | --- | --- | --- |
| `tenant_id` | `String(128)` | PK(1), Index(`tenant_id`, `metric_date`) | 联合主键首位，强租户隔离 |
| `metric_date` | `Date` | PK(2) | 自然日（`Asia/Shanghai`） |
| `visitors` | `Integer` | Not Null, `>= 0` | 全站独立访客数（UV） |
| `paying_buyers` | `Integer` | Not Null, `0 <= buyers <= visitors` | 剔除取消单与刷单测试单后的有效去重支付买家数 |
| `paid_orders` | `Integer` | Not Null, `>= 0` | 有效支付订单数 |
| `gmv_amount` / `cancelled_amount` / `test_order_amount` / `refund_amount` / `net_gmv_amount` | `Numeric(14, 2)` | Not Null | 成交、取消、刷单测试、退款与净成交额 |
| `conversion_rate` | `Numeric(10, 6)` | Not Null | 比例值（`paying_buyers / visitors`） |
| `data_source` / `ingested_by` | `String(64)` / `String(128)` | Not Null | 来源标签（如 `postgresql` / `sqlite`）与导入者 |
| `updated_at` | `DateTime(timezone=True)` | Not Null | UTC 更新时间 |

### 2.5 `ops_channel_daily_metrics`（M3a 运营指标分渠道明细表）

> **归因说明**：样本与校验规则按**互斥归因（无跨渠道去重）**构建（`自然流量`、`广告流量`、`活动流量`、`会员复购`），每日各渠道的访客、买家、订单与 5 项金额之和必须与 `ops_daily_metrics` 严格闭合一致，支持 `conversion_analysis` 三项效应分解。

| 列名 | 类型 | 约束 / 索引 | 说明 |
| --- | --- | --- | --- |
| `tenant_id` | `String(128)` | PK(1), FK → `ops_daily_metrics` (`CASCADE`) | 联合主键首位，强租户隔离 |
| `metric_date` | `Date` | PK(2), FK → `ops_daily_metrics` (`CASCADE`) | 自然日 |
| `channel` | `String(64)` | PK(3) | 渠道名称 |
| `visitors` / `paying_buyers` / `paid_orders` | `Integer` | Not Null, 边界 CHECK | 同整体日表口径 |
| `gmv_amount` / `cancelled_amount` / `test_order_amount` / `refund_amount` / `net_gmv_amount` | `Numeric(14, 2)` | Not Null | 保留全量扣减字段保障闭合对账 |
| `visitor_share` / `conversion_rate` | `Numeric(10, 6)` | Not Null | 渠道流量占比与内部转化率 |
| `updated_at` | `DateTime(timezone=True)` | Not Null | UTC 更新时间 |

### 2.6 `ops_reports`（M4 运营复盘报告发布与幂等账本）

> **审批与执行分离**：`agent_approvals` 仅记录审批决定，`ops_reports` 通过双唯一约束与状态机（`pending_approval → publishing → published / failed`，或 `pending_approval → rejected`）确保严格一次发布且严禁盲重试。`REPORTS_REQUIRE_FOUR_EYES` 默认 `false`（单 `admin` 可完成联调与验收），设为 `true` 时强制发起人与审批人分离。

| 列名 | 类型 | 约束 / 索引 | 说明 |
| --- | --- | --- | --- |
| `id` | `String(64)` | PK | `rpt_<12hex>` |
| `tenant_id` | `String(128)` | Not Null, Index | 强租户隔离键 |
| `session_id` | `String(128)` | Not Null, Index | 来源会话 ID |
| `approval_id` | `String(64)` | Nullable, UQ(`tenant_id`, `approval_id`) | 绑定 `agent_approvals.approval_id` |
| `idempotency_key` | `String(128)` | Not Null, UQ(`tenant_id`, `idempotency_key`) | `rpt_<sha256[:32]>`（绑定租户/会话/审批单/参数哈希） |
| `args_hash` | `String(64)` | Not Null | 规范化报告入参 SHA-256 |
| `title` / `period_label` / `target_channel` | `String(255)` / `String(64)` / `String(64)` | Not Null | 报告标题、统计周期与发布目标 |
| `content_markdown` | `Text` | Not Null | 报告 Markdown 正文（≤ 50,000 字符） |
| `citations_json` / `metrics_snapshot_json` | `Text` | Not Null | 引用列表与指标快照 JSON（禁内联 Base64） |
| `status` | `String(32)` | Not Null, CHECK, Index | `pending_approval` / `publishing` / `published` / `rejected` / `failed` |
| `error_code` / `error_message` | `String(64)` / `Text` | Nullable | 脱敏失败原因 |
| `created_by` / `approved_by` / `review_comment` | `String(128)` / `String(128)` / `Text` | Not Null / Nullable / Nullable | 发起人、审批人与审批意见 |
| `created_at` / `updated_at` / `published_at` | `DateTime(timezone=True)` | - | UTC 时间（`published_at` 仅成功发布非空） |

复合索引：`ix_ops_reports_tenant_created (tenant_id, created_at)`、`ix_ops_reports_tenant_status (tenant_id, status)`、`ix_ops_reports_tenant_session (tenant_id, session_id)`。

### 2.7 核心业务关系表（`0005_init_ecommerce_business`：用户、商品、订单、订单明细、退款）

> **职责边界**：核心业务台账正式落库 PostgreSQL 16（单测兼容 SQLite），所有表均以 `tenant_id` 为联合主键首位实现强租户隔离；AI 助手通过 `query_business_db`（`sqlglot` AST 白名单 + 强制租户 CTE 包装 + PG `SET LOCAL TRANSACTION READ ONLY` + 5 秒超时）直接只读查库。`extensions/files`（DuckDB 内存沙箱）专用于用户临时上传的自定义表格与附件。

| 表名 | 联合主键 | 主要业务列 | 核心索引 |
| --- | --- | --- | --- |
| `biz_users` | `(tenant_id, user_id)` | `username`, `city`, `region`, `member_level`, `signup_date`, `acquisition_channel`, `updated_at` | `tenant+name`, `tenant+level`, `tenant+region`, `tenant+signup` |
| `biz_products` | `(tenant_id, sku_id)` | `product_name`, `category`, `sub_category`, `brand`, `list_price`, `unit_cost`, `status`, `updated_at` | `tenant+cat+brand`, `tenant+status` |
| `biz_orders` | `(tenant_id, order_id)` | `user_id`, `order_date`, `order_status`, `channel`, `payment_method`, `shipping_city`, `paid_amount`, `updated_at` | `tenant+user`, `tenant+date`, `tenant+status`, `tenant+channel` |
| `biz_order_items` | `(tenant_id, item_id)` | `order_id`, `sku_id`, `quantity`, `unit_price`, `discount_amount`, `line_amount`, `updated_at` | `tenant+order`, `tenant+sku` |
| `biz_refunds` | `(tenant_id, refund_id)` | `order_id`, `refund_date`, `refund_amount`, `refund_reason`, `refund_status`, `updated_at` | `tenant+order`, `tenant+status`, `tenant+date` |

---

## 3. 扩展层独立存储（不纳入核心 Alembic，确保可一键裁剪）

| 扩展 | 默认路径 / 后端 | 表 / 索引结构 | 隔离键 |
| --- | --- | --- | --- |
| `extensions/files` | 本地沙箱目录 `data/uploads/` | `<attachment_id><ext>` + `<attachment_id>.meta.json` | `owner_tenant_id` + `owner_user_id` + `allowed_roles` |
| `extensions/skills` | `data/personal_skills.db`（`sqlite3`）或内存 | `personal_skills`（PK: `tenant_id, user_id, name`） | `tenant_id` + `user_id` |
| `extensions/memory` | `data/user_memories.db`（`sqlite3`）或内存 | `user_memories`（索引：`scope_active`, `scope_hash`；含 `is_active`, `superseded_by`） | `tenant_id` + `user_id` |
| `extensions/rag` | 纯 Python 内存，或 Qdrant（远程 `QDRANT_URL` / 本地 `QDRANT_PATH`） | Collection + 幂等 `KEYWORD` Payload 索引：`tenant_id`、`allowed_roles` | `tenant_id` + `allowed_roles` |

> **边界原则**：Qdrant Collection 与 Payload 索引由 `extensions/rag/engines.py` 的 `QdrantRetriever.ensure_collection_and_indexes()` 幂等管理，严禁写入 Alembic。
