"""
模块名称：tests/test_registry_app.py

功能概述：
    - 覆盖引擎二 FastAPI 四大视图管理后台（资产总仓检索、版本演进与 Diff、质量报告与预览图、Sample 切片与交付台账）

对外接口清单 (Public Interfaces)：
    - 测试套件函数 `test_*`（由 pytest 自动收集执行）

独立运行方式 (Standalone Execution)：
    pytest tests/test_registry_app.py
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient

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
    QualityReport,
)
from simdeliver.registry_app import create_app
from simdeliver.reporting import render_delivery_readme
from simdeliver.warehouse import LocalCASBackend, WarehouseService, create_db_engine, init_db


def _build_dummy_package(
    pkg_dir: Path,
    asset_id: str = "mug_ui",
    version: str = "1.0.0",
    visual_faces: int = 4500,
) -> Path:
    for sub in ("usd", "urdf", "mjcf", "visual", "collisions", "textures", "previews"):
        (pkg_dir / sub).mkdir(parents=True, exist_ok=True)
    files_data: dict[str, tuple[str, bytes]] = {
        "usd/asset.usda": ("usda", b"#usda 1.0\n"),
        "urdf/asset.urdf": ("urdf", b"<robot name='mug'/>\n"),
        "mjcf/scene.xml": ("mjcf", b"<mujoco model='mug'/>\n"),
        "visual/visual.glb": ("glb", b"glb-payload"),
        "visual/visual.obj": ("obj", b"v 0 0 0\n"),
        "collisions/hull_00.obj": ("obj", b"v 0 0 0\n"),
        "textures/albedo.png": ("png", b"png-bytes"),
        "previews/front.png": ("png", b"\x89PNG\r\n\x1a\nfront"),
    }
    entries: list[FileEntry] = []
    for rel, (fmt, raw) in sorted(files_data.items()):
        (pkg_dir / rel).write_bytes(raw)
        entries.append(
            FileEntry(
                path=rel,
                format=fmt,
                size_bytes=len(raw),
                sha256=hashlib.sha256(raw).hexdigest(),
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
            tags=["ceramic"],
            is_articulated=False,
            bounding_box_m=(0.1, 0.1, 0.12),
            visual_faces=visual_faces,
            collision_hulls=8,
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
            source_sha256=hashlib.sha256(b"src").hexdigest(),
            parent_semver=None,
            config_hash=hashlib.sha256(b"cfg").hexdigest(),
            toolchain_version="0.1.0",
        ),
        files=entries,
        total_size_bytes=sum(e.size_bytes for e in entries),
    )
    (pkg_dir / "manifest.json").write_text(manifest.model_dump_json(indent=2), encoding="utf-8")
    render_delivery_readme(manifest, pkg_dir)
    qr = QualityReport(
        report_id=f"qr_{asset_id}_{version}",
        asset_id=asset_id,
        version=version,
        generated_at=datetime.now(timezone.utc),
        overall_status="PASS",
        quality_grade="A",
        quality_score=95.5,
        before_after_comparison=BeforeAfterComparison(
            coordinate_system=CoordinateComparison(before="Y-up", after="Z-up"),
            visual_faces=FacesComparison(before=40000, after=visual_faces, reduction_pct=88.0),
            floating_components=FloatingComponentsComparison(before=3, after=1, removed=2),
        ),
        dimensions=QualityDimensions(
            geometry=GeometryDimension(
                status="PASS",
                score=98.0,
                original_faces=40000,
                cleaned_faces=visual_faces,
                face_reduction_pct=88.0,
                removed_floaters=2,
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
                convex_hulls=8,
                total_collision_vertices=240,
                volume_diff_pct=2.8,
                concavity_preserved=True,
            ),
            physics_smoke=PhysicsSmokeDimension(
                status="PASS",
                score=95.0,
                estimated_mass_kg=0.32,
                inertia_positive_definite=True,
                sim_steps=500,
                max_vel_mps=0.25,
                min_z_m=-0.001,
                steady_state_drift_m=0.001,
                joint_limit_error_rad_or_m=0.0,
                has_nan_or_inf=False,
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
        blocking_issues=[],
    )
    (pkg_dir / "quality_report.json").write_text(qr.model_dump_json(indent=2), encoding="utf-8")
    return pkg_dir


def test_registry_app_four_views_end_to_end(tmp_path: Path, monkeypatch) -> None:
    """验证 FastAPI 后台四大视图接口与文件下载链路完整可用。"""
    monkeypatch.setenv("DELIVERIES_DIR", str(tmp_path / "deliveries"))
    engine = create_db_engine(f"sqlite:///{tmp_path / 'registry.db'}")
    init_db(engine)
    store = LocalCASBackend(tmp_path / "cas")
    wh = WarehouseService(engine=engine, store=store)

    pkg1 = _build_dummy_package(tmp_path / "pkg1", asset_id="mug_ui", version="1.0.0", visual_faces=6000)
    pkg2 = _build_dummy_package(tmp_path / "pkg2", asset_id="mug_ui", version="1.0.0", visual_faces=4500)
    wh.ingest_package(pkg1, auto_publish=True)
    wh.ingest_package(pkg2, bump="minor")

    app = create_app(warehouse=wh)
    client = TestClient(app)

    # 1. 首页与健康检查
    assert client.get("/").status_code == 200
    assert client.get("/api/health").json()["status"] == "ok"

    # 2. 视图 1：资产仓多维筛选
    assets = client.get("/api/assets?category=tabletop&qa_grade=A&max_convex_hulls=16").json()
    assert len(assets) == 1
    assert assets[0]["asset"]["asset_id"] == "mug_ui"

    # 3. 视图 2：版本列表、Diff 与状态流转
    versions = client.get("/api/assets/mug_ui/versions").json()
    assert len(versions) == 2
    diff_resp = client.get("/api/assets/mug_ui/diff?from_ver=1.0.0&to_ver=1.1.0").json()
    assert diff_resp["diff"]["faces_delta"] == -1500
    promote_resp = client.post(
        "/api/assets/mug_ui/versions/1.1.0/status",
        json={"target_status": "PUBLISHED"},
    )
    assert promote_resp.status_code == 200
    assert promote_resp.json()["lifecycle_status"] == "PUBLISHED"

    # 4. 视图 3：质量报告、4 视角预览图与 Schema 下载
    img_resp = client.get("/api/assets/mug_ui/versions/1.1.0/previews/front.png")
    assert img_resp.status_code == 200
    assert img_resp.headers["content-type"] == "image/png"
    assert client.get("/api/schemas/manifest.schema.json").status_code == 200

    # 5. 视图 4：Profile 定制 Sample 切片、台账检索与 .tar.gz 下载
    export_resp = client.post(
        "/api/samples/export",
        json={
            "asset_id": "mug_ui",
            "semver": "1.1.0",
            "profile_id": "mujoco_xml",
            "client_name": "Unitree Partner",
            "purpose": "POC售前测试",
        },
    )
    assert export_resp.status_code == 200
    sample_id = export_resp.json()["sample"]["sample_id"]

    dl_resp = client.get(f"/api/samples/{sample_id}/download")
    assert dl_resp.status_code == 200
    assert len(dl_resp.content) > 0

    deliveries = client.get("/api/deliveries?client_name=Unitree").json()
    assert len(deliveries) == 1
    assert deliveries[0]["sample_id"] == sample_id


def test_fullstack_studio_ops_and_cli_sync(tmp_path: Path, monkeypatch) -> None:
    """验证新版全栈 Studio API（总览、流式上传、嗅探/Doctor/校验、多物体场景组装与 CLI 任务历史互通）。"""
    monkeypatch.setenv("DELIVERIES_DIR", str(tmp_path / "deliveries"))
    monkeypatch.setenv("SIMDELIVER_RUNTIME_DIR", str(tmp_path / "runtime"))
    engine = create_db_engine(f"sqlite:///{tmp_path / 'studio.db'}")
    init_db(engine)
    store = LocalCASBackend(tmp_path / "cas")
    wh = WarehouseService(engine=engine, store=store)

    from simdeliver.daemon import render_macos_launchd_plist
    from simdeliver.registry_app import JobManager, record_cli_job_event

    jm = JobManager(history_path=tmp_path / "runtime" / "jobs_history.json")
    app = create_app(warehouse=wh, job_manager=jm)
    client = TestClient(app)

    # 1. 静态前端资源与总览接口
    assert client.get("/static/styles.css").status_code == 200
    assert client.get("/static/app.js").status_code == 200
    ov = client.get("/api/overview").json()
    assert "kpis" in ov and "toolchain" in ov and "materials" in ov
    assert client.get("/api/workspace/inputs").status_code == 200

    # 2. 流式上传粗模并调用在线嗅探
    sample_glb = Path(__file__).resolve().parents[1] / "sample_data" / "synthetic_upstream" / "mug_raw.glb"
    up_resp = client.post(
        "/api/workspace/upload?filename=mug_uploaded.glb",
        content=sample_glb.read_bytes(),
    )
    assert up_resp.status_code == 200
    uploaded_path = up_resp.json()["input_path"]

    sniff_resp = client.post(
        "/api/ops/ingest-sniff",
        json={"input_path": uploaded_path, "category": "tabletop"},
    )
    assert sniff_resp.status_code == 200
    assert sniff_resp.json()["input_format"] == "glb"

    # 3. 在线 Doctor、Gate C 校验、手动入库与辅助文档预览
    pkg = _build_dummy_package(tmp_path / "pkg_ops", asset_id="box_ops", version="1.0.0")
    assert client.post("/api/ops/doctor", json={"package_dir": str(pkg), "auto_fix": True}).status_code == 200
    val_resp = client.post("/api/ops/validate", json={"package_dir": str(pkg)})
    assert val_resp.status_code == 200
    assert val_resp.json()["valid"] is True

    ing_resp = client.post(
        "/api/ops/warehouse-ingest",
        json={"package_dir": str(pkg), "auto_publish": True, "notes": "Web manual ingest"},
    )
    assert ing_resp.status_code == 200
    assert client.get("/api/assets/box_ops/versions/1.0.0/aux/DELIVERY_README.md").status_code == 200
    assert client.get("/api/assets/box_ops/versions/1.0.0/aux/QUALITY_REPORT.html").status_code == 200

    # 4. 在线可视化多物体语义场景组装
    scene_resp = client.post(
        "/api/ops/assemble-scene",
        json={
            "scene_id": "web_tabletop_01",
            "description": "Web assembled scene",
            "objects": [
                {
                    "instance_id": "box_inst_1",
                    "asset_ref": "box_ops@1.0.0",
                    "pose_xyz_m": [0.0, 0.0, 0.02],
                    "rpy_rad": [0.0, 0.0, 0.0],
                    "semantic_class": "container",
                    "affordance": ["graspable"],
                }
            ],
        },
    )
    assert scene_resp.status_code == 200
    assert client.get("/api/scenes/web_tabletop_01/file/scene.usda").status_code == 200
    assert client.get("/api/scenes/web_tabletop_01/file/scene.xml").status_code == 200

    # 5. CLI 任务轨迹写入与 Web 任务中心双向可见 + launchd plist 渲染
    record_cli_job_event(
        job_type="pipeline_run",
        title="CLI 测试任务",
        cli_equiv="simdeliver run --input test.glb",
        succeeded=True,
        elapsed_s=1.2,
    )
    jobs = client.get("/api/jobs").json()
    assert any(j["source"] == "cli" and j["title"] == "CLI 测试任务" for j in jobs)
    plist_xml = render_macos_launchd_plist(host="127.0.0.1", port=8000)
    assert "com.simdeliver.workbench" in plist_xml
