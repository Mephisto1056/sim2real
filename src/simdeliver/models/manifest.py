"""Manifest Pydantic V2 contract for standardized 3D asset delivery packages."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from simdeliver.models.common import (
    AssetCategory,
    CoordinateSystem,
    FileEntry,
    LineageInfo,
    SemVerStr,
    StrictModel,
    UnitSystem,
)


class JointSpec(StrictModel):
    """Articulated joint specification bound to the exported simulation models."""

    name: str = Field(min_length=1)
    joint_type: Literal["revolute", "prismatic", "fixed"]
    parent_link: str = Field(min_length=1)
    child_link: str = Field(min_length=1)
    axis: tuple[float, float, float]
    lower_limit: float
    upper_limit: float
    damping: float = Field(default=0.5, ge=0.0)
    friction: float = Field(default=0.1, ge=0.0)


class PhysicsSummary(StrictModel):
    """Mass, center of mass, and inertia tensor summary."""

    total_mass_kg: float = Field(gt=0.0)
    center_of_mass: tuple[float, float, float]
    inertia_diagonal: tuple[float, float, float]
    is_inertia_positive_definite: bool
    material_name: str = Field(default="default", min_length=1)
    density_kg_m3: float = Field(gt=0.0)


class ExportEntries(StrictModel):
    """Relative entry paths for exported simulation formats and assets."""

    usd: str | None = None
    urdf: str | None = None
    mjcf: str | None = None
    visual_glb: str | None = None
    visual_obj: str | None = None
    collisions: list[str] = Field(default_factory=list)
    textures: list[str] = Field(default_factory=list)
    previews: dict[str, str] = Field(default_factory=dict)


class AssetMetadata(StrictModel):
    """Descriptive and topological metadata for the standardized asset."""

    asset_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    category: AssetCategory
    tags: list[str] = Field(default_factory=list)
    is_articulated: bool = False
    coordinate_system: CoordinateSystem = "Z-up"
    unit: UnitSystem = "meter"
    bounding_box_m: tuple[float, float, float]
    visual_faces: int = Field(ge=0)
    collision_hulls: int = Field(ge=0)


class Manifest(StrictModel):
    """Top-level delivery package manifest contract."""

    schema_version: SemVerStr = "1.0.0"
    asset_id: str = Field(min_length=1)
    version: SemVerStr
    created_at: datetime
    metadata: AssetMetadata
    physics: PhysicsSummary
    joints: list[JointSpec] = Field(default_factory=list)
    exports: ExportEntries
    lineage: LineageInfo
    files: list[FileEntry] = Field(default_factory=list)
    total_size_bytes: int = Field(ge=0)
