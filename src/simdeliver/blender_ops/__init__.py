"""
模块名称：src/simdeliver/blender_ops/__init__.py

功能概述：
    - Step 2 Blender 无头标准化调度子包，提供命令行构造、子进程执行与 Step 1 基线衔接能力

对外接口清单 (Public Interfaces)：
    - Class `BlenderOpsError`
    - Class `BlenderStandardizeRequest`
    - Class `BlenderStandardizeResult`
    - Func `build_blender_command`
    - Func `run_blender_standardize`
    - Func `standardize_from_ingest`

独立运行方式 (Standalone Execution)：
    纯库子包，通过 import 调用；或运行 `simdeliver standardize --input <path> --output-dir <dir>`。
"""

from __future__ import annotations

from simdeliver.blender_ops.models import (
    BlenderOpsError,
    BlenderStandardizeRequest,
    BlenderStandardizeResult,
)
from simdeliver.blender_ops.runner import (
    build_blender_command,
    run_blender_standardize,
    standardize_from_ingest,
)

__all__ = [
    "BlenderOpsError",
    "BlenderStandardizeRequest",
    "BlenderStandardizeResult",
    "build_blender_command",
    "run_blender_standardize",
    "standardize_from_ingest",
]
