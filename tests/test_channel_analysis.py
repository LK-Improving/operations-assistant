from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest

from config.settings import Settings
from core.context import RuntimeContext
from core.registry import ToolRegistry
from domain.analysis.conversion import analyze_channel_conversion, format_effect_pp
from domain.tools.metrics import get_channel_metrics, get_metrics
from server.app import create_app


@asynccontextmanager
async def _app_client(
    settings: Settings, token: str
) -> AsyncIterator[tuple[object, httpx.AsyncClient]]:
    app = create_app(settings, mock_mode=True, auto_create_tables=True)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers={"Authorization": f"Bearer {token}"},
        ) as client,
    ):
        yield app, client


def _registry() -> ToolRegistry:
    registry = ToolRegistry()
    registry.register_tool(get_metrics, roles=["guest", "user", "admin"])
    registry.register_tool(get_channel_metrics, roles=["guest", "user", "admin"])
    return registry


@pytest.mark.asyncio
async def test_channel_totals_match_overall_metrics() -> None:
    registry = _registry()
    guest = RuntimeContext()
    schema = registry.get_openai_tools(guest, tool_names=["get_channel_metrics"])
    assert [item["function"]["name"] for item in schema] == ["get_channel_metrics"]
    parameters = schema[0]["function"]["parameters"]
    assert set(parameters["properties"]) == {"day"}
    assert parameters["required"] == ["day"]
    invalid = await registry.execute_tool("get_channel_metrics", {"day": "上周"}, guest)
    assert not invalid.ok

    for day, visitors, buyers in (("昨天", 12000, 600), ("今天", 15000, 675)):
        overall = json.loads((await registry.execute_tool("get_metrics", {"day": day}, guest)).content)
        channel = json.loads(
            (await registry.execute_tool("get_channel_metrics", {"day": day}, guest)).content
        )
        assert overall["visitors"] == visitors and overall["paying_buyers"] == buyers
        assert channel["visitors"] == overall["visitors"]
        assert channel["paying_buyers"] == overall["paying_buyers"]
        assert sum(item["visitors"] for item in channel["channels"]) == overall["visitors"]
        assert sum(item["paying_buyers"] for item in channel["channels"]) == overall["paying_buyers"]
        assert [item["channel"] for item in channel["channels"]] == ["自然流量", "广告流量", "活动流量"]


@pytest.mark.asyncio
async def test_conversion_drop_queries_metrics_then_channels(
    jwt_settings: Settings, sign_token: Callable[..., str]
) -> None:
    app = create_app(jwt_settings, mock_mode=True, auto_create_tables=True)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers={"Authorization": f"Bearer {sign_token()}"},
        ) as client,
    ):
        response = await client.post(
            "/api/v1/chat/sync",
            json={"session_id": "why-today", "message": "为什么今天转化率下降？"},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        answer = body["answer"]
        assert answer.count("```") == 2
        payload = json.loads(answer.split("```")[1].removeprefix("json"))
        assert payload["day"] == "今天" and payload["conversion_pct"] == 4.5
        saved = await app.state.container.checkpoint_store.get_latest_checkpoint(body["session_id"])

    assert saved is not None
    tools = [message for message in saved.state.messages if message["role"] == "tool"]
    assert [message["name"] for message in tools] == [
        "get_metrics",
        "get_channel_metrics",
        "get_channel_metrics",
    ]
    metrics, today, yesterday = (json.loads(message["content"]) for message in tools)
    assert [metrics["day"], today["day"], yesterday["day"]] == ["今天", "今天", "昨天"]
    assert today["visitors"] == metrics["visitors"] == 15000
    assert today["paying_buyers"] == metrics["paying_buyers"] == 675
    assert yesterday["visitors"] == 12000 and yesterday["paying_buyers"] == 600
    analysis = analyze_channel_conversion(today, yesterday)
    assert analysis.status == "ok"
    assert analysis.overall_change == pytest.approx(675 / 15000 - 600 / 12000)
    assert analysis.mix_effect is not None
    assert analysis.rate_effect is not None
    assert analysis.interaction is not None
    assert analysis.mix_effect + analysis.rate_effect + analysis.interaction == pytest.approx(
        analysis.overall_change
    )
    assert round(analysis.overall_change * 100, 2) == metrics["conversion_change_pp"] == -0.5
    assert analysis.rate_effect * 100 != round(analysis.rate_effect * 100, 2)
    assert format_effect_pp(analysis.mix_effect) == "负0.5个百分点"
    assert format_effect_pp(analysis.rate_effect) == "负0.33个百分点"
    assert format_effect_pp(analysis.interaction) == "正0.33个百分点"
    assert "较昨天下降0.5个百分点" in answer
    assert "访客数上升25%" in answer and "支付买家数上升12.5%" in answer
    assert "各渠道流量占比变化" in answer and "自然流量66.67%到50%" in answer
    assert "各渠道内部转化率变化" in answer and "自然流量6%到5%（下降1个百分点）" in answer
    assert "流量占比效应负0.5个百分点" in answer
    assert "渠道转化率效应负0.33个百分点" in answer
    assert "交叉项正0.33个百分点" in answer
    assert "无法确定" in answer and "待验证假设" in answer and "不能当作事实" in answer
    assert "原因是" not in answer
    stored = saved.state.data["conversion_analysis"]
    assert stored["status"] == "ok"
    assert stored["tool"] == "get_channel_metrics"
    assert stored["source"] == "本地模拟数据"
    assert stored["current_day"] == "今天" and stored["baseline_day"] == "昨天"
    assert stored["overall_change"] == pytest.approx(analysis.overall_change)
    assert stored["mix_effect"] == pytest.approx(analysis.mix_effect)
    assert stored["rate_effect"] == pytest.approx(analysis.rate_effect)
    assert stored["interaction"] == pytest.approx(analysis.interaction)
    assert answer.count("```") == 2


@pytest.mark.asyncio
async def test_non_drop_does_not_query_channels(
    jwt_settings: Settings, sign_token: Callable[..., str]
) -> None:
    app = create_app(jwt_settings, mock_mode=True, auto_create_tables=True)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers={"Authorization": f"Bearer {sign_token()}"},
        ) as client,
    ):
        response = await client.post(
            "/api/v1/chat/sync",
            json={"session_id": "why-yesterday", "message": "昨天为什么转化率下降？"},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert "未显示下降" in body["answer"]
        saved = await app.state.container.checkpoint_store.get_latest_checkpoint(body["session_id"])

    assert saved is not None
    tools = [message for message in saved.state.messages if message["role"] == "tool"]
    assert [message["name"] for message in tools] == ["get_metrics"]
    assert json.loads(tools[0]["content"])["day"] == "昨天"
    assert "conversion_analysis" not in saved.state.data


@pytest.mark.asyncio
async def test_analysis_does_not_leak_across_turns_or_sessions(
    jwt_settings: Settings, sign_token: Callable[..., str]
) -> None:
    app = create_app(jwt_settings, mock_mode=True, auto_create_tables=True)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers={"Authorization": f"Bearer {sign_token()}"},
        ) as client,
    ):
        why = await client.post(
            "/api/v1/chat/sync",
            json={"session_id": "session-a", "message": "为什么今天转化率下降？"},
        )
        other = await client.post(
            "/api/v1/chat/sync",
            json={"session_id": "session-b", "message": "你好"},
        )
        assert why.status_code == other.status_code == 200
        store = app.state.container.checkpoint_store
        analyzed = await store.get_latest_checkpoint("session-a")
        isolated = await store.get_latest_checkpoint("session-b")
        assert analyzed is not None and analyzed.state.data["conversion_analysis"]["status"] == "ok"
        assert isolated is not None and "conversion_analysis" not in isolated.state.data
        follow = await client.post(
            "/api/v1/chat/sync",
            json={"session_id": "session-a", "message": "GMV 增长了多少？"},
        )
        assert follow.status_code == 200
        refreshed = await store.get_latest_checkpoint("session-a")

    assert refreshed is not None
    assert "conversion_analysis" not in refreshed.state.data
    assert "121500" in follow.json()["answer"]


@pytest.mark.asyncio
async def test_sqlite_checkpoint_roundtrips_conversion_analysis(
    jwt_settings: Settings,
    sign_token: Callable[..., str],
    tmp_path: Path,
) -> None:
    settings = jwt_settings.model_copy(
        update={
            "checkpoint_backend": "sqlite",
            "database_url": f"sqlite+aiosqlite:///{(tmp_path / 'sessions.db').as_posix()}",
        }
    )
    async with _app_client(settings, sign_token()) as (app, client):
        response = await client.post(
            "/api/v1/chat/sync",
            json={"session_id": "persisted", "message": "为什么今天转化率下降？"},
        )
        assert response.status_code == 200, response.text
    async with _app_client(settings, sign_token()) as (app, _client):
        saved = await app.state.container.checkpoint_store.get_latest_checkpoint("persisted")

    assert saved is not None
    stored = saved.state.data["conversion_analysis"]
    assert stored["status"] == "ok"
    assert stored["current_day"] == "今天" and stored["baseline_day"] == "昨天"
    assert stored["visitors_after"] == 15000 and stored["buyers_before"] == 600
    assert stored["overall_change"] == pytest.approx(675 / 15000 - 600 / 12000)
    assert isinstance(stored["mix_effect"], float)
    assert isinstance(stored["rate_effect"], float)
    assert isinstance(stored["interaction"], float)
