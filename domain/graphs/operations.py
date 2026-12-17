from __future__ import annotations

from collections.abc import AsyncIterator

from core.context import AgentState, RuntimeContext
from core.engine import END, CompiledGraph, EngineRuntime, StateGraph
from core.events import AgentEvent


async def operations_agent(
    state: AgentState, ctx: RuntimeContext, runtime: EngineRuntime
) -> AsyncIterator[AgentEvent]:
    tools = ["get_metrics"]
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


def build_operations_graph() -> CompiledGraph:
    graph = StateGraph(name="operations_assistant")
    graph.add_node("operations_agent", operations_agent, allowed_tools=["get_metrics"])
    graph.set_entry_point("operations_agent")
    graph.add_conditional_edges(
        "operations_agent",
        lambda state, ctx: "continue" if state.data.get("needs_continue") else "done",
        path_map={"continue": "operations_agent", "done": END},
    )
    return graph.compile()
