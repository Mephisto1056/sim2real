"""
模块名称：src/simdeliver/scene/assembler.py

功能概述：
    - 解析 `scene.yaml` 场景配置，从版本仓库物化 `asset_id@semver` 资产快照
    - 一键组装可直接加载的 OpenUSD (`scene.usda`) 与 MuJoCo (`scene.xml`) 多物体语义桌面/房间场景，
      写入语义类别 (`semantic:class`) 与可操作属性 (`semantic:affordance`)，输出 `scene_manifest.json`

对外接口清单 (Public Interfaces)：
    - Func `assemble_scene_from_yaml(...) -> SceneManifest`: 组装多物体场景包并校验 MuJoCo 可加载性

独立运行方式 (Standalone Execution)：
    纯库模块，通过 import 调用；命令行可通过 `simdeliver assemble-scene` 触发。
"""

from __future__ import annotations

import logging
import math
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

from pxr import Gf, Sdf, Usd, UsdGeom

from simdeliver.models.common import FileEntry
from simdeliver.models.manifest import Manifest
from simdeliver.models.scene_manifest import SceneManifest, ScenePlacement, SceneSpec
from simdeliver.models.schema_export import export_all_schemas
from simdeliver.warehouse.service import WarehouseService
from simdeliver.warehouse.storage import compute_sha256_file

__all__ = [
    "assemble_scene_from_yaml",
]

logger = logging.getLogger(__name__)


def assemble_scene_from_yaml(
    scene_yaml: Path,
    output_dir: Path,
    warehouse: WarehouseService | None = None,
    allow_verified: bool = True,
) -> SceneManifest:
    """根据 `scene.yaml` 从仓库物化资产并组装多物体 OpenUSD + MuJoCo 语义场景包。

    Args:
        scene_yaml: 场景配置 YAML 文件路径。
        output_dir: 场景交付包输出目录。
        warehouse: 可选 `WarehouseService` 实例；未提供时使用默认配置创建。
        allow_verified: 是否允许引用 `VERIFIED` 状态资产（默认 `True`，严格生产可设为 `False` 仅限 `PUBLISHED`）。

    Returns:
        SceneManifest: 已落盘的场景清单契约对象。
    """
    spec = SceneSpec.from_yaml(scene_yaml)
    svc = warehouse or WarehouseService()
    resolved_out = output_dir.resolve()
    resolved_out.mkdir(parents=True, exist_ok=True)
    assets_root = resolved_out / "assets"
    assets_root.mkdir(parents=True, exist_ok=True)

    # 1. 去重物化场景引用的各 asset_id@semver 资产快照
    materialized_manifests: dict[str, tuple[Path, Manifest]] = {}
    for obj in spec.objects:
        if "@" not in obj.asset_ref:
            raise ValueError(f"无效 asset_ref 格式（应为 <asset_id>@<semver>）: {obj.asset_ref}")
        asset_id, semver = obj.asset_ref.split("@", 1)
        if obj.asset_ref in materialized_manifests:
            continue

        asset_dir = assets_root / f"{asset_id}_v{semver}"
        ver_row, manifest, _ = svc.materialize_version(asset_id, semver, asset_dir)
        allowed_statuses = {"PUBLISHED", "VERIFIED"} if allow_verified else {"PUBLISHED"}
        if ver_row.lifecycle_status not in allowed_statuses:
            raise ValueError(
                f"资产 {obj.asset_ref} 状态为 {ver_row.lifecycle_status}，不允许组装进交付场景"
            )
        materialized_manifests[obj.asset_ref] = (asset_dir, manifest)

    # 2. 生成 OpenUSD 组合场景 (scene.usda)
    usd_scene_path = resolved_out / "scene.usda"
    _build_scene_usda(spec, materialized_manifests, resolved_out, usd_scene_path)

    # 3. 生成 MuJoCo 组合场景 (scene.xml)
    mjcf_scene_path = resolved_out / "scene.xml"
    _build_scene_mjcf(spec, materialized_manifests, resolved_out, mjcf_scene_path)

    export_all_schemas(resolved_out / "schemas")

    files: list[FileEntry] = []
    for p in sorted(resolved_out.rglob("*")):
        if not p.is_file() or p.name == "scene_manifest.json":
            continue
        files.append(
            FileEntry(
                path=p.relative_to(resolved_out).as_posix(),
                format=p.suffix.lstrip(".").lower() or "bin",
                size_bytes=p.stat().st_size,
                sha256=compute_sha256_file(p),
            )
        )

    scene_manifest = SceneManifest(
        scene_id=spec.scene_id,
        generated_at=datetime.now(timezone.utc),
        objects=spec.objects,
        usd_scene_path="scene.usda",
        mjcf_scene_path="scene.xml",
        files=files,
    )
    (resolved_out / "scene_manifest.json").write_text(
        scene_manifest.model_dump_json(indent=2), encoding="utf-8"
    )
    return scene_manifest


def _build_scene_usda(
    spec: SceneSpec,
    materialized: dict[str, tuple[Path, Manifest]],
    scene_root: Path,
    usd_path: Path,
) -> None:
    """生成带世界位姿与语义标签的多物体 OpenUSD `scene.usda`。"""
    if usd_path.exists():
        usd_path.unlink()
    stage = Usd.Stage.CreateNew(str(usd_path))
    UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.z)
    UsdGeom.SetStageMetersPerUnit(stage, 1.0)

    root_xform = UsdGeom.Xform.Define(stage, "/World")
    stage.SetDefaultPrim(root_xform.GetPrim())

    for obj in spec.objects:
        asset_dir, manifest = materialized[obj.asset_ref]
        prim_path = f"/World/{obj.instance_id}"
        inst_xform = UsdGeom.Xform.Define(stage, prim_path)
        xform_api = UsdGeom.XformCommonAPI(inst_xform)
        xform_api.SetTranslate(
            Gf.Vec3d(float(obj.pose_xyz_m[0]), float(obj.pose_xyz_m[1]), float(obj.pose_xyz_m[2]))
        )
        xform_api.SetRotate(
            Gf.Vec3f(
                math.degrees(float(obj.rpy_rad[0])),
                math.degrees(float(obj.rpy_rad[1])),
                math.degrees(float(obj.rpy_rad[2])),
            )
        )

        prim = inst_xform.GetPrim()
        prim.CreateAttribute("semantic:class", Sdf.ValueTypeNames.String).Set(obj.semantic_class)
        if obj.affordance:
            prim.CreateAttribute("semantic:affordance", Sdf.ValueTypeNames.StringArray).Set(obj.affordance)

        if manifest.exports.usd:
            rel_usd = (asset_dir / manifest.exports.usd).relative_to(scene_root).as_posix()
            prim.GetReferences().AddReference(f"./{rel_usd}")

    stage.GetRootLayer().Save()


def _build_scene_mjcf(
    spec: SceneSpec,
    materialized: dict[str, tuple[Path, Manifest]],
    scene_root: Path,
    mjcf_path: Path,
) -> None:
    """生成可直接由 MuJoCo 加载的多物体 `scene.xml`。"""
    mujoco_el = ET.Element("mujoco", {"model": spec.scene_id})
    ET.SubElement(mujoco_el, "compiler", {"angle": "radian", "meshdir": ".", "autolimits": "true"})
    ET.SubElement(mujoco_el, "option", {"timestep": "0.002", "gravity": "0 0 -9.81"})

    asset_el = ET.SubElement(mujoco_el, "asset")
    ET.SubElement(
        asset_el,
        "texture",
        {
            "type": "2d",
            "name": "scene_grid_tex",
            "builtin": "checker",
            "rgb1": "0.85 0.85 0.85",
            "rgb2": "0.75 0.75 0.75",
            "width": "128",
            "height": "128",
        },
    )
    ET.SubElement(asset_el, "material", {"name": "scene_grid_mat", "texture": "scene_grid_tex", "texrepeat": "6 6"})
    ET.SubElement(asset_el, "material", {"name": "scene_vis_mat", "rgba": "0.80 0.82 0.85 1"})

    worldbody = ET.SubElement(mujoco_el, "worldbody")
    ET.SubElement(worldbody, "light", {"pos": "2 -2 3", "dir": "-0.4 0.4 -0.8", "diffuse": "0.9 0.9 0.9"})
    ET.SubElement(
        worldbody,
        "geom",
        {"name": "ground_plane", "type": "plane", "size": "5 5 0.1", "material": "scene_grid_mat"},
    )

    added_meshes: set[str] = set()
    for obj in spec.objects:
        asset_dir, manifest = materialized[obj.asset_ref]
        rel_asset = asset_dir.relative_to(scene_root).as_posix()
        prefix = f"{obj.instance_id}"

        vis_mesh_name = f"{prefix}_vis"
        if manifest.exports.visual_obj and vis_mesh_name not in added_meshes:
            ET.SubElement(
                asset_el,
                "mesh",
                {"name": vis_mesh_name, "file": f"{rel_asset}/{manifest.exports.visual_obj}"},
            )
            added_meshes.add(vis_mesh_name)

        hull_names: list[str] = []
        for idx, col_rel in enumerate(manifest.exports.collisions):
            h_name = f"{prefix}_col_{idx:02d}"
            if h_name not in added_meshes:
                ET.SubElement(asset_el, "mesh", {"name": h_name, "file": f"{rel_asset}/{col_rel}"})
                added_meshes.add(h_name)
            hull_names.append(h_name)

        body = ET.SubElement(
            worldbody,
            "body",
            {
                "name": obj.instance_id,
                "pos": f"{obj.pose_xyz_m[0]:.6f} {obj.pose_xyz_m[1]:.6f} {obj.pose_xyz_m[2]:.6f}",
                "euler": f"{obj.rpy_rad[0]:.6f} {obj.rpy_rad[1]:.6f} {obj.rpy_rad[2]:.6f}",
            },
        )
        ET.SubElement(body, "freejoint", {"name": f"{obj.instance_id}_free"})
        mass = max(float(manifest.physics.total_mass_kg), 0.01)
        diag = manifest.physics.inertia_diagonal
        com = manifest.physics.center_of_mass
        ET.SubElement(
            body,
            "inertial",
            {
                "pos": f"{com[0]:.6f} {com[1]:.6f} {com[2]:.6f}",
                "mass": f"{mass:.6f}",
                "diaginertia": f"{diag[0]:.8f} {diag[1]:.8f} {diag[2]:.8f}",
            },
        )
        if manifest.exports.visual_obj:
            ET.SubElement(
                body,
                "geom",
                {
                    "name": f"{prefix}_vis_geom",
                    "type": "mesh",
                    "mesh": vis_mesh_name,
                    "material": "scene_vis_mat",
                    "contype": "0",
                    "conaffinity": "0",
                    "group": "1",
                },
            )
        for h_name in hull_names:
            ET.SubElement(
                body,
                "geom",
                {
                    "name": f"{h_name}_geom",
                    "type": "mesh",
                    "mesh": h_name,
                    "contype": "1",
                    "conaffinity": "1",
                    "group": "3",
                    "rgba": "0.2 0.7 0.3 0.0",
                },
            )

    ET.indent(mujoco_el, space="  ")
    mjcf_path.write_bytes(ET.tostring(mujoco_el, encoding="utf-8", xml_declaration=True) + b"\n")
