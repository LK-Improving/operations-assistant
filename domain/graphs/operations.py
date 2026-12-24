from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone

from core.context import AgentState, RuntimeContext
from core.engine import END, CompiledGraph, EngineRuntime, StateGraph
from core.events import AgentEvent, EventType
from domain.analysis.conversion import (
    clear_conversion_analysis_for_new_turn,
    record_conversion_analysis,
)
from domain.analysis.evidence import (
    apply_final_answer,
    controlled_text_event,
    requires_evidence,
    revise_final_answer,
)
from domain.analysis.security import (
    REFUSAL_INTERNAL_INFO,
    detect_internal_leak,
    detect_prompt_injection,
)
from domain.knowledge.citations import (
    extract_turn_search_hits,
    validate_and_remap_citations,
)

logger = logging.getLogger("agent.domain.operations")

# 两层各自声明。当前取值相同，但是独立对象，修改一层不会自动放大另一层。
GRAPH_ALLOWED_TOOLS = tuple(
    [
        "get_metrics",
        "get_channel_metrics",
        "query_business_db",
        "search_knowledge_base",
        "inspect_table",
        "query_table",
        "publish_operations_report",
    ]
)
STEP_ALLOWED_TOOLS = tuple(
    [
        "get_metrics",
        "get_channel_metrics",
        "query_business_db",
        "search_knowledge_base",
        "inspect_table",
        "query_table",
        "publish_operations_report",
    ]
)

_MAX_ATTACHMENTS_PROMPT_CHARS = 3000


def _format_attachments_prompt(state: AgentState) -> str:
    """仅向模型注入轻量附件清单与精简 Schema 摘要（严禁将整表行数据写入 Prompt）。"""
    raw = state.data.get("attachments")
    if not isinstance(raw, list) or not raw:
        return ""
    lines = ["当前会话已挂载以下附件（单表逻辑表名固定为 data；多表 JOIN 时按 alias 挂载，严禁与系统固定日报混淆）："]
    for item in raw[-10:]:
        if not isinstance(item, dict):
            continue
        att_id = str(item.get("attachment_id") or "").strip()
        filename = str(item.get("filename") or "").strip()
        kind = str(item.get("kind") or "binary")
        if not att_id:
            continue
        meta = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
        alias = str(meta.get("table_alias") or "").strip()
        parts = [f"- {att_id} | {filename} | kind={kind}"]
        if alias:
            parts.append(f"alias={alias}")
        if kind == "table":
            if meta.get("row_count") is not None:
                parts.append(f"rows={meta['row_count']}")
            sheet_names = meta.get("sheet_names")
            has_sheets = isinstance(sheet_names, list) and bool(sheet_names)
            if has_sheets:
                parts.append(f"sheets={sheet_names}")
            # 仅单 Sheet .xlsx 或非多 Sheet 表格直接内联列名与类型，减少无谓的 inspect_table 往返
            col_schema = meta.get("columns_schema")
            if (
                not isinstance(col_schema, list)
                and has_sheets
                and len(sheet_names) == 1
                and isinstance(meta.get("sheets"), list)
                and meta["sheets"]
                and isinstance(meta["sheets"][0], dict)
            ):
                col_schema = meta["sheets"][0].get("columns_schema")
            if not has_sheets or len(sheet_names) == 1:
                if isinstance(col_schema, list) and col_schema:
                    cols = [
                        f"{c.get('name')}:{c.get('type')}"
                        for c in col_schema[:20]
                        if isinstance(c, dict)
                    ]
                    if cols:
                        parts.append("cols=[" + ", ".join(cols) + "]")
                elif isinstance(meta.get("columns_preview"), list) and meta["columns_preview"]:
                    parts.append("cols=" + str(meta["columns_preview"][:20]))
        lines.append(" | ".join(parts))
    text = "\n".join(lines)
    return text[:_MAX_ATTACHMENTS_PROMPT_CHARS]


async def operations_agent(
    state: AgentState, ctx: RuntimeContext, runtime: EngineRuntime
) -> AsyncIterator[AgentEvent]:
    clear_conversion_analysis_for_new_turn(state)
    # Layer 2：前置高置信度提示词注入与内部架构探测拦截（0 LLM Token、0 闪烁）
    blocked_rule = detect_prompt_injection(_last_user_text(state))
    if blocked_rule is not None:
        logger.warning(
            "prompt_guard_blocked rule=%s session_id=%s trace_id=%s",
            blocked_rule,
            ctx.session_id,
            ctx.trace_id,
        )
        apply_final_answer(state, REFUSAL_INTERNAL_INFO)
        yield controlled_text_event(state, ctx.trace_id, ctx.session_id, REFUSAL_INTERNAL_INFO)
        return
    tools = STEP_ALLOWED_TOOLS
    last_text_done: AgentEvent | None = None
    last_usage: dict[str, int] | None = None
    current_date = datetime.now(timezone(timedelta(hours=8))).date().isoformat()
    prompt = runtime.prompts.render(
        "assistant",
        "system",
        current_date=current_date,
        available_tools=[
            t["function"]["name"] for t in runtime.registry.get_openai_tools(ctx, tool_names=tools)
        ],
        skills_catalog_prompt=state.data.get("skills_catalog_prompt", ""),
        memory_context_prompt=state.data.get("memory_context_prompt", ""),
        attachments_context_prompt=_format_attachments_prompt(state),
    )
    async for event in runtime.run_llm_step(
        state,
        ctx,
        system_prompt=prompt,
        node_name="operations_agent",
        allowed_tools=tools,
    ):
        # 真流式透传 TEXT_DELTA；仅暂存 TEXT_DONE，待末尾证据守卫与引用核验后再放行或发替换帧
        if event.type == EventType.TEXT_DONE:
            last_text_done = event
            if isinstance(event.data.get("usage"), dict):
                last_usage = event.data["usage"]
            continue
        yield event
    record_conversion_analysis(state, run_id=ctx.trace_id)
    # 挂起等待人工审批时必须立即返回，严禁追加伪 assistant 消息破坏 OpenAI assistant(tool_calls)->tool 配对
    if state.pending_approval is not None:
        return
    if _stop_before_uncontrolled_fallback(state, runtime):
        state.data["needs_continue"] = False
    if state.data.get("needs_continue"):
        return
    revised = revise_final_answer(state)
    if state.paused_state is not None:
        if revised is not None:
            apply_final_answer(state, revised)
        return
    if revised is None:
        turn_hits = extract_turn_search_hits(state.messages)
        if state.final_answer:
            citation_check = validate_and_remap_citations(state.final_answer, turn_hits)
            if citation_check.invalid_citations:
                state.data["turn_invalid_citations"] = {
                    "run_id": ctx.trace_id,
                    "items": list(citation_check.invalid_citations),
                }
            if citation_check.changed:
                cleaned = citation_check.cleaned_answer
                leak_rule = detect_internal_leak(cleaned)
                if leak_rule is not None:
                    logger.warning(
                        "output_leak_replaced rule=%s session_id=%s trace_id=%s",
                        leak_rule,
                        ctx.session_id,
                        ctx.trace_id,
                    )
                    apply_final_answer(state, REFUSAL_INTERNAL_INFO)
                    yield controlled_text_event(
                        state,
                        ctx.trace_id,
                        ctx.session_id,
                        REFUSAL_INTERNAL_INFO,
                        usage=last_usage,
                        replaced=True,
                    )
                    return
                apply_final_answer(state, cleaned)
                yield controlled_text_event(
                    state,
                    ctx.trace_id,
                    ctx.session_id,
                    cleaned,
                    usage=last_usage,
                    replaced=True,
                )
                return
        leak_rule = detect_internal_leak(state.final_answer)
        if leak_rule is not None:
            logger.warning(
                "output_leak_replaced rule=%s session_id=%s trace_id=%s",
                leak_rule,
                ctx.session_id,
                ctx.trace_id,
            )
            apply_final_answer(state, REFUSAL_INTERNAL_INFO)
            yield controlled_text_event(
                state,
                ctx.trace_id,
                ctx.session_id,
                REFUSAL_INTERNAL_INFO,
                usage=last_usage,
                replaced=True,
            )
            return
        if last_text_done is not None:
            yield last_text_done
        return
    apply_final_answer(state, revised)
    yield controlled_text_event(
        state,
        ctx.trace_id,
        ctx.session_id,
        revised,
        usage=last_usage,
        replaced=True,
    )


def _last_user_text(state: AgentState) -> str:
    for message in reversed(state.messages):
        if message.get("role") == "user":
            return str(message.get("content", "")).strip()
    return ""


def _stop_before_uncontrolled_fallback(state: AgentState, runtime: EngineRuntime) -> bool:
    """步数用尽时在业务节点收口，避免引擎熔断总结直接发布模型原文。"""
    return (
        state.data.get("needs_continue") is True
        and state.step_count >= runtime.max_steps
        and requires_evidence(_last_user_text(state))
    )


def build_operations_graph() -> CompiledGraph:
    graph = StateGraph(name="operations_assistant")
    graph.add_node(
        "operations_agent",
        operations_agent,
        allowed_tools=GRAPH_ALLOWED_TOOLS,
    )
    graph.set_entry_point("operations_agent")
    graph.add_conditional_edges(
        "operations_agent",
        lambda state, ctx: "continue" if state.data.get("needs_continue") else "done",
        path_map={"continue": "operations_agent", "done": END},
    )
    return graph.compile()
