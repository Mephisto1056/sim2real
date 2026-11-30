"""
模块名称：src/simdeliver/registry_app/__init__.py

功能概述：
    - 引擎二数据入库与售前管理 Web 后台包入口（FastAPI + 四大视图单页工作台）

对外接口清单 (Public Interfaces)：
    - Func `create_app(warehouse: WarehouseService | None = None) -> FastAPI`: 构建 FastAPI 应用实例

独立运行方式 (Standalone Execution)：
    simdeliver serve --host 127.0.0.1 --port 8000
"""

from __future__ import annotations

from simdeliver.registry_app.app import create_app

__all__ = ["create_app"]
