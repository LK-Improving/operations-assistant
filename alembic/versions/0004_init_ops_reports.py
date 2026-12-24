"""init ops reports table for HITL publication ledger

Revision ID: 0004_init_ops_reports
Revises: 0003_init_metrics
Create Date: 2026-12-20 01:35:00
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0004_init_ops_reports"
down_revision: str | Sequence[str] | None = "0003_init_metrics"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "ops_reports",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=128), nullable=False),
        sa.Column("session_id", sa.String(length=128), nullable=False),
        sa.Column("approval_id", sa.String(length=64), nullable=True),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("args_hash", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("period_label", sa.String(length=64), nullable=False),
        sa.Column("target_channel", sa.String(length=64), nullable=False),
        sa.Column("content_markdown", sa.Text(), nullable=False),
        sa.Column("citations_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("metrics_snapshot_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_by", sa.String(length=128), nullable=False),
        sa.Column("approved_by", sa.String(length=128), nullable=True),
        sa.Column("review_comment", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending_approval', 'publishing', 'published', 'rejected', 'failed')",
            name="ck_ops_reports_status",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "approval_id", name="uq_ops_reports_tenant_approval"),
        sa.UniqueConstraint("tenant_id", "idempotency_key", name="uq_ops_reports_tenant_idem"),
    )
    op.create_index("ix_ops_reports_tenant_id", "ops_reports", ["tenant_id"])
    op.create_index("ix_ops_reports_session_id", "ops_reports", ["session_id"])
    op.create_index("ix_ops_reports_status", "ops_reports", ["status"])
    op.create_index("ix_ops_reports_created_at", "ops_reports", ["created_at"])
    op.create_index("ix_ops_reports_tenant_created", "ops_reports", ["tenant_id", "created_at"])
    op.create_index("ix_ops_reports_tenant_status", "ops_reports", ["tenant_id", "status"])
    op.create_index("ix_ops_reports_tenant_session", "ops_reports", ["tenant_id", "session_id"])


def downgrade() -> None:
    op.drop_index("ix_ops_reports_tenant_session", table_name="ops_reports")
    op.drop_index("ix_ops_reports_tenant_status", table_name="ops_reports")
    op.drop_index("ix_ops_reports_tenant_created", table_name="ops_reports")
    op.drop_index("ix_ops_reports_created_at", table_name="ops_reports")
    op.drop_index("ix_ops_reports_status", table_name="ops_reports")
    op.drop_index("ix_ops_reports_session_id", table_name="ops_reports")
    op.drop_index("ix_ops_reports_tenant_id", table_name="ops_reports")
    op.drop_table("ops_reports")
