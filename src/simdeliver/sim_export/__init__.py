"""
模块名称：src/simdeliver/sim_export/__init__.py

功能概述：
    - Step 3 Sim-Ready 物理化与多格式导出子包，提供 CoACD 凸分解、正定惯量计算及 OpenUSD/URDF/MJCF 同步导出

对外接口清单 (Public Interfaces)：
    - Class `SimExportError`
    - Class `InertiaProperties`
    - Class `CollisionHullInfo`
    - Class `CollisionDecompositionResult`
    - Class `RigidPartExport`
    - Class `SimExportResult`
    - Func `load_material_densities`
    - Func `decompose_convex_hulls`
    - Func `compute_inertia_properties`
    - Func `export_openusd`
    - Func `export_urdf`
    - Func `export_mjcf`
    - Func `run_sim_export`

独立运行方式 (Standalone Execution)：
    纯库子包，通过 import 调用；或运行 `simdeliver export-sim --input <path> --output-dir <dir>`。
"""

from __future__ import annotations

from simdeliver.sim_export.exporters import export_mjcf, export_openusd, export_urdf
from simdeliver.sim_export.models import (
    CollisionDecompositionResult,
    CollisionHullInfo,
    InertiaProperties,
    RigidPartExport,
    SimExportError,
    SimExportResult,
)
from simdeliver.sim_export.physics import (
    compute_inertia_properties,
    decompose_convex_hulls,
    load_material_densities,
)
from simdeliver.sim_export.pipeline import run_sim_export

__all__ = [
    "SimExportError",
    "InertiaProperties",
    "CollisionHullInfo",
    "CollisionDecompositionResult",
    "RigidPartExport",
    "SimExportResult",
    "load_material_densities",
    "decompose_convex_hulls",
    "compute_inertia_properties",
    "export_openusd",
    "export_urdf",
    "export_mjcf",
    "run_sim_export",
]
