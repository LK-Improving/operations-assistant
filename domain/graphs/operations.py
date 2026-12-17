from __future__ import annotations

from collections.abc import AsyncIterator

from core.context import AgentState, RuntimeContext
from core.engine import END, CompiledGraph, EngineRuntime, StateGraph
from core.events import AgentEvent
from domain.analysis.conversion import (
    clear_conversion_analysis_for_new_turn,
    record_conversion_analysis,
)

# 两层各自声明。当前取值相同，但是独立对象，修改一层不会自动放大另一层。
GRAPH_ALLOWED_TOOLS = tuple(["get_metrics", "get_channel_metrics"])
STEP_ALLOWED_TOOLS = tuple(["get_metrics", "get_channel_metrics"])


async def operations_agent(
    state: AgentState, ctx: RuntimeContext, runtime: EngineRuntime
) -> AsyncIterator[AgentEvent]:
    clear_conversion_analysis_for_new_turn(state)
    tools = STEP_ALLOWED_TOOLS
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
        yield event
    record_conversion_analysis(state)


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
