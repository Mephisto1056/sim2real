"""
模块名称：src/simdeliver/scene/__init__.py

功能概述：
    - 轻量多物体语义场景组装子包（Scene-Level Real2Sim），将仓内 `PUBLISHED` 资产按 `scene.yaml` 组装为 OpenUSD 与 MuJoCo 场景包

对外接口清单 (Public Interfaces)：
    - Func `assemble_scene_from_yaml(...) -> SceneManifest`: 解析 `scene.yaml` 并组装多物体场景包

独立运行方式 (Standalone Execution)：
    纯库模块，通过 import 调用；命令行可通过 `simdeliver assemble-scene --scene scene.yaml --output-dir <dir>` 触发。
"""

from __future__ import annotations

from simdeliver.scene.assembler import assemble_scene_from_yaml

__all__ = [
    "assemble_scene_from_yaml",
]
