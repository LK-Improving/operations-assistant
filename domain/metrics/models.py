from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
)
from sqlalchemy.orm import Mapped, mapped_column

from domain.db import DomainBase


def utc_now() -> datetime:
    return datetime.now(UTC)


class DailyMetricORM(DomainBase):
    """日维度整体运营指标表（联合主键以 tenant_id 打头，严格租户隔离）。

    口径约定（与 M2 规则文档一致）：
    - `visitors`：自然日全站独立访客数（UV）。
    - `paying_buyers`：已剔除取消单与刷单测试单后的有效去重支付买家数。
    - `net_gmv_amount` = `gmv_amount - cancelled_amount - test_order_amount - refund_amount`。
    """

    __tablename__ = "ops_daily_metrics"
    __table_args__ = (
        CheckConstraint("visitors >= 0", name="ck_ops_daily_visitors_non_neg"),
        CheckConstraint(
            "paying_buyers >= 0 AND paying_buyers <= visitors",
            name="ck_ops_daily_buyers_bounds",
        ),
        CheckConstraint("paid_orders >= 0", name="ck_ops_daily_orders_non_neg"),
        Index("ix_ops_daily_tenant_date", "tenant_id", "metric_date"),
    )

    tenant_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    metric_date: Mapped[date] = mapped_column(Date, primary_key=True)
    visitors: Mapped[int] = mapped_column(Integer, nullable=False)
    paying_buyers: Mapped[int] = mapped_column(Integer, nullable=False)
    paid_orders: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    gmv_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    cancelled_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0.00")
    )
    test_order_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0.00")
    )
    refund_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0.00")
    )
    net_gmv_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    conversion_rate: Mapped[Decimal] = mapped_column(Numeric(10, 6), nullable=False)
    data_source: Mapped[str] = mapped_column(String(64), nullable=False, default="postgresql")
    ingested_by: Mapped[str] = mapped_column(String(128), nullable=False, default="import")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
    )


class ChannelDailyMetricORM(DomainBase):
    """日维度分渠道明细表（联合主键以 tenant_id 打头，按互斥归因无跨渠道去重构建）。"""

    __tablename__ = "ops_channel_daily_metrics"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "metric_date"],
            ["ops_daily_metrics.tenant_id", "ops_daily_metrics.metric_date"],
            ondelete="CASCADE",
            name="fk_ops_channel_daily_parent",
        ),
        CheckConstraint("visitors >= 0", name="ck_ops_channel_visitors_non_neg"),
        CheckConstraint(
            "paying_buyers >= 0 AND paying_buyers <= visitors",
            name="ck_ops_channel_buyers_bounds",
        ),
        Index("ix_ops_channel_tenant_date", "tenant_id", "metric_date"),
    )

    tenant_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    metric_date: Mapped[date] = mapped_column(Date, primary_key=True)
    channel: Mapped[str] = mapped_column(String(64), primary_key=True)
    visitors: Mapped[int] = mapped_column(Integer, nullable=False)
    paying_buyers: Mapped[int] = mapped_column(Integer, nullable=False)
    paid_orders: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    gmv_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    cancelled_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0.00")
    )
    test_order_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0.00")
    )
    refund_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0.00")
    )
    net_gmv_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    visitor_share: Mapped[Decimal] = mapped_column(Numeric(10, 6), nullable=False)
    conversion_rate: Mapped[Decimal] = mapped_column(Numeric(10, 6), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
    )


# ============================================================================
# 对外契约 DTO
# ============================================================================
class DataSourceStatusDTO(BaseModel):
    """脱敏数据源状态（严禁包含 DSN、主机、账号或密钥）。"""

    dialect: str
    connected: bool
    label: str
    latest_metric_date: str | None = None
    total_days: int = 0
    app_env: str = "prod"
    llm_mock_mode: bool = False
    rag_enabled: bool = False
    embedding_model: str | None = None
    embedding_dims: int | None = None


class MetricsOverviewDTO(BaseModel):
    found: bool
    source: str
    day: str
    metric_date: str | None = None
    previous_date: str | None = None
    visitors: int | None = None
    paying_buyers: int | None = None
    paid_orders: int | None = None
    gmv_yuan: float | None = None
    cancelled_yuan: float | None = None
    test_order_yuan: float | None = None
    refund_yuan: float | None = None
    net_gmv_yuan: float | None = None
    conversion_pct: float | None = None
    visitors_change_pct: float | None = None
    buyers_change_pct: float | None = None
    gmv_change_pct: float | None = None
    net_gmv_change_pct: float | None = None
    conversion_change_pp: float | None = None
    yoy_gmv_change_pct: float | None = None
    yoy_net_gmv_change_pct: float | None = None
    message: str = ""


class MetricsTrendPointDTO(BaseModel):
    metric_date: str
    visitors: int
    paying_buyers: int
    paid_orders: int
    gmv_yuan: float
    cancelled_yuan: float
    test_order_yuan: float
    refund_yuan: float
    net_gmv_yuan: float
    conversion_pct: float


class MetricsTrendSummaryDTO(BaseModel):
    total_visitors: int = 0
    total_paying_buyers: int = 0
    total_paid_orders: int = 0
    total_gmv_yuan: float = 0.0
    total_refund_yuan: float = 0.0
    total_net_gmv_yuan: float = 0.0
    weighted_conversion_pct: float | None = None
    prev_period_net_gmv_change_pct: float | None = None
    prev_period_conversion_change_pp: float | None = None


class MetricsTrendDTO(BaseModel):
    source: str
    range_start: str
    range_end: str
    days: int
    points: list[MetricsTrendPointDTO] = Field(default_factory=list)
    summary: MetricsTrendSummaryDTO = Field(default_factory=MetricsTrendSummaryDTO)


class ChannelMetricRowDTO(BaseModel):
    channel: str
    visitors: int
    paying_buyers: int
    paid_orders: int
    gmv_yuan: float
    cancelled_yuan: float
    test_order_yuan: float
    refund_yuan: float
    net_gmv_yuan: float
    visitor_share_pct: float
    conversion_pct: float


class ChannelBreakdownDTO(BaseModel):
    found: bool
    source: str
    day: str
    metric_date: str | None = None
    compare_date: str | None = None
    attribution_note: str = "互斥归因（无跨渠道去重，渠道合计与整体严格一致）"
    visitors: int | None = None
    paying_buyers: int | None = None
    gmv_yuan: float | None = None
    net_gmv_yuan: float | None = None
    channels: list[ChannelMetricRowDTO] = Field(default_factory=list)
    conversion_analysis: dict[str, Any] | None = None
    message: str = ""


class MetricsImportResultDTO(BaseModel):
    imported_days: int
    imported_channel_rows: int
    range_start: str | None = None
    range_end: str | None = None
    source: str
    tenant_id: str
