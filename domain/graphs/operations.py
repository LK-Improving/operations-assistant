from __future__ import annotations

from collections.abc import AsyncIterator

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

# 两层各自声明。当前取值相同，但是独立对象，修改一层不会自动放大另一层。
GRAPH_ALLOWED_TOOLS = tuple(["get_metrics", "get_channel_metrics"])
STEP_ALLOWED_TOOLS = tuple(["get_metrics", "get_channel_metrics"])


async def operations_agent(
    state: AgentState, ctx: RuntimeContext, runtime: EngineRuntime
) -> AsyncIterator[AgentEvent]:
    clear_conversion_analysis_for_new_turn(state)
    tools = STEP_ALLOWED_TOOLS
    guarded_text: list[AgentEvent] = []
    prompt = runtime.prompts.render(
        "assistant",
        "system",
        available_tools=[
            t["function"]["name"] for t in runtime.registry.get_openai_tools(ctx, tool_names=tools)
        ],
        skills_catalog_prompt=state.data.get("skills_catalog_prompt", ""),
        memory_context_prompt=state.data.get("memory_context_prompt", ""),
    )
    async for event in runtime.run_llm_step(
        state,
        ctx,
        system_prompt=prompt,
        node_name="operations_agent",
        allowed_tools=tools,
    ):
        if event.type in {EventType.TEXT_DELTA, EventType.TEXT_DONE}:
            guarded_text.append(event)
            continue
        yield event
    record_conversion_analysis(state)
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
        for event in guarded_text:
            yield event
        return
    apply_final_answer(state, revised)
    yield controlled_text_event(state, ctx.trace_id, ctx.session_id, revised)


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
