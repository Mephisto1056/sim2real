"""
模块名称：src/simdeliver/pipeline.py

功能概述：
    - 引擎一（标准化 3D 后道生产、质检门禁与自动报告管线）端到端总编排器
    - 串联 Step 1（粗模接入基线）→ Step 2（Blender 无头清洗与 4 视角出图）→ Step 3（CoACD 与 USD/URDF/MJCF 导出）
      → Step 4a（Compatibility Doctor 自动修复）→ Step 5a（Manifest/Schema/DELIVERY_README.md）
      → Step 4b（Gate A/B/C 三重准入门禁）→ Step 5b（五维质量报告 JSON/MD/HTML）

对外接口清单 (Public Interfaces)：
    - Class `PipelineRunResult`: 引擎一端到端执行汇总结果
    - Func `run_production_pipeline(...) -> PipelineRunResult`: 一键执行全链路后道生产与质检

独立运行方式 (Standalone Execution)：
    纯库模块，通过 import 调用；命令行可通过 `simdeliver run --input <path> --output-dir <dir>` 触发。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

from simdeliver.blender_ops import BlenderStandardizeResult, standardize_from_ingest
from simdeliver.doctor import DoctorReport, diagnose_and_fix
from simdeliver.ingest import IngestBaselineReport, ingest_asset
from simdeliver.models.common import AssetCategory, SemVerStr, StrictModel
from simdeliver.models.manifest import Manifest
from simdeliver.models.quality_report import QualityIssue, QualityReport
from simdeliver.qa_gate import (
    evaluate_gate_a,
    load_qa_config,
    run_gate_b_mujoco_smoke,
    verify_gate_c_doc_parity,
)
from simdeliver.reporting import (
    build_and_write_manifest,
    build_and_write_quality_report,
    render_delivery_readme,
)
from simdeliver.sim_export import SimExportResult, run_sim_export

__all__ = [
    "PipelineRunResult",
    "run_production_pipeline",
]

logger = logging.getLogger(__name__)


class PipelineRunResult(StrictModel):
    """引擎一端到端运行产物与门禁结论汇总。"""

    asset_id: str
    version: SemVerStr
    output_dir: str
    overall_status: str
    quality_grade: str
    quality_score: float
    manifest_path: str
    readme_path: str
    quality_json_path: str
    quality_md_path: str
    quality_html_path: str
    baseline: IngestBaselineReport
    blender: BlenderStandardizeResult
    sim_export: SimExportResult
    doctor: DoctorReport
    manifest: Manifest
    quality_report: QualityReport


def run_production_pipeline(
    input_path: Path,
    output_dir: Path,
    asset_id: str | None = None,
    version: SemVerStr = "1.0.0",
    category: AssetCategory = "tabletop",
    material: str = "default",
    target_faces: int = 5000,
    skip_render: bool = False,
    crop_ground: bool = False,
    parent_semver: SemVerStr | None = None,
    progress_callback: Callable[[str, int], None] | None = None,
) -> PipelineRunResult:
    """运行引擎一全链路：粗模接入 → Blender 标准化 → CoACD/仿真导出 → Doctor → 三重门禁 → 报告。

    Args:
        input_path: 上游粗模文件或 `assembly.yaml` 路径。
        output_dir: 本次资产标准化输出目录。
        asset_id: 可选资产唯一标识。
        version: 目标 SemVer 版本号（默认 `1.0.0`）。
        category: 资产分类（影响单位嗅探阈值）。
        material: 默认材质名称（对应 `pipeline_default.yaml` 密度表）。
        target_faces: 减面预算上限。
        skip_render: 是否跳过 Blender 4 视角预览渲染。
        parent_semver: 可选父版本号（用于血缘记录）。

    Returns:
        PipelineRunResult: 包含所有阶段产出路径与五维质量报告的完整结果。
    """
    qa_config = load_qa_config()
    resolved_out = output_dir.resolve()
    resolved_out.mkdir(parents=True, exist_ok=True)

    def _notify(stage_desc: str, pct: int) -> None:
        if progress_callback is not None:
            progress_callback(stage_desc, pct)

    # Step 1: 上游粗模接入与基线画像
    _notify("Step 1/5: 粗模尺度嗅探与拓扑基线画像", 12)
    baseline = ingest_asset(input_path, asset_id=asset_id, category=category)

    # Step 2: 无头 Blender 标准化与 4 视角渲染
    _notify("Step 2/5: 无头 Blender Z-up 清洗与四视角渲染", 32)
    blender_res = standardize_from_ingest(
        baseline=baseline,
        output_dir=resolved_out,
        target_faces=target_faces,
        skip_render=skip_render,
        crop_ground=crop_ground,
    )

    # Step 3: CoACD 凸分解、惯量计算与 OpenUSD / URDF / MJCF 导出
    _notify("Step 3/5: CoACD 凹面凸分解与 USD/URDF/MJCF 物理导出", 58)
    coacd_cfg = qa_config.get("coacd", {})
    sim_res = run_sim_export(
        asset_id=baseline.asset_id,
        stage_dir=resolved_out,
        blender_result=blender_res,
        baseline=baseline,
        default_material=material,
        coacd_threshold=float(coacd_cfg.get("threshold", 0.05)),
        max_convex_hull=int(coacd_cfg.get("max_convex_hull", 32)),
        coacd_resolution=int(coacd_cfg.get("resolution", 2000)),
    )

    # Step 4a: Compatibility Doctor 跨平台诊断与自动修复
    _notify("Step 4/5: Doctor 跨平台路径修复与 MuJoCo 500 步物理冒烟门禁", 78)
    doctor_res = diagnose_and_fix(resolved_out, auto_fix=True)

    # Step 5a: 生成 Manifest、随包 Schema 与 DELIVERY_README.md
    manifest, manifest_path = build_and_write_manifest(
        asset_id=baseline.asset_id,
        version=version,
        stage_dir=resolved_out,
        baseline=baseline,
        blender_res=blender_res,
        sim_res=sim_res,
        parent_semver=parent_semver,
        qa_config=qa_config,
    )
    readme_path = render_delivery_readme(manifest, resolved_out)

    # Step 4b: 三重交付准入门禁（Gate A + Gate B + Gate C）
    all_issues: list[QualityIssue] = []
    geom_dim, comp_dim, col_dim, gate_a_issues = evaluate_gate_a(
        baseline=baseline,
        blender_res=blender_res,
        sim_res=sim_res,
        doctor_res=doctor_res,
        qa_config=qa_config,
    )
    all_issues.extend(gate_a_issues)

    phys_dim, gate_b_issues = run_gate_b_mujoco_smoke(
        mjcf_path=Path(sim_res.mjcf_path),
        sim_res=sim_res,
        qa_config=qa_config,
        record_rrd_path=resolved_out / "previews" / "sim_smoke.rrd",
    )
    all_issues.extend(gate_b_issues)

    doc_dim, gate_c_issues = verify_gate_c_doc_parity(
        stage_dir=resolved_out,
        readme_path=readme_path,
        qa_config=qa_config,
    )
    all_issues.extend(gate_c_issues)

    # Step 5b: 汇总五维质量报告（JSON / MD / HTML）
    _notify("Step 5/5: 生成五维数据质量体检报告与 JSON Schema 契约", 92)
    q_report, q_json, q_md, q_html = build_and_write_quality_report(
        asset_id=baseline.asset_id,
        version=version,
        stage_dir=resolved_out,
        baseline=baseline,
        blender_res=blender_res,
        geometry_dim=geom_dim,
        compatibility_dim=comp_dim,
        collision_dim=col_dim,
        physics_dim=phys_dim,
        doc_dim=doc_dim,
        issues=all_issues,
        qa_config=qa_config,
    )

    return PipelineRunResult(
        asset_id=baseline.asset_id,
        version=version,
        output_dir=str(resolved_out),
        overall_status=q_report.overall_status,
        quality_grade=q_report.quality_grade,
        quality_score=q_report.quality_score,
        manifest_path=str(manifest_path),
        readme_path=str(readme_path),
        quality_json_path=str(q_json),
        quality_md_path=str(q_md),
        quality_html_path=str(q_html),
        baseline=baseline,
        blender=blender_res,
        sim_export=sim_res,
        doctor=doctor_res,
        manifest=manifest,
        quality_report=q_report,
    )
