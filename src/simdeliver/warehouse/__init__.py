"""
模块名称：src/simdeliver/warehouse/__init__.py

功能概述：
    - 引擎二（版本化数据仓库与入库管理系统）核心包入口
    - 统一导出对象存储后端（CAS/S3）、数据库会话工厂、7 张 ORM 模型、SemVer 仓库服务与跨版本 Diff 引擎

对外接口清单 (Public Interfaces)：
    - Class `ObjectStoreBackend`: 二进制对象存储抽象基类
    - Class `LocalCASBackend`: 本地内容寻址去重存储后端（`blobs/<sha256[:2]>/<sha256>`）
    - Class `S3ObjectStoreBackend`: 兼容 MinIO / AWS S3 的对象存储适配器
    - Func `get_object_store(storage_uri: str | None = None) -> ObjectStoreBackend`: 按 URI 构建存储后端
    - Func `create_db_engine(database_url: str | None = None)`: 创建 SQLAlchemy 2.0 数据库引擎
    - Func `init_db(engine) -> None`: 初始化表结构（轻量测试/本地快速启动用）
    - Class `WarehouseService`: 资产版本事务入库、状态机流转、JSONB 检索与 Diff 服务
    - Class `HarborTaskORM` / `HarborTaskAssetORM` / `HarborRolloutRunORM`: Harbor 大题与回流 ORM 模型

独立运行方式 (Standalone Execution)：
    纯库模块，通过 import 调用。
"""

from __future__ import annotations

from simdeliver.warehouse.db import create_db_engine, create_session_factory, init_db
from simdeliver.warehouse.diff import compute_version_diff, render_changelog_md
from simdeliver.warehouse.orm import (
    AssetORM,
    AssetVersionORM,
    Base,
    DeliveryRecordORM,
    HarborRolloutRunORM,
    HarborTaskAssetORM,
    HarborTaskORM,
    SampleCatalogORM,
)
from simdeliver.warehouse.service import WarehouseService
from simdeliver.warehouse.storage import (
    LocalCASBackend,
    ObjectStoreBackend,
    S3ObjectStoreBackend,
    get_object_store,
)

__all__ = [
    "AssetORM",
    "AssetVersionORM",
    "Base",
    "DeliveryRecordORM",
    "HarborRolloutRunORM",
    "HarborTaskAssetORM",
    "HarborTaskORM",
    "LocalCASBackend",
    "ObjectStoreBackend",
    "S3ObjectStoreBackend",
    "SampleCatalogORM",
    "WarehouseService",
    "compute_version_diff",
    "create_db_engine",
    "create_session_factory",
    "get_object_store",
    "init_db",
    "render_changelog_md",
]
