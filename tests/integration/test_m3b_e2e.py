from __future__ import annotations

import io
import json
import os
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)
from sqlalchemy import delete

from config.settings import Settings
from core.registry import registry
from domain.db import create_domain_db_resources
from domain.knowledge.service import KnowledgeService
from domain.metrics.models import DailyMetricORM
from domain.metrics.service import MetricsService, shanghai_today
from extensions.files import FilesConfig, FileStore, register_file_tools
from extensions.rag import RAGConfig
from scripts.dev_issue_jwt import issue_dev_jwt
from server.app import create_app


def _parse_sse(body: str) -> list[tuple[str, dict[str, Any]]]:
    frames: list[tuple[str, dict[str, Any]]] = []
    for block in body.split("\n\n"):
        name = "message"
        lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("event:"):
                name = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                lines.append(line.split(":", 1)[1].strip())
        if lines:
            frames.append((name, json.loads("\n".join(lines))))
    return frames


def _build_orders_csv() -> bytes:
    return (
        "order_id,channel,visitors,buyers,gmv\n"
        "1,自然流量,1000,60,12000\n"
        "2,广告流量,2000,60,18000\n"
        "3,自然流量,500,30,6500\n"
        "4,会员复购,400,32,9600\n"
        "5,广告流量,1000,30,9000\n"
    ).encode()


def _build_dual_sheet_xlsx() -> bytes:
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    ws1 = wb.active
    assert ws1 is not None
    ws1.title = "日常明细"
    ws1.append(["day", "orders", "amount"])
    ws1.append(["2026-12-19", 10, 1000.0])
    ws1.append(["2026-12-20", 20, 2500.0])

    ws2 = wb.create_sheet("活动汇总")
    ws2.append(["campaign", "visitors", "buyers", "net_gmv"])
    ws2.append(["暖冬促", 1000, 80, 16000.0])
    ws2.append(["老客券", 500, 50, 12000.0])
    ws2.append(["直播夜", 2000, 100, 21000.0])

    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_real_m3b_files_duckdb_pg16_deepseek_e2e(tmp_path: Path) -> None:
    pg_url = os.getenv(
        "E2E_DATABASE_URL",
        "postgresql+asyncpg://agent:agent@127.0.0.1:15432/agent",
    )
    qdrant_url = os.getenv("E2E_QDRANT_URL", "http://127.0.0.1:6333")
    emb_url = os.getenv("E2E_EMBEDDING_BASE_URL", "http://127.0.0.1:11434/v1")
    emb_model = os.getenv("E2E_EMBEDDING_MODEL", "qwen3-embedding:0.6b")
    emb_dims = int(os.getenv("E2E_EMBEDDING_DIMS", "1024"))
    emb_instruction = os.getenv(
        "E2E_EMBEDDING_QUERY_INSTRUCTION",
        "Given a user question about e-commerce operations rules, metric definitions, or SOP policies, retrieve relevant passages that answer the question",
    )

    env_settings = Settings()
    if not env_settings.llm_api_key:
        pytest.skip("缺少真实 LLM_API_KEY，跳过 M3b 端到端测试。")

    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    priv_path = tmp_path / "priv.pem"
    pub_path = tmp_path / "pub.pem"
    priv_path.write_bytes(priv.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    pub_path.write_bytes(
        priv.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    )

    issuer = "https://e2e-m3b-issuer.local"
    audience = "e2e-m3b-operations"
    tenant_id = "tenant-m3b-e2e"
    admin_token = issue_dev_jwt(
        private_key_path=priv_path,
        issuer=issuer,
        audience=audience,
        sub="m3b_admin",
        tenant_id=tenant_id,
        roles=["admin"],
        ttl_seconds=600,
    )
    headers = {"Authorization": f"Bearer {admin_token}"}

    settings = Settings(
        _env_file=None,
        app_env="dev",
        auth_mode="jwt",
        auth_jwt_issuer=issuer,
        auth_jwt_audience=audience,
        auth_jwt_public_key_path=str(pub_path),
        llm_api_key=env_settings.llm_api_key,
        llm_base_url=env_settings.llm_base_url,
        llm_model=env_settings.llm_model,
        llm_mock_mode=False,
        checkpoint_backend="sqlalchemy",
        database_url=pg_url,
        enabled_extensions="",
    )
    rag_cfg = RAGConfig(
        backend="qdrant",
        qdrant_url=qdrant_url,
        qdrant_collection="e2e_kb_active",
        qdrant_staging_collection="e2e_kb_staging",
        embedding_provider="openai_compatible",
        embedding_base_url=emb_url,
        embedding_model=emb_model,
        embedding_dims=emb_dims,
        embedding_query_instruction=emb_instruction,
        embedding_batch_size=8,
        embedding_timeout_seconds=60.0,
    )
    files_store = FileStore(FilesConfig(upload_dir=str(tmp_path / "m3b_uploads")))
    registered_file_tools = register_file_tools(registry, files_store)

    db = create_domain_db_resources(settings)
    metrics_svc = MetricsService(
        db, app_env="dev", llm_mock_mode=False, rag_enabled=True, today_fn=shanghai_today
    )
    kb_svc = KnowledgeService(db, rag_config=rag_cfg, upload_root=tmp_path / "kb_uploads")
    app = create_app(
        settings,
        files_store=files_store,
        knowledge_service=kb_svc,
        metrics_service=metrics_svc,
        auto_create_tables=False,
    )

    kb_id = ""
    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://test",
                timeout=120.0,
            ) as client,
        ):
            # 准备 M2 规则文档
            kb_resp = await client.post(
                "/api/v1/knowledge/bases",
                headers=headers,
                json={"name": "M3b规则库", "description": "净成交规则联调"},
            )
            assert kb_resp.status_code == 201, kb_resp.text
            kb_id = kb_resp.json()["kb_id"]
            rules_md = (
                "# 净成交统计口径\n\n"
                "净成交 GMV 等于已支付 GMV 减去取消订单金额、刷单测试单金额和已确认退款金额。\n"
            ).encode()
            up_doc = await client.post(
                f"/api/v1/knowledge/bases/{kb_id}/documents",
                headers=headers,
                files={"file": ("net_gmv_m3b.md", rules_md, "text/markdown")},
            )
            assert up_doc.status_code == 201
            doc_id = up_doc.json()["doc_id"]
            pub = await client.post(f"/api/v1/knowledge/documents/{doc_id}/publish", headers=headers)
            assert pub.status_code == 200

            # 1. 上传真实 CSV 与双 Sheet .xlsx
            up_csv = await client.post(
                "/api/v1/files/upload",
                headers=headers,
                data={"session_id": "m3b-e2e-chat"},
                files={"file": ("orders.csv", _build_orders_csv(), "text/csv")},
            )
            assert up_csv.status_code == 201, up_csv.text
            csv_ref = up_csv.json()
            assert csv_ref["metadata"]["row_count"] == 5

            up_xlsx = await client.post(
                "/api/v1/files/upload",
                headers=headers,
                data={"session_id": "m3b-e2e-chat"},
                files={
                    "file": (
                        "report.xlsx",
                        _build_dual_sheet_xlsx(),
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    )
                },
            )
            assert up_xlsx.status_code == 201, up_xlsx.text
            xlsx_ref = up_xlsx.json()
            assert xlsx_ref["metadata"]["sheet_names"] == ["日常明细", "活动汇总"]

            # 2. Turn 1：CSV 聚合统计与分组排名
            # 期望：广告流量=27000, 自然流量=18500, 会员复购=9600
            r1 = await client.post(
                "/api/v1/chat",
                headers=headers,
                json={
                    "session_id": "m3b-e2e-chat",
                    "attachments": [csv_ref, xlsx_ref],
                    "message": f"请使用 query_table 查询附件 {csv_ref['attachment_id']}（orders.csv），按 channel 汇总 gmv 总和并按总额降序排名。",
                },
            )
            assert r1.status_code == 200
            frames1 = _parse_sse(r1.text)
            text1 = next(d for n, d in frames1 if n == "text_done")["data"]["content"]
            tbl1 = next(d for n, d in frames1 if n == "table_preview")
            assert tbl1["scope"] == "turn"
            assert len(tbl1["data"]["tables"]) >= 1
            assert tbl1["data"]["tables"][0]["engine"] == "duckdb"
            assert "27000" in text1 or "27,000" in text1
            assert "18500" in text1 or "18,500" in text1

            # 3. Turn 2：切换 .xlsx 第二个工作表「活动汇总」
            # 期望：活动汇总 net_gmv 总和 = 16000 + 12000 + 21000 = 49000
            r2 = await client.post(
                "/api/v1/chat",
                headers=headers,
                json={
                    "session_id": "m3b-e2e-chat",
                    "message": f"请查询 Excel 附件 {xlsx_ref['attachment_id']}（report.xlsx）中的「活动汇总」工作表，汇总所有活动的 net_gmv 总和与按活动转化率（buyers/visitors）排名。",
                },
            )
            assert r2.status_code == 200
            frames2 = _parse_sse(r2.text)
            text2 = next(d for n, d in frames2 if n == "text_done")["data"]["content"]
            tbl2 = next(d for n, d in frames2 if n == "table_preview")
            assert any(t.get("sheet_name") == "活动汇总" for t in tbl2["data"]["tables"])
            assert "49000" in text2 or "49,000" in text2

            # 4. Turn 3：结合 M2 规则库追问口径并命中 [S1]
            r3 = await client.post(
                "/api/v1/chat",
                headers=headers,
                json={
                    "session_id": "m3b-e2e-chat",
                    "message": "请查询知识库说明净成交 GMV 统计口径是什么，并标注引用编号。",
                },
            )
            assert r3.status_code == 200
            frames3 = _parse_sse(r3.text)
            cite3 = next(d for n, d in frames3 if n == "citations")
            text3 = next(d for n, d in frames3 if n == "text_done")["data"]["content"]
            assert len(cite3["data"]["items"]) >= 1
            assert "[S1]" in text3

            # 5. Turn 4：追问「你好」零串台
            r4 = await client.post(
                "/api/v1/chat",
                headers=headers,
                json={"session_id": "m3b-e2e-chat", "message": "你好"},
            )
            assert r4.status_code == 200
            frames4 = _parse_sse(r4.text)
            assert next(d for n, d in frames4 if n == "table_preview")["data"]["tables"] == []
            assert next(d for n, d in frames4 if n == "operations")["data"]["metrics"] == []
            assert next(d for n, d in frames4 if n == "citations")["data"]["items"] == []

            # 6. 删除 CSV 附件后再查，必须报错/提示不存在
            del_r = await client.delete(f"/api/v1/files/{csv_ref['attachment_id']}", headers=headers)
            assert del_r.status_code == 200 and del_r.json()["deleted"] is True

            r5 = await client.post(
                "/api/v1/chat",
                headers=headers,
                json={
                    "session_id": "m3b-e2e-after-del",
                    "message": f"请用 query_table 查询附件 {csv_ref['attachment_id']} 的总行数。",
                },
            )
            assert r5.status_code == 200
            frames5 = _parse_sse(r5.text)
            text5 = next(d for n, d in frames5 if n == "text_done")["data"]["content"]
            assert any(k in text5 for k in ("不存在", "未找到", "已删除", "找不到", "无法"))

            if kb_id:
                await client.delete(f"/api/v1/knowledge/bases/{kb_id}?force=true", headers=headers)
    finally:
        for tname in registered_file_tools:
            registry.unregister_tool(tname)
        async with db.session_factory() as session:
            await session.execute(
                delete(DailyMetricORM).where(DailyMetricORM.tenant_id == tenant_id)
            )
            await session.commit()
        await db.dispose()
