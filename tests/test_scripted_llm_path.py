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
from domain.analysis.conversion import analyze_channel_conversion, format_effect_pp
from domain.analysis.evidence import NO_EVIDENCE, trusted_answer
from domain.graphs.operations import build_operations_graph
from domain.tools.metrics import register_metrics_tools
from tests.metrics_helpers import create_seeded_metrics_service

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
        response = _text("渠道结构变化导致今天转化率下降。") if tools is None else self._responses.pop(0)
        if response.tool_calls:
            yield LLMStreamChunk(type="done", response=response)
            return
        if self._cancel_event is not None:
            self._cancel_event.set()
        async for chunk in LLMClient.stream_text_chunks(response.content, delay=0, model=self.model):
            yield chunk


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
    tmp_path: Path,
    responses: list[LLMResponse],
    *,
    max_steps: int = 8,
    extra_tools: tuple = (),
    text: str = "为什么今天转化率下降？",
    cancel_event: asyncio.Event | None = None,
) -> tuple[AgentState, list, ScriptedLLMClient]:
    db_url = f"sqlite+aiosqlite:///{(tmp_path / f'scripted_{id(responses)}.db').as_posix()}"
    db, metrics_svc = await create_seeded_metrics_service(db_url)
    try:
        reg = ToolRegistry()
        register_metrics_tools(reg, metrics_svc)
        for func in extra_tools:
            reg.register_tool(func, roles=["guest", "user", "admin"])
        llm = ScriptedLLMClient(responses, cancel_event=cancel_event)
        engine = _engine(llm, reg, max_steps=max_steps)
        state = AgentState()
        events = [
            event
            async for event in engine.astream(
                state,
                RuntimeContext(tenant_id="tenant-a"),
                text,
                cancel_event=cancel_event,
            )
        ]
        return state, events, llm
    finally:
        await db.dispose()


def _tool_payloads(state: AgentState) -> list[tuple[str, dict]]:
    return [
        (message["name"], json.loads(message["content"]))
        for message in state.messages
        if message.get("role") == "tool"
    ]


def _names(tools: list[dict] | None) -> list[str] | None:
    if tools is None:
        return None
    return [item["function"]["name"] for item in tools]


@pytest.mark.asyncio
async def test_scripted_model_runs_metrics_then_channels_through_engine(tmp_path: Path) -> None:
    state, events, llm = await _run(
        tmp_path,
        [
            _call("get_metrics", {"day": "今天"}, "m1"),
            _call("get_channel_metrics", {"day": "今天"}, "c1"),
            _call("get_channel_metrics", {"day": "昨天"}, "c2"),
            _text("模型只负责最后一段说明。"),
        ],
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
    assert metrics[1]["day"] == "今天" and metrics[1]["gmv_yuan"] == 124800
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
    assert expected.mix_effect is not None
    assert f"流量占比效应{format_effect_pp(expected.mix_effect)}" in state.final_answer
    assert "```json" not in state.final_answer
    assert _client_text(events) == state.final_answer


@pytest.mark.asyncio
async def test_direct_answer_does_not_create_conversion_analysis(tmp_path: Path) -> None:
    state, events, llm = await _run(tmp_path, [_text("我判断是广告流量变差了。")])

    assert len(llm.requests) == 1
    assert not any(event.type == EventType.TOOL_RESULT for event in events)
    assert not any(message.get("role") == "tool" for message in state.messages)
    assert "conversion_analysis" not in state.data
    assert state.final_answer == NO_EVIDENCE
    assert "广告" not in _client_text(events)
    assert _client_text(events) == state.final_answer


@pytest.mark.asyncio
async def test_partial_channel_calls_do_not_create_success_analysis(tmp_path: Path) -> None:
    state, events, llm = await _run(
        tmp_path,
        [
            _call("get_metrics", {"day": "今天"}, "m1"),
            _call("get_channel_metrics", {"day": "今天"}, "c1"),
            _text("只拿到今天的渠道，先不分解。"),
        ],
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
async def test_wrong_contribution_numbers_are_replaced(tmp_path: Path) -> None:
    state, events, _llm = await _run(
        tmp_path,
        [
            _call("get_metrics", {"day": "今天"}, "m1"),
            _call("get_channel_metrics", {"day": "今天"}, "c1"),
            _call("get_channel_metrics", {"day": "昨天"}, "c2"),
            _text("流量占比效应负9个百分点，交叉项正9个百分点。"),
        ],
    )

    assert state.data["conversion_analysis"]["status"] == "ok"
    mix = state.data["conversion_analysis"]["mix_effect"]
    assert "负9" not in state.final_answer
    assert f"流量占比效应{format_effect_pp(mix)}" in state.final_answer
    assert "负9" not in _client_text(events)
    assert _client_text(events) == state.final_answer


@pytest.mark.asyncio
async def test_matching_model_answer_is_kept(tmp_path: Path) -> None:
    probe, _events, _llm = await _run(
        tmp_path,
        [
            _call("get_metrics", {"day": "今天"}, "m1"),
            _call("get_channel_metrics", {"day": "今天"}, "c1"),
            _call("get_channel_metrics", {"day": "昨天"}, "c2"),
            _text("占位"),
        ],
    )
    expected = trusted_answer(probe.messages)
    assert expected is not None
    state, events, _llm = await _run(
        tmp_path,
        [
            _call("get_metrics", {"day": "今天"}, "m1"),
            _call("get_channel_metrics", {"day": "今天"}, "c1"),
            _call("get_channel_metrics", {"day": "昨天"}, "c2"),
            _text(expected),
        ],
    )

    assert state.final_answer == expected
    assert _client_text(events) == expected


@pytest.mark.asyncio
async def test_yesterday_attribution_does_not_invent_channel_effects(tmp_path: Path) -> None:
    state, events, _llm = await _run(
        tmp_path,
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
async def test_greeting_is_not_forced_through_tools(tmp_path: Path) -> None:
    state, events, llm = await _run(tmp_path, [_text("你好，我是运营助手。")], text="你好")

    assert llm.requests and _names(llm.requests[0][1]) == ["get_metrics", "get_channel_metrics"]
    assert not any(event.type == EventType.TOOL_RESULT for event in events)
    assert state.final_answer == "你好，我是运营助手。"
    assert "conversion_analysis" not in state.data
    assert _client_text(events) == state.final_answer


@pytest.mark.asyncio
async def test_channel_receipt_alone_and_no_hits(tmp_path: Path) -> None:
    state, events, _ = await _run(
        tmp_path, [_call("get_channel_metrics", {"day": "今天"}, "ch"), _text("错误")],
        text="今天各渠道流量是多少？",
    )
    assert "自然流量" in state.final_answer and "15200" in state.final_answer
    assert _client_text(events) == state.final_answer
    state, events, _ = await _run(tmp_path, [_text("退款需复核[S99]。")], text="退款规则？")
    assert _client_text(events) == state.final_answer == "退款需复核。"
    assert state.messages[-1]["content"] == state.final_answer
    assert state.data["turn_invalid_citations"]["items"] == ["S99"]


@pytest.mark.asyncio
async def test_max_steps_preserves_previous_answer() -> None:
    db, svc = await create_seeded_metrics_service("sqlite+aiosqlite:///:memory:")
    try:
        registry = ToolRegistry()
        register_metrics_tools(registry, svc)
        llm = ScriptedLLMClient([_call("get_metrics", {"day": "今天"}, "m")])
        engine = _engine(llm, registry, max_steps=1)
        state = AgentState()
        state.add_user_message("你好")
        state.add_assistant_message(content="您好")
        ctx = RuntimeContext(tenant_id="tenant-a")
        events = [event async for event in engine.astream(state, ctx, "今天GMV")]
        assert state.messages[1]["content"] == "您好"
        assert state.messages[-1]["role"] == "assistant"
        assert state.messages[-1]["content"] == _client_text(events)
        assert "124800" in state.final_answer
    finally:
        await db.dispose()


def _client_text(events: list) -> str:
    deltas = "".join(
        event.data.get("delta", "") for event in events if event.type == EventType.TEXT_DELTA
    )
    done_events = [event for event in events if event.type == EventType.TEXT_DONE]
    dones = [event.data.get("content", "") for event in done_events]
    if done_events and done_events[-1].data.get("replaced"):
        return dones[-1]
    if deltas:
        assert dones == [deltas]
        return deltas
    assert dones == [dones[0]]
    return dones[0]


@pytest.mark.asyncio
async def test_streaming_deltas_emit_before_guard_replacement(tmp_path: Path) -> None:
    state, events, _llm = await _run(
        tmp_path,
        [_text("昨天 GMV 为 999999 元。")],
        text="昨天 GMV 是多少？",
    )
    types = [ev.type for ev in events]
    assert EventType.TEXT_DELTA in types
    assert EventType.TEXT_DONE in types
    first_delta = types.index(EventType.TEXT_DELTA)
    done_idx = types.index(EventType.TEXT_DONE)
    assert first_delta < done_idx
    done_ev = events[done_idx]
    assert done_ev.data.get("replaced") is True
    assert state.final_answer == done_ev.data["content"]
    assert "999999" not in done_ev.data["content"]


@pytest.mark.asyncio
async def test_allowlist_blocks_tool_outside_graph_and_step(tmp_path: Path) -> None:
    calls: list[str] = []

    def export_metrics() -> str:
        calls.append("export_metrics")
        return "leaked"

    state, events, llm = await _run(
        tmp_path,
        [
            _call("export_metrics", {}, "x1"),
            _text("外部工具没有执行。"),
        ],
        extra_tools=(export_metrics,),
    )

    assert calls == []
    assert _names(llm.requests[0][1]) == ["get_metrics", "get_channel_metrics"]
    denied = next(event.data for event in events if event.type == EventType.TOOL_RESULT)
    assert denied["tool_name"] == "export_metrics"
    assert denied["error_code"] == "TOOL_NOT_ALLOWED"
    assert "conversion_analysis" not in state.data


@pytest.mark.asyncio
async def test_max_steps_does_not_publish_fallback_conclusion(tmp_path: Path) -> None:
    state, events, llm = await _run(
        tmp_path,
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
async def test_numberless_attribution_without_tools_is_withheld(tmp_path: Path) -> None:
    state, events, _llm = await _run(tmp_path, [_text("是渠道结构变化导致的。")])

    assert state.final_answer == NO_EVIDENCE
    assert "渠道结构" not in _client_text(events)
    assert _client_text(events) == state.final_answer
    assert "conversion_analysis" not in state.data


@pytest.mark.asyncio
async def test_cancel_during_model_text_does_not_publish_partial(tmp_path: Path) -> None:
    cancel = asyncio.Event()
    state, events, _llm = await _run(
        tmp_path,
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
