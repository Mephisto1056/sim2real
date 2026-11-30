"""
模块名称：tests/test_warehouse_and_packager.py

功能概述：
    - 覆盖引擎二核心仓库服务（CAS 去重存储、SemVer 演进、门禁拦截、状态机流转、Version Diff 与 CHANGELOG）
    - 覆盖确定性 `.tar.gz` 打包、客户 Profile Sample 切片、Gate C 文档一致性校验与交付台账记录

对外接口清单 (Public Interfaces)：
    - 测试套件函数 `test_*`（由 pytest 自动收集执行）

独立运行方式 (Standalone Execution)：
    pytest tests/test_warehouse_and_packager.py
"""

from __future__ import annotations

import hashlib
import tarfile
from datetime import datetime, timezone
from pathlib import Path

import pytest

from simdeliver.models.common import FileEntry, LineageInfo
from simdeliver.models.manifest import AssetMetadata, ExportEntries, Manifest, PhysicsSummary
from simdeliver.models.quality_report import (
    BeforeAfterComparison,
    CollisionDimension,
    CompatibilityDimension,
    CoordinateComparison,
    DocParityDimension,
    FacesComparison,
    FloatingComponentsComparison,
    GeometryDimension,
    PhysicsSmokeDimension,
    QualityDimensions,
    QualityIssue,
    QualityReport,
)
from simdeliver.packager import build_deterministic_tar_gz, export_custom_sample
from simdeliver.reporting import render_delivery_readme
from simdeliver.warehouse import LocalCASBackend, WarehouseService, create_db_engine, init_db


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _build_dummy_package(
    pkg_dir: Path,
    asset_id: str = "mug_demo",
    version: str = "1.0.0",
    visual_faces: int = 4200,
    convex_hulls: int = 8,
    quality_score: float = 95.5,
    overall_status: str = "PASS",
    usd_content: bytes = b"#usda 1.0\n",
) -> Path:
    """在临时目录构造合法的引擎一标准化交付包（含预览图、仿真格式、Manifest 与质量报告）。"""
    (pkg_dir / "usd").mkdir(parents=True, exist_ok=True)
    (pkg_dir / "urdf").mkdir(parents=True, exist_ok=True)
    (pkg_dir / "mjcf").mkdir(parents=True, exist_ok=True)
    (pkg_dir / "visual").mkdir(parents=True, exist_ok=True)
    (pkg_dir / "collisions").mkdir(parents=True, exist_ok=True)
    (pkg_dir / "textures").mkdir(parents=True, exist_ok=True)
    (pkg_dir / "previews").mkdir(parents=True, exist_ok=True)

    files_data: dict[str, tuple[str, bytes]] = {
        "usd/asset.usda": ("usda", usd_content),
        "urdf/asset.urdf": ("urdf", b"<robot name='mug'/>\n"),
        "mjcf/scene.xml": ("mjcf", b"<mujoco model='mug'/>\n"),
        "visual/visual.glb": ("glb", b"glb-binary-shared-payload"),
        "visual/visual.obj": ("obj", b"v 0 0 0\n"),
        "collisions/hull_00.obj": ("obj", b"v 0 0 0\n"),
        "textures/albedo.png": ("png", b"png-shared-texture-bytes"),
        "previews/front.png": ("png", b"\x89PNG\r\n\x1a\nfront"),
    }

    entries: list[FileEntry] = []
    for rel_path, (fmt, raw) in sorted(files_data.items()):
        target = pkg_dir / rel_path
        target.write_bytes(raw)
        entries.append(
            FileEntry(
                path=rel_path,
                format=fmt,
                size_bytes=len(raw),
                sha256=_sha256_bytes(raw),
            )
        )

    manifest = Manifest(
        asset_id=asset_id,
        version=version,
        created_at=datetime.now(timezone.utc),
        metadata=AssetMetadata(
            asset_id=asset_id,
            name=f"{asset_id} ceramic",
            category="tabletop",
            tags=["ceramic", "graspable"],
            is_articulated=False,
            bounding_box_m=(0.1, 0.1, 0.12),
            visual_faces=visual_faces,
            collision_hulls=convex_hulls,
        ),
        physics=PhysicsSummary(
            total_mass_kg=0.32,
            center_of_mass=(0.0, 0.0, 0.05),
            inertia_diagonal=(0.001, 0.001, 0.001),
            is_inertia_positive_definite=True,
            material_name="ceramic",
            density_kg_m3=2400.0,
        ),
        exports=ExportEntries(
            usd="usd/asset.usda",
            urdf="urdf/asset.urdf",
            mjcf="mjcf/scene.xml",
            visual_glb="visual/visual.glb",
            visual_obj="visual/visual.obj",
            collisions=["collisions/hull_00.obj"],
            textures=["textures/albedo.png"],
            previews={"front": "previews/front.png"},
        ),
        lineage=LineageInfo(
            source_sha256=_sha256_bytes(b"raw-source"),
            parent_semver=None,
            config_hash=_sha256_bytes(b"cfg"),
            toolchain_version="0.1.0",
        ),
        files=entries,
        total_size_bytes=sum(e.size_bytes for e in entries),
    )
    (pkg_dir / "manifest.json").write_text(manifest.model_dump_json(indent=2), encoding="utf-8")
    render_delivery_readme(manifest, pkg_dir)

    issues = (
        []
        if overall_status == "PASS"
        else [
            QualityIssue(
                code="PHYSICS_NAN",
                dimension="physics_smoke",
                severity="BLOCKING",
                message="MuJoCo simulation diverged.",
            )
        ]
    )
    qr = QualityReport(
        report_id=f"qr_{asset_id}_{version}",
        asset_id=asset_id,
        version=version,
        generated_at=datetime.now(timezone.utc),
        overall_status=overall_status,  # type: ignore[arg-type]
        quality_grade="A" if overall_status == "PASS" else "REJECT",
        quality_score=quality_score,
        before_after_comparison=BeforeAfterComparison(
            coordinate_system=CoordinateComparison(before="Y-up", after="Z-up"),
            visual_faces=FacesComparison(before=40000, after=visual_faces, reduction_pct=89.5),
            floating_components=FloatingComponentsComparison(before=4, after=1, removed=3),
        ),
        dimensions=QualityDimensions(
            geometry=GeometryDimension(
                status="PASS",
                score=98.0,
                original_faces=40000,
                cleaned_faces=visual_faces,
                face_reduction_pct=89.5,
                removed_floaters=3,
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
                score=94.0,
                convex_hulls=convex_hulls,
                total_collision_vertices=240,
                volume_diff_pct=2.8,
                concavity_preserved=True,
            ),
            physics_smoke=PhysicsSmokeDimension(
                status="PASS" if overall_status == "PASS" else "FAIL",
                score=95.0 if overall_status == "PASS" else 0.0,
                estimated_mass_kg=0.32,
                inertia_positive_definite=True,
                sim_steps=500,
                max_vel_mps=0.25,
                min_z_m=-0.001,
                steady_state_drift_m=0.001,
                joint_limit_error_rad_or_m=0.0,
                has_nan_or_inf=overall_status != "PASS",
            ),
            doc_parity=DocParityDimension(
                status="PASS",
                score=100.0,
                required_sections_present_rate=1.0,
                loader_snippet_paths_valid=True,
                verified_files_count=len(entries),
                hash_mismatches=0,
            ),
        ),
        blocking_issues=issues,
    )
    (pkg_dir / "quality_report.json").write_text(qr.model_dump_json(indent=2), encoding="utf-8")
    return pkg_dir


def _make_warehouse(tmp_path: Path) -> WarehouseService:
    db_path = tmp_path / "test_warehouse.db"
    engine = create_db_engine(f"sqlite:///{db_path}")
    init_db(engine)
    store = LocalCASBackend(tmp_path / "cas_store")
    return WarehouseService(engine=engine, store=store)


def test_warehouse_rejects_failed_qa_package(tmp_path: Path) -> None:
    """验证双盲门禁强约束：quality_report 为 FAIL 的资产严禁入库。"""
    wh = _make_warehouse(tmp_path)
    bad_pkg = _build_dummy_package(tmp_path / "bad_pkg", overall_status="FAIL", quality_score=40.0)
    with pytest.raises(ValueError, match="Refusing to ingest"):
        wh.ingest_package(bad_pkg)


def test_cas_deduplication_semver_diff_and_lifecycle(tmp_path: Path) -> None:
    """验证 CAS 零重复存储、SemVer 自动递增、Version Diff 与状态机流转。"""
    wh = _make_warehouse(tmp_path)
    pkg_v1 = _build_dummy_package(tmp_path / "pkg_v1", version="1.0.0", visual_faces=5000, convex_hulls=12)
    v1 = wh.ingest_package(pkg_v1, auto_publish=True)
    assert v1.semver == "1.0.0"
    assert v1.lifecycle_status == "PUBLISHED"

    blob_count_after_v1 = sum(1 for _ in (tmp_path / "cas_store" / "blobs").rglob("*") if _.is_file())

    # v1.1.0 仅修改 usd/asset.usda，贴图与 visual.glb 完全不变，CAS 应仅新增 1 个资产文件 blob
    pkg_v2 = _build_dummy_package(
        tmp_path / "pkg_v2",
        version="1.0.0",
        visual_faces=4200,
        convex_hulls=8,
        quality_score=97.0,
        usd_content=b"#usda 1.0\n# updated physics\n",
    )
    v2 = wh.ingest_package(pkg_v2, bump="minor", notes="优化凸分解凸包数量")
    assert v2.semver == "1.1.0"
    assert v2.parent_semver == "1.0.0"
    assert v2.lifecycle_status == "VERIFIED"

    blob_count_after_v2 = sum(1 for _ in (tmp_path / "cas_store" / "blobs").rglob("*") if _.is_file())
    # manifest.json / quality_report.json / DELIVERY_README.md 随版本号变化，加上 usd/asset.usda，共增量 <= 4 个 blob
    assert blob_count_after_v2 - blob_count_after_v1 <= 4

    diff, changelog = wh.diff_versions("mug_demo", "1.0.0", "1.1.0")
    assert diff.faces_delta == -800
    assert diff.convex_hulls_delta == -4
    assert "usd/asset.usda" in diff.modified_files
    assert "v1.0.0" in changelog and "v1.1.0" in changelog

    # 状态机：VERIFIED -> PUBLISHED，再将 v1.0.0 置为 DEPRECATED
    v2_pub = wh.transition_status("mug_demo", "1.1.0", "PUBLISHED")
    assert v2_pub.lifecycle_status == "PUBLISHED"
    v1_dep = wh.transition_status("mug_demo", "1.0.0", "DEPRECATED")
    assert v1_dep.lifecycle_status == "DEPRECATED"

    with pytest.raises(ValueError, match="Invalid lifecycle transition"):
        wh.transition_status("mug_demo", "1.0.0", "PUBLISHED")


def test_deterministic_tar_gz_and_custom_sample_slicer(tmp_path: Path) -> None:
    """验证确定性 .tar.gz 打包哈希一致，且定制 Sample 切片能通过 Gate C 并写入交付台账。"""
    sample_src = tmp_path / "det_src"
    sample_src.mkdir()
    (sample_src / "a.txt").write_text("alpha", encoding="utf-8")
    (sample_src / "b.txt").write_text("beta", encoding="utf-8")

    _, sha1 = build_deterministic_tar_gz(sample_src, tmp_path / "out1.tar.gz")
    _, sha2 = build_deterministic_tar_gz(sample_src, tmp_path / "out2.tar.gz")
    assert sha1 == sha2

    wh = _make_warehouse(tmp_path)
    pkg = _build_dummy_package(tmp_path / "pkg_mug", asset_id="mug_slice", version="1.0.0")
    wh.ingest_package(pkg, auto_publish=True)

    res = export_custom_sample(
        warehouse=wh,
        asset_id="mug_slice",
        semver="1.0.0",
        profile_id="isaac_usd",
        client_name="Acme Robotics",
        purpose="POC售前测试",
        output_dir=tmp_path / "deliveries",
    )
    assert res.doc_gate_passed is True
    assert res.delivery is not None
    assert res.delivery.client_name == "Acme Robotics"
    assert Path(res.archive_path).is_file()

    # 校验归档内部包含 DELIVERY_README.md、manifest.json 与 usd/asset.usda，且不含多余格式
    with tarfile.open(res.archive_path, "r:gz") as tar:
        names = set(tar.getnames())
        assert "DELIVERY_README.md" in names
        assert "manifest.json" in names
        assert "usd/asset.usda" in names
        assert "mjcf/scene.xml" not in names

    deliveries = wh.list_deliveries(client_name="Acme")
    assert len(deliveries) == 1
    assert deliveries[0]["archive_sha256"] == res.sample.archive_sha256
