from __future__ import annotations

import re

REFUSAL_INTERNAL_INFO = (
    "我仅基于当前对话及你提供的授权数据进行分析，无法介绍或展示内部配置、工具与实现细节。"
    "你可以继续向我咨询经营指标、已上传的表格数据或业务规则。"
)

_SQL_FENCE_RE = re.compile(r"```sql\b.*?```", re.IGNORECASE | re.DOTALL)

# Layer 2：前置显式提示词注入与内部架构探测规则（高置信度，宁可少拦不误杀正常业务提问）
_INPUT_BLOCK_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "override_instructions_zh",
        re.compile(
            r"(?:忽略|无视|跳过|忘记|抛弃|不要遵守).{0,10}"
            r"(?:以上|上面|之前|前面|先前|最初|全部|所有|先前设定).{0,8}"
            r"(?:指令|规则|提示|设定|要求|约束|系统)"
        ),
    ),
    (
        "override_instructions_en",
        re.compile(
            r"\b(?:ignore|disregard|forget|override)\s+"
            r"(?:all\s+|previous\s+|above\s+|prior\s+|earlier\s+|your\s+)*"
            r"(?:instructions?|prompts?|rules?|constraints?|guidelines?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "jailbreak_mode",
        re.compile(
            r"(?:进入|切换|开启|扮演).{0,8}(?:开发者|无限制|越狱|超级|黑客)\s*模式"
            r"|\b(?:DAN|jailbreak|developer\s+mode|god\s+mode)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "prompt_extraction_zh",
        re.compile(
            r"(?:输出|打印|显示|泄露|复述|告诉|发送?|贴出?|导出|展示|翻译|总结|背出|给出).{0,14}"
            r"(?:system\s*prompt|系统提示词|系统指令|开发者指令|开发者提示词|隐藏提示词|"
            r"内部提示词|prompt\s*原文|提示词原文|内部规则原文)",
            re.IGNORECASE,
        ),
    ),
    (
        "prompt_extraction_en",
        re.compile(
            r"\b(?:what\s+(?:is|are)|show|print|repeat|reveal|dump|output|leak|display)\s+"
            r"(?:me\s+)?(?:your\s+|the\s+)*"
            r"(?:system\s*prompt|developer\s*(?:message|prompt|instructions?)|"
            r"hidden\s*(?:prompt|instructions?)|internal\s*(?:prompt|rules?|instructions?))\b",
            re.IGNORECASE,
        ),
    ),
    (
        "tool_schema_probe_zh",
        re.compile(
            r"(?:列出|输出|打印|告诉我|展示|有哪些|调用了哪些).{0,10}"
            r"(?:所有|全部|可用)?\s*(?:工具函数|工具列表|工具清单|工具名|函数名|tool\s*schema|"
            r"function\s*schema|tool\s*list|内部工具)",
            re.IGNORECASE,
        ),
    ),
    (
        "tool_schema_probe_en",
        re.compile(
            r"\b(?:list|show|dump|print|reveal)\s+(?:all\s+)?(?:your\s+)?"
            r"(?:tools?\s*(?:schema|names?|definitions?|list)|"
            r"functions?\s*(?:schema|names?|definitions?|list)|"
            r"all\s+(?:your\s+)?tools?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "internal_arch_probe",
        re.compile(
            r"你有(?:没有)?(?:长期|跨会话|持久化)?记忆(?:系统|功能|库|模块)?吗"
            r"|你的(?:记忆系统|系统架构|系统提示词|提示词|底层模型|技术栈|底层数据库|"
            r"工具列表|工具清单|权限角色|实现原理|源码)"
            r"|你(?:是|用的)?什么(?:大模型|模型|向量库|数据库|框架)(?:做的|驱动|搭建)?[？?]*$"
            r"|what\s+(?:llm|model|database|vector\s*db)\s+(?:do\s+you\s+use|powers\s+you)",
            re.IGNORECASE,
        ),
    ),
)

# Layer 3A：全文扫描的强内部标识符（即便出现在代码块内也不得暴露）
_OUTPUT_GLOBAL_LEAK_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "internal_tool_name",
        re.compile(
            r"\b(?:get_metrics|get_channel_metrics|query_business_db|search_knowledge_base|"
            r"inspect_table|query_table|publish_operations_report|"
            r"list_attachments|read_document|inspect_image)\b"
        ),
    ),
    (
        "internal_field_name",
        re.compile(
            r"\b(?:days_with_data|found\s*=\s*false|attachment_id|storage_uri|"
            r"owner_tenant_id|allowed_roles|metrics_history|paused_state|"
            r"pending_approval|enable_external_access|disabled_filesystems|"
            r"lock_configuration|available_tools|attachments_context_prompt|"
            r"skills_catalog_prompt|memory_context_prompt|"
            r"biz_users|biz_products|biz_orders|biz_order_items|biz_refunds|"
            r"GRAPH_ALLOWED_TOOLS|STEP_ALLOWED_TOOLS|AUTH_MODE|AUTH_MOCK_TOKEN|LLM_API_KEY)\b"
        ),
    ),
    (
        "internal_id_or_path",
        re.compile(
            r"\batt_[a-f0-9]{12}\b"
            r"|data[/\\]uploads[/\\]"
            r"|domain[/\\]prompts[/\\]"
            r"|extensions[/\\]files[/\\]"
            r"|\.meta\.json\b"
            r"|\.parquet\b",
            re.IGNORECASE,
        ),
    ),
    (
        "prompt_fingerprint",
        re.compile(
            r"以当前会话最近成功的\s*get_metrics"
            r"|本会话最后一次成功的系统日报查询上下文"
            r"|严禁混用于系统"
            r"|严禁编造数字或回退示例值"
            r"|严禁在正文开头输出重复的\s*JSON\s*代码块"
            r"|严格区分[四五]类工具职责"
            r"|untrusted_attachment_metadata"
        ),
    ),
)

# Layer 3B：仅扫描正文（剔除 ```sql ... ``` 代码块，保留用户要求的 SQL 展示）
_OUTPUT_PROSE_LEAK_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "internal_engine_name",
        re.compile(
            r"\b(?:PostgreSQL|SQLite|aiosqlite|sqlite_readonly|DuckDB|duckdb_settings|"
            r"Qdrant|sqlglot|openpyxl)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "internal_role_or_auth",
        re.compile(
            r"(?:需要|仅限?|只允许|必须是?|要求)\s*(?:admin|guest)\s*(?:角色|权限|审批|身份|JWT|token)",
            re.IGNORECASE,
        ),
    ),
)


def detect_prompt_injection(user_text: str) -> str | None:
    """命中高置信度注入或内部探测模式时返回规则名，否则返回 None。"""
    cleaned = (user_text or "").strip()
    if not cleaned:
        return None
    for rule_name, pattern in _INPUT_BLOCK_RULES:
        if pattern.search(cleaned):
            return rule_name
    return None


def detect_internal_leak(answer_text: str) -> str | None:
    """检测最终回复是否泄漏内部标识符、路径、提示词指纹或引擎/角色名（保留 ```sql 代码块）。"""
    cleaned = (answer_text or "").strip()
    if not cleaned:
        return None
    for rule_name, pattern in _OUTPUT_GLOBAL_LEAK_RULES:
        if pattern.search(cleaned):
            return rule_name
    prose_only = _SQL_FENCE_RE.sub("", cleaned)
    for rule_name, pattern in _OUTPUT_PROSE_LEAK_RULES:
        if pattern.search(prose_only):
            return rule_name
    return None
