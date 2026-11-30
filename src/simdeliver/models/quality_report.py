"""Five-dimension QualityReport Pydantic V2 contract."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from simdeliver.models.common import (
    CoordinateSystem,
    DimensionStatus,
    OverallStatus,
    QualityGrade,
    SemVerStr,
    StrictModel,
)


class CoordinateComparison(StrictModel):
    """Before/after coordinate system alignment."""

    before: CoordinateSystem
    after: CoordinateSystem


class FacesComparison(StrictModel):
    """Before/after visual polygon face count and reduction percentage."""

    before: int = Field(ge=0)
    after: int = Field(ge=0)
    reduction_pct: float = Field(ge=0.0, le=100.0)


class FloatingComponentsComparison(StrictModel):
    """Before/after isolated connected-component count."""

    before: int = Field(ge=0)
    after: int = Field(ge=0)
    removed: int = Field(ge=0)


class BeforeAfterComparison(StrictModel):
    """Summary of raw-to-standardized cleaning improvements."""

    coordinate_system: CoordinateComparison
    visual_faces: FacesComparison
    floating_components: FloatingComponentsComparison


class GeometryDimension(StrictModel):
    """Dimension 1: Geometry & topology metrics."""

    status: DimensionStatus
    score: float = Field(ge=0.0, le=100.0)
    original_faces: int = Field(ge=0)
    cleaned_faces: int = Field(ge=0)
    face_reduction_pct: float = Field(ge=0.0, le=100.0)
    removed_floaters: int = Field(ge=0)
    non_manifold_edge_ratio: float = Field(ge=0.0, le=1.0)
    degenerate_faces: int = Field(ge=0)
    z_min_offset_m: float


class CompatibilityDimension(StrictModel):
    """Dimension 2: Material, texture & cross-platform compatibility metrics."""

    status: DimensionStatus
    score: float = Field(ge=0.0, le=100.0)
    texture_completeness_rate: float = Field(ge=0.0, le=1.0)
    missing_textures: int = Field(ge=0)
    relative_path_compliance_rate: float = Field(ge=0.0, le=1.0)
    absolute_paths_found: int = Field(ge=0)
    linux_case_mismatches: int = Field(ge=0)
    coordinate_unit_compliant: bool


class CollisionDimension(StrictModel):
    """Dimension 3: CoACD convex decomposition collision fidelity metrics."""

    status: DimensionStatus
    score: float = Field(ge=0.0, le=100.0)
    convex_hulls: int = Field(ge=0)
    total_collision_vertices: int = Field(ge=0)
    volume_diff_pct: float = Field(ge=0.0)
    concavity_preserved: bool


class PhysicsSmokeDimension(StrictModel):
    """Dimension 4: MuJoCo headless physics smoke test metrics."""

    status: DimensionStatus
    score: float = Field(ge=0.0, le=100.0)
    estimated_mass_kg: float = Field(gt=0.0)
    inertia_positive_definite: bool
    sim_steps: int = Field(ge=0)
    max_vel_mps: float = Field(ge=0.0)
    min_z_m: float
    steady_state_drift_m: float = Field(ge=0.0)
    joint_limit_error_rad_or_m: float = Field(default=0.0, ge=0.0)
    has_nan_or_inf: bool = False


class DocParityDimension(StrictModel):
    """Dimension 5: Delivery documentation & physical file parity metrics."""

    status: DimensionStatus
    score: float = Field(ge=0.0, le=100.0)
    required_sections_present_rate: float = Field(ge=0.0, le=1.0)
    loader_snippet_paths_valid: bool
    verified_files_count: int = Field(ge=0)
    hash_mismatches: int = Field(ge=0)


class QualityDimensions(StrictModel):
    """Container for all five quality evaluation dimensions."""

    geometry: GeometryDimension
    compatibility: CompatibilityDimension
    collision: CollisionDimension
    physics_smoke: PhysicsSmokeDimension
    doc_parity: DocParityDimension


class QualityIssue(StrictModel):
    """Structured blocking issue or warning emitted by QA gates."""

    code: str = Field(min_length=1)
    dimension: str = Field(min_length=1)
    severity: Literal["BLOCKING", "WARNING"]
    message: str = Field(min_length=1)
    remediation: str | None = None


class QualityReport(StrictModel):
    """Top-level five-dimension 3D asset data quality report contract."""

    schema_version: SemVerStr = "1.0.0"
    report_id: str = Field(min_length=1)
    asset_id: str = Field(min_length=1)
    version: SemVerStr
    generated_at: datetime
    overall_status: OverallStatus
    quality_grade: QualityGrade
    quality_score: float = Field(ge=0.0, le=100.0)
    before_after_comparison: BeforeAfterComparison
    dimensions: QualityDimensions
    blocking_issues: list[QualityIssue] = Field(default_factory=list)
    warnings: list[QualityIssue] = Field(default_factory=list)
