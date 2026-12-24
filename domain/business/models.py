from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import Date, DateTime, Index, Integer, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from domain.db import DomainBase


def utc_now() -> datetime:
    return datetime.now(UTC)


class BizUserORM(DomainBase):
    """业务用户档案表（联合主键以 tenant_id 打头，严格多租户隔离）。"""

    __tablename__ = "biz_users"
    __table_args__ = (
        Index("ix_biz_users_tenant_name", "tenant_id", "username"),
        Index("ix_biz_users_tenant_level", "tenant_id", "member_level"),
        Index("ix_biz_users_tenant_region", "tenant_id", "region"),
        Index("ix_biz_users_tenant_signup", "tenant_id", "signup_date"),
    )

    tenant_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    username: Mapped[str] = mapped_column(String(128), nullable=False)
    city: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    region: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    member_level: Mapped[str] = mapped_column(String(32), nullable=False, default="普通")
    signup_date: Mapped[date] = mapped_column(Date, nullable=False)
    acquisition_channel: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
    )


class BizProductORM(DomainBase):
    """业务商品 SKU 目录表（联合主键以 tenant_id 打头，严格多租户隔离）。"""

    __tablename__ = "biz_products"
    __table_args__ = (
        Index("ix_biz_products_tenant_cat", "tenant_id", "category", "brand"),
        Index("ix_biz_products_tenant_status", "tenant_id", "status"),
    )

    tenant_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    sku_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    product_name: Mapped[str] = mapped_column(String(255), nullable=False)
    category: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    sub_category: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    brand: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    list_price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    unit_cost: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
    )


class BizOrderORM(DomainBase):
    """业务订单主表（联合主键以 tenant_id 打头，严格多租户隔离）。"""

    __tablename__ = "biz_orders"
    __table_args__ = (
        Index("ix_biz_orders_tenant_user", "tenant_id", "user_id"),
        Index("ix_biz_orders_tenant_date", "tenant_id", "order_date"),
        Index("ix_biz_orders_tenant_status", "tenant_id", "order_status"),
        Index("ix_biz_orders_tenant_channel", "tenant_id", "channel"),
    )

    tenant_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    order_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    order_date: Mapped[date] = mapped_column(Date, nullable=False)
    order_status: Mapped[str] = mapped_column(String(32), nullable=False, default="paid")
    channel: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    payment_method: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    shipping_city: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    paid_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
    )


class BizOrderItemORM(DomainBase):
    """业务订单商品明细表（联合主键以 tenant_id 打头，严格多租户隔离）。"""

    __tablename__ = "biz_order_items"
    __table_args__ = (
        Index("ix_biz_items_tenant_order", "tenant_id", "order_id"),
        Index("ix_biz_items_tenant_sku", "tenant_id", "sku_id"),
    )

    tenant_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    item_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    order_id: Mapped[str] = mapped_column(String(64), nullable=False)
    sku_id: Mapped[str] = mapped_column(String(64), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    discount_amount: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False, default=Decimal("0.00")
    )
    line_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
    )


class BizRefundORM(DomainBase):
    """业务售后退款单表（联合主键以 tenant_id 打头，严格多租户隔离）。"""

    __tablename__ = "biz_refunds"
    __table_args__ = (
        Index("ix_biz_refunds_tenant_order", "tenant_id", "order_id"),
        Index("ix_biz_refunds_tenant_status", "tenant_id", "refund_status"),
        Index("ix_biz_refunds_tenant_date", "tenant_id", "refund_date"),
    )

    tenant_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    refund_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    order_id: Mapped[str] = mapped_column(String(64), nullable=False)
    refund_date: Mapped[date] = mapped_column(Date, nullable=False)
    refund_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    refund_reason: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    refund_status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
    )
