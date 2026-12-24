"""init ecommerce business relational tables (users, products, orders, order_items, refunds)

Revision ID: 0005_init_ecommerce_business
Revises: 0004_init_ops_reports
Create Date: 2026-12-24 10:45:00
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0005_init_ecommerce_business"
down_revision: str | Sequence[str] | None = "0004_init_ops_reports"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "biz_users",
        sa.Column("tenant_id", sa.String(length=128), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("username", sa.String(length=128), nullable=False),
        sa.Column("city", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("region", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("member_level", sa.String(length=32), nullable=False, server_default="普通"),
        sa.Column("signup_date", sa.Date(), nullable=False),
        sa.Column("acquisition_channel", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", "user_id"),
    )
    op.create_index("ix_biz_users_tenant_name", "biz_users", ["tenant_id", "username"])
    op.create_index("ix_biz_users_tenant_level", "biz_users", ["tenant_id", "member_level"])
    op.create_index("ix_biz_users_tenant_region", "biz_users", ["tenant_id", "region"])
    op.create_index("ix_biz_users_tenant_signup", "biz_users", ["tenant_id", "signup_date"])

    op.create_table(
        "biz_products",
        sa.Column("tenant_id", sa.String(length=128), nullable=False),
        sa.Column("sku_id", sa.String(length=64), nullable=False),
        sa.Column("product_name", sa.String(length=255), nullable=False),
        sa.Column("category", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("sub_category", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("brand", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("list_price", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("unit_cost", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", "sku_id"),
    )
    op.create_index("ix_biz_products_tenant_cat", "biz_products", ["tenant_id", "category", "brand"])
    op.create_index("ix_biz_products_tenant_status", "biz_products", ["tenant_id", "status"])

    op.create_table(
        "biz_orders",
        sa.Column("tenant_id", sa.String(length=128), nullable=False),
        sa.Column("order_id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("order_date", sa.Date(), nullable=False),
        sa.Column("order_status", sa.String(length=32), nullable=False, server_default="paid"),
        sa.Column("channel", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("payment_method", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("shipping_city", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("paid_amount", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", "order_id"),
    )
    op.create_index("ix_biz_orders_tenant_user", "biz_orders", ["tenant_id", "user_id"])
    op.create_index("ix_biz_orders_tenant_date", "biz_orders", ["tenant_id", "order_date"])
    op.create_index("ix_biz_orders_tenant_status", "biz_orders", ["tenant_id", "order_status"])
    op.create_index("ix_biz_orders_tenant_channel", "biz_orders", ["tenant_id", "channel"])

    op.create_table(
        "biz_order_items",
        sa.Column("tenant_id", sa.String(length=128), nullable=False),
        sa.Column("item_id", sa.String(length=64), nullable=False),
        sa.Column("order_id", sa.String(length=64), nullable=False),
        sa.Column("sku_id", sa.String(length=64), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("unit_price", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column(
            "discount_amount",
            sa.Numeric(precision=12, scale=2),
            nullable=False,
            server_default="0.00",
        ),
        sa.Column("line_amount", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", "item_id"),
    )
    op.create_index("ix_biz_items_tenant_order", "biz_order_items", ["tenant_id", "order_id"])
    op.create_index("ix_biz_items_tenant_sku", "biz_order_items", ["tenant_id", "sku_id"])

    op.create_table(
        "biz_refunds",
        sa.Column("tenant_id", sa.String(length=128), nullable=False),
        sa.Column("refund_id", sa.String(length=64), nullable=False),
        sa.Column("order_id", sa.String(length=64), nullable=False),
        sa.Column("refund_date", sa.Date(), nullable=False),
        sa.Column("refund_amount", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("refund_reason", sa.String(length=128), nullable=False, server_default=""),
        sa.Column("refund_status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", "refund_id"),
    )
    op.create_index("ix_biz_refunds_tenant_order", "biz_refunds", ["tenant_id", "order_id"])
    op.create_index("ix_biz_refunds_tenant_status", "biz_refunds", ["tenant_id", "refund_status"])
    op.create_index("ix_biz_refunds_tenant_date", "biz_refunds", ["tenant_id", "refund_date"])


def downgrade() -> None:
    op.drop_index("ix_biz_refunds_tenant_date", table_name="biz_refunds")
    op.drop_index("ix_biz_refunds_tenant_status", table_name="biz_refunds")
    op.drop_index("ix_biz_refunds_tenant_order", table_name="biz_refunds")
    op.drop_table("biz_refunds")

    op.drop_index("ix_biz_items_tenant_sku", table_name="biz_order_items")
    op.drop_index("ix_biz_items_tenant_order", table_name="biz_order_items")
    op.drop_table("biz_order_items")

    op.drop_index("ix_biz_orders_tenant_channel", table_name="biz_orders")
    op.drop_index("ix_biz_orders_tenant_status", table_name="biz_orders")
    op.drop_index("ix_biz_orders_tenant_date", table_name="biz_orders")
    op.drop_index("ix_biz_orders_tenant_user", table_name="biz_orders")
    op.drop_table("biz_orders")

    op.drop_index("ix_biz_products_tenant_status", table_name="biz_products")
    op.drop_index("ix_biz_products_tenant_cat", table_name="biz_products")
    op.drop_table("biz_products")

    op.drop_index("ix_biz_users_tenant_signup", table_name="biz_users")
    op.drop_index("ix_biz_users_tenant_region", table_name="biz_users")
    op.drop_index("ix_biz_users_tenant_level", table_name="biz_users")
    op.drop_index("ix_biz_users_tenant_name", table_name="biz_users")
    op.drop_table("biz_users")
