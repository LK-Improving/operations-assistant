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

from config.settings import Settings
from domain.db import create_domain_db_resources
from domain.knowledge.service import KnowledgeService
from extensions.rag import EmbeddingDimensionMismatchError, RAGConfig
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


@pytest.mark.integration
@pytest.mark.asyncio
async def test_real_pg16_qdrant_ollama_deepseek_knowledge_e2e(tmp_path: Path) -> None:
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

    # 读取本地真实 LLM 配置（不打印或泄露密钥）
    env_settings = Settings()
    if not env_settings.llm_api_key:
        pytest.skip("缺少真实 LLM_API_KEY，跳过端到端 DeepSeek 测试。")

    # 生成临时 2048 位 RSA 密钥对签发短期 admin JWT（不修改全局 .env）
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    priv_path = tmp_path / "priv.pem"
    pub_path = tmp_path / "pub.pem"
    priv_path.write_bytes(
        priv.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    )
    pub_path.write_bytes(priv.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo))

    issuer = "https://e2e-issuer.local"
    audience = "e2e-operations"
    admin_token = issue_dev_jwt(
        private_key_path=priv_path,
        issuer=issuer,
        audience=audience,
        sub="e2e_admin",
        tenant_id="tenant-e2e",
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

    upload_dir = tmp_path / "uploads"
    kb_id = ""
    doc_id = ""

    # 1. 第 1 个进程实例：建库 -> 上传真实运营规则文档 -> 发布 -> 检索调试命中三路分数 -> 对话同义改写 + 「你好」防串台
    db1 = create_domain_db_resources(settings)
    svc1 = KnowledgeService(db1, rag_config=rag_cfg, upload_root=upload_dir)
    app1 = create_app(settings, knowledge_service=svc1, auto_create_tables=False)
    async with (
        app1.router.lifespan_context(app1),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app1), base_url="http://test", timeout=120.0) as client,
    ):
        kb_resp = await client.post(
            "/api/v1/knowledge/bases",
            headers=headers,
            json={"name": "E2E运营规则库", "description": "PG16+Qdrant+Ollama真实链路"},
        )
        assert kb_resp.status_code == 201, kb_resp.text
        kb_id = kb_resp.json()["kb_id"]

        rules_md = (
            "# 电商运营核心规则手册\n\n"
            "## 1. 净成交GMV核算口径\n\n"
            "净成交GMV等于自然日内已支付订单总额，剔除取消订单、刷单测试单以及已确认退款金额。\n\n"
            "## 2. 异常大额退款审批阈值\n\n"
            "单笔退款申请金额大于 5000 元时，系统不得自动放行，必须提交运营主管与财务双人复核审批。\n"
        ).encode()
        up = await client.post(
            f"/api/v1/knowledge/bases/{kb_id}/documents",
            headers=headers,
            files={"file": ("ops_rules_e2e.md", rules_md, "text/markdown")},
        )
        assert up.status_code == 201, up.text
        doc_data = up.json()
        doc_id = doc_data["doc_id"]
        assert doc_data["status"] == "indexed", doc_data
        assert doc_data["embedding_model"] == emb_model
        assert doc_data["embedding_dims"] == emb_dims

        # 未发布不可在正式检索命中
        before_pub = await client.post(
            "/api/v1/knowledge/search",
            headers=headers,
            json={"kb_id": kb_id, "query": "净成交GMV 退款审批阈值", "include_indexed": False},
        )
        assert before_pub.status_code == 200
        assert before_pub.json()["hits"] == []

        # staging 预览可见三路真实分数
        preview = await client.post(
            "/api/v1/knowledge/search",
            headers=headers,
            json={"kb_id": kb_id, "query": "净成交GMV 退款审批阈值", "include_indexed": True},
        )
        assert preview.status_code == 200
        p_hit = preview.json()["hits"][0]
        assert p_hit["doc_status"] == "indexed"
        assert p_hit["bm25_score"] > 0
        assert p_hit["vector_score"] > 0
        assert p_hit["fused_score"] > 0

        # 发布
        pub = await client.post(f"/api/v1/knowledge/documents/{doc_id}/publish", headers=headers)
        assert pub.status_code == 200, pub.text
        assert pub.json()["status"] == "published"

        # 检索调试正式命中（关键词 + 语义向量 + RRF 三路分数）
        dbg = await client.post(
            "/api/v1/knowledge/search",
            headers=headers,
            json={"kb_id": kb_id, "query": "净成交GMV 退款审批阈值", "include_indexed": False},
        )
        assert dbg.status_code == 200
        d_hit = dbg.json()["hits"][0]
        assert d_hit["doc_status"] == "published"
        assert d_hit["bm25_score"] > 0
        assert d_hit["vector_score"] > 0
        assert d_hit["fused_score"] > 0

        # 同义改写提问（真实 DeepSeek + 真实 Ollama Embedding + 真实 Qdrant）
        r1 = await client.post(
            "/api/v1/chat",
            headers=headers,
            json={
                "session_id": "e2e-kb-chat-1",
                "message": "按公司规则，扣除退货退款后的销售额怎么统计？多大额度的退款单必须人工复审？请查询知识库并标注引用编号。",
            },
        )
        assert r1.status_code == 200
        frames1 = _parse_sse(r1.text)
        cite1 = next(d for n, d in frames1 if n == "citations")
        text1 = next(d for n, d in frames1 if n == "text_done")["data"]["content"]
        tool_results1 = [d for n, d in frames1 if n == "tool_result" and d.get("data", {}).get("tool_name") == "search_knowledge_base"]
        assert tool_results1, f"未触发 search_knowledge_base: {frames1}"
        assert cite1["scope"] == "turn"
        assert len(cite1["data"]["items"]) >= 1
        assert "[S1]" in text1 or "5000" in text1

        # 第 2 轮发「你好」确认引用胶囊不串台
        r2 = await client.post(
            "/api/v1/chat",
            headers=headers,
            json={"session_id": "e2e-kb-chat-1", "message": "你好"},
        )
        assert r2.status_code == 200
        frames2 = _parse_sse(r2.text)
        cite2 = next(d for n, d in frames2 if n == "citations")
        assert cite2["run_id"] != cite1["run_id"]
        assert cite2["data"]["items"] == []
    await db1.dispose()

    # 2. 模拟进程重启：全新 KnowledgeService（空 BM25）连同一 PG16 + Qdrant -> BM25 预热 + 向量混合检索依然命中
    db2 = create_domain_db_resources(settings)
    svc2 = KnowledgeService(db2, rag_config=rag_cfg, upload_root=upload_dir)
    app2 = create_app(settings, knowledge_service=svc2, auto_create_tables=False)
    async with (
        app2.router.lifespan_context(app2),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app2), base_url="http://test", timeout=120.0) as client,
    ):
        assert svc2.bm25_chunk_count() >= 1
        restarted = await client.post(
            "/api/v1/knowledge/search",
            headers=headers,
            json={"kb_id": kb_id, "query": "净成交GMV 退款审批阈值"},
        )
        assert restarted.status_code == 200
        r_hit = restarted.json()["hits"][0]
        assert r_hit["bm25_score"] > 0
        assert r_hit["vector_score"] > 0
        assert r_hit["fused_score"] > 0

        # 下架后检索不到
        dis = await client.post(f"/api/v1/knowledge/documents/{doc_id}/disable", headers=headers)
        assert dis.status_code == 200 and dis.json()["status"] == "disabled"
        gone = await client.post(
            "/api/v1/knowledge/search",
            headers=headers,
            json={"kb_id": kb_id, "query": "净成交GMV 退款审批阈值"},
        )
        assert gone.status_code == 200 and gone.json()["hits"] == []

        # 清理 E2E 测试知识库
        cleanup = await client.delete(f"/api/v1/knowledge/bases/{kb_id}?force=true", headers=headers)
        assert cleanup.status_code == 200 and cleanup.json()["deleted"] is True
    await db2.dispose()

    # 3. 校验维度不一致启动拒绝混写（1536 维 vs 已有 1024 维 Collection）
    bad_rag_cfg = rag_cfg.model_copy(update={"embedding_dims": 1536, "embedding_model": "cloud-1536d"})
    db3 = create_domain_db_resources(settings)
    svc3 = KnowledgeService(db3, rag_config=bad_rag_cfg, upload_root=upload_dir)
    with pytest.raises(EmbeddingDimensionMismatchError):
        await svc3.startup()
    await svc3.shutdown()
    await db3.dispose()
