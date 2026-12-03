"""
模块名称：src/simdeliver/harbor/mutator.py

功能概述：
    - 实现「可控缺陷逆向注入器（Controlled Defect Mutator）」，从总仓已验证的干净 3D 资产快照逆向合成
      不同难度档位（`EASY` / `MEDIUM` / `HARD` / `FRONTIER`）的 Harbor 工程考题输入
    - 解决初创团队早期高质量精修母本有限，但需向多家模型厂商快速交付成百上千道分级长程大题的产能瓶颈

对外接口清单 (Public Interfaces)：
    - Func `build_mutation_recipe(tier: DifficultyTier, seed: int = 42, is_articulated: bool = False) -> MutationRecipe`
    - Func `mutate_clean_package(clean_dir: Path, output_raw_dir: Path, recipe: MutationRecipe) -> dict[str, Any]`

独立运行方式 (Standalone Execution)：
    纯库模块，通过 import 调用。
"""

from __future__ import annotations

import logging
import math
import random
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import numpy as np
import trimesh

from simdeliver.harbor.models import DifficultyTier, MutationRecipe

__all__ = [
    "build_mutation_recipe",
    "mutate_clean_package",
]

logger = logging.getLogger(__name__)

# 物理与几何逆向扰动常量（尺度倍率：无量纲，角度：弧度 rad，离群面偏移：米 m）
MM_SCALE_FACTOR = 1000.0
Y_UP_FLIP_RAD = -math.pi / 2.0
CLUTTER_OFFSET_Z_M = -0.18
DEFAULT_JOINT_PERTURB_RAD = 0.75


def build_mutation_recipe(
    tier: DifficultyTier = "MEDIUM",
    seed: int = 42,
    is_articulated: bool = False,
) -> MutationRecipe:
    """按目标难度档位生成确定性逆向病灶注入配方。

    Args:
        tier: 题目难度档位（`EASY` / `MEDIUM` / `HARD` / `FRONTIER`）。
        seed: 随机数种子，保障考题裂变 100% 可复现。
        is_articulated: 目标资产是否包含可动关节。

    Returns:
        MutationRecipe: 包含尺度、轴向、贴图、碰撞体与关节扰动参数的配方对象。
    """
    if tier == "EASY":
        return MutationRecipe(
            tier=tier,
            seed=seed,
            scale_factor=MM_SCALE_FACTOR,
            rotate_x_rad=Y_UP_FLIP_RAD,
            corrupt_texture_case=False,
            strip_convex_collisions=False,
            inject_ground_clutter=False,
            perturb_joint_axis_rad=0.0,
        )
    if tier == "MEDIUM":
        return MutationRecipe(
            tier=tier,
            seed=seed,
            scale_factor=MM_SCALE_FACTOR,
            rotate_x_rad=Y_UP_FLIP_RAD,
            corrupt_texture_case=True,
            strip_convex_collisions=True,
            inject_ground_clutter=False,
            perturb_joint_axis_rad=0.0,
        )
    return MutationRecipe(
        tier=tier,
        seed=seed,
        scale_factor=MM_SCALE_FACTOR,
        rotate_x_rad=Y_UP_FLIP_RAD,
        corrupt_texture_case=True,
        strip_convex_collisions=True,
        inject_ground_clutter=True,
        perturb_joint_axis_rad=DEFAULT_JOINT_PERTURB_RAD if is_articulated else 0.0,
    )


def mutate_clean_package(
    clean_dir: Path,
    output_raw_dir: Path,
    recipe: MutationRecipe,
) -> dict[str, Any]:
    """在干净资产副本上按配方注入真实三维工程病灶，生成沙箱初始待修工作区。

    Args:
        clean_dir: 从总仓物化的干净资产版本目录。
        output_raw_dir: 目标待修考题输出目录（如 `/workspace/raw`）。
        recipe: 逆向破损配方。

    Returns:
        dict[str, Any]: 实际注入的病灶明细摘要（供题目元数据留底，不暴露给 Agent）。
    """
    rng = random.Random(recipe.seed)
    src = clean_dir.resolve()
    dst = output_raw_dir.resolve()
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst)

    # 移除标准答案报告与契约文件，防止 Agent 直接抄袭现成校验结果
    for secret_name in ("quality_report.json", "QUALITY_REPORT.md", "QUALITY_REPORT.html", "DELIVERY_README.md", "manifest.json"):
        target = dst / secret_name
        if target.is_file():
            target.unlink()

    applied_defects: list[str] = []

    # 1. 坐标系与单位逆向变换：Z-up 米制 -> 绕 X 旋转回 Y-up 并放大至毫米尺度
    mesh_files = sorted((dst / "visual").glob("*.obj")) if (dst / "visual").is_dir() else []
    if not mesh_files and (dst / "parts").is_dir():
        mesh_files = sorted((dst / "parts").rglob("visual.obj"))

    for m_path in mesh_files:
        _mutate_single_mesh(
            m_path,
            scale_factor=recipe.scale_factor,
            rotate_x_rad=recipe.rotate_x_rad,
            inject_clutter=recipe.inject_ground_clutter,
            rng=rng,
        )
    if mesh_files and (recipe.scale_factor != 1.0 or abs(recipe.rotate_x_rad) > 1e-6):
        applied_defects.append("SCALE_AND_AXIS_CORRUPTED")
    if mesh_files and recipe.inject_ground_clutter:
        applied_defects.append("GROUND_OUTLIER_CLUTTER_INJECTED")

    # 2. 跨平台贴图大小写错位（模拟 macOS/Windows 导出在 Linux 容器下断链）
    if recipe.corrupt_texture_case and (dst / "textures").is_dir():
        if _corrupt_texture_filenames_case(dst / "textures"):
            applied_defects.append("LINUX_TEXTURE_CASE_MISMATCH")

    # 3. 碰撞体退化：清空精细 CoACD 凸分解结果，迫使 Agent 重新做凹腔凸分解
    if recipe.strip_convex_collisions:
        if _strip_collision_hulls(dst):
            applied_defects.append("CONVEX_COLLISIONS_STRIPPED")

    # 4. 铰链关节失配（Hard / Frontier 档位）：锁死或篡改 MJCF 执行器限位导致行程失败
    if recipe.perturb_joint_axis_rad > 0.0:
        mjcf_path = dst / "mjcf" / "scene.xml"
        if mjcf_path.is_file() and _sabotage_mjcf_joints(mjcf_path):
            applied_defects.append("JOINT_TRAVEL_SABOTAGED")

    return {
        "tier": recipe.tier,
        "seed": recipe.seed,
        "applied_defects": applied_defects,
        "mutated_mesh_count": len(mesh_files),
    }


def _mutate_single_mesh(
    mesh_path: Path,
    scale_factor: float,
    rotate_x_rad: float,
    inject_clutter: bool,
    rng: random.Random,
) -> None:
    """对单个 OBJ 网格施加旋转、尺度缩放及可选底面悬浮噪点面片。"""
    loaded = trimesh.load(mesh_path, force="mesh", process=False)
    if not isinstance(loaded, trimesh.Trimesh) or len(loaded.vertices) == 0:
        return

    mesh = loaded.copy()
    # 先在米制空间注入底面下方离群残影三角面片，再统一施加旋转与毫米缩放
    if inject_clutter:
        jitter = rng.uniform(-0.02, 0.02)
        clutter_verts = np.array(
            [
                [-0.15 + jitter, -0.15, CLUTTER_OFFSET_Z_M],
                [0.15 + jitter, -0.15, CLUTTER_OFFSET_Z_M],
                [0.0, 0.15 + jitter, CLUTTER_OFFSET_Z_M - 0.01],
            ],
            dtype=np.float64,
        )
        clutter_faces = np.array([[0, 1, 2]], dtype=np.int64)
        clutter_mesh = trimesh.Trimesh(vertices=clutter_verts, faces=clutter_faces, process=False)
        mesh = trimesh.util.concatenate([mesh, clutter_mesh])

    if abs(rotate_x_rad) > 1e-6:
        rot = trimesh.transformations.rotation_matrix(rotate_x_rad, [1.0, 0.0, 0.0])
        mesh.apply_transform(rot)
    if abs(scale_factor - 1.0) > 1e-6:
        mesh.apply_scale(scale_factor)

    mesh.export(mesh_path)


def _corrupt_texture_filenames_case(textures_dir: Path) -> bool:
    """将首张贴图文件名翻转大小写（保留原 MJCF/USD 内小写引用），制造 Linux 大小写敏感断链。"""
    tex_files = sorted(p for p in textures_dir.iterdir() if p.is_file())
    if not tex_files:
        return False
    target = tex_files[0]
    swapped_stem = target.stem.upper() if target.stem != target.stem.upper() else f"{target.stem}_MixedCase"
    new_name = f"{swapped_stem}{target.suffix.upper()}"
    if new_name == target.name:
        return False
    # macOS APFS 默认大小写不敏感，直接 rename 同字母异大小写可能被忽略，故经临时名两步重命名
    tmp_path = target.with_name(f".__case_swap_tmp_{target.name}")
    target.rename(tmp_path)
    tmp_path.rename(target.with_name(new_name))
    return True


def _strip_collision_hulls(pkg_dir: Path) -> bool:
    """删除多凸包分解网格，模拟缺少有效碰撞体或凹口封死的半成品包。"""
    removed = False
    col_dir = pkg_dir / "collisions"
    if col_dir.is_dir():
        for f in col_dir.glob("*.obj"):
            f.unlink()
            removed = True
    parts_dir = pkg_dir / "parts"
    if parts_dir.is_dir():
        for f in parts_dir.rglob("hull_*.obj"):
            f.unlink()
            removed = True
    return removed


def _sabotage_mjcf_joints(mjcf_path: Path) -> bool:
    """篡改 MJCF 中关节限位至近零区间，模拟铰链卡死故障供 Hard 档大题排障。"""
    try:
        tree = ET.parse(mjcf_path)
        root = tree.getroot()
        mutated = False
        for jnt in root.iter("joint"):
            if "range" in jnt.attrib:
                jnt.set("range", "0.0 0.0001")
                mutated = True
        for act in root.iter("position"):
            if "ctrlrange" in act.attrib:
                act.set("ctrlrange", "0.0 0.0001")
                mutated = True
        if mutated:
            tree.write(mjcf_path, encoding="utf-8", xml_declaration=True)
        return mutated
    except Exception as exc:  # noqa: BLE001
        logger.warning("篡改 MJCF 关节参数失败 %s: %s", mjcf_path, exc)
        return False
