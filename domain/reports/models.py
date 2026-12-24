from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import CheckConstraint, DateTime, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from domain.db import DomainBase


def utc_now() -> datetime:
    return datetime.now(UTC)


def new_report_id() -> str:
    return f"rpt_{uuid.uuid4().hex[:12]}"


class OpsReportStatus(StrEnum):
    PENDING_APPROVAL = "pending_approval"
    PUBLISHING = "publishing"
    PUBLISHED = "published"
    REJECTED = "rejected"
    FAILED = "failed"


class OpsReportORM(DomainBase):
    """运营复盘报告发布记录与幂等账本（跨 SQLite 与 PostgreSQL 16 兼容）。"""

    __tablename__ = "ops_reports"
    __table_args__ = (
        UniqueConstraint("tenant_id", "idempotency_key", name="uq_ops_reports_tenant_idem"),
        UniqueConstraint("tenant_id", "approval_id", name="uq_ops_reports_tenant_approval"),
        CheckConstraint(
            "status IN ('pending_approval', 'publishing', 'published', 'rejected', 'failed')",
            name="ck_ops_reports_status",
        ),
        Index("ix_ops_reports_tenant_created", "tenant_id", "created_at"),
        Index("ix_ops_reports_tenant_status", "tenant_id", "status"),
        Index("ix_ops_reports_tenant_session", "tenant_id", "session_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_report_id)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    session_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    approval_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    args_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    period_label: Mapped[str] = mapped_column(String(64), nullable=False)
    target_channel: Mapped[str] = mapped_column(String(64), nullable=False)
    content_markdown: Mapped[str] = mapped_column(Text, nullable=False)
    citations_json: Mapped[str] = mapped_column(Text, nullable=False, server_default="[]")
    metrics_snapshot_json: Mapped[str] = mapped_column(Text, nullable=False, server_default="{}")
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=OpsReportStatus.PENDING_APPROVAL.value,
        index=True,
    )
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[str] = mapped_column(String(128), nullable=False)
    approved_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    review_comment: Mapped[str | None] = mapped_column(Text, nullable=True)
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
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


def decode_json_list(raw: str | None) -> list[dict[str, Any]]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return []
    if not isinstance(parsed, list):
        return []
    return [item for item in parsed if isinstance(item, dict)]


def decode_json_dict(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


class OpsReportDTO(BaseModel):
    id: str
    tenant_id: str
    session_id: str
    approval_id: str | None = None
    idempotency_key: str
    title: str
    period_label: str
    target_channel: str
    content_markdown: str
    citations: list[dict[str, Any]] = Field(default_factory=list)
    metrics_snapshot: dict[str, Any] = Field(default_factory=dict)
    status: str
    error_code: str | None = None
    error_message: str | None = None
    created_by: str
    approved_by: str | None = None
    review_comment: str | None = None
    created_at: datetime
    updated_at: datetime
    published_at: datetime | None = None


class OpsReportListDTO(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[OpsReportDTO] = Field(default_factory=list)


def orm_to_dto(row: OpsReportORM) -> OpsReportDTO:
    return OpsReportDTO(
        id=row.id,
        tenant_id=row.tenant_id,
        session_id=row.session_id,
        approval_id=row.approval_id,
        idempotency_key=row.idempotency_key,
        title=row.title,
        period_label=row.period_label,
        target_channel=row.target_channel,
        content_markdown=row.content_markdown,
        citations=decode_json_list(row.citations_json),
        metrics_snapshot=decode_json_dict(row.metrics_snapshot_json),
        status=row.status,
        error_code=row.error_code,
        error_message=row.error_message,
        created_by=row.created_by,
        approved_by=row.approved_by,
        review_comment=row.review_comment,
        created_at=row.created_at,
        updated_at=row.updated_at,
        published_at=row.published_at,
    )
