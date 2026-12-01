"""
模块名称：src/simdeliver/blender_ops/runner.py

功能概述：
    - 封装 Step 2 无头 Blender 子进程调度器，隔离宿主 Python 与 Blender 内置 Python 环境
    - 支持单品网格直接标准化，以及基于 Step 1 IngestBaselineReport（含 assembly.yaml 多部件）的自动调度

对外接口清单 (Public Interfaces)：
    - Func `build_blender_command(...) -> list[str]`: 构造 `--background --factory-startup` 子进程命令行
    - Func `run_blender_standardize(...) -> BlenderStandardizeResult`: 执行单品 Blender 标准化并解析结果
    - Func `standardize_from_ingest(...) -> BlenderStandardizeResult`: 衔接 Step 1 基线报告自动完成单位归一化与多部件处理

独立运行方式 (Standalone Execution)：
    纯库模块，通过 import 调用；命令行可通过 `simdeliver standardize --input <path> --output-dir <dir>` 触发。
"""

from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path

from simdeliver.blender_ops.models import (
    BlenderOpsError,
    BlenderStandardizeRequest,
    BlenderStandardizeResult,
)
from simdeliver.config import get_settings
from simdeliver.ingest.models import IngestBaselineReport
from simdeliver.models.common import CoordinateSystem

__all__ = [
    "build_blender_command",
    "run_blender_standardize",
    "standardize_from_ingest",
]

logger = logging.getLogger(__name__)


def build_blender_command(
    request: BlenderStandardizeRequest,
    blender_bin: str,
    worker_script: Path,
) -> list[str]:
    """构造无头 Blender 子进程命令行列表。

    说明：使用 `--background --factory-startup` 隔离用户本地插件与启动场景，
    避免宿主机图形界面或第三方插件干扰批处理确定性。
    """
    cmd = [
        blender_bin,
        "--background",
        "--factory-startup",
        "--python",
        str(worker_script),
        "--",
        "--input",
        str(request.input_path),
        "--output-dir",
        str(request.output_dir),
        "--scale",
        str(request.scale_factor),
        "--target-faces",
        str(request.target_faces),
        "--source-up",
        request.source_up,
        "--preview-size",
        str(request.preview_size),
    ]
    if request.skip_render:
        cmd.append("--skip-render")
    if not request.center_xy:
        cmd.append("--no-center-xy")
    if request.crop_ground:
        cmd.append("--crop-ground")
    return cmd


def run_blender_standardize(
    request: BlenderStandardizeRequest,
    blender_bin: str | None = None,
    worker_script: Path | None = None,
) -> BlenderStandardizeResult:
    """调用无头 Blender 执行单品粗模标准化，并校验输出 `blender_metrics.json`。

    Args:
        request: 标准化任务参数。
        blender_bin: Blender 可执行文件路径，默认读取 `Settings.blender_bin`。
        worker_script: `bpy_worker.py` 脚本路径，默认指向仓库 `scripts/bpy_worker.py`。

    Returns:
        BlenderStandardizeResult: 清洗后几何指标与导出路径。

    Raises:
        BlenderOpsError: 可执行文件不存在、子进程非零退出、超时或产物缺失时抛出。
    """
    settings = get_settings()
    resolved_bin = blender_bin or settings.blender_bin
    resolved_worker = worker_script or (settings.project_root / "scripts" / "bpy_worker.py")

    if not Path(resolved_bin).is_file():
        raise BlenderOpsError(f"Blender 可执行文件不存在: {resolved_bin}")
    if not resolved_worker.is_file():
        raise BlenderOpsError(f"bpy_worker.py 脚本不存在: {resolved_worker}")
    if not request.input_path.is_file():
        raise BlenderOpsError(f"输入网格文件不存在: {request.input_path}")

    cmd = build_blender_command(request, resolved_bin, resolved_worker)
    logger.info("启动无头 Blender 标准化: %s", " ".join(cmd))

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=request.timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise BlenderOpsError(f"Blender 子进程执行超时 ({request.timeout_s}s): {request.input_path}") from exc
    except OSError as exc:
        raise BlenderOpsError(f"无法启动 Blender 子进程: {exc}") from exc

    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "")[-1200:]
        raise BlenderOpsError(f"Blender 子进程返回错误码 {proc.returncode}:\n{tail}")

    metrics_path = request.output_dir / "blender_metrics.json"
    if not metrics_path.is_file():
        raise BlenderOpsError(f"Blender 未产出指标文件: {metrics_path}")

    try:
        payload = json.loads(metrics_path.read_text(encoding="utf-8"))
        return BlenderStandardizeResult.model_validate(payload)
    except Exception as exc:
        raise BlenderOpsError(f"解析 blender_metrics.json 失败 ({metrics_path}): {exc}") from exc


def standardize_from_ingest(
    baseline: IngestBaselineReport,
    output_dir: Path,
    target_faces: int = 5000,
    source_up: CoordinateSystem | None = None,
    skip_render: bool = False,
    crop_ground: bool = False,
    blender_bin: str | None = None,
) -> BlenderStandardizeResult:
    """衔接 Step 1 基线报告自动执行 Blender 标准化（兼容单品与 assembly.yaml 多部件）。

    Args:
        baseline: Step 1 产出的 `IngestBaselineReport`。
        output_dir: 标准化输出目录。
        target_faces: 目标面数预算。
        source_up: 显式指定源朝上轴向；未指定时对 `.glb/.gltf` 默认 `Y-up`，装配体取 YAML 声明。
        skip_render: 是否跳过 4 视角渲染。
        blender_bin: 可选 Blender 可执行文件路径覆盖。

    Returns:
        BlenderStandardizeResult: 单品或汇总后的多部件标准化结果。
    """
    scale = baseline.unit_sniff.recommended_scale_factor

    if baseline.assembly_spec is not None:
        spec = baseline.assembly_spec
        asm_dir = Path(baseline.input_path).parent
        resolved_up = source_up or spec.source_coordinate_system
        part_results: dict[str, BlenderStandardizeResult] = {}
        total_verts = 0
        total_faces = 0
        total_removed = 0

        for idx, part in enumerate(spec.parts):
            part_out = output_dir / "parts" / part.name
            # 多部件装配体必须关闭 center_xy，以保留柜体与门板之间的相对关节装配坐标
            req = BlenderStandardizeRequest(
                input_path=(asm_dir / part.mesh_path).resolve(),
                output_dir=part_out,
                scale_factor=scale,
                target_faces=target_faces,
                source_up=resolved_up,
                skip_render=skip_render or (idx > 0),
                center_xy=False,
            )
            res = run_blender_standardize(req, blender_bin=blender_bin)
            part_results[part.name] = res
            total_verts += res.after_vertices
            total_faces += res.after_faces
            total_removed += res.removed_floaters

        first_part = next(iter(part_results.values()))
        return BlenderStandardizeResult(
            input_path=baseline.input_path,
            output_dir=str(output_dir),
            after_vertices=total_verts,
            after_faces=total_faces,
            removed_floaters=total_removed,
            z_min_offset_m=first_part.z_min_offset_m,
            extents_m=first_part.extents_m,
            visual_glb=first_part.visual_glb,
            visual_obj=first_part.visual_obj,
            textures=sorted({t for r in part_results.values() for t in r.textures}),
            previews=first_part.previews,
            part_results=part_results,
        )

    inferred_up: CoordinateSystem = source_up or (
        "Y-up" if baseline.input_format in {"glb", "gltf"} else "Z-up"
    )
    req = BlenderStandardizeRequest(
        input_path=Path(baseline.input_path),
        output_dir=output_dir,
        scale_factor=scale,
        target_faces=target_faces,
        source_up=inferred_up,
        skip_render=skip_render,
        center_xy=True,
        crop_ground=crop_ground,
    )
    return run_blender_standardize(req, blender_bin=blender_bin)
