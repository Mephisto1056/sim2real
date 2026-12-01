"""
模块名称：tests/test_blender_ops.py

功能概述：
    - 覆盖 Phase 3（Step 2 `scripts/bpy_worker.py` 与 `blender_ops/` 调度器）的单元测试与 Blender 实机集成测试
    - 验证命令行构造、错误拦截、悬浮碎块剔除、毫米→米制缩放、贴图相对路径固化及 4 视角渲染输出

对外接口清单 (Public Interfaces)：
    - 测试套件函数 `test_*`（由 pytest 自动收集执行）

独立运行方式 (Standalone Execution)：
    pytest tests/test_blender_ops.py
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from simdeliver.blender_ops import (
    BlenderOpsError,
    BlenderStandardizeRequest,
    build_blender_command,
    run_blender_standardize,
    standardize_from_ingest,
)
from simdeliver.config import get_settings
from simdeliver.ingest import check_texture_and_material_links, ingest_asset

_SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from generate_demo_assets import generate_all_demo_assets  # noqa: E402

_HAS_BLENDER = Path(get_settings().blender_bin).is_file()


def test_build_blender_command_flags(tmp_path: Path) -> None:
    """验证无头 Blender 命令行构造包含隔离参数与脚本参数。"""
    req = BlenderStandardizeRequest(
        input_path=tmp_path / "in.glb",
        output_dir=tmp_path / "out",
        scale_factor=0.001,
        target_faces=3000,
        source_up="Y-up",
        skip_render=True,
        center_xy=False,
    )
    cmd = build_blender_command(req, "/usr/bin/blender", tmp_path / "bpy_worker.py")
    assert cmd[:4] == ["/usr/bin/blender", "--background", "--factory-startup", "--python"]
    assert "--" in cmd
    assert "--scale" in cmd and "0.001" in cmd
    assert "--skip-render" in cmd
    assert "--no-center-xy" in cmd


def test_run_blender_standardize_raises_when_binary_missing(tmp_path: Path) -> None:
    """验证 Blender 二进制路径无效时抛出 BlenderOpsError。"""
    in_file = tmp_path / "dummy.obj"
    in_file.write_text("v 0 0 0\n", encoding="utf-8")
    req = BlenderStandardizeRequest(input_path=in_file, output_dir=tmp_path / "out")

    with pytest.raises(BlenderOpsError, match="Blender 可执行文件不存在"):
        run_blender_standardize(req, blender_bin="/nonexistent/blender_bin")


@pytest.mark.skipif(not _HAS_BLENDER, reason="本机未安装 Blender，跳过无头实机测试")
def test_live_blender_standardize_mug_glb_with_render(tmp_path: Path) -> None:
    """实机测试：马克杯 .glb 经 Blender 清理 5 块碎块、Z=0 归零并产出 4 视角渲染图。"""
    demo_dir = tmp_path / "demo"
    out_dir = tmp_path / "stage2_mug"
    generate_all_demo_assets(demo_dir)

    baseline = ingest_asset(demo_dir / "mug_raw.glb", category="tabletop")
    result = standardize_from_ingest(baseline, out_dir, target_faces=5000, skip_render=False)

    assert result.removed_floaters >= 5
    assert result.after_components == 1
    assert abs(result.z_min_offset_m) < 1e-4
    assert Path(result.visual_glb).is_file()
    assert Path(result.visual_obj).is_file()
    assert set(result.previews.keys()) == {"front", "side", "top", "iso"}
    for png_path in result.previews.values():
        assert Path(png_path).is_file()
        assert Path(png_path).stat().st_size > 1000


@pytest.mark.skipif(not _HAS_BLENDER, reason="本机未安装 Blender，跳过无头实机测试")
def test_live_blender_standardize_mm_box_and_texture_links(tmp_path: Path) -> None:
    """实机测试：毫米储物盒经 0.001x 缩放为 0.24x0.18x0.12m，且导出 OBJ/MTL 贴图相对路径完整。"""
    demo_dir = tmp_path / "demo"
    out_dir = tmp_path / "stage2_box"
    generate_all_demo_assets(demo_dir)

    baseline = ingest_asset(demo_dir / "storage_box_mm" / "box_mm_raw.obj", category="tabletop")
    result = standardize_from_ingest(baseline, out_dir, target_faces=5000, skip_render=True)

    assert result.extents_m == pytest.approx([0.24, 0.18, 0.12], abs=1e-3)
    assert abs(result.z_min_offset_m) < 1e-4
    assert "cardboard.png" in result.textures
    assert (out_dir / "textures" / "cardboard.png").is_file()

    # 用 Step 1 的贴图检查器反向验证导出 visual.obj 的跨平台路径完整性
    links = check_texture_and_material_links(Path(result.visual_obj))
    assert links.is_complete is True
    assert links.missing_files == []
    assert links.case_mismatch_files == []


@pytest.mark.skipif(not _HAS_BLENDER, reason="本机未安装 Blender，跳过无头实机测试")
def test_live_blender_standardize_articulated_cabinet(tmp_path: Path) -> None:
    """实机测试：分体铰链门小柜子按 assembly.yaml 逐部件标准化并保留相对装配关系。"""
    demo_dir = tmp_path / "demo"
    out_dir = tmp_path / "stage2_cabinet"
    generate_all_demo_assets(demo_dir)

    baseline = ingest_asset(demo_dir / "articulated_cabinet" / "assembly.yaml")
    result = standardize_from_ingest(baseline, out_dir, target_faces=5000, skip_render=True)

    assert set(result.part_results.keys()) == {"cabinet_body", "cabinet_door"}
    for part_res in result.part_results.values():
        assert Path(part_res.visual_glb).is_file()
        assert Path(part_res.visual_obj).is_file()
