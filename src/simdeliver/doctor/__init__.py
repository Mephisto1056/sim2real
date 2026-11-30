"""
模块名称：src/simdeliver/doctor/__init__.py

功能概述：
    - Step 4a Compatibility Doctor 子包，提供跨平台路径大小写、绝对路径残留与物理惯量异常诊断修复

对外接口清单 (Public Interfaces)：
    - Class `DoctorIssue`
    - Class `DoctorReport`
    - Func `diagnose_and_fix`

独立运行方式 (Standalone Execution)：
    纯库子包，通过 import 调用；或运行 `simdeliver doctor --dir <path>`。
"""

from __future__ import annotations

from simdeliver.doctor.checker import DoctorIssue, DoctorReport, diagnose_and_fix

__all__ = [
    "DoctorIssue",
    "DoctorReport",
    "diagnose_and_fix",
]
