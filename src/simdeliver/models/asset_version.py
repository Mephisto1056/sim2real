"""
模块名称：src/simdeliver/models/asset_version.py

功能概述：
    - 定义引擎二资产总仓、不可变版本快照、Sample 挂牌目录与客户交付溯源台账的 Pydantic V2 契约
    - 支持单品静态仿真切片与多资产复合 Harbor 沙箱大题包共享同一套交付目录与防撞题独占锁台账

对外接口清单 (Public Interfaces)：
    - Class `AssetSummary`: 资产主目录摘要契约（对应 `assets` 表）
    - Class `AssetVersion`: 不可变资产版本契约（对应 `asset_versions` 表，含修前粗模 `raw_source_sha256`）
    - Class `SampleCatalogEntry`: 可售卖 Sample 挂牌目录契约（对应 `samples_catalog` 表）
    - Class `DeliveryRecord`: 客户交付溯源与独占锁台账契约（对应 `delivery_records` 表）
    - Class `VersionDiff`: 跨版本物理与几何指标量化 Diff 契约

独立运行方式 (Standalone Execution)：
    纯库模块，通过 import 调用。
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field

from simdeliver.models.common import (
    AssetCategory,
    LifecycleStatus,
    LineageInfo,
    QualityGrade,
    SemVerStr,
    SHA256Str,
    StrictModel,
)

__all__ = [
    "AssetSummary",
    "AssetVersion",
    "SampleCatalogEntry",
    "DeliveryRecord",
    "VersionDiff",
]

logger = logging.getLogger(__name__)


class AssetSummary(StrictModel):
    """资产主目录摘要模型（对应 `assets` 表）。"""

    asset_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    category: AssetCategory
    tags: list[str] = Field(default_factory=list)
    is_articulated: bool = False
    latest_published_version: SemVerStr | None = None
    created_at: datetime


class AssetVersion(StrictModel):
    """不可变资产版本快照模型（对应 `asset_versions` 表，质量评分范围 0~100）。"""

    schema_version: SemVerStr = "1.0.0"
    id: UUID
    asset_id: str = Field(min_length=1)
    semver: SemVerStr
    parent_semver: SemVerStr | None = None
    lifecycle_status: LifecycleStatus = "VERIFIED"
    lineage: LineageInfo
    raw_source_sha256: SHA256Str | None = None
    qa_grade: QualityGrade
    qa_score: float = Field(ge=0.0, le=100.0)
    snapshot_uri: str = Field(min_length=1)
    manifest_sha256: SHA256Str
    quality_report_sha256: SHA256Str
    changelog_md: str = ""
    ingested_at: datetime


class SampleCatalogEntry(StrictModel):
    """黄金标准、客户定制静态切片或 Harbor 沙箱大题包目录条目（对应 `samples_catalog` 表）。"""

    sample_id: str = Field(min_length=1)
    asset_version_id: UUID | None = None
    harbor_task_id: str | None = None
    sample_type: Literal["GOLDEN_STANDARD", "CLIENT_CUSTOM", "HARBOR_TASK_PACK"]
    client_profile: str = Field(min_length=1)
    target_faces: int = Field(gt=0)
    archive_uri: str = Field(min_length=1)
    archive_sha256: SHA256Str
    delivery_readme_uri: str = Field(min_length=1)
    created_at: datetime


class DeliveryRecord(StrictModel):
    """客户交付溯源与模型厂商独占锁台账记录（对应 `delivery_records` 表）。"""

    delivery_id: str = Field(min_length=1)
    sample_id: str = Field(min_length=1)
    client_name: str = Field(min_length=1)
    purpose: str = Field(min_length=1)
    exclusivity_scope: Literal["PUBLIC_POC", "EXCLUSIVE_EVAL", "EXCLUSIVE_TRAIN"] = "PUBLIC_POC"
    exclusive_until: datetime | None = None
    include_trajectories: bool = False
    doc_gate_verified: bool
    notes: str = ""
    delivered_at: datetime


class VersionDiff(StrictModel):
    """跨版本几何、碰撞与物理仿真指标对比摘要（质量单位：千克 kg，速度单位：m/s）。"""

    asset_id: str = Field(min_length=1)
    from_version: SemVerStr
    to_version: SemVerStr
    score_delta: float
    faces_delta: int
    convex_hulls_delta: int
    mass_delta_kg: float
    max_vel_delta_mps: float
    added_files: list[str] = Field(default_factory=list)
    modified_files: list[str] = Field(default_factory=list)
    removed_files: list[str] = Field(default_factory=list)
