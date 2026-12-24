from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest

from config.settings import Settings
from server.app import create_app
from tests.metrics_helpers import create_seeded_metrics_service


@asynccontextmanager
async def _client(
    settings: Settings,
    token: str,
    tmp_db_url: str,
) -> AsyncIterator[httpx.AsyncClient]:
    db, metrics_svc = await create_seeded_metrics_service(tmp_db_url)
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
            yield client
    finally:
        await db.dispose()


async def _ask(client: httpx.AsyncClient, session: str, text: str, day: str | None) -> str:
    response = await client.post("/api/v1/chat/sync", json={"session_id": session, "message": text})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "completed" and body["session_id"] == session
    answer = body["answer"]
    assert "```json" not in answer
    if day is not None:
        assert body["turn_operations"]["metrics"][0]["day"] == day
    return answer


@pytest.mark.asyncio
async def test_session_followups_and_isolation(
    jwt_settings: Settings,
    sign_token: Callable[..., str],
    tmp_path: Path,
) -> None:
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'metrics_sess.db').as_posix()}"
    async with _client(jwt_settings, sign_token(), db_url) as client:
        assert "118500元" in await _ask(client, "session-a", "昨天的运营数据怎么样？", "昨天")
        assert "124800元" in await _ask(client, "session-a", "那今天呢？", "今天")
        assert "查询什么" in await _ask(client, "session-b", "那今天呢？", None)
        assert "较前天上升8.15%" in await _ask(client, "session-b", "GMV 增长了多少？", "昨天")
        gmv = await _ask(client, "session-a", "GMV 增长了多少？", "今天")
        assert "较昨天上升5.32%" in gmv and "6300元" in gmv
        why = await _ask(client, "session-a", "为什么转化率下降？", "今天")
        assert "4.5%" in why and "较昨天下降0.5个百分点" in why
        assert "访客数上升22.58%" in why and "支付买家数上升10.32%" in why
        assert "无法确定" in why and "待验证假设" in why
        assert "未显示下降" in await _ask(client, "session-a", "昨天为什么转化率下降？", "昨天")
        assert "较前天上升8.15%" in await _ask(client, "session-a", "GMV 增长了多少？", "昨天")
        out_of_range = await _ask(client, "session-a", "2020-01-01 的运营指标", None)
        assert "暂无" in out_of_range and "不编造" in out_of_range


@pytest.mark.asyncio
async def test_explicit_dates_and_net_change(
    jwt_settings: Settings, sign_token: Callable[..., str], tmp_path: Path,
) -> None:
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'dates.db').as_posix()}"
    async with _client(jwt_settings, sign_token(), db_url) as client:
        assert "暂无" in await _ask(client, "iso", "查询2020-01-01的GMV", None)
        assert "近30天" in await _ask(client, "month", "过去30天GMV", None)
        assert "仅支持" in await _ask(client, "unsupported", "近14天GMV", None)
        net = await _ask(client, "net", "今天净成交额环比如何？", "今天")
        assert "净成交额为113900元，较昨天上升3.55%" in net
        assert "5.32%" not in net
        assert "自然流量" in await _ask(client, "channels", "今天各渠道流量是多少？", None)


@pytest.mark.asyncio
async def test_restart_restores_metrics_from_sqlite(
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
    async with _client(settings, sign_token(), db_url) as client:
        await _ask(client, "persisted", "昨天的运营数据怎么样？", "昨天")
    async with _client(settings, sign_token(), db_url) as client:
        await _ask(client, "persisted", "那今天呢？", "今天")
        assert "仅支持" in await _ask(client, "persisted", "上周的指标", None)
    async with _client(settings, sign_token(), db_url) as client:
        assert "查询什么" in await _ask(client, "fresh", "那今天呢？", None)
        answer = await _ask(client, "persisted", "GMV 增长了多少？", "今天")
        assert "较昨天上升5.32%" in answer and "6300元" in answer
        ops = await client.get("/api/v1/sessions/persisted/operations")
        assert ops.status_code == 200
        assert ops.json()["source"] == "SQLite"
        raw = json.dumps(ops.json(), ensure_ascii=False)
        assert "本地模拟数据" not in raw
