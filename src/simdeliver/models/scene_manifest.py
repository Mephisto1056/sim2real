"""
模块名称：src/simdeliver/models/scene_manifest.py

功能概述：
    - 定义轻量多物体语义场景（Scene-Level Real2Sim）的 `scene.yaml` 输入契约与 `SceneManifest` 输出契约
    - 支持通过 `asset_id@semver` 引用仓库中已入库资产，附带世界位姿 `pose`、语义标签与可操作属性 `affordance`

对外接口清单 (Public Interfaces)：
    - Class `ScenePlacement`: 场景中单个物体实例的引用、位姿与语义标注
    - Class `SceneSpec`: `scene.yaml` 场景装配配置模型
    - Class `SceneManifest`: 场景级多物体交付清单模型

独立运行方式 (Standalone Execution)：
    纯库模块，通过 import 调用。
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import yaml
from pydantic import Field

from simdeliver.models.common import CoordinateSystem, FileEntry, SemVerStr, StrictModel

__all__ = [
    "ScenePlacement",
    "SceneSpec",
    "SceneManifest",
]


class ScenePlacement(StrictModel):
    """场景中单个资产实例的位姿、语义类别与可操作属性定义（Z-up 右手系，单位 m / rad）。"""

    instance_id: str = Field(min_length=1)
    asset_ref: str = Field(min_length=3, description="格式: <asset_id>@<semver>")
    pose_xyz_m: list[float] = Field(default_factory=lambda: [0.0, 0.0, 0.0], min_length=3, max_length=3)
    rpy_rad: list[float] = Field(default_factory=lambda: [0.0, 0.0, 0.0], min_length=3, max_length=3)
    semantic_class: str = Field(default="object", min_length=1)
    affordance: list[str] = Field(default_factory=list)


class SceneSpec(StrictModel):
    """`scene.yaml` 多物体语义场景装配配置契约。"""

    scene_id: str = Field(min_length=1)
    description: str = ""
    objects: list[ScenePlacement] = Field(min_length=1)

    @classmethod
    def from_yaml(cls, path: Path) -> SceneSpec:
        """从 YAML 文件加载并校验 `SceneSpec`。"""
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return cls.model_validate(raw)


class SceneManifest(StrictModel):
    """多物体语义场景交付包清单契约（`scene_manifest.json`）。"""

    schema_version: SemVerStr = "1.0.0"
    scene_id: str = Field(min_length=1)
    generated_at: datetime
    coordinate_system: CoordinateSystem = "Z-up"
    unit: str = "meter"
    objects: list[ScenePlacement] = Field(min_length=1)
    usd_scene_path: str = Field(min_length=1)
    mjcf_scene_path: str = Field(min_length=1)
    files: list[FileEntry] = Field(default_factory=list)
