"""
模块名称：src/simdeliver/ingest/models.py

功能概述：
    - 定义 Step 1（粗模接入与初筛）阶段的所有 Pydantic V2 数据契约与异常类型
    - 承载单位尺度嗅探结果、贴图与材质断链检查结果、清洗前拓扑基线画像及多部件装配规范

对外接口清单 (Public Interfaces)：
    - Class `IngestError`: 粗模接入、格式解析或网格读取失败时抛出的业务异常
    - Class `TextureLinkReport`: 材质与外部贴图引用完整性及跨平台大小写检查报告
    - Class `UnitSniffResult`: 包围盒尺度嗅探与推荐缩放系数结果
    - Class `TopologyBaseline`: 清洗前原始网格拓扑与几何基线指标（Before 基线）
    - Class `AssemblyPartSpec`: 多部件可动家具单个部件的装配描述
    - Class `AssemblyJointSpec`: 多部件可动家具关节（revolute / prismatic）描述
    - Class `AssemblySpec`: `assembly.yaml` 多部件可动资产装配规范模型
    - Class `IngestBaselineReport`: Step 1 粗模接入全量基线报告

独立运行方式 (Standalone Execution)：
    纯库模块，通过 import 调用。
"""

from __future__ import annotations

import logging
from typing import Literal

from pydantic import Field

from simdeliver.models.common import (
    AssetCategory,
    CoordinateSystem,
    SHA256Str,
    StrictModel,
    UnitSystem,
)

__all__ = [
    "IngestError",
    "TextureLinkReport",
    "UnitSniffResult",
    "TopologyBaseline",
    "AssemblyPartSpec",
    "AssemblyJointSpec",
    "AssemblySpec",
    "IngestBaselineReport",
]

logger = logging.getLogger(__name__)


class IngestError(Exception):
    """粗模接入与基线采集阶段的统一异常。"""


class TextureLinkReport(StrictModel):
    """材质与外部贴图引用检查报告（含 Linux 大小写敏感预检）。"""

    mtl_files_checked: list[str] = Field(default_factory=list)
    referenced_files: list[str] = Field(default_factory=list)
    missing_files: list[str] = Field(default_factory=list)
    absolute_paths: list[str] = Field(default_factory=list)
    case_mismatch_files: list[str] = Field(default_factory=list)
    embedded_texture_count: int = Field(default=0, ge=0)
    is_complete: bool = True


class UnitSniffResult(StrictModel):
    """包围盒尺度异常嗅探结果（长度单位约定：米 m / 厘米 cm / 毫米 mm）。"""

    detected_unit: UnitSystem
    recommended_scale_factor: float = Field(gt=0.0)
    max_extent_raw: float = Field(ge=0.0)
    estimated_max_extent_m: float = Field(ge=0.0)
    confidence: Literal["high", "medium", "low"]
    reason: str = Field(min_length=1)


class TopologyBaseline(StrictModel):
    """清洗前原始网格拓扑画像（用于质量报告 Before/After 对比）。"""

    vertex_count: int = Field(ge=0)
    face_count: int = Field(ge=0)
    connected_components: int = Field(ge=0)
    floating_components_estimate: int = Field(ge=0)
    non_manifold_edges: int = Field(ge=0)
    non_manifold_ratio: float = Field(ge=0.0)
    degenerate_faces: int = Field(ge=0)
    is_watertight: bool
    bounds_min_raw: list[float] = Field(min_length=3, max_length=3)
    bounds_max_raw: list[float] = Field(min_length=3, max_length=3)
    extents_raw: list[float] = Field(min_length=3, max_length=3)
    volume_raw: float | None = None


class AssemblyPartSpec(StrictModel):
    """多部件装配体中单个刚体部件的输入规格。"""

    name: str = Field(min_length=1)
    mesh_path: str = Field(min_length=1)
    material: str = Field(default="default", min_length=1)
    fixed: bool = False


class AssemblyJointSpec(StrictModel):
    """多部件装配体中可动关节（铰链 revolute / 滑轨 prismatic）的定义。"""

    name: str = Field(min_length=1)
    joint_type: Literal["revolute", "prismatic"]
    parent: str = Field(min_length=1)
    child: str = Field(min_length=1)
    axis: list[float] = Field(min_length=3, max_length=3)
    origin: list[float] = Field(min_length=3, max_length=3)
    limits: list[float] = Field(min_length=2, max_length=2)
    damping: float = Field(default=0.5, ge=0.0)


class AssemblySpec(StrictModel):
    """多部件可动家具 `assembly.yaml` 解析契约（默认 Z-up 右手系，单位米 m）。"""

    asset_id: str = Field(min_length=1)
    category: AssetCategory = "articulated_furniture"
    source_coordinate_system: CoordinateSystem = "Z-up"
    parts: list[AssemblyPartSpec] = Field(min_length=1)
    joints: list[AssemblyJointSpec] = Field(default_factory=list)


class IngestBaselineReport(StrictModel):
    """Step 1 上游粗模接入与初筛全量基线报告。"""

    asset_id: str = Field(min_length=1)
    category: AssetCategory = "tabletop"
    input_path: str = Field(min_length=1)
    input_format: Literal["glb", "gltf", "obj", "ply", "fbx", "assembly_yaml"]
    source_sha256: SHA256Str
    file_size_bytes: int = Field(ge=0)
    is_articulated: bool = False
    part_count: int = Field(default=1, ge=1)
    unit_sniff: UnitSniffResult
    texture_links: TextureLinkReport
    topology: TopologyBaseline
    part_baselines: dict[str, TopologyBaseline] = Field(default_factory=dict)
    assembly_spec: AssemblySpec | None = None
    warnings: list[str] = Field(default_factory=list)
