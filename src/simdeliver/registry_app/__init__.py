"""
模块名称：src/simdeliver/registry_app/__init__.py

功能概述：
    - SimDeliver 全栈 Web 管理工作台包入口（整合引擎一在线生产与引擎二版本仓、质检与交付台账）

对外接口清单 (Public Interfaces)：
    - Class `JobManager`: 异步后台任务与 CLI 轨迹共享管理器
    - Func  `create_app(warehouse: WarehouseService | None = None, job_manager: JobManager | None = None) -> FastAPI`: 构建 FastAPI 应用实例
    - Func  `record_cli_job_event(...) -> JobRecord`: 记录终端 CLI 执行事件至共享历史

独立运行方式 (Standalone Execution)：
    simdeliver up
"""

from __future__ import annotations

from simdeliver.registry_app.app import create_app
from simdeliver.registry_app.jobs import JobManager, record_cli_job_event

__all__ = [
    "JobManager",
    "create_app",
    "record_cli_job_event",
]
