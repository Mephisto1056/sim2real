"""
模块名称：src/simdeliver/sim_export/exporters.py

功能概述：
    - 将标准化视觉网格、CoACD 碰撞凸包组、质量惯量及关节拓扑同步导出为三大具身仿真格式：
      1. OpenUSD (`.usda`, 含 `UsdPhysics` RigidBody / Mass / Collision / Joint API)
      2. URDF (`.urdf`, 含 link inertial / 多凸包 collision / joint limits)
      3. MJCF (`scene.xml`, 含地面平面、视觉/碰撞分层与可驱动关节，可直接供 MuJoCo 冒烟测试)

对外接口清单 (Public Interfaces)：
    - Func `export_openusd(...) -> Path`: 导出 Z-up 米制 OpenUSD `.usda` 资产
    - Func `export_urdf(...) -> Path`: 导出标准 URDF 机器人/可动资产描述文件
    - Func `export_mjcf(...) -> Path`: 导出 MuJoCo `scene.xml` 仿真场景文件

独立运行方式 (Standalone Execution)：
    纯库模块，通过 import 调用。
"""

from __future__ import annotations

import logging
import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import trimesh
from pxr import Gf, Sdf, Usd, UsdGeom, UsdPhysics, UsdShade

from simdeliver.ingest.models import AssemblyJointSpec
from simdeliver.sim_export.models import RigidPartExport, SimExportError

__all__ = [
    "export_openusd",
    "export_urdf",
    "export_mjcf",
]

logger = logging.getLogger(__name__)


def export_openusd(
    asset_id: str,
    parts: list[RigidPartExport],
    joints: list[AssemblyJointSpec],
    stage_dir: Path,
    usd_path: Path,
    export_usdc: bool = True,
) -> Path:
    """导出包含 `UsdPhysics` 刚体、质量惯量、物理材质、UV 贴图与凸包碰撞层的 OpenUSD (`.usda`/`.usdc`) 文件。

    说明：USD Stage 统一设定为 `Z-up`、`metersPerUnit = 1.0`；`UsdPhysics.RevoluteJoint`
    的角度限位单位为度（deg），因此需将内部弧度限位乘以 `180/π` 转换。

    Args:
        asset_id: 资产唯一标识。
        parts: 刚体部件导出列表。
        joints: 可动关节列表（单品为空）。
        stage_dir: 资产输出根目录，用于解析相对网格与贴图路径。
        usd_path: 目标 `.usda` 输出路径。
        export_usdc: 是否同步导出二进制 `.usdc` 文件（默认 `True`）。

    Returns:
        Path: 已保存的 `.usda` 文件路径。
    """
    usd_path.parent.mkdir(parents=True, exist_ok=True)
    if usd_path.exists():
        usd_path.unlink()

    stage = Usd.Stage.CreateNew(str(usd_path))
    UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.z)
    UsdGeom.SetStageMetersPerUnit(stage, 1.0)

    root_name = _sanitize_usd_ident(asset_id)
    root_xform = UsdGeom.Xform.Define(stage, f"/{root_name}")
    stage.SetDefaultPrim(root_xform.GetPrim())

    if joints:
        UsdPhysics.ArticulationRootAPI.Apply(root_xform.GetPrim())

    # 定义共享 Looks 作用域、物理材质（静/动摩擦与弹性）及漫反射贴图着色器
    UsdGeom.Scope.Define(stage, f"/{root_name}/Looks")
    phys_mat = UsdShade.Material.Define(stage, f"/{root_name}/Looks/PhysicsMaterial")
    phys_mat_api = UsdPhysics.MaterialAPI.Apply(phys_mat.GetPrim())
    phys_mat_api.CreateStaticFrictionAttr(0.6)
    phys_mat_api.CreateDynamicFrictionAttr(0.5)
    phys_mat_api.CreateRestitutionAttr(0.05)

    rel_prefix = _relative_prefix(usd_path.parent, stage_dir)
    diffuse_tex_name = _select_diffuse_texture(stage_dir / "textures")
    tex_rel_path = f"{rel_prefix}textures/{diffuse_tex_name}" if diffuse_tex_name else None

    part_prim_paths: dict[str, str] = {}
    for part in parts:
        safe_part = _sanitize_usd_ident(part.part_name)
        part_path = f"/{root_name}/{safe_part}"
        part_prim_paths[part.part_name] = part_path
        part_xform = UsdGeom.Xform.Define(stage, part_path)
        part_prim = part_xform.GetPrim()

        rigid_api = UsdPhysics.RigidBodyAPI.Apply(part_prim)
        if part.fixed and joints:
            rigid_api.CreateKinematicEnabledAttr(True)

        mass_api = UsdPhysics.MassAPI.Apply(part_prim)
        mass_api.CreateMassAttr(float(part.inertia.mass_kg))
        com = part.inertia.center_of_mass_m
        mass_api.CreateCenterOfMassAttr(Gf.Vec3f(float(com[0]), float(com[1]), float(com[2])))
        diag = part.inertia.diagonal_inertia_kg_m2
        mass_api.CreateDiagonalInertiaAttr(Gf.Vec3f(float(diag[0]), float(diag[1]), float(diag[2])))
        # UsdPhysics RigidBodyChecker 要求 diagonalInertia 与 principalAxes 成对声明
        mass_api.CreatePrincipalAxesAttr(Gf.Quatf(1.0, 0.0, 0.0, 0.0))

        # 写入视觉网格（含 primvars:st UV）并绑定 UsdPreviewSurface 材质
        vis_mesh = _load_mesh_for_export(stage_dir / part.visual_obj_rel)
        vis_prim = UsdGeom.Mesh.Define(stage, f"{part_path}/visual")
        _populate_usd_mesh(vis_prim, vis_mesh, include_uv=True)
        vis_mat = _create_usd_preview_material(
            stage,
            f"/{root_name}/Looks/{safe_part}_Mat",
            tex_rel_path=tex_rel_path,
        )
        UsdShade.MaterialBindingAPI.Apply(vis_prim.GetPrim()).Bind(vis_mat)

        # 写入 CoACD 凸包碰撞体并绑定 MeshCollisionAPI (convexHull) 与 PhysicsMaterial
        UsdGeom.Scope.Define(stage, f"{part_path}/collisions")
        for hull in part.collision.hulls:
            safe_hull = _sanitize_usd_ident(hull.hull_name)
            hull_mesh = _load_mesh_for_export(stage_dir / hull.obj_rel_path)
            col_prim = UsdGeom.Mesh.Define(stage, f"{part_path}/collisions/{safe_hull}")
            col_prim.CreatePurposeAttr(UsdGeom.Tokens.guide)
            _populate_usd_mesh(col_prim, hull_mesh, include_uv=False)
            UsdPhysics.CollisionAPI.Apply(col_prim.GetPrim())
            mesh_col_api = UsdPhysics.MeshCollisionAPI.Apply(col_prim.GetPrim())
            mesh_col_api.CreateApproximationAttr("convexHull")
            UsdShade.MaterialBindingAPI.Apply(col_prim.GetPrim()).Bind(
                phys_mat, materialPurpose="physics"
            )

    if joints:
        UsdGeom.Scope.Define(stage, f"/{root_name}/joints")
        for joint in joints:
            safe_joint = _sanitize_usd_ident(joint.name)
            joint_path = f"/{root_name}/joints/{safe_joint}"
            parent_prim = part_prim_paths.get(joint.parent)
            child_prim = part_prim_paths.get(joint.child)
            if not parent_prim or not child_prim:
                raise SimExportError(f"关节 {joint.name} 引用了未知部件: {joint.parent} -> {joint.child}")

            axis_token, axis_sign = _dominant_axis_with_sign(joint.axis)
            low_lim, high_lim = float(joint.limits[0]), float(joint.limits[1])
            if axis_sign < 0:
                # USD Joint axis 仅支持正轴 X/Y/Z，负向轴需对调并取反上下限以保持运动方向一致
                low_lim, high_lim = -high_lim, -low_lim
            origin_vec = Gf.Vec3f(float(joint.origin[0]), float(joint.origin[1]), float(joint.origin[2]))

            if joint.joint_type == "revolute":
                usd_joint = UsdPhysics.RevoluteJoint.Define(stage, joint_path)
                usd_joint.CreateAxisAttr(axis_token)
                # USD RevoluteJoint 限位单位为度 (deg)，内部配置为弧度 (rad)
                usd_joint.CreateLowerLimitAttr(math.degrees(low_lim))
                usd_joint.CreateUpperLimitAttr(math.degrees(high_lim))
            else:
                usd_joint = UsdPhysics.PrismaticJoint.Define(stage, joint_path)
                usd_joint.CreateAxisAttr(axis_token)
                usd_joint.CreateLowerLimitAttr(low_lim)
                usd_joint.CreateUpperLimitAttr(high_lim)

            usd_joint.CreateBody0Rel().SetTargets([parent_prim])
            usd_joint.CreateBody1Rel().SetTargets([child_prim])
            usd_joint.CreateLocalPos0Attr(origin_vec)
            usd_joint.CreateLocalPos1Attr(origin_vec)

    stage.GetRootLayer().Save()
    if export_usdc and usd_path.suffix.lower() == ".usda":
        usdc_path = usd_path.with_suffix(".usdc")
        stage.GetRootLayer().Export(str(usdc_path))
    return usd_path


def export_urdf(
    asset_id: str,
    parts: list[RigidPartExport],
    joints: list[AssemblyJointSpec],
    stage_dir: Path,
    urdf_path: Path,
) -> Path:
    """导出标准 URDF 描述文件（供 SAPIEN / Isaac / ROS 加载）。

    Args:
        asset_id: 资产唯一标识。
        parts: 刚体部件导出列表。
        joints: 可动关节列表。
        stage_dir: 资产输出根目录（用于计算相对于 `.urdf` 的网格路径）。
        urdf_path: 目标 `.urdf` 文件路径。

    Returns:
        Path: 已写入的 `.urdf` 文件路径。
    """
    urdf_path.parent.mkdir(parents=True, exist_ok=True)
    robot = ET.Element("robot", {"name": asset_id})

    # 记录子部件相对关节原点的偏移，以保证 URDF 关节旋转轴心与世界几何位置精确吻合
    child_origin_map: dict[str, list[float]] = {j.child: list(j.origin) for j in joints}
    rel_prefix = _relative_prefix(urdf_path.parent, stage_dir)

    for part in parts:
        offset = child_origin_map.get(part.part_name, [0.0, 0.0, 0.0])
        neg_xyz = f"{-offset[0]:.6f} {-offset[1]:.6f} {-offset[2]:.6f}"

        link = ET.SubElement(robot, "link", {"name": part.part_name})

        inertial = ET.SubElement(link, "inertial")
        com = part.inertia.center_of_mass_m
        com_local = f"{com[0] - offset[0]:.6f} {com[1] - offset[1]:.6f} {com[2] - offset[2]:.6f}"
        ET.SubElement(inertial, "origin", {"xyz": com_local, "rpy": "0 0 0"})
        ET.SubElement(inertial, "mass", {"value": f"{part.inertia.mass_kg:.6f}"})
        ixx, iyy, izz, ixy, ixz, iyz = part.inertia.inertia_tensor_kg_m2
        ET.SubElement(
            inertial,
            "inertia",
            {
                "ixx": f"{ixx:.8f}",
                "ixy": f"{ixy:.8f}",
                "ixz": f"{ixz:.8f}",
                "iyy": f"{iyy:.8f}",
                "iyz": f"{iyz:.8f}",
                "izz": f"{izz:.8f}",
            },
        )

        visual = ET.SubElement(link, "visual")
        ET.SubElement(visual, "origin", {"xyz": neg_xyz, "rpy": "0 0 0"})
        vis_geom = ET.SubElement(visual, "geometry")
        ET.SubElement(vis_geom, "mesh", {"filename": f"{rel_prefix}{part.visual_obj_rel}"})

        for hull in part.collision.hulls:
            collision = ET.SubElement(link, "collision")
            ET.SubElement(collision, "origin", {"xyz": neg_xyz, "rpy": "0 0 0"})
            col_geom = ET.SubElement(collision, "geometry")
            ET.SubElement(col_geom, "mesh", {"filename": f"{rel_prefix}{hull.obj_rel_path}"})

    for joint in joints:
        j_el = ET.SubElement(robot, "joint", {"name": joint.name, "type": joint.joint_type})
        ET.SubElement(j_el, "parent", {"link": joint.parent})
        ET.SubElement(j_el, "child", {"link": joint.child})
        ET.SubElement(
            j_el,
            "origin",
            {"xyz": f"{joint.origin[0]:.6f} {joint.origin[1]:.6f} {joint.origin[2]:.6f}", "rpy": "0 0 0"},
        )
        ET.SubElement(j_el, "axis", {"xyz": f"{joint.axis[0]:.6f} {joint.axis[1]:.6f} {joint.axis[2]:.6f}"})
        ET.SubElement(
            j_el,
            "limit",
            {
                "lower": f"{joint.limits[0]:.6f}",
                "upper": f"{joint.limits[1]:.6f}",
                "effort": "100.0",
                "velocity": "2.0",
            },
        )
        ET.SubElement(j_el, "dynamics", {"damping": f"{joint.damping:.6f}"})

    _write_pretty_xml(robot, urdf_path)
    return urdf_path


def export_mjcf(
    asset_id: str,
    parts: list[RigidPartExport],
    joints: list[AssemblyJointSpec],
    stage_dir: Path,
    mjcf_path: Path,
) -> Path:
    """导出 MuJoCo 仿真场景 `scene.xml`（Z-up，弧度制，含地面平面与位置驱动器）。

    Args:
        asset_id: 资产唯一标识。
        parts: 刚体部件导出列表。
        joints: 可动关节列表。
        stage_dir: 资产输出根目录。
        mjcf_path: 目标 `scene.xml` 路径。

    Returns:
        Path: 已写入的 `scene.xml` 文件路径。
    """
    mjcf_path.parent.mkdir(parents=True, exist_ok=True)
    rel_prefix = _relative_prefix(mjcf_path.parent, stage_dir)

    mujoco_el = ET.Element("mujoco", {"model": asset_id})
    ET.SubElement(mujoco_el, "compiler", {"angle": "radian", "meshdir": ".", "autolimits": "true"})
    ET.SubElement(mujoco_el, "option", {"timestep": "0.002", "gravity": "0 0 -9.81"})

    asset_el = ET.SubElement(mujoco_el, "asset")
    ET.SubElement(
        asset_el,
        "texture",
        {
            "type": "2d",
            "name": "grid_tex",
            "builtin": "checker",
            "rgb1": "0.85 0.85 0.85",
            "rgb2": "0.75 0.75 0.75",
            "width": "128",
            "height": "128",
        },
    )
    ET.SubElement(asset_el, "material", {"name": "grid_mat", "texture": "grid_tex", "texrepeat": "4 4"})
    diffuse_tex_name = _select_diffuse_texture(stage_dir / "textures")
    if diffuse_tex_name:
        ET.SubElement(
            asset_el,
            "texture",
            {"type": "2d", "name": "visual_tex", "file": f"{rel_prefix}textures/{diffuse_tex_name}"},
        )
        ET.SubElement(asset_el, "material", {"name": "visual_mat", "texture": "visual_tex"})
    else:
        ET.SubElement(asset_el, "material", {"name": "visual_mat", "rgba": "0.78 0.80 0.84 1"})

    for part in parts:
        ET.SubElement(
            asset_el,
            "mesh",
            {"name": f"vis_{part.part_name}", "file": f"{rel_prefix}{part.visual_obj_rel}"},
        )
        for hull in part.collision.hulls:
            ET.SubElement(
                asset_el,
                "mesh",
                {"name": hull.hull_name, "file": f"{rel_prefix}{hull.obj_rel_path}"},
            )

    worldbody = ET.SubElement(mujoco_el, "worldbody")
    ET.SubElement(worldbody, "light", {"pos": "1.5 -1.5 2.5", "dir": "-0.4 0.4 -0.8", "diffuse": "0.9 0.9 0.9"})
    ET.SubElement(
        worldbody,
        "geom",
        {"name": "ground_plane", "type": "plane", "size": "5 5 0.1", "material": "grid_mat", "contype": "1", "conaffinity": "1"},
    )

    parts_by_name = {p.part_name: p for p in parts}
    if not joints:
        part = parts[0]
        # 单品刚体置于 Z=+0.005m 处，便于 Gate B 执行重力沉降物理冒烟测试
        body = ET.SubElement(worldbody, "body", {"name": part.part_name, "pos": "0 0 0.005"})
        ET.SubElement(body, "freejoint", {"name": "root_free"})
        _append_mjcf_part_content(body, part, offset=[0.0, 0.0, 0.0])
    else:
        child_names = {j.child for j in joints}
        roots = [p for p in parts if p.part_name not in child_names]
        if not roots:
            raise SimExportError("装配体关节拓扑存在环路，未找到根节点部件")

        joints_by_parent: dict[str, list[AssemblyJointSpec]] = {}
        for j in joints:
            joints_by_parent.setdefault(j.parent, []).append(j)

        for root_part in roots:
            root_body = ET.SubElement(worldbody, "body", {"name": root_part.part_name, "pos": "0 0 0.002"})
            _append_mjcf_part_content(root_body, root_part, offset=[0.0, 0.0, 0.0])
            _build_mjcf_children(root_body, root_part.part_name, [0.0, 0.0, 0.0], joints_by_parent, parts_by_name)

        actuator_el = ET.SubElement(mujoco_el, "actuator")
        for j in joints:
            ET.SubElement(
                actuator_el,
                "position",
                {
                    "name": f"act_{j.name}",
                    "joint": j.name,
                    "kp": "20.0",
                    "ctrlrange": f"{j.limits[0]:.6f} {j.limits[1]:.6f}",
                },
            )

    _write_pretty_xml(mujoco_el, mjcf_path)
    return mjcf_path


def _build_mjcf_children(
    parent_el: ET.Element,
    parent_name: str,
    parent_world_origin: list[float],
    joints_by_parent: dict[str, list[AssemblyJointSpec]],
    parts_by_name: dict[str, RigidPartExport],
) -> None:
    """递归构建 MJCF 多级铰链/滑轨子刚体树。"""
    for joint in joints_by_parent.get(parent_name, []):
        child_part = parts_by_name[joint.child]
        rel_pos = [joint.origin[i] - parent_world_origin[i] for i in range(3)]
        child_body = ET.SubElement(
            parent_el,
            "body",
            {"name": child_part.part_name, "pos": f"{rel_pos[0]:.6f} {rel_pos[1]:.6f} {rel_pos[2]:.6f}"},
        )
        mj_type = "hinge" if joint.joint_type == "revolute" else "slide"
        ET.SubElement(
            child_body,
            "joint",
            {
                "name": joint.name,
                "type": mj_type,
                "pos": "0 0 0",
                "axis": f"{joint.axis[0]:.6f} {joint.axis[1]:.6f} {joint.axis[2]:.6f}",
                "range": f"{joint.limits[0]:.6f} {joint.limits[1]:.6f}",
                "damping": f"{joint.damping:.6f}",
            },
        )
        _append_mjcf_part_content(child_body, child_part, offset=list(joint.origin))
        _build_mjcf_children(child_body, child_part.part_name, list(joint.origin), joints_by_parent, parts_by_name)


def _append_mjcf_part_content(body_el: ET.Element, part: RigidPartExport, offset: list[float]) -> None:
    """向 MJCF `<body>` 节点追加惯量、视觉网格与碰撞凸包 geom。"""
    com = part.inertia.center_of_mass_m
    com_local = f"{com[0] - offset[0]:.6f} {com[1] - offset[1]:.6f} {com[2] - offset[2]:.6f}"
    ixx, iyy, izz, ixy, ixz, iyz = part.inertia.inertia_tensor_kg_m2
    ET.SubElement(
        body_el,
        "inertial",
        {
            "pos": com_local,
            "mass": f"{part.inertia.mass_kg:.6f}",
            "fullinertia": f"{ixx:.8f} {iyy:.8f} {izz:.8f} {ixy:.8f} {ixz:.8f} {iyz:.8f}",
        },
    )
    neg_xyz = f"{-offset[0]:.6f} {-offset[1]:.6f} {-offset[2]:.6f}"
    ET.SubElement(
        body_el,
        "geom",
        {
            "name": f"vis_{part.part_name}_geom",
            "type": "mesh",
            "mesh": f"vis_{part.part_name}",
            "pos": neg_xyz,
            "material": "visual_mat",
            "contype": "0",
            "conaffinity": "0",
            "group": "1",
        },
    )
    for hull in part.collision.hulls:
        ET.SubElement(
            body_el,
            "geom",
            {
                "name": f"{hull.hull_name}_geom",
                "type": "mesh",
                "mesh": hull.hull_name,
                "pos": neg_xyz,
                "contype": "1",
                "conaffinity": "1",
                "group": "3",
                "rgba": "0.2 0.7 0.3 0.0",
            },
        )


def _load_mesh_for_export(mesh_path: Path) -> trimesh.Trimesh:
    """加载单个 OBJ 网格用于写入 USD Mesh prim。"""
    loaded = trimesh.load(mesh_path, process=False)
    if isinstance(loaded, trimesh.Scene):
        geoms = [g for g in loaded.geometry.values() if isinstance(g, trimesh.Trimesh)]
        if not geoms:
            raise SimExportError(f"USD 导出加载网格为空: {mesh_path}")
        return geoms[0] if len(geoms) == 1 else trimesh.util.concatenate(geoms)
    return loaded


def _populate_usd_mesh(
    usd_mesh: UsdGeom.Mesh,
    mesh: trimesh.Trimesh,
    include_uv: bool = False,
) -> None:
    """将 `trimesh.Trimesh` 顶点、三角面索引与可选 UV (`primvars:st`) 写入 `UsdGeom.Mesh` prim。"""
    points = [Gf.Vec3f(float(v[0]), float(v[1]), float(v[2])) for v in mesh.vertices]
    face_counts = [3] * len(mesh.faces)
    face_indices = [int(idx) for face in mesh.faces for idx in face]
    usd_mesh.CreatePointsAttr(points)
    usd_mesh.CreateFaceVertexCountsAttr(face_counts)
    usd_mesh.CreateFaceVertexIndicesAttr(face_indices)

    if include_uv:
        uv_arr = getattr(mesh.visual, "uv", None)
        if uv_arr is not None and len(uv_arr) == len(mesh.vertices):
            primvars_api = UsdGeom.PrimvarsAPI(usd_mesh)
            st_primvar = primvars_api.CreatePrimvar(
                "st",
                Sdf.ValueTypeNames.TexCoord2fArray,
                UsdGeom.Tokens.vertex,
            )
            st_primvar.Set([Gf.Vec2f(float(uv[0]), float(uv[1])) for uv in uv_arr])


def _select_diffuse_texture(textures_dir: Path) -> str | None:
    """从 `./textures/` 中挑选优先用于漫反射的贴图文件名。"""
    if not textures_dir.is_dir():
        return None
    exts = {".png", ".jpg", ".jpeg", ".tga", ".bmp", ".webp"}
    candidates = sorted(
        p.name for p in textures_dir.iterdir() if p.is_file() and p.suffix.lower() in exts
    )
    if not candidates:
        return None
    for kw in ("albedo", "basecolor", "base_color", "diffuse", "color"):
        for name in candidates:
            if kw in name.lower():
                return name
    return candidates[0]


def _create_usd_preview_material(
    stage: Usd.Stage,
    mat_path: str,
    tex_rel_path: str | None = None,
) -> UsdShade.Material:
    """创建标准 `UsdPreviewSurface` 材质节点（含可选 `UsdUVTexture` 贴图绑定）。"""
    material = UsdShade.Material.Define(stage, mat_path)
    pbr = UsdShade.Shader.Define(stage, f"{mat_path}/PreviewSurface")
    pbr.CreateIdAttr("UsdPreviewSurface")
    pbr.CreateInput("roughness", Sdf.ValueTypeNames.Float).Set(0.55)
    pbr.CreateInput("metallic", Sdf.ValueTypeNames.Float).Set(0.0)

    if tex_rel_path:
        st_reader = UsdShade.Shader.Define(stage, f"{mat_path}/PrimvarReader")
        st_reader.CreateIdAttr("UsdPrimvarReader_float2")
        st_reader.CreateInput("varname", Sdf.ValueTypeNames.Token).Set("st")
        st_reader.CreateOutput("result", Sdf.ValueTypeNames.Float2)

        tex_shader = UsdShade.Shader.Define(stage, f"{mat_path}/DiffuseTexture")
        tex_shader.CreateIdAttr("UsdUVTexture")
        tex_shader.CreateInput("file", Sdf.ValueTypeNames.Asset).Set(tex_rel_path)
        tex_shader.CreateInput("wrapS", Sdf.ValueTypeNames.Token).Set("repeat")
        tex_shader.CreateInput("wrapT", Sdf.ValueTypeNames.Token).Set("repeat")
        tex_shader.CreateInput("st", Sdf.ValueTypeNames.Float2).ConnectToSource(
            st_reader.ConnectableAPI(), "result"
        )
        tex_shader.CreateOutput("rgb", Sdf.ValueTypeNames.Float3)
        pbr.CreateInput("diffuseColor", Sdf.ValueTypeNames.Color3f).ConnectToSource(
            tex_shader.ConnectableAPI(), "rgb"
        )
    else:
        pbr.CreateInput("diffuseColor", Sdf.ValueTypeNames.Color3f).Set(Gf.Vec3f(0.78, 0.80, 0.84))

    material.CreateSurfaceOutput().ConnectToSource(pbr.ConnectableAPI(), "surface")
    return material


def _sanitize_usd_ident(name: str) -> str:
    """将任意资产/部件名规整为合法 USD Prim 标识符（字母或下划线开头）。"""
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", name)
    if not cleaned or cleaned[0].isdigit():
        cleaned = f"asset_{cleaned}"
    return cleaned


def _dominant_axis_with_sign(axis: list[float]) -> tuple[str, int]:
    """提取关节轴向向量的主轴标识（`X` / `Y` / `Z`）与正负方向符号。"""
    abs_vals = [abs(axis[0]), abs(axis[1]), abs(axis[2])]
    idx = abs_vals.index(max(abs_vals))
    sign = -1 if axis[idx] < 0.0 else 1
    return ("X", "Y", "Z")[idx], sign


def _relative_prefix(from_dir: Path, to_dir: Path) -> str:
    """计算从导出文件所在目录指向 `stage_dir` 的相对路径前缀。"""
    rel = Path(to_dir.resolve()).relative_to(from_dir.resolve()) if to_dir.resolve() == from_dir.resolve() else None
    if rel is not None:
        return ""
    import os

    rel_str = Path(os.path.relpath(to_dir.resolve(), from_dir.resolve())).as_posix()
    return "" if rel_str == "." else f"{rel_str}/"


def _write_pretty_xml(root: ET.Element, out_path: Path) -> None:
    """格式化缩进并写入 UTF-8 XML 文件。"""
    ET.indent(root, space="  ")
    xml_bytes = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    out_path.write_bytes(xml_bytes + b"\n")
