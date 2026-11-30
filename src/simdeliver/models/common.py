"""Shared Pydantic V2 types, enums, and value objects."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

SHA256Str = Annotated[
    str,
    Field(
        pattern=r"^[0-9a-f]{64}$",
        description="Lowercase 64-character hexadecimal SHA-256 digest.",
    ),
]

SemVerStr = Annotated[
    str,
    Field(
        pattern=r"^\d+\.\d+\.\d+$",
        description="Semantic version string in MAJOR.MINOR.PATCH format.",
    ),
]

CoordinateSystem = Literal["Z-up", "Y-up"]
UnitSystem = Literal["meter", "centimeter", "millimeter"]
SimulatorTarget = Literal["isaac_sim", "mujoco", "sapien"]
LifecycleStatus = Literal["STAGED", "VERIFIED", "PUBLISHED", "DEPRECATED"]
QualityGrade = Literal["S", "A", "B", "REJECT"]
DimensionStatus = Literal["PASS", "WARN", "FAIL"]
OverallStatus = Literal["PASS", "FAIL"]
AssetCategory = Literal["tabletop", "articulated_furniture", "scene", "other"]


class StrictModel(BaseModel):
    """Base Pydantic model with strict extra-field rejection."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class FileEntry(StrictModel):
    """Single file entry inside a delivery package or version snapshot."""

    path: str = Field(min_length=1, description="Relative POSIX path inside the package.")
    format: str = Field(min_length=1, description="File format identifier (e.g. usda, urdf, glb).")
    size_bytes: int = Field(ge=0, description="Exact file size in bytes.")
    sha256: SHA256Str


class LineageInfo(StrictModel):
    """Data lineage and reproducibility fingerprint for an asset version."""

    source_sha256: SHA256Str
    parent_semver: SemVerStr | None = None
    config_hash: SHA256Str
    toolchain_version: str = Field(min_length=1)
