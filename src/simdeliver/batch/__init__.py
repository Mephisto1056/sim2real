"""
模块名称：src/simdeliver/batch/__init__.py

功能概述：
    - 批量无头后道生产管线子包，提供多 Worker 并发处理、单资产故障隔离、断点续跑与批次良率帕累托报表

对外接口清单 (Public Interfaces)：
    - Class `BatchAssetResult`: 单资产批处理结果明细
    - Class `BatchYieldReport`: 批次级 First-Pass Yield 与不良 Bin 帕累托汇总报告
    - Func `discover_batch_inputs(input_dir: Path) -> list[tuple[str, Path]]`: 扫描批量输入资产
    - Func `run_batch_pipeline(...) -> BatchYieldReport`: 并发执行批量生产并输出 `BATCH_YIELD_REPORT.json/.md`

独立运行方式 (Standalone Execution)：
    纯库模块，通过 import 调用；命令行可通过 `simdeliver batch-run --input-dir <dir> --output-dir <dir>` 触发。
"""

from __future__ import annotations

from simdeliver.batch.runner import (
    BatchAssetResult,
    BatchYieldReport,
    discover_batch_inputs,
    run_batch_pipeline,
)

__all__ = [
    "BatchAssetResult",
    "BatchYieldReport",
    "discover_batch_inputs",
    "run_batch_pipeline",
]
