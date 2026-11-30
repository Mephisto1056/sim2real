"""
模块名称：src/simdeliver/packager/__init__.py

功能概述：
    - 确定性 `.tar.gz` 打包器与客户 Profile 定制 Sample 切片器包入口
    - 支持按 `isaac_usd` / `mujoco_xml` / `sapien_urdf` 等客户规格秒级切出专属 Sample 包，并通过 Gate C 双盲校验后自动写入 PostgreSQL 交付台账

对外接口清单 (Public Interfaces)：
    - Func `build_deterministic_tar_gz(source_dir: Path, output_tar_gz: Path) -> tuple[Path, str]`: 生成确定性 `.tar.gz` 与 SHA-256
    - Func `load_client_profile(profile_id: str) -> ClientProfile`: 加载客户仿真器 Profile 配置
    - Func `list_client_profiles() -> list[ClientProfile]`: 列出全部可用客户 Profile
    - Func `export_custom_sample(...) -> SampleExportResult`: 一键切片打包并登记 `SAMPLES_CATALOG` 与 `DELIVERY_RECORDS`

独立运行方式 (Standalone Execution)：
    纯库模块，通过 import 调用。
"""

from __future__ import annotations

from simdeliver.packager.slicer import (
    SampleExportResult,
    build_deterministic_tar_gz,
    export_custom_sample,
    list_client_profiles,
    load_client_profile,
)

__all__ = [
    "SampleExportResult",
    "build_deterministic_tar_gz",
    "export_custom_sample",
    "list_client_profiles",
    "load_client_profile",
]
