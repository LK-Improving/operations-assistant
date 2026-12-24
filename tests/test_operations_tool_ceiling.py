from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from core.context import AgentState, RuntimeContext
from core.engine import END, CompiledGraph, EngineRuntime, GraphEngine, StateGraph
from core.events import AgentEvent, EventType
from core.llm import LLMClient, LLMResponse, LLMStreamChunk, ToolCallRequest
from core.prompts import PromptManager
from core.registry import ToolRegistry
from domain.graphs.operations import GRAPH_ALLOWED_TOOLS, STEP_ALLOWED_TOOLS, build_operations_graph
from domain.tools.metrics import register_metrics_tools
from tests.metrics_helpers import create_seeded_metrics_service

_PROMPTS = Path(__file__).resolve().parents[1] / "domain" / "prompts"


def _registry(metrics_service) -> tuple[ToolRegistry, list[str]]:
    registry = ToolRegistry()
    calls: list[str] = []
    register_metrics_tools(registry, metrics_service)

    @registry.register_tool(roles=["guest", "user", "admin"])
    def export_metrics() -> str:
        calls.append("export_metrics")
        return "leaked"

    return registry, calls


def _engine(graph: CompiledGraph, registry: ToolRegistry) -> tuple[GraphEngine, list[list[str]]]:
    visible: list[list[str]] = []

    async def mock(messages, tools):
        visible.append([] if tools is None else [item["function"]["name"] for item in tools])
        calls = []
        if not any(message.get("role") == "tool" for message in messages):
            calls = [
                ToolCallRequest(
                    id="metrics-1",
                    name="get_metrics",
                    arguments_raw='{"day":"昨天"}',
                    arguments={"day": "昨天"},
                ),
                ToolCallRequest(
                    id="export-1",
                    name="export_metrics",
                    arguments_raw="{}",
                    arguments={},
                ),
            ]
        yield LLMStreamChunk(
            type="done",
            response=LLMResponse(
                content="" if calls else "指标已核对",
                tool_calls=calls,
                finish_reason="tool_calls" if calls else "stop",
            ),
        )

    engine = GraphEngine(
        graph,
        llm=LLMClient(mock_mode=True, mock_handler=mock),
        registry=registry,
        prompts=PromptManager(_PROMPTS),
    )
    return engine, visible


def _ceiling_graph() -> CompiledGraph:
    graph = StateGraph(name="operations_assistant")
    graph.add_node(
        "operations_agent",
        _bare_step,
        allowed_tools=build_operations_graph().node_tools["operations_agent"],
    )
    graph.set_entry_point("operations_agent")
    graph.add_conditional_edges(
        "operations_agent",
        lambda state, _ctx: "continue" if state.data.get("needs_continue") else "done",
        path_map={"continue": "operations_agent", "done": END},
    )
    return graph.compile()


async def _bare_step(
    state: AgentState, ctx: RuntimeContext, runtime: EngineRuntime
) -> AsyncIterator[AgentEvent]:
    async for event in runtime.run_llm_step(state, ctx, system_prompt="test", node_name="operations_agent"):
        yield event


async def _run(
    tmp_path: Path,
    graph: CompiledGraph,
) -> tuple[AgentState, list[AgentEvent], list[str], list[list[str]]]:
    db_url = f"sqlite+aiosqlite:///{(tmp_path / f'ceil_{id(graph)}.db').as_posix()}"
    db, metrics_svc = await create_seeded_metrics_service(db_url)
    try:
        registry, calls = _registry(metrics_svc)
        engine, visible = _engine(graph, registry)
        state = AgentState()
        events = [
            event
            async for event in engine.astream(
                state,
                RuntimeContext(tenant_id="tenant-a"),
                "查询昨天的运营指标",
            )
        ]
        return state, events, calls, visible
    finally:
        await db.dispose()


def _assert_metrics_only(state: AgentState, events: list[AgentEvent], calls: list[str], visible: list[list[str]]) -> None:
    assert calls == []
    assert visible and all(names == ["get_metrics", "get_channel_metrics"] for names in visible)
    results = [event.data for event in events if event.type == EventType.TOOL_RESULT]
    assert [(item["tool_name"], item["error_code"]) for item in results] == [
        ("get_metrics", None),
        ("export_metrics", "TOOL_NOT_ALLOWED"),
    ]
    payload = json.loads(results[0]["result"])
    assert payload["day"] == "昨天" and payload["gmv_yuan"] == 118500
    assert [message["name"] for message in state.messages if message["role"] == "tool"] == [
        "get_metrics",
        "export_metrics",
    ]
    assert events[-1].type == EventType.RUN_END
    assert events[-1].data["status"] == "completed"


# 强制 `GRAPH_ALLOWED_TOOLS` 含指标、核心业务库查询、知识库、临时表格与需审批复盘报告发布工具
def test_operations_agent_declares_metrics_ceiling() -> None:
    assert GRAPH_ALLOWED_TOOLS == (
        "get_metrics",
        "get_channel_metrics",
        "query_business_db",
        "search_knowledge_base",
        "inspect_table",
        "query_table",
        "publish_operations_report",
    )
    assert STEP_ALLOWED_TOOLS == GRAPH_ALLOWED_TOOLS
    assert STEP_ALLOWED_TOOLS is not GRAPH_ALLOWED_TOOLS
    assert build_operations_graph().node_tools["operations_agent"] == GRAPH_ALLOWED_TOOLS


@pytest.mark.asyncio
async def test_graph_ceiling_blocks_unlisted_tool(tmp_path: Path) -> None:
    state, events, calls, visible = await _run(tmp_path, build_operations_graph())
    _assert_metrics_only(state, events, calls, visible)


@pytest.mark.asyncio
async def test_graph_ceiling_holds_when_step_omits_allowlist(tmp_path: Path) -> None:
    state, events, calls, visible = await _run(tmp_path, _ceiling_graph())
    _assert_metrics_only(state, events, calls, visible)
