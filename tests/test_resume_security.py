from __future__ import annotations

import asyncio
import json
import secrets
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import func, select

from config.settings import Settings
from core.checkpoint import SQLAlchemyCheckpointStore
from core.llm import LLMClient, LLMResponse, LLMStreamChunk, ToolCallRequest
from domain.db import create_domain_db_resources
from domain.reports.models import OpsReportORM
from domain.reports.service import OpsReportService
from domain.tools.reports import PUBLISH_REPORT_TOOL_NAME
from server.app import create_app
from server.middleware import BaseSessionLockManager, InMemorySessionCancelManager
from tests.metrics_helpers import create_seeded_metrics_service


def _parse_sse(raw: str) -> list[tuple[str, dict[str, Any]]]:
    frames: list[tuple[str, dict[str, Any]]] = []
    for block in raw.strip().split("\n\n"):
        if not block.strip():
            continue
        ev_name = ""
        data_raw = ""
        for line in block.splitlines():
            if line.startswith("event:"):
                ev_name = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                data_raw = line.split(":", 1)[1].strip()
        if ev_name and data_raw:
            frames.append((ev_name, json.loads(data_raw)))
    return frames


class _NoOpLockManager(BaseSessionLockManager):
    """用于模拟多 uvicorn Worker 并发穿透单机内存锁的场景。"""

    async def acquire(self, session_id: str, wait_seconds: float = 0.0) -> bool:
        _ = session_id, wait_seconds
        return True

    async def release(self, session_id: str) -> None:
        _ = session_id

    def active_sessions(self) -> list[str]:
        return []


def _make_hitl_llm() -> LLMClient:
    async def mock(messages: list[dict[str, Any]], tools: Any):
        _ = tools
        user_idx = max(
            (i for i, m in enumerate(messages) if m.get("role") == "user"),
            default=0,
        )
        last_user = str(messages[user_idx].get("content", "")).strip()
        turn = messages[user_idx + 1 :]
        if last_user == "你好":
            reply = "你好！有什么我可以帮你？"
            yield LLMStreamChunk(type="text_delta", delta=reply)
            yield LLMStreamChunk(
                type="done",
                response=LLMResponse(
                    content=reply,
                    tool_calls=[],
                    finish_reason="stop",
                    usage={"prompt_tokens": 30, "completion_tokens": 10, "total_tokens": 40},
                ),
            )
            return

        called_names = [m.get("name") for m in turn if m.get("role") == "tool"]
        if "get_metrics" not in called_names:
            call = ToolCallRequest(
                id="tc_metrics_1",
                name="get_metrics",
                arguments_raw='{"day":"昨天"}',
                arguments={"day": "昨天"},
            )
            yield LLMStreamChunk(
                type="done",
                response=LLMResponse(
                    content="",
                    tool_calls=[call],
                    finish_reason="tool_calls",
                    usage={"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
                ),
            )
            return
        if PUBLISH_REPORT_TOOL_NAME not in called_names:
            args = {
                "title": "昨日运营复盘报告",
                "period_label": "昨天",
                "target_channel": "管理层日报",
                "content_markdown": "### 结论\n昨日 GMV 118500 元，口径已核对。",
                "citations": [{"id": "S1", "title": "净成交口径"}],
                "metrics_snapshot": {"gmv_yuan": 118500},
            }
            call = ToolCallRequest(
                id="tc_publish_1",
                name=PUBLISH_REPORT_TOOL_NAME,
                arguments_raw=json.dumps(args, ensure_ascii=False),
                arguments=args,
            )
            yield LLMStreamChunk(
                type="done",
                response=LLMResponse(
                    content="",
                    tool_calls=[call],
                    finish_reason="tool_calls",
                    usage={"prompt_tokens": 140, "completion_tokens": 30, "total_tokens": 170},
                ),
            )
            return

        publish_receipt = next(
            (str(m.get("content", "")) for m in reversed(turn) if m.get("name") == PUBLISH_REPORT_TOOL_NAME),
            "",
        )
        if "人工审批已拒绝执行工具" in publish_receipt:
            reply = "收到，本次报告发布已被管理员拒绝，未写入正式发布库。"
        else:
            reply = f"已完成报告发布处理：{publish_receipt[:80]}"
        yield LLMStreamChunk(type="text_delta", delta=reply)
        yield LLMStreamChunk(
            type="done",
            response=LLMResponse(
                content=reply,
                tool_calls=[],
                finish_reason="stop",
                usage={"prompt_tokens": 180, "completion_tokens": 25, "total_tokens": 205},
            ),
        )

    return LLMClient(mock_mode=True, mock_handler=mock)


@pytest.mark.asyncio
async def test_resume_rbac_tenant_isolation_edited_args_and_frames(
    tmp_path: Path,
    jwt_settings: Settings,
    sign_token: Callable[..., str],
) -> None:
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'resume_sec.db').as_posix()}"
    settings = jwt_settings.model_copy(
        update={
            "database_url": db_url,
            "checkpoint_backend": "sqlite",
            "enabled_extensions": "",
        }
    )
    domain_db, metrics_svc = await create_seeded_metrics_service(db_url)
    ckpt_store = SQLAlchemyCheckpointStore(db_url)
    report_svc = OpsReportService(domain_db, checkpoint_store=ckpt_store)
    app = create_app(
        settings,
        checkpoint_store=ckpt_store,
        metrics_service=metrics_svc,
        report_service=report_svc,
        llm_client=_make_hitl_llm(),
        auto_create_tables=True,
    )

    user_a = {"Authorization": f"Bearer {sign_token(sub='analyst_a', tenant_id='tenant-a', tenant_roles=['user'])}"}
    admin_a = {"Authorization": f"Bearer {sign_token(sub='admin_a', tenant_id='tenant-a', tenant_roles=['admin'])}"}
    admin_b = {"Authorization": f"Bearer {sign_token(sub='admin_b', tenant_id='tenant-b', tenant_roles=['admin'])}"}
    sid = "sess_hitl_sec_1"

    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
        ):
            # Turn 1：user 发起报告 -> 挂起 awaiting_approval，ops_reports 中 published 严格为 0
            turn1 = await client.post(
                "/api/v1/chat",
                headers=user_a,
                json={"session_id": sid, "message": "结合昨日 GMV 生成并发布昨日运营复盘报告"},
            )
            assert turn1.status_code == 200
            frames1 = _parse_sse(turn1.text)
            appr_ev = next(data for name, data in frames1 if name == "approval_required")
            aid = appr_ev["data"]["approval_id"]
            assert frames1[-1][0] == "run_end"
            assert frames1[-1][1]["data"]["status"] == "awaiting_approval"

            # pending 记录已预写，published 为 0
            rep_list = (await client.get("/api/v1/reports", headers=user_a)).json()
            assert rep_list["total"] == 1
            assert rep_list["items"][0]["status"] == "pending_approval"
            rid = rep_list["items"][0]["id"]
            assert rep_list["items"][0]["published_at"] is None

            # user 尝试自批或拒绝 -> 403 APPROVAL_PERMISSION_DENIED
            self_approve = await client.post(
                "/api/v1/resume",
                headers=user_a,
                json={"session_id": sid, "approval_id": aid, "approved": True},
            )
            assert self_approve.status_code == 403
            assert self_approve.json()["detail"]["error"] == "APPROVAL_PERMISSION_DENIED"

            # 跨租户 B（即使 admin）访问全部审批/会话/报告接口及撞 session_id -> 全部 404
            for method, url, payload in [
                ("GET", f"/api/v1/approvals/{sid}", None),
                ("GET", f"/api/v1/approvals/{sid}/{aid}", None),
                ("POST", "/api/v1/resume", {"session_id": sid, "approval_id": aid, "approved": True}),
                ("GET", f"/api/v1/reports/{rid}", None),
                ("GET", f"/api/v1/sessions/{sid}", None),
                ("GET", f"/api/v1/sessions/{sid}/operations", None),
                ("POST", f"/api/v1/sessions/{sid}/cancel", {}),
                ("DELETE", f"/api/v1/sessions/{sid}", None),
                ("POST", "/api/v1/chat/sync", {"session_id": sid, "message": "collision"}),
            ]:
                resp = await client.request(method, url, headers=admin_b, json=payload)
                assert resp.status_code == 404, (method, url, resp.status_code, resp.text)

            # edited_arguments（含空字典 {}）必须返回 400 EDITED_ARGUMENTS_FORBIDDEN
            for bad_args in ({}, {"title": "恶意篡改"}):
                edited = await client.post(
                    "/api/v1/resume",
                    headers=admin_a,
                    json={
                        "session_id": sid,
                        "approval_id": aid,
                        "approved": True,
                        "edited_arguments": bad_args,
                    },
                )
                assert edited.status_code == 400
                assert edited.json()["detail"]["error"] == "EDITED_ARGUMENTS_FORBIDDEN"

            # admin 批准恢复 -> SSE 含 approval_resolved / tool_result / operations / citations / table_preview / run_end(usage)
            resumed = await client.post(
                "/api/v1/resume",
                headers=admin_a,
                json={"session_id": sid, "approval_id": aid, "approved": True, "stream": True},
            )
            assert resumed.status_code == 200
            rframes = _parse_sse(resumed.text)
            rnames = [n for n, _ in rframes]
            assert "approval_resolved" in rnames
            assert "tool_result" in rnames
            assert "operations" in rnames
            assert "citations" in rnames
            assert "table_preview" in rnames
            assert rframes[-1][0] == "run_end"
            assert rframes[-1][1]["data"]["status"] == "completed"
            assert rframes[-1][1]["data"]["usage"]["total_tokens"] == 205
            resume_run_id = rframes[0][1]["trace_id"]
            ops_frame = next(d for n, d in rframes if n == "operations")
            assert ops_frame["scope"] == "turn" and ops_frame["run_id"] == resume_run_id
            assert len(ops_frame["data"]["metrics"]) == 1

            # 详情回查接口反映真实终态与 report_id
            detail = await client.get(f"/api/v1/approvals/{sid}/{aid}", headers=user_a)
            assert detail.status_code == 200
            djson = detail.json()
            assert djson["status"] == "approved"
            assert djson["report_id"] == rid
            assert djson["report_status"] == "published"

            # 追问「你好」 -> 单轮 operations / citations / table_preview 均为空，零串台
            greet = await client.post(
                "/api/v1/chat",
                headers=user_a,
                json={"session_id": sid, "message": "你好"},
            )
            assert greet.status_code == 200
            gframes = _parse_sse(greet.text)
            assert not any(n == "approval_required" for n, _ in gframes)
            g_ops = next(d for n, d in gframes if n == "operations")
            g_cit = next(d for n, d in gframes if n == "citations")
            g_tbl = next(d for n, d in gframes if n == "table_preview")
            assert g_ops["data"]["metrics"] == []
            assert g_cit["data"]["items"] == []
            assert g_tbl["data"]["tables"] == []

            # 拒绝分支验证
            sid_rej = "sess_hitl_rej_1"
            t1_rej = await client.post(
                "/api/v1/chat",
                headers=user_a,
                json={"session_id": sid_rej, "message": "结合昨日 GMV 发布复盘报告"},
            )
            aid_rej = next(d for n, d in _parse_sse(t1_rej.text) if n == "approval_required")["data"]["approval_id"]
            rej = await client.post(
                "/api/v1/resume",
                headers=admin_a,
                json={
                    "session_id": sid_rej,
                    "approval_id": aid_rej,
                    "approved": False,
                    "comment": "请补齐退款归因",
                    "stream": False,
                },
            )
            assert rej.status_code == 200
            assert rej.json()["decision"] == "rejected"
            rej_detail = (await client.get(f"/api/v1/approvals/{sid_rej}/{aid_rej}", headers=user_a)).json()
            assert rej_detail["status"] == "rejected"
            assert rej_detail["report_status"] == "rejected"
            assert rej_detail["review_comment"] == "请补齐退款归因"

        async with domain_db.session_factory() as session:
            pub_count = int(
                (
                    await session.execute(
                        select(func.count()).select_from(OpsReportORM).where(OpsReportORM.status == "published")
                    )
                ).scalar_one()
            )
            assert pub_count == 1
    finally:
        await domain_db.dispose()


@pytest.mark.asyncio
async def test_mock_guest_denied_resume_and_reports(
    tmp_path: Path,
    jwt_settings: Settings,
) -> None:
    token = secrets.token_urlsafe(32)
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'mock_denied.db').as_posix()}"
    settings = jwt_settings.model_copy(
        update={
            "app_env": "test",
            "auth_mode": "mock",
            "auth_mock_token": SecretStr(token),
            "database_url": db_url,
            "checkpoint_backend": "sqlite",
            "enabled_extensions": "",
        }
    )
    app = create_app(settings, auto_create_tables=True)
    headers = {"Authorization": f"Bearer {token}"}
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        assert (await client.get("/api/v1/reports", headers=headers)).status_code == 403
        assert (await client.get("/api/v1/reports", headers=headers)).json()["detail"]["error"] == "REPORTS_USER_REQUIRED"


@pytest.mark.asyncio
async def test_concurrent_resume_requests_only_publish_once(
    tmp_path: Path,
    jwt_settings: Settings,
    sign_token: Callable[..., str],
) -> None:
    """绕过单机内存锁模拟多 Worker 并发 /resume，依靠 PG/SQLite 原子更新与唯一约束确保仅 1 次发布。"""
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'concurrent_resume.db').as_posix()}"
    settings = jwt_settings.model_copy(
        update={
            "database_url": db_url,
            "checkpoint_backend": "sqlite",
            "enabled_extensions": "",
        }
    )
    domain_db, metrics_svc = await create_seeded_metrics_service(db_url)
    ckpt_store = SQLAlchemyCheckpointStore(db_url)
    report_svc = OpsReportService(domain_db, checkpoint_store=ckpt_store)
    app = create_app(
        settings,
        checkpoint_store=ckpt_store,
        lock_manager=_NoOpLockManager(),
        metrics_service=metrics_svc,
        report_service=report_svc,
        llm_client=_make_hitl_llm(),
        auto_create_tables=True,
    )
    user_a = {"Authorization": f"Bearer {sign_token(sub='u1', tenant_id='tenant-a', tenant_roles=['user'])}"}
    admin_a = {"Authorization": f"Bearer {sign_token(sub='a1', tenant_id='tenant-a', tenant_roles=['admin'])}"}
    sid = "sess_conc_resume"
    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
        ):
            t1 = await client.post(
                "/api/v1/chat",
                headers=user_a,
                json={"session_id": sid, "message": "生成并发布昨日运营复盘报告"},
            )
            aid = next(d for n, d in _parse_sse(t1.text) if n == "approval_required")["data"]["approval_id"]

            r1, r2 = await asyncio.gather(
                client.post(
                    "/api/v1/resume",
                    headers=admin_a,
                    json={"session_id": sid, "approval_id": aid, "approved": True, "stream": False},
                ),
                client.post(
                    "/api/v1/resume",
                    headers=admin_a,
                    json={"session_id": sid, "approval_id": aid, "approved": True, "stream": False},
                ),
            )
            statuses = sorted([r1.status_code, r2.status_code])
            assert statuses in ([200, 200], [200, 404])
            if statuses == [200, 200]:
                run_statuses = sorted([r1.json()["status"], r2.json()["status"]])
                assert run_statuses == ["completed", "error"]

        check_db = create_domain_db_resources(settings, database_url=db_url)
        try:
            async with check_db.session_factory() as session:
                total = int((await session.execute(select(func.count()).select_from(OpsReportORM))).scalar_one())
                pub = int(
                    (
                        await session.execute(
                            select(func.count()).select_from(OpsReportORM).where(OpsReportORM.status == "published")
                        )
                    ).scalar_one()
                )
            assert total == 1 and pub == 1
        finally:
            await check_db.dispose()
    finally:
        await domain_db.dispose()


@pytest.mark.asyncio
async def test_same_tenant_cross_user_session_and_approval_isolation(
    tmp_path: Path,
    jwt_settings: Settings,
    sign_token: Callable[..., str],
) -> None:
    """同租户内不同用户（如 guest / 其他 user）严禁串读、续聊、取消或删除他人会话与审批单。"""
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'same_tenant_iso.db').as_posix()}"
    settings = jwt_settings.model_copy(
        update={
            "database_url": db_url,
            "checkpoint_backend": "sqlite",
            "enabled_extensions": "",
        }
    )
    domain_db, metrics_svc = await create_seeded_metrics_service(db_url)
    ckpt_store = SQLAlchemyCheckpointStore(db_url)
    report_svc = OpsReportService(domain_db, checkpoint_store=ckpt_store)
    app = create_app(
        settings,
        checkpoint_store=ckpt_store,
        metrics_service=metrics_svc,
        report_service=report_svc,
        llm_client=_make_hitl_llm(),
        auto_create_tables=True,
    )

    admin_a = {"Authorization": f"Bearer {sign_token(sub='admin', tenant_id='tenant-a', tenant_roles=['admin'])}"}
    user_a = {"Authorization": f"Bearer {sign_token(sub='analyst_a', tenant_id='tenant-a', tenant_roles=['user'])}"}
    user_b = {"Authorization": f"Bearer {sign_token(sub='analyst_b', tenant_id='tenant-a', tenant_roles=['user'])}"}
    guest_a = {"Authorization": f"Bearer {sign_token(sub='guest', tenant_id='tenant-a', tenant_roles=['guest'])}"}

    sid_admin = "sess_admin_private_1"
    sid_user = "sess_user_hitl_1"

    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
        ):
            # 1. admin 在 tenant-a 发起会话
            admin_turn = await client.post(
                "/api/v1/chat/sync",
                headers=admin_a,
                json={"session_id": sid_admin, "message": "你好"},
            )
            assert admin_turn.status_code == 200

            # 2. 同租户 guest 与其他 user 尝试读写/续聊/取消/删除 admin 会话 -> 全部 404
            for intruder_headers in (guest_a, user_b):
                for method, url, payload in [
                    ("GET", f"/api/v1/sessions/{sid_admin}", None),
                    ("GET", f"/api/v1/sessions/{sid_admin}/operations", None),
                    ("POST", f"/api/v1/sessions/{sid_admin}/cancel", {}),
                    ("DELETE", f"/api/v1/sessions/{sid_admin}", None),
                    ("POST", "/api/v1/chat/sync", {"session_id": sid_admin, "message": "劫持会话"}),
                    ("POST", "/api/v1/chat", {"session_id": sid_admin, "message": "劫持流式会话"}),
                ]:
                    resp = await client.request(method, url, headers=intruder_headers, json=payload)
                    assert resp.status_code == 404, (method, url, resp.status_code, resp.text)

            # 确认 admin 的会话完好无损
            admin_state = await client.get(f"/api/v1/sessions/{sid_admin}", headers=admin_a)
            assert admin_state.status_code == 200
            assert admin_state.json()["user_id"] == "admin"

            # 3. user_a 发起需审批复盘报告 -> 同租户 guest / user_b 不可窥探或审批（404）
            u_turn = await client.post(
                "/api/v1/chat",
                headers=user_a,
                json={"session_id": sid_user, "message": "生成并发布昨日运营复盘报告"},
            )
            assert u_turn.status_code == 200
            aid = next(d for n, d in _parse_sse(u_turn.text) if n == "approval_required")["data"]["approval_id"]

            for intruder_headers in (guest_a, user_b):
                for method, url, payload in [
                    ("GET", f"/api/v1/approvals/{sid_user}", None),
                    ("GET", f"/api/v1/approvals/{sid_user}/{aid}", None),
                    ("POST", "/api/v1/resume", {"session_id": sid_user, "approval_id": aid, "approved": True}),
                ]:
                    resp = await client.request(method, url, headers=intruder_headers, json=payload)
                    assert resp.status_code == 404, (method, url, resp.status_code, resp.text)

            # 同租户 admin 可查看并批准审批，但不能直接劫持 user_a 的对话发送消息
            admin_hijack = await client.post(
                "/api/v1/chat/sync",
                headers=admin_a,
                json={"session_id": sid_user, "message": "越权插话"},
            )
            assert admin_hijack.status_code == 404

            admin_view_appr = await client.get(f"/api/v1/approvals/{sid_user}", headers=admin_a)
            assert admin_view_appr.status_code == 200
            admin_approve = await client.post(
                "/api/v1/resume",
                headers=admin_a,
                json={"session_id": sid_user, "approval_id": aid, "approved": True, "stream": False},
            )
            assert admin_approve.status_code == 200

            # 审批后会话归属人仍锁定为 analyst_a，user_a 可正常查询快照并继续对话
            u_state = await client.get(f"/api/v1/sessions/{sid_user}", headers=user_a)
            assert u_state.status_code == 200
            assert u_state.json()["user_id"] == "analyst_a"
            u_followup = await client.post(
                "/api/v1/chat/sync",
                headers=user_a,
                json={"session_id": sid_user, "message": "你好"},
            )
            assert u_followup.status_code == 200

            # 在途取消管理器亦按租户+用户归属键隔离
            cancel_mgr = InMemorySessionCancelManager()
            ev = cancel_mgr.register("live_sid", owner_keys={"tenant-a:admin"})
            assert cancel_mgr.cancel("live_sid", owner_key="tenant-a:guest") is False
            assert cancel_mgr.cancel("live_sid", owner_key="tenant-b:admin") is False
            assert not ev.is_set()
            assert cancel_mgr.cancel("live_sid", owner_key="tenant-a:admin") is True
            assert ev.is_set()
    finally:
        await domain_db.dispose()
