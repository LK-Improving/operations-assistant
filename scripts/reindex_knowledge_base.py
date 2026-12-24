"""切换 Embedding 模型后一键重建 Qdrant 向量索引并同步 PostgreSQL 元数据。

用法（填好 .env 中的 EMBEDDING_BASE_URL / EMBEDDING_API_KEY / EMBEDDING_MODEL 后执行）：
    uv run python scripts/reindex_knowledge_base.py
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from dotenv import load_dotenv  # noqa: E402
from sqlalchemy import select, update  # noqa: E402

from config.settings import get_settings  # noqa: E402
from domain.db import create_domain_db_resources  # noqa: E402
from domain.knowledge.models import (  # noqa: E402
    DocumentStatus,
    KnowledgeBaseORM,
    KnowledgeChunkORM,
    KnowledgeDocumentORM,
    utc_now,
)
from domain.knowledge.service import KnowledgeService  # noqa: E402
from extensions.rag.models import EmbeddingConfigError, RAGConfig  # noqa: E402


async def reindex_all() -> int:
    load_dotenv(PROJECT_ROOT / ".env", override=True)
    rag_cfg = RAGConfig.from_env()
    if not rag_cfg.embedding_base_url or not rag_cfg.embedding_model:
        print(
            "[ERROR] 请先在 .env 中填写 EMBEDDING_BASE_URL 与 EMBEDDING_MODEL"
            "（访问云端 API 还需填写 EMBEDDING_API_KEY）。"
        )
        return 1

    settings = get_settings()
    db = create_domain_db_resources(settings)
    svc = KnowledgeService(db, rag_config=rag_cfg)
    try:
        try:
            await svc.startup()
        except EmbeddingConfigError as exc:
            print(f"[ERROR] Embedding 配置校验失败：{exc}")
            return 1

        model_name = str(svc._embedder.model_name)
        dims = int(svc._embedder.dims)
        print(
            f"开始重建知识库向量索引：model={model_name}, dims={dims}, "
            f"active={rag_cfg.qdrant_collection}, staging={rag_cfg.resolved_staging_collection}"
        )

        async with db.session_factory() as session:
            kbs = (await session.execute(select(KnowledgeBaseORM))).scalars().all()
            docs = (
                await session.execute(
                    select(KnowledgeDocumentORM).order_by(KnowledgeDocumentORM.created_at.asc())
                )
            ).scalars().all()

        reindexed_docs = 0
        reindexed_chunks = 0
        for doc in docs:
            if doc.status not in {DocumentStatus.PUBLISHED.value, DocumentStatus.INDEXED.value}:
                continue
            async with db.session_factory() as session:
                chunks = (
                    await session.execute(
                        select(KnowledgeChunkORM)
                        .where(
                            KnowledgeChunkORM.doc_id == doc.doc_id,
                            KnowledgeChunkORM.tenant_id == doc.tenant_id,
                        )
                        .order_by(KnowledgeChunkORM.chunk_index.asc())
                    )
                ).scalars().all()

            if not chunks:
                continue

            rag_chunks = []
            for row in chunks:
                ch = svc._to_rag_chunk(row)
                meta = dict(ch.metadata)
                meta["status"] = doc.status
                rag_chunks.append(ch.model_copy(update={"metadata": meta}))

            texts = [f"{ch.title}\n{ch.content}" for ch in rag_chunks]
            vectors = await svc._embedder.aembed_documents(texts)

            target_dense = (
                svc._active_dense
                if doc.status == DocumentStatus.PUBLISHED.value
                else svc._staging_dense
            )
            await asyncio.to_thread(target_dense.delete_by_doc_id, doc.tenant_id, doc.doc_id)
            await asyncio.to_thread(target_dense.upsert_with_vectors, rag_chunks, vectors)

            async with db.session_factory() as session:
                await session.execute(
                    update(KnowledgeDocumentORM)
                    .where(
                        KnowledgeDocumentORM.doc_id == doc.doc_id,
                        KnowledgeDocumentORM.tenant_id == doc.tenant_id,
                    )
                    .values(
                        embedding_model=model_name,
                        embedding_dims=dims,
                        index_version=(doc.index_version or 0) + 1,
                        updated_at=utc_now(),
                    )
                )
                await session.commit()

            reindexed_docs += 1
            reindexed_chunks += len(rag_chunks)
            print(
                f"  [OK] {doc.title} ({doc.doc_id}, status={doc.status}) -> "
                f"{len(rag_chunks)} chunks 已写入 {model_name} ({dims}d)"
            )

        async with db.session_factory() as session:
            for kb in kbs:
                await session.execute(
                    update(KnowledgeBaseORM)
                    .where(
                        KnowledgeBaseORM.kb_id == kb.kb_id,
                        KnowledgeBaseORM.tenant_id == kb.tenant_id,
                    )
                    .values(
                        embedding_model=model_name,
                        embedding_dims=dims,
                        updated_at=utc_now(),
                    )
                )
            await session.commit()

        print(
            f"\n重建完成：已更新 {len(kbs)} 个知识库、{reindexed_docs} 篇文档、{reindexed_chunks} 个切片。"
            "请重启 uvicorn 服务以生效。"
        )
        return 0
    finally:
        await svc.shutdown()
        await db.dispose()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(reindex_all()))
