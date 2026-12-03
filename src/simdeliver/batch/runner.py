"""
模块名称：src/simdeliver/batch/runner.py

功能概述：
    - 实现工业级多 Worker 批量资产标准化管线（单资产异常隔离、断点续跑 `--resume`）
    - 统计批次级 First-Pass Yield（一次过检良率）、S/A/B/REJECT 评级分布与 Defect Code 帕累托统计
    - 保持单资产执行函数无状态幂等，为后续平滑扩展至 `Ray` 分布式集群预留边界

对外接口清单 (Public Interfaces)：
    - Class `BatchAssetResult`: 单个资产批处理状态、评级与缺陷码明细
    - Class `BatchYieldReport`: 批次良率汇总报告模型
    - Func `discover_batch_inputs(input_dir: Path) -> list[tuple[str, Path]]`: 发现目录内单品与装配体输入
    - Func `run_batch_pipeline(...) -> BatchYieldReport`: 执行批量管线并落盘 `BATCH_YIELD_REPORT.json/.md`

独立运行方式 (Standalone Execution)：
    纯库模块，通过 import 调用；命令行可通过 `simdeliver batch-run` 触发。
"""

from __future__ import annotations

import logging
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import Field

from simdeliver.models.common import AssetCategory, StrictModel
from simdeliver.models.quality_report import QualityReport
from simdeliver.pipeline import run_production_pipeline

__all__ = [
    "BatchAssetResult",
    "BatchYieldReport",
    "discover_batch_inputs",
    "run_batch_pipeline",
]

logger = logging.getLogger(__name__)

_SUPPORTED_MESH_EXTS = frozenset({".glb", ".gltf", ".obj", ".ply", ".fbx"})


class BatchAssetResult(StrictModel):
    """批次中单个资产的执行结果与质量摘要。"""

    asset_id: str = Field(min_length=1)
    input_path: str = Field(min_length=1)
    output_dir: str = Field(min_length=1)
    status: Literal["PASS", "FAIL", "ERROR", "SKIPPED"]
    quality_grade: str = "REJECT"
    quality_score: float = Field(default=0.0, ge=0.0, le=100.0)
    blocking_codes: list[str] = Field(default_factory=list)
    warning_codes: list[str] = Field(default_factory=list)
    elapsed_s: float = Field(default=0.0, ge=0.0)
    error_message: str | None = None


class BatchYieldReport(StrictModel):
    """数据集级批量生产良率（First-Pass Yield）与不良 Bin 帕累托报表。"""

    batch_id: str = Field(min_length=1)
    generated_at: datetime
    input_dir: str = Field(min_length=1)
    output_dir: str = Field(min_length=1)
    total_assets: int = Field(ge=0)
    passed_count: int = Field(ge=0)
    failed_count: int = Field(ge=0)
    error_count: int = Field(ge=0)
    skipped_count: int = Field(ge=0)
    first_pass_yield_pct: float = Field(ge=0.0, le=100.0)
    grade_distribution: dict[str, int] = Field(default_factory=dict)
    defect_pareto: list[dict[str, Any]] = Field(default_factory=list)
    harbor_repair_tasks: list[str] = Field(default_factory=list)
    results: list[BatchAssetResult] = Field(default_factory=list)


def discover_batch_inputs(input_dir: Path) -> list[tuple[str, Path]]:
    """扫描目录中的 `assembly.yaml` 装配体与顶层单品网格文件，返回 `(asset_id, input_path)` 列表。"""
    resolved = input_dir.resolve()
    if not resolved.is_dir():
        raise FileNotFoundError(f"批量输入目录不存在: {resolved}")

    items: list[tuple[str, Path]] = []
    assembly_dirs: set[Path] = set()

    for asm_yaml in sorted(resolved.rglob("assembly.yaml")):
        assembly_dirs.add(asm_yaml.parent.resolve())
        items.append((asm_yaml.parent.name, asm_yaml))

    for path in sorted(resolved.iterdir()):
        if path.is_file() and path.suffix.lower() in _SUPPORTED_MESH_EXTS:
            items.append((path.stem, path))
        elif path.is_dir() and path.resolve() not in assembly_dirs:
            # 兼容子目录单品（非 assembly.yaml 装配体目录）
            for sub in sorted(path.iterdir()):
                if sub.is_file() and sub.suffix.lower() in _SUPPORTED_MESH_EXTS:
                    items.append((f"{path.name}_{sub.stem}", sub))
    return items


def run_batch_pipeline(
    input_dir: Path,
    output_dir: Path,
    workers: int = 2,
    resume: bool = False,
    category: AssetCategory = "tabletop",
    material: str = "default",
    target_faces: int = 5000,
    skip_render: bool = False,
    crop_ground: bool = False,
    export_failed_to_harbor_dir: Path | None = None,
    warehouse: Any | None = None,
) -> BatchYieldReport:
    """并发运行批量资产后道生产，隔离单资产异常并输出 `BATCH_YIELD_REPORT.json/.md`。"""
    resolved_in = input_dir.resolve()
    resolved_out = output_dir.resolve()
    resolved_out.mkdir(parents=True, exist_ok=True)

    targets = discover_batch_inputs(resolved_in)
    results: list[BatchAssetResult] = []
    pending: list[tuple[str, Path, Path]] = []

    for asset_id, in_path in targets:
        asset_out = resolved_out / asset_id
        qr_path = asset_out / "quality_report.json"
        if resume and qr_path.is_file():
            try:
                existing = QualityReport.model_validate_json(qr_path.read_text(encoding="utf-8"))
                if existing.overall_status == "PASS":
                    results.append(
                        BatchAssetResult(
                            asset_id=asset_id,
                            input_path=str(in_path),
                            output_dir=str(asset_out),
                            status="SKIPPED",
                            quality_grade=existing.quality_grade,
                            quality_score=existing.quality_score,
                            blocking_codes=[i.code for i in existing.blocking_issues],
                            warning_codes=[i.code for i in existing.warnings],
                            elapsed_s=0.0,
                        )
                    )
                    continue
            except Exception:
                pass
        pending.append((asset_id, in_path, asset_out))

    if pending:
        if workers <= 1:
            for asset_id, in_path, asset_out in pending:
                results.append(
                    _run_single_isolated(
                        asset_id=asset_id,
                        input_path=in_path,
                        output_dir=asset_out,
                        category=category,
                        material=material,
                        target_faces=target_faces,
                        skip_render=skip_render,
                        crop_ground=crop_ground,
                    )
                )
        else:
            with ProcessPoolExecutor(max_workers=workers) as pool:
                fut_map = {
                    pool.submit(
                        _run_single_isolated,
                        asset_id=asset_id,
                        input_path=in_path,
                        output_dir=asset_out,
                        category=category,
                        material=material,
                        target_faces=target_faces,
                        skip_render=skip_render,
                        crop_ground=crop_ground,
                    ): asset_id
                    for asset_id, in_path, asset_out in pending
                }
                for fut in as_completed(fut_map):
                    results.append(fut.result())

    results.sort(key=lambda r: r.asset_id)
    harbor_tasks_created: list[str] = []
    if export_failed_to_harbor_dir is not None:
        from simdeliver.harbor.ingestor import export_failed_asset_to_harbor_task
        from simdeliver.warehouse import WarehouseService, init_db

        svc = warehouse or WarehouseService()
        init_db(svc.engine)
        for r in results:
            if r.status in {"FAIL", "ERROR"}:
                task_rec = export_failed_asset_to_harbor_task(
                    warehouse=svc,
                    asset_id=r.asset_id,
                    raw_input_path=Path(r.input_path),
                    output_tasks_root=export_failed_to_harbor_dir,
                    blocking_codes=r.blocking_codes,
                    error_hint=r.error_message,
                    is_articulated=(category == "articulated_furniture"),
                )
                harbor_tasks_created.append(task_rec.task_id)

    report = _build_yield_report(resolved_in, resolved_out, results, harbor_tasks_created)
    (resolved_out / "BATCH_YIELD_REPORT.json").write_text(
        report.model_dump_json(indent=2), encoding="utf-8"
    )
    (resolved_out / "BATCH_YIELD_REPORT.md").write_text(
        _render_yield_markdown(report), encoding="utf-8"
    )
    return report


def _run_single_isolated(
    asset_id: str,
    input_path: Path,
    output_dir: Path,
    category: AssetCategory,
    material: str,
    target_faces: int,
    skip_render: bool,
    crop_ground: bool,
) -> BatchAssetResult:
    """无状态单资产隔离执行器（可直接映射为 `@ray.remote` 分布式任务）。"""
    t0 = time.monotonic()
    try:
        res = run_production_pipeline(
            input_path=input_path,
            output_dir=output_dir,
            asset_id=asset_id,
            category=category,
            material=material,
            target_faces=target_faces,
            skip_render=skip_render,
            crop_ground=crop_ground,
        )
        qr = res.quality_report
        return BatchAssetResult(
            asset_id=asset_id,
            input_path=str(input_path),
            output_dir=str(output_dir),
            status="PASS" if qr.overall_status == "PASS" else "FAIL",
            quality_grade=qr.quality_grade,
            quality_score=qr.quality_score,
            blocking_codes=[i.code for i in qr.blocking_issues],
            warning_codes=[i.code for i in qr.warnings],
            elapsed_s=round(time.monotonic() - t0, 3),
        )
    except Exception as exc:
        logger.exception("批量处理资产 %s 发生异常: %s", asset_id, exc)
        return BatchAssetResult(
            asset_id=asset_id,
            input_path=str(input_path),
            output_dir=str(output_dir),
            status="ERROR",
            quality_grade="REJECT",
            quality_score=0.0,
            blocking_codes=["PIPELINE_RUNTIME_ERROR"],
            elapsed_s=round(time.monotonic() - t0, 3),
            error_message=str(exc),
        )


def _build_yield_report(
    input_dir: Path,
    output_dir: Path,
    results: list[BatchAssetResult],
    harbor_repair_tasks: list[str] | None = None,
) -> BatchYieldReport:
    """汇总批次良率（FPY）、评级分布与 Defect Code 帕累托统计。"""
    now = datetime.now(timezone.utc)
    total = len(results)
    passed = sum(1 for r in results if r.status in {"PASS", "SKIPPED"})
    failed = sum(1 for r in results if r.status == "FAIL")
    errored = sum(1 for r in results if r.status == "ERROR")
    skipped = sum(1 for r in results if r.status == "SKIPPED")
    fpy = round((passed / total) * 100.0, 2) if total > 0 else 0.0

    grade_counter: Counter[str] = Counter(r.quality_grade for r in results)
    defect_counter: Counter[str] = Counter()
    for r in results:
        defect_counter.update(r.blocking_codes)
        defect_counter.update(r.warning_codes)

    pareto = [
        {"code": code, "count": cnt}
        for code, cnt in defect_counter.most_common()
    ]
    return BatchYieldReport(
        batch_id=f"batch_{now.strftime('%Y%m%d%H%M%S')}",
        generated_at=now,
        input_dir=str(input_dir),
        output_dir=str(output_dir),
        total_assets=total,
        passed_count=passed,
        failed_count=failed,
        error_count=errored,
        skipped_count=skipped,
        first_pass_yield_pct=fpy,
        grade_distribution=dict(sorted(grade_counter.items())),
        defect_pareto=pareto,
        harbor_repair_tasks=list(harbor_repair_tasks or []),
        results=results,
    )


def _render_yield_markdown(report: BatchYieldReport) -> str:
    """生成 Markdown 格式批次良率报告 (`BATCH_YIELD_REPORT.md`)。"""
    lines = [
        f"# 批次生产良率报告 (`{report.batch_id}`)",
        "",
        f"- **生成时间**: `{report.generated_at.isoformat()}`",
        f"- **输入目录**: `{report.input_dir}`",
        f"- **输出目录**: `{report.output_dir}`",
        f"- **总资产数**: `{report.total_assets}`（通过 `{report.passed_count}` / 拦截 `{report.failed_count}` / 异常 `{report.error_count}` / 续跑跳过 `{report.skipped_count}`）",
        f"- **一次过检良率 (First-Pass Yield)**: **`{report.first_pass_yield_pct}%`**",
        "",
        "## 1. 质量评级分布",
        "",
        "| 评级 | 数量 |",
        "| :--- | :--- |",
    ]
    for grade, cnt in report.grade_distribution.items():
        lines.append(f"| `{grade}` | {cnt} |")

    lines.extend(
        [
            "",
            "## 2. 不良 Bin 帕累托统计 (Defect Code Pareto)",
            "",
            "| Defect Code | 触发次数 |",
            "| :--- | :--- |",
        ]
    )
    if report.defect_pareto:
        for item in report.defect_pareto:
            lines.append(f"| `{item['code']}` | {item['count']} |")
    else:
        lines.append("| `(none)` | 0 |")

    lines.extend(
        [
            "",
            "## 3. 单资产执行明细",
            "",
            "| Asset ID | 状态 | 评级 | 综合评分 | 耗时 (s) | Defect Codes |",
            "| :--- | :--- | :--- | :--- | :--- | :--- |",
        ]
    )
    for r in report.results:
        codes = ", ".join(r.blocking_codes + r.warning_codes) or "-"
        lines.append(
            f"| `{r.asset_id}` | `{r.status}` | `{r.quality_grade}` | {r.quality_score} | {r.elapsed_s} | {codes} |"
        )
    return "\n".join(lines) + "\n"
