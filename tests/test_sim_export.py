"""
模块名称：tests/test_sim_export.py

功能概述：
    - 覆盖 Phase 4（Step 3 `sim_export`：CoACD 凹面凸分解、正定惯量计算与 OpenUSD / URDF / MJCF 同步导出）的测试
    - 验证凹腔凸分解数量与体积误差、惯量张量正定性、USD Physics API 属性、URDF XML 结构及 MuJoCo 实机加载推演

对外接口清单 (Public Interfaces)：
    - 测试套件函数 `test_*`（由 pytest 自动收集执行）

独立运行方式 (Standalone Execution)：
    pytest tests/test_sim_export.py
"""

from __future__ import annotations

import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import mujoco
import numpy as np
import pytest
import trimesh
from pxr import Usd, UsdGeom, UsdPhysics

from simdeliver.blender_ops import BlenderStandardizeResult, standardize_from_ingest
from simdeliver.config import get_settings
from simdeliver.ingest import ingest_asset
from simdeliver.sim_export import (
    compute_inertia_properties,
    decompose_convex_hulls,
    run_sim_export,
)

_SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from generate_demo_assets import (  # noqa: E402
    build_mm_storage_box_mesh,
    generate_all_demo_assets,
)

_HAS_BLENDER = Path(get_settings().blender_bin).is_file()


def test_coacd_decomposition_and_positive_definite_inertia(tmp_path: Path) -> None:
    """验证 CoACD 对凹腔储物盒产出多凸包，且惯量张量严格正定。"""
    box_mm = build_mm_storage_box_mesh()
    box_m = box_mm.copy()
    box_m.apply_scale(0.001)

    col_res, hulls = decompose_convex_hulls(
        mesh=box_m,
        collisions_dir=tmp_path / "collisions",
        stage_dir=tmp_path,
        prefix="box_hull",
        threshold=0.05,
        max_convex_hull=32,
        resolution=1000,
    )
    assert 2 <= col_res.hull_count <= 32
    assert col_res.volume_diff_pct < 45.0
    for hull in col_res.hulls:
        assert (tmp_path / hull.obj_rel_path).is_file()

    inertia = compute_inertia_properties(hulls, density_kg_m3=1050.0)
    assert inertia.mass_kg > 0.01
    assert inertia.is_positive_definite is True

    ixx, iyy, izz, ixy, ixz, iyz = inertia.inertia_tensor_kg_m2
    mat = np.array([[ixx, ixy, ixz], [ixy, iyy, iyz], [ixz, iyz, izz]])
    eigvals = np.linalg.eigvalsh(mat)
    assert np.all(eigvals > 0.0)


def test_run_sim_export_single_rigid_body_loads_in_usd_urdf_mujoco(tmp_path: Path) -> None:
    """验证单品刚体导出 OpenUSD (.usda)、URDF (.urdf) 与 MuJoCo (scene.xml) 均可直接加载推演。"""
    stage_dir = tmp_path / "stage_box"
    vis_dir = stage_dir / "visual"
    vis_dir.mkdir(parents=True)

    box_m = build_mm_storage_box_mesh()
    box_m.apply_scale(0.001)
    box_m.apply_translation([0.0, 0.0, -float(box_m.bounds[0][2])])
    vis_obj = vis_dir / "visual.obj"
    vis_glb = vis_dir / "visual.glb"
    box_m.export(vis_obj)
    box_m.export(vis_glb)

    fake_blender = BlenderStandardizeResult(
        input_path=str(vis_obj),
        output_dir=str(stage_dir),
        after_vertices=int(len(box_m.vertices)),
        after_faces=int(len(box_m.faces)),
        removed_floaters=0,
        z_min_offset_m=0.0,
        extents_m=[round(float(v), 6) for v in box_m.extents],
        visual_glb=str(vis_glb),
        visual_obj=str(vis_obj),
    )

    sim_res = run_sim_export(
        asset_id="storage_box_001",
        stage_dir=stage_dir,
        blender_result=fake_blender,
        default_material="plastic",
        coacd_resolution=1000,
    )

    # 1. 校验 OpenUSD
    stage = Usd.Stage.Open(sim_res.usd_path)
    assert stage is not None
    assert UsdGeom.GetStageUpAxis(stage) == UsdGeom.Tokens.z
    assert UsdGeom.GetStageMetersPerUnit(stage) == pytest.approx(1.0)
    part_prim = stage.GetPrimAtPath("/storage_box_001/storage_box_001")
    assert part_prim.HasAPI(UsdPhysics.RigidBodyAPI)
    assert part_prim.HasAPI(UsdPhysics.MassAPI)

    # 2. 校验 URDF XML
    urdf_root = ET.parse(sim_res.urdf_path).getroot()
    assert urdf_root.tag == "robot"
    assert urdf_root.attrib["name"] == "storage_box_001"
    link_el = urdf_root.find("link")
    assert link_el is not None
    assert len(link_el.findall("collision")) == sim_res.total_convex_hulls

    # 3. 校验 MuJoCo 加载与 100 步推演无 NaN
    mj_model = mujoco.MjModel.from_xml_path(sim_res.mjcf_path)
    mj_data = mujoco.MjData(mj_model)
    for _ in range(100):
        mujoco.mj_step(mj_model, mj_data)
    assert np.all(np.isfinite(mj_data.qpos))
    assert np.all(np.isfinite(mj_data.qvel))


@pytest.mark.skipif(not _HAS_BLENDER, reason="本机未安装 Blender，跳过端到端实机测试")
def test_live_end_to_end_articulated_cabinet_sim_export(tmp_path: Path) -> None:
    """实机端到端测试：分体铰链门小柜子从 Step 1→3 产出带铰链关节的 USD/URDF/MJCF。"""
    demo_dir = tmp_path / "demo"
    stage_dir = tmp_path / "stage_cabinet"
    generate_all_demo_assets(demo_dir)

    baseline = ingest_asset(demo_dir / "articulated_cabinet" / "assembly.yaml")
    blender_res = standardize_from_ingest(baseline, stage_dir, target_faces=5000, skip_render=True)
    sim_res = run_sim_export(
        asset_id=baseline.asset_id,
        stage_dir=stage_dir,
        blender_result=blender_res,
        baseline=baseline,
        coacd_resolution=1000,
    )

    assert sim_res.is_articulated is True
    assert len(sim_res.parts) == 2

    # 校验 USD ArticulationRootAPI 与 RevoluteJoint
    stage = Usd.Stage.Open(sim_res.usd_path)
    root_prim = stage.GetPrimAtPath("/cabinet_001")
    assert root_prim.HasAPI(UsdPhysics.ArticulationRootAPI)
    joint_prim = stage.GetPrimAtPath("/cabinet_001/joints/door_hinge")
    assert joint_prim.IsA(UsdPhysics.RevoluteJoint)

    # 校验 URDF 关节
    urdf_root = ET.parse(sim_res.urdf_path).getroot()
    joint_el = urdf_root.find("joint")
    assert joint_el is not None
    assert joint_el.attrib["name"] == "door_hinge"
    assert joint_el.attrib["type"] == "revolute"

    # 校验 MuJoCo 加载铰链与位置驱动器
    mj_model = mujoco.MjModel.from_xml_path(sim_res.mjcf_path)
    assert mj_model.njnt == 1
    assert mj_model.nu == 1
    mj_data = mujoco.MjData(mj_model)
    mj_data.ctrl[0] = 0.8
    for _ in range(250):
        mujoco.mj_step(mj_model, mj_data)
    assert mj_data.qpos[0] > 0.1
