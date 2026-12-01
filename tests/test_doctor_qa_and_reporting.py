"""
模块名称：tests/test_doctor_qa_and_reporting.py

功能概述：
    - 覆盖 Phase 5（Compatibility Doctor、Gate A/B/C 三重门禁、Manifest/Schema/质量报告引擎与全链路编排）
    - 包含坏包拦截回归测试：大小写失配与零质量自动修复、篡改 DELIVERY_README.md 哈希被 Gate C 拦截、无地面掉落被 Gate B 拦截，以及完整端到端实机验证

对外接口清单 (Public Interfaces)：
    - 测试套件函数 `test_*`（由 pytest 自动收集执行）

独立运行方式 (Standalone Execution)：
    pytest tests/test_doctor_qa_and_reporting.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import jsonschema
import pytest

from simdeliver.config import get_settings
from simdeliver.doctor import diagnose_and_fix
from simdeliver.pipeline import run_production_pipeline
from simdeliver.qa_gate import run_gate_b_mujoco_smoke, verify_gate_c_doc_parity
from simdeliver.sim_export.models import (
    CollisionDecompositionResult,
    CollisionHullInfo,
    InertiaProperties,
    RigidPartExport,
    SimExportResult,
)

_SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from generate_demo_assets import generate_all_demo_assets  # noqa: E402

_HAS_BLENDER = Path(get_settings().blender_bin).is_file()


def test_doctor_diagnose_and_auto_fix_paths_and_physics(tmp_path: Path) -> None:
    """验证 Compatibility Doctor 能自动修复大小写失配、宿主机绝对路径与零质量/零惯量。"""
    tex_dir = tmp_path / "textures"
    vis_dir = tmp_path / "visual"
    urdf_dir = tmp_path / "urdf"
    tex_dir.mkdir(parents=True)
    vis_dir.mkdir(parents=True)
    urdf_dir.mkdir(parents=True)

    (tex_dir / "wood.png").write_bytes(b"png")
    (vis_dir / "visual.obj").write_text("v 0 0 0\n", encoding="utf-8")

    mtl_path = vis_dir / "visual.mtl"
    mtl_path.write_text(
        "newmtl m1\n"
        "map_Kd ../textures/Wood.png\n"
        "map_Bump /Users/alice/Desktop/wood.png\n",
        encoding="utf-8",
    )

    urdf_path = urdf_dir / "bad.urdf"
    urdf_path.write_text(
        '<robot name="bad">'
        '<link name="base">'
        '<inertial><mass value="0.0"/><inertia ixx="0.0" ixy="0" ixz="0" iyy="0.001" iyz="0" izz="0.001"/></inertial>'
        '<visual><geometry><mesh filename="../visual/Visual.obj"/></geometry></visual>'
        "</link></robot>",
        encoding="utf-8",
    )

    report = diagnose_and_fix(tmp_path, auto_fix=True)
    assert report.issues_found == 5
    assert report.issues_fixed == 5
    assert report.is_healthy is True

    # 复检应零问题
    recheck = diagnose_and_fix(tmp_path, auto_fix=False)
    assert recheck.issues_found == 0
    assert recheck.is_healthy is True


def test_gate_c_catches_tampered_readme_sha256(tmp_path: Path) -> None:
    """坏包回归：DELIVERY_README.md 中声明的 SHA256 与实物不符时必须被 Gate C 阻断。"""
    (tmp_path / "mjcf").mkdir()
    scene = tmp_path / "mjcf" / "scene.xml"
    scene.write_text("<mujoco/>", encoding="utf-8")

    readme = tmp_path / "DELIVERY_README.md"
    readme.write_text(
        "# 资产规格\n## 坐标系\n## Python 加载\n"
        '```python\n"mjcf/scene.xml"\n```\n'
        "## SHA256 核对表\n"
        "| 相对路径 | 格式 | 字节大小 | SHA256 |\n"
        "| :--- | :--- | ---: | :--- |\n"
        f"| `mjcf/scene.xml` | `xml` | {scene.stat().st_size} | `{'0' * 64}` |\n",
        encoding="utf-8",
    )

    dim, issues = verify_gate_c_doc_parity(tmp_path, readme)
    assert dim.status == "FAIL"
    assert dim.hash_mismatches == 1
    assert any(i.code == "DOC_HASH_OR_SIZE_MISMATCH" and i.severity == "BLOCKING" for i in issues)


def test_gate_b_catches_ground_penetration_in_mujoco(tmp_path: Path) -> None:
    """坏包回归：无地面支撑导致自由落体穿地时，Gate B 必须拦截并报 PHYSICS_GROUND_PENETRATION。"""
    mjcf = tmp_path / "falling.xml"
    mjcf.write_text(
        '<mujoco model="fall">'
        '<option timestep="0.002" gravity="0 0 -9.81"/>'
        "<worldbody>"
        '<body name="ball" pos="0 0 0.0">'
        "<freejoint/>"
        '<inertial pos="0 0 0" mass="1.0" diaginertia="0.01 0.01 0.01"/>'
        '<geom type="sphere" size="0.05"/>'
        "</body>"
        "</worldbody></mujoco>",
        encoding="utf-8",
    )
    dummy_sim = SimExportResult(
        asset_id="fall",
        output_dir=str(tmp_path),
        is_articulated=False,
        total_mass_kg=1.0,
        total_convex_hulls=1,
        total_collision_vertices=8,
        volume_diff_pct=0.0,
        usd_path=str(tmp_path / "a.usda"),
        urdf_path=str(tmp_path / "a.urdf"),
        mjcf_path=str(mjcf),
        parts=[
            RigidPartExport(
                part_name="ball",
                visual_obj_rel="v.obj",
                visual_glb_rel="v.glb",
                collision=CollisionDecompositionResult(
                    hull_count=1,
                    total_collision_vertices=8,
                    total_collision_faces=12,
                    visual_volume_m3=0.001,
                    collision_volume_m3=0.001,
                    volume_diff_pct=0.0,
                    hulls=[
                        CollisionHullInfo(
                            hull_name="h0",
                            obj_rel_path="c/h0.obj",
                            vertex_count=8,
                            face_count=12,
                            volume_m3=0.001,
                        )
                    ],
                ),
                inertia=InertiaProperties(
                    mass_kg=1.0,
                    center_of_mass_m=[0.0, 0.0, 0.0],
                    inertia_tensor_kg_m2=[0.01, 0.01, 0.01, 0.0, 0.0, 0.0],
                    diagonal_inertia_kg_m2=[0.01, 0.01, 0.01],
                    is_positive_definite=True,
                ),
            )
        ],
    )

    dim, issues = run_gate_b_mujoco_smoke(mjcf, dummy_sim)
    assert dim.status == "FAIL"
    assert dim.min_z_m < -0.02
    assert any(i.code == "PHYSICS_GROUND_PENETRATION" for i in issues)


@pytest.mark.skipif(not _HAS_BLENDER, reason="本机未安装 Blender，跳过全链路端到端实机测试")
def test_live_full_engine_a_pipeline_mug_end_to_end(tmp_path: Path) -> None:
    """全链路实机端到端测试：马克杯 Step 1→5 产出 PASS 质量报告、Manifest 与 JSON Schema 自校验通过。"""
    demo_dir = tmp_path / "demo"
    out_dir = tmp_path / "delivery_mug"
    generate_all_demo_assets(demo_dir)

    res = run_production_pipeline(
        input_path=demo_dir / "mug_raw.glb",
        output_dir=out_dir,
        asset_id="mug_ceramic_001",
        version="1.0.0",
        category="tabletop",
        material="ceramic",
        target_faces=5000,
        skip_render=False,
    )

    assert res.overall_status == "PASS"
    assert res.quality_grade in {"S", "A"}
    assert res.quality_score >= 90.0
    assert Path(res.manifest_path).is_file()
    assert Path(res.readme_path).is_file()
    assert Path(res.quality_json_path).is_file()
    assert Path(res.quality_md_path).is_file()
    assert Path(res.quality_html_path).is_file()

    # 校验随包导出的 JSON Schema 能 100% 校验 manifest.json 与 quality_report.json
    manifest_schema = json.loads((out_dir / "schemas" / "manifest.schema.json").read_text(encoding="utf-8"))
    manifest_data = json.loads(Path(res.manifest_path).read_text(encoding="utf-8"))
    jsonschema.validate(instance=manifest_data, schema=manifest_schema)

    qr_schema = json.loads((out_dir / "schemas" / "quality_report.schema.json").read_text(encoding="utf-8"))
    qr_data = json.loads(Path(res.quality_json_path).read_text(encoding="utf-8"))
    jsonschema.validate(instance=qr_data, schema=qr_schema)
    assert qr_data["dimensions"]["doc_parity"]["hash_mismatches"] == 0
    assert qr_data["dimensions"]["physics_smoke"]["status"] == "PASS"


def test_gate_b_rejects_frozen_joint(tmp_path: Path) -> None:
    """坏包回归：关节卡死（无法产生有效行程）必须在 Gate B 被判 FAIL 并输出 PHYSICS_JOINT_FROZEN。"""
    mjcf = tmp_path / "frozen.xml"
    mjcf.write_text(
        """<mujoco model="frozen">
  <worldbody>
    <geom name="ground" type="plane" size="2 2 0.1" />
    <body name="base" pos="0 0 0.2">
      <geom type="box" size="0.1 0.1 0.1" mass="1.0" />
      <body name="door" pos="0.1 0 0">
        <joint name="hinge_j" type="hinge" axis="0 0 1" range="0 1.57" damping="50000" />
        <geom type="box" size="0.05 0.05 0.05" mass="0.5" />
      </body>
    </body>
  </worldbody>
  <actuator>
    <position name="act_hinge" joint="hinge_j" kp="1.0" ctrlrange="0 1.57" />
  </actuator>
</mujoco>
""",
        encoding="utf-8",
    )
    dummy_sim = SimExportResult(
        asset_id="frozen",
        output_dir=str(tmp_path),
        is_articulated=True,
        total_mass_kg=1.5,
        total_convex_hulls=1,
        total_collision_vertices=8,
        volume_diff_pct=0.0,
        usd_path=str(tmp_path / "a.usda"),
        urdf_path=str(tmp_path / "a.urdf"),
        mjcf_path=str(mjcf),
        parts=[
            RigidPartExport(
                part_name="base",
                material="default",
                visual_obj_rel="v/v.obj",
                visual_glb_rel="v/v.glb",
                collision=CollisionDecompositionResult(
                    hull_count=1,
                    total_collision_vertices=8,
                    total_collision_faces=12,
                    visual_volume_m3=0.001,
                    collision_volume_m3=0.001,
                    volume_diff_pct=0.0,
                    hulls=[
                        CollisionHullInfo(
                            hull_name="h0",
                            obj_rel_path="c/h0.obj",
                            vertex_count=8,
                            face_count=12,
                            volume_m3=0.001,
                        )
                    ],
                ),
                inertia=InertiaProperties(
                    mass_kg=1.5,
                    center_of_mass_m=[0.0, 0.0, 0.0],
                    inertia_tensor_kg_m2=[0.01, 0.01, 0.01, 0.0, 0.0, 0.0],
                    diagonal_inertia_kg_m2=[0.01, 0.01, 0.01],
                    is_positive_definite=True,
                ),
            )
        ],
    )
    dim, issues = run_gate_b_mujoco_smoke(mjcf, dummy_sim)
    assert dim.status == "FAIL"
    assert any(i.code == "PHYSICS_JOINT_FROZEN" for i in issues)


def test_doctor_detects_inertia_triangle_inequality_and_usd_errors(tmp_path: Path) -> None:
    """坏包回归：Doctor 拦截违反三角不等式的惯量、USD 断链贴图及 UsdValidation 违规。"""
    from pxr import Gf, Sdf, Usd, UsdGeom, UsdPhysics, UsdShade

    urdf_dir = tmp_path / "urdf"
    urdf_dir.mkdir()
    (urdf_dir / "bad.urdf").write_text(
        """<robot name="bad">
  <link name="base">
    <inertial>
      <mass value="1.0" />
      <inertia ixx="0.001" iyy="0.001" izz="0.01" ixy="0" ixz="0" iyz="0" />
    </inertial>
  </link>
</robot>
""",
        encoding="utf-8",
    )

    usd_dir = tmp_path / "usd"
    usd_dir.mkdir()
    bad_usd = usd_dir / "bad.usda"
    stage = Usd.Stage.CreateNew(str(bad_usd))
    root = UsdGeom.Xform.Define(stage, "/bad")
    stage.SetDefaultPrim(root.GetPrim())
    mass_api = UsdPhysics.MassAPI.Apply(root.GetPrim())
    mass_api.CreateDiagonalInertiaAttr(Gf.Vec3f(0.01, 0.01, 0.01))
    # 故意不写 PrincipalAxes 且绑定不存在的贴图路径
    tex = UsdShade.Shader.Define(stage, "/bad/Tex")
    tex.CreateIdAttr("UsdUVTexture")
    tex.CreateInput("file", Sdf.ValueTypeNames.Asset).Set("../textures/missing_tex.png")
    stage.GetRootLayer().Save()

    diag = diagnose_and_fix(tmp_path, auto_fix=False)
    codes = {i.code for i in diag.issues}
    assert "NON_POSITIVE_INERTIA" in codes
    assert "MISSING_TEXTURE_FILE" in codes
    assert "USD_COMPLIANCE_ERROR" in codes

    fixed = diagnose_and_fix(tmp_path, auto_fix=True)
    # 惯量应被自动修复，但缺失贴图与 UsdValidation 错误仍不可自动修复
    inertia_issues = [i for i in fixed.issues if i.code == "NON_POSITIVE_INERTIA"]
    assert inertia_issues and all(i.fixed for i in inertia_issues)
    assert not fixed.is_healthy
