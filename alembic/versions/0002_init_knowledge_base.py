"""init knowledge base, documents and chunks tables

Revision ID: 0002_init_knowledge_base
Revises: 0001_init_checkpoints
Create Date: 2026-12-19 23:35:00
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0002_init_knowledge_base"
down_revision: str | Sequence[str] | None = "0001_init_checkpoints"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "kb_knowledge_bases",
        sa.Column("kb_id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=128), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("allowed_roles_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("embedding_model", sa.String(length=128), nullable=False, server_default=""),
        sa.Column("embedding_dims", sa.Integer(), nullable=True),
        sa.Column("created_by", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("kb_id"),
        sa.UniqueConstraint("tenant_id", "name", name="uq_kb_tenant_name"),
    )
    op.create_index("ix_kb_knowledge_bases_tenant_id", "kb_knowledge_bases", ["tenant_id"])
    op.create_index("ix_kb_knowledge_bases_created_at", "kb_knowledge_bases", ["created_at"])
    op.create_index(
        "ix_kb_bases_tenant_created",
        "kb_knowledge_bases",
        ["tenant_id", "created_at"],
    )

    op.create_table(
        "kb_documents",
        sa.Column("doc_id", sa.String(length=64), nullable=False),
        sa.Column("kb_id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=128), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("file_ext", sa.String(length=16), nullable=False),
        sa.Column("content_type", sa.String(length=128), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("storage_rel_path", sa.String(length=255), nullable=False),
        sa.Column("allowed_roles_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="uploaded"),
        sa.Column("chunk_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("embedding_model", sa.String(length=128), nullable=True),
        sa.Column("embedding_dims", sa.Integer(), nullable=True),
        sa.Column("index_version", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("uploaded_by", sa.String(length=128), nullable=False),
        sa.Column("published_by", sa.String(length=128), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("disabled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["kb_id"],
            ["kb_knowledge_bases.kb_id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("doc_id"),
    )
    op.create_index("ix_kb_documents_kb_id", "kb_documents", ["kb_id"])
    op.create_index("ix_kb_documents_tenant_id", "kb_documents", ["tenant_id"])
    op.create_index("ix_kb_documents_sha256", "kb_documents", ["sha256"])
    op.create_index("ix_kb_documents_status", "kb_documents", ["status"])
    op.create_index("ix_kb_documents_created_at", "kb_documents", ["created_at"])
    op.create_index(
        "ix_kb_docs_tenant_kb_status",
        "kb_documents",
        ["tenant_id", "kb_id", "status"],
    )
    op.create_index(
        "ix_kb_docs_tenant_kb_sha",
        "kb_documents",
        ["tenant_id", "kb_id", "sha256"],
    )

    op.create_table(
        "kb_chunks",
        sa.Column("chunk_id", sa.String(length=64), nullable=False),
        sa.Column("doc_id", sa.String(length=64), nullable=False),
        sa.Column("kb_id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=128), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("source", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("char_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("allowed_roles_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("qdrant_point_id", sa.String(length=64), nullable=True),
        sa.Column("metadata_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["doc_id"],
            ["kb_documents.doc_id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["kb_id"],
            ["kb_knowledge_bases.kb_id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("chunk_id"),
        sa.UniqueConstraint("doc_id", "chunk_index", name="uq_kb_chunk_doc_idx"),
    )
    op.create_index("ix_kb_chunks_doc_id", "kb_chunks", ["doc_id"])
    op.create_index("ix_kb_chunks_kb_id", "kb_chunks", ["kb_id"])
    op.create_index("ix_kb_chunks_tenant_id", "kb_chunks", ["tenant_id"])
    op.create_index("ix_kb_chunks_status", "kb_chunks", ["status"])
    op.create_index(
        "ix_kb_chunks_tenant_kb_status",
        "kb_chunks",
        ["tenant_id", "kb_id", "status"],
    )


def downgrade() -> None:
    op.drop_index("ix_kb_chunks_tenant_kb_status", table_name="kb_chunks")
    op.drop_index("ix_kb_chunks_status", table_name="kb_chunks")
    op.drop_index("ix_kb_chunks_tenant_id", table_name="kb_chunks")
    op.drop_index("ix_kb_chunks_kb_id", table_name="kb_chunks")
    op.drop_index("ix_kb_chunks_doc_id", table_name="kb_chunks")
    op.drop_table("kb_chunks")

    op.drop_index("ix_kb_docs_tenant_kb_sha", table_name="kb_documents")
    op.drop_index("ix_kb_docs_tenant_kb_status", table_name="kb_documents")
    op.drop_index("ix_kb_documents_created_at", table_name="kb_documents")
    op.drop_index("ix_kb_documents_status", table_name="kb_documents")
    op.drop_index("ix_kb_documents_sha256", table_name="kb_documents")
    op.drop_index("ix_kb_documents_tenant_id", table_name="kb_documents")
    op.drop_index("ix_kb_documents_kb_id", table_name="kb_documents")
    op.drop_table("kb_documents")

    op.drop_index("ix_kb_bases_tenant_created", table_name="kb_knowledge_bases")
    op.drop_index("ix_kb_knowledge_bases_created_at", table_name="kb_knowledge_bases")
    op.drop_index("ix_kb_knowledge_bases_tenant_id", table_name="kb_knowledge_bases")
    op.drop_table("kb_knowledge_bases")
