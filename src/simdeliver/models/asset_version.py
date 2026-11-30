"""AssetVersion, Warehouse catalog, and Delivery Ledger Pydantic V2 contracts."""

from __future__ import annotations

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


class AssetSummary(StrictModel):
    """Warehouse asset summary mirroring the ASSETS table."""

    asset_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    category: AssetCategory
    tags: list[str] = Field(default_factory=list)
    is_articulated: bool = False
    latest_published_version: SemVerStr | None = None
    created_at: datetime


class AssetVersion(StrictModel):
    """Immutable versioned asset record mirroring the ASSET_VERSIONS table."""

    schema_version: SemVerStr = "1.0.0"
    id: UUID
    asset_id: str = Field(min_length=1)
    semver: SemVerStr
    parent_semver: SemVerStr | None = None
    lifecycle_status: LifecycleStatus = "VERIFIED"
    lineage: LineageInfo
    qa_grade: QualityGrade
    qa_score: float = Field(ge=0.0, le=100.0)
    snapshot_uri: str = Field(min_length=1)
    manifest_sha256: SHA256Str
    quality_report_sha256: SHA256Str
    changelog_md: str = ""
    ingested_at: datetime


class SampleCatalogEntry(StrictModel):
    """Golden or client-custom sample package entry mirroring SAMPLES_CATALOG."""

    sample_id: str = Field(min_length=1)
    asset_version_id: UUID
    sample_type: Literal["GOLDEN_STANDARD", "CLIENT_CUSTOM"]
    client_profile: str = Field(min_length=1)
    target_faces: int = Field(gt=0)
    archive_uri: str = Field(min_length=1)
    archive_sha256: SHA256Str
    delivery_readme_uri: str = Field(min_length=1)
    created_at: datetime


class DeliveryRecord(StrictModel):
    """Client delivery ledger entry mirroring DELIVERY_RECORDS."""

    delivery_id: str = Field(min_length=1)
    sample_id: str = Field(min_length=1)
    client_name: str = Field(min_length=1)
    purpose: str = Field(min_length=1)
    doc_gate_verified: bool
    notes: str = ""
    delivered_at: datetime


class VersionDiff(StrictModel):
    """Cross-version quantitative and file-hash diff summary."""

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
