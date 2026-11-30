"""Initial SimDeliver warehouse schema (4 tables + PostgreSQL JSONB GIN indexes).

Revision ID: 20261130_0001
Revises:
Create Date: 2026-11-30 18:17:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20261130_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"
    json_type = postgresql.JSONB(astext_type=sa.Text()) if is_pg else sa.JSON()

    op.create_table(
        "assets",
        sa.Column("asset_id", sa.String(length=128), primary_key=True),
        sa.Column("name", sa.String(length=256), nullable=False),
        sa.Column("category", sa.String(length=64), nullable=False),
        sa.Column("tags", json_type, nullable=False),
        sa.Column("is_articulated", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("latest_published_version", sa.String(length=32), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_assets_category", "assets", ["category"])
    op.create_index("ix_assets_is_articulated", "assets", ["is_articulated"])
    if is_pg:
        op.create_index("ix_assets_tags_gin", "assets", ["tags"], postgresql_using="gin")

    op.create_table(
        "asset_versions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("asset_id", sa.String(length=128), sa.ForeignKey("assets.asset_id", ondelete="CASCADE"), nullable=False),
        sa.Column("semver", sa.String(length=32), nullable=False),
        sa.Column("parent_semver", sa.String(length=32), nullable=True),
        sa.Column("lifecycle_status", sa.String(length=32), nullable=False),
        sa.Column("source_sha256", sa.String(length=64), nullable=False),
        sa.Column("config_hash", sa.String(length=64), nullable=False),
        sa.Column("qa_grade", sa.String(length=16), nullable=False),
        sa.Column("qa_score", sa.Float(), nullable=False),
        sa.Column("manifest_json", json_type, nullable=False),
        sa.Column("quality_report_json", json_type, nullable=False),
        sa.Column("changelog_md", sa.Text(), nullable=False),
        sa.Column("snapshot_uri", sa.String(length=512), nullable=False),
        sa.Column("ingested_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("asset_id", "semver", name="uq_asset_versions_asset_semver"),
    )
    op.create_index("ix_asset_versions_asset_id", "asset_versions", ["asset_id"])
    op.create_index("ix_asset_versions_lifecycle_status", "asset_versions", ["lifecycle_status"])
    op.create_index("ix_asset_versions_qa_grade", "asset_versions", ["qa_grade"])
    if is_pg:
        op.create_index("ix_asset_versions_manifest_gin", "asset_versions", ["manifest_json"], postgresql_using="gin")
        op.create_index("ix_asset_versions_qr_gin", "asset_versions", ["quality_report_json"], postgresql_using="gin")

    op.create_table(
        "samples_catalog",
        sa.Column("sample_id", sa.String(length=128), primary_key=True),
        sa.Column(
            "asset_version_id",
            sa.Uuid(),
            sa.ForeignKey("asset_versions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("sample_type", sa.String(length=32), nullable=False),
        sa.Column("client_profile", sa.String(length=64), nullable=False),
        sa.Column("target_faces", sa.Integer(), nullable=False),
        sa.Column("archive_uri", sa.String(length=512), nullable=False),
        sa.Column("archive_sha256", sa.String(length=64), nullable=False),
        sa.Column("delivery_readme_uri", sa.String(length=512), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_samples_catalog_asset_version_id", "samples_catalog", ["asset_version_id"])
    op.create_index("ix_samples_catalog_sample_type", "samples_catalog", ["sample_type"])
    op.create_index("ix_samples_catalog_client_profile", "samples_catalog", ["client_profile"])

    op.create_table(
        "delivery_records",
        sa.Column("delivery_id", sa.String(length=128), primary_key=True),
        sa.Column(
            "sample_id",
            sa.String(length=128),
            sa.ForeignKey("samples_catalog.sample_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("client_name", sa.String(length=256), nullable=False),
        sa.Column("purpose", sa.String(length=128), nullable=False),
        sa.Column("doc_gate_verified", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("notes", sa.Text(), nullable=False),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_delivery_records_sample_id", "delivery_records", ["sample_id"])
    op.create_index("ix_delivery_records_client_name", "delivery_records", ["client_name"])


def downgrade() -> None:
    op.drop_table("delivery_records")
    op.drop_table("samples_catalog")
    op.drop_table("asset_versions")
    op.drop_table("assets")
