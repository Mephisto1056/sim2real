"""
模块名称：src/simdeliver/blender_ops/models.py

功能概述：
    - 定义 Step 2 无头 Blender 标准化调度器的输入请求、输出指标与异常契约

对外接口清单 (Public Interfaces)：
    - Class `BlenderOpsError`: Blender 二进制缺失、子进程失败或产物解析异常
    - Class `BlenderStandardizeRequest`: 单次 Blender 无头标准化任务参数模型
    - Class `BlenderStandardizeResult`: Blender 标准化输出指标与产物路径契约

独立运行方式 (Standalone Execution)：
    纯库模块，通过 import 调用。
"""

from __future__ import annotations

import logging
from pathlib import Path

from pydantic import Field

from simdeliver.models.common import CoordinateSystem, StrictModel

__all__ = [
    "BlenderOpsError",
    "BlenderStandardizeRequest",
    "BlenderStandardizeResult",
]

logger = logging.getLogger(__name__)


class BlenderOpsError(Exception):
    """Blender 无头子进程调度或标准化输出校验失败异常。"""


class BlenderStandardizeRequest(StrictModel):
    """单次无头 Blender 标准化与 4 视角渲染请求参数（长度单位：米 m）。"""

    input_path: Path
    output_dir: Path
    scale_factor: float = Field(default=1.0, gt=0.0)
    target_faces: int = Field(default=5000, ge=0)
    source_up: CoordinateSystem = "Y-up"
    preview_size: int = Field(default=512, ge=64, le=2048)
    skip_render: bool = False
    center_xy: bool = True
    crop_ground: bool = False
    timeout_s: int = Field(default=180, ge=10)


class BlenderStandardizeResult(StrictModel):
    """Blender 无头标准化产物与清洗后几何指标（After 基线）。"""

    input_path: str
    output_dir: str
    after_vertices: int = Field(ge=0)
    after_faces: int = Field(ge=0)
    after_components: int | None = Field(default=None, ge=1)
    removed_floaters: int = Field(ge=0)
    z_min_offset_m: float
    extents_m: list[float] = Field(min_length=3, max_length=3)
    visual_glb: str
    visual_obj: str
    textures: list[str] = Field(default_factory=list)
    previews: dict[str, str] = Field(default_factory=dict)
    part_results: dict[str, BlenderStandardizeResult] = Field(default_factory=dict)
