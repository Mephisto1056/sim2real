"""
模块名称：migrations/versions/20261203_0002_harbor_integration.py

功能概述：
    - Alembic 数据库版本迁移（Revision `20261203_0002`，继承自 `20261130_0001`）
    - 新增 Harbor 集成三张核心表（`harbor_tasks`、`harbor_task_assets`、`harbor_rollout_runs`）
    - 扩展 `asset_versions.raw_source_sha256`、`samples_catalog.harbor_task_id`（并支持可空 `asset_version_id`）
      以及 `delivery_records` 防撞题独占锁字段（兼容 PostgreSQL 16 与 SQLite Batch 模式）

对外接口清单 (Public Interfaces)：
    - Func `upgrade() -> None`: 执行正向 DDL 演进
    - Func `downgrade() -> None`: 回滚 Harbor 增量表与字段

独立运行方式 (Standalone Execution)：
    alembic upgrade head
"""

from __future__ import annotations

import logging

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

__all__ = [
    "revision",
    "down_revision",
    "upgrade",
    "downgrade",
]

logger = logging.getLogger(__name__)

revision = "20261203_0002"
down_revision = "20261130_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """升级数据库至 7 表 Harbor 集成架构（同时兼容 PostgreSQL 原生 JSONB 与 SQLite batch_alter_table）。"""
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"
    json_type = postgresql.JSONB(astext_type=sa.Text()) if is_pg else sa.JSON()

    op.create_table(
        "harbor_tasks",
        sa.Column("task_id", sa.String(length=128), primary_key=True),
        sa.Column("semver", sa.String(length=32), nullable=False, server_default="1.0.0"),
        sa.Column("title", sa.String(length=256), nullable=False),
        sa.Column("task_archetype", sa.String(length=64), nullable=False),
        sa.Column("difficulty_tier", sa.String(length=32), nullable=False),
        sa.Column("target_horizon_steps", sa.Integer(), nullable=False, server_default="20"),
        sa.Column("source_origin", sa.String(length=64), nullable=False),
        sa.Column("reward_mode_default", sa.String(length=16), nullable=False, server_default="dense"),
        sa.Column("mutation_recipe_json", json_type, nullable=True),
        sa.Column("rubric_config_json", json_type, nullable=False),
        sa.Column("oracle_verified", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("benchmark_summary_json", json_type, nullable=False),
        sa.Column("sft_trajectory_hashes", json_type, nullable=False),
        sa.Column("task_snapshot_uri", sa.String(length=512), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_harbor_tasks_task_archetype", "harbor_tasks", ["task_archetype"])
    op.create_index("ix_harbor_tasks_difficulty_tier", "harbor_tasks", ["difficulty_tier"])
    op.create_index("ix_harbor_tasks_source_origin", "harbor_tasks", ["source_origin"])
    op.create_index("ix_harbor_tasks_oracle_verified", "harbor_tasks", ["oracle_verified"])
    if is_pg:
        op.create_index(
            "ix_harbor_tasks_benchmark_gin",
            "harbor_tasks",
            ["benchmark_summary_json"],
            postgresql_using="gin",
        )

    op.create_table(
        "harbor_task_assets",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "task_id",
            sa.String(length=128),
            sa.ForeignKey("harbor_tasks.task_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "asset_version_id",
            sa.Uuid(),
            sa.ForeignKey("asset_versions.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("asset_ref", sa.String(length=256), nullable=False),
        sa.Column("asset_role", sa.String(length=32), nullable=False),
    )
    op.create_index("ix_harbor_task_assets_task_id", "harbor_task_assets", ["task_id"])
    op.create_index("ix_harbor_task_assets_asset_version_id", "harbor_task_assets", ["asset_version_id"])
    op.create_index("ix_harbor_task_assets_asset_ref", "harbor_task_assets", ["asset_ref"])
    op.create_index("ix_harbor_task_assets_asset_role", "harbor_task_assets", ["asset_role"])

    op.create_table(
        "harbor_rollout_runs",
        sa.Column("run_id", sa.String(length=128), primary_key=True),
        sa.Column(
            "task_id",
            sa.String(length=128),
            sa.ForeignKey("harbor_tasks.task_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("run_purpose", sa.String(length=64), nullable=False),
        sa.Column("agent_id", sa.String(length=128), nullable=False),
        sa.Column("model_name", sa.String(length=128), nullable=False),
        sa.Column("reward_scalar", sa.Float(), nullable=False),
        sa.Column("passed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("interaction_steps", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("milestone_scores_json", json_type, nullable=False),
        sa.Column("trajectory_sha256", sa.String(length=64), nullable=True),
        sa.Column(
            "produced_asset_version_id",
            sa.Uuid(),
            sa.ForeignKey("asset_versions.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_harbor_rollout_runs_task_id", "harbor_rollout_runs", ["task_id"])
    op.create_index("ix_harbor_rollout_runs_run_purpose", "harbor_rollout_runs", ["run_purpose"])
    op.create_index("ix_harbor_rollout_runs_model_name", "harbor_rollout_runs", ["model_name"])
    op.create_index("ix_harbor_rollout_runs_passed", "harbor_rollout_runs", ["passed"])

    with op.batch_alter_table("asset_versions") as batch_op:
        batch_op.add_column(sa.Column("raw_source_sha256", sa.String(length=64), nullable=True))

    with op.batch_alter_table("samples_catalog") as batch_op:
        batch_op.alter_column("asset_version_id", existing_type=sa.Uuid(), nullable=True)
        batch_op.add_column(sa.Column("harbor_task_id", sa.String(length=128), nullable=True))
        batch_op.create_index("ix_samples_catalog_harbor_task_id", ["harbor_task_id"])

    with op.batch_alter_table("delivery_records") as batch_op:
        batch_op.add_column(
            sa.Column(
                "exclusivity_scope",
                sa.String(length=32),
                nullable=False,
                server_default="PUBLIC_POC",
            )
        )
        batch_op.add_column(sa.Column("exclusive_until", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(
            sa.Column(
                "include_trajectories",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            )
        )
        batch_op.create_index("ix_delivery_records_exclusivity_scope", ["exclusivity_scope"])


def downgrade() -> None:
    """回滚 Harbor 增量字段与三张新表。"""
    with op.batch_alter_table("delivery_records") as batch_op:
        batch_op.drop_index("ix_delivery_records_exclusivity_scope")
        batch_op.drop_column("include_trajectories")
        batch_op.drop_column("exclusive_until")
        batch_op.drop_column("exclusivity_scope")

    with op.batch_alter_table("samples_catalog") as batch_op:
        batch_op.drop_index("ix_samples_catalog_harbor_task_id")
        batch_op.drop_column("harbor_task_id")
        batch_op.alter_column("asset_version_id", existing_type=sa.Uuid(), nullable=False)

    with op.batch_alter_table("asset_versions") as batch_op:
        batch_op.drop_column("raw_source_sha256")

    op.drop_table("harbor_rollout_runs")
    op.drop_table("harbor_task_assets")
    op.drop_table("harbor_tasks")
