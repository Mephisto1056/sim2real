"""
模块名称：src/simdeliver/reporting/__init__.py

功能概述：
    - Step 5 契约与自动数据质量报告子包，生成 `manifest.json`、随包 JSON Schema、`DELIVERY_README.md` 与 `QUALITY_REPORT.{json,md,html}`

对外接口清单 (Public Interfaces)：
    - Func `compute_config_hash`
    - Func `build_and_write_manifest`
    - Func `render_delivery_readme`
    - Func `build_and_write_quality_report`

独立运行方式 (Standalone Execution)：
    纯库子包，通过 import 调用。
"""

from __future__ import annotations

from simdeliver.reporting.engine import (
    build_and_write_manifest,
    build_and_write_quality_report,
    compute_config_hash,
    render_delivery_readme,
)

__all__ = [
    "compute_config_hash",
    "build_and_write_manifest",
    "render_delivery_readme",
    "build_and_write_quality_report",
]
