"""
模块名称：src/simdeliver/sim_export/models.py

功能概述：
    - 定义 Step 3（Sim-Ready 物理化与多格式导出）阶段的核心数据结构与异常模型
    - 承载 CoACD 凸分解碰撞体明细、质量/质心/正定惯量张量及 OpenUSD / URDF / MJCF 导出结果

对外接口清单 (Public Interfaces)：
    - Class `SimExportError`: CoACD 分解、惯量计算或仿真格式导出失败异常
    - Class `InertiaProperties`: 刚体质量（kg）、质心（m）与惯量张量（kg·m²）契约
    - Class `CollisionHullInfo`: 单个 CoACD 凸包碰撞体元数据
    - Class `CollisionDecompositionResult`: 单个刚体部件的凸分解汇总与体积偏差率
    - Class `RigidPartExport`: 单个刚体部件的视觉/碰撞/惯量导出汇总
    - Class `SimExportResult`: Step 3 全量导出产物与物理指标结果

独立运行方式 (Standalone Execution)：
    纯库模块，通过 import 调用。
"""

from __future__ import annotations

import logging

from pydantic import Field

from simdeliver.models.common import StrictModel

__all__ = [
    "SimExportError",
    "InertiaProperties",
    "CollisionHullInfo",
    "CollisionDecompositionResult",
    "RigidPartExport",
    "SimExportResult",
]

logger = logging.getLogger(__name__)


class SimExportError(Exception):
    """Step 3 物理化、凸分解或仿真格式导出阶段统一异常。"""


class InertiaProperties(StrictModel):
    """刚体物理惯量参数（Z-up 右手系，质量单位 kg，长度单位 m）。"""

    mass_kg: float = Field(gt=0.0)
    center_of_mass_m: list[float] = Field(min_length=3, max_length=3)
    # 主轴惯量与惯量积：[ixx, iyy, izz, ixy, ixz, iyz]（单位 kg·m²）
    inertia_tensor_kg_m2: list[float] = Field(min_length=6, max_length=6)
    diagonal_inertia_kg_m2: list[float] = Field(min_length=3, max_length=3)
    is_positive_definite: bool = True


class CollisionHullInfo(StrictModel):
    """单个 CoACD 凸包碰撞体文件与几何信息。"""

    hull_name: str = Field(min_length=1)
    obj_rel_path: str = Field(min_length=1)
    vertex_count: int = Field(ge=4)
    face_count: int = Field(ge=4)
    volume_m3: float = Field(ge=0.0)


class CollisionDecompositionResult(StrictModel):
    """单个部件的 CoACD 凸分解汇总与体积贴合误差。"""

    hull_count: int = Field(ge=1)
    total_collision_vertices: int = Field(ge=4)
    total_collision_faces: int = Field(ge=4)
    visual_volume_m3: float = Field(ge=0.0)
    collision_volume_m3: float = Field(ge=0.0)
    volume_diff_pct: float = Field(ge=0.0)
    is_watertight_visual: bool = True
    fidelity_metric: str = "volume_diff"
    surface_distance_m: float | None = Field(default=None, ge=0.0)
    hulls: list[CollisionHullInfo] = Field(min_length=1)


class RigidPartExport(StrictModel):
    """单个刚体部件在 Step 3 中的视觉、碰撞与惯量导出汇总。"""

    part_name: str = Field(min_length=1)
    material: str = Field(default="default", min_length=1)
    fixed: bool = False
    visual_obj_rel: str = Field(min_length=1)
    visual_glb_rel: str = Field(min_length=1)
    collision: CollisionDecompositionResult
    inertia: InertiaProperties


class SimExportResult(StrictModel):
    """Step 3 Sim-Ready 物理化与三大仿真格式（USD/URDF/MJCF）导出全量结果。"""

    asset_id: str = Field(min_length=1)
    output_dir: str = Field(min_length=1)
    is_articulated: bool = False
    total_mass_kg: float = Field(gt=0.0)
    total_convex_hulls: int = Field(ge=1)
    total_collision_vertices: int = Field(ge=4)
    volume_diff_pct: float = Field(ge=0.0)
    usd_path: str = Field(min_length=1)
    urdf_path: str = Field(min_length=1)
    mjcf_path: str = Field(min_length=1)
    parts: list[RigidPartExport] = Field(min_length=1)
