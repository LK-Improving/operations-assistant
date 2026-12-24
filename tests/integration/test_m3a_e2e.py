from __future__ import annotations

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
from domain.db import create_domain_db_resources
from domain.knowledge.service import KnowledgeService
from domain.metrics.models import DailyMetricORM
from domain.metrics.service import MetricsService, shanghai_today
from extensions.rag import RAGConfig
from scripts.dev_issue_jwt import issue_dev_jwt
from server.app import create_app

SAMPLE_CSV = Path(__file__).resolve().parents[2] / "scripts" / "samples" / "ops_metrics_30d.csv"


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


@pytest.mark.integration
@pytest.mark.asyncio
async def test_real_m3a_pg16_qdrant_ollama_deepseek_e2e(tmp_path: Path) -> None:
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
        pytest.skip("缺少真实 LLM_API_KEY，跳过 M3a 端到端测试。")

    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    priv_path = tmp_path / "priv.pem"
    pub_path = tmp_path / "pub.pem"
    priv_path.write_bytes(
        priv.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    )
    pub_path.write_bytes(
        priv.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    )

    issuer = "https://e2e-m3a-issuer.local"
    audience = "e2e-m3a-operations"
    tenant_id = "tenant-m3a-e2e"
    admin_token = issue_dev_jwt(
        private_key_path=priv_path,
        issuer=issuer,
        audience=audience,
        sub="e2e_admin",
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

    db = create_domain_db_resources(settings)
    metrics_svc = MetricsService(
        db,
        app_env="dev",
        llm_mock_mode=False,
        rag_enabled=True,
        today_fn=shanghai_today,
    )
    kb_svc = KnowledgeService(db, rag_config=rag_cfg, upload_root=tmp_path / "uploads")
    app = create_app(
        settings,
        knowledge_service=kb_svc,
        metrics_service=metrics_svc,
        auto_create_tables=False,
    )

    kb_id = ""
    try:
        # 1. 幂等导入两次
        for _ in range(2):
            res = await metrics_svc.import_csv_file(
                tenant_id=tenant_id,
                ingested_by="m3a-e2e",
                csv_path=SAMPLE_CSV,
                anchor_date=shanghai_today(),
                data_source_label="PostgreSQL",
            )
            assert res.imported_days == 31
            assert res.imported_channel_rows == 124

        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://test",
                timeout=120.0,
            ) as client,
        ):
            # 2. 上传并发布 M2 净成交口径规则文档
            kb_resp = await client.post(
                "/api/v1/knowledge/bases",
                headers=headers,
                json={"name": "M3a口径规则库", "description": "真实 PG16+Qdrant+Ollama 联调"},
            )
            assert kb_resp.status_code == 201, kb_resp.text
            kb_id = kb_resp.json()["kb_id"]
            rules_md = (
                "# 运营核心口径规则\n\n"
                "## 净成交 GMV 核算口径\n\n"
                "净成交 GMV 等于自然日内已支付 GMV 扣除取消订单金额、刷单测试单金额与已确认退款金额。\n"
                "支付买家数同样已剔除取消单与刷单测试单。\n"
            ).encode()
            up = await client.post(
                f"/api/v1/knowledge/bases/{kb_id}/documents",
                headers=headers,
                files={"file": ("net_gmv_rules.md", rules_md, "text/markdown")},
            )
            assert up.status_code == 201, up.text
            doc_id = up.json()["doc_id"]
            pub = await client.post(f"/api/v1/knowledge/documents/{doc_id}/publish", headers=headers)
            assert pub.status_code == 200 and pub.json()["status"] == "published"

            # 3. 概览页直连接口 + 脱敏状态 + 超范围日期 found=false
            st = await client.get("/api/v1/metrics/status", headers=headers)
            assert st.status_code == 200
            st_body = st.json()
            assert st_body["connected"] is True and st_body["dialect"] == "postgresql"
            assert st_body["total_days"] == 31
            assert st_body["embedding_model"] == emb_model
            assert st_body["embedding_dims"] == emb_dims
            assert "agent:agent" not in st.text and "15432" not in st.text

            ov = await client.get("/api/v1/metrics/overview?date=昨天", headers=headers)
            assert ov.status_code == 200
            ov_body = ov.json()
            assert ov_body["found"] is True
            assert ov_body["gmv_yuan"] == 118500
            assert ov_body["net_gmv_yuan"] == 110000
            assert ov_body["gmv_change_pct"] == 8.15
            assert ov_body["conversion_change_pp"] == 0.04

            oor = await client.get("/api/v1/metrics/overview?date=2020-01-01", headers=headers)
            assert oor.status_code == 200 and oor.json()["found"] is False
            assert oor.json()["gmv_yuan"] is None

            tr = await client.get("/api/v1/metrics/trend?days=30", headers=headers)
            assert tr.status_code == 200
            assert len(tr.json()["points"]) == 30
            assert tr.json()["summary"]["weighted_conversion_pct"] is not None

            ch = await client.get("/api/v1/metrics/channels?date=今天", headers=headers)
            assert ch.status_code == 200
            assert len(ch.json()["channels"]) == 4
            assert ch.json()["conversion_analysis"]["status"] == "ok"

            kb_stats = await client.get("/api/v1/knowledge/stats", headers=headers)
            assert kb_stats.status_code == 200
            assert kb_stats.json()["scope"] == "all"
            assert kb_stats.json()["published"] == 1

            # 4. Turn 1：昨日指标与今日转化率下降归因（无 ```json 重复块 + 精确数字）
            r1 = await client.post(
                "/api/v1/chat",
                headers=headers,
                json={
                    "session_id": "m3a-e2e-chat",
                    "message": "为什么今天转化率下降？",
                },
            )
            assert r1.status_code == 200
            frames1 = _parse_sse(r1.text)
            text1 = next(d for n, d in frames1 if n == "text_done")["data"]["content"]
            ops1 = next(d for n, d in frames1 if n == "operations")
            assert "```json" not in text1
            assert ops1["scope"] == "turn"
            assert ops1["data"]["metrics"][0]["gmv_yuan"] == 124800
            assert ops1["data"]["metrics"][0]["conversion_change_pp"] == -0.5
            assert ops1["data"]["conversion"]["status"] == "ok"

            # 5. Turn 2：结合 M2 规则库提问净成交口径（真实数据 + [S1] 引用）
            r2 = await client.post(
                "/api/v1/chat",
                headers=headers,
                json={
                    "session_id": "m3a-e2e-chat",
                    "message": "请结合知识库中的净成交统计口径，告诉我昨天的净成交额是多少并标注引用编号。",
                },
            )
            assert r2.status_code == 200
            frames2 = _parse_sse(r2.text)
            text2 = next(d for n, d in frames2 if n == "text_done")["data"]["content"]
            cite2 = next(d for n, d in frames2 if n == "citations")
            ops2 = next(d for n, d in frames2 if n == "operations")
            assert "```json" not in text2
            assert ops2["data"]["metrics"][0]["net_gmv_yuan"] == 110000
            assert len(cite2["data"]["items"]) >= 1
            assert "[S1]" in text2

            # 6. Turn 3：追问「你好」零串台
            r3 = await client.post(
                "/api/v1/chat",
                headers=headers,
                json={"session_id": "m3a-e2e-chat", "message": "你好"},
            )
            assert r3.status_code == 200
            frames3 = _parse_sse(r3.text)
            ops3 = next(d for n, d in frames3 if n == "operations")
            cite3 = next(d for n, d in frames3 if n == "citations")
            assert ops3["data"]["metrics"] == []
            assert cite3["data"]["items"] == []

            # 7. 对话超范围日期返回 found=false，绝不编造数字
            r4 = await client.post(
                "/api/v1/chat",
                headers=headers,
                json={"session_id": "m3a-e2e-oor", "message": "查询 2020-01-01 的运营指标"},
            )
            assert r4.status_code == 200
            frames4 = _parse_sse(r4.text)
            text4 = next(d for n, d in frames4 if n == "text_done")["data"]["content"]
            ops4 = next(d for n, d in frames4 if n == "operations")
            assert ops4["data"]["metrics"] == []
            assert "暂无" in text4 or "没有" in text4 or "未" in text4

            # 清理测试 KB
            if kb_id:
                await client.delete(f"/api/v1/knowledge/bases/{kb_id}?force=true", headers=headers)
    finally:
        async with db.session_factory() as session:
            await session.execute(
                delete(DailyMetricORM).where(DailyMetricORM.tenant_id == tenant_id)
            )
            await session.commit()
        await db.dispose()
