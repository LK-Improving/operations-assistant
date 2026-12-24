from __future__ import annotations

import json
import secrets
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from config.settings import Settings
from core.context import RuntimeContext
from core.llm import LLMClient, LLMResponse, LLMStreamChunk, ToolCallRequest
from domain.db import create_domain_db_resources
from domain.knowledge.service import KnowledgeService, sanitize_error_message
from extensions.rag import (
    BaseEmbeddingProvider,
    EmbeddingConfigError,
    EmbeddingDimensionMismatchError,
    OpenAICompatibleEmbeddingProvider,
    RAGConfig,
)
from extensions.rag.engines import tokenize_text
from server.app import create_app


class _StubEmbedder(BaseEmbeddingProvider):
    """仅用于离线单测的确定性向量桩（严禁用于生产运行态）。"""

    def __init__(self, *, model: str = "stub-embed-v1", dims: int = 32) -> None:
        self._model = model
        self._dims = dims

    @property
    def dims(self) -> int:
        return self._dims

    @property
    def model_name(self) -> str:
        return self._model

    def embed(self, text: str) -> list[float]:
        vec = [0.0] * self._dims
        for tok in tokenize_text(text):
            vec[hash(tok) % self._dims] += 1.0
        norm = sum(x * x for x in vec) ** 0.5
        if norm <= 0:
            vec[0] = 1.0
            return vec
        return [x / norm for x in vec]


def _make_rag_cfg(qdrant_dir: Path, *, dims: int = 32) -> RAGConfig:
    return RAGConfig(
        backend="qdrant",
        qdrant_path=str(qdrant_dir),
        qdrant_collection="test_kb_active",
        qdrant_staging_collection="test_kb_staging",
        embedding_provider="openai_compatible",
        embedding_base_url="http://127.0.0.1:11434/v1",
        embedding_model="stub-embed-v1",
        embedding_dims=dims,
    )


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


class _RagScriptedLLM(LLMClient):
    """第 1 轮触发 search_knowledge_base 并引用 [S1] + 一个幻觉 [S99]；第 2 轮闲聊。"""

    def __init__(self) -> None:
        super().__init__(mock_mode=False, api_key="", model="scripted-rag")
        self.step = 0

    async def astream_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        **kwargs: object,
    ) -> AsyncIterator[LLMStreamChunk]:
        del tools, kwargs
        self.step += 1
        last_user = next(
            (str(m.get("content", "")) for m in reversed(messages) if m.get("role") == "user"),
            "",
        )
        if "你好" in last_user:
            content = "你好！请问想了解哪项运营规则或指标？"
            yield LLMStreamChunk(type="text_delta", delta=content)
            yield LLMStreamChunk(
                type="done",
                response=LLMResponse(content=content, finish_reason="stop", model="scripted-rag"),
            )
            return

        has_rag_tool = any(
            m.get("role") == "tool" and m.get("name") == "search_knowledge_base"
            for m in messages
        )
        if not has_rag_tool:
            resp = LLMResponse(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="tc_rag_1",
                        name="search_knowledge_base",
                        arguments={"query": "退款扣减成交额与大额复核阈值", "top_k": 3},
                        arguments_raw='{"query":"退款扣减成交额与大额复核阈值","top_k":3}',
                    )
                ],
                finish_reason="tool_calls",
                model="scripted-rag",
            )
            yield LLMStreamChunk(type="done", response=resp)
            return

        answer = "按规则净成交额剔除已取消与退款订单，单笔退款超 5000 元需人工审批 [S1] [S99]。"
        yield LLMStreamChunk(type="text_delta", delta=answer)
        yield LLMStreamChunk(
            type="done",
            response=LLMResponse(content=answer, finish_reason="stop", model="scripted-rag"),
        )


def test_embedding_provider_instruction_prefix_only_on_query() -> None:
    provider = OpenAICompatibleEmbeddingProvider(
        base_url="http://127.0.0.1:11434/v1",
        model="qwen3-embedding:0.6b",
        dims=1024,
        query_instruction="Retrieve relevant operations policy passages",
    )
    assert provider.format_query_text("退款怎么算") == (
        "Instruct: Retrieve relevant operations policy passages\nQuery:退款怎么算"
    )
    with pytest.raises(EmbeddingConfigError):
        OpenAICompatibleEmbeddingProvider(
            base_url="https://api.example.com/v1",
            model="text-embedding-3-small",
            api_key="",
            dims=1536,
        )


def test_sanitize_error_message_scrubs_secrets_and_paths() -> None:
    raw = "Fail sk-abc123456789 Bearer eyJaaa.bbb.ccc postgresql+asyncpg://u:p@db/x C:\\Users\\LK\\secret.env\ntraceback"
    cleaned = sanitize_error_message(raw)
    assert "sk-abc" not in cleaned
    assert "eyJaaa" not in cleaned
    assert "postgresql+asyncpg" not in cleaned
    assert "C:\\Users\\LK" not in cleaned
    assert "traceback" not in cleaned


@pytest.mark.asyncio
async def test_knowledge_lifecycle_isolation_restart_and_turn_citations(
    jwt_settings: Settings,
    sign_token: Callable[..., str],
    tmp_path: Path,
) -> None:
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'kb_test.db').as_posix()}"
    qdrant_dir = tmp_path / "qdrant_local"
    upload_dir = tmp_path / "uploads"
    settings = jwt_settings.model_copy(update={"database_url": db_url})

    admin_a = {"Authorization": f"Bearer {sign_token(sub='adm_a', tenant_id='tenant-a', tenant_roles=['admin'])}"}
    user_a = {"Authorization": f"Bearer {sign_token(sub='usr_a', tenant_id='tenant-a', tenant_roles=['user'])}"}
    admin_b = {"Authorization": f"Bearer {sign_token(sub='adm_b', tenant_id='tenant-b', tenant_roles=['admin'])}"}

    # 1. 第一个服务实例：建库 -> 上传 -> staging 预览 -> 发布 -> 检索 -> 2 轮对话 -> 验证 citation 隔离
    db1 = create_domain_db_resources(settings)
    await db1.create_tables_for_tests()
    kb_svc1 = KnowledgeService(
        db1,
        rag_config=_make_rag_cfg(qdrant_dir),
        embedder=_StubEmbedder(model="stub-embed-v1", dims=32),
        upload_root=upload_dir,
    )
    app1 = create_app(
        settings,
        llm_client=_RagScriptedLLM(),
        knowledge_service=kb_svc1,
        auto_create_tables=True,
    )
    async with (
        app1.router.lifespan_context(app1),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app1), base_url="http://test") as client,
    ):
        # 普通用户建库被拒 403
        assert (
            await client.post("/api/v1/knowledge/bases", headers=user_a, json={"name": "forbidden"})
        ).status_code == 403

        # 管理员创建知识库
        kb_resp = await client.post(
            "/api/v1/knowledge/bases",
            headers=admin_a,
            json={"name": "运营规则库", "description": "口径与复核"},
        )
        assert kb_resp.status_code == 201
        kb_id = kb_resp.json()["kb_id"]

        # 跨租户不可见 404
        assert (await client.get(f"/api/v1/knowledge/bases/{kb_id}", headers=admin_b)).status_code == 404

        # 上传运营规则文档 -> 自动 parsing -> indexed（尚未发布）
        doc_md = (
            "# 净成交核算规则\n\n"
            "净成交GMV计算口径：支付完成订单金额减去已取消与退款金额。\n\n"
            "大额异常订单人工复核阈值：单笔退款超过 5000 元必须人工审批。"
        ).encode()
        up = await client.post(
            f"/api/v1/knowledge/bases/{kb_id}/documents",
            headers=admin_a,
            files={"file": ("ops_rules.md", doc_md, "text/markdown")},
        )
        assert up.status_code == 201
        doc_id = up.json()["doc_id"]
        assert up.json()["status"] == "indexed"
        assert up.json()["chunk_count"] >= 1

        # 未发布文档：默认检索调试不可见；普通用户 include_indexed=true 返回 403；admin 预览可见
        pub_only = await client.post(
            "/api/v1/knowledge/search",
            headers=admin_a,
            json={"kb_id": kb_id, "query": "净成交GMV 退款", "include_indexed": False},
        )
        assert pub_only.status_code == 200 and pub_only.json()["hits"] == []

        assert (
            await client.post(
                "/api/v1/knowledge/search",
                headers=user_a,
                json={"kb_id": kb_id, "query": "净成交GMV", "include_indexed": True},
            )
        ).status_code == 403

        preview = await client.post(
            "/api/v1/knowledge/search",
            headers=admin_a,
            json={"kb_id": kb_id, "query": "净成交GMV 退款", "include_indexed": True},
        )
        assert preview.status_code == 200
        assert len(preview.json()["hits"]) >= 1
        assert preview.json()["hits"][0]["doc_status"] == "indexed"
        assert preview.json()["hits"][0]["bm25_score"] > 0
        assert preview.json()["hits"][0]["vector_score"] > 0

        # 发布文档
        pub = await client.post(f"/api/v1/knowledge/documents/{doc_id}/publish", headers=admin_a)
        assert pub.status_code == 200 and pub.json()["status"] == "published"

        # 正式检索命中三路分数
        hit_resp = await client.post(
            "/api/v1/knowledge/search",
            headers=user_a,
            json={"kb_id": kb_id, "query": "净成交GMV 退款", "include_indexed": False},
        )
        assert hit_resp.status_code == 200
        hit = hit_resp.json()["hits"][0]
        assert hit["doc_status"] == "published"
        assert hit["bm25_score"] > 0
        assert hit["vector_score"] > 0
        assert hit["fused_score"] > 0

        # 跨租户检索隔离（tenant-b 搜不到 tenant-a）
        b_hit = await client.post(
            "/api/v1/knowledge/search",
            headers=admin_b,
            json={"query": "净成交GMV 退款"},
        )
        assert b_hit.status_code == 200 and b_hit.json()["hits"] == []

        # 对话第 1 轮：命中 [S1]，剥离幻觉 [S99]；第 2 轮「你好」引用不串台
        r1 = await client.post(
            "/api/v1/chat",
            headers=user_a,
            json={"session_id": "rag-sse-1", "message": "净成交 GMV 统计口径是什么？"},
        )
        assert r1.status_code == 200
        frames1 = _parse_sse(r1.text)
        cite1 = next(d for n, d in frames1 if n == "citations")
        text1 = next(d for n, d in frames1 if n == "text_done")["data"]["content"]
        assert "[S1]" in text1 and "[S99]" not in text1
        assert cite1["scope"] == "turn"
        assert len(cite1["data"]["items"]) == 1
        assert cite1["data"]["items"][0]["id"] == "S1"
        assert "S99" in cite1["data"]["invalid_citations"]

        r2 = await client.post(
            "/api/v1/chat",
            headers=user_a,
            json={"session_id": "rag-sse-1", "message": "你好"},
        )
        assert r2.status_code == 200
        frames2 = _parse_sse(r2.text)
        cite2 = next(d for n, d in frames2 if n == "citations")
        assert cite2["run_id"] != cite1["run_id"]
        assert cite2["data"]["items"] == []
    await db1.dispose()

    # 2. 模拟进程重启：全新实例 + 空 BM25 -> startup 从 DB 预热 -> 混合检索依然命中
    db2 = create_domain_db_resources(settings)
    kb_svc2 = KnowledgeService(
        db2,
        rag_config=_make_rag_cfg(qdrant_dir),
        embedder=_StubEmbedder(model="stub-embed-v1", dims=32),
        upload_root=upload_dir,
    )
    app2 = create_app(settings, knowledge_service=kb_svc2, auto_create_tables=True)
    async with (
        app2.router.lifespan_context(app2),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app2), base_url="http://test") as client,
    ):
        assert kb_svc2.bm25_chunk_count() >= 1
        after_restart = await client.post(
            "/api/v1/knowledge/search",
            headers=user_a,
            json={"kb_id": kb_id, "query": "净成交GMV 退款"},
        )
        assert after_restart.status_code == 200
        rhit = after_restart.json()["hits"][0]
        assert rhit["bm25_score"] > 0 and rhit["vector_score"] > 0

        # 下架文档后立即检索不到
        dis = await client.post(f"/api/v1/knowledge/documents/{doc_id}/disable", headers=admin_a)
        assert dis.status_code == 200 and dis.json()["status"] == "disabled"
        after_disable = await client.post(
            "/api/v1/knowledge/search",
            headers=user_a,
            json={"kb_id": kb_id, "query": "净成交GMV 退款"},
        )
        assert after_disable.status_code == 200 and after_disable.json()["hits"] == []

        # 删除文档同步清理原文件
        deleted = await client.delete(f"/api/v1/knowledge/documents/{doc_id}", headers=admin_a)
        assert deleted.status_code == 200 and deleted.json()["deleted"] is True
        assert list(upload_dir.rglob("*.md")) == []
    await db2.dispose()

    # 3. 维度不一致启动 fail-closed（严禁混写）
    db3 = create_domain_db_resources(settings)
    kb_svc3 = KnowledgeService(
        db3,
        rag_config=_make_rag_cfg(qdrant_dir, dims=64),
        embedder=_StubEmbedder(model="stub-other-64d", dims=64),
        upload_root=upload_dir,
    )
    with pytest.raises(EmbeddingDimensionMismatchError):
        await kb_svc3.startup()
    await kb_svc3.shutdown()
    await db3.dispose()


@pytest.mark.asyncio
async def test_mock_auth_mode_blocks_knowledge_write_operations(
    jwt_settings: Settings,
    tmp_path: Path,
) -> None:
    token = secrets.token_urlsafe(32)
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'mock_kb.db').as_posix()}"
    settings = jwt_settings.model_copy(
        update={
            "app_env": "test",
            "auth_mode": "mock",
            "auth_mock_token": SecretStr(token),
            "database_url": db_url,
        }
    )
    db = create_domain_db_resources(settings)
    await db.create_tables_for_tests()
    kb_svc = KnowledgeService(
        db,
        rag_config=_make_rag_cfg(tmp_path / "mock_qdrant"),
        embedder=_StubEmbedder(model="stub-embed-v1", dims=32),
        upload_root=tmp_path / "mock_uploads",
    )
    app = create_app(settings, knowledge_service=kb_svc, auto_create_tables=True)
    headers = {"Authorization": f"Bearer {token}"}
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        assert (await client.get("/api/v1/knowledge/bases", headers=headers)).status_code == 200
        assert (
            await client.post("/api/v1/knowledge/bases", headers=headers, json={"name": "mock_kb"})
        ).status_code == 403
        assert (
            await client.post(
                "/api/v1/knowledge/search",
                headers=headers,
                json={"query": "规则", "include_indexed": True},
            )
        ).status_code == 403
    await db.dispose()


@pytest.mark.asyncio
async def test_ghost_vector_blocked_with_warning_and_stats_scoped(
    jwt_settings: Settings,
    sign_token: Callable[..., str],
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'ghost_kb.db').as_posix()}"
    settings = jwt_settings.model_copy(
        update={
            "database_url": db_url,
            "enabled_extensions": "rag",
        }
    )
    db = create_domain_db_resources(settings)
    await db.create_tables_for_tests()
    kb_svc = KnowledgeService(
        db,
        rag_config=_make_rag_cfg(tmp_path / "ghost_qdrant"),
        embedder=_StubEmbedder(model="stub-embed-v1", dims=32),
        upload_root=tmp_path / "ghost_uploads",
    )
    app = create_app(settings, knowledge_service=kb_svc, auto_create_tables=True)
    admin_a = {"Authorization": f"Bearer {sign_token(tenant_id='tenant-a', tenant_roles=['admin'])}"}
    user_a = {"Authorization": f"Bearer {sign_token(tenant_id='tenant-a', tenant_roles=['user'])}"}
    admin_b = {"Authorization": f"Bearer {sign_token(tenant_id='tenant-b', tenant_roles=['admin'])}"}
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        kb_resp = await client.post(
            "/api/v1/knowledge/bases",
            headers=admin_a,
            json={"name": "ghost-kb", "allowed_roles": ["guest", "user", "admin"]},
        )
        assert kb_resp.status_code == 201
        kb_id = kb_resp.json()["kb_id"]

        up1 = await client.post(
            f"/api/v1/knowledge/bases/{kb_id}/documents",
            headers=admin_a,
            files={"file": ("rule_pub.md", "# 净成交口径\n净成交额扣除退款与取消单。".encode(), "text/markdown")},
        )
        assert up1.status_code == 201
        doc_pub = up1.json()["doc_id"]
        pub = await client.post(f"/api/v1/knowledge/documents/{doc_pub}/publish", headers=admin_a)
        assert pub.status_code == 200 and pub.json()["status"] == "published"

        # 再上传一篇停留在 indexed 的文档，验证 stats 角色作用域
        up2 = await client.post(
            f"/api/v1/knowledge/bases/{kb_id}/documents",
            headers=admin_a,
            files={"file": ("rule_draft.md", "# 草稿规则\n仅供内部预览。".encode(), "text/markdown")},
        )
        assert up2.status_code == 201 and up2.json()["status"] == "indexed"

        admin_stats = await client.get("/api/v1/knowledge/stats", headers=admin_a)
        assert admin_stats.status_code == 200
        assert admin_stats.json()["scope"] == "all"
        assert admin_stats.json()["total"] == 2
        assert admin_stats.json()["published"] == 1
        assert admin_stats.json()["indexed"] == 1

        user_stats = await client.get("/api/v1/knowledge/stats", headers=user_a)
        assert user_stats.status_code == 200
        assert user_stats.json()["scope"] == "published_only"
        assert user_stats.json()["total"] == 1
        assert user_stats.json()["published"] == 1
        assert user_stats.json()["indexed"] == 0

        tenant_b_stats = await client.get("/api/v1/knowledge/stats", headers=admin_b)
        assert tenant_b_stats.status_code == 200
        assert tenant_b_stats.json()["total"] == 0

        # 模拟下架时生效 Qdrant 删除抛错（返回 502），PG 状态已为 disabled，留下幽灵向量
        original_delete = kb_svc._active_dense.delete_by_doc_id  # type: ignore[union-attr]

        def _boom(_doc_id: str) -> None:
            raise RuntimeError("qdrant delete failed")

        kb_svc._active_dense.delete_by_doc_id = _boom  # type: ignore[union-attr]
        dis = await client.post(f"/api/v1/knowledge/documents/{doc_pub}/disable", headers=admin_a)
        assert dis.status_code == 502
        kb_svc._active_dense.delete_by_doc_id = original_delete  # type: ignore[union-attr]

        # 校验 PG 中确已下架，且 Agent 检索与调试检索均 0 命中并打结构化告警日志
        doc_detail = await client.get(f"/api/v1/knowledge/documents/{doc_pub}", headers=admin_a)
        assert doc_detail.status_code == 200 and doc_detail.json()["status"] == "disabled"

        caplog.clear()
        with caplog.at_level("WARNING", logger="domain.knowledge"):
            dbg = await client.post(
                "/api/v1/knowledge/search",
                headers=user_a,
                json={"kb_id": kb_id, "query": "净成交额 退款", "include_indexed": False},
            )
            assert dbg.status_code == 200 and dbg.json()["hits"] == []
            agent_res = await kb_svc.search_published_for_agent(
                RuntimeContext(tenant_id="tenant-a", roles=("user",)),
                query="净成交额 退款",
            )
            assert agent_res["count"] == 0 and agent_res["results"] == []

        assert any(
            "幽灵向量" in rec.message and doc_pub in rec.message for rec in caplog.records
        )
    await db.dispose()


@pytest.mark.asyncio
async def test_update_knowledge_base_rbac_tenant_and_duplicate(
    jwt_settings: Settings,
    sign_token: Callable[..., str],
    tmp_path: Path,
) -> None:
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'update_kb.db').as_posix()}"
    settings = jwt_settings.model_copy(update={"database_url": db_url, "enabled_extensions": "rag"})
    db = create_domain_db_resources(settings)
    await db.create_tables_for_tests()
    kb_svc = KnowledgeService(
        db,
        rag_config=_make_rag_cfg(tmp_path / "update_qdrant"),
        embedder=_StubEmbedder(model="stub-embed-v1", dims=32),
        upload_root=tmp_path / "update_uploads",
    )
    app = create_app(settings, knowledge_service=kb_svc, auto_create_tables=True)
    admin_a = {"Authorization": f"Bearer {sign_token(tenant_id='tenant-a', tenant_roles=['admin'])}"}
    user_a = {"Authorization": f"Bearer {sign_token(tenant_id='tenant-a', tenant_roles=['user'])}"}
    admin_b = {"Authorization": f"Bearer {sign_token(tenant_id='tenant-b', tenant_roles=['admin'])}"}
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        kb1 = (
            await client.post(
                "/api/v1/knowledge/bases",
                headers=admin_a,
                json={"name": "旧名称", "description": "旧简介"},
            )
        ).json()
        kb2 = (
            await client.post(
                "/api/v1/knowledge/bases",
                headers=admin_a,
                json={"name": "已存在库", "description": ""},
            )
        ).json()
        assert kb1["kb_id"] != kb2["kb_id"]

        # 非 admin 禁止修改
        assert (
            await client.post(
                f"/api/v1/knowledge/bases/{kb1['kb_id']}",
                headers=user_a,
                json={"name": "越权改名"},
            )
        ).status_code == 403

        # 跨租户返回 404
        assert (
            await client.post(
                f"/api/v1/knowledge/bases/{kb1['kb_id']}",
                headers=admin_b,
                json={"name": "跨租户改名"},
            )
        ).status_code == 404

        # 空白名称返回 400
        assert (
            await client.post(
                f"/api/v1/knowledge/bases/{kb1['kb_id']}",
                headers=admin_a,
                json={"name": "   "},
            )
        ).status_code == 400

        # 同租户重名返回 409 KB_NAME_EXISTS
        dup = await client.post(
            f"/api/v1/knowledge/bases/{kb1['kb_id']}",
            headers=admin_a,
            json={"name": "已存在库"},
        )
        assert dup.status_code == 409
        assert dup.json()["detail"]["error"] == "KB_NAME_EXISTS"

        # 正常修改名称与简介
        updated = await client.post(
            f"/api/v1/knowledge/bases/{kb1['kb_id']}",
            headers=admin_a,
            json={"name": "弹性公网IP手册", "description": "阿里云 EIP 用户指南"},
        )
        assert updated.status_code == 200
        body = updated.json()
        assert body["name"] == "弹性公网IP手册"
        assert body["description"] == "阿里云 EIP 用户指南"
    await db.dispose()


@pytest.mark.asyncio
async def test_knowledge_evaluate_hit_rate_mrr_and_presets(
    jwt_settings: Settings,
    sign_token: Callable[..., str],
    tmp_path: Path,
) -> None:
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'eval_kb.db').as_posix()}"
    settings = jwt_settings.model_copy(
        update={"database_url": db_url, "checkpoint_backend": "sqlite"}
    )
    db = create_domain_db_resources(settings)
    await db.create_tables_for_tests()
    kb_svc = KnowledgeService(
        db,
        rag_config=_make_rag_cfg(tmp_path / "eval_qdrant"),
        embedder=_StubEmbedder(model="stub-embed-v1", dims=32),
        upload_root=tmp_path / "eval_uploads",
    )
    app = create_app(settings, knowledge_service=kb_svc, auto_create_tables=True)
    admin_a = {"Authorization": f"Bearer {sign_token(sub='adm', tenant_id='tenant-a', tenant_roles=['admin'])}"}
    guest_a = {"Authorization": f"Bearer {sign_token(sub='gst', tenant_id='tenant-a', tenant_roles=['guest'])}"}
    admin_b = {"Authorization": f"Bearer {sign_token(sub='adm_b', tenant_id='tenant-b', tenant_roles=['admin'])}"}

    doc_md = (
        "# 1. 什么是弹性公网IP\n\n"
        "弹性公网 IP（EIP）是可以独立购买和持有的公网 IP 地址资源，支持动态绑定至 ECS 实例。\n\n"
        "## 2. 净成交 GMV 统计口径规范\n\n"
        "净成交 GMV 等于已支付订单总额减去取消订单金额、刷单测试单金额与当日退款金额。\n\n"
        "## 3. 异常退款复核分级规则\n\n"
        "单笔退款金额大于 5000 元须经运营主管与财务双人复核审批后放行。\n"
    ).encode()

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        kb = (
            await client.post("/api/v1/knowledge/bases", headers=admin_a, json={"name": "评测样例库"})
        ).json()
        kb_id = kb["kb_id"]
        doc = (
            await client.post(
                f"/api/v1/knowledge/bases/{kb_id}/documents",
                headers=admin_a,
                files={"file": ("ops_guide.md", doc_md, "text/markdown")},
                data={"title": "运营与云手册"},
            )
        ).json()
        pub = await client.post(
            f"/api/v1/knowledge/documents/{doc['doc_id']}/publish", headers=admin_a
        )
        assert pub.status_code == 200

        # 推荐评测集自动从已发布文档抽取（同租户 guest 可读，跨租户 tenant-b 不可见）
        presets = await client.get("/api/v1/knowledge/eval-presets", headers=guest_a)
        assert presets.status_code == 200
        assert len(presets.json()["cases"]) >= 1
        assert "运营与云手册" in presets.json()["available_doc_titles"]
        cross_presets = await client.get("/api/v1/knowledge/eval-presets", headers=admin_b)
        assert cross_presets.status_code == 200 and cross_presets.json()["cases"] == []

        # 执行 Hit@5 & MRR@5 评测（含忽略空格差异匹配：公网IP 匹配 弹性公网 IP，及未命中题）
        eval_resp = await client.post(
            "/api/v1/knowledge/evaluate",
            headers=guest_a,
            json={
                "kb_id": kb_id,
                "top_k": 5,
                "cases": [
                    {
                        "query": "什么是弹性公网IP？",
                        "expected_doc_title": "运营与云手册",
                        "expected_keywords": ["公网IP", "独立购买"],
                    },
                    {
                        "query": "净成交 GMV 怎么计算？",
                        "expected_doc_title": "运营与云手册",
                        "expected_keywords": ["净成交GMV", "退款金额"],
                    },
                    {
                        "query": "完全不存在的量子纠缠协议",
                        "expected_keywords": ["量子纠缠不存在关键词XYZ"],
                    },
                ],
            },
        )
        assert eval_resp.status_code == 200
        data = eval_resp.json()
        assert data["total_cases"] == 3
        assert data["hit_count"] == 2
        assert data["hit_rate_at_k"] == round(2 / 3, 4)
        assert 0.0 < data["mrr_at_k"] <= round(2 / 3, 4)
        assert len(data["mode_comparison"]) == 3
        assert {m["mode"] for m in data["mode_comparison"]} == {"hybrid", "vector", "bm25"}
        assert data["cases"][0]["hit"] is True and data["cases"][0]["first_hit_rank"] is not None
        assert data["cases"][2]["hit"] is False and data["cases"][2]["reciprocal_rank"] == 0.0

        # 非 admin 禁止 include_indexed=true；跨租户访问 kb_id 返回 404
        assert (
            await client.post(
                "/api/v1/knowledge/evaluate",
                headers=guest_a,
                json={
                    "kb_id": kb_id,
                    "include_indexed": True,
                    "cases": [{"query": "弹性公网IP", "expected_keywords": ["EIP"]}],
                },
            )
        ).status_code == 403
        assert (
            await client.post(
                "/api/v1/knowledge/evaluate",
                headers=admin_b,
                json={
                    "kb_id": kb_id,
                    "cases": [{"query": "弹性公网IP", "expected_keywords": ["EIP"]}],
                },
            )
        ).status_code == 404
    await db.dispose()


@pytest.mark.asyncio
async def test_toc_chunk_demotion_and_openai_compatible_reranker() -> None:
    from domain.knowledge.service import _is_toc_like_chunk
    from extensions.rag.engines import OpenAICompatibleReranker
    from extensions.rag.models import RetrievalHit

    toc_chunk = (
        "## 目录\n\n"
        "|1.登录EIP管理控制台|05|\n"
        "|---|---|\n"
        "|2.快速入门|06|\n"
        "|2.1.入门概述|06|\n"
        "|2.2.申请EIP|06|\n"
    )
    prose_chunk = "# 1.登录EIP管理控制台\n\n操作步骤：1. 打开 Chrome 浏览器输入访问地址并登录。"
    assert _is_toc_like_chunk(toc_chunk) is True
    assert _is_toc_like_chunk(prose_chunk) is False

    reranker = OpenAICompatibleReranker(
        base_url="https://api.siliconflow.cn/v1/embeddings",
        model="BAAI/bge-reranker-v2-m3",
        api_key="test-key",
    )
    assert reranker._endpoint == "https://api.siliconflow.cn/v1/rerank"
    assert reranker.model_name == "BAAI/bge-reranker-v2-m3"

    hits = [
        RetrievalHit(
            doc_id="d1",
            chunk_id="c_toc",
            title="用户指南",
            snippet=toc_chunk,
            score=0.032,
            tenant_id="tenant-a",
        ),
        RetrievalHit(
            doc_id="d1",
            chunk_id="c_prose",
            title="用户指南",
            snippet=prose_chunk,
            score=0.028,
            tenant_id="tenant-a",
        ),
    ]
    reordered = reranker._apply_results(
        hits,
        {
            "results": [
                {"index": 0, "relevance_score": 0.42},
                {"index": 1, "relevance_score": 0.99},
            ]
        },
        top_k=2,
    )
    assert [h.chunk_id for h in reordered] == ["c_prose", "c_toc"]
    assert reordered[0].rerank_score == 0.99
    await reranker.aclose()
