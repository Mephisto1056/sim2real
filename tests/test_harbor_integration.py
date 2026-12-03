"""
模块名称：tests/test_harbor_integration.py

功能概述：
    - 全面验证 SimDeliver × Harbor「一出一回」集成闭环、7 表落库契约与四类模型厂商「大题」场景：
      1. 单品与铰链家具大题导出、可控病灶裂变（Easy/Medium/Hard）、Oracle `solve.sh` + 脱库 `test.sh` 真实子进程验收
      2. 多单品候选池 `SCENE_SYNTHESIS` 空间场景大题导出（M:N 血缘）与重力悬空跌落物理拦截
      3. 角色化客户独占锁（`EXCLUSIVE_EVAL` 封锁同源 `RAW_TARGET` 考题，但放行通用 `SCENE_CATALOG` 背景道具）
      4. 异常脏件转 `BATCH_FAIL_REAL` 待修任务、Harbor 试跑回流（API Key 脱敏轨迹入 CAS、水题预警、`FRONTIER` 认证、修通件重入仓）
      5. FastAPI Web 端点（含 `409 Conflict` 防撞题响应）与 Alembic `upgrade`/`downgrade` 迁移验证

对外接口清单 (Public Interfaces)：
    - 测试套件函数 `test_*`（由 pytest 自动收集执行）

独立运行方式 (Standalone Execution)：
    .venv/bin/pytest tests/test_harbor_integration.py -v
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config as AlembicConfig
from fastapi.testclient import TestClient

from simdeliver.config import PROJECT_ROOT
from simdeliver.harbor import (
    ExclusivityConflictError,
    default_scene_rubric,
    evaluate_workspace,
    export_failed_asset_to_harbor_task,
    export_harbor_repair_task,
    export_harbor_scene_task,
    ingest_harbor_rollout_runs,
    list_harbor_tasks,
)
from simdeliver.models.common import FileEntry, LineageInfo
from simdeliver.models.manifest import AssetMetadata, ExportEntries, JointSpec, Manifest, PhysicsSummary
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
from simdeliver.models.scene_manifest import ScenePlacement
from simdeliver.registry_app import create_app
from simdeliver.registry_app.jobs import JobManager
from simdeliver.reporting import render_delivery_readme
from simdeliver.warehouse import LocalCASBackend, WarehouseService, create_db_engine, init_db

__all__: list[str] = []


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_box_obj(path: Path, half_extents: tuple[float, float, float] = (0.05, 0.05, 0.05)) -> bytes:
    """在 Z-up 米制空间生成底面严格贴合 `Z = 0` 的水密立方体 OBJ 网格。"""
    hx, hy, hz = half_extents
    verts = [
        (-hx, -hy, 0.0),
        (hx, -hy, 0.0),
        (hx, hy, 0.0),
        (-hx, hy, 0.0),
        (-hx, -hy, 2.0 * hz),
        (hx, -hy, 2.0 * hz),
        (hx, hy, 2.0 * hz),
        (-hx, hy, 2.0 * hz),
    ]
    faces = [
        (1, 3, 2), (1, 4, 3),
        (5, 6, 7), (5, 7, 8),
        (1, 2, 6), (1, 6, 5),
        (2, 3, 7), (2, 7, 6),
        (3, 4, 8), (3, 8, 7),
        (4, 1, 5), (4, 5, 8),
    ]
    lines = [f"v {x:.6f} {y:.6f} {z:.6f}" for x, y, z in verts]
    lines.extend(f"f {a} {b} {c}" for a, b, c in faces)
    payload = ("\n".join(lines) + "\n").encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    return payload


def _build_sim_valid_package(
    pkg_dir: Path,
    asset_id: str = "cabinet_harbor_demo",
    version: str = "1.0.0",
    is_articulated: bool = True,
) -> Path:
    """构造可通过真实无头 MuJoCo 500 步沉降、关节推拉、OpenUSD 与 Gate C 校验的标准化资产包。"""
    for sub in ("usd", "urdf", "mjcf", "visual", "collisions", "textures", "previews"):
        (pkg_dir / sub).mkdir(parents=True, exist_ok=True)

    vis_bytes = _write_box_obj(pkg_dir / "visual" / "visual.obj", (0.20, 0.20, 0.25))
    h0_bytes = _write_box_obj(pkg_dir / "collisions" / "hull_00.obj", (0.20, 0.10, 0.25))
    h1_bytes = _write_box_obj(pkg_dir / "collisions" / "hull_01.obj", (0.10, 0.20, 0.25))

    usd_text = (
        '#usda 1.0\n(\n    defaultPrim = "Root"\n    metersPerUnit = 1\n    upAxis = "Z"\n)\n'
        'def Xform "Root"\n{\n}\n'
    )
    usd_bytes = usd_text.encode("utf-8")
    (pkg_dir / "usd" / "asset.usda").write_bytes(usd_bytes)

    urdf_bytes = (
        f'<robot name="{asset_id}"><link name="base_link">'
        '<inertial><mass value="2.0"/><inertia ixx="0.02" ixy="0" ixz="0" iyy="0.02" iyz="0" izz="0.02"/></inertial>'
        "</link></robot>\n"
    ).encode("utf-8")
    (pkg_dir / "urdf" / "asset.urdf").write_bytes(urdf_bytes)

    if is_articulated:
        mjcf_text = (
            f'<mujoco model="{asset_id}">\n'
            '  <option gravity="0 0 -9.81" timestep="0.002"/>\n'
            "  <worldbody>\n"
            '    <geom name="floor" type="plane" size="2 2 0.1"/>\n'
            '    <body name="cabinet_base" pos="0 0 0.25">\n'
            '      <geom type="box" size="0.20 0.20 0.25" mass="4.0"/>\n'
            '      <body name="drawer_link" pos="0 0.05 0">\n'
            '        <joint name="drawer_slide" type="slide" axis="0 1 0" range="0 0.22" damping="2.0"/>\n'
            '        <geom type="box" size="0.12 0.12 0.06" mass="0.5" contype="0" conaffinity="0"/>\n'
            "      </body>\n"
            "    </body>\n"
            "  </worldbody>\n"
            "  <actuator>\n"
            '    <position name="drawer_act" joint="drawer_slide" kp="60" ctrlrange="0 0.22"/>\n'
            "  </actuator>\n"
            "</mujoco>\n"
        )
    else:
        mjcf_text = (
            f'<mujoco model="{asset_id}">\n'
            '  <option gravity="0 0 -9.81" timestep="0.002"/>\n'
            "  <worldbody>\n"
            '    <geom name="floor" type="plane" size="2 2 0.1"/>\n'
            '    <body name="prop_body" pos="0 0 0.06">\n'
            "      <freejoint/>\n"
            '      <geom type="box" size="0.05 0.05 0.06" mass="0.35"/>\n'
            "    </body>\n"
            "  </worldbody>\n"
            "</mujoco>\n"
        )
    mjcf_bytes = mjcf_text.encode("utf-8")
    (pkg_dir / "mjcf" / "scene.xml").write_bytes(mjcf_bytes)

    glb_bytes = b"glb-placeholder"
    (pkg_dir / "visual" / "visual.glb").write_bytes(glb_bytes)
    tex_bytes = b"\x89PNG\r\n\x1a\nalbedo"
    (pkg_dir / "textures" / "albedo.png").write_bytes(tex_bytes)
    prev_bytes = b"\x89PNG\r\n\x1a\nfront"
    (pkg_dir / "previews" / "front.png").write_bytes(prev_bytes)

    raw_map = {
        "collisions/hull_00.obj": ("obj", h0_bytes),
        "collisions/hull_01.obj": ("obj", h1_bytes),
        "mjcf/scene.xml": ("mjcf", mjcf_bytes),
        "previews/front.png": ("png", prev_bytes),
        "textures/albedo.png": ("png", tex_bytes),
        "urdf/asset.urdf": ("urdf", urdf_bytes),
        "usd/asset.usda": ("usda", usd_bytes),
        "visual/visual.glb": ("glb", glb_bytes),
        "visual/visual.obj": ("obj", vis_bytes),
    }
    entries = [
        FileEntry(path=rel, format=fmt, size_bytes=len(buf), sha256=_sha256_bytes(buf))
        for rel, (fmt, buf) in sorted(raw_map.items())
    ]

    joints = (
        [
            JointSpec(
                name="drawer_slide",
                joint_type="prismatic",
                parent_link="cabinet_base",
                child_link="drawer_link",
                axis=(0.0, 1.0, 0.0),
                lower_limit=0.0,
                upper_limit=0.22,
            )
        ]
        if is_articulated
        else []
    )

    manifest = Manifest(
        asset_id=asset_id,
        version=version,
        created_at=datetime.now(timezone.utc),
        metadata=AssetMetadata(
            asset_id=asset_id,
            name=asset_id,
            category="articulated_furniture" if is_articulated else "tabletop",
            tags=["harbor_ready"],
            is_articulated=is_articulated,
            bounding_box_m=(0.40, 0.40, 0.50),
            visual_faces=12,
            collision_hulls=2,
        ),
        physics=PhysicsSummary(
            total_mass_kg=4.5 if is_articulated else 0.35,
            center_of_mass=(0.0, 0.0, 0.25),
            inertia_diagonal=(0.02, 0.02, 0.02),
            is_inertia_positive_definite=True,
            material_name="wood",
            density_kg_m3=700.0,
        ),
        joints=joints,
        exports=ExportEntries(
            usd="usd/asset.usda",
            urdf="urdf/asset.urdf",
            mjcf="mjcf/scene.xml",
            visual_glb="visual/visual.glb",
            visual_obj="visual/visual.obj",
            collisions=["collisions/hull_00.obj", "collisions/hull_01.obj"],
            textures=["textures/albedo.png"],
            previews={"front": "previews/front.png"},
        ),
        lineage=LineageInfo(
            source_sha256="1" * 64,
            parent_semver=None,
            config_hash="2" * 64,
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
        quality_grade="S",
        quality_score=98.0,
        before_after_comparison=BeforeAfterComparison(
            coordinate_system=CoordinateComparison(before="Y-up", after="Z-up"),
            visual_faces=FacesComparison(before=12, after=12, reduction_pct=0.0),
            floating_components=FloatingComponentsComparison(before=0, after=0, removed=0),
        ),
        dimensions=QualityDimensions(
            geometry=GeometryDimension(
                status="PASS",
                score=100.0,
                original_faces=12,
                cleaned_faces=12,
                face_reduction_pct=0.0,
                removed_floaters=0,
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
                score=96.0,
                convex_hulls=2,
                total_collision_vertices=16,
                volume_diff_pct=1.2,
                concavity_preserved=True,
            ),
            physics_smoke=PhysicsSmokeDimension(
                status="PASS",
                score=98.0,
                estimated_mass_kg=4.5 if is_articulated else 0.35,
                inertia_positive_definite=True,
                sim_steps=500,
                max_vel_mps=0.15,
                min_z_m=0.0,
                steady_state_drift_m=0.0002,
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


@pytest.fixture()
def isolated_warehouse(tmp_path: Path) -> WarehouseService:
    """构建带独立 SQLite 文件库与本地 CAS 存储池的隔离仓库。"""
    db_file = tmp_path / "harbor_test.db"
    engine = create_db_engine(f"sqlite:///{db_file}")
    init_db(engine)
    store = LocalCASBackend(tmp_path / "cas_store")
    return WarehouseService(engine=engine, store=store)


def test_harbor_repair_task_export_and_real_shell_verifier(
    isolated_warehouse: WarehouseService,
    tmp_path: Path,
) -> None:
    """验证铰链大题逆向破损裂变、Oracle `solve.sh` 与脱库 `test.sh` 子进程真实跑通全流程。"""
    raw_dummy = tmp_path / "raw_scan_source.glb"
    raw_dummy.write_bytes(b"raw-scan-payload")

    pkg_dir = _build_sim_valid_package(tmp_path / "cab_pkg", asset_id="cab_art", is_articulated=True)
    ver = isolated_warehouse.ingest_package(pkg_dir, auto_publish=True, raw_source_path=raw_dummy)
    assert ver.raw_source_sha256 is not None

    unpacked = tmp_path / "unpacked_harbor_task"
    res = export_harbor_repair_task(
        warehouse=isolated_warehouse,
        asset_id="cab_art",
        semver="1.0.0",
        difficulty="HARD",
        reward_mode="dense",
        archetype="ARTICULATED_MANIPULATION",
        client_name="ModelVendor_Alpha",
        exclusivity_scope="PUBLIC_POC",
        output_dir=tmp_path / "deliveries",
        keep_unpacked_dir=unpacked,
    )
    assert res.oracle_preflight_passed is True
    assert res.negative_preflight_score < 1.0
    assert res.oracle_preflight_score == 1.0
    assert (unpacked / "task.toml").is_file()
    assert (unpacked / "instruction.md").is_file()
    assert (unpacked / "environment" / "Dockerfile").is_file()

    # 1. 模拟未修复状态直接跑 tests/test.sh -> 应判定未通过且不崩溃（exit code 0）
    env = dict(os.environ)
    env["PYTHONPATH"] = str(PROJECT_ROOT / "src")
    env["PATH"] = f"{Path(sys.executable).parent}:{env.get('PATH', '')}"
    neg_logs = tmp_path / "logs_neg"
    env_neg = {
        **env,
        "HARBOR_OUTPUT_DIR": str(unpacked / "environment" / "workspace" / "raw"),
        "HARBOR_VERIFIER_LOGS_DIR": str(neg_logs),
    }
    proc_neg = subprocess.run(["bash", str(unpacked / "tests" / "test.sh")], env=env_neg, check=False)
    assert proc_neg.returncode == 0
    neg_reward = float((neg_logs / "reward.txt").read_text(encoding="utf-8").strip())
    neg_detail = json.loads((neg_logs / "reward.json").read_text(encoding="utf-8"))
    assert neg_reward < 1.0
    assert neg_detail["binary_passed"] is False

    # 2. 执行 solution/solve.sh 后再跑 tests/test.sh -> 必须满分 1.0 通过全部五阶里程碑
    agent_out = tmp_path / "agent_solved_out"
    pos_logs = tmp_path / "logs_pos"
    env_pos = {
        **env,
        "HARBOR_OUTPUT_DIR": str(agent_out),
        "HARBOR_VERIFIER_LOGS_DIR": str(pos_logs),
    }
    subprocess.run(["bash", str(unpacked / "solution" / "solve.sh")], env=env_pos, check=True)
    subprocess.run(["bash", str(unpacked / "tests" / "test.sh")], env=env_pos, check=True)
    pos_reward = float((pos_logs / "reward.txt").read_text(encoding="utf-8").strip())
    pos_detail = json.loads((pos_logs / "reward.json").read_text(encoding="utf-8"))
    assert pos_reward == 1.0
    assert pos_detail["binary_passed"] is True
    assert len(pos_detail["milestones"]) == 5


def test_scene_synthesis_task_and_role_based_exclusivity_lock(
    isolated_warehouse: WarehouseService,
    tmp_path: Path,
) -> None:
    """验证多资产空间场景合成大题、悬空跌落物理拦截及 M:N 角色化防撞题独占锁。"""
    cab_dir = _build_sim_valid_package(tmp_path / "cab", asset_id="kitchen_cab", is_articulated=True)
    mug_dir = _build_sim_valid_package(tmp_path / "mug", asset_id="ceramic_mug", is_articulated=False)
    plate_dir = _build_sim_valid_package(tmp_path / "plate", asset_id="dinner_plate", is_articulated=False)
    isolated_warehouse.ingest_package(cab_dir, auto_publish=True)
    isolated_warehouse.ingest_package(mug_dir, auto_publish=True)
    isolated_warehouse.ingest_package(plate_dir, auto_publish=True)

    # 客户 A 买断 kitchen_cab 的单品修复大题为 EXCLUSIVE_EVAL（独占评测）
    export_harbor_repair_task(
        warehouse=isolated_warehouse,
        asset_id="kitchen_cab",
        semver="1.0.0",
        difficulty="MEDIUM",
        reward_mode="binary",
        client_name="Vendor_A_Leaderboard",
        exclusivity_scope="EXCLUSIVE_EVAL",
        output_dir=tmp_path / "dlv",
    )

    # 尝试把同一个 kitchen_cab 作为 RAW_TARGET 核心修复题卖给客户 B（哪怕选不同难度 EASY）-> 必须触发独占拦截！
    with pytest.raises(ExclusivityConflictError):
        export_harbor_repair_task(
            warehouse=isolated_warehouse,
            asset_id="kitchen_cab",
            semver="1.0.0",
            difficulty="EASY",
            client_name="Vendor_B_Competitor",
            exclusivity_scope="PUBLIC_POC",
            output_dir=tmp_path / "dlv",
        )

    # 但将 kitchen_cab 作为多资产场景大题中的通用 SCENE_CATALOG 道具交付给客户 B -> 允许正常通过！
    placements = [
        ScenePlacement(
            instance_id="cab_main",
            asset_ref="kitchen_cab@1.0.0",
            pose_xyz_m=[-0.5, 0.0, 0.0],
            semantic_class="cabinet",
            affordance=["openable"],
        ),
        ScenePlacement(
            instance_id="mug_01",
            asset_ref="ceramic_mug@1.0.0",
            pose_xyz_m=[0.35, 0.0, 0.0],
            semantic_class="mug",
            affordance=["graspable"],
        ),
    ]
    unpacked_scene = tmp_path / "unpacked_scene"
    scene_res = export_harbor_scene_task(
        warehouse=isolated_warehouse,
        scene_id="kitchen_counter_01",
        required_placements=placements,
        distractor_refs=["dinner_plate@1.0.0"],
        client_name="Vendor_B_WorldModel",
        exclusivity_scope="PUBLIC_POC",
        output_dir=tmp_path / "dlv",
        keep_unpacked_dir=unpacked_scene,
    )
    assert scene_res.oracle_preflight_passed is True
    assert len(scene_res.task.asset_links) == 3

    # 验证场景 Verifier 能精准拦截“物体悬空 0.4m 自由跌落”的错误场景
    bad_scene_dir = tmp_path / "bad_floating_scene"
    bad_scene_dir.mkdir(parents=True, exist_ok=True)
    (bad_scene_dir / "scene_manifest.json").write_text(
        json.dumps({"objects": [{"asset_ref": "kitchen_cab@1.0.0"}, {"asset_ref": "ceramic_mug@1.0.0"}]}),
        encoding="utf-8",
    )
    (bad_scene_dir / "scene.usda").write_text('#usda 1.0\n(\n    upAxis = "Z"\n)\n', encoding="utf-8")
    (bad_scene_dir / "scene.xml").write_text(
        '<mujoco model="floating_bug">\n'
        '  <option gravity="0 0 -9.81" timestep="0.002"/>\n'
        "  <worldbody>\n"
        '    <geom type="plane" size="2 2 0.1"/>\n'
        '    <body name="floating_mug" pos="0 0 0.45"><freejoint/><geom type="box" size="0.05 0.05 0.05"/></body>\n'
        "  </worldbody>\n"
        "</mujoco>\n",
        encoding="utf-8",
    )
    rubric = default_scene_rubric(required_assets=["kitchen_cab@1.0.0", "ceramic_mug@1.0.0"])
    bad_eval = evaluate_workspace(bad_scene_dir, rubric=rubric, task_id="hb_scene_kitchen_counter_01_hard")
    assert bad_eval.binary_passed is False
    assert "M3_gravity_settle_under_5mm" in bad_eval.failed_milestones


def test_inbound_rollout_trajectory_scrub_frontier_and_reingest(
    isolated_warehouse: WarehouseService,
    tmp_path: Path,
) -> None:
    """验证失败件转考题、回流 API Key 脱敏、FRONTIER 大题定级、修复件重入仓与随包附赠轨迹闭环。"""
    # 1. 将未入库的失败粗模转为内部 BATCH_FAIL_REAL 待修任务
    broken_raw = tmp_path / "broken_chair.glb"
    broken_raw.write_bytes(b"broken-raw-glb")
    fail_task = export_failed_asset_to_harbor_task(
        warehouse=isolated_warehouse,
        asset_id="broken_chair",
        raw_input_path=broken_raw,
        output_tasks_root=tmp_path / "internal_harbor_queue",
        blocking_codes=["PHYSICS_GROUND_PENETRATION", "COL_CONCAVITY_LOST"],
    )
    assert fail_task.source_origin == "BATCH_FAIL_REAL"

    # 2. 先入库一个干净资产并导出大题（Oracle Verified = True）
    clean_pkg = _build_sim_valid_package(tmp_path / "kettle_clean", asset_id="electric_kettle", is_articulated=False)
    isolated_warehouse.ingest_package(clean_pkg, auto_publish=True)
    exported = export_harbor_repair_task(
        warehouse=isolated_warehouse,
        asset_id="electric_kettle",
        semver="1.0.0",
        difficulty="HARD",
        output_dir=tmp_path / "dlv",
    )
    tid = exported.task.task_id

    # 3. 构造 4 个模拟 Harbor Trial（1 个通过 22 步含敏感 Key 轨迹 + 修复包，3 个挂在 M3 里程碑 18 步 -> 通过率 25%）
    jobs_root = tmp_path / "harbor_jobs_batch"
    pass_trial = jobs_root / f"{tid}__claude-sonnet"
    (pass_trial / "logs" / "verifier").mkdir(parents=True, exist_ok=True)
    (pass_trial / "logs" / "agent").mkdir(parents=True, exist_ok=True)
    (pass_trial / "logs" / "verifier" / "reward.json").write_text(
        json.dumps({"task_id": tid, "reward_scalar": 1.0, "binary_passed": True, "failed_milestones": []}),
        encoding="utf-8",
    )
    traj_lines = [
        json.dumps({"step": i, "cmd": f"bpy_fix --step {i}", "env_leak": "sk-secretApiKey1234567890abcdef"})
        for i in range(22)
    ]
    (pass_trial / "logs" / "agent" / "trajectory.atif.jsonl").write_text("\n".join(traj_lines) + "\n", encoding="utf-8")
    _build_sim_valid_package(
        pass_trial / "workspace" / "output",
        asset_id="repaired_chair_from_agent",
        version="1.0.0",
        is_articulated=False,
    )

    for idx, model_tag in enumerate(["gpt-4o", "qwen-max", "deepseek-v3"]):
        fail_t = jobs_root / f"{tid}__{model_tag}_{idx}"
        (fail_t / "logs" / "verifier").mkdir(parents=True, exist_ok=True)
        (fail_t / "logs" / "agent").mkdir(parents=True, exist_ok=True)
        (fail_t / "logs" / "verifier" / "reward.json").write_text(
            json.dumps(
                {
                    "task_id": tid,
                    "reward_scalar": 0.45,
                    "binary_passed": False,
                    "failed_milestones": ["M3_concave_collision"],
                }
            ),
            encoding="utf-8",
        )
        (fail_t / "logs" / "agent" / "traj.jsonl").write_text(
            "\n".join(json.dumps({"step": s}) for s in range(18)) + "\n",
            encoding="utf-8",
        )

    summary = ingest_harbor_rollout_runs(
        warehouse=isolated_warehouse,
        jobs_dir=jobs_root,
        run_purpose="MODEL_PROFILING",
        reingest_repaired_assets=True,
    )
    assert summary.recorded_runs == 4
    assert summary.archived_trajectories == 4
    assert "repaired_chair_from_agent@1.0.0" in summary.reingested_assets
    assert tid in summary.frontier_certified_tasks

    # 校验存入 CAS 的轨迹已彻底擦除明文 sk-... 密钥
    saved_sha = next(r.trajectory_sha256 for r in summary.runs if r.passed and r.trajectory_sha256)
    scrubbed_content = isolated_warehouse.store.get_blob(saved_sha).decode("utf-8")
    assert "sk-secretApiKey" not in scrubbed_content
    assert "[REDACTED_API_KEY]" in scrubbed_content

    # 4. 再次向客户导出该 FRONTIER 大题并开启 include_trajectories=True -> 自动随包附赠该黄金轨迹！
    unpacked_with_traj = tmp_path / "unpacked_with_sft"
    res_with_traj = export_harbor_repair_task(
        warehouse=isolated_warehouse,
        asset_id="electric_kettle",
        semver="1.0.0",
        difficulty="HARD",
        include_trajectories=True,
        client_name="Vendor_SFT_Buyer",
        output_dir=tmp_path / "dlv2",
        keep_unpacked_dir=unpacked_with_traj,
    )
    assert res_with_traj.bundled_trajectory_count == 1
    assert len(list((unpacked_with_traj / "sft_trajectories").glob("*.atif.jsonl"))) == 1


def test_fastapi_harbor_endpoints_and_alembic_migration(
    isolated_warehouse: WarehouseService,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 FastAPI Harbor REST 接口、409 防撞题状态码及 Alembic `0002` 正反向迁移。"""
    pkg = _build_sim_valid_package(tmp_path / "api_mug", asset_id="api_mug", is_articulated=False)
    isolated_warehouse.ingest_package(pkg, auto_publish=True)

    app = create_app(warehouse=isolated_warehouse)
    client = TestClient(app)

    prof_resp = client.get("/api/harbor/profiles")
    assert prof_resp.status_code == 200
    assert len(prof_resp.json()) >= 3

    exp_resp = client.post(
        "/api/harbor/export-repair",
        json={
            "asset_id": "api_mug",
            "semver": "1.0.0",
            "difficulty": "EASY",
            "reward_mode": "dense",
            "client_name": "Exclusive_Client_One",
            "exclusivity_scope": "EXCLUSIVE_TRAIN",
        },
    )
    assert exp_resp.status_code == 200
    sample_id = exp_resp.json()["sample"]["sample_id"]

    # 下载生成的 Harbor .tar.gz
    dl_resp = client.get(f"/api/samples/{sample_id}/download")
    assert dl_resp.status_code == 200
    assert len(dl_resp.content) > 100

    # 另一家客户请求同一母本核心修复题 -> 返回 HTTP 409 Conflict
    conflict_resp = client.post(
        "/api/harbor/export-repair",
        json={
            "asset_id": "api_mug",
            "semver": "1.0.0",
            "difficulty": "MEDIUM",
            "client_name": "Another_Vendor",
            "exclusivity_scope": "PUBLIC_POC",
        },
    )
    assert conflict_resp.status_code == 409

    tasks_resp = client.get("/api/harbor/tasks")
    assert tasks_resp.status_code == 200
    assert len(tasks_resp.json()) == 1

    # 验证 Alembic 从空库 upgrade head (0001 -> 0002) 与 downgrade (0002 -> 0001)
    mig_db = tmp_path / "alembic_verify.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{mig_db}")
    alembic_cfg = AlembicConfig(str(PROJECT_ROOT / "alembic.ini"))
    command.upgrade(alembic_cfg, "head")
    command.downgrade(alembic_cfg, "20261130_0001")
    command.upgrade(alembic_cfg, "head")
