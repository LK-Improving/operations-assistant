from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from core.context import AgentState, RuntimeContext
from core.engine import GraphEngine
from core.events import EventType
from core.llm import LLMClient, LLMResponse, LLMStreamChunk, ToolCallRequest
from core.prompts import PromptManager
from core.registry import ToolRegistry
from domain.analysis.conversion import analyze_channel_conversion
from domain.analysis.evidence import NO_EVIDENCE, trusted_answer
from domain.graphs.operations import build_operations_graph
from domain.tools.metrics import get_channel_metrics, get_metrics

_PROMPTS = Path(__file__).resolve().parents[1] / "domain" / "prompts"


def _call(name: str, arguments: dict[str, str], call_id: str) -> LLMResponse:
    return LLMResponse(
        content="",
        tool_calls=[
            ToolCallRequest(
                id=call_id,
                name=name,
                arguments=arguments,
                arguments_raw=json.dumps(arguments, ensure_ascii=False),
            )
        ],
        finish_reason="tool_calls",
        model="scripted-llm",
    )


def _text(content: str) -> LLMResponse:
    return LLMResponse(content=content, finish_reason="stop", model="scripted-llm")


class ScriptedLLMClient(LLMClient):
    """按队列回放流式响应。不读用户关键词，也不创建 AsyncOpenAI 客户端。"""

    def __init__(
        self,
        responses: list[LLMResponse],
        *,
        cancel_event: asyncio.Event | None = None,
    ) -> None:
        super().__init__(mock_mode=False, api_key="", model="scripted-llm")
        self._responses = list(responses)
        self._cancel_event = cancel_event
        self.requests: list[tuple[list[dict], list[dict] | None]] = []

    async def astream_chat(self, messages, tools=None, **kwargs):
        del kwargs
        self.requests.append((messages, tools))
        if tools is None:
            response = _text("渠道结构变化导致今天转化率下降。")
        else:
            response = self._responses.pop(0)
        if response.tool_calls:
            yield LLMStreamChunk(type="done", response=response)
            return
        if self._cancel_event is not None:
            self._cancel_event.set()
        async for chunk in LLMClient.stream_text_chunks(response.content, delay=0, model=self.model):
            yield chunk


def _registry(*extra) -> ToolRegistry:
    registry = ToolRegistry()
    registry.register_tool(get_metrics, roles=["guest", "user", "admin"])
    registry.register_tool(get_channel_metrics, roles=["guest", "user", "admin"])
    for func in extra:
        registry.register_tool(func, roles=["guest", "user", "admin"])
    return registry


def _engine(llm: ScriptedLLMClient, registry: ToolRegistry, *, max_steps: int = 8) -> GraphEngine:
    return GraphEngine(
        build_operations_graph(),
        llm=llm,
        registry=registry,
        prompts=PromptManager(_PROMPTS),
        max_steps=max_steps,
        fallback_prompt_name="assistant",
    )


async def _run(
    responses: list[LLMResponse],
    *,
    max_steps: int = 8,
    registry: ToolRegistry | None = None,
    text: str = "为什么今天转化率下降？",
    cancel_event: asyncio.Event | None = None,
) -> tuple[AgentState, list, ScriptedLLMClient]:
    llm = ScriptedLLMClient(responses, cancel_event=cancel_event)
    engine = _engine(llm, registry or _registry(), max_steps=max_steps)
    state = AgentState()
    events = [
        event
        async for event in engine.astream(
            state, RuntimeContext(), text, cancel_event=cancel_event
        )
    ]
    return state, events, llm


def _tool_payloads(state: AgentState) -> list[tuple[str, dict]]:
    payloads = []
    for message in state.messages:
        if message.get("role") != "tool":
            continue
        payloads.append((message["name"], json.loads(message["content"])))
    return payloads


def _names(tools: list[dict] | None) -> list[str] | None:
    if tools is None:
        return None
    return [item["function"]["name"] for item in tools]


@pytest.mark.asyncio
async def test_scripted_model_runs_metrics_then_channels_through_engine() -> None:
    state, events, llm = await _run(
        [
            _call("get_metrics", {"day": "今天"}, "m1"),
            _call("get_channel_metrics", {"day": "今天"}, "c1"),
            _call("get_channel_metrics", {"day": "昨天"}, "c2"),
            _text("模型只负责最后一段说明。"),
        ]
    )

    assert llm.mock_mode is False
    assert llm._mock_handler is None
    assert [event.type for event in events if event.type == EventType.TOOL_RESULT]
    assert [name for name, _payload in _tool_payloads(state)] == [
        "get_metrics",
        "get_channel_metrics",
        "get_channel_metrics",
    ]
    metrics, today, yesterday = _tool_payloads(state)
    assert metrics[1]["day"] == "今天" and metrics[1]["gmv_yuan"] == 121500
    assert today[1]["day"] == "今天" and yesterday[1]["day"] == "昨天"
    assert sum(item["visitors"] for item in today[1]["channels"]) == metrics[1]["visitors"]

    first_tools = _names(llm.requests[0][1])
    assert first_tools == ["get_metrics", "get_channel_metrics"]
    assert all(_names(tools) == first_tools for _messages, tools in llm.requests)
    second_messages = llm.requests[1][0]
    third_messages = llm.requests[2][0]
    assert [item.get("name") for item in second_messages if item.get("role") == "tool"] == ["get_metrics"]
    assert json.loads(next(item["content"] for item in second_messages if item.get("role") == "tool"))["day"] == "今天"
    assert [item.get("name") for item in third_messages if item.get("role") == "tool"] == [
        "get_metrics",
        "get_channel_metrics",
    ]

    stored = state.data["conversion_analysis"]
    expected = analyze_channel_conversion(today[1], yesterday[1])
    assert stored["status"] == "ok"
    assert stored["current_day"] == "今天" and stored["baseline_day"] == "昨天"
    assert stored["overall_change"] == expected.overall_change
    assert stored["mix_effect"] == expected.mix_effect
    assert stored["rate_effect"] == expected.rate_effect
    assert stored["interaction"] == expected.interaction
    assert "模型只负责最后一段说明" not in state.final_answer
    assert "流量占比效应负0.5个百分点" in state.final_answer
    assert state.final_answer.count("```") == 2
    assert _client_text(events) == state.final_answer


@pytest.mark.asyncio
async def test_direct_answer_does_not_create_conversion_analysis() -> None:
    state, events, llm = await _run([_text("我判断是广告流量变差了。")])

    assert len(llm.requests) == 1
    assert not any(event.type == EventType.TOOL_RESULT for event in events)
    assert not any(message.get("role") == "tool" for message in state.messages)
    assert "conversion_analysis" not in state.data
    assert state.final_answer == NO_EVIDENCE
    assert "广告" not in _client_text(events)
    assert _client_text(events) == state.final_answer


@pytest.mark.asyncio
async def test_partial_channel_calls_do_not_create_success_analysis() -> None:
    state, events, llm = await _run(
        [
            _call("get_metrics", {"day": "今天"}, "m1"),
            _call("get_channel_metrics", {"day": "今天"}, "c1"),
            _text("只拿到今天的渠道，先不分解。"),
        ]
    )

    assert [name for name, _payload in _tool_payloads(state)] == ["get_metrics", "get_channel_metrics"]
    assert json.loads(
        next(item["content"] for item in llm.requests[2][0] if item.get("role") == "tool" and item.get("name") == "get_channel_metrics")
    )["day"] == "今天"
    assert "conversion_analysis" not in state.data
    assert "证据不足" in state.final_answer
    assert "流量占比效应负" not in state.final_answer
    assert "先不分解" not in _client_text(events)
    assert _client_text(events) == state.final_answer


@pytest.mark.asyncio
async def test_wrong_contribution_numbers_are_replaced() -> None:
    state, events, _llm = await _run(
        [
            _call("get_metrics", {"day": "今天"}, "m1"),
            _call("get_channel_metrics", {"day": "今天"}, "c1"),
            _call("get_channel_metrics", {"day": "昨天"}, "c2"),
            _text("流量占比效应负9个百分点，交叉项正9个百分点。"),
        ]
    )

    assert state.data["conversion_analysis"]["status"] == "ok"
    assert "负9" not in state.final_answer
    assert "流量占比效应负0.5个百分点" in state.final_answer
    assert "负9" not in _client_text(events)
    assert _client_text(events) == state.final_answer


@pytest.mark.asyncio
async def test_matching_model_answer_is_kept() -> None:
    probe, _events, _llm = await _run(
        [
            _call("get_metrics", {"day": "今天"}, "m1"),
            _call("get_channel_metrics", {"day": "今天"}, "c1"),
            _call("get_channel_metrics", {"day": "昨天"}, "c2"),
            _text("占位"),
        ]
    )
    expected = trusted_answer(probe.messages)
    assert expected is not None
    state, events, _llm = await _run(
        [
            _call("get_metrics", {"day": "今天"}, "m1"),
            _call("get_channel_metrics", {"day": "今天"}, "c1"),
            _call("get_channel_metrics", {"day": "昨天"}, "c2"),
            _text(expected),
        ]
    )

    assert state.final_answer == expected
    assert _client_text(events) == expected


@pytest.mark.asyncio
async def test_yesterday_attribution_does_not_invent_channel_effects() -> None:
    state, events, _llm = await _run(
        [
            _call("get_metrics", {"day": "昨天"}, "m1"),
            _text("昨天流量占比效应负2个百分点。"),
        ],
        text="昨天为什么转化率下降？",
    )

    assert "数据未显示下降" in state.final_answer
    assert "负2" not in state.final_answer
    assert "流量占比效应" not in state.final_answer
    assert "conversion_analysis" not in state.data
    assert _client_text(events) == state.final_answer


@pytest.mark.asyncio
async def test_greeting_is_not_forced_through_tools() -> None:
    state, events, llm = await _run([_text("你好，我是运营助手。")], text="你好")

    assert llm.requests and _names(llm.requests[0][1]) == ["get_metrics", "get_channel_metrics"]
    assert not any(event.type == EventType.TOOL_RESULT for event in events)
    assert state.final_answer == "你好，我是运营助手。"
    assert "conversion_analysis" not in state.data
    assert _client_text(events) == state.final_answer


def _client_text(events: list) -> str:
    deltas = "".join(
        event.data.get("delta", "") for event in events if event.type == EventType.TEXT_DELTA
    )
    dones = [
        event.data.get("content", "") for event in events if event.type == EventType.TEXT_DONE
    ]
    if deltas:
        assert dones == [deltas]
        return deltas
    assert dones == [dones[0]]
    return dones[0]


@pytest.mark.asyncio
async def test_allowlist_blocks_tool_outside_graph_and_step() -> None:
    calls: list[str] = []

    def export_metrics() -> str:
        calls.append("export_metrics")
        return "leaked"

    state, events, llm = await _run(
        [
            _call("export_metrics", {}, "x1"),
            _text("外部工具没有执行。"),
        ],
        registry=_registry(export_metrics),
    )

    assert calls == []
    assert _names(llm.requests[0][1]) == ["get_metrics", "get_channel_metrics"]
    denied = next(event.data for event in events if event.type == EventType.TOOL_RESULT)
    assert denied["tool_name"] == "export_metrics"
    assert denied["error_code"] == "TOOL_NOT_ALLOWED"
    assert "conversion_analysis" not in state.data


@pytest.mark.asyncio
async def test_max_steps_does_not_publish_fallback_conclusion() -> None:
    state, events, llm = await _run(
        [
            _call("get_metrics", {"day": "今天"}, "m1"),
            _call("get_metrics", {"day": "今天"}, "m2"),
            _text("渠道结构变化导致今天转化率下降。"),
        ],
        max_steps=2,
    )

    assert EventType.MAX_STEPS_FALLBACK not in {event.type for event in events}
    assert all(tools is not None for _messages, tools in llm.requests)
    assert len(llm.requests) == 2
    assert "渠道结构变化" not in state.final_answer
    assert "证据不足" in state.final_answer
    assert "渠道结构变化" not in _client_text(events)
    assert _client_text(events) == state.final_answer
    assert events[-1].data["status"] == "completed"


@pytest.mark.asyncio
async def test_numberless_attribution_without_tools_is_withheld() -> None:
    state, events, _llm = await _run([_text("是渠道结构变化导致的。")])

    assert state.final_answer == NO_EVIDENCE
    assert "渠道结构" not in _client_text(events)
    assert _client_text(events) == state.final_answer
    assert "conversion_analysis" not in state.data


@pytest.mark.asyncio
async def test_cancel_during_model_text_does_not_publish_partial() -> None:
    cancel = asyncio.Event()
    state, events, _llm = await _run(
        [_text("渠道结构变化导致转化率下降。")],
        cancel_event=cancel,
    )

    visible = " ".join(str(event.data) for event in events)
    assert "渠道结构" not in visible
    assert state.final_answer == NO_EVIDENCE
    assert state.paused_state is not None
    assert state.paused_state.partial_text == NO_EVIDENCE
    paused = next(event for event in events if event.type == EventType.RUN_PAUSED)
    assert paused.data["partial_text"] == NO_EVIDENCE
    assert events[-1].data["final_answer"] == NO_EVIDENCE
