from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from domain.db import DomainBase


def utc_now() -> datetime:
    return datetime.now(UTC)


def new_kb_id() -> str:
    return f"kb_{uuid.uuid4().hex[:12]}"


def new_doc_id() -> str:
    return f"doc_{uuid.uuid4().hex[:12]}"


def new_chunk_id(doc_id: str, chunk_index: int) -> str:
    short = doc_id.removeprefix("doc_")[:12]
    return f"chk_{short}_{chunk_index:04d}"


def encode_roles(roles: list[str] | tuple[str, ...] | None) -> str:
    if not roles:
        return "[]"
    cleaned: list[str] = []
    for role in roles:
        normalized = str(role).strip().lower()
        if normalized and normalized not in cleaned:
            cleaned.append(normalized)
    return json.dumps(cleaned, ensure_ascii=False)


def decode_roles(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return []
    if not isinstance(parsed, list):
        return []
    return [str(r).strip().lower() for r in parsed if str(r).strip()]


def decode_json_dict(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


class DocumentStatus(StrEnum):
    """知识库文档生命周期状态机。"""

    UPLOADED = "uploaded"
    PARSING = "parsing"
    INDEXED = "indexed"
    PUBLISHED = "published"
    DISABLED = "disabled"
    FAILED = "failed"


class KnowledgeBaseORM(DomainBase):
    __tablename__ = "kb_knowledge_bases"
    __table_args__ = (
        UniqueConstraint("tenant_id", "name", name="uq_kb_tenant_name"),
        Index("ix_kb_bases_tenant_created", "tenant_id", "created_at"),
    )

    kb_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    allowed_roles_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    embedding_model: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    embedding_dims: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_by: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        index=True,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
    )


class KnowledgeDocumentORM(DomainBase):
    __tablename__ = "kb_documents"
    __table_args__ = (
        Index("ix_kb_docs_tenant_kb_status", "tenant_id", "kb_id", "status"),
        Index("ix_kb_docs_tenant_kb_sha", "tenant_id", "kb_id", "sha256"),
    )

    doc_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    kb_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("kb_knowledge_bases.kb_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    file_ext: Mapped[str] = mapped_column(String(16), nullable=False)
    content_type: Mapped[str] = mapped_column(String(128), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    storage_rel_path: Mapped[str] = mapped_column(String(255), nullable=False)
    allowed_roles_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=DocumentStatus.UPLOADED.value,
        index=True,
    )
    chunk_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    embedding_model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    embedding_dims: Mapped[int | None] = mapped_column(Integer, nullable=True)
    index_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    uploaded_by: Mapped[str] = mapped_column(String(128), nullable=False)
    published_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        index=True,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
    )


class KnowledgeChunkORM(DomainBase):
    __tablename__ = "kb_chunks"
    __table_args__ = (
        UniqueConstraint("doc_id", "chunk_index", name="uq_kb_chunk_doc_idx"),
        Index("ix_kb_chunks_tenant_kb_status", "tenant_id", "kb_id", "status"),
    )

    chunk_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    doc_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("kb_documents.doc_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    kb_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("kb_knowledge_bases.kb_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    source: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    content: Mapped[str] = mapped_column(Text, nullable=False)
    char_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    allowed_roles_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    qdrant_point_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    metadata_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
    )


# ============================================================================
# 对外契约 DTO
# ============================================================================
class KnowledgeBaseDTO(BaseModel):
    kb_id: str
    tenant_id: str
    name: str
    description: str = ""
    allowed_roles: list[str] = Field(default_factory=list)
    embedding_model: str = ""
    embedding_dims: int | None = None
    doc_count: int = 0
    published_doc_count: int = 0
    chunk_count: int = 0
    created_by: str
    created_at: str
    updated_at: str


class KnowledgeDocumentDTO(BaseModel):
    doc_id: str
    kb_id: str
    tenant_id: str
    title: str
    filename: str
    file_ext: str
    content_type: str
    size_bytes: int
    sha256: str
    allowed_roles: list[str] = Field(default_factory=list)
    status: str
    chunk_count: int = 0
    embedding_model: str | None = None
    embedding_dims: int | None = None
    index_version: int = 0
    error_code: str | None = None
    error_message: str | None = None
    uploaded_by: str
    published_by: str | None = None
    published_at: str | None = None
    disabled_at: str | None = None
    created_at: str
    updated_at: str


class KnowledgeChunkDTO(BaseModel):
    chunk_id: str
    doc_id: str
    kb_id: str
    chunk_index: int
    title: str = ""
    source: str = ""
    content: str
    char_count: int
    status: str
    allowed_roles: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str


class KnowledgeSearchHitDTO(BaseModel):
    citation_id: str
    doc_id: str
    kb_id: str
    kb_name: str = ""
    chunk_id: str
    chunk_index: int = 0
    doc_title: str = ""
    doc_status: str = "published"
    source: str = ""
    vector_score: float | None = None
    bm25_score: float | None = None
    fused_score: float
    rerank_score: float | None = None
    vector_rank: int | None = None
    bm25_rank: int | None = None
    content: str
    metadata: dict[str, Any] = Field(default_factory=dict)


class KnowledgeSearchResponseDTO(BaseModel):
    query: str
    kb_id: str | None = None
    include_indexed: bool = False
    embedding_model: str = ""
    embedding_dims: int = 0
    reranker_model: str = ""
    backend: str = ""
    top_k_applied: int = 5
    bm25_candidates: int = 0
    vector_candidates: int = 0
    elapsed_ms: float = 0.0
    hits: list[KnowledgeSearchHitDTO] = Field(default_factory=list)


class KnowledgeStatsDTO(BaseModel):
    """知识库状态统计（按 tenant_id 强制隔离；非 admin 仅返回 published 计数）。"""

    scope: str = "published_only"
    kb_count: int = 0
    total: int = 0
    published: int = 0
    indexed: int = 0
    uploading_or_parsing: int = 0
    disabled: int = 0
    failed: int = 0
    by_status: dict[str, int] = Field(default_factory=dict)


class KnowledgeEvalCaseInputDTO(BaseModel):
    """单条检索评测用例（至少提供一项期望命中判定条件）。"""

    query: str = Field(..., min_length=1, max_length=1000)
    expected_doc_id: str | None = Field(default=None, max_length=64)
    expected_doc_title: str | None = Field(default=None, max_length=255)
    expected_chunk_id: str | None = Field(default=None, max_length=64)
    expected_keywords: list[str] = Field(default_factory=list, max_length=10)


class KnowledgeEvalModeSummaryDTO(BaseModel):
    """单一检索模式（混合 / 纯向量 / 纯 BM25）的聚合指标。"""

    mode: str
    label: str
    hit_rate_at_k: float = 0.0
    mrr_at_k: float = 0.0
    hit_count: int = 0
    total_cases: int = 0


class KnowledgeEvalCaseResultDTO(BaseModel):
    """单条评测用例的真实命中排名与倒数排名明细。"""

    query: str
    expected_summary: str
    hit: bool = False
    first_hit_rank: int | None = None
    reciprocal_rank: float = 0.0
    vector_rank: int | None = None
    bm25_rank: int | None = None
    matched_chunk_id: str | None = None
    matched_doc_title: str | None = None
    top_hit_title: str | None = None
    top_hit_chunk_id: str | None = None
    top_hit_snippet: str = ""
    elapsed_ms: float = 0.0


class KnowledgeEvalResponseDTO(BaseModel):
    """批量检索评测聚合响应（含 Hit@K、MRR@K、三路模式对比及逐题明细）。"""

    kb_id: str | None = None
    top_k: int = 5
    include_indexed: bool = False
    use_rerank: bool = False
    embedding_model: str = ""
    embedding_dims: int = 0
    reranker_model: str = ""
    backend: str = ""
    total_cases: int = 0
    hit_count: int = 0
    hit_rate_at_k: float = 0.0
    mrr_at_k: float = 0.0
    avg_latency_ms: float = 0.0
    elapsed_ms: float = 0.0
    mode_comparison: list[KnowledgeEvalModeSummaryDTO] = Field(default_factory=list)
    cases: list[KnowledgeEvalCaseResultDTO] = Field(default_factory=list)


class KnowledgeEvalPresetResponseDTO(BaseModel):
    """基于当前可见已发布知识库自动生成的推荐评测集。"""

    kb_id: str | None = None
    available_doc_titles: list[str] = Field(default_factory=list)
    cases: list[KnowledgeEvalCaseInputDTO] = Field(default_factory=list)
