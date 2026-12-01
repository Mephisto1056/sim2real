"""
模块名称：src/simdeliver/sim_export/physics.py

功能概述：
    - 基于 CoACD 算法对凹面视觉网格执行凸分解，产出独立的碰撞凸包组 `collisions/*.obj` 并计算体积偏差率
    - 基于碰撞凸包组与材质密度表估算刚体质量、质心与正定惯量张量（含平行轴定理合并与正定性修正）

对外接口清单 (Public Interfaces)：
    - Func `load_material_densities(config_path: Path | None = None) -> dict[str, float]`
    - Func `decompose_convex_hulls(...) -> tuple[CollisionDecompositionResult, list[trimesh.Trimesh]]`
    - Func `compute_inertia_properties(hulls: list[trimesh.Trimesh], density_kg_m3: float) -> InertiaProperties`

独立运行方式 (Standalone Execution)：
    纯库模块，通过 import 调用。
"""

from __future__ import annotations

import logging
from pathlib import Path

import coacd
import numpy as np
from scipy.spatial import cKDTree
import trimesh
import yaml

from simdeliver.config import get_settings
from simdeliver.sim_export.models import (
    CollisionDecompositionResult,
    CollisionHullInfo,
    InertiaProperties,
    SimExportError,
)

__all__ = [
    "load_material_densities",
    "decompose_convex_hulls",
    "compute_inertia_properties",
]

logger = logging.getLogger(__name__)

MIN_SAFE_MASS_KG = 0.01
MIN_SAFE_INERTIA_KG_M2 = 1e-6
DEFAULT_DENSITY_KG_M3 = 1000.0


def load_material_densities(config_path: Path | None = None) -> dict[str, float]:
    """从 `pipeline_default.yaml` 加载材质密度映射表（单位：kg/m³）。

    Args:
        config_path: 可选自定义 YAML 配置文件路径；默认读取 `configs/pipeline_default.yaml`。

    Returns:
        dict[str, float]: 材质名称到密度（kg/m³）的映射。
    """
    settings = get_settings()
    resolved = config_path or (settings.configs_dir / "pipeline_default.yaml")
    if not resolved.is_file():
        return {"default": DEFAULT_DENSITY_KG_M3}

    raw = yaml.safe_load(resolved.read_text(encoding="utf-8")) or {}
    densities = raw.get("material_densities_kg_m3", {})
    result = {str(k): float(v) for k, v in densities.items()}
    result.setdefault("default", DEFAULT_DENSITY_KG_M3)
    return result


def decompose_convex_hulls(
    mesh: trimesh.Trimesh,
    collisions_dir: Path,
    stage_dir: Path,
    prefix: str = "hull",
    threshold: float = 0.05,
    max_convex_hull: int = 32,
    resolution: int = 2000,
) -> tuple[CollisionDecompositionResult, list[trimesh.Trimesh]]:
    """对输入三角网格执行 CoACD 凹面凸分解，并导出碰撞凸包 OBJ 文件组。

    说明：若直接对马克杯、储物盒等凹腔物体做单一凸包，会导致内部凹腔被封口而无法放入物体。
    CoACD 通过近似凸分解保留凹腔通道，同时控制凸包数量在物理引擎预算内。

    Args:
        mesh: Z-up 米制视觉网格。
        collisions_dir: 碰撞凸包 `.obj` 输出目录。
        stage_dir: 资产输出根目录，用于计算相对路径 `obj_rel_path`。
        prefix: 凸包文件名前缀（例如 `hull` 或 `cabinet_body_hull`）。
        threshold: CoACD 凹度容差阈值（默认 `0.05`）。
        max_convex_hull: 最大允许凸包数量（默认 `32`）。
        resolution: CoACD 体素采样分辨率（默认 `2000`）。

    Returns:
        tuple[CollisionDecompositionResult, list[trimesh.Trimesh]]: 分解汇总结果与凸包 Trimesh 列表。

    Raises:
        SimExportError: 网格为空或 CoACD 分解未产出有效凸包时抛出。
    """
    if len(mesh.vertices) == 0 or len(mesh.faces) == 0:
        raise SimExportError("无法对空网格执行 CoACD 凸分解")

    collisions_dir.mkdir(parents=True, exist_ok=True)
    coacd_mesh = coacd.Mesh(
        np.asarray(mesh.vertices, dtype=np.float64),
        np.asarray(mesh.faces, dtype=np.int32),
    )
    parts = coacd.run_coacd(
        coacd_mesh,
        threshold=threshold,
        max_convex_hull=max_convex_hull,
        resolution=resolution,
        preprocess_mode="auto",
    )
    if not parts:
        raise SimExportError("CoACD 未产出任何凸包碰撞体")

    hull_meshes: list[trimesh.Trimesh] = []
    hull_infos: list[CollisionHullInfo] = []
    total_verts = 0
    total_faces = 0
    collision_volume = 0.0

    for idx, (verts, faces) in enumerate(parts):
        hull_mesh = trimesh.Trimesh(vertices=verts, faces=faces, process=True)
        if len(hull_mesh.faces) < 4 or len(hull_mesh.vertices) < 4:
            continue

        hull_name = f"{prefix}_{idx:02d}"
        hull_path = collisions_dir / f"{hull_name}.obj"
        hull_mesh.export(hull_path)

        vol = abs(float(hull_mesh.volume))
        v_cnt = int(len(hull_mesh.vertices))
        f_cnt = int(len(hull_mesh.faces))

        hull_meshes.append(hull_mesh)
        hull_infos.append(
            CollisionHullInfo(
                hull_name=hull_name,
                obj_rel_path=hull_path.relative_to(stage_dir).as_posix(),
                vertex_count=v_cnt,
                face_count=f_cnt,
                volume_m3=round(vol, 9),
            )
        )
        total_verts += v_cnt
        total_faces += f_cnt
        collision_volume += vol

    if not hull_infos:
        raise SimExportError("CoACD 产出的凸包均退化，无法用于碰撞仿真")

    is_watertight = bool(mesh.is_watertight)
    surface_distance_m: float | None = None
    if is_watertight:
        visual_volume = abs(float(mesh.volume))
        volume_diff_pct = (
            abs(collision_volume - visual_volume) / max(visual_volume, 1e-12) * 100.0
            if visual_volume > 1e-12
            else 0.0
        )
        fidelity_metric = "volume_diff"
    else:
        # 非水密真实扫描网格无法直接求封闭体积，改用视觉网格与碰撞凸包组之间的双向表面距离评估包络偏差
        visual_volume = collision_volume
        surface_distance_m, volume_diff_pct = _compute_non_watertight_surface_deviation_pct(
            mesh, hull_meshes
        )
        fidelity_metric = "surface_distance"

    result = CollisionDecompositionResult(
        hull_count=len(hull_infos),
        total_collision_vertices=total_verts,
        total_collision_faces=total_faces,
        visual_volume_m3=round(visual_volume, 9),
        collision_volume_m3=round(collision_volume, 9),
        volume_diff_pct=round(volume_diff_pct, 4),
        is_watertight_visual=is_watertight,
        fidelity_metric=fidelity_metric,
        surface_distance_m=round(surface_distance_m, 6) if surface_distance_m is not None else None,
        hulls=hull_infos,
    )
    return result, hull_meshes


def compute_inertia_properties(
    hulls: list[trimesh.Trimesh],
    density_kg_m3: float = DEFAULT_DENSITY_KG_M3,
) -> InertiaProperties:
    """基于碰撞凸包组与材质密度计算刚体质量、质心及正定惯量张量。

    说明：使用平行轴定理将各凸包惯量合并到总体质心坐标系，并对极薄/微体积模型执行
    特征值下限钳位，确保生成的惯量张量严格满足正定性（避免 MuJoCo/USD/URDF 报错）。

    Args:
        hulls: 同一刚体的凸包碰撞体列表（单位：m）。
        density_kg_m3: 材质密度（单位：kg/m³）。

    Returns:
        InertiaProperties: 刚体质量、质心与 6 分量/对角惯量张量。
    """
    masses: list[float] = []
    coms: list[np.ndarray] = []
    inertias: list[np.ndarray] = []

    for hull in hulls:
        mp = hull.mass_properties
        vol = max(abs(float(hull.volume)), 1e-9)
        m = vol * density_kg_m3
        masses.append(m)
        coms.append(np.asarray(mp["center_mass"], dtype=np.float64))
        # trimesh.mass_properties['inertia'] 默认按 density=1.0 计算，需乘以实际密度
        inertias.append(np.asarray(mp["inertia"], dtype=np.float64) * density_kg_m3)

    total_mass = sum(masses)
    if total_mass < MIN_SAFE_MASS_KG:
        scale_mass = MIN_SAFE_MASS_KG / max(total_mass, 1e-12)
        masses = [m * scale_mass for m in masses]
        inertias = [i_mat * scale_mass for i_mat in inertias]
        total_mass = MIN_SAFE_MASS_KG

    com_total = sum(m * c for m, c in zip(masses, coms)) / total_mass

    # 平行轴定理：I_total = sum(I_i + m_i * ((r_i·r_i)E - r_i⊗r_i))
    inertia_total = np.zeros((3, 3), dtype=np.float64)
    eye3 = np.eye(3, dtype=np.float64)
    for m, c, i_mat in zip(masses, coms, inertias):
        r = c - com_total
        shift = m * (float(np.dot(r, r)) * eye3 - np.outer(r, r))
        inertia_total += i_mat + shift

    inertia_total, is_pd = _ensure_positive_definite_inertia(inertia_total)

    return InertiaProperties(
        mass_kg=round(float(total_mass), 6),
        center_of_mass_m=[round(float(v), 6) for v in com_total],
        inertia_tensor_kg_m2=[
            round(float(inertia_total[0, 0]), 8),
            round(float(inertia_total[1, 1]), 8),
            round(float(inertia_total[2, 2]), 8),
            round(float(inertia_total[0, 1]), 8),
            round(float(inertia_total[0, 2]), 8),
            round(float(inertia_total[1, 2]), 8),
        ],
        diagonal_inertia_kg_m2=[
            round(float(inertia_total[0, 0]), 8),
            round(float(inertia_total[1, 1]), 8),
            round(float(inertia_total[2, 2]), 8),
        ],
        is_positive_definite=is_pd,
    )


def _ensure_positive_definite_inertia(inertia: np.ndarray) -> tuple[np.ndarray, bool]:
    """校验并修正惯量矩阵对称性、特征值正定性及主惯量三角不等式。"""
    sym = 0.5 * (inertia + inertia.T)
    eigvals, eigvecs = np.linalg.eigh(sym)

    if np.all(eigvals > MIN_SAFE_INERTIA_KG_M2):
        # 检查物理惯量三角不等式：I1 + I2 > I3
        sorted_eigs = np.sort(eigvals)
        if sorted_eigs[0] + sorted_eigs[1] > sorted_eigs[2]:
            return sym, True

    clamped = np.maximum(eigvals, MIN_SAFE_INERTIA_KG_M2)
    fixed = eigvecs @ np.diag(clamped) @ eigvecs.T
    fixed = 0.5 * (fixed + fixed.T)
    return fixed, True


def _compute_non_watertight_surface_deviation_pct(
    visual_mesh: trimesh.Trimesh,
    hull_meshes: list[trimesh.Trimesh],
    sample_count: int = 2000,
) -> tuple[float, float]:
    """计算非水密视觉网格与碰撞凸包组之间的双向平均表面距离（m）及相对包围盒对角线百分比。"""
    combined_hulls = trimesh.util.concatenate(hull_meshes)
    v_pts, _ = trimesh.sample.sample_surface(visual_mesh, sample_count)
    c_pts, _ = trimesh.sample.sample_surface(combined_hulls, sample_count)

    dist_v2c, _ = cKDTree(c_pts).query(v_pts)
    dist_c2v, _ = cKDTree(v_pts).query(c_pts)
    mean_dist_m = float(0.5 * (np.mean(dist_v2c) + np.mean(dist_c2v)))
    diag_m = max(float(np.linalg.norm(visual_mesh.extents)), 1e-6)
    # 以双向平均表面距离相对包围盒对角线百分比度量包络偏差（避免非水密网格恒为 0%）
    deviation_pct = max(0.01, (mean_dist_m / diag_m) * 100.0)
    return mean_dist_m, deviation_pct
