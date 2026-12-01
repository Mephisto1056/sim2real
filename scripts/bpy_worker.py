#!/usr/bin/env python3
"""
模块名称：scripts/bpy_worker.py

功能概述：
    - Step 2 Blender Python API 无头工程化处理脚本（由 `Blender --background --factory-startup --python` 调用）
    - 执行坐标系标准化（Y-up → Z-up）、单位缩放冻结、悬浮碎块清理、重叠顶点合并、法线重算、预算减面与底面中心归零（Z=0）
    - 统一提取/复制贴图至 `./textures/` 并重写 `.mtl` 相对路径，导出 `visual/visual.glb` 与 `visual/visual.obj`
    - 自动布置三点光源与 4 个标准相机（front / side / top / iso），渲染 512x512 预览图至 `./previews/`

对外接口清单 (Public Interfaces)：
    - Func `parse_worker_args(argv: list[str]) -> argparse.Namespace`: 解析 `--` 之后的脚本参数
    - Func `standardize_in_blender(...) -> dict[str, Any]`: 在 Blender 上下文中执行全套清洗、导出与 4 视角渲染
    - Func `main(argv: list[str] | None = None) -> int`: 脚本入口

独立运行方式 (Standalone Execution)：
    /Applications/Blender.app/Contents/MacOS/Blender --background --factory-startup --python scripts/bpy_worker.py -- \\
        --input sample_data/synthetic_upstream/mug_raw.glb \\
        --output-dir deliveries/mug_raw_stage2 \\
        --scale 1.0 --target-faces 5000 --source-up Y-up
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import shutil
import sys
from pathlib import Path
from typing import Any

import bmesh
import bpy
from mathutils import Euler, Vector

__all__ = [
    "parse_worker_args",
    "standardize_in_blender",
    "main",
]

logger = logging.getLogger(__name__)

DEFAULT_TARGET_FACES = 5000
DEFAULT_PREVIEW_SIZE = 512
FLOATER_MAX_FACE_COUNT = 50
FLOATER_MAX_FACE_RATIO = 0.05
FLOATER_MAX_AREA_RATIO = 0.03
GROUND_BAND_M = 0.022
GROUND_CORE_MARGIN_M = 0.012
REMOVE_DOUBLES_DIST_M = 1e-5


def parse_worker_args(argv: list[str]) -> argparse.Namespace:
    """解析 Blender `--` 分隔符之后传入的自定义参数。"""
    if "--" in argv:
        script_args = argv[argv.index("--") + 1 :]
    else:
        script_args = argv

    parser = argparse.ArgumentParser(
        prog="bpy_worker",
        description="SimDeliver Step 2 Blender 无头标准化与 4 视角渲染脚本",
    )
    parser.add_argument("--input", "-i", type=Path, required=True, help="输入粗模路径 (.glb/.gltf/.obj/.ply)")
    parser.add_argument("--output-dir", "-o", type=Path, required=True, help="标准化产物输出目录")
    parser.add_argument("--scale", type=float, default=1.0, help="单位归一化缩放系数（例如 mm->m 为 0.001）")
    parser.add_argument("--target-faces", type=int, default=DEFAULT_TARGET_FACES, help="减面目标面数上限")
    parser.add_argument(
        "--source-up",
        type=str,
        default="Y-up",
        choices=["Y-up", "Z-up"],
        help="输入网格原始朝上轴向（Y-up 或 Z-up）",
    )
    parser.add_argument("--preview-size", type=int, default=DEFAULT_PREVIEW_SIZE, help="预览图边长像素")
    parser.add_argument("--skip-render", action="store_true", help="跳过 4 视角渲染（仅导出标准化网格）")
    parser.add_argument("--crop-ground", action="store_true", help="裁切扫描件底部粘连的地板/桌面平面残片")
    parser.add_argument("--center-xy", action="store_true", default=True, help="将底面中心对齐至 XY 原点")
    parser.add_argument("--no-center-xy", action="store_false", dest="center_xy", help="保持原始 XY 坐标不居中")
    return parser.parse_args(script_args)


def standardize_in_blender(
    input_path: Path,
    output_dir: Path,
    scale_factor: float = 1.0,
    target_faces: int = DEFAULT_TARGET_FACES,
    source_up: str = "Y-up",
    preview_size: int = DEFAULT_PREVIEW_SIZE,
    skip_render: bool = False,
    center_xy: bool = True,
    crop_ground: bool = False,
) -> dict[str, Any]:
    """在 Blender 无头环境中完成粗模标准化、贴图固化、多格式导出与 4 视角渲染。

    Args:
        input_path: 输入粗模文件路径。
        output_dir: 输出根目录（将创建 `visual/`、`textures/`、`previews/`）。
        scale_factor: 单位缩放系数（米制为 1.0，毫米转米为 0.001）。
        target_faces: Decimate 减面目标三角面数上限。
        source_up: 原始向上轴向（`Y-up` 或 `Z-up`）。
        preview_size: 4 视角预览图分辨率（正方形像素）。
        skip_render: 是否跳过渲染（用于快速几何批处理）。
        center_xy: 是否将底面中心平移至 `(0, 0, 0)`；多部件装配体可关闭以保留相对位置。
        crop_ground: 是否自动裁切真实扫描件底部粘连的地板/桌面扫描平面。

    Returns:
        dict[str, Any]: 包含清洗后面数、剔除碎块数、Z 轴归零误差与产物路径的指标字典。
    """
    resolved_in = input_path.resolve()
    resolved_out = output_dir.resolve()
    visual_dir = resolved_out / "visual"
    textures_dir = resolved_out / "textures"
    previews_dir = resolved_out / "previews"
    visual_dir.mkdir(parents=True, exist_ok=True)
    textures_dir.mkdir(parents=True, exist_ok=True)
    previews_dir.mkdir(parents=True, exist_ok=True)

    # 重置为空白场景，避免默认 Cube/Light/Camera 污染导入资产
    bpy.ops.wm.read_factory_settings(use_empty=True)

    _import_mesh(resolved_in, source_up=source_up)
    mesh_obj = _join_imported_meshes(resolved_in.stem)

    # 应用尺度缩放并冻结变换，确保后续 bmesh 与包围盒计算均在米制 Z-up 世界坐标下进行
    if abs(scale_factor - 1.0) > 1e-9:
        mesh_obj.scale = (scale_factor, scale_factor, scale_factor)
    _apply_transforms(mesh_obj)

    # 先合并重叠顶点再分离连通块，避免 UV 接缝将同一物体误拆成上百个孤立碎片
    _clean_bmesh_topology(mesh_obj)
    if crop_ground:
        _crop_ground_plane(mesh_obj)

    mesh_obj, removed_floaters, after_components = _remove_floating_fragments(
        mesh_obj,
        drop_flat_ground=crop_ground,
    )
    _clean_bmesh_topology(mesh_obj)

    before_decimate_faces = len(mesh_obj.data.polygons)
    if target_faces > 0 and before_decimate_faces > target_faces:
        _decimate_to_budget(mesh_obj, target_faces)

    z_min_offset_m = _align_bottom_origin(mesh_obj, center_xy=center_xy)
    solidified_textures = _solidify_textures(resolved_in.parent, textures_dir)

    visual_glb = visual_dir / "visual.glb"
    visual_obj = visual_dir / "visual.obj"
    _export_visual_glb(mesh_obj, visual_glb)
    _export_visual_obj(mesh_obj, visual_obj, textures_dir)

    preview_paths: dict[str, str] = {}
    if not skip_render:
        preview_paths = _render_four_views(mesh_obj, previews_dir, resolution=preview_size)

    # 统计最终导出网格的三角面数与顶点数
    bm_eval = bmesh.new()
    bm_eval.from_mesh(mesh_obj.data)
    bmesh.ops.triangulate(bm_eval, faces=bm_eval.faces[:])
    after_faces = len(bm_eval.faces)
    after_vertices = len(bm_eval.verts)
    bm_eval.free()

    world_min, world_max = _compute_world_aabb(mesh_obj)
    extents_m = [round(float(world_max[i] - world_min[i]), 6) for i in range(3)]

    metrics: dict[str, Any] = {
        "input_path": str(resolved_in),
        "output_dir": str(resolved_out),
        "after_vertices": after_vertices,
        "after_faces": after_faces,
        "after_components": after_components,
        "removed_floaters": removed_floaters,
        "z_min_offset_m": round(float(z_min_offset_m), 6),
        "extents_m": extents_m,
        "visual_glb": str(visual_glb),
        "visual_obj": str(visual_obj),
        "textures": solidified_textures,
        "previews": preview_paths,
    }
    metrics_path = resolved_out / "blender_metrics.json"
    metrics_path.write_text(json.dumps(metrics, indent=2, ensure_ascii=False), encoding="utf-8")
    return metrics


def _import_mesh(input_path: Path, source_up: str) -> None:
    """按文件后缀调用 Blender 原生导入器，并处理 Y-up → Z-up 轴向映射。"""
    ext = input_path.suffix.lower()
    if ext in {".glb", ".gltf"}:
        # glTF 规范固定为 Y-up，Blender 导入器会自动将 +Y 转为 +Z
        bpy.ops.import_scene.gltf(filepath=str(input_path))
        return

    if ext == ".obj":
        if source_up == "Y-up":
            bpy.ops.wm.obj_import(filepath=str(input_path), forward_axis="NEGATIVE_Z", up_axis="Y")
        else:
            bpy.ops.wm.obj_import(filepath=str(input_path), forward_axis="Y", up_axis="Z")
        return

    if ext == ".ply":
        bpy.ops.wm.ply_import(filepath=str(input_path))
        if source_up == "Y-up":
            # PLY 无标准坐标系头信息，Y-up 粗模需绕 X 轴旋转 +90° 转为 Z-up
            for obj in bpy.context.scene.objects:
                if obj.type == "MESH":
                    obj.rotation_euler = Euler((math.pi / 2.0, 0.0, 0.0), "XYZ")
        return

    if ext == ".fbx":
        # Blender FBX 导入器默认自动将 FBX 轴向映射至 Z-up 世界坐标系
        bpy.ops.import_scene.fbx(filepath=str(input_path))
        return

    raise ValueError(f"不支持的 Blender 导入格式: {ext}")


def _join_imported_meshes(name: str) -> bpy.types.Object:
    """将导入场景中的所有 MESH 对象合并为单个活动对象。"""
    mesh_objs = [obj for obj in bpy.context.scene.objects if obj.type == "MESH"]
    if not mesh_objs:
        raise RuntimeError("导入场景中未找到任何 MESH 对象")

    bpy.ops.object.select_all(action="DESELECT")
    for obj in mesh_objs:
        obj.select_set(True)
    bpy.context.view_layer.objects.active = mesh_objs[0]

    if len(mesh_objs) > 1:
        bpy.ops.object.join()

    active = bpy.context.view_layer.objects.active
    active.name = name
    return active


def _apply_transforms(obj: bpy.types.Object) -> None:
    """冻结对象的位移、旋转与缩放到顶点局部坐标。"""
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)


def _crop_ground_plane(
    obj: bpy.types.Object,
    ground_band_m: float = GROUND_BAND_M,
    core_margin_m: float = GROUND_CORE_MARGIN_M,
) -> int:
    """裁切真实扫描件底部粘连的水平地板/桌面扫描平面，保留主体底部轮廓。

    工程依据：扫描件底部的地板通常远宽于物体主体 XY 投影；先基于 `z > z_min + ground_band_m`
    的上部主体计算核心 XY 包络，再裁除底部薄层中超出核心包络的裙边三角面。
    """
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    if not bm.verts or not bm.faces:
        bm.free()
        return 0

    zs = [v.co.z for v in bm.verts]
    z_min = min(zs)
    z_max = max(zs)
    height = z_max - z_min
    if height < ground_band_m * 1.5:
        bm.free()
        return 0

    # 取上部 72% 主体顶点估算核心 XY 包络，避免倾斜地板边缘顶点污染包络范围
    core_z_thresh = z_min + max(ground_band_m, height * 0.28)
    cutoff_z = z_min + max(ground_band_m, min(0.048, height * 0.26))
    core_verts = [v for v in bm.verts if v.co.z > core_z_thresh]
    if not core_verts:
        bm.free()
        return 0

    cx_min = min(v.co.x for v in core_verts) - core_margin_m
    cx_max = max(v.co.x for v in core_verts) + core_margin_m
    cy_min = min(v.co.y for v in core_verts) - core_margin_m
    cy_max = max(v.co.y for v in core_verts) + core_margin_m

    to_delete = []
    for face in bm.faces:
        center = face.calc_center_median()
        if center.z > cutoff_z:
            continue
        outside_core = (
            center.x < cx_min
            or center.x > cx_max
            or center.y < cy_min
            or center.y > cy_max
        )
        # 超出主体 XY 投影的底部面，或极薄底层近水平地面片，均视为扫描地面残片予以裁除
        is_flat_bottom = abs(face.normal.z) >= 0.85 and center.z <= (z_min + 0.012)
        if outside_core or is_flat_bottom:
            to_delete.append(face)

    deleted_count = len(to_delete)
    if deleted_count > 0 and deleted_count < len(bm.faces):
        bmesh.ops.delete(bm, geom=to_delete, context="FACES")
        # 清理失去面连接的孤立顶点
        orphan_verts = [v for v in bm.verts if not v.link_faces]
        if orphan_verts:
            bmesh.ops.delete(bm, geom=orphan_verts, context="VERTS")
        bm.to_mesh(obj.data)
        obj.data.update()
    bm.free()
    return deleted_count


def _remove_floating_fragments(
    obj: bpy.types.Object,
    drop_flat_ground: bool = False,
) -> tuple[bpy.types.Object, int, int]:
    """按连通块面数与表面积占比自适应剔除孤立悬浮噪点，返回主对象、剔除数与剩余连通块数。"""
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj

    total_faces = len(obj.data.polygons)
    if total_faces == 0:
        return obj, 0, 1

    obj_name = obj.name
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.separate(type="LOOSE")
    bpy.ops.object.mode_set(mode="OBJECT")

    parts = [o for o in bpy.context.selected_objects if o.type == "MESH"]
    if len(parts) <= 1:
        return (parts[0] if parts else obj), 0, len(parts) or 1

    def _part_area(part_obj: bpy.types.Object) -> float:
        return float(sum(p.area for p in part_obj.data.polygons))

    total_area = max(sum(_part_area(p) for p in parts), 1e-12)
    parts.sort(key=lambda o: (_part_area(o), len(o.data.polygons)), reverse=True)
    main_min_v, _ = _compute_world_aabb(parts[0])

    keep_parts: list[bpy.types.Object] = [parts[0]]
    removed = 0

    for part in parts[1:]:
        face_cnt = len(part.data.polygons)
        face_ratio = face_cnt / total_faces
        area_ratio = _part_area(part) / total_area
        p_min, p_max = _compute_world_aabb(part)
        is_thin_ground_patch = (
            drop_flat_ground
            and (p_max.z - p_min.z) < 0.025
            and p_max.z <= main_min_v.z + 0.030
            and area_ratio < 0.25
        )

        if (
            face_cnt < FLOATER_MAX_FACE_COUNT
            or (face_ratio < FLOATER_MAX_FACE_RATIO and area_ratio < FLOATER_MAX_AREA_RATIO)
            or is_thin_ground_patch
        ):
            bpy.data.objects.remove(part, do_unlink=True)
            removed += 1
        else:
            keep_parts.append(part)

    bpy.ops.object.select_all(action="DESELECT")
    for part in keep_parts:
        part.select_set(True)
    bpy.context.view_layer.objects.active = keep_parts[0]
    remaining_count = len(keep_parts)
    if len(keep_parts) > 1:
        bpy.ops.object.join()

    surviving = bpy.context.view_layer.objects.active
    surviving.name = obj_name
    return surviving, removed, remaining_count


def _clean_bmesh_topology(obj: bpy.types.Object) -> None:
    """合并重叠顶点、清理退化几何并统一重算外向法线。"""
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bmesh.ops.remove_doubles(bm, verts=bm.verts[:], dist=REMOVE_DOUBLES_DIST_M)
    bmesh.ops.dissolve_degenerate(bm, dist=1e-7, edges=bm.edges[:])
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()


def _decimate_to_budget(obj: bpy.types.Object, target_faces: int) -> None:
    """使用 COLLAPSE 模式的 Decimate 修改器将面数压缩至目标预算内。"""
    current_faces = len(obj.data.polygons)
    if current_faces <= target_faces or current_faces == 0:
        return

    ratio = max(0.05, min(1.0, target_faces / float(current_faces)))
    mod = obj.modifiers.new(name="SimDeliverDecimate", type="DECIMATE")
    mod.decimate_type = "COLLAPSE"
    mod.ratio = ratio
    mod.use_collapse_triangulate = True

    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.modifier_apply(modifier=mod.name)


def _compute_world_aabb(obj: bpy.types.Object) -> tuple[Vector, Vector]:
    """计算对象在世界坐标系下的精确 AABB 极值点。"""
    coords = [obj.matrix_world @ Vector(corner) for corner in obj.bound_box]
    min_v = Vector((min(c.x for c in coords), min(c.y for c in coords), min(c.z for c in coords)))
    max_v = Vector((max(c.x for c in coords), max(c.y for c in coords), max(c.z for c in coords)))
    return min_v, max_v


def _align_bottom_origin(obj: bpy.types.Object, center_xy: bool = True) -> float:
    """将对象底面归零至 Z=0（可选同时将底面中心对齐 XY 原点）。"""
    min_v, max_v = _compute_world_aabb(obj)
    dx = -0.5 * (min_v.x + max_v.x) if center_xy else 0.0
    dy = -0.5 * (min_v.y + max_v.y) if center_xy else 0.0
    dz = -min_v.z
    obj.location = (dx, dy, dz)
    _apply_transforms(obj)

    new_min, _ = _compute_world_aabb(obj)
    return float(new_min.z)


def _solidify_textures(source_dir: Path, textures_dir: Path) -> list[str]:
    """收集并归一化材质贴图至 `./textures/`，消除大小写与绝对路径隐患。"""
    saved_names: list[str] = []
    for img in bpy.data.images:
        if img.name in {"Render Result", "Viewer Node"}:
            continue
        raw_path = bpy.path.abspath(img.filepath) if img.filepath else ""
        safe_name = Path(raw_path).name.lower() if raw_path else f"{img.name.lower()}.png"
        if not Path(safe_name).suffix:
            safe_name = f"{safe_name}.png"
        dest_path = textures_dir / safe_name

        if img.packed_file is not None:
            img.filepath_raw = str(dest_path)
            img.save()
        elif raw_path and Path(raw_path).is_file():
            shutil.copy2(raw_path, dest_path)
        else:
            # 尝试在输入目录及 textures/ 子目录下按忽略大小写回退查找
            candidate = _find_case_insensitive_file(source_dir, Path(raw_path).name if raw_path else safe_name)
            if candidate is not None:
                shutil.copy2(candidate, dest_path)
            else:
                continue

        img.filepath = str(dest_path)
        saved_names.append(safe_name)

    return sorted(set(saved_names))


def _find_case_insensitive_file(root: Path, filename: str) -> Path | None:
    """在目录及常见 `textures/` 子目录中忽略大小写查找贴图文件。"""
    target_lower = filename.lower()
    for search_dir in (root, root / "textures", root / "Textures"):
        if not search_dir.is_dir():
            continue
        for entry in search_dir.iterdir():
            if entry.is_file() and entry.name.lower() == target_lower:
                return entry
    return None


def _export_visual_glb(obj: bpy.types.Object, dest_glb: Path) -> None:
    """导出标准化 Z-up `visual/visual.glb`。"""
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.export_scene.gltf(
        filepath=str(dest_glb),
        use_selection=True,
        export_format="GLB",
        export_yup=True,
    )


def _export_visual_obj(obj: bpy.types.Object, dest_obj: Path, textures_dir: Path) -> None:
    """导出 `visual/visual.obj` 并将 `.mtl` 中的贴图路径固化为 `../textures/<name>` 相对路径。"""
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.wm.obj_export(
        filepath=str(dest_obj),
        export_selected_objects=True,
        export_triangulated_mesh=True,
        export_materials=True,
        forward_axis="Y",
        up_axis="Z",
        path_mode="RELATIVE",
    )

    mtl_path = dest_obj.with_suffix(".mtl")
    if mtl_path.is_file():
        _rewrite_mtl_relative_textures(mtl_path, textures_dir)


def _rewrite_mtl_relative_textures(mtl_path: Path, textures_dir: Path) -> None:
    """重写 `.mtl` 中的贴图路径为统一的 `../textures/<filename>`，确保跨平台 Linux 可读。"""
    existing_map = {p.name.lower(): p.name for p in textures_dir.iterdir() if p.is_file()}
    lines: list[str] = []
    for raw_line in mtl_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        stripped = raw_line.strip()
        if stripped.lower().startswith(("map_", "bump ", "norm ", "disp ", "decal ")):
            parts = stripped.split(maxsplit=1)
            if len(parts) == 2:
                tokens = parts[1].split()
                tex_name = Path(tokens[-1].replace("\\", "/")).name.lower()
                if tex_name in existing_map:
                    tokens[-1] = f"../textures/{existing_map[tex_name]}"
                    raw_line = f"{parts[0]} {' '.join(tokens)}"
        lines.append(raw_line)
    mtl_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _select_render_engine(scene: bpy.types.Scene) -> None:
    """选择可用的渲染引擎（兼容 Blender 4.2+ BLENDER_EEVEE_NEXT 与无 GPU 回退 CYCLES CPU）。"""
    available = {
        item.identifier
        for item in bpy.types.RenderSettings.bl_rna.properties["engine"].enum_items
    }
    for candidate in ("BLENDER_EEVEE_NEXT", "BLENDER_EEVEE"):
        if candidate in available:
            scene.render.engine = candidate
            return
    _configure_cycles_cpu(scene)


def _configure_cycles_cpu(scene: bpy.types.Scene) -> None:
    """配置 Cycles CPU 低采样快速无头渲染（用于无 OpenGL/GPU 的 Linux 容器）。"""
    scene.render.engine = "CYCLES"
    if hasattr(scene, "cycles"):
        scene.cycles.device = "CPU"
        scene.cycles.samples = 16
        scene.cycles.use_denoising = False


def _render_four_views(
    obj: bpy.types.Object,
    previews_dir: Path,
    resolution: int = DEFAULT_PREVIEW_SIZE,
) -> dict[str, str]:
    """自动布置三点光源与 4 视角相机，渲染 `front / side / top / iso` 预览图。"""
    scene = bpy.context.scene
    _select_render_engine(scene)
    scene.render.resolution_x = resolution
    scene.render.resolution_y = resolution
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"

    # 配置浅灰纯色世界环境光，确保暗色材质也有清晰轮廓
    world = bpy.data.worlds.new("SimDeliverPreviewWorld")
    scene.world = world
    world.use_nodes = True
    bg_node = world.node_tree.nodes.get("Background")
    if bg_node is not None:
        bg_node.inputs[0].default_value = (0.92, 0.93, 0.95, 1.0)
        bg_node.inputs[1].default_value = 0.8

    min_v, max_v = _compute_world_aabb(obj)
    center = 0.5 * (min_v + max_v)
    diag = max(float((max_v - min_v).length), 0.1)
    dist = diag * 1.65

    _setup_three_point_lighting(center, diag)

    cam_data = bpy.data.cameras.new("PreviewCamera")
    cam_data.lens = 50.0
    cam_data.clip_start = 0.005
    cam_data.clip_end = max(100.0, dist * 10.0)
    cam_obj = bpy.data.objects.new("PreviewCamera", cam_data)
    scene.collection.objects.link(cam_obj)
    scene.camera = cam_obj

    view_offsets = {
        "front": Vector((0.0, -dist, diag * 0.15)),
        "side": Vector((dist, 0.0, diag * 0.15)),
        "top": Vector((0.0, -1e-4, dist)),
        "iso": Vector((dist * 0.72, -dist * 0.72, dist * 0.58)),
    }

    rendered: dict[str, str] = {}
    for view_name, offset in view_offsets.items():
        cam_obj.location = center + offset
        direction = (center - cam_obj.location).normalized()
        cam_obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()

        out_png = previews_dir / f"{view_name}.png"
        scene.render.filepath = str(out_png)
        try:
            bpy.ops.render.render(write_still=True)
        except RuntimeError as exc:
            # 无头 Linux 容器无 DISPLAY/OpenGL 时 EEVEE 可能失败，自动降级至 Cycles CPU
            if scene.render.engine != "CYCLES":
                logger.warning("EEVEE 渲染失败 (%s)，自动回退至 CYCLES CPU 渲染", exc)
                _configure_cycles_cpu(scene)
                bpy.ops.render.render(write_still=True)
            else:
                raise
        rendered[view_name] = str(out_png)

    return rendered


def _setup_three_point_lighting(center: Vector, scale: float) -> None:
    """围绕目标中心创建主光、辅光与背光三点照明。"""
    lights = [
        ("KeyLight", Vector((scale * 2.0, -scale * 2.0, scale * 2.5)), 80.0 * max(scale, 0.2)),
        ("FillLight", Vector((-scale * 2.0, -scale * 1.5, scale * 1.2)), 40.0 * max(scale, 0.2)),
        ("RimLight", Vector((0.0, scale * 2.2, scale * 1.8)), 50.0 * max(scale, 0.2)),
    ]
    for name, offset, energy in lights:
        light_data = bpy.data.lights.new(name=name, type="POINT")
        light_data.energy = energy
        light_obj = bpy.data.objects.new(name=name, object_data=light_data)
        light_obj.location = center + offset
        bpy.context.scene.collection.objects.link(light_obj)


def main(argv: list[str] | None = None) -> int:
    """Blender 脚本主入口。"""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    args = parse_worker_args(sys.argv if argv is None else argv)
    metrics = standardize_in_blender(
        input_path=args.input,
        output_dir=args.output_dir,
        scale_factor=args.scale,
        target_faces=args.target_faces,
        source_up=args.source_up,
        preview_size=args.preview_size,
        skip_render=args.skip_render,
        center_xy=args.center_xy,
        crop_ground=args.crop_ground,
    )
    print(json.dumps(metrics, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
