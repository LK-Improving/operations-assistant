# 模板来源与 M1 适配记录

## 2026-12-17 创建基线

- GitHub 的 `template_repository.full_name` 为 `LK-Improving/lk-agent-runtime`，模板 `pyproject.toml` 版本为 `0.2.0`。
- 本仓库 `main` 初始提交为 `f557ace05490530312c2353a8f97c2bf099c60e7`，开始适配时工作区干净。
- 以创建时间 2026-12-17 17:30:43 +08:00 之前上游默认分支最近的同树提交 `4f59bdc1fe7a4745c111e57a6c673ed296a4fec6` 为比对基线。两者的 Git tree 均为 `c823f59e806966cd486153224ce96c23a9c09732`。
- 上游 `f14417a189d22b95de40effb1dfe9b15cb4b17c0` 也具有相同的树。模板生成了独立历史，快照相同可验证，无法仅凭内容唯一判定源提交。

## 运营指标日报

旧项目的 `backend/app/prompts/router.py`、`tools/catalog.py` 和 `context/evidence.py` 分别提供任务划分、工具权限范围和依据工具结果答复的参考。M1 只保留查询与普通对话的区分，复用模板 Graph、工具执行与流式返回。指标口径和模拟值由本次适配定义。

执行 `uv run python cli.py --mock`，输入“昨天的运营指标怎么样？”或“今天的 GMV 呢？”。今天和昨天均指固定模拟快照，未指定日期默认昨天。前天仅作比较基准。GMV 单位为元，支付转化率按支付买家数除以访客数计算，转化率变化按百分点计。切换真实模型也只读取这些模拟值。

## 底座与业务边界

- `cli.py` 和 `server/app.py` 共享进程级注册表，业务装配依赖模块导入注册。同进程装配不同业务时可能残留工具。后续可评估由装配显式接收独立注册表。
- 2026-12-17 已移植工具白名单的执行侧校验，见下文「运行时安全修复」。`operations_agent` 现已同时设置图级和步骤级白名单，均为 `["get_metrics"]`。启用其他同角色工具前，仍应补测跨节点调用。
- 模板的记忆、技能与暂停测试引用示例图、静态 SOP 或 Mock。已切换图与 Mock，静态技能使用测试专属简报夹具。后续可让通用扩展测试使用独立测试图。
- 当前同步回答在 `answer` 文本中嵌入 JSON 与分析，保留 HTTP 契约。真实模型输出格式仍受提示词约束。若下游需要稳定的机器可读字段，应单独明确响应契约和校验方式。
- 模拟数据可供 guest、user、admin 试用。接入真实数据前需确认指标定义、统计时区、数据完整性及租户和店铺授权范围。

## 2026-12-17 运行时安全修复

同步前工作区干净，HEAD 为 `ae5fee33f384fd529e1bd2b6cda219c5117d5bbd`。模板派生仓库没有共享历史，未执行 `git merge`，也未覆盖业务目录。

- 来源仓库：`LK-Improving/lk-agent-runtime`
- 来源提交：`fb81c006d9de1cf9c513ac3bcafce831677fe879`（`fix(runtime): enforce tool allowlist across execution and resume`）
- 来源 PR：https://github.com/LK-Improving/lk-agent-runtime/pull/9 ，合并提交 `bfeba23e05247509680af5d8c036e18b29b06d6a`
- PR 仅含上述一个提交。本地模板仓库当时的 HEAD 就是该提交，四个文件按提交内容移植。

变更范围仅限：

- `core/engine.py`：节点上限与本批次白名单取交集；执行前拒绝列表外工具；暂停、审批和恢复沿用同一授权。
- `core/context.py`：`PendingApproval` 与 `PausedState` 增加 `allowed_tools`。
- `core/checkpoint.py`：审批拒绝或结果未知时，把原批次授权写入暂停快照。
- `tests/test_tool_replay.py`：覆盖批次交集、暂停/审批恢复、旧快照、RBAC 与缺失节点。

未改 `domain/`、Mock、Prompt、业务测试及其他模板更新。

兼容性：

- `add_node(allowed_tools=None)` 表示节点没有额外上限，实际授权仍由该步的 `allowed_tools` 决定。空序列表示禁用全部工具。显式 `None` 的快照表示原批次没有额外限制。
- `operations_agent` 的 Graph 级 `allowed_tools=["get_metrics"]`，Step 级 `allowed_tools=["get_metrics"]`。两层授权取交集，任一层都不能扩大另一层的权限。当前交集只允许 `get_metrics`；同批次其他工具返回 `TOOL_NOT_ALLOWED`。步骤层省略 `allowed_tools` 时，图级上限仍然生效。
- 旧快照没有 `allowed_tools` 时默认是空元组，恢复时禁止重放剩余工具。字段在状态 JSON 内，不需要 Alembic 迁移。本仓库尚无需要保留的在途暂停快照。

## 2026-12-18 流式工具调用协议修复

同步前工作区干净，HEAD 为 `cd4321b4eeba90b214227b85b97727cc6c2f50f3`。两个仓库没有共享历史，未执行 `git merge`，也未覆盖 `domain/`。

- 来源仓库：`LK-Improving/lk-agent-runtime`
- 来源分支：`fix/llm-stream-protocol`（从 `main` 的 `4f59bdc1fe7a4745c111e57a6c673ed296a4fec6` 拉出，不包含工具白名单分支上的其他提交）
- 来源提交：`b1aaaa5297ab0e2c0ea81d3fc29aa11a3e85291d`（`fix(runtime): reject ambiguous streamed tool calls`）
- 移植前本仓库 `core/llm.py` 与该提交的父版本内容一致。

变更范围仅限：

- `core/llm.py`：流式工具调用在拼装完成后校验。缺 index、同一 index 的冲突 id、跨 index 重复 id、非法 JSON、非对象 JSON、空工具名、缺失 function 或缺失 id 时抛出 `LLMProtocolError`，不生成带工具列表的 `done`。空参数字符串仍兼容为 `{}`。
- `tests/test_llm_stream_assembly.py`：用假客户端覆盖上述分片，不访问网络。

未改分析公式、证据约束、Prompt、Mock 和业务图。真实模型联调用 `scripts/live_conversion_check.py`，只读本地模拟指标，不读取业务数据库，也不记录 API Key。
