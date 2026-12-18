from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

import httpx
import pytest

from config.settings import Settings
from core.context import AgentState
from core.llm import LLMClient, LLMResponse, LLMStreamChunk
from domain.operations_view import project_operations
from server.app import create_app


def test_projection_uses_receipts_not_answer_text() -> None:
    state = AgentState()
    state.add_user_message("为什么今天转化率下降？")
    state.add_tool_message(
        "m",
        "get_metrics",
        json.dumps(
            {
                "source": "本地模拟数据",
                "day": "今天",
                "visitors": 15000,
                "paying_buyers": 675,
                "gmv_yuan": 121500,
                "conversion_pct": 4.5,
            }
        ),
    )
    state.final_answer = "广告导致转化率下降到 1%。"
    state.data["conversion_analysis"] = {
        "status": "ok",
        "source": "本地模拟数据",
        "current_day": "今天",
        "baseline_day": "昨天",
        "overall_change": -0.005,
        "mix_effect": -0.005,
        "rate_effect": 0.0,
        "interaction": 0.0,
    }

    view = project_operations(state)

    assert view.source == "本地模拟数据"
    assert view.metrics[0].visitors == 15000
    assert view.metrics[0].gmv_yuan == 121500
    assert view.conversion.status == "ok"
    assert view.conversion.mix_effect_label == "负0.5个百分点"
    assert "广告" not in view.model_dump_json()
    assert "trace" not in view.model_dump()


def test_why_without_receipts_is_insufficient() -> None:
    state = AgentState()
    state.add_user_message("为什么今天转化率下降？")
    state.final_answer = "因为广告流量变差了。"

    view = project_operations(state)

    assert view.metrics == []
    assert view.conversion.status == "insufficient"
    assert view.conversion.mix_effect is None


class _TextOnlyLLM(LLMClient):
    def __init__(self) -> None:
        super().__init__(mock_mode=False, api_key="", model="scripted")

    async def astream_chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        **kwargs: object,
    ) -> AsyncIterator[LLMStreamChunk]:
        del messages, tools, kwargs
        text = "转化率下降是因为广告投放。"
        yield LLMStreamChunk(type="done", response=LLMResponse(content=text, finish_reason="stop"))


@asynccontextmanager
async def _client(settings: Settings, token: str, **app_kwargs: object) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(settings, auto_create_tables=True, **app_kwargs)  # type: ignore[arg-type]
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers={"Authorization": f"Bearer {token}"},
        ) as client,
    ):
        yield client


def _frames(body: str) -> list[tuple[str, dict]]:
    frames: list[tuple[str, dict]] = []
    for block in body.split("\n\n"):
        event = "message"
        data = ""
        for line in block.splitlines():
            if line.startswith("event:"):
                event = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                data += line.split(":", 1)[1].strip()
        if data:
            frames.append((event, json.loads(data)))
    return frames


@pytest.mark.asyncio
async def test_mock_questions_project_consistent_dto(
    jwt_settings: Settings, sign_token: Callable[..., str]
) -> None:
    async with _client(jwt_settings, sign_token(), mock_mode=True) as client:
        yesterday = await client.post(
            "/api/v1/chat/sync",
            json={"session_id": "bench-a", "message": "昨天的运营数据怎么样？"},
        )
        assert yesterday.status_code == 200
        body = yesterday.json()
        assert body["operations"]["metrics"][0]["day"] == "昨天"
        assert body["operations"]["metrics"][0]["visitors"] == 12000
        assert body["operations"]["metrics"][0]["gmv_yuan"] == 108000
        assert body["operations"]["conversion"]["status"] == "not_requested"
        assert "checkpoint_id" not in body["operations"]

        today = await client.post(
            "/api/v1/chat/sync",
            json={"session_id": "bench-a", "message": "那今天呢？"},
        )
        days = [item["day"] for item in today.json()["operations"]["metrics"]]
        assert days == ["昨天", "今天"]

        gmv = await client.post(
            "/api/v1/chat/sync",
            json={"session_id": "bench-a", "message": "GMV 增长了多少？"},
        )
        assert gmv.json()["operations"]["metrics"][-1]["gmv_yuan"] == 121500
        assert "13500元" in gmv.json()["answer"]

        why = await client.post(
            "/api/v1/chat/sync",
            json={"session_id": "bench-a", "message": "为什么今天转化率下降？"},
        )
        conversion = why.json()["operations"]["conversion"]
        assert conversion["status"] == "ok"
        assert conversion["current_day"] == "今天"
        assert conversion["baseline_day"] == "昨天"
        assert conversion["source"] == "本地模拟数据"
        assert conversion["mix_effect_label"] == "负0.5个百分点"
        assert "流量占比效应负0.5个百分点" in why.json()["answer"]

        isolated = await client.post(
            "/api/v1/chat/sync",
            json={"session_id": "bench-b", "message": "那今天呢？"},
        )
        assert isolated.json()["operations"]["metrics"] == []
        assert "查询什么" in isolated.json()["answer"]

        snapshot = await client.get("/api/v1/sessions/bench-a/operations")
        assert snapshot.status_code == 200
        assert snapshot.json()["conversion"]["status"] == "ok"
        assert "trace_id" not in snapshot.json()

        stream = await client.post(
            "/api/v1/chat",
            json={"session_id": "bench-c", "message": "昨天的运营数据怎么样？"},
        )
        assert stream.status_code == 200
        operations = [item for name, item in _frames(stream.text) if name == "operations"]
        assert operations[-1]["data"]["metrics"][0]["day"] == "昨天"
        assert operations[-1]["data"]["metrics"][0]["gmv_yuan"] == 108000


@pytest.mark.asyncio
async def test_skipped_tools_do_not_publish_unverified_conclusion(
    jwt_settings: Settings, sign_token: Callable[..., str]
) -> None:
    async with _client(
        jwt_settings,
        sign_token(),
        mock_mode=False,
        llm_client=_TextOnlyLLM(),
    ) as client:
        response = await client.post(
            "/api/v1/chat/sync",
            json={"session_id": "no-tools", "message": "为什么今天转化率下降？"},
        )

    body = response.json()
    assert response.status_code == 200
    assert "广告" not in body["answer"]
    assert body["operations"]["metrics"] == []
    assert body["operations"]["conversion"]["status"] == "insufficient"
    assert body["operations"]["conversion"]["mix_effect"] is None
