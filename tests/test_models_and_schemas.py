"""Unit tests for Phase 1: Config, Pydantic V2 contracts, and JSON Schema export."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import jsonschema
import pytest
from pydantic import ValidationError

from simdeliver.config import PROJECT_ROOT, get_settings
from simdeliver.models import (
    AssetMetadata,
    AssetSummary,
    AssetVersion,
    BeforeAfterComparison,
    ClientProfile,
    CollisionDimension,
    CompatibilityDimension,
    DeliveryRecord,
    DocParityDimension,
    ExportEntries,
    FileEntry,
    GeometryDimension,
    JointSpec,
    LineageInfo,
    Manifest,
    PhysicsSmokeDimension,
    PhysicsSummary,
    QualityDimensions,
    QualityIssue,
    QualityReport,
    SampleCatalogEntry,
    VersionDiff,
    export_all_schemas,
)
from simdeliver.models.quality_report import (
    CoordinateComparison,
    FacesComparison,
    FloatingComponentsComparison,
)
from simdeliver.models.schema_export import DRAFT_2020_12, build_json_schema

DUMMY_SHA256 = "a" * 64
DUMMY_SHA256_B = "b" * 64


def _sample_lineage() -> LineageInfo:
    return LineageInfo(
        source_sha256=DUMMY_SHA256,
        parent_semver=None,
        config_hash=DUMMY_SHA256_B,
        toolchain_version="simdeliver-0.1.0",
    )


def _sample_manifest() -> Manifest:
    return Manifest(
        asset_id="mug_ceramic_scan_001",
        version="1.0.0",
        created_at=datetime(2026, 11, 30, 12, 0, 0, tzinfo=timezone.utc),
        metadata=AssetMetadata(
            asset_id="mug_ceramic_scan_001",
            name="Ceramic Mug 001",
            category="tabletop",
            tags=["mug", "ceramic", "concave"],
            is_articulated=False,
            coordinate_system="Z-up",
            unit="meter",
            bounding_box_m=(0.11, 0.09, 0.10),
            visual_faces=4980,
            collision_hulls=12,
        ),
        physics=PhysicsSummary(
            total_mass_kg=0.34,
            center_of_mass=(0.0, 0.0, 0.05),
            inertia_diagonal=(0.0004, 0.0004, 0.0003),
            is_inertia_positive_definite=True,
            material_name="ceramic",
            density_kg_m3=2400.0,
        ),
        joints=[],
        exports=ExportEntries(
            usd="usd/asset.usda",
            urdf="urdf/asset.urdf",
            mjcf="mjcf/scene.xml",
            visual_glb="visual/visual.glb",
            visual_obj="visual/visual.obj",
            collisions=["collisions/hull_00.obj", "collisions/hull_01.obj"],
            textures=["textures/albedo.png"],
            previews={
                "front": "previews/front.png",
                "side": "previews/side.png",
                "top": "previews/top.png",
                "iso": "previews/iso.png",
            },
        ),
        lineage=_sample_lineage(),
        files=[
            FileEntry(
                path="visual/visual.glb",
                format="glb",
                size_bytes=102400,
                sha256=DUMMY_SHA256,
            )
        ],
        total_size_bytes=102400,
    )


def _sample_quality_report() -> QualityReport:
    return QualityReport(
        report_id="qr_20261130_mug001_v1.0.0",
        asset_id="mug_ceramic_scan_001",
        version="1.0.0",
        generated_at=datetime(2026, 11, 30, 12, 5, 0, tzinfo=timezone.utc),
        overall_status="PASS",
        quality_grade="A",
        quality_score=96.5,
        before_after_comparison=BeforeAfterComparison(
            coordinate_system=CoordinateComparison(before="Y-up", after="Z-up"),
            visual_faces=FacesComparison(before=48210, after=4980, reduction_pct=89.67),
            floating_components=FloatingComponentsComparison(before=8, after=1, removed=7),
        ),
        dimensions=QualityDimensions(
            geometry=GeometryDimension(
                status="PASS",
                score=98.0,
                original_faces=48210,
                cleaned_faces=4980,
                face_reduction_pct=89.67,
                removed_floaters=7,
                non_manifold_edge_ratio=0.0,
                degenerate_faces=0,
                z_min_offset_m=0.0,
            ),
            compatibility=CompatibilityDimension(
                status="PASS",
                score=100.0,
                texture_completeness_rate=1.0,
                missing_textures=0,
                relative_path_compliance_rate=1.0,
                absolute_paths_found=0,
                linux_case_mismatches=0,
                coordinate_unit_compliant=True,
            ),
            collision=CollisionDimension(
                status="PASS",
                score=92.0,
                convex_hulls=12,
                total_collision_vertices=480,
                volume_diff_pct=3.4,
                concavity_preserved=True,
            ),
            physics_smoke=PhysicsSmokeDimension(
                status="PASS",
                score=96.0,
                estimated_mass_kg=0.34,
                inertia_positive_definite=True,
                sim_steps=500,
                max_vel_mps=0.42,
                min_z_m=-0.001,
                steady_state_drift_m=0.0005,
                joint_limit_error_rad_or_m=0.0,
                has_nan_or_inf=False,
            ),
            doc_parity=DocParityDimension(
                status="PASS",
                score=100.0,
                required_sections_present_rate=1.0,
                loader_snippet_paths_valid=True,
                verified_files_count=21,
                hash_mismatches=0,
            ),
        ),
        blocking_issues=[],
        warnings=[
            QualityIssue(
                code="WARN_HULL_COUNT",
                dimension="collision",
                severity="WARNING",
                message="Convex hull count is 12.",
                remediation="Optional: increase CoACD threshold to reduce hulls.",
            )
        ],
    )


def test_settings_defaults_and_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "sqlite+pysqlite:///:memory:")
    settings = get_settings()
    assert settings.project_root == PROJECT_ROOT
    assert settings.database_url == "sqlite+pysqlite:///:memory:"
    assert settings.schemas_dir == PROJECT_ROOT / "schemas"


def test_manifest_roundtrip_and_schema_validation() -> None:
    manifest = _sample_manifest()
    payload = json.loads(manifest.model_dump_json())
    schema = build_json_schema(Manifest)
    assert schema["$schema"] == DRAFT_2020_12
    jsonschema.validate(instance=payload, schema=schema)
    restored = Manifest.model_validate(payload)
    assert restored.asset_id == "mug_ceramic_scan_001"


def test_manifest_rejects_invalid_sha256_and_extra_fields() -> None:
    with pytest.raises(ValidationError):
        FileEntry(path="a.glb", format="glb", size_bytes=10, sha256="not-a-sha256")

    with pytest.raises(ValidationError):
        JointSpec(
            name="door_hinge",
            joint_type="revolute",
            parent_link="base",
            child_link="door",
            axis=(0.0, 0.0, 1.0),
            lower_limit=0.0,
            upper_limit=1.57,
            unknown_field="boom",  # type: ignore[call-arg]
        )


def test_quality_report_roundtrip_and_schema_validation() -> None:
    report = _sample_quality_report()
    payload = json.loads(report.model_dump_json())
    schema = build_json_schema(QualityReport)
    assert schema["$schema"] == DRAFT_2020_12
    jsonschema.validate(instance=payload, schema=schema)
    restored = QualityReport.model_validate(payload)
    assert restored.quality_grade == "A"
    assert restored.dimensions.physics_smoke.sim_steps == 500


def test_asset_version_and_warehouse_contracts() -> None:
    now = datetime(2026, 11, 30, 12, 0, 0, tzinfo=timezone.utc)
    version_id = uuid4()

    summary = AssetSummary(
        asset_id="cabinet_001",
        name="Articulated Cabinet 001",
        category="articulated_furniture",
        tags=["cabinet", "revolute"],
        is_articulated=True,
        latest_published_version="1.0.0",
        created_at=now,
    )
    assert summary.is_articulated is True

    av = AssetVersion(
        id=version_id,
        asset_id="cabinet_001",
        semver="1.0.0",
        parent_semver=None,
        lifecycle_status="PUBLISHED",
        lineage=_sample_lineage(),
        qa_grade="S",
        qa_score=98.2,
        snapshot_uri="cas://snapshots/cabinet_001/1.0.0",
        manifest_sha256=DUMMY_SHA256,
        quality_report_sha256=DUMMY_SHA256_B,
        changelog_md="Initial release.",
        ingested_at=now,
    )
    payload = json.loads(av.model_dump_json())
    jsonschema.validate(instance=payload, schema=build_json_schema(AssetVersion))

    sample = SampleCatalogEntry(
        sample_id="smp_cabinet_001_isaac",
        asset_version_id=version_id,
        sample_type="CLIENT_CUSTOM",
        client_profile="isaac_usd",
        target_faces=10000,
        archive_uri="deliveries/smp_cabinet_001_isaac.tar.gz",
        archive_sha256=DUMMY_SHA256,
        delivery_readme_uri="deliveries/smp_cabinet_001_isaac/DELIVERY_README.md",
        created_at=now,
    )
    record = DeliveryRecord(
        delivery_id="dlv_20261130_001",
        sample_id=sample.sample_id,
        client_name="Acme Robotics",
        purpose="POC售前测试",
        doc_gate_verified=True,
        notes="Isaac Sim 4.2 Z-up",
        delivered_at=now,
    )
    diff = VersionDiff(
        asset_id="cabinet_001",
        from_version="1.0.0",
        to_version="1.1.0",
        score_delta=1.5,
        faces_delta=-200,
        convex_hulls_delta=4,
        mass_delta_kg=0.02,
        max_vel_delta_mps=-0.1,
        modified_files=["collisions/hull_00.obj"],
    )
    assert record.doc_gate_verified is True
    assert diff.convex_hulls_delta == 4


def test_load_all_client_profiles() -> None:
    profiles_dir = PROJECT_ROOT / "configs" / "client_profiles"
    yamls = sorted(profiles_dir.glob("*.yaml"))
    assert len(yamls) == 3
    loaded = [ClientProfile.from_yaml(p) for p in yamls]
    ids = {p.profile_id for p in loaded}
    assert ids == {"isaac_usd", "mujoco_xml", "sapien_urdf"}


def test_export_all_schemas(tmp_path: Path) -> None:
    written = export_all_schemas(tmp_path)
    names = {p.name for p in written}
    assert names == {
        "manifest.schema.json",
        "quality_report.schema.json",
        "asset_version.schema.json",
        "client_profile.schema.json",
        "scene_manifest.schema.json",
    }
    for path in written:
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["$schema"] == DRAFT_2020_12
