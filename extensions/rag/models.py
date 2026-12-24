from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from core.context import RuntimeContext

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


class RAGDependencyError(ModuleNotFoundError):
    """启用真实向量库后端但缺少可选依赖时抛出，提示执行 `uv sync --extra rag`。"""

    def __init__(self, missing_module: str = "qdrant_client") -> None:
        super().__init__(
            f"缺少可选依赖 '{missing_module}'，请执行 `uv sync --extra rag` 安装 Qdrant 向量检索依赖。",
            name=missing_module,
        )


class EmbeddingConfigError(RuntimeError):
    """真实语义 Embedding 配置缺失或非法。"""


class EmbeddingDimensionMismatchError(RuntimeError):
    """Embedding 向量维度与已有 Qdrant Collection 或元数据不一致。"""


class EmbeddingModelMismatchError(RuntimeError):
    """Embedding 模型标识与知识库既有索引元数据不一致。"""


class RAGConfig(BaseModel):
    """extensions/rag 独立配置（按需从环境变量读取，裁剪目录不污染 config/settings.py）。"""

    backend: Literal["memory", "qdrant"] = Field(default="memory")
    qdrant_url: str = Field(default="http://localhost:6333")
    qdrant_api_key: str = Field(default="")
    qdrant_path: str = Field(
        default="",
        description="非空时启用 Qdrant 本地嵌入式文件模式（无需单独启动 Qdrant 容器）",
    )
    qdrant_collection: str = Field(
        default="agent_knowledge_base",
        pattern=r"^[a-zA-Z0-9_-]{1,128}$",
    )
    qdrant_staging_collection: str = Field(
        default="",
        description="留空时默认为 <qdrant_collection>_staging，物理隔离 indexed 预览向量",
    )
    fallback_to_memory: bool = Field(
        default=False,
        description="true 时若未安装 qdrant-client 自动降级为纯 Python 内存检索并打印告警",
    )
    embedding_provider: Literal["hashing", "openai_compatible"] = Field(default="hashing")
    embedding_base_url: str = Field(default="")
    embedding_model: str = Field(default="")
    embedding_api_key: str = Field(default="")
    embedding_dims: int = Field(default=128, ge=16, le=8192)
    embedding_query_instruction: str = Field(
        default="",
        description="可选 query 侧指令前缀（如 Qwen3-Embedding 的 Instruct 任务描述）；文档入库不附加",
    )
    embedding_batch_size: int = Field(default=16, ge=1, le=256)
    embedding_timeout_seconds: float = Field(default=60.0, gt=0.0, le=300.0)
    rrf_k: int = Field(default=60, ge=1, le=200)
    bm25_weight: float = Field(default=1.0, ge=0.0)
    vector_weight: float = Field(default=1.0, ge=0.0)
    rerank_enabled: bool = Field(default=False)
    rerank_provider: Literal["lexical", "openai_compatible"] = Field(default="lexical")
    rerank_base_url: str = Field(default="")
    rerank_model: str = Field(default="")
    rerank_api_key: str = Field(default="")
    rerank_timeout_seconds: float = Field(default=30.0, gt=0.0, le=120.0)
    rerank_candidates: int = Field(default=16, ge=2, le=50)
    default_top_k: int = Field(default=5, ge=1, le=20)
    hard_max_top_k: int = Field(default=10, ge=1, le=50)
    max_snippet_chars: int = Field(default=500, ge=50, le=4000)
    max_total_chars: int = Field(default=3000, ge=200, le=20000)

    @property
    def resolved_staging_collection(self) -> str:
        custom = self.qdrant_staging_collection.strip()
        return custom or f"{self.qdrant_collection}_staging"

    @model_validator(mode="after")
    def _validate_qdrant_endpoint(self) -> RAGConfig:
        if self.backend == "qdrant":
            has_path = bool(self.qdrant_path.strip())
            has_url = bool(self.qdrant_url.strip())
            if not has_path and not has_url:
                raise ValueError(
                    "RAG_BACKEND=qdrant 时必须至少配置 QDRANT_URL（远程模式）或 QDRANT_PATH（本地嵌入式模式）。"
                )
        return self

    @property
    def qdrant_mode(self) -> Literal["local_path", "remote_url"]:
        return "local_path" if self.qdrant_path.strip() else "remote_url"

    @property
    def resolved_qdrant_path(self) -> Path | None:
        raw = self.qdrant_path.strip()
        if not raw:
            return None
        path = Path(raw)
        return path if path.is_absolute() else (PROJECT_ROOT / path).resolve()

    @classmethod
    def from_env(cls) -> RAGConfig:
        raw_backend = os.getenv("RAG_BACKEND", "memory").strip().lower()
        backend: Literal["memory", "qdrant"] = "qdrant" if raw_backend == "qdrant" else "memory"
        rerank_raw = os.getenv("RAG_RERANK_ENABLED", "false").strip().lower()
        rerank_enabled = rerank_raw in {"1", "true", "yes", "on"}
        fallback_raw = os.getenv("RAG_FALLBACK_TO_MEMORY", "false").strip().lower()
        fallback_to_memory = fallback_raw in {"1", "true", "yes", "on"}

        # 优先读取标准 QDRANT_* 变量，兼容早期 RAG_QDRANT_* 变量名
        qdrant_url = os.getenv("QDRANT_URL", os.getenv("RAG_QDRANT_URL", "http://localhost:6333"))
        qdrant_collection = os.getenv(
            "QDRANT_COLLECTION",
            os.getenv("RAG_QDRANT_COLLECTION", "agent_knowledge_base"),
        )
        emb_base_url = os.getenv("EMBEDDING_BASE_URL", "").strip()
        emb_model = os.getenv("EMBEDDING_MODEL", "").strip()
        raw_emb_provider = os.getenv("EMBEDDING_PROVIDER", "").strip().lower()
        if raw_emb_provider == "openai_compatible" or (
            not raw_emb_provider and (emb_base_url or emb_model)
        ):
            emb_provider: Literal["hashing", "openai_compatible"] = "openai_compatible"
        else:
            emb_provider = "hashing"
        raw_dims = os.getenv("EMBEDDING_DIMS", os.getenv("RAG_EMBEDDING_DIMS", "")).strip()
        emb_dims = int(raw_dims) if raw_dims else (1024 if emb_provider == "openai_compatible" else 128)
        emb_api_key = os.getenv("EMBEDDING_API_KEY", "").strip()
        rerank_model = os.getenv("RERANK_MODEL", "").strip()
        rerank_base_url = os.getenv("RERANK_BASE_URL", "").strip() or (
            emb_base_url if rerank_model else ""
        )
        rerank_api_key = os.getenv("RERANK_API_KEY", "").strip() or (
            emb_api_key if rerank_model and rerank_base_url == emb_base_url else ""
        )
        raw_rerank_provider = os.getenv("RERANK_PROVIDER", "").strip().lower()
        if raw_rerank_provider == "openai_compatible" or (
            not raw_rerank_provider and rerank_model
        ):
            rerank_provider: Literal["lexical", "openai_compatible"] = "openai_compatible"
        else:
            rerank_provider = "lexical"
        return cls(
            backend=backend,
            qdrant_url=qdrant_url.strip(),
            qdrant_api_key=os.getenv("QDRANT_API_KEY", "").strip(),
            qdrant_path=os.getenv("QDRANT_PATH", "").strip(),
            qdrant_collection=qdrant_collection.strip() or "agent_knowledge_base",
            qdrant_staging_collection=os.getenv("QDRANT_STAGING_COLLECTION", "").strip(),
            fallback_to_memory=fallback_to_memory,
            embedding_provider=emb_provider,
            embedding_base_url=emb_base_url,
            embedding_model=emb_model,
            embedding_api_key=emb_api_key,
            embedding_dims=emb_dims,
            embedding_query_instruction=os.getenv("EMBEDDING_QUERY_INSTRUCTION", "").strip(),
            embedding_batch_size=int(os.getenv("EMBEDDING_BATCH_SIZE", "16")),
            embedding_timeout_seconds=float(os.getenv("EMBEDDING_TIMEOUT_SECONDS", "60.0")),
            rerank_enabled=rerank_enabled,
            rerank_provider=rerank_provider,
            rerank_base_url=rerank_base_url,
            rerank_model=rerank_model,
            rerank_api_key=rerank_api_key,
            rerank_timeout_seconds=float(os.getenv("RERANK_TIMEOUT_SECONDS", "30.0")),
            rerank_candidates=int(os.getenv("RERANK_CANDIDATES", "16")),
            default_top_k=int(os.getenv("RAG_DEFAULT_TOP_K", "5")),
            hard_max_top_k=int(os.getenv("RAG_HARD_MAX_TOP_K", "10")),
            max_snippet_chars=int(os.getenv("RAG_MAX_SNIPPET_CHARS", "500")),
            max_total_chars=int(os.getenv("RAG_MAX_TOTAL_CHARS", "3000")),
        )


class KnowledgeChunk(BaseModel):
    """知识库切分文档块（强制携带 tenant_id 与 allowed_roles 元数据用于检索期权限隔离）。"""

    doc_id: str = Field(..., min_length=1)
    chunk_id: str = Field(default="")
    tenant_id: str = Field(..., min_length=1)
    allowed_roles: list[str] = Field(
        default_factory=list,
        description="允许检索的角色列表；留空或含 '*' 表示同租户内所有角色可见",
    )
    title: str = ""
    content: str = Field(..., min_length=1)
    source: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("tenant_id", mode="before")
    @classmethod
    def _validate_tenant_id(cls, v: Any) -> str:
        cleaned = str(v or "").strip()
        if not cleaned:
            raise ValueError("KnowledgeChunk.tenant_id 不能为空，严禁写入无租户归属文档。")
        return cleaned

    @field_validator("allowed_roles", mode="before")
    @classmethod
    def _normalize_roles(cls, v: Any) -> list[str]:
        if v is None:
            return []
        items = v.split(",") if isinstance(v, str) else list(v)
        return [str(r).strip().lower() for r in items if str(r).strip()]

    def model_post_init(self, __context: Any) -> None:
        if not self.chunk_id:
            self.chunk_id = f"{self.doc_id}#0"

    def is_accessible_by(self, ctx: RuntimeContext) -> bool:
        """铁律：严格先校验 tenant_id（哪怕 admin 也禁止跨租户），再校验 allowed_roles。"""
        if self.tenant_id != ctx.tenant_id:
            return False
        return ctx.has_any_role(self.allowed_roles)


class RetrievalHit(BaseModel):
    """单条检索命中结果（含来源引用 doc_id / score / snippet）。"""

    doc_id: str
    chunk_id: str
    title: str = ""
    source: str = ""
    score: float
    snippet: str
    tenant_id: str
    allowed_roles: list[str] = Field(default_factory=list)
    bm25_rank: int | None = None
    vector_rank: int | None = None
    bm25_score: float | None = None
    vector_score: float | None = None
    fused_score: float | None = None
    rerank_score: float | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    def to_citation_dict(self) -> dict[str, Any]:
        return {
            "doc_id": self.doc_id,
            "chunk_id": self.chunk_id,
            "title": self.title,
            "source": self.source,
            "score": round(self.score, 6),
            "snippet": self.snippet,
        }


class SearchResult(BaseModel):
    """结构化知识库检索响应（含截断标识与字数统计）。"""

    query: str
    count: int
    top_k_applied: int
    reranked: bool = False
    truncated: bool = False
    total_chars: int = 0
    max_total_chars: int = 3000
    hits: list[RetrievalHit] = Field(default_factory=list)

    def to_tool_payload(self) -> dict[str, Any]:
        return {
            "ok": True,
            "query": self.query,
            "count": self.count,
            "top_k_applied": self.top_k_applied,
            "reranked": self.reranked,
            "truncated": self.truncated,
            "total_chars": self.total_chars,
            "max_total_chars": self.max_total_chars,
            "results": [h.to_citation_dict() for h in self.hits],
        }
