"""Tests for Phase 8 batch yield pipeline, scene-level assembly, and validate CLI."""

from __future__ import annotations

import os
from pathlib import Path

from pxr import Usd

from simdeliver.batch import discover_batch_inputs, run_batch_pipeline
from simdeliver.cli import main as cli_main
from simdeliver.scene import assemble_scene_from_yaml
from simdeliver.warehouse.db import init_db
from simdeliver.warehouse.service import WarehouseService


def test_batch_discover_and_failure_isolation_with_resume(tmp_path: Path) -> None:
    """验证批量输入发现、单资产异常隔离不中断批次、以及良率报表生成。"""
    in_dir = tmp_path / "inputs"
    in_dir.mkdir()
    (in_dir / "bad_corrupt.obj").write_text("not a valid mesh", encoding="utf-8")
    (in_dir / "cab").mkdir()
    (in_dir / "cab" / "assembly.yaml").write_text("asset_id: cab\nparts: []\n", encoding="utf-8")

    discovered = discover_batch_inputs(in_dir)
    names = {name for name, _ in discovered}
    assert "bad_corrupt" in names
    assert "cab" in names

    out_dir = tmp_path / "batch_out"
    report = run_batch_pipeline(input_dir=in_dir, output_dir=out_dir, workers=1, skip_render=True)
    assert report.total_assets == 2
    assert report.error_count == 2
    assert report.first_pass_yield_pct == 0.0
    assert (out_dir / "BATCH_YIELD_REPORT.json").is_file()
    assert (out_dir / "BATCH_YIELD_REPORT.md").is_file()


def test_scene_assembler_from_warehouse_and_validate_cli(tmp_path: Path) -> None:
    """验证多物体语义场景组装（scene.yaml -> scene.usda + scene.xml）与 validate CLI。"""
    pkg = Path("deliveries/aj_v2")
    if not (pkg / "manifest.json").is_file():
        return

    assert cli_main(["validate", str(pkg)]) == 0

    os.environ["DATABASE_URL"] = f"sqlite:///{tmp_path}/wh.db"
    os.environ["STORAGE_URI"] = str(tmp_path / "store")
    svc = WarehouseService()
    init_db(svc.engine)
    svc.ingest_package(pkg, semver="1.0.0", auto_publish=True)

    scene_yaml = tmp_path / "scene.yaml"
    scene_yaml.write_text(
        """scene_id: tabletop_demo
description: Two-shoe tabletop test
objects:
  - instance_id: shoe_left
    asset_ref: AJ@1.0.0
    pose_xyz_m: [-0.2, 0.0, 0.0]
    rpy_rad: [0.0, 0.0, 0.0]
    semantic_class: sneaker
    affordance: [grasp, place]
  - instance_id: shoe_right
    asset_ref: AJ@1.0.0
    pose_xyz_m: [0.2, 0.0, 0.0]
    rpy_rad: [0.0, 0.0, 1.57]
    semantic_class: sneaker
    affordance: [grasp]
""",
        encoding="utf-8",
    )

    scene_out = tmp_path / "scene_out"
    sm = assemble_scene_from_yaml(scene_yaml, scene_out, warehouse=svc)
    assert sm.scene_id == "tabletop_demo"
    assert len(sm.objects) == 2
    assert (scene_out / "scene.usda").is_file()
    assert (scene_out / "scene.xml").is_file()
    assert (scene_out / "scene_manifest.json").is_file()

    stage = Usd.Stage.Open(str(scene_out / "scene.usda"))
    prim = stage.GetPrimAtPath("/World/shoe_left")
    assert prim.IsValid()
    assert prim.GetAttribute("semantic:class").Get() == "sneaker"
