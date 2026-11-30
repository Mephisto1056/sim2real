"""
模块名称：src/simdeliver/warehouse/orm.py

功能概述：
    - 定义引擎二 PostgreSQL 16（兼容 SQLite 单元测试）的 4 张核心 SQLAlchemy 2.0 ORM 表结构
    - 包含 `assets`、`asset_versions`（联合唯一约束 + `JSONB` GIN 索引）、`samples_catalog` 与 `delivery_records`

对外接口清单 (Public Interfaces)：
    - Class `Base`: SQLAlchemy DeclarativeBase 基类
    - Class `AssetORM`: 资产主表（对应 `assets`）
    - Class `AssetVersionORM`: 不可变版本快照与质量报告表（对应 `asset_versions`）
    - Class `SampleCatalogORM`: 黄金/客户定制 Sample 包目录表（对应 `samples_catalog`）
    - Class `DeliveryRecordORM`: 客户交付溯源台账表（对应 `delivery_records`）

独立运行方式 (Standalone Execution)：
    纯库模块，通过 import 调用。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

__all__ = [
    "Base",
    "AssetORM",
    "AssetVersionORM",
    "SampleCatalogORM",
    "DeliveryRecordORM",
]

# 生产环境 PostgreSQL 使用原生 JSONB 支持 GIN 倒排索引；无 Docker 单元测试回退到标准 JSON
JSONB_COMPAT = JSON().with_variant(JSONB, "postgresql")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    """SQLAlchemy 2.0 声明式 ORM 基类。"""


class AssetORM(Base):
    """资产主目录表 (`assets`)，记录资产基础分类、标签与当前推荐发布版本。"""

    __tablename__ = "assets"

    asset_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    category: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    tags: Mapped[list[str]] = mapped_column(JSONB_COMPAT, nullable=False, default=list)
    is_articulated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    latest_published_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)

    versions: Mapped[list[AssetVersionORM]] = relationship(
        "AssetVersionORM",
        back_populates="asset",
        cascade="all, delete-orphan",
        order_by="AssetVersionORM.ingested_at.desc()",
    )

    __table_args__ = (
        Index("ix_assets_tags_gin", "tags", postgresql_using="gin"),
    )


class AssetVersionORM(Base):
    """不可变资产版本表 (`asset_versions`)，存储 SemVer 血缘、JSONB 快照与五维质量报告。"""

    __tablename__ = "asset_versions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    asset_id: Mapped[str] = mapped_column(
        String(128),
        ForeignKey("assets.asset_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    semver: Mapped[str] = mapped_column(String(32), nullable=False)
    parent_semver: Mapped[str | None] = mapped_column(String(32), nullable=True)
    lifecycle_status: Mapped[str] = mapped_column(String(32), nullable=False, default="VERIFIED", index=True)
    source_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    config_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    qa_grade: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    qa_score: Mapped[float] = mapped_column(Float, nullable=False)
    manifest_json: Mapped[dict[str, Any]] = mapped_column(JSONB_COMPAT, nullable=False)
    quality_report_json: Mapped[dict[str, Any]] = mapped_column(JSONB_COMPAT, nullable=False)
    changelog_md: Mapped[str] = mapped_column(Text, nullable=False, default="")
    snapshot_uri: Mapped[str] = mapped_column(String(512), nullable=False)
    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)

    asset: Mapped[AssetORM] = relationship("AssetORM", back_populates="versions")
    samples: Mapped[list[SampleCatalogORM]] = relationship(
        "SampleCatalogORM",
        back_populates="asset_version",
        cascade="all, delete-orphan",
    )

    __table_args__ = (
        # 多 Worker 并发入库时利用唯一约束彻底杜绝同资产同版本号竞态冲突
        UniqueConstraint("asset_id", "semver", name="uq_asset_versions_asset_semver"),
        Index("ix_asset_versions_manifest_gin", "manifest_json", postgresql_using="gin"),
        Index("ix_asset_versions_qr_gin", "quality_report_json", postgresql_using="gin"),
    )


class SampleCatalogORM(Base):
    """黄金/客户定制 Sample 目录表 (`samples_catalog`)。"""

    __tablename__ = "samples_catalog"

    sample_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    asset_version_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("asset_versions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    sample_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    client_profile: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    target_faces: Mapped[int] = mapped_column(Integer, nullable=False)
    archive_uri: Mapped[str] = mapped_column(String(512), nullable=False)
    archive_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    delivery_readme_uri: Mapped[str] = mapped_column(String(512), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)

    asset_version: Mapped[AssetVersionORM] = relationship("AssetVersionORM", back_populates="samples")
    deliveries: Mapped[list[DeliveryRecordORM]] = relationship(
        "DeliveryRecordORM",
        back_populates="sample",
        cascade="all, delete-orphan",
    )


class DeliveryRecordORM(Base):
    """客户交付溯源台账表 (`delivery_records`)，支持按客户名与台账 ID 秒级回溯。"""

    __tablename__ = "delivery_records"

    delivery_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    sample_id: Mapped[str] = mapped_column(
        String(128),
        ForeignKey("samples_catalog.sample_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    client_name: Mapped[str] = mapped_column(String(256), nullable=False, index=True)
    purpose: Mapped[str] = mapped_column(String(128), nullable=False)
    doc_gate_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    delivered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)

    sample: Mapped[SampleCatalogORM] = relationship("SampleCatalogORM", back_populates="deliveries")
