"""
模块名称：tests/test_ingest_and_demo_assets.py

功能概述：
    - 覆盖 Phase 2（合成粗模生成器与 Step 1 `ingest` 基线画像模块）的单元测试与坏包拦截回归测试
    - 验证单位嗅探、悬浮碎块统计、退化面保留、macOS→Linux 贴图路径大小写失配检测及 assembly.yaml 解析

对外接口清单 (Public Interfaces)：
    - 测试套件函数 `test_*`（由 pytest 自动收集执行）

独立运行方式 (Standalone Execution)：
    pytest tests/test_ingest_and_demo_assets.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from simdeliver.cli import main as cli_main
from simdeliver.ingest import (
    IngestError,
    check_texture_and_material_links,
    ingest_asset,
    sniff_unit_and_scale,
)

# 将 scripts/ 加入路径以便直接导入生成器函数做集成验证
_SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from generate_demo_assets import generate_all_demo_assets  # noqa: E402


def test_generate_demo_assets_and_ingest_mug_glb(tmp_path: Path) -> None:
    """验证生成的凹口马克杯 .glb 含悬浮碎块且可被正确画像。"""
    generated = generate_all_demo_assets(tmp_path)
    assert len(generated) == 3

    mug_path = tmp_path / "mug_raw.glb"
    assert mug_path.is_file()

    report = ingest_asset(mug_path, category="tabletop")
    assert report.input_format == "glb"
    assert report.unit_sniff.detected_unit == "meter"
    assert report.unit_sniff.recommended_scale_factor == pytest.approx(1.0)
    assert report.topology.connected_components >= 6
    assert report.topology.floating_components_estimate == 5
    assert any("悬浮碎块" in w for w in report.warnings)


def test_ingest_mm_storage_box_obj_and_mtl_links(tmp_path: Path) -> None:
    """验证毫米尺度储物盒 OBJ 被准确嗅探为 millimeter (0.001x) 且贴图链路完整。"""
    generate_all_demo_assets(tmp_path)
    box_obj = tmp_path / "storage_box_mm" / "box_mm_raw.obj"

    report = ingest_asset(box_obj, category="tabletop")
    assert report.input_format == "obj"
    assert report.unit_sniff.detected_unit == "millimeter"
    assert report.unit_sniff.recommended_scale_factor == pytest.approx(0.001)
    assert report.unit_sniff.estimated_max_extent_m == pytest.approx(0.24, abs=1e-4)
    assert report.texture_links.is_complete is True
    assert "textures/cardboard.png" in report.texture_links.referenced_files
    assert report.texture_links.missing_files == []


def test_ingest_articulated_cabinet_assembly(tmp_path: Path) -> None:
    """验证 assembly.yaml 多部件铰链小柜子的接入与分部件拓扑画像。"""
    generate_all_demo_assets(tmp_path)
    assembly_yaml = tmp_path / "articulated_cabinet" / "assembly.yaml"

    report = ingest_asset(assembly_yaml)
    assert report.asset_id == "cabinet_001"
    assert report.input_format == "assembly_yaml"
    assert report.is_articulated is True
    assert report.part_count == 2
    assert set(report.part_baselines.keys()) == {"cabinet_body", "cabinet_door"}
    assert report.unit_sniff.detected_unit == "meter"
    assert report.assembly_spec is not None
    assert report.assembly_spec.joints[0].joint_type == "revolute"


def test_texture_checker_catches_case_mismatch_missing_and_absolute(tmp_path: Path) -> None:
    """坏包回归：验证贴图检查器在 macOS 上也能捕获大小写失配、缺图与绝对路径。"""
    tex_dir = tmp_path / "textures"
    tex_dir.mkdir()
    (tex_dir / "wood.png").write_bytes(b"fake-png")

    mtl_path = tmp_path / "bad.mtl"
    mtl_path.write_text(
        "newmtl mat1\n"
        "map_Kd textures/Wood.png\n"
        "map_Bump textures/missing_normal.png\n"
        "map_Ks /Users/someone/Desktop/spec.png\n",
        encoding="utf-8",
    )
    obj_path = tmp_path / "bad.obj"
    obj_path.write_text(
        "mtllib bad.mtl\n"
        "v 0 0 0\nv 1 0 0\nv 0 1 0\n"
        "f 1 2 3\n",
        encoding="utf-8",
    )

    links = check_texture_and_material_links(obj_path)
    assert links.is_complete is False
    assert "textures/Wood.png" in links.case_mismatch_files
    assert "textures/missing_normal.png" in links.missing_files
    assert "/Users/someone/Desktop/spec.png" in links.absolute_paths


def test_ingest_preserves_degenerate_faces_in_baseline(tmp_path: Path) -> None:
    """验证 Step 1 使用 process=False 加载，能真实捕获零面积退化面。"""
    obj_path = tmp_path / "degenerate.obj"
    obj_path.write_text(
        "v 0 0 0\nv 1 0 0\nv 0 1 0\nv 2 0 0\n"
        "f 1 2 3\n"
        "f 1 2 4\n",  # 共线三点构成零面积退化面
        encoding="utf-8",
    )

    report = ingest_asset(obj_path, category="tabletop")
    assert report.topology.face_count == 2
    assert report.topology.degenerate_faces == 1


def test_unit_sniffer_heuristics_across_categories() -> None:
    """验证不同资产分类下的米/厘米/毫米嗅探阈值。"""
    cm_mug = sniff_unit_and_scale([8.0, 10.0, 12.0], category="tabletop")
    assert cm_mug.detected_unit == "centimeter"
    assert cm_mug.recommended_scale_factor == pytest.approx(0.01)

    mm_cab = sniff_unit_and_scale([500.0, 400.0, 700.0], category="articulated_furniture")
    assert mm_cab.detected_unit == "millimeter"
    assert mm_cab.recommended_scale_factor == pytest.approx(0.001)

    m_scene = sniff_unit_and_scale([12.0, 8.0, 3.5], category="scene")
    assert m_scene.detected_unit == "meter"
    assert m_scene.recommended_scale_factor == pytest.approx(1.0)


def test_ingest_rejects_unsupported_or_missing_file(tmp_path: Path) -> None:
    """验证非法格式或不存在路径会抛出 IngestError。"""
    with pytest.raises(IngestError):
        ingest_asset(tmp_path / "nonexistent.glb")

    bad_file = tmp_path / "notes.txt"
    bad_file.write_text("hello", encoding="utf-8")
    with pytest.raises(IngestError):
        ingest_asset(bad_file)


def test_cli_ingest_outputs_json_file(tmp_path: Path) -> None:
    """验证 `simdeliver ingest` CLI 子命令可端到端输出合法 JSON 报告。"""
    generate_all_demo_assets(tmp_path)
    out_json = tmp_path / "baseline.json"
    exit_code = cli_main(
        [
            "ingest",
            "--input",
            str(tmp_path / "mug_raw.glb"),
            "--category",
            "tabletop",
            "--output",
            str(out_json),
        ]
    )
    assert exit_code == 0
    payload = json.loads(out_json.read_text(encoding="utf-8"))
    assert payload["asset_id"] == "mug_raw"
    assert payload["topology"]["floating_components_estimate"] == 5
