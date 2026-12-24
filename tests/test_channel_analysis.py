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
from domain.tools.metrics import register_metrics_tools
from server.app import create_app
from tests.metrics_helpers import create_seeded_metrics_service


@asynccontextmanager
async def _app_client(
    settings: Settings,
    token: str,
    db_url: str,
) -> AsyncIterator[tuple[object, httpx.AsyncClient]]:
    db, metrics_svc = await create_seeded_metrics_service(db_url)
    app = create_app(
        settings,
        mock_mode=True,
        metrics_service=metrics_svc,
        auto_create_tables=True,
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


@pytest.mark.asyncio
async def test_channel_totals_match_overall_metrics(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'ch.db').as_posix()}"
    db, metrics_svc = await create_seeded_metrics_service(db_url)
    try:
        registry = ToolRegistry()
        register_metrics_tools(registry, metrics_svc)
        guest = RuntimeContext(tenant_id="tenant-a")
        schema = registry.get_openai_tools(guest, tool_names=["get_channel_metrics"])
        assert [item["function"]["name"] for item in schema] == ["get_channel_metrics"]
        parameters = schema[0]["function"]["parameters"]
        assert set(parameters["properties"]) == {"day"}
        invalid = await registry.execute_tool("get_channel_metrics", {"day": "上周"}, guest)
        assert not invalid.ok

        for day, visitors, buyers in (("昨天", 12400, 620), ("今天", 15200, 684)):
            overall = json.loads(
                (await registry.execute_tool("get_metrics", {"day": day}, guest)).content
            )
            channel = json.loads(
                (await registry.execute_tool("get_channel_metrics", {"day": day}, guest)).content
            )
            assert overall["visitors"] == visitors and overall["paying_buyers"] == buyers
            assert channel["visitors"] == overall["visitors"]
            assert channel["paying_buyers"] == overall["paying_buyers"]
            assert sum(item["visitors"] for item in channel["channels"]) == overall["visitors"]
            assert sum(item["paying_buyers"] for item in channel["channels"]) == overall["paying_buyers"]
            assert {item["channel"] for item in channel["channels"]} == {
                "自然流量",
                "广告流量",
                "活动流量",
                "会员复购",
            }
            assert "互斥归因" in channel["attribution_note"]
    finally:
        await db.dispose()


@pytest.mark.asyncio
async def test_conversion_drop_queries_metrics_then_channels(
    jwt_settings: Settings,
    sign_token: Callable[..., str],
    tmp_path: Path,
) -> None:
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'drop.db').as_posix()}"
    async with _app_client(jwt_settings, sign_token(), db_url) as (app, client):
        response = await client.post(
            "/api/v1/chat/sync",
            json={"session_id": "why-today", "message": "为什么今天转化率下降？"},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        answer = body["answer"]
        assert "```json" not in answer
        assert "```" not in answer
        saved = await app.state.container.checkpoint_store.get_latest_checkpoint(body["session_id"])  # type: ignore[attr-defined]

    assert saved is not None
    tools = [message for message in saved.state.messages if message["role"] == "tool"]
    assert [message["name"] for message in tools] == [
        "get_metrics",
        "get_channel_metrics",
        "get_channel_metrics",
    ]
    metrics, today, yesterday = (json.loads(message["content"]) for message in tools)
    assert [metrics["day"], today["day"], yesterday["day"]] == ["今天", "今天", "昨天"]
    assert today["visitors"] == metrics["visitors"] == 15200
    assert today["paying_buyers"] == metrics["paying_buyers"] == 684
    assert yesterday["visitors"] == 12400 and yesterday["paying_buyers"] == 620
    analysis = analyze_channel_conversion(today, yesterday)
    assert analysis.status == "ok"
    assert analysis.overall_change == pytest.approx(684 / 15200 - 620 / 12400)
    assert analysis.mix_effect is not None
    assert analysis.rate_effect is not None
    assert analysis.interaction is not None
    assert analysis.mix_effect + analysis.rate_effect + analysis.interaction == pytest.approx(
        analysis.overall_change
    )
    assert round(analysis.overall_change * 100, 2) == metrics["conversion_change_pp"] == -0.5
    assert "较昨天下降0.5个百分点" in answer
    assert "访客数上升22.58%" in answer and "支付买家数上升10.32%" in answer
    assert "各渠道流量占比变化" in answer
    assert "各渠道内部转化率变化" in answer
    assert f"流量占比效应{format_effect_pp(analysis.mix_effect)}" in answer
    assert f"渠道转化率效应{format_effect_pp(analysis.rate_effect)}" in answer
    assert f"交叉项{format_effect_pp(analysis.interaction)}" in answer
    assert "无法确定" in answer and "待验证假设" in answer and "不能当作事实" in answer
    assert "原因是" not in answer
    stored = saved.state.data["conversion_analysis"]
    assert stored["status"] == "ok"
    assert stored["tool"] == "get_channel_metrics"
    assert stored["source"] == "SQLite"
    assert stored["current_day"] == "今天" and stored["baseline_day"] == "昨天"
    assert stored["overall_change"] == pytest.approx(analysis.overall_change)
    assert stored["mix_effect"] == pytest.approx(analysis.mix_effect)
    assert stored["rate_effect"] == pytest.approx(analysis.rate_effect)
    assert stored["interaction"] == pytest.approx(analysis.interaction)


@pytest.mark.asyncio
async def test_non_drop_does_not_query_channels(
    jwt_settings: Settings,
    sign_token: Callable[..., str],
    tmp_path: Path,
) -> None:
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'nondrop.db').as_posix()}"
    async with _app_client(jwt_settings, sign_token(), db_url) as (app, client):
        response = await client.post(
            "/api/v1/chat/sync",
            json={"session_id": "why-yesterday", "message": "昨天为什么转化率下降？"},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert "未显示下降" in body["answer"]
        assert "```json" not in body["answer"]
        saved = await app.state.container.checkpoint_store.get_latest_checkpoint(body["session_id"])  # type: ignore[attr-defined]

    assert saved is not None
    tools = [message for message in saved.state.messages if message["role"] == "tool"]
    assert [message["name"] for message in tools] == ["get_metrics"]
    assert json.loads(tools[0]["content"])["day"] == "昨天"
    assert "conversion_analysis" not in saved.state.data


@pytest.mark.asyncio
async def test_analysis_does_not_leak_across_turns_or_sessions(
    jwt_settings: Settings,
    sign_token: Callable[..., str],
    tmp_path: Path,
) -> None:
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'iso.db').as_posix()}"
    async with _app_client(jwt_settings, sign_token(), db_url) as (app, client):
        why = await client.post(
            "/api/v1/chat/sync",
            json={"session_id": "session-a", "message": "为什么今天转化率下降？"},
        )
        other = await client.post(
            "/api/v1/chat/sync",
            json={"session_id": "session-b", "message": "你好"},
        )
        assert why.status_code == other.status_code == 200
        store = app.state.container.checkpoint_store  # type: ignore[attr-defined]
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
    assert "124800" in follow.json()["answer"]


@pytest.mark.asyncio
async def test_sqlite_checkpoint_roundtrips_conversion_analysis(
    jwt_settings: Settings,
    sign_token: Callable[..., str],
    tmp_path: Path,
) -> None:
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'sessions.db').as_posix()}"
    settings = jwt_settings.model_copy(
        update={
            "checkpoint_backend": "sqlite",
            "database_url": db_url,
        }
    )
    async with _app_client(settings, sign_token(), db_url) as (app, client):
        response = await client.post(
            "/api/v1/chat/sync",
            json={"session_id": "persisted", "message": "为什么今天转化率下降？"},
        )
        assert response.status_code == 200, response.text
    async with _app_client(settings, sign_token(), db_url) as (app, _client):
        saved = await app.state.container.checkpoint_store.get_latest_checkpoint("persisted")  # type: ignore[attr-defined]

    assert saved is not None
    stored = saved.state.data["conversion_analysis"]
    assert stored["status"] == "ok"
    assert stored["current_day"] == "今天" and stored["baseline_day"] == "昨天"
    assert stored["visitors_after"] == 15200 and stored["buyers_before"] == 620
    assert stored["overall_change"] == pytest.approx(684 / 15200 - 620 / 12400)
    assert isinstance(stored["mix_effect"], float)
    assert isinstance(stored["rate_effect"], float)
    assert isinstance(stored["interaction"], float)
