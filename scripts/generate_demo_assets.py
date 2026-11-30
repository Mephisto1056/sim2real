#!/usr/bin/env python3
"""
模块名称：scripts/generate_demo_assets.py

功能概述：
    - 生成模拟上游扫描/重建通病的合成粗模测试集，免除前道重建依赖
    - 产出三类典型资产：带 Y-up/悬空/悬浮噪点的凹口马克杯 (.glb)、毫米级异常储物盒 (.obj+.mtl+贴图)、分体铰链门小柜子 (assembly.yaml)

对外接口清单 (Public Interfaces)：
    - Func `build_concave_mug_mesh(seed: int = 42) -> trimesh.Trimesh`: 构建带上游缺陷的凹口马克杯网格
    - Func `build_mm_storage_box_mesh() -> trimesh.Trimesh`: 构建毫米单位异常的凹腔储物盒网格
    - Func `build_cabinet_part_meshes() -> tuple[trimesh.Trimesh, trimesh.Trimesh]`: 构建柜体与铰链门网格
    - Func `generate_all_demo_assets(output_dir: Path) -> list[Path]`: 一键生成全部示例粗模至目标目录

独立运行方式 (Standalone Execution)：
    python scripts/generate_demo_assets.py --output-dir sample_data/synthetic_upstream
"""

from __future__ import annotations

import argparse
import logging
from pathlib import Path

import numpy as np
import trimesh
import yaml
from PIL import Image

__all__ = [
    "build_concave_mug_mesh",
    "build_mm_storage_box_mesh",
    "build_cabinet_part_meshes",
    "generate_all_demo_assets",
    "build_arg_parser",
    "main",
]

logger = logging.getLogger(__name__)

DEFAULT_OUTPUT_DIR = Path("sample_data/synthetic_upstream")


def build_concave_mug_mesh(seed: int = 42) -> trimesh.Trimesh:
    """构建带典型上游扫描缺陷的凹口陶瓷马克杯（Y-up、原点悬空 +0.18m、含 5 块悬浮噪点）。

    说明：先在标准 Z-up 米制坐标系下构建空心杯身与把手，随后绕 X 轴旋转 -90°
    转为 Y-up 并整体抬升原点，以真实模拟 Scaniverse/Polycam 常见导出缺陷。

    Args:
        seed: 悬浮噪点分布随机种子。

    Returns:
        trimesh.Trimesh: 含凹腔与悬浮碎块的原始粗模。
    """
    rng = np.random.default_rng(seed)

    # 在 Z-up 米制下构建由底盘 + 环形壁面组成的中空杯身（外半径 0.045m，内半径 0.038m，高 0.10m）
    base = trimesh.creation.cylinder(radius=0.045, height=0.010, sections=32)
    base.apply_translation([0.0, 0.0, 0.005])

    wall = trimesh.creation.annulus(r_min=0.038, r_max=0.045, height=0.090, sections=32)
    wall.apply_translation([0.0, 0.0, 0.055])

    # 构建 C 形侧把手（由三段小圆柱拼接）
    handle_top = trimesh.creation.cylinder(radius=0.006, height=0.028, sections=12)
    handle_top.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2.0, [0, 1, 0]))
    handle_top.apply_translation([0.055, 0.0, 0.080])

    handle_bot = trimesh.creation.cylinder(radius=0.006, height=0.028, sections=12)
    handle_bot.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2.0, [0, 1, 0]))
    handle_bot.apply_translation([0.055, 0.0, 0.030])

    handle_vert = trimesh.creation.cylinder(radius=0.006, height=0.056, sections=12)
    handle_vert.apply_translation([0.068, 0.0, 0.055])

    parts: list[trimesh.Trimesh] = [base, wall, handle_top, handle_bot, handle_vert]

    # 注入 5 块孤立悬浮噪点碎块（4 面微粒四面体），模拟扫描背景残留
    tet_verts = np.array(
        [
            [0.0, 0.0, 0.0],
            [0.005, 0.0, 0.0],
            [0.0025, 0.004, 0.0],
            [0.0025, 0.0015, 0.004],
        ]
    )
    tet_faces = np.array([[0, 2, 1], [0, 1, 3], [1, 2, 3], [2, 0, 3]])
    for _ in range(5):
        floater = trimesh.Trimesh(vertices=tet_verts.copy(), faces=tet_faces.copy())
        offset = rng.uniform(low=[-0.08, -0.08, 0.13], high=[0.08, 0.08, 0.18])
        floater.apply_translation(offset)
        parts.append(floater)

    mug = trimesh.util.concatenate(parts)

    # 故意转换为 Y-up（绕 X 轴旋转 -90°）并抬升 0.18m 制造原点悬空缺陷
    rot_z_to_y = trimesh.transformations.rotation_matrix(-np.pi / 2.0, [1.0, 0.0, 0.0])
    mug.apply_transform(rot_z_to_y)
    mug.apply_translation([0.02, 0.18, -0.01])

    mug.visual.face_colors = np.tile([215, 225, 235, 255], (len(mug.faces), 1))
    return mug


def build_mm_storage_box_mesh() -> trimesh.Trimesh:
    """构建毫米单位异常的凹腔储物盒（原始尺寸 240 x 180 x 120，对应 0.24m x 0.18m x 0.12m）。

    Returns:
        trimesh.Trimesh: 毫米尺度且无底归零的敞口储物盒网格。
    """
    outer_x, outer_y, outer_z = 240.0, 180.0, 120.0
    thickness = 10.0

    bottom = trimesh.creation.box(extents=[outer_x, outer_y, thickness])
    bottom.apply_translation([0.0, 0.0, thickness / 2.0])

    wall_front = trimesh.creation.box(extents=[outer_x, thickness, outer_z - thickness])
    wall_front.apply_translation([0.0, -(outer_y - thickness) / 2.0, (outer_z + thickness) / 2.0])

    wall_back = trimesh.creation.box(extents=[outer_x, thickness, outer_z - thickness])
    wall_back.apply_translation([0.0, (outer_y - thickness) / 2.0, (outer_z + thickness) / 2.0])

    wall_left = trimesh.creation.box(extents=[thickness, outer_y - 2 * thickness, outer_z - thickness])
    wall_left.apply_translation([-(outer_x - thickness) / 2.0, 0.0, (outer_z + thickness) / 2.0])

    wall_right = trimesh.creation.box(extents=[thickness, outer_y - 2 * thickness, outer_z - thickness])
    wall_right.apply_translation([(outer_x - thickness) / 2.0, 0.0, (outer_z + thickness) / 2.0])

    box_mesh = trimesh.util.concatenate([bottom, wall_front, wall_back, wall_left, wall_right])
    # 故意平移制造底面未归零
    box_mesh.apply_translation([0.0, 0.0, 15.0])
    return box_mesh


def build_cabinet_part_meshes() -> tuple[trimesh.Trimesh, trimesh.Trimesh]:
    """构建 Z-up 米制分体铰链门小柜子的柜体与门板网格（单位：米 m）。

    柜体尺寸：宽 0.50m (X) × 深 0.40m (Y) × 高 0.70m (Z)，底面位于 Z=0。
    门板尺寸：宽 0.46m × 厚 0.02m × 高 0.66m，铰链位于左前侧 (-0.23, -0.20, 0.35)。

    Returns:
        tuple[trimesh.Trimesh, trimesh.Trimesh]: `(cabinet_body, cabinet_door)`。
    """
    width, depth, height = 0.50, 0.40, 0.70
    wall = 0.02

    bottom = trimesh.creation.box(extents=[width, depth, wall])
    bottom.apply_translation([0.0, 0.0, wall / 2.0])

    top = trimesh.creation.box(extents=[width, depth, wall])
    top.apply_translation([0.0, 0.0, height - wall / 2.0])

    back = trimesh.creation.box(extents=[width, wall, height - 2 * wall])
    back.apply_translation([0.0, depth / 2.0 - wall / 2.0, height / 2.0])

    left = trimesh.creation.box(extents=[wall, depth - wall, height - 2 * wall])
    left.apply_translation([-width / 2.0 + wall / 2.0, -wall / 2.0, height / 2.0])

    right = trimesh.creation.box(extents=[wall, depth - wall, height - 2 * wall])
    right.apply_translation([width / 2.0 - wall / 2.0, -wall / 2.0, height / 2.0])

    body = trimesh.util.concatenate([bottom, top, back, left, right])
    body.visual.face_colors = np.tile([180, 140, 95, 255], (len(body.faces), 1))

    door = trimesh.creation.box(extents=[width - 2 * wall, wall, height - 2 * wall])
    door.apply_translation([0.0, -depth / 2.0 + wall / 2.0, height / 2.0])
    door.visual.face_colors = np.tile([150, 110, 70, 255], (len(door.faces), 1))

    return body, door


def generate_all_demo_assets(output_dir: Path) -> list[Path]:
    """在目标目录生成全套测试粗模与装配配置文件。

    Args:
        output_dir: 输出根目录（默认 `sample_data/synthetic_upstream`）。

    Returns:
        list[Path]: 生成的核心入口文件路径列表。
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    generated: list[Path] = []

    # 1. 凹口马克杯 (.glb)
    mug_path = output_dir / "mug_raw.glb"
    mug_mesh = build_concave_mug_mesh()
    mug_mesh.export(mug_path)
    generated.append(mug_path)

    # 2. 毫米单位储物盒 (.obj + .mtl + textures/cardboard.png)
    box_dir = output_dir / "storage_box_mm"
    tex_dir = box_dir / "textures"
    tex_dir.mkdir(parents=True, exist_ok=True)
    _write_solid_texture(tex_dir / "cardboard.png", rgb=(196, 162, 118))

    box_obj_path = box_dir / "box_mm_raw.obj"
    box_mtl_path = box_dir / "box_mm_raw.mtl"
    box_mesh = build_mm_storage_box_mesh()
    _export_obj_with_mtl(box_mesh, box_obj_path, box_mtl_path, "textures/cardboard.png")
    generated.append(box_obj_path)

    # 3. 分体铰链门小柜子 (assembly.yaml + parts)
    cab_dir = output_dir / "articulated_cabinet"
    cab_dir.mkdir(parents=True, exist_ok=True)
    body_mesh, door_mesh = build_cabinet_part_meshes()
    body_path = cab_dir / "cabinet_body.obj"
    door_path = cab_dir / "cabinet_door.obj"
    body_mesh.export(body_path)
    door_mesh.export(door_path)

    assembly_payload = {
        "asset_id": "cabinet_001",
        "category": "articulated_furniture",
        "source_coordinate_system": "Z-up",
        "parts": [
            {
                "name": "cabinet_body",
                "mesh_path": "cabinet_body.obj",
                "material": "oak_wood",
                "fixed": True,
            },
            {
                "name": "cabinet_door",
                "mesh_path": "cabinet_door.obj",
                "material": "oak_wood",
                "fixed": False,
            },
        ],
        "joints": [
            {
                "name": "door_hinge",
                "joint_type": "revolute",
                "parent": "cabinet_body",
                "child": "cabinet_door",
                "axis": [0.0, 0.0, -1.0],
                "origin": [-0.23, -0.19, 0.35],
                "limits": [0.0, 1.5708],
                "damping": 0.8,
            }
        ],
    }
    assembly_path = cab_dir / "assembly.yaml"
    assembly_path.write_text(
        yaml.safe_dump(assembly_payload, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    generated.append(assembly_path)

    logger.info("已生成 %d 套上游合成粗模至: %s", len(generated), output_dir)
    return generated


def _write_solid_texture(path: Path, rgb: tuple[int, int, int]) -> None:
    """生成简易纹理贴图文件，用于验证 `.mtl` 相对路径与大小写检查。"""
    img = Image.new("RGB", (64, 64), color=rgb)
    img.save(path)


def _export_obj_with_mtl(
    mesh: trimesh.Trimesh,
    obj_path: Path,
    mtl_path: Path,
    tex_rel_path: str,
) -> None:
    """导出带显式 `mtllib` 与 `map_Kd` 相对路径引用的 OBJ/MTL 文件对。"""
    mtl_content = (
        "# SimDeliver synthetic material\n"
        "newmtl cardboard_mat\n"
        "Ka 0.2 0.2 0.2\n"
        "Kd 0.8 0.8 0.8\n"
        "Ks 0.1 0.1 0.1\n"
        f"map_Kd {tex_rel_path}\n"
    )
    mtl_path.write_text(mtl_content, encoding="utf-8")

    obj_body = trimesh.exchange.obj.export_obj(mesh, include_normals=True, include_texture=False)
    header = f"mtllib {mtl_path.name}\nusemtl cardboard_mat\n"
    obj_path.write_text(header + obj_body, encoding="utf-8")


def build_arg_parser() -> argparse.ArgumentParser:
    """构建命令行参数解析器。"""
    parser = argparse.ArgumentParser(
        prog="generate_demo_assets",
        description="生成 SimDeliver 合成上游粗模测试集",
    )
    parser.add_argument(
        "--output-dir",
        "-o",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help="输出目录（默认 sample_data/synthetic_upstream）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """命令行主入口。"""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    paths = generate_all_demo_assets(args.output_dir)
    for p in paths:
        print(f"Generated: {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
