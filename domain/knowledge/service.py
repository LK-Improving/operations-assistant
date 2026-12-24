from __future__ import annotations

import asyncio
import hashlib
import importlib
import json
import logging
import mimetypes
import os
import re
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError

from core.context import RuntimeContext
from domain.db import DomainDBResources
from domain.knowledge.chunking import (
    extract_document_units,
    validate_upload_bytes,
)
from domain.knowledge.citations import make_citation_id
from domain.knowledge.models import (
    DocumentStatus,
    KnowledgeBaseDTO,
    KnowledgeBaseORM,
    KnowledgeChunkDTO,
    KnowledgeChunkORM,
    KnowledgeDocumentDTO,
    KnowledgeDocumentORM,
    KnowledgeSearchHitDTO,
    KnowledgeSearchResponseDTO,
    KnowledgeStatsDTO,
    decode_json_dict,
    decode_roles,
    encode_roles,
    new_chunk_id,
    new_doc_id,
    new_kb_id,
    utc_now,
)

logger = logging.getLogger("domain.knowledge")

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_EXTRA_QDRANT_INDEX_FIELDS: tuple[str, ...] = ("kb_id", "doc_id", "status")
_ALLOWED_ROLE_VALUES = frozenset({"guest", "user", "admin", "*"})
_SECRET_RE = re.compile(
    r"(sk-[A-Za-z0-9_-]{8,}|Bearer\s+[A-Za-z0-9._-]+|postgres(?:ql)?(?:\+\w+)?://\S+|mysql(?:\+\w+)?://\S+)",
    re.IGNORECASE,
)
_ABS_PATH_RE = re.compile(r"(?:[A-Za-z]:\\[^\s'\"]+|/(?:app|Users|home|var|tmp|etc)/[^\s'\"]+)")


class KnowledgeError(RuntimeError):
    """面向 HTTP 层的结构化业务异常。"""

    def __init__(self, code: str, message: str, *, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def sanitize_error_message(exc: Exception | str, *, max_chars: int = 500) -> str:
    """脱敏持久化错误原因：剥离密钥、Token、数据库连接串、绝对路径与多行堆栈。"""
    raw = str(exc).strip().splitlines()[0] if str(exc).strip() else "处理失败"
    scrubbed = _SECRET_RE.sub("[REDACTED]", raw)
    scrubbed = _ABS_PATH_RE.sub("[PATH]", scrubbed)
    scrubbed = re.sub(r"\s+", " ", scrubbed).strip()
    if len(scrubbed) > max_chars:
        return scrubbed[: max_chars - 3].rstrip() + "..."
    return scrubbed


def _classify_error_code(exc: Exception) -> str:
    name = type(exc).__name__
    msg = str(exc)
    if msg.startswith("TOO_MANY_CHUNKS"):
        return "TOO_MANY_CHUNKS"
    if msg.startswith("EMPTY_DOCUMENT"):
        return "EMPTY_DOCUMENT"
    if "Dimension" in name or "维度" in msg:
        return "EMBEDDING_DIMENSION_MISMATCH"
    if "ModelMismatch" in name:
        return "EMBEDDING_MODEL_MISMATCH"
    if "Config" in name or "EMBEDDING_" in msg:
        return "EMBEDDING_CONFIG_ERROR"
    if isinstance(exc, ModuleNotFoundError):
        return "MISSING_PARSER_DEPENDENCY"
    if "Timeout" in name or "timeout" in msg.lower():
        return "EMBEDDING_TIMEOUT"
    if "Embedding" in name or "embedding" in msg.lower():
        return "EMBEDDING_ERROR"
    return "INDEX_FAILED"


def _effective_kb_upload_root() -> Path:
    raw = os.getenv("FILES_UPLOAD_DIR", "data/uploads").strip() or "data/uploads"
    path = Path(raw)
    base = path if path.is_absolute() else (PROJECT_ROOT / path).resolve()
    return base.resolve()


def _kb_max_upload_bytes() -> int:
    mb = max(1, min(100, int(os.getenv("KB_MAX_UPLOAD_MB", "5"))))
    return mb * 1024 * 1024


def _kb_max_chunks_per_doc() -> int:
    return max(1, min(5000, int(os.getenv("KB_MAX_CHUNKS_PER_DOC", "500"))))


def _kb_chunk_size() -> int:
    return max(100, min(2000, int(os.getenv("KB_CHUNK_SIZE", "512"))))


def _kb_chunk_overlap() -> int:
    size = _kb_chunk_size()
    raw = max(0, int(os.getenv("KB_CHUNK_OVERLAP", "120")))
    return min(raw, size - 1)


def _kb_xlsx_rows_per_chunk() -> int:
    return max(1, min(100, int(os.getenv("KB_XLSX_ROWS_PER_CHUNK", "20"))))


def _normalize_roles_input(raw_roles: Sequence[str] | None) -> list[str]:
    if not raw_roles:
        return []
    result: list[str] = []
    for role in raw_roles:
        cleaned = str(role).strip().lower()
        if not cleaned:
            continue
        if cleaned not in _ALLOWED_ROLE_VALUES:
            raise KnowledgeError(
                "INVALID_DOCUMENT_ROLES",
                f"非法角色 '{cleaned}'，仅允许 guest / user / admin / *。",
                status_code=400,
            )
        if cleaned not in result:
            result.append(cleaned)
    if "*" in result:
        return []
    return result


def _roles_within_kb(doc_roles: list[str], kb_roles: list[str]) -> list[str]:
    """文档未传角色时继承知识库角色；若知识库限制了角色，文档只允许收紧为子集。"""
    if not doc_roles:
        return list(kb_roles)
    if not kb_roles:
        return list(doc_roles)
    kb_set = set(kb_roles)
    invalid = [r for r in doc_roles if r not in kb_set]
    if invalid:
        raise KnowledgeError(
            "INVALID_DOCUMENT_ROLES",
            f"文档角色 {invalid} 超出所属知识库允许范围 {kb_roles}。",
            status_code=400,
        )
    return list(doc_roles)


def _iso(dt: Any) -> str | None:
    return dt.isoformat() if dt is not None else None


def _doc_to_dto(doc: KnowledgeDocumentORM) -> KnowledgeDocumentDTO:
    return KnowledgeDocumentDTO(
        doc_id=doc.doc_id,
        kb_id=doc.kb_id,
        tenant_id=doc.tenant_id,
        title=doc.title,
        filename=doc.filename,
        file_ext=doc.file_ext,
        content_type=doc.content_type,
        size_bytes=doc.size_bytes,
        sha256=doc.sha256,
        allowed_roles=decode_roles(doc.allowed_roles_json),
        status=doc.status,
        chunk_count=doc.chunk_count,
        embedding_model=doc.embedding_model,
        embedding_dims=doc.embedding_dims,
        index_version=doc.index_version,
        error_code=doc.error_code,
        error_message=doc.error_message,
        uploaded_by=doc.uploaded_by,
        published_by=doc.published_by,
        published_at=_iso(doc.published_at),
        disabled_at=_iso(doc.disabled_at),
        created_at=_iso(doc.created_at) or "",
        updated_at=_iso(doc.updated_at) or "",
    )


def _chunk_to_dto(chunk: KnowledgeChunkORM) -> KnowledgeChunkDTO:
    return KnowledgeChunkDTO(
        chunk_id=chunk.chunk_id,
        doc_id=chunk.doc_id,
        kb_id=chunk.kb_id,
        chunk_index=chunk.chunk_index,
        title=chunk.title,
        source=chunk.source,
        content=chunk.content,
        char_count=chunk.char_count,
        status=chunk.status,
        allowed_roles=decode_roles(chunk.allowed_roles_json),
        metadata=decode_json_dict(chunk.metadata_json),
        created_at=_iso(chunk.created_at) or "",
    )


class KnowledgeService:
    """M2 知识库管理与混合检索服务（PG 真相源 + Qdrant 双视图 + DB 预热 BM25）。

    写入一致性约束（Scheme X）：
    - `active` Collection（默认 `agent_knowledge_base`）与 `_active_bm25` 物理仅存 `published` 文档。
    - `staging` Collection（默认 `agent_knowledge_base_staging`）仅存 `indexed` 预览向量。
    - 严禁生产运行态回退 `HashingEmbeddingProvider`；仅单测可显式注入 test-double `embedder`。
    """

    def __init__(
        self,
        db: DomainDBResources,
        *,
        rag_config: Any | None = None,
        embedder: Any | None = None,
        active_dense: Any | None = None,
        staging_dense: Any | None = None,
        sparse_retriever: Any | None = None,
        reranker: Any | None = None,
        upload_root: Path | None = None,
        max_upload_bytes: int | None = None,
        max_chunks_per_doc: int | None = None,
        chunk_size: int | None = None,
        chunk_overlap: int | None = None,
        xlsx_rows_per_chunk: int | None = None,
    ) -> None:
        self._db = db
        self._rag_config = rag_config
        self._injected_embedder = embedder
        self._injected_active_dense = active_dense
        self._injected_staging_dense = staging_dense
        self._injected_sparse = sparse_retriever
        self._injected_reranker = reranker
        self._upload_root = (upload_root or _effective_kb_upload_root()).resolve()
        self._max_upload_bytes = max_upload_bytes or _kb_max_upload_bytes()
        self._max_chunks_per_doc = max_chunks_per_doc or _kb_max_chunks_per_doc()
        self._chunk_size = chunk_size or _kb_chunk_size()
        self._chunk_overlap = (
            chunk_overlap if chunk_overlap is not None else _kb_chunk_overlap()
        )
        self._xlsx_rows_per_chunk = xlsx_rows_per_chunk or _kb_xlsx_rows_per_chunk()

        self._embedder: Any = None
        self._active_dense: Any = None
        self._staging_dense: Any = None
        self._active_bm25: Any = None
        self._reranker: Any = None
        self._shared_qdrant_client: Any = None
        self._rag_mods: dict[str, Any] = {}
        self._started = False
        self._startup_lock = asyncio.Lock()

    def _load_rag_modules(self) -> dict[str, Any]:
        if self._rag_mods:
            return self._rag_mods
        try:
            models_mod = importlib.import_module("extensions.rag.models")
            engines_mod = importlib.import_module("extensions.rag.engines")
            pipeline_mod = importlib.import_module("extensions.rag.pipeline")
        except ImportError as exc:
            raise KnowledgeError(
                "RAG_UNAVAILABLE",
                "extensions/rag 扩展不可用或已被裁剪，无法使用知识库检索功能。",
                status_code=503,
            ) from exc
        self._rag_mods = {
            "models": models_mod,
            "engines": engines_mod,
            "pipeline": pipeline_mod,
        }
        return self._rag_mods

    def _resolve_config(self) -> Any:
        if self._rag_config is None:
            mods = self._load_rag_modules()
            self._rag_config = mods["models"].RAGConfig.from_env()
        return self._rag_config

    @property
    def max_upload_bytes(self) -> int:
        return self._max_upload_bytes

    @property
    def max_upload_mb(self) -> float:
        return round(self._max_upload_bytes / (1024 * 1024), 2)

    @property
    def is_started(self) -> bool:
        return self._started

    def _to_rag_chunk(self, orm_chunk: KnowledgeChunkORM) -> Any:
        mods = self._load_rag_modules()
        meta = decode_json_dict(orm_chunk.metadata_json)
        meta["kb_id"] = orm_chunk.kb_id
        meta["status"] = orm_chunk.status
        meta["chunk_index"] = orm_chunk.chunk_index
        return mods["models"].KnowledgeChunk(
            doc_id=orm_chunk.doc_id,
            chunk_id=orm_chunk.chunk_id,
            tenant_id=orm_chunk.tenant_id,
            allowed_roles=decode_roles(orm_chunk.allowed_roles_json),
            title=orm_chunk.title,
            content=orm_chunk.content,
            source=orm_chunk.source,
            metadata=meta,
        )

    def _point_id_for_chunk(self, chunk_id: str) -> str:
        digest = hashlib.md5(chunk_id.encode("utf-8"), usedforsecurity=False).hexdigest()
        return f"{digest[:8]}-{digest[8:12]}-{digest[12:16]}-{digest[16:20]}-{digest[20:32]}"

    async def startup(self) -> None:
        """初始化真实 Embedding / 双 Qdrant Collection（含维度与索引强校验），并从 DB 预热 BM25。"""
        async with self._startup_lock:
            if self._started:
                return
            mods = self._load_rag_modules()
            engines = mods["engines"]
            config = self._resolve_config()

            # 1. Embedding Provider：生产严禁 HashingEmbeddingProvider 冒充语义检索
            if self._injected_embedder is not None:
                self._embedder = self._injected_embedder
            else:
                if config.embedding_provider != "openai_compatible":
                    raise mods["models"].EmbeddingConfigError(
                        "知识库运行态严禁使用 HashingEmbeddingProvider，"
                        "请配置 EMBEDDING_PROVIDER=openai_compatible、"
                        "EMBEDDING_BASE_URL、EMBEDDING_MODEL 与 EMBEDDING_DIMS。"
                    )
                self._embedder = engines.OpenAICompatibleEmbeddingProvider.from_config(config)

            # 2. 双视图 Qdrant（active 仅存 published，staging 仅存 indexed 预览）
            if self._injected_active_dense is not None and self._injected_staging_dense is not None:
                self._active_dense = self._injected_active_dense
                self._staging_dense = self._injected_staging_dense
            elif config.backend == "qdrant":
                qdrant_mod = importlib.import_module("qdrant_client")
                resolved_path = config.resolved_qdrant_path
                if resolved_path is not None:
                    resolved_path.mkdir(parents=True, exist_ok=True)
                    self._shared_qdrant_client = qdrant_mod.QdrantClient(path=str(resolved_path))
                else:
                    client_kwargs: dict[str, Any] = {"url": config.qdrant_url}
                    if config.qdrant_api_key:
                        client_kwargs["api_key"] = config.qdrant_api_key
                    self._shared_qdrant_client = qdrant_mod.QdrantClient(**client_kwargs)

                # 启动期对两个 Collection 均执行维度一致性校验 + 5 个 Payload 索引初始化
                self._active_dense = engines.QdrantRetriever.from_config(
                    config,
                    embedder=self._embedder,
                    collection_name=config.qdrant_collection,
                    extra_payload_index_fields=_EXTRA_QDRANT_INDEX_FIELDS,
                    client=self._shared_qdrant_client,
                )
                self._staging_dense = engines.QdrantRetriever.from_config(
                    config,
                    embedder=self._embedder,
                    collection_name=config.resolved_staging_collection,
                    extra_payload_index_fields=_EXTRA_QDRANT_INDEX_FIELDS,
                    client=self._shared_qdrant_client,
                )
            else:
                self._active_dense = (
                    self._injected_active_dense
                    or engines.InMemoryVectorRetriever(embedder=self._embedder)
                )
                self._staging_dense = (
                    self._injected_staging_dense
                    or engines.InMemoryVectorRetriever(embedder=self._embedder)
                )

            # 3. 线程安全 BM25（生效视图仅装载 published 切片）
            self._active_bm25 = self._injected_sparse or engines.PurePythonBM25Retriever()
            self._reranker = self._injected_reranker
            if self._reranker is None and config.rerank_enabled:
                self._reranker = engines.LexicalOverlapReranker()

            warmed = await self.warmup_bm25()
            self._started = True
            logger.info(
                "KnowledgeService 启动完成（backend=%s, model=%s, dims=%d, active=%s, staging=%s, bm25_warmed=%d）",
                config.backend,
                self._embedder.model_name,
                self._embedder.dims,
                config.qdrant_collection,
                config.resolved_staging_collection,
                warmed,
            )

    async def shutdown(self) -> None:
        if self._embedder is not None and hasattr(self._embedder, "aclose"):
            await self._embedder.aclose()
        if self._shared_qdrant_client is not None and hasattr(self._shared_qdrant_client, "close"):
            self._shared_qdrant_client.close()
            self._shared_qdrant_client = None
        else:
            if self._active_dense is not None and hasattr(self._active_dense, "close"):
                self._active_dense.close()
            if self._staging_dense is not None and hasattr(self._staging_dense, "close"):
                self._staging_dense.close()
        self._started = False

    def _require_started(self) -> None:
        if not self._started:
            raise KnowledgeError(
                "RAG_UNAVAILABLE",
                "知识库服务尚未初始化（请确认已启用 rag 扩展并完成服务 lifespan 启动）。",
                status_code=503,
            )

    def _require_admin(self, ctx: RuntimeContext) -> None:
        if not ctx.has_role("admin"):
            raise KnowledgeError(
                "KNOWLEDGE_ADMIN_REQUIRED",
                "权限不足：知识库写操作与未发布草稿预览仅限 admin 角色。",
                status_code=403,
            )

    def _check_embedding_space(
        self,
        *,
        stored_model: str | None,
        stored_dims: int | None,
        scope_label: str,
    ) -> None:
        cur_model = str(self._embedder.model_name)
        cur_dims = int(self._embedder.dims)
        if stored_dims is not None and int(stored_dims) != cur_dims:
            raise KnowledgeError(
                "EMBEDDING_DIMENSION_MISMATCH",
                f"{scope_label} 既有向量维度为 {stored_dims}，与当前 Embedding 维度 {cur_dims} 不一致，已拒绝混写。",
                status_code=409,
            )
        if stored_model and stored_model != cur_model:
            raise KnowledgeError(
                "EMBEDDING_MODEL_MISMATCH",
                f"{scope_label} 既有向量模型为 '{stored_model}'，与当前模型 '{cur_model}' 不一致，已拒绝混写。",
                status_code=409,
            )

    async def warmup_bm25(self) -> int:
        """从 DB 真相源加载全部 published 切片，原子预热生效 BM25 索引。"""
        start = time.perf_counter()
        async with self._db.session_factory() as session:
            rows = (
                await session.execute(
                    select(KnowledgeChunkORM).where(
                        KnowledgeChunkORM.status == DocumentStatus.PUBLISHED.value
                    )
                )
            ).scalars().all()
        rag_chunks = [self._to_rag_chunk(row) for row in rows]
        count = self._active_bm25.replace_all(rag_chunks)
        elapsed_ms = (time.perf_counter() - start) * 1000
        logger.info("BM25 预热完成：%d 个 published 切片，耗时 %.1f ms", count, elapsed_ms)
        return count

    def bm25_chunk_count(self) -> int:
        if self._active_bm25 is None or not hasattr(self._active_bm25, "chunk_count"):
            return 0
        return int(self._active_bm25.chunk_count())

    # ========================================================================
    # 沙箱文件存储
    # ========================================================================
    def _safe_storage_path(self, rel_path: str) -> Path:
        candidate = (self._upload_root / rel_path).resolve()
        if not candidate.is_relative_to(self._upload_root):
            raise KnowledgeError("INVALID_FILE_PATH", "检测到非法文件路径。", status_code=400)
        return candidate

    def _build_storage_rel_path(self, tenant_id: str, doc_id: str, ext: str) -> str:
        tenant_hash = hashlib.sha256(tenant_id.encode("utf-8")).hexdigest()[:12]
        return f"kb/{tenant_hash}/{doc_id}{ext}"

    # ========================================================================
    # 知识库管理 CRUD
    # ========================================================================
    async def create_kb(
        self,
        ctx: RuntimeContext,
        *,
        name: str,
        description: str = "",
        allowed_roles: Sequence[str] | None = None,
    ) -> KnowledgeBaseDTO:
        self._require_started()
        self._require_admin(ctx)
        cleaned_name = name.strip()
        if not cleaned_name:
            raise KnowledgeError("INVALID_KB_CONFIG", "知识库名称不能为空。", status_code=400)
        roles = _normalize_roles_input(allowed_roles)
        now = utc_now()
        orm = KnowledgeBaseORM(
            kb_id=new_kb_id(),
            tenant_id=ctx.tenant_id,
            name=cleaned_name[:128],
            description=description.strip(),
            allowed_roles_json=encode_roles(roles),
            embedding_model=str(self._embedder.model_name),
            embedding_dims=int(self._embedder.dims),
            created_by=ctx.user_id,
            created_at=now,
            updated_at=now,
        )
        try:
            async with self._db.session_factory() as session:
                session.add(orm)
                await session.commit()
        except IntegrityError as exc:
            raise KnowledgeError(
                "KB_NAME_EXISTS",
                f"当前租户下已存在同名知识库 '{cleaned_name}'。",
                status_code=409,
            ) from exc
        return KnowledgeBaseDTO(
            kb_id=orm.kb_id,
            tenant_id=orm.tenant_id,
            name=orm.name,
            description=orm.description,
            allowed_roles=roles,
            embedding_model=orm.embedding_model,
            embedding_dims=orm.embedding_dims,
            doc_count=0,
            published_doc_count=0,
            chunk_count=0,
            created_by=orm.created_by,
            created_at=orm.created_at.isoformat(),
            updated_at=orm.updated_at.isoformat(),
        )

    async def _get_kb_orm(
        self,
        session: Any,
        ctx: RuntimeContext,
        kb_id: str,
        *,
        for_write: bool = False,
    ) -> KnowledgeBaseORM:
        row = (
            await session.execute(
                select(KnowledgeBaseORM).where(
                    KnowledgeBaseORM.kb_id == kb_id,
                    KnowledgeBaseORM.tenant_id == ctx.tenant_id,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise KnowledgeError("KB_NOT_FOUND", f"未找到知识库 '{kb_id}'。", status_code=404)
        roles = decode_roles(row.allowed_roles_json)
        if not for_write and not ctx.has_any_role(roles):
            raise KnowledgeError("KB_NOT_FOUND", f"未找到知识库 '{kb_id}'。", status_code=404)
        return row

    async def _kb_stats_map(self, session: Any, tenant_id: str) -> dict[str, tuple[int, int, int]]:
        doc_rows = (
            await session.execute(
                select(
                    KnowledgeDocumentORM.kb_id,
                    func.count(KnowledgeDocumentORM.doc_id),
                    func.sum(KnowledgeDocumentORM.chunk_count),
                )
                .where(KnowledgeDocumentORM.tenant_id == tenant_id)
                .group_by(KnowledgeDocumentORM.kb_id)
            )
        ).all()
        pub_rows = (
            await session.execute(
                select(
                    KnowledgeDocumentORM.kb_id,
                    func.count(KnowledgeDocumentORM.doc_id),
                )
                .where(
                    KnowledgeDocumentORM.tenant_id == tenant_id,
                    KnowledgeDocumentORM.status == DocumentStatus.PUBLISHED.value,
                )
                .group_by(KnowledgeDocumentORM.kb_id)
            )
        ).all()
        pub_map = {kb_id: int(cnt or 0) for kb_id, cnt in pub_rows}
        stats: dict[str, tuple[int, int, int]] = {}
        for kb_id, doc_cnt, chunk_sum in doc_rows:
            stats[kb_id] = (int(doc_cnt or 0), pub_map.get(kb_id, 0), int(chunk_sum or 0))
        return stats

    def _kb_to_dto(self, row: KnowledgeBaseORM, stats: tuple[int, int, int]) -> KnowledgeBaseDTO:
        doc_cnt, pub_cnt, chunk_cnt = stats
        return KnowledgeBaseDTO(
            kb_id=row.kb_id,
            tenant_id=row.tenant_id,
            name=row.name,
            description=row.description,
            allowed_roles=decode_roles(row.allowed_roles_json),
            embedding_model=row.embedding_model,
            embedding_dims=row.embedding_dims,
            doc_count=doc_cnt,
            published_doc_count=pub_cnt,
            chunk_count=chunk_cnt,
            created_by=row.created_by,
            created_at=row.created_at.isoformat(),
            updated_at=row.updated_at.isoformat(),
        )

    async def list_kbs(self, ctx: RuntimeContext) -> list[KnowledgeBaseDTO]:
        self._require_started()
        is_admin = ctx.has_role("admin")
        async with self._db.session_factory() as session:
            rows = (
                await session.execute(
                    select(KnowledgeBaseORM)
                    .where(KnowledgeBaseORM.tenant_id == ctx.tenant_id)
                    .order_by(KnowledgeBaseORM.created_at.desc())
                )
            ).scalars().all()
            stats_map = await self._kb_stats_map(session, ctx.tenant_id)
        items: list[KnowledgeBaseDTO] = []
        for row in rows:
            roles = decode_roles(row.allowed_roles_json)
            if not is_admin and not ctx.has_any_role(roles):
                continue
            items.append(self._kb_to_dto(row, stats_map.get(row.kb_id, (0, 0, 0))))
        return items

    async def get_kb(self, ctx: RuntimeContext, kb_id: str) -> KnowledgeBaseDTO:
        self._require_started()
        is_admin = ctx.has_role("admin")
        async with self._db.session_factory() as session:
            row = await self._get_kb_orm(session, ctx, kb_id, for_write=is_admin)
            stats_map = await self._kb_stats_map(session, ctx.tenant_id)
        return self._kb_to_dto(row, stats_map.get(kb_id, (0, 0, 0)))

    async def update_kb(
        self,
        ctx: RuntimeContext,
        kb_id: str,
        *,
        name: str | None = None,
        description: str | None = None,
    ) -> KnowledgeBaseDTO:
        self._require_started()
        self._require_admin(ctx)
        cleaned_name: str | None = None
        if name is not None:
            cleaned_name = name.strip()
            if not cleaned_name:
                raise KnowledgeError("INVALID_KB_CONFIG", "知识库名称不能为空。", status_code=400)
        if cleaned_name is None and description is None:
            raise KnowledgeError("INVALID_KB_CONFIG", "至少需要提供一个待修改字段。", status_code=400)

        try:
            async with self._db.session_factory() as session:
                row = await self._get_kb_orm(session, ctx, kb_id, for_write=True)
                if cleaned_name is not None:
                    row.name = cleaned_name[:128]
                if description is not None:
                    row.description = description.strip()
                row.updated_at = utc_now()
                await session.commit()
                await session.refresh(row)
                stats_map = await self._kb_stats_map(session, ctx.tenant_id)
        except IntegrityError as exc:
            raise KnowledgeError(
                "KB_NAME_EXISTS",
                f"当前租户下已存在同名知识库 '{cleaned_name}'。",
                status_code=409,
            ) from exc
        return self._kb_to_dto(row, stats_map.get(kb_id, (0, 0, 0)))

    async def delete_kb(self, ctx: RuntimeContext, kb_id: str, *, force: bool = False) -> dict[str, Any]:
        self._require_started()
        self._require_admin(ctx)
        async with self._db.session_factory() as session:
            await self._get_kb_orm(session, ctx, kb_id, for_write=True)
            docs = (
                await session.execute(
                    select(KnowledgeDocumentORM).where(
                        KnowledgeDocumentORM.kb_id == kb_id,
                        KnowledgeDocumentORM.tenant_id == ctx.tenant_id,
                    )
                )
            ).scalars().all()
            if docs and not force:
                raise KnowledgeError(
                    "KB_NOT_EMPTY",
                    f"知识库内仍有 {len(docs)} 篇文档，请先删除文档或传入 force=true 级联清理。",
                    status_code=409,
                )
            if any(d.status == DocumentStatus.PARSING.value for d in docs):
                raise KnowledgeError(
                    "DOCUMENT_BUSY",
                    "知识库中存在正在解析的文档，请稍后重试删除。",
                    status_code=409,
                )

        deleted_docs = 0
        for doc in docs:
            await self.delete_document(ctx, doc.doc_id)
            deleted_docs += 1

        async with self._db.session_factory() as session:
            await session.execute(
                delete(KnowledgeBaseORM).where(
                    KnowledgeBaseORM.kb_id == kb_id,
                    KnowledgeBaseORM.tenant_id == ctx.tenant_id,
                )
            )
            await session.commit()
        return {"kb_id": kb_id, "deleted": True, "deleted_documents": deleted_docs}

    # ========================================================================
    # 文档上传、切片、Embedding 与状态机
    # ========================================================================
    async def upload_document(
        self,
        ctx: RuntimeContext,
        *,
        kb_id: str,
        filename: str,
        content_type: str | None,
        data: bytes,
        title: str | None = None,
        allowed_roles: Sequence[str] | None = None,
    ) -> KnowledgeDocumentDTO:
        self._require_started()
        self._require_admin(ctx)

        try:
            safe_name, ext = validate_upload_bytes(
                filename,
                data,
                max_bytes=self._max_upload_bytes,
            )
        except OverflowError as exc:
            raise KnowledgeError(
                "KB_FILE_TOO_LARGE",
                f"上传文件超过单文件上限（最大 {self.max_upload_mb:g} MB）。",
                status_code=413,
            ) from exc
        except ValueError as exc:
            msg = str(exc)
            code = msg.split(":", 1)[0] if ":" in msg else "UNSUPPORTED_FILE_TYPE"
            detail = msg.split(":", 1)[1].strip() if ":" in msg else msg
            raise KnowledgeError(code, detail, status_code=400) from exc

        requested_roles = _normalize_roles_input(allowed_roles)
        doc_id = new_doc_id()
        rel_path = self._build_storage_rel_path(ctx.tenant_id, doc_id, ext)
        file_path = self._safe_storage_path(rel_path)

        async with self._db.session_factory() as session:
            kb = await self._get_kb_orm(session, ctx, kb_id, for_write=True)
            self._check_embedding_space(
                stored_model=kb.embedding_model or None,
                stored_dims=kb.embedding_dims,
                scope_label=f"知识库 '{kb.name}'",
            )
            effective_roles = _roles_within_kb(requested_roles, decode_roles(kb.allowed_roles_json))

            # 写入磁盘原文件
            file_path.parent.mkdir(parents=True, exist_ok=True)
            await asyncio.to_thread(file_path.write_bytes, data)

            now = utc_now()
            resolved_ct = (content_type or "").strip() or (
                mimetypes.guess_type(safe_name)[0] or "application/octet-stream"
            )
            doc_title = (title or "").strip() or Path(safe_name).stem
            doc = KnowledgeDocumentORM(
                doc_id=doc_id,
                kb_id=kb.kb_id,
                tenant_id=ctx.tenant_id,
                title=doc_title[:255],
                filename=safe_name[:255],
                file_ext=ext,
                content_type=resolved_ct[:128],
                size_bytes=len(data),
                sha256=hashlib.sha256(data).hexdigest(),
                storage_rel_path=rel_path,
                allowed_roles_json=encode_roles(effective_roles),
                status=DocumentStatus.UPLOADED.value,
                uploaded_by=ctx.user_id,
                created_at=now,
                updated_at=now,
            )
            session.add(doc)
            await session.commit()

        return await self._parse_and_index_to_staging(ctx, doc_id)

    async def retry_document(self, ctx: RuntimeContext, doc_id: str) -> KnowledgeDocumentDTO:
        self._require_started()
        self._require_admin(ctx)
        async with self._db.session_factory() as session:
            doc = await self._get_doc_orm(session, ctx, doc_id, for_write=True)
            if doc.status == DocumentStatus.PARSING.value:
                raise KnowledgeError("DOCUMENT_BUSY", "文档正在解析中，请稍后再试。", status_code=409)
            if doc.status != DocumentStatus.FAILED.value:
                raise KnowledgeError(
                    "INVALID_DOCUMENT_STATE",
                    f"仅 failed 状态文档支持重试，当前状态为 '{doc.status}'。",
                    status_code=409,
                )
            kb = await self._get_kb_orm(session, ctx, doc.kb_id, for_write=True)
            self._check_embedding_space(
                stored_model=kb.embedding_model or None,
                stored_dims=kb.embedding_dims,
                scope_label=f"知识库 '{kb.name}'",
            )
        return await self._parse_and_index_to_staging(ctx, doc_id)

    async def _parse_and_index_to_staging(
        self,
        ctx: RuntimeContext,
        doc_id: str,
    ) -> KnowledgeDocumentDTO:
        """同步状态机：uploaded/failed -> parsing -> indexed (写入 DB + staging Collection)；失败落 failed。"""
        now = utc_now()
        async with self._db.session_factory() as session:
            res = await session.execute(
                update(KnowledgeDocumentORM)
                .where(
                    KnowledgeDocumentORM.doc_id == doc_id,
                    KnowledgeDocumentORM.tenant_id == ctx.tenant_id,
                    KnowledgeDocumentORM.status.in_(
                        [DocumentStatus.UPLOADED.value, DocumentStatus.FAILED.value]
                    ),
                )
                .values(
                    status=DocumentStatus.PARSING.value,
                    index_version=KnowledgeDocumentORM.index_version + 1,
                    error_code=None,
                    error_message=None,
                    updated_at=now,
                )
            )
            if res.rowcount != 1:
                raise KnowledgeError(
                    "INVALID_DOCUMENT_STATE",
                    "文档状态已变更或正在处理中，无法启动解析。",
                    status_code=409,
                )
            await session.commit()
            doc = await self._get_doc_orm(session, ctx, doc_id, for_write=True)

        file_path = self._safe_storage_path(doc.storage_rel_path)
        doc_roles = decode_roles(doc.allowed_roles_json)
        rag_chunks: list[Any] = []
        chunk_orms: list[KnowledgeChunkORM] = []

        try:
            units = await asyncio.to_thread(
                extract_document_units,
                file_path,
                doc.filename,
                chunk_size=self._chunk_size,
                chunk_overlap=self._chunk_overlap,
                max_rows_per_chunk=self._xlsx_rows_per_chunk,
            )
            if not units:
                raise RuntimeError("EMPTY_DOCUMENT: 未能从文档中提取出有效文本内容。")
            if len(units) > self._max_chunks_per_doc:
                raise RuntimeError(
                    f"TOO_MANY_CHUNKS: 切片数量 {len(units)} 超过单文档上限 {self._max_chunks_per_doc}。"
                )

            created_ts = utc_now()
            mods = self._load_rag_modules()
            for idx, unit in enumerate(units):
                chunk_id = new_chunk_id(doc.doc_id, idx)
                meta = dict(unit.metadata)
                meta["kb_id"] = doc.kb_id
                meta["status"] = DocumentStatus.INDEXED.value
                meta["chunk_index"] = idx
                title_val = (unit.title or doc.title)[:255]
                source_val = (unit.source or doc.filename)[:255]
                point_id = self._point_id_for_chunk(chunk_id)

                chunk_orms.append(
                    KnowledgeChunkORM(
                        chunk_id=chunk_id,
                        doc_id=doc.doc_id,
                        kb_id=doc.kb_id,
                        tenant_id=doc.tenant_id,
                        chunk_index=idx,
                        title=title_val,
                        source=source_val,
                        content=unit.content,
                        char_count=len(unit.content),
                        allowed_roles_json=encode_roles(doc_roles),
                        status=DocumentStatus.INDEXED.value,
                        qdrant_point_id=point_id,
                        metadata_json=json.dumps(meta, ensure_ascii=False),
                        created_at=created_ts,
                    )
                )
                rag_chunks.append(
                    mods["models"].KnowledgeChunk(
                        doc_id=doc.doc_id,
                        chunk_id=chunk_id,
                        tenant_id=doc.tenant_id,
                        allowed_roles=doc_roles,
                        title=title_val,
                        content=unit.content,
                        source=source_val,
                        metadata=meta,
                    )
                )

            # 文档入库绝不加 query_instruction 前缀
            embed_texts = [f"{ch.title}\n{ch.content}" for ch in rag_chunks]
            vectors = await self._embedder.aembed_documents(embed_texts)

            # 先写 staging Collection（预览视图），绝不触碰生效 Collection 与 active BM25
            await asyncio.to_thread(
                self._staging_dense.delete_by_doc_id,
                doc.tenant_id,
                doc.doc_id,
            )
            await asyncio.to_thread(
                self._staging_dense.upsert_with_vectors,
                rag_chunks,
                vectors,
            )

            async with self._db.session_factory() as session:
                await session.execute(
                    delete(KnowledgeChunkORM).where(
                        KnowledgeChunkORM.doc_id == doc.doc_id,
                        KnowledgeChunkORM.tenant_id == doc.tenant_id,
                    )
                )
                session.add_all(chunk_orms)
                await session.execute(
                    update(KnowledgeDocumentORM)
                    .where(
                        KnowledgeDocumentORM.doc_id == doc.doc_id,
                        KnowledgeDocumentORM.tenant_id == doc.tenant_id,
                    )
                    .values(
                        status=DocumentStatus.INDEXED.value,
                        chunk_count=len(chunk_orms),
                        embedding_model=str(self._embedder.model_name),
                        embedding_dims=int(self._embedder.dims),
                        error_code=None,
                        error_message=None,
                        updated_at=utc_now(),
                    )
                )
                await session.execute(
                    update(KnowledgeBaseORM)
                    .where(
                        KnowledgeBaseORM.kb_id == doc.kb_id,
                        KnowledgeBaseORM.tenant_id == doc.tenant_id,
                        (KnowledgeBaseORM.embedding_dims.is_(None))
                        | (KnowledgeBaseORM.embedding_model == ""),
                    )
                    .values(
                        embedding_model=str(self._embedder.model_name),
                        embedding_dims=int(self._embedder.dims),
                        updated_at=utc_now(),
                    )
                )
                await session.commit()
                updated = await self._get_doc_orm(session, ctx, doc.doc_id, for_write=True)
            return _doc_to_dto(updated)
        except Exception as exc:
            error_code = _classify_error_code(exc)
            error_msg = sanitize_error_message(exc)
            logger.warning("文档解析/向量化失败（doc_id=%s, code=%s）: %s", doc.doc_id, error_code, error_msg)
            # 清理可能写入一半的 staging 向量
            try:
                await asyncio.to_thread(
                    self._staging_dense.delete_by_doc_id,
                    doc.tenant_id,
                    doc.doc_id,
                )
            except Exception:
                logger.warning("失败清理 staging 向量异常（doc_id=%s）", doc.doc_id)
            async with self._db.session_factory() as session:
                await session.execute(
                    update(KnowledgeDocumentORM)
                    .where(
                        KnowledgeDocumentORM.doc_id == doc.doc_id,
                        KnowledgeDocumentORM.tenant_id == doc.tenant_id,
                    )
                    .values(
                        status=DocumentStatus.FAILED.value,
                        error_code=error_code,
                        error_message=error_msg,
                        updated_at=utc_now(),
                    )
                )
                await session.commit()
                failed_doc = await self._get_doc_orm(session, ctx, doc.doc_id, for_write=True)
            return _doc_to_dto(failed_doc)

    async def publish_document(self, ctx: RuntimeContext, doc_id: str) -> KnowledgeDocumentDTO:
        """发布文档（indexed/disabled -> published）：先写生效 Qdrant，再提交 PG，再更新 BM25，最后清理 staging。"""
        self._require_started()
        self._require_admin(ctx)

        async with self._db.session_factory() as session:
            doc = await self._get_doc_orm(session, ctx, doc_id, for_write=True)
            if doc.status == DocumentStatus.PARSING.value:
                raise KnowledgeError("DOCUMENT_BUSY", "文档正在解析中，暂不可发布。", status_code=409)
            if doc.status not in {DocumentStatus.INDEXED.value, DocumentStatus.DISABLED.value}:
                raise KnowledgeError(
                    "INVALID_DOCUMENT_STATE",
                    f"仅 indexed 或 disabled 状态支持发布，当前状态为 '{doc.status}'。",
                    status_code=409,
                )
            self._check_embedding_space(
                stored_model=doc.embedding_model,
                stored_dims=doc.embedding_dims,
                scope_label=f"文档 '{doc.title}'",
            )
            chunks = (
                await session.execute(
                    select(KnowledgeChunkORM)
                    .where(
                        KnowledgeChunkORM.doc_id == doc.doc_id,
                        KnowledgeChunkORM.tenant_id == ctx.tenant_id,
                    )
                    .order_by(KnowledgeChunkORM.chunk_index.asc())
                )
            ).scalars().all()
            if not chunks:
                raise KnowledgeError(
                    "INVALID_DOCUMENT_STATE",
                    "文档缺少切片记录，无法发布，请重试解析。",
                    status_code=409,
                )

        # 构造带 published 状态的 RAG chunks
        rag_chunks = []
        for row in chunks:
            ch = self._to_rag_chunk(row)
            meta = dict(ch.metadata)
            meta["status"] = DocumentStatus.PUBLISHED.value
            rag_chunks.append(ch.model_copy(update={"metadata": meta}))

        # 优先从 staging 复用向量（避免二次调用 Embedding）；缺失则从 DB 真相源重算
        reused_map: dict[str, list[float]] = {}
        if hasattr(self._staging_dense, "get_vectors_by_doc_id"):
            try:
                reused_map = await asyncio.to_thread(
                    self._staging_dense.get_vectors_by_doc_id,
                    doc.tenant_id,
                    doc.doc_id,
                )
            except Exception:
                reused_map = {}

        vectors: list[list[float]] = []
        if len(reused_map) == len(rag_chunks) and all(ch.chunk_id in reused_map for ch in rag_chunks):
            vectors = [reused_map[ch.chunk_id] for ch in rag_chunks]
        else:
            try:
                vectors = await self._embedder.aembed_documents(
                    [f"{ch.title}\n{ch.content}" for ch in rag_chunks]
                )
            except Exception as exc:
                raise KnowledgeError(
                    "EMBEDDING_UNAVAILABLE",
                    f"发布阶段计算向量失败：{sanitize_error_message(exc)}",
                    status_code=502,
                ) from exc

        # 第 1 步：写入生效 Qdrant（幂等 upsert；失败直接中止，PG 仍保持原状）
        try:
            await asyncio.to_thread(
                self._active_dense.upsert_with_vectors,
                rag_chunks,
                vectors,
            )
        except Exception as exc:
            raise KnowledgeError(
                "INDEX_SYNC_FAILED",
                f"写入生效向量库失败：{sanitize_error_message(exc)}",
                status_code=502,
            ) from exc

        # 第 2 步：条件提交 PG（失败则回滚补偿删除 active Qdrant）
        now = utc_now()
        try:
            async with self._db.session_factory() as session:
                res = await session.execute(
                    update(KnowledgeDocumentORM)
                    .where(
                        KnowledgeDocumentORM.doc_id == doc.doc_id,
                        KnowledgeDocumentORM.tenant_id == ctx.tenant_id,
                        KnowledgeDocumentORM.status.in_(
                            [DocumentStatus.INDEXED.value, DocumentStatus.DISABLED.value]
                        ),
                    )
                    .values(
                        status=DocumentStatus.PUBLISHED.value,
                        published_by=ctx.user_id,
                        published_at=now,
                        disabled_at=None,
                        updated_at=now,
                    )
                )
                if res.rowcount != 1:
                    raise KnowledgeError(
                        "INVALID_DOCUMENT_STATE",
                        "文档状态已发生并发变更，请刷新后重试。",
                        status_code=409,
                    )
                await session.execute(
                    update(KnowledgeChunkORM)
                    .where(
                        KnowledgeChunkORM.doc_id == doc.doc_id,
                        KnowledgeChunkORM.tenant_id == ctx.tenant_id,
                    )
                    .values(status=DocumentStatus.PUBLISHED.value)
                )
                await session.commit()
                published_doc = await self._get_doc_orm(session, ctx, doc.doc_id, for_write=True)
        except Exception:
            # 补偿：绝不允许“Qdrant 已存在但 PG 未发布”
            try:
                await asyncio.to_thread(
                    self._active_dense.delete_by_doc_id,
                    doc.tenant_id,
                    doc.doc_id,
                )
            except Exception:
                logger.error("发布回滚补偿删除 active Qdrant 失败（doc_id=%s）", doc.doc_id)
            raise

        # 第 3 步：更新生效 BM25（锁内原子写入）
        self._active_bm25.upsert(rag_chunks)

        # 第 4 步：尽力清理 staging 预览向量（避免重复占用）
        try:
            await asyncio.to_thread(
                self._staging_dense.delete_by_doc_id,
                doc.tenant_id,
                doc.doc_id,
            )
        except Exception:
            logger.warning("发布后清理 staging 向量失败（已忽略，不影响生效视图，doc_id=%s）", doc.doc_id)

        return _doc_to_dto(published_doc)

    async def disable_document(self, ctx: RuntimeContext, doc_id: str) -> KnowledgeDocumentDTO:
        """下架文档（published -> disabled）：先更新 PG 与移除 BM25，再物理删除生效 Qdrant。"""
        self._require_started()
        self._require_admin(ctx)
        now = utc_now()

        async with self._db.session_factory() as session:
            doc = await self._get_doc_orm(session, ctx, doc_id, for_write=True)
            if doc.status == DocumentStatus.PARSING.value:
                raise KnowledgeError("DOCUMENT_BUSY", "文档正在解析中，暂不可下架。", status_code=409)
            if doc.status != DocumentStatus.PUBLISHED.value:
                raise KnowledgeError(
                    "INVALID_DOCUMENT_STATE",
                    f"仅 published 状态文档支持下架，当前状态为 '{doc.status}'。",
                    status_code=409,
                )
            res = await session.execute(
                update(KnowledgeDocumentORM)
                .where(
                    KnowledgeDocumentORM.doc_id == doc.doc_id,
                    KnowledgeDocumentORM.tenant_id == ctx.tenant_id,
                    KnowledgeDocumentORM.status == DocumentStatus.PUBLISHED.value,
                )
                .values(
                    status=DocumentStatus.DISABLED.value,
                    disabled_at=now,
                    updated_at=now,
                )
            )
            if res.rowcount != 1:
                raise KnowledgeError(
                    "INVALID_DOCUMENT_STATE",
                    "文档状态已变更，请刷新后重试。",
                    status_code=409,
                )
            await session.execute(
                update(KnowledgeChunkORM)
                .where(
                    KnowledgeChunkORM.doc_id == doc.doc_id,
                    KnowledgeChunkORM.tenant_id == ctx.tenant_id,
                )
                .values(status=DocumentStatus.DISABLED.value)
            )
            await session.commit()
            disabled_doc = await self._get_doc_orm(session, ctx, doc.doc_id, for_write=True)

        # 立即移除生效 BM25（配合检索期 DB published 双重校验，确保下架瞬间不可召回）
        self._active_bm25.delete_by_doc_id(doc.tenant_id, doc.doc_id)

        try:
            await asyncio.to_thread(
                self._active_dense.delete_by_doc_id,
                doc.tenant_id,
                doc.doc_id,
            )
            await asyncio.to_thread(
                self._staging_dense.delete_by_doc_id,
                doc.tenant_id,
                doc.doc_id,
            )
        except Exception as exc:
            raise KnowledgeError(
                "INDEX_SYNC_FAILED",
                f"文档已在数据库标记下架且停止召回，但向量库清理失败，请重试：{sanitize_error_message(exc)}",
                status_code=502,
            ) from exc

        return _doc_to_dto(disabled_doc)

    async def delete_document(self, ctx: RuntimeContext, doc_id: str) -> dict[str, Any]:
        """删除文档：先停止召回（DB disabled + 移除 BM25），再删双 Qdrant，再删 DB 级联与原文件。"""
        self._require_started()
        self._require_admin(ctx)

        async with self._db.session_factory() as session:
            doc = await self._get_doc_orm(session, ctx, doc_id, for_write=True)
            if doc.status == DocumentStatus.PARSING.value:
                raise KnowledgeError("DOCUMENT_BUSY", "文档正在解析中，禁止删除。", status_code=409)
            was_published = doc.status == DocumentStatus.PUBLISHED.value
            rel_path = doc.storage_rel_path
            tenant_id = doc.tenant_id
            if was_published:
                await session.execute(
                    update(KnowledgeDocumentORM)
                    .where(
                        KnowledgeDocumentORM.doc_id == doc_id,
                        KnowledgeDocumentORM.tenant_id == tenant_id,
                    )
                    .values(status=DocumentStatus.DISABLED.value, updated_at=utc_now())
                )
                await session.execute(
                    update(KnowledgeChunkORM)
                    .where(
                        KnowledgeChunkORM.doc_id == doc_id,
                        KnowledgeChunkORM.tenant_id == tenant_id,
                    )
                    .values(status=DocumentStatus.DISABLED.value)
                )
                await session.commit()

        self._active_bm25.delete_by_doc_id(tenant_id, doc_id)

        try:
            await asyncio.to_thread(self._active_dense.delete_by_doc_id, tenant_id, doc_id)
            await asyncio.to_thread(self._staging_dense.delete_by_doc_id, tenant_id, doc_id)
        except Exception as exc:
            raise KnowledgeError(
                "INDEX_SYNC_FAILED",
                f"文档已停用召回，但清理向量库失败，请重试删除：{sanitize_error_message(exc)}",
                status_code=502,
            ) from exc

        async with self._db.session_factory() as session:
            await session.execute(
                delete(KnowledgeChunkORM).where(
                    KnowledgeChunkORM.doc_id == doc_id,
                    KnowledgeChunkORM.tenant_id == tenant_id,
                )
            )
            await session.execute(
                delete(KnowledgeDocumentORM).where(
                    KnowledgeDocumentORM.doc_id == doc_id,
                    KnowledgeDocumentORM.tenant_id == tenant_id,
                )
            )
            await session.commit()

        try:
            file_path = self._safe_storage_path(rel_path)
            if file_path.is_file():
                file_path.unlink()
        except Exception:
            logger.warning("删除本地原文件失败（已忽略，doc_id=%s）", doc_id)

        return {"doc_id": doc_id, "deleted": True}

    # ========================================================================
    # 查询文档与切片
    # ========================================================================
    async def _get_doc_orm(
        self,
        session: Any,
        ctx: RuntimeContext,
        doc_id: str,
        *,
        for_write: bool = False,
    ) -> KnowledgeDocumentORM:
        row = (
            await session.execute(
                select(KnowledgeDocumentORM).where(
                    KnowledgeDocumentORM.doc_id == doc_id,
                    KnowledgeDocumentORM.tenant_id == ctx.tenant_id,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise KnowledgeError("DOCUMENT_NOT_FOUND", f"未找到文档 '{doc_id}'。", status_code=404)
        if not for_write:
            if row.status != DocumentStatus.PUBLISHED.value:
                raise KnowledgeError("DOCUMENT_NOT_FOUND", f"未找到文档 '{doc_id}'。", status_code=404)
            if not ctx.has_any_role(decode_roles(row.allowed_roles_json)):
                raise KnowledgeError("DOCUMENT_NOT_FOUND", f"未找到文档 '{doc_id}'。", status_code=404)
        return row

    async def list_documents(
        self,
        ctx: RuntimeContext,
        kb_id: str,
        *,
        status: str | None = None,
        q: str | None = None,
    ) -> list[KnowledgeDocumentDTO]:
        self._require_started()
        is_admin = ctx.has_role("admin")
        async with self._db.session_factory() as session:
            await self._get_kb_orm(session, ctx, kb_id, for_write=is_admin)
            stmt = select(KnowledgeDocumentORM).where(
                KnowledgeDocumentORM.kb_id == kb_id,
                KnowledgeDocumentORM.tenant_id == ctx.tenant_id,
            )
            if not is_admin:
                stmt = stmt.where(KnowledgeDocumentORM.status == DocumentStatus.PUBLISHED.value)
            elif status and status.strip():
                stmt = stmt.where(KnowledgeDocumentORM.status == status.strip().lower())
            if q and q.strip():
                pattern = f"%{q.strip()}%"
                stmt = stmt.where(
                    KnowledgeDocumentORM.title.ilike(pattern)
                    | KnowledgeDocumentORM.filename.ilike(pattern)
                )
            rows = (
                await session.execute(stmt.order_by(KnowledgeDocumentORM.created_at.desc()))
            ).scalars().all()

        result: list[KnowledgeDocumentDTO] = []
        for row in rows:
            if not is_admin and not ctx.has_any_role(decode_roles(row.allowed_roles_json)):
                continue
            result.append(_doc_to_dto(row))
        return result

    async def get_document(self, ctx: RuntimeContext, doc_id: str) -> KnowledgeDocumentDTO:
        self._require_started()
        is_admin = ctx.has_role("admin")
        async with self._db.session_factory() as session:
            row = await self._get_doc_orm(session, ctx, doc_id, for_write=is_admin)
        return _doc_to_dto(row)

    async def list_chunks(
        self,
        ctx: RuntimeContext,
        doc_id: str,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        self._require_started()
        is_admin = ctx.has_role("admin")
        safe_limit = max(1, min(200, int(limit)))
        safe_offset = max(0, int(offset))
        async with self._db.session_factory() as session:
            doc = await self._get_doc_orm(session, ctx, doc_id, for_write=is_admin)
            total = int(
                (
                    await session.execute(
                        select(func.count(KnowledgeChunkORM.chunk_id)).where(
                            KnowledgeChunkORM.doc_id == doc.doc_id,
                            KnowledgeChunkORM.tenant_id == ctx.tenant_id,
                        )
                    )
                ).scalar_one()
            )
            rows = (
                await session.execute(
                    select(KnowledgeChunkORM)
                    .where(
                        KnowledgeChunkORM.doc_id == doc.doc_id,
                        KnowledgeChunkORM.tenant_id == ctx.tenant_id,
                    )
                    .order_by(KnowledgeChunkORM.chunk_index.asc())
                    .offset(safe_offset)
                    .limit(safe_limit)
                )
            ).scalars().all()
        return {
            "doc_id": doc.doc_id,
            "doc_title": doc.title,
            "status": doc.status,
            "total": total,
            "limit": safe_limit,
            "offset": safe_offset,
            "chunks": [_chunk_to_dto(r).model_dump() for r in rows],
        }

    # ========================================================================
    # 混合检索（调试接口 + Agent 专用只读 published 入口）
    # ========================================================================
    async def _run_hybrid_search(
        self,
        ctx: RuntimeContext,
        *,
        query: str,
        top_k: int,
        kb_id: str | None = None,
        include_indexed: bool = False,
        use_rerank: bool | None = None,
    ) -> tuple[list[KnowledgeSearchHitDTO], int, int, float]:
        mods = self._load_rag_modules()
        config = self._resolve_config()
        start = time.perf_counter()

        cleaned_query = query.strip()
        if not cleaned_query:
            return [], 0, 0, 0.0

        candidate_k = max(top_k * 3, 12)
        query_vector = await self._embedder.aembed_query(cleaned_query)

        # 1. 生效视图召回（仅 published）
        active_sparse_hits = await asyncio.to_thread(
            self._active_bm25.search,
            cleaned_query,
            ctx,
            top_k=candidate_k,
            kb_id=kb_id,
            statuses=(DocumentStatus.PUBLISHED.value,),
        )
        active_dense_hits = await asyncio.to_thread(
            self._active_dense.search_by_vector,
            query_vector,
            ctx,
            top_k=candidate_k,
            kb_id=kb_id,
            statuses=(DocumentStatus.PUBLISHED.value,),
        )

        # 2. 可选 indexed 预览（仅 admin 调试可开启，物理隔离于 staging Collection 与临时 BM25）
        sparse_hits = list(active_sparse_hits)
        dense_hits = list(active_dense_hits)
        if include_indexed:
            async with self._db.session_factory() as session:
                stmt = select(KnowledgeChunkORM).where(
                    KnowledgeChunkORM.tenant_id == ctx.tenant_id,
                    KnowledgeChunkORM.status == DocumentStatus.INDEXED.value,
                )
                if kb_id:
                    stmt = stmt.where(KnowledgeChunkORM.kb_id == kb_id)
                indexed_rows = (await session.execute(stmt)).scalars().all()
            if indexed_rows:
                tmp_bm25 = mods["engines"].PurePythonBM25Retriever()
                tmp_bm25.replace_all([self._to_rag_chunk(r) for r in indexed_rows])
                staging_sparse = tmp_bm25.search(
                    cleaned_query,
                    ctx,
                    top_k=candidate_k,
                    kb_id=kb_id,
                    statuses=(DocumentStatus.INDEXED.value,),
                )
                sparse_hits = sorted(
                    [*sparse_hits, *staging_sparse],
                    key=lambda h: float(h.bm25_score or h.score),
                    reverse=True,
                )[:candidate_k]
            staging_dense = await asyncio.to_thread(
                self._staging_dense.search_by_vector,
                query_vector,
                ctx,
                top_k=candidate_k,
                kb_id=kb_id,
                statuses=(DocumentStatus.INDEXED.value,),
            )
            dense_hits = sorted(
                [*dense_hits, *staging_dense],
                key=lambda h: float(h.vector_score or h.score),
                reverse=True,
            )[:candidate_k]

        fused = mods["pipeline"].reciprocal_rank_fusion(
            sparse_hits,
            dense_hits,
            rrf_k=config.rrf_k,
            bm25_weight=config.bm25_weight,
            vector_weight=config.vector_weight,
        )

        # 防御性租户/角色二次核验
        safe_fused = [
            h
            for h in fused
            if h.tenant_id == ctx.tenant_id and ctx.has_any_role(h.allowed_roles)
        ]

        should_rerank = (
            self._reranker is not None
            and (config.rerank_enabled if use_rerank is None else bool(use_rerank))
        )
        if should_rerank and self._reranker is not None:
            ranked = self._reranker.rerank(cleaned_query, safe_fused, top_k=top_k * 2)
        else:
            ranked = safe_fused

        # 3. DB 状态与元数据双重核验（保证下架/删除文档 0% 漏出）
        doc_ids = list({h.doc_id for h in ranked})
        kb_ids = list({str(h.metadata.get("kb_id", "")) for h in ranked if h.metadata.get("kb_id")})
        allowed_statuses = (
            {DocumentStatus.PUBLISHED.value, DocumentStatus.INDEXED.value}
            if include_indexed
            else {DocumentStatus.PUBLISHED.value}
        )
        doc_map: dict[str, KnowledgeDocumentORM] = {}
        kb_name_map: dict[str, str] = {}
        if doc_ids:
            async with self._db.session_factory() as session:
                doc_rows = (
                    await session.execute(
                        select(KnowledgeDocumentORM).where(
                            KnowledgeDocumentORM.tenant_id == ctx.tenant_id,
                            KnowledgeDocumentORM.doc_id.in_(doc_ids),
                            KnowledgeDocumentORM.status.in_(list(allowed_statuses)),
                        )
                    )
                ).scalars().all()
                doc_map = {r.doc_id: r for r in doc_rows}
                if kb_ids:
                    kb_rows = (
                        await session.execute(
                            select(KnowledgeBaseORM).where(
                                KnowledgeBaseORM.tenant_id == ctx.tenant_id,
                                KnowledgeBaseORM.kb_id.in_(kb_ids),
                            )
                        )
                    ).scalars().all()
                    kb_name_map = {r.kb_id: r.name for r in kb_rows}

        ghost_doc_ids: set[str] = set()
        final_hits: list[KnowledgeSearchHitDTO] = []
        for h in ranked:
            doc_row = doc_map.get(h.doc_id)
            if doc_row is None:
                ghost_doc_ids.add(h.doc_id)
                continue
            if not ctx.has_any_role(decode_roles(doc_row.allowed_roles_json)):
                continue
            final_hits.append(
                KnowledgeSearchHitDTO(
                    citation_id=make_citation_id(ctx.tenant_id, h.chunk_id),
                    doc_id=h.doc_id,
                    kb_id=doc_row.kb_id,
                    kb_name=kb_name_map.get(doc_row.kb_id, ""),
                    chunk_id=h.chunk_id,
                    chunk_index=int(h.metadata.get("chunk_index", 0) or 0),
                    doc_title=doc_row.title,
                    doc_status=doc_row.status,
                    source=h.source or doc_row.filename,
                    vector_score=round(h.vector_score, 6) if h.vector_score is not None else None,
                    bm25_score=round(h.bm25_score, 6) if h.bm25_score is not None else None,
                    fused_score=round(
                        h.fused_score if h.fused_score is not None else h.score, 6
                    ),
                    rerank_score=round(h.rerank_score, 6) if h.rerank_score is not None else None,
                    vector_rank=h.vector_rank,
                    bm25_rank=h.bm25_rank,
                    content=h.snippet,
                    metadata=dict(h.metadata),
                )
            )
            if len(final_hits) >= top_k:
                break

        if ghost_doc_ids:
            logger.warning(
                "检索命中幽灵向量并已通过数据库状态交集拦截: tenant_id=%s include_indexed=%s doc_ids=%s",
                ctx.tenant_id,
                include_indexed,
                sorted(ghost_doc_ids),
            )

        elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
        return final_hits, len(sparse_hits), len(dense_hits), elapsed_ms

    async def search_debug(
        self,
        ctx: RuntimeContext,
        *,
        query: str,
        kb_id: str | None = None,
        top_k: int = 5,
        include_indexed: bool = False,
        use_rerank: bool | None = None,
    ) -> KnowledgeSearchResponseDTO:
        self._require_started()
        if include_indexed:
            self._require_admin(ctx)
        cleaned_kb = (kb_id or "").strip() or None
        if cleaned_kb:
            async with self._db.session_factory() as session:
                kb = await self._get_kb_orm(
                    session,
                    ctx,
                    cleaned_kb,
                    for_write=ctx.has_role("admin"),
                )
                self._check_embedding_space(
                    stored_model=kb.embedding_model or None,
                    stored_dims=kb.embedding_dims,
                    scope_label=f"知识库 '{kb.name}'",
                )
        config = self._resolve_config()
        effective_k = max(1, min(int(top_k), 20))
        try:
            hits, bm25_cands, vec_cands, elapsed_ms = await self._run_hybrid_search(
                ctx,
                query=query,
                top_k=effective_k,
                kb_id=cleaned_kb,
                include_indexed=include_indexed,
                use_rerank=use_rerank,
            )
        except Exception as exc:
            if isinstance(exc, KnowledgeError):
                raise
            raise KnowledgeError(
                "EMBEDDING_UNAVAILABLE",
                f"检索服务调用失败：{sanitize_error_message(exc)}",
                status_code=502,
            ) from exc

        return KnowledgeSearchResponseDTO(
            query=query.strip(),
            kb_id=cleaned_kb,
            include_indexed=include_indexed,
            embedding_model=str(self._embedder.model_name),
            embedding_dims=int(self._embedder.dims),
            backend=config.backend,
            top_k_applied=effective_k,
            bm25_candidates=bm25_cands,
            vector_candidates=vec_cands,
            elapsed_ms=elapsed_ms,
            hits=hits,
        )

    async def search_published_for_agent(
        self,
        ctx: RuntimeContext,
        *,
        query: str,
        top_k: int | None = None,
        use_rerank: bool | None = None,
    ) -> dict[str, Any]:
        """Agent 专用检索入口：强制仅查 published 文档、强制按 tenant_id/roles 隔离并预算截断。"""
        self._require_started()
        config = self._resolve_config()
        requested_k = config.default_top_k if top_k is None else int(top_k)
        effective_k = max(1, min(requested_k, config.hard_max_top_k))

        hits, _bm25_c, _vec_c, _elapsed = await self._run_hybrid_search(
            ctx,
            query=query,
            top_k=effective_k,
            kb_id=None,
            include_indexed=False,  # 硬编码 False，物理与逻辑双隔离
            use_rerank=use_rerank,
        )

        max_snippet = int(config.max_snippet_chars)
        max_total = int(config.max_total_chars)
        used_chars = 0
        truncated = False
        results: list[dict[str, Any]] = []
        for idx, hit in enumerate(hits, start=1):
            remaining = max_total - used_chars
            if remaining <= 20:
                truncated = True
                break
            compact = " ".join(hit.content.split())
            snippet = compact
            if len(snippet) > max_snippet:
                snippet = snippet[: max(1, max_snippet - 3)].rstrip() + "..."
                truncated = True
            if len(snippet) > remaining:
                snippet = snippet[: max(1, remaining - 3)].rstrip() + "..."
                truncated = True
            used_chars += len(snippet)
            results.append(
                {
                    "marker": f"S{idx}",
                    "citation_id": hit.citation_id,
                    "doc_id": hit.doc_id,
                    "chunk_id": hit.chunk_id,
                    "title": hit.doc_title,
                    "source": hit.source,
                    "score": hit.fused_score,
                    "vector_score": hit.vector_score,
                    "bm25_score": hit.bm25_score,
                    "snippet": snippet,
                    "content": hit.content[: max(max_snippet, 1200)],
                }
            )

        return {
            "ok": True,
            "query": query.strip(),
            "count": len(results),
            "top_k_applied": effective_k,
            "truncated": truncated,
            "total_chars": used_chars,
            "max_total_chars": max_total,
            "results": results,
        }

    async def get_stats(self, ctx: RuntimeContext) -> KnowledgeStatsDTO:
        """按租户汇总文档状态统计；非 admin 严格仅返回 published 计数。"""
        is_admin = ctx.has_role("admin")
        async with self._db.session_factory() as session:
            kb_rows = (
                await session.execute(
                    select(KnowledgeBaseORM).where(KnowledgeBaseORM.tenant_id == ctx.tenant_id)
                )
            ).scalars().all()
            if is_admin:
                kb_count = len(kb_rows)
            else:
                kb_count = sum(
                    1
                    for kb in kb_rows
                    if ctx.has_any_role(decode_roles(kb.allowed_roles_json))
                )

            stmt = (
                select(KnowledgeDocumentORM.status, func.count(KnowledgeDocumentORM.doc_id))
                .where(KnowledgeDocumentORM.tenant_id == ctx.tenant_id)
                .group_by(KnowledgeDocumentORM.status)
            )
            if not is_admin:
                stmt = stmt.where(
                    KnowledgeDocumentORM.status == DocumentStatus.PUBLISHED.value
                )
            rows = (await session.execute(stmt)).all()

        by_status: dict[str, int] = {str(status): int(count) for status, count in rows}
        published = by_status.get(DocumentStatus.PUBLISHED.value, 0)
        if not is_admin:
            return KnowledgeStatsDTO(
                scope="published_only",
                kb_count=kb_count,
                total=published,
                published=published,
                by_status={DocumentStatus.PUBLISHED.value: published} if published else {},
            )

        indexed = by_status.get(DocumentStatus.INDEXED.value, 0)
        uploading_or_parsing = by_status.get(DocumentStatus.UPLOADED.value, 0) + by_status.get(
            DocumentStatus.PARSING.value, 0
        )
        disabled = by_status.get(DocumentStatus.DISABLED.value, 0)
        failed = by_status.get(DocumentStatus.FAILED.value, 0)
        total = sum(by_status.values())
        return KnowledgeStatsDTO(
            scope="all",
            kb_count=kb_count,
            total=total,
            published=published,
            indexed=indexed,
            uploading_or_parsing=uploading_or_parsing,
            disabled=disabled,
            failed=failed,
            by_status=by_status,
        )
