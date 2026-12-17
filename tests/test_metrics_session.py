from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest

from config.settings import Settings
from server.app import create_app


@asynccontextmanager
async def _client(settings: Settings, token: str) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(settings, mock_mode=True, auto_create_tables=True)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers={"Authorization": f"Bearer {token}"},
        ) as client,
    ):
        yield client


async def _ask(client: httpx.AsyncClient, session: str, text: str, day: str | None) -> str:
    response = await client.post("/api/v1/chat/sync", json={"session_id": session, "message": text})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "completed" and body["session_id"] == session
    answer = body["answer"]
    if day is None:
        assert "```json" not in answer
        return answer
    _, payload, analysis = answer.split("```")
    assert json.loads(payload.removeprefix("json"))["day"] == day
    return analysis


@pytest.mark.asyncio
async def test_session_followups_and_isolation(
    jwt_settings: Settings, sign_token: Callable[..., str]
) -> None:
    async with _client(jwt_settings, sign_token()) as client:
        assert "108000元" in await _ask(client, "session-a", "昨天的运营数据怎么样？", "昨天")
        assert "121500元" in await _ask(client, "session-a", "那今天呢？", "今天")
        assert "查询什么" in await _ask(client, "session-b", "那今天呢？", None)
        assert "较前天上升35%" in await _ask(client, "session-b", "GMV 增长了多少？", "昨天")
        gmv = await _ask(client, "session-a", "GMV 增长了多少？", "今天")
        assert "较昨天上升12.5%" in gmv and "13500元" in gmv
        why = await _ask(client, "session-a", "为什么转化率下降？", "今天")
        assert "4.5%" in why and "较昨天下降0.5个百分点" in why
        assert "访客数上升25%" in why and "支付买家数上升12.5%" in why
        assert "无法确定" in why and "待验证假设" in why
        assert "未显示下降" in await _ask(client, "session-a", "昨天为什么转化率下降？", "昨天")
        assert "较前天上升35%" in await _ask(client, "session-a", "GMV 增长了多少？", "昨天")


@pytest.mark.asyncio
async def test_restart_restores_metrics_from_sqlite(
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
    async with _client(settings, sign_token()) as client:
        await _ask(client, "persisted", "昨天的运营数据怎么样？", "昨天")
    async with _client(settings, sign_token()) as client:
        await _ask(client, "persisted", "那今天呢？", "今天")
        assert "仅支持" in await _ask(client, "persisted", "上周的指标", None)
    async with _client(settings, sign_token()) as client:
        assert "查询什么" in await _ask(client, "fresh", "那今天呢？", None)
        answer = await _ask(client, "persisted", "GMV 增长了多少？", "今天")
        assert "较昨天上升12.5%" in answer and "13500元" in answer
