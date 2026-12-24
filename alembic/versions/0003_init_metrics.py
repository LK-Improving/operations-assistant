"""init operations daily and channel metrics tables

Revision ID: 0003_init_metrics
Revises: 0002_init_knowledge_base
Create Date: 2026-12-20 00:05:00
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0003_init_metrics"
down_revision: str | Sequence[str] | None = "0002_init_knowledge_base"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "ops_daily_metrics",
        sa.Column("tenant_id", sa.String(length=128), nullable=False),
        sa.Column("metric_date", sa.Date(), nullable=False),
        sa.Column("visitors", sa.Integer(), nullable=False),
        sa.Column("paying_buyers", sa.Integer(), nullable=False),
        sa.Column("paid_orders", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("gmv_amount", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column(
            "cancelled_amount",
            sa.Numeric(precision=14, scale=2),
            nullable=False,
            server_default="0.00",
        ),
        sa.Column(
            "test_order_amount",
            sa.Numeric(precision=14, scale=2),
            nullable=False,
            server_default="0.00",
        ),
        sa.Column(
            "refund_amount",
            sa.Numeric(precision=14, scale=2),
            nullable=False,
            server_default="0.00",
        ),
        sa.Column("net_gmv_amount", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("conversion_rate", sa.Numeric(precision=10, scale=6), nullable=False),
        sa.Column("data_source", sa.String(length=64), nullable=False, server_default="postgresql"),
        sa.Column("ingested_by", sa.String(length=128), nullable=False, server_default="import"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("visitors >= 0", name="ck_ops_daily_visitors_non_neg"),
        sa.CheckConstraint(
            "paying_buyers >= 0 AND paying_buyers <= visitors",
            name="ck_ops_daily_buyers_bounds",
        ),
        sa.CheckConstraint("paid_orders >= 0", name="ck_ops_daily_orders_non_neg"),
        sa.PrimaryKeyConstraint("tenant_id", "metric_date"),
    )
    op.create_index("ix_ops_daily_tenant_date", "ops_daily_metrics", ["tenant_id", "metric_date"])

    op.create_table(
        "ops_channel_daily_metrics",
        sa.Column("tenant_id", sa.String(length=128), nullable=False),
        sa.Column("metric_date", sa.Date(), nullable=False),
        sa.Column("channel", sa.String(length=64), nullable=False),
        sa.Column("visitors", sa.Integer(), nullable=False),
        sa.Column("paying_buyers", sa.Integer(), nullable=False),
        sa.Column("paid_orders", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("gmv_amount", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column(
            "cancelled_amount",
            sa.Numeric(precision=14, scale=2),
            nullable=False,
            server_default="0.00",
        ),
        sa.Column(
            "test_order_amount",
            sa.Numeric(precision=14, scale=2),
            nullable=False,
            server_default="0.00",
        ),
        sa.Column(
            "refund_amount",
            sa.Numeric(precision=14, scale=2),
            nullable=False,
            server_default="0.00",
        ),
        sa.Column("net_gmv_amount", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("visitor_share", sa.Numeric(precision=10, scale=6), nullable=False),
        sa.Column("conversion_rate", sa.Numeric(precision=10, scale=6), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("visitors >= 0", name="ck_ops_channel_visitors_non_neg"),
        sa.CheckConstraint(
            "paying_buyers >= 0 AND paying_buyers <= visitors",
            name="ck_ops_channel_buyers_bounds",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "metric_date"],
            ["ops_daily_metrics.tenant_id", "ops_daily_metrics.metric_date"],
            ondelete="CASCADE",
            name="fk_ops_channel_daily_parent",
        ),
        sa.PrimaryKeyConstraint("tenant_id", "metric_date", "channel"),
    )
    op.create_index(
        "ix_ops_channel_tenant_date",
        "ops_channel_daily_metrics",
        ["tenant_id", "metric_date"],
    )


def downgrade() -> None:
    op.drop_index("ix_ops_channel_tenant_date", table_name="ops_channel_daily_metrics")
    op.drop_table("ops_channel_daily_metrics")
    op.drop_index("ix_ops_daily_tenant_date", table_name="ops_daily_metrics")
    op.drop_table("ops_daily_metrics")
