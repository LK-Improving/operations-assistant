from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest

from config.settings import Settings
from core.context import AgentState
from core.llm import LLMClient, LLMResponse, LLMStreamChunk, ToolCallRequest
from core.observability import LocalLogExporter, TraceSpan
from domain.operations_view import project_turn_operations
from server.app import create_app
from server.usage import RunUsageTracker, UsageTrackingSpanExporter
from tests.metrics_helpers import create_seeded_metrics_service


def _parse_sse(body: str) -> list[tuple[str, dict[str, Any]]]:
    frames: list[tuple[str, dict[str, Any]]] = []
    for block in body.split("\n\n"):
        event_name = "message"
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("event:"):
                event_name = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                data_lines.append(line.split(":", 1)[1].strip())
        if data_lines:
            frames.append((event_name, json.loads("\n".join(data_lines))))
    return frames


def _tool_resp(name: str, args: dict[str, str], call_id: str, usage: dict[str, int]) -> LLMResponse:
    return LLMResponse(
        content="",
        tool_calls=[
            ToolCallRequest(
                id=call_id,
                name=name,
                arguments=args,
                arguments_raw=json.dumps(args, ensure_ascii=False),
            )
        ],
        finish_reason="tool_calls",
        usage=usage,
        model="scripted-usage",
    )


def _text_resp(content: str, usage: dict[str, int] | None) -> LLMResponse:
    return LLMResponse(
        content=content,
        finish_reason="stop",
        usage=usage,
        model="scripted-usage",
    )


class _UsageScriptedLLM(LLMClient):
    """按预设队列返回含真实 usage 的流式响应，支持在指定步数后模拟暂停/断流。"""

    def __init__(
        self,
        responses: list[LLMResponse],
        *,
        on_step: Callable[[int], None] | None = None,
        delay_text: float = 0.0,
    ) -> None:
        super().__init__(mock_mode=False, api_key="", model="scripted-usage")
        self._responses = list(responses)
        self._on_step = on_step
        self._delay_text = delay_text
        self.calls = 0

    async def astream_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        **kwargs: object,
    ) -> AsyncIterator[LLMStreamChunk]:
        del messages, tools, kwargs
        self.calls += 1
        resp = self._responses.pop(0)
        if self._on_step is not None:
            self._on_step(self.calls)
        if resp.tool_calls:
            yield LLMStreamChunk(type="done", response=resp)
            return
        if self._delay_text > 0:
            yield LLMStreamChunk(type="text_delta", delta=resp.content[:2])
            await asyncio.sleep(self._delay_text)
        else:
            yield LLMStreamChunk(type="text_delta", delta=resp.content)
        yield LLMStreamChunk(type="done", response=resp)


@asynccontextmanager
async def _client(
    settings: Settings,
    token: str,
    db_url: str,
    **app_kwargs: object,
) -> AsyncIterator[tuple[Any, httpx.AsyncClient]]:
    db, metrics_svc = await create_seeded_metrics_service(db_url)
    app = create_app(
        settings,
        metrics_service=metrics_svc,
        auto_create_tables=True,
        **app_kwargs,  # type: ignore[arg-type]
    )
    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://test",
                headers={"Authorization": f"Bearer {token}"},
            ) as client,
        ):
            yield app, client
    finally:
        await db.dispose()


def test_project_turn_operations_rejects_mismatched_run_id() -> None:
    state = AgentState()
    state.add_user_message("为什么今天转化率下降？")
    state.data["conversion_analysis"] = {
        "status": "ok",
        "source": "PostgreSQL",
        "current_day": "今天",
        "baseline_day": "昨天",
        "overall_change": -0.005,
        "mix_effect": -0.005,
        "rate_effect": -0.0033333,
        "interaction": 0.0033333,
        "run_id": "tr_old",
    }

    stale_view = project_turn_operations(state, run_id="tr_new")
    assert stale_view.conversion.status == "insufficient"
    assert stale_view.conversion.mix_effect is None

    matched_view = project_turn_operations(state, run_id="tr_old")
    assert matched_view.conversion.status == "ok"
    assert matched_view.conversion.mix_effect_label == "负0.5个百分点"

    # 新一轮普通问候语即使残留了 matching run_id 也不输出转化分解
    state.add_user_message("你好")
    greeting_view = project_turn_operations(state, run_id="tr_old")
    assert greeting_view.metrics == []
    assert greeting_view.conversion.status == "not_requested"


def test_usage_tracker_sync_accumulation_and_eviction() -> None:
    tracker = RunUsageTracker(max_entries=2)
    exporter = UsageTrackingSpanExporter(LocalLogExporter(), tracker)

    exporter.export_span(
        TraceSpan(
            trace_id="tr_1",
            name="llm:step1",
            kind="llm",
            attributes={"usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}},
        )
    )
    exporter.export_span(
        TraceSpan(
            trace_id="tr_1",
            name="llm:step2",
            kind="llm",
            attributes={"usage": {"prompt_tokens": 150, "completion_tokens": 30, "total_tokens": 180}},
        )
    )
    # 非 llm span 或异常 usage 不污染累计结果
    exporter.export_span(
        TraceSpan(trace_id="tr_1", name="tool:get_metrics", kind="tool", attributes={"usage": {"total_tokens": 999}})
    )
    exporter.export_span(
        TraceSpan(trace_id="tr_1", name="llm:empty", kind="llm", attributes={"usage": {"total_tokens": 0}})
    )
    exporter.export_span(
        TraceSpan(trace_id="tr_1", name="llm:bool", kind="llm", attributes={"usage": {"prompt_tokens": True, "total_tokens": False}})
    )

    assert tracker.pop("tr_1") == {
        "prompt_tokens": 250,
        "completion_tokens": 50,
        "total_tokens": 300,
        "llm_calls": 2,
    }
    assert tracker.pop("tr_1") is None

    # 淘汰最旧条目防止未清理泄漏
    tracker.record("tr_a", {"prompt_tokens": 10, "completion_tokens": 1, "total_tokens": 11})
    tracker.record("tr_b", {"prompt_tokens": 20, "completion_tokens": 2, "total_tokens": 22})
    tracker.record("tr_c", {"prompt_tokens": 30, "completion_tokens": 3, "total_tokens": 33})
    assert tracker.tracked_count() == 2
    assert tracker.pop("tr_a") is None
    assert tracker.pop("tr_b") is not None
    assert tracker.pop("tr_c") is not None


@pytest.mark.asyncio
async def test_sse_and_sync_isolate_turns_and_keep_deltas(
    jwt_settings: Settings,
    sign_token: Callable[..., str],
    tmp_path: Path,
) -> None:
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'turn_iso.db').as_posix()}"
    async with _client(jwt_settings, sign_token(), db_url, mock_mode=True) as (app, client):
        # Turn 1: SSE 查询昨天指标
        r1 = await client.post(
            "/api/v1/chat",
            json={"session_id": "turn-iso-sse", "message": "昨天的运营数据怎么样？"},
        )
        assert r1.status_code == 200
        frames1 = _parse_sse(r1.text)
        assert frames1[-1][0] == "run_end"
        run_start1 = next(d for n, d in frames1 if n == "run_start")
        ops1 = next(d for n, d in frames1 if n == "operations")
        run_end1 = frames1[-1][1]

        assert ops1["scope"] == "turn"
        assert ops1["run_id"] == run_start1["trace_id"] == ops1["trace_id"] == run_end1["trace_id"]
        assert ops1["session_id"] == "turn-iso-sse"
        assert len(ops1["data"]["metrics"]) == 1
        m1 = ops1["data"]["metrics"][0]
        assert m1["day"] == "昨天"
        assert m1["previous_day"] == "前天"
        assert m1["gmv_change_pct"] == 8.15
        assert m1["conversion_change_pp"] == 0.04
        # Mock 无真实 usage，不造假
        assert "usage" not in run_end1["data"]

        # Turn 2: 同会话仅发送「你好」-> 单轮 operations 必须为空
        r2 = await client.post(
            "/api/v1/chat",
            json={"session_id": "turn-iso-sse", "message": "你好"},
        )
        assert r2.status_code == 200
        frames2 = _parse_sse(r2.text)
        run_start2 = next(d for n, d in frames2 if n == "run_start")
        ops2 = next(d for n, d in frames2 if n == "operations")
        assert ops2["scope"] == "turn"
        assert ops2["run_id"] == run_start2["trace_id"]
        assert ops2["run_id"] != ops1["run_id"]
        assert ops2["data"]["metrics"] == []
        assert ops2["data"]["conversion"]["status"] == "not_requested"

        # 会话级 GET /operations 仍保留第 1 轮指标与环比
        sess_ops = await client.get("/api/v1/sessions/turn-iso-sse/operations")
        assert sess_ops.status_code == 200
        assert [m["day"] for m in sess_ops.json()["metrics"]] == ["昨天"]
        assert sess_ops.json()["metrics"][0]["gmv_change_pct"] == 8.15

        # Turn 3: 同会话追问「那今天呢？」-> 单轮仅含今天，会话级含昨天+今天
        r3 = await client.post(
            "/api/v1/chat",
            json={"session_id": "turn-iso-sse", "message": "那今天呢？"},
        )
        assert r3.status_code == 200
        ops3 = next(d for n, d in _parse_sse(r3.text) if n == "operations")
        assert [m["day"] for m in ops3["data"]["metrics"]] == ["今天"]
        assert ops3["data"]["metrics"][0]["previous_day"] == "昨天"
        assert ops3["data"]["metrics"][0]["gmv_change_pct"] == 5.32
        assert ops3["data"]["metrics"][0]["conversion_change_pp"] == -0.5

        sess_ops3 = await client.get("/api/v1/sessions/turn-iso-sse/operations")
        assert [m["day"] for m in sess_ops3.json()["metrics"]] == ["昨天", "今天"]

        # 同步接口保留 operations 为会话级，新增 turn_operations 为单轮级
        s1 = await client.post(
            "/api/v1/chat/sync",
            json={"session_id": "turn-iso-sync", "message": "昨天的运营数据怎么样？"},
        )
        assert s1.status_code == 200
        assert [m["day"] for m in s1.json()["operations"]["metrics"]] == ["昨天"]
        assert [m["day"] for m in s1.json()["turn_operations"]["metrics"]] == ["昨天"]
        assert s1.json()["usage"] is None

        s2 = await client.post(
            "/api/v1/chat/sync",
            json={"session_id": "turn-iso-sync", "message": "你好"},
        )
        assert s2.status_code == 200
        assert [m["day"] for m in s2.json()["operations"]["metrics"]] == ["昨天"]
        assert s2.json()["turn_operations"]["metrics"] == []
        assert s2.json()["turn_operations"]["conversion"]["status"] == "not_requested"
        assert app.state.container.usage_tracker.tracked_count() == 0


@pytest.mark.asyncio
async def test_multistep_usage_accumulates_and_controlled_text_keeps_usage(
    jwt_settings: Settings,
    sign_token: Callable[..., str],
    tmp_path: Path,
) -> None:
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'usage_multi.db').as_posix()}"
    llm = _UsageScriptedLLM(
        [
            # Turn 1 (2 steps, 文本被 revise_final_answer 替换)
            _tool_resp(
                "get_metrics",
                {"day": "昨天"},
                "tc_m1",
                {"prompt_tokens": 400, "completion_tokens": 25, "total_tokens": 425},
            ),
            _text_resp(
                "不合规的模型原始文案 99999",
                {"prompt_tokens": 550, "completion_tokens": 60, "total_tokens": 610},
            ),
            # Turn 2 (同会话 1 步纯文本，验证 trace_id 不串台)
            _text_resp(
                "你好！请问想查询哪项运营指标？",
                {"prompt_tokens": 1000, "completion_tokens": 92, "total_tokens": 1092},
            ),
        ]
    )
    async with _client(jwt_settings, sign_token(), db_url, mock_mode=False, llm_client=llm) as (
        app,
        client,
    ):
        r1 = await client.post(
            "/api/v1/chat",
            json={"session_id": "usage-sess", "message": "昨天的运营数据怎么样？"},
        )
        assert r1.status_code == 200
        frames1 = _parse_sse(r1.text)
        text_done1 = next(d for n, d in frames1 if n == "text_done")
        run_end1 = frames1[-1][1]
        assert "118500" in text_done1["data"]["content"]
        assert text_done1["data"]["usage"] == {
            "prompt_tokens": 550,
            "completion_tokens": 60,
            "total_tokens": 610,
        }
        assert run_end1["data"]["usage"] == {
            "prompt_tokens": 950,
            "completion_tokens": 85,
            "total_tokens": 1035,
            "llm_calls": 2,
        }
        assert app.state.container.usage_tracker.tracked_count() == 0

        r2 = await client.post(
            "/api/v1/chat",
            json={"session_id": "usage-sess", "message": "你好"},
        )
        assert r2.status_code == 200
        frames2 = _parse_sse(r2.text)
        run_end2 = frames2[-1][1]
        assert run_end2["trace_id"] != run_end1["trace_id"]
        assert run_end2["data"]["usage"] == {
            "prompt_tokens": 1000,
            "completion_tokens": 92,
            "total_tokens": 1092,
            "llm_calls": 1,
        }
        assert app.state.container.usage_tracker.tracked_count() == 0


@pytest.mark.asyncio
async def test_three_step_conversion_sync_usage_and_cancel_cleanup(
    jwt_settings: Settings,
    sign_token: Callable[..., str],
    tmp_path: Path,
) -> None:
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'usage_3step.db').as_posix()}"
    llm = _UsageScriptedLLM(
        [
            _tool_resp(
                "get_metrics",
                {"day": "今天"},
                "tc_m_today",
                {"prompt_tokens": 300, "completion_tokens": 20, "total_tokens": 320},
            ),
            _tool_resp(
                "get_channel_metrics",
                {"day": "今天"},
                "tc_c_today",
                {"prompt_tokens": 420, "completion_tokens": 22, "total_tokens": 442},
            ),
            _tool_resp(
                "get_channel_metrics",
                {"day": "昨天"},
                "tc_c_yday",
                {"prompt_tokens": 580, "completion_tokens": 22, "total_tokens": 602},
            ),
            _text_resp(
                "模型未经校验的归因文案",
                {"prompt_tokens": 700, "completion_tokens": 80, "total_tokens": 780},
            ),
        ]
    )
    async with _client(jwt_settings, sign_token(), db_url, mock_mode=False, llm_client=llm) as (
        app,
        client,
    ):
        resp = await client.post(
            "/api/v1/chat/sync",
            json={"session_id": "usage-3step", "message": "为什么今天转化率下降？"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["usage"] == {
            "prompt_tokens": 2000,
            "completion_tokens": 144,
            "total_tokens": 2144,
            "llm_calls": 4,
        }
        assert body["turn_operations"]["conversion"]["status"] == "ok"
        assert app.state.container.usage_tracker.tracked_count() == 0

    # 验证异常/断流取消场景：Step 1 已写入 usage 后客户端中途取消，finally 仍清理缓存
    cancel_llm = _UsageScriptedLLM(
        [
            _tool_resp(
                "get_metrics",
                {"day": "昨天"},
                "tc_cancel_1",
                {"prompt_tokens": 500, "completion_tokens": 30, "total_tokens": 530},
            ),
            _text_resp(
                "这是一段很长但将被中断的回复",
                {"prompt_tokens": 600, "completion_tokens": 40, "total_tokens": 640},
            ),
        ],
        delay_text=0.5,
    )
    async with _client(
        jwt_settings,
        sign_token(),
        db_url,
        mock_mode=False,
        llm_client=cancel_llm,
    ) as (
        app,
        client,
    ):
        async with client.stream(
            "POST",
            "/api/v1/chat",
            json={"session_id": "cancel-cleanup", "message": "昨天的运营数据怎么样？"},
        ) as stream:
            assert stream.status_code == 200
            async for line in stream.aiter_lines():
                if line.startswith("event: tool_result"):
                    break
        # 关闭流触发 ASGI 取消与 finally 清理
        await asyncio.sleep(0.05)
        assert app.state.container.usage_tracker.tracked_count() == 0
