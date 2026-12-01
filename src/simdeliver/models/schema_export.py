"""Draft 2020-12 JSON Schema exporter for SimDeliver core contracts."""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel

from simdeliver.models.asset_version import AssetVersion
from simdeliver.models.client_profile import ClientProfile
from simdeliver.models.manifest import Manifest
from simdeliver.models.quality_report import QualityReport
from simdeliver.models.scene_manifest import SceneManifest

DRAFT_2020_12 = "https://json-schema.org/draft/2020-12/schema"

SCHEMA_MODELS: dict[str, type[BaseModel]] = {
    "manifest.schema.json": Manifest,
    "quality_report.schema.json": QualityReport,
    "asset_version.schema.json": AssetVersion,
    "client_profile.schema.json": ClientProfile,
    "scene_manifest.schema.json": SceneManifest,
}


def build_json_schema(model: type[BaseModel]) -> dict:
    """Generate a Draft 2020-12 JSON Schema dictionary for a Pydantic model."""
    schema = model.model_json_schema(mode="serialization")
    schema["$schema"] = DRAFT_2020_12
    return schema


def export_all_schemas(output_dir: Path) -> list[Path]:
    """Write all core JSON Schema files to output_dir and return written paths."""
    output_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for filename, model in SCHEMA_MODELS.items():
        target = output_dir / filename
        schema = build_json_schema(model)
        target.write_text(json.dumps(schema, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        written.append(target)
    return written
