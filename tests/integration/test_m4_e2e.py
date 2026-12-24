from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)
from sqlalchemy import func, select

from config.settings import get_settings
from core.checkpoint import SQLAlchemyCheckpointStore
from core.context import RuntimeContext
from domain.db import create_domain_db_resources
from domain.reports.models import OpsReportORM
from domain.reports.service import (
    ApprovalExecutionContext,
    OpsReportService,
    bind_approval_execution_context,
)
from domain.tools.reports import PUBLISH_REPORT_TOOL_NAME
from server.app import create_app


def _parse_sse(raw: str) -> list[tuple[str, dict]]:
    frames: list[tuple[str, dict]] = []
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


def _write_test_jwt_keys(tmp_path: Path) -> tuple[Path, callable]:
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pub_path = tmp_path / "m4_e2e_pub.pem"
    pub_path.write_bytes(priv.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo))
    priv_pem = priv.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())

    def _sign(*, sub: str, tenant_id: str, roles: list[str]) -> str:
        now = int(time.time())
        return jwt.encode(
            {
                "iss": "https://m4-e2e.local",
                "aud": "ops-m4-e2e",
                "iat": now,
                "nbf": now,
                "exp": now + 3600,
                "sub": sub,
                "tenant_id": tenant_id,
                "tenant_roles": roles,
            },
            priv_pem,
            algorithm="RS256",
        )

    return pub_path, _sign


@pytest.mark.integration
@pytest.mark.asyncio
async def test_m4_hitl_cross_process_restart_e2e(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """真实 PG16 + Qdrant + Ollama + DeepSeek 跨进程重启 HITL 发布与幂等验收。"""
    pg_url = os.getenv(
        "M4_TEST_DATABASE_URL",
        "postgresql+asyncpg://agent:agent@127.0.0.1:15432/agent",
    )
    monkeypatch.setenv("EMBEDDING_PROVIDER", "openai_compatible")
    monkeypatch.setenv(
        "EMBEDDING_BASE_URL",
        os.getenv("E2E_EMBEDDING_BASE_URL", "http://127.0.0.1:11434/v1"),
    )
    monkeypatch.setenv("EMBEDDING_MODEL", os.getenv("E2E_EMBEDDING_MODEL", "qwen3-embedding:0.6b"))
    monkeypatch.setenv("EMBEDDING_DIMS", os.getenv("E2E_EMBEDDING_DIMS", "1024"))
    monkeypatch.setenv(
        "EMBEDDING_QUERY_INSTRUCTION",
        os.getenv(
            "E2E_EMBEDDING_QUERY_INSTRUCTION",
            "Given a user question about e-commerce operations rules, metric definitions, or SOP policies, retrieve relevant passages that answer the question",
        ),
    )
    monkeypatch.setenv("QDRANT_URL", os.getenv("E2E_QDRANT_URL", "http://127.0.0.1:6333"))
    monkeypatch.setenv("QDRANT_COLLECTION", os.getenv("E2E_QDRANT_COLLECTION", "agent_knowledge_base"))

    base_settings = get_settings()
    if not base_settings.llm_api_key:
        pytest.skip("缺少真实 LLM_API_KEY，跳过 M4 端到端测试。")

    pub_path, sign = _write_test_jwt_keys(tmp_path)
    tenant_id = "tenant-a"
    run_tag = uuid.uuid4().hex[:8]
    sid_approve = f"sess_m4_ok_{run_tag}"
    sid_reject = f"sess_m4_rej_{run_tag}"

    settings = base_settings.model_copy(
        update={
            "app_env": "test",
            "auth_mode": "jwt",
            "auth_jwt_issuer": "https://m4-e2e.local",
            "auth_jwt_audience": "ops-m4-e2e",
            "auth_jwt_public_key_path": str(pub_path),
            "database_url": pg_url,
            "checkpoint_backend": "sqlalchemy",
            "llm_mock_mode": False,
            "enabled_extensions": "rag",
        }
    )

    user_headers = {"Authorization": f"Bearer {sign(sub='m4_analyst', tenant_id=tenant_id, roles=['user'])}"}
    admin_headers = {"Authorization": f"Bearer {sign(sub='m4_admin', tenant_id=tenant_id, roles=['admin'])}"}

    # === 进程 A：Turn 1 触发挂起（未批准前 published=0） ===
    app_a = create_app(settings, auto_create_tables=False)
    async with (
        app_a.router.lifespan_context(app_a),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app_a),
            base_url="http://test",
            timeout=90.0,
        ) as client_a,
    ):
        t1 = await client_a.post(
            "/api/v1/chat",
            headers=user_headers,
            json={
                "session_id": sid_approve,
                "message": (
                    "请先调用 get_metrics 查询昨天的运营数据，再调用 search_knowledge_base 检索"
                    "「净成交口径」，最后必须调用 publish_operations_report 提交一份标题为"
                    f"「M4验收复盘-{run_tag}」、period_label 为「昨天」、target_channel 为「管理层日报」"
                    "的复盘报告（不要只口头回答，必须实际调用 publish_operations_report 工具）。"
                ),
            },
        )
        assert t1.status_code == 200, t1.text
        frames_a = _parse_sse(t1.text)
        appr_frames = [d for n, d in frames_a if n == "approval_required"]
        assert appr_frames, f"未触发审批挂起，事件序列: {[n for n, _ in frames_a]}"
        approval_id = appr_frames[0]["data"]["approval_id"]
        pending_args = appr_frames[0]["data"]["arguments"]
        assert appr_frames[0]["data"]["tool_name"] == PUBLISH_REPORT_TOOL_NAME
        assert frames_a[-1][0] == "run_end"
        assert frames_a[-1][1]["data"]["status"] == "awaiting_approval"

    # 直查 PG16 核实进程 A 关闭后：pending_approval 存在且 published 为 0
    verify_db = create_domain_db_resources(settings, database_url=pg_url)
    try:
        async with verify_db.session_factory() as db:
            pending_rows = (
                await db.execute(
                    select(OpsReportORM).where(
                        OpsReportORM.tenant_id == tenant_id,
                        OpsReportORM.session_id == sid_approve,
                    )
                )
            ).scalars().all()
            assert len(pending_rows) == 1
            assert pending_rows[0].status == "pending_approval"
            assert pending_rows[0].published_at is None
    finally:
        await verify_db.dispose()

    # === 进程 B：全新 FastAPI 实例与连接池连同一 PG16 ===
    app_b = create_app(settings, auto_create_tables=False)
    async with (
        app_b.router.lifespan_context(app_b),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app_b),
            base_url="http://test",
            timeout=90.0,
        ) as client_b,
    ):
        resumed = await client_b.post(
            "/api/v1/resume",
            headers=admin_headers,
            json={
                "session_id": sid_approve,
                "approval_id": approval_id,
                "approved": True,
                "comment": "M4 跨进程验收批准",
                "stream": True,
            },
        )
        assert resumed.status_code == 200, resumed.text
        rframes = _parse_sse(resumed.text)
        rnames = [n for n, _ in rframes]
        assert "approval_resolved" in rnames
        assert "tool_result" in rnames
        assert "operations" in rnames
        assert "citations" in rnames
        assert rframes[-1][0] == "run_end"
        assert rframes[-1][1]["data"]["status"] == "completed"

        # 再次重放 /resume -> 被拒绝（404 NO_PENDING_APPROVAL）
        replay_http = await client_b.post(
            "/api/v1/resume",
            headers=admin_headers,
            json={
                "session_id": sid_approve,
                "approval_id": approval_id,
                "approved": True,
                "stream": False,
            },
        )
        assert replay_http.status_code == 404

        # 同会话追问「你好」-> 零串台
        greet = await client_b.post(
            "/api/v1/chat",
            headers=user_headers,
            json={"session_id": sid_approve, "message": "你好"},
        )
        assert greet.status_code == 200
        gframes = _parse_sse(greet.text)
        assert not any(n == "approval_required" for n, _ in gframes)
        assert next(d for n, d in gframes if n == "operations")["data"]["metrics"] == []
        assert next(d for n, d in gframes if n == "citations")["data"]["items"] == []
        assert next(d for n, d in gframes if n == "table_preview")["data"]["tables"] == []

        # === 拒绝分支 ===
        t1_rej = await client_b.post(
            "/api/v1/chat",
            headers=user_headers,
            json={
                "session_id": sid_reject,
                "message": (
                    "请直接调用 publish_operations_report 提交一份标题为"
                    f"「M4拒绝分支-{run_tag}」、period_label 为「昨天」、target_channel 为「管理层日报」、"
                    "content_markdown 为「待补充退款说明」的草稿报告。"
                ),
            },
        )
        assert t1_rej.status_code == 200
        rej_appr = next(d for n, d in _parse_sse(t1_rej.text) if n == "approval_required")["data"]
        rej_resp = await client_b.post(
            "/api/v1/resume",
            headers=admin_headers,
            json={
                "session_id": sid_reject,
                "approval_id": rej_appr["approval_id"],
                "approved": False,
                "comment": "退款归因未完善，拒绝发布",
                "stream": False,
            },
        )
        assert rej_resp.status_code == 200
        assert rej_resp.json()["decision"] == "rejected"

    # 直查 PG16 + 直接调用 OpsReportService.publish 验证严格幂等回放
    check_db = create_domain_db_resources(settings, database_url=pg_url)
    ckpt_check = SQLAlchemyCheckpointStore(pg_url)
    try:
        report_svc = OpsReportService(check_db, checkpoint_store=ckpt_check)
        admin_ctx = RuntimeContext(
            user_id="m4_admin", tenant_id=tenant_id, roles=("admin",), session_id=sid_approve
        )
        exec_ctx = ApprovalExecutionContext(
            tenant_id=tenant_id,
            session_id=sid_approve,
            approval_id=approval_id,
            requested_by="m4_analyst",
            tool_call_id="tc_replay",
        )
        with bind_approval_execution_context(exec_ctx):
            replayed = await report_svc.publish(
                admin_ctx,
                title=str(pending_args["title"]),
                period_label=str(pending_args["period_label"]),
                target_channel=str(pending_args["target_channel"]),
                content_markdown=str(pending_args["content_markdown"]),
                citations=pending_args.get("citations") if isinstance(pending_args.get("citations"), list) else [],
                metrics_snapshot=(
                    pending_args.get("metrics_snapshot")
                    if isinstance(pending_args.get("metrics_snapshot"), dict)
                    else {}
                ),
            )
        assert replayed["ok"] is True and replayed["replayed"] is True

        async with check_db.session_factory() as db:
            ok_rows = (
                await db.execute(
                    select(OpsReportORM).where(
                        OpsReportORM.tenant_id == tenant_id,
                        OpsReportORM.session_id == sid_approve,
                    )
                )
            ).scalars().all()
            assert len(ok_rows) == 1
            assert ok_rows[0].status == "published"
            assert ok_rows[0].created_by == "m4_analyst"
            assert ok_rows[0].approved_by == "m4_admin"
            assert ok_rows[0].published_at is not None

            rej_count = int(
                (
                    await db.execute(
                        select(func.count())
                        .select_from(OpsReportORM)
                        .where(
                            OpsReportORM.tenant_id == tenant_id,
                            OpsReportORM.session_id == sid_reject,
                            OpsReportORM.status == "rejected",
                        )
                    )
                ).scalar_one()
            )
            assert rej_count == 1
            print(
                f"[M4 E2E OK] approve_report={ok_rows[0].id} replayed={replayed['replayed']} "
                f"reject_count={rej_count}"
            )
    finally:
        await ckpt_check.close()
        await check_db.dispose()
