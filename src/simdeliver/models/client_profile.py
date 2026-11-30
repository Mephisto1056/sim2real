"""ClientProfile Pydantic V2 contract for simulator-specific sample slicing."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import Field

from simdeliver.models.common import (
    CoordinateSystem,
    SemVerStr,
    SimulatorTarget,
    StrictModel,
    UnitSystem,
)


class ClientProfile(StrictModel):
    """Client simulator delivery profile configuration."""

    schema_version: SemVerStr = "1.0.0"
    profile_id: str = Field(min_length=1)
    display_name: str = Field(min_length=1)
    simulator: SimulatorTarget
    required_formats: list[str] = Field(min_length=1)
    target_faces: int = Field(gt=0)
    max_convex_hulls: int = Field(gt=0)
    coordinate_system: CoordinateSystem = "Z-up"
    unit: UnitSystem = "meter"
    include_textures: bool = True
    include_quality_report: bool = True
    include_schemas: bool = True
    loader_template: str = Field(min_length=1)
    notes: str = ""

    @classmethod
    def from_yaml(cls, path: Path) -> ClientProfile:
        """Load and validate a ClientProfile from a YAML file."""
        with path.open("r", encoding="utf-8") as fh:
            raw = yaml.safe_load(fh)
        return cls.model_validate(raw)
