"""
模块名称：src/simdeliver/sim_export/pipeline.py

功能概述：
    - Step 3 Sim-Ready 物理化与多格式导出总编排器
    - 串联 CoACD 凹面凸分解、材质密度查表与正定惯量计算，并同步产出 OpenUSD (.usda)、URDF (.urdf) 与 MJCF (scene.xml)

对外接口清单 (Public Interfaces)：
    - Func `run_sim_export(...) -> SimExportResult`: 执行单品或可动装配体的全套物理化与仿真格式导出

独立运行方式 (Standalone Execution)：
    纯库模块，通过 import 调用；命令行可通过 `simdeliver export-sim --input <path> --output-dir <dir>` 触发。
"""

from __future__ import annotations

import logging
from pathlib import Path

import trimesh

from simdeliver.blender_ops.models import BlenderStandardizeResult
from simdeliver.ingest.models import AssemblyJointSpec, IngestBaselineReport
from simdeliver.sim_export.exporters import export_mjcf, export_openusd, export_urdf
from simdeliver.sim_export.models import RigidPartExport, SimExportError, SimExportResult
from simdeliver.sim_export.physics import (
    compute_inertia_properties,
    decompose_convex_hulls,
    load_material_densities,
)

__all__ = [
    "run_sim_export",
]

logger = logging.getLogger(__name__)


def run_sim_export(
    asset_id: str,
    stage_dir: Path,
    blender_result: BlenderStandardizeResult,
    baseline: IngestBaselineReport | None = None,
    default_material: str = "default",
    coacd_threshold: float = 0.05,
    max_convex_hull: int = 32,
    coacd_resolution: int = 2000,
) -> SimExportResult:
    """执行 Step 3：CoACD 凸分解、惯量绑定与 OpenUSD / URDF / MJCF 同步导出。

    Args:
        asset_id: 资产唯一标识。
        stage_dir: Step 2/3 共享输出目录（将写入 `collisions/`、`usd/`、`urdf/`、`mjcf/`）。
        blender_result: Step 2 Blender 标准化产物结果。
        baseline: 可选 Step 1 基线报告（用于读取 `assembly_spec` 部件材质与关节定义）。
        default_material: 单品默认材质名称（对应 `pipeline_default.yaml` 密度表）。
        coacd_threshold: CoACD 凹度容差阈值。
        max_convex_hull: 单个部件最大凸包数量上限。
        coacd_resolution: CoACD 体素采样分辨率。

    Returns:
        SimExportResult: 汇总物理质量、凸包统计与三大仿真格式导出路径的结果对象。

    Raises:
        SimExportError: 找不到标准化视觉网格或导出失败时抛出。
    """
    resolved_stage = stage_dir.resolve()
    collisions_dir = resolved_stage / "collisions"
    densities = load_material_densities()

    exported_parts: list[RigidPartExport] = []
    joints: list[AssemblyJointSpec] = []

    if baseline is not None and baseline.assembly_spec is not None:
        spec = baseline.assembly_spec
        joints = list(spec.joints)
        for part_spec in spec.parts:
            part_res = blender_result.part_results.get(part_spec.name)
            if part_res is None:
                raise SimExportError(f"Blender 标准化结果中缺少部件: {part_spec.name}")
            part_export = _process_single_part(
                part_name=part_spec.name,
                material=part_spec.material,
                fixed=part_spec.fixed,
                visual_obj=Path(part_res.visual_obj),
                visual_glb=Path(part_res.visual_glb),
                stage_dir=resolved_stage,
                collisions_dir=collisions_dir,
                density_kg_m3=densities.get(part_spec.material, densities["default"]),
                coacd_threshold=coacd_threshold,
                max_convex_hull=max_convex_hull,
                coacd_resolution=coacd_resolution,
            )
            exported_parts.append(part_export)
    else:
        part_export = _process_single_part(
            part_name=asset_id,
            material=default_material,
            fixed=False,
            visual_obj=Path(blender_result.visual_obj),
            visual_glb=Path(blender_result.visual_glb),
            stage_dir=resolved_stage,
            collisions_dir=collisions_dir,
            density_kg_m3=densities.get(default_material, densities["default"]),
            coacd_threshold=coacd_threshold,
            max_convex_hull=max_convex_hull,
            coacd_resolution=coacd_resolution,
        )
        exported_parts.append(part_export)

    usd_path = export_openusd(
        asset_id=asset_id,
        parts=exported_parts,
        joints=joints,
        stage_dir=resolved_stage,
        usd_path=resolved_stage / "usd" / f"{asset_id}.usda",
    )
    urdf_path = export_urdf(
        asset_id=asset_id,
        parts=exported_parts,
        joints=joints,
        stage_dir=resolved_stage,
        urdf_path=resolved_stage / "urdf" / f"{asset_id}.urdf",
    )
    mjcf_path = export_mjcf(
        asset_id=asset_id,
        parts=exported_parts,
        joints=joints,
        stage_dir=resolved_stage,
        mjcf_path=resolved_stage / "mjcf" / "scene.xml",
    )

    total_mass = sum(p.inertia.mass_kg for p in exported_parts)
    total_hulls = sum(p.collision.hull_count for p in exported_parts)
    total_col_verts = sum(p.collision.total_collision_vertices for p in exported_parts)
    total_vis_vol = sum(p.collision.visual_volume_m3 for p in exported_parts)
    total_col_vol = sum(p.collision.collision_volume_m3 for p in exported_parts)
    if all(p.collision.is_watertight_visual for p in exported_parts):
        volume_diff_pct = (
            abs(total_col_vol - total_vis_vol) / max(total_vis_vol, 1e-12) * 100.0
            if total_vis_vol > 1e-12
            else 0.0
        )
    else:
        # 含非水密扫描网格时，按碰撞体积加权汇总各部件的双向表面包络偏差率
        volume_diff_pct = (
            sum(p.collision.volume_diff_pct * p.collision.collision_volume_m3 for p in exported_parts)
            / max(total_col_vol, 1e-12)
        )

    return SimExportResult(
        asset_id=asset_id,
        output_dir=str(resolved_stage),
        is_articulated=len(joints) > 0,
        total_mass_kg=round(total_mass, 6),
        total_convex_hulls=total_hulls,
        total_collision_vertices=total_col_verts,
        volume_diff_pct=round(volume_diff_pct, 4),
        usd_path=str(usd_path),
        urdf_path=str(urdf_path),
        mjcf_path=str(mjcf_path),
        parts=exported_parts,
    )


def _process_single_part(
    part_name: str,
    material: str,
    fixed: bool,
    visual_obj: Path,
    visual_glb: Path,
    stage_dir: Path,
    collisions_dir: Path,
    density_kg_m3: float,
    coacd_threshold: float,
    max_convex_hull: int,
    coacd_resolution: int,
) -> RigidPartExport:
    """对单个刚体部件执行 CoACD 凸分解与惯量属性计算。"""
    if not visual_obj.is_file():
        raise SimExportError(f"标准化视觉网格不存在: {visual_obj}")

    loaded = trimesh.load(visual_obj, process=True)
    if isinstance(loaded, trimesh.Scene):
        geoms = [g for g in loaded.geometry.values() if isinstance(g, trimesh.Trimesh)]
        if not geoms:
            raise SimExportError(f"视觉网格为空: {visual_obj}")
        mesh = geoms[0] if len(geoms) == 1 else trimesh.util.concatenate(geoms)
    else:
        mesh = loaded

    prefix = f"{part_name}_hull" if part_name else "hull"
    col_res, hull_meshes = decompose_convex_hulls(
        mesh=mesh,
        collisions_dir=collisions_dir,
        stage_dir=stage_dir,
        prefix=prefix,
        threshold=coacd_threshold,
        max_convex_hull=max_convex_hull,
        resolution=coacd_resolution,
    )
    inertia = compute_inertia_properties(hull_meshes, density_kg_m3=density_kg_m3)

    return RigidPartExport(
        part_name=part_name,
        material=material,
        fixed=fixed,
        visual_obj_rel=visual_obj.resolve().relative_to(stage_dir).as_posix(),
        visual_glb_rel=visual_glb.resolve().relative_to(stage_dir).as_posix(),
        collision=col_res,
        inertia=inertia,
    )
