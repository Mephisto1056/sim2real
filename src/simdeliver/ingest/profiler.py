#!/usr/bin/env python3
"""
模块名称：src/simdeliver/ingest/profiler.py

功能概述：
    - 实现 Step 1 上游粗模接入与基线画像采集（支持 .glb/.gltf/.obj/.ply 单品与 assembly.yaml 可动家具）
    - 保留原始顶点与退化面（process=False），精准记录清洗前拓扑画像作为质量报告 Before 基线
    - 串联单位尺度嗅探与贴图断链/大小写预检，输出结构化 IngestBaselineReport

对外接口清单 (Public Interfaces)：
    - Func `compute_file_sha256(path: Path) -> str`: 计算文件 SHA256 指纹
    - Func `load_raw_trimesh(mesh_path: Path) -> trimesh.Trimesh`: 无损加载原始粗模网格
    - Func `profile_mesh_topology(mesh: trimesh.Trimesh) -> TopologyBaseline`: 采集清洗前拓扑基线指标
    - Func `ingest_asset(input_path: Path, asset_id: str | None = None, category: AssetCategory = "tabletop") -> IngestBaselineReport`

独立运行方式 (Standalone Execution)：
    python -m simdeliver.ingest.profiler --input sample_data/synthetic_upstream/mug_raw.glb --category tabletop
"""

from __future__ import annotations

import argparse
import hashlib
import logging
from pathlib import Path

import numpy as np
import trimesh
import yaml

from simdeliver.ingest.models import (
    AssemblySpec,
    IngestBaselineReport,
    IngestError,
    TextureLinkReport,
    TopologyBaseline,
)
from simdeliver.ingest.sniffer import check_texture_and_material_links, sniff_unit_and_scale
from simdeliver.models.common import AssetCategory

__all__ = [
    "compute_file_sha256",
    "load_raw_trimesh",
    "profile_mesh_topology",
    "ingest_asset",
    "build_arg_parser",
    "main",
]

logger = logging.getLogger(__name__)

SUPPORTED_MESH_EXTENSIONS = frozenset({".glb", ".gltf", ".obj", ".ply", ".fbx"})
DEGENERATE_AREA_THRESHOLD = 1e-12
# 连通块面数占总面数不足 2% 且少于 20 个面时，判定为疑似悬浮噪点碎块
FLOATER_MAX_FACE_RATIO = 0.02
FLOATER_MIN_FACE_COUNT = 20


def compute_file_sha256(path: Path) -> str:
    """流式计算本地文件的 64 位小写 SHA-256 十六进制摘要。

    Args:
        path: 目标文件路径。

    Returns:
        str: 小写 SHA-256 字符串。
    """
    hasher = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def load_raw_trimesh(mesh_path: Path) -> trimesh.Trimesh:
    """无损加载上游粗模为单个 `trimesh.Trimesh`，保留原始缺陷用于 Before 基线统计。

    Args:
        mesh_path: `.glb` / `.gltf` / `.obj` / `.ply` 网格文件路径。

    Returns:
        trimesh.Trimesh: 原始合并后的三角网格（未自动合并顶点或剔除退化面）。

    Raises:
        IngestError: 文件不存在、格式不支持或无法解析有效三角面时抛出。
    """
    if not mesh_path.is_file():
        raise IngestError(f"输入网格文件不存在: {mesh_path}")

    ext = mesh_path.suffix.lower()
    if ext not in SUPPORTED_MESH_EXTENSIONS:
        raise IngestError(f"不支持的网格格式 '{ext}'，仅支持: {sorted(SUPPORTED_MESH_EXTENSIONS)}")

    # 必须传 process=False：trimesh 默认 process=True 会静默合并重叠顶点并剔除退化面，
    # 导致 Step 1 无法真实观测上游粗模的原始面数、退化面数等 Before 基线指标。
    try:
        loaded = trimesh.load(mesh_path, process=False)
    except Exception as exc:
        raise IngestError(f"无法解析网格文件 {mesh_path}: {exc}") from exc

    if isinstance(loaded, trimesh.Trimesh):
        mesh = loaded
    elif isinstance(loaded, trimesh.Scene):
        mesh = _scene_to_raw_trimesh(loaded)
    else:
        raise IngestError(f"无法将 {mesh_path} 解析为 Trimesh 对象（实际类型: {type(loaded).__name__}）")

    if len(mesh.faces) == 0 or len(mesh.vertices) == 0:
        raise IngestError(f"网格文件不包含有效顶点或三角面: {mesh_path}")

    return mesh


def _scene_to_raw_trimesh(scene: trimesh.Scene) -> trimesh.Trimesh:
    """将 `trimesh.Scene` 中的所有节点几何体按节点变换矩阵合并为单一原始网格。"""
    meshes: list[trimesh.Trimesh] = []
    for node_name in scene.graph.nodes_geometry:
        transform, geom_name = scene.graph[node_name]
        geom = scene.geometry.get(geom_name)
        if not isinstance(geom, trimesh.Trimesh) or len(geom.faces) == 0:
            continue
        transformed = geom.copy()
        transformed.apply_transform(transform)
        meshes.append(transformed)

    if not meshes:
        if scene.geometry:
            for geom in scene.geometry.values():
                if isinstance(geom, trimesh.Trimesh) and len(geom.faces) > 0:
                    meshes.append(geom.copy())
    if not meshes:
        return trimesh.Trimesh()
    if len(meshes) == 1:
        return meshes[0]
    return trimesh.util.concatenate(meshes)


def profile_mesh_topology(mesh: trimesh.Trimesh) -> TopologyBaseline:
    """采集原始网格的拓扑、包围盒与缺陷基线指标。

    Args:
        mesh: 待统计的 `trimesh.Trimesh` 对象（坐标系与单位保持原始输入状态）。

    Returns:
        TopologyBaseline: 包含顶点数、面数、连通块、疑似悬浮碎块、非流形边、退化面及 AABB 尺寸。
    """
    vertex_count = int(len(mesh.vertices))
    face_count = int(len(mesh.faces))

    # 统计连通块与疑似悬浮碎块
    if face_count > 0:
        components = trimesh.graph.connected_components(
            mesh.face_adjacency,
            nodes=np.arange(face_count),
            min_len=1,
        )
        connected_count = len(components)
        if connected_count <= 1:
            floating_est = 0
        else:
            sizes = sorted((len(c) for c in components), reverse=True)
            floating_est = sum(
                1
                for size in sizes[1:]
                if size < FLOATER_MIN_FACE_COUNT and (size / face_count) < FLOATER_MAX_FACE_RATIO
            )
    else:
        connected_count = 0
        floating_est = 0

    # 统计共享面数 > 2 的非流形边
    non_manifold_edges = 0
    non_manifold_ratio = 0.0
    if face_count > 0 and len(mesh.edges_sorted) > 0:
        _, edge_counts = np.unique(mesh.edges_sorted, axis=0, return_counts=True)
        non_manifold_edges = int(np.sum(edge_counts > 2))
        total_unique_edges = int(len(edge_counts))
        if total_unique_edges > 0:
            non_manifold_ratio = round(non_manifold_edges / total_unique_edges, 6)

    # 统计零面积退化面
    degenerate_faces = int(np.sum(mesh.area_faces <= DEGENERATE_AREA_THRESHOLD)) if face_count > 0 else 0

    bounds = mesh.bounds
    bounds_min = [round(float(v), 6) for v in bounds[0]]
    bounds_max = [round(float(v), 6) for v in bounds[1]]
    extents = [round(float(v), 6) for v in mesh.extents]

    is_watertight = bool(mesh.is_watertight)
    volume_raw = round(abs(float(mesh.volume)), 8) if is_watertight else None

    return TopologyBaseline(
        vertex_count=vertex_count,
        face_count=face_count,
        connected_components=connected_count,
        floating_components_estimate=floating_est,
        non_manifold_edges=non_manifold_edges,
        non_manifold_ratio=non_manifold_ratio,
        degenerate_faces=degenerate_faces,
        is_watertight=is_watertight,
        bounds_min_raw=bounds_min,
        bounds_max_raw=bounds_max,
        extents_raw=extents,
        volume_raw=volume_raw,
    )


def ingest_asset(
    input_path: Path,
    asset_id: str | None = None,
    category: AssetCategory = "tabletop",
) -> IngestBaselineReport:
    """执行 Step 1 粗模接入与初筛，产出全量基线报告。

    Args:
        input_path: 上游粗模文件（`.glb/.gltf/.obj/.ply`）或 `assembly.yaml` 路径。
        asset_id: 可选资产唯一标识；未提供时对单品取文件名主干，对装配体取 YAML 内 `asset_id`。
        category: 资产分类，用于指导单位尺度异常嗅探阈值。

    Returns:
        IngestBaselineReport: 清洗前基线报告。

    Raises:
        IngestError: 输入文件不存在、格式非法或加载失败时抛出。
    """
    resolved = input_path.resolve()
    if not resolved.is_file():
        raise IngestError(f"输入文件不存在: {resolved}")

    ext = resolved.suffix.lower()
    if ext in {".yaml", ".yml"}:
        return _ingest_assembly_yaml(resolved, asset_id_override=asset_id)

    if ext not in SUPPORTED_MESH_EXTENSIONS:
        raise IngestError(f"不支持的输入格式 '{ext}'，仅支持网格 {sorted(SUPPORTED_MESH_EXTENSIONS)} 或 assembly.yaml")

    resolved_asset_id = asset_id or resolved.stem
    mesh = load_raw_trimesh(resolved)
    topology = profile_mesh_topology(mesh)
    unit_sniff = sniff_unit_and_scale(topology.extents_raw, category=category)
    texture_links = check_texture_and_material_links(resolved)

    warnings = _collect_warnings(topology, unit_sniff.detected_unit, texture_links)

    return IngestBaselineReport(
        asset_id=resolved_asset_id,
        category=category,
        input_path=str(resolved),
        input_format=ext.lstrip("."),  # type: ignore[arg-type]
        source_sha256=compute_file_sha256(resolved),
        file_size_bytes=resolved.stat().st_size,
        is_articulated=False,
        part_count=1,
        unit_sniff=unit_sniff,
        texture_links=texture_links,
        topology=topology,
        part_baselines={},
        assembly_spec=None,
        warnings=warnings,
    )


def _ingest_assembly_yaml(yaml_path: Path, asset_id_override: str | None = None) -> IngestBaselineReport:
    """解析 `assembly.yaml` 并对其所有刚体部件执行拓扑与贴图基线采集。"""
    try:
        raw_data = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
        spec = AssemblySpec.model_validate(raw_data)
    except Exception as exc:
        raise IngestError(f"解析 assembly.yaml 失败 ({yaml_path}): {exc}") from exc

    resolved_asset_id = asset_id_override or spec.asset_id
    part_baselines: dict[str, TopologyBaseline] = {}
    all_meshes: list[trimesh.Trimesh] = []
    merged_links = TextureLinkReport(is_complete=True)

    for part in spec.parts:
        part_mesh_path = (yaml_path.parent / part.mesh_path).resolve()
        mesh = load_raw_trimesh(part_mesh_path)
        all_meshes.append(mesh)
        part_baselines[part.name] = profile_mesh_topology(mesh)

        part_links = check_texture_and_material_links(part_mesh_path)
        merged_links = _merge_texture_reports(merged_links, part_links)

    combined_mesh = all_meshes[0] if len(all_meshes) == 1 else trimesh.util.concatenate(all_meshes)
    combined_topology = profile_mesh_topology(combined_mesh)
    unit_sniff = sniff_unit_and_scale(combined_topology.extents_raw, category=spec.category)
    warnings = _collect_warnings(combined_topology, unit_sniff.detected_unit, merged_links)

    return IngestBaselineReport(
        asset_id=resolved_asset_id,
        category=spec.category,
        input_path=str(yaml_path),
        input_format="assembly_yaml",
        source_sha256=compute_file_sha256(yaml_path),
        file_size_bytes=yaml_path.stat().st_size,
        is_articulated=len(spec.joints) > 0,
        part_count=len(spec.parts),
        unit_sniff=unit_sniff,
        texture_links=merged_links,
        topology=combined_topology,
        part_baselines=part_baselines,
        assembly_spec=spec,
        warnings=warnings,
    )


def _merge_texture_reports(acc: TextureLinkReport, item: TextureLinkReport) -> TextureLinkReport:
    """合并多个部件的贴图引用检查报告。"""
    return TextureLinkReport(
        mtl_files_checked=acc.mtl_files_checked + item.mtl_files_checked,
        referenced_files=acc.referenced_files + item.referenced_files,
        missing_files=acc.missing_files + item.missing_files,
        absolute_paths=acc.absolute_paths + item.absolute_paths,
        case_mismatch_files=acc.case_mismatch_files + item.case_mismatch_files,
        embedded_texture_count=acc.embedded_texture_count + item.embedded_texture_count,
        is_complete=acc.is_complete and item.is_complete,
    )


def _collect_warnings(
    topology: TopologyBaseline,
    detected_unit: str,
    texture_links: TextureLinkReport,
) -> list[str]:
    """根据基线指标汇总需要交由后续 Step 2 / Doctor 修复的告警。"""
    warnings: list[str] = []
    if detected_unit != "meter":
        warnings.append(f"检测到非米制单位 ({detected_unit})，需在标准化阶段执行尺度归一化。")
    if topology.floating_components_estimate > 0:
        warnings.append(f"检测到 {topology.floating_components_estimate} 个疑似悬浮碎块，需在 Step 2 清理。")
    if topology.degenerate_faces > 0:
        warnings.append(f"检测到 {topology.degenerate_faces} 个零面积退化面。")
    if topology.non_manifold_edges > 0:
        warnings.append(f"检测到 {topology.non_manifold_edges} 条非流形边。")
    if texture_links.missing_files:
        warnings.append(f"存在 {len(texture_links.missing_files)} 个缺失贴图/材质文件。")
    if texture_links.absolute_paths:
        warnings.append(f"存在 {len(texture_links.absolute_paths)} 个宿主机绝对路径引用。")
    if texture_links.case_mismatch_files:
        warnings.append(
            f"存在 {len(texture_links.case_mismatch_files)} 个跨平台大小写失配引用（Linux 环境下将断链）。"
        )
    return warnings


def build_arg_parser() -> argparse.ArgumentParser:
    """构建独立运行参数解析器。"""
    parser = argparse.ArgumentParser(
        prog="simdeliver-ingest",
        description="Step 1: 上游粗模接入、单位嗅探、贴图检查与拓扑基线画像工具",
    )
    parser.add_argument("--input", "-i", type=Path, required=True, help="粗模文件或 assembly.yaml 路径")
    parser.add_argument("--asset-id", type=str, default=None, help="可选资产 ID")
    parser.add_argument(
        "--category",
        type=str,
        default="tabletop",
        choices=["tabletop", "articulated_furniture", "scene", "other"],
        help="资产分类（用于单位嗅探阈值选择）",
    )
    parser.add_argument("--output", "-o", type=Path, default=None, help="可选基线报告 JSON 输出路径")
    return parser


def main(argv: list[str] | None = None) -> int:
    """独立命令行入口。"""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    report = ingest_asset(args.input, asset_id=args.asset_id, category=args.category)
    json_str = report.model_dump_json(indent=2)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json_str, encoding="utf-8")
        logger.info("基线报告已写入: %s", args.output)
    else:
        print(json_str)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
