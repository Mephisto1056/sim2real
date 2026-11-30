"""
模块名称：src/simdeliver/warehouse/db.py

功能概述：
    - 管理引擎二 SQLAlchemy 2.0 数据库连接池、Session 工厂与表结构初始化
    - 默认通过 `DATABASE_URL` 连接 PostgreSQL 16，同时支持 SQLite 内存/文件库用于无 Docker 极速单元测试

对外接口清单 (Public Interfaces)：
    - Func `create_db_engine(database_url: str | None = None) -> Engine`: 创建数据库引擎
    - Func `create_session_factory(engine: Engine) -> sessionmaker[Session]`: 创建事务会话工厂
    - Func `init_db(engine: Engine) -> None`: 创建全部 ORM 表结构（若尚不存在）

独立运行方式 (Standalone Execution)：
    纯库模块，通过 import 调用。
"""

from __future__ import annotations

import logging

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from simdeliver.config import get_settings
from simdeliver.warehouse.orm import Base

__all__ = [
    "create_db_engine",
    "create_session_factory",
    "init_db",
]

logger = logging.getLogger(__name__)


def create_db_engine(database_url: str | None = None) -> Engine:
    """根据 `DATABASE_URL` 创建 SQLAlchemy 2.0 引擎（兼容 PostgreSQL 与 SQLite）。"""
    url = database_url or get_settings().database_url
    kwargs: dict[str, object] = {"future": True}
    if url.startswith("sqlite"):
        # FastAPI / 多线程测试访问 SQLite 时需关闭同线程检查
        kwargs["connect_args"] = {"check_same_thread": False}
    else:
        kwargs["pool_pre_ping"] = True
    return create_engine(url, **kwargs)


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    """创建关闭 `expire_on_commit` 的 Session 工厂，便于事务提交后直接读取模型属性。"""
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def init_db(engine: Engine) -> None:
    """在目标数据库上创建尚未存在的 ORM 表与索引（生产环境优先使用 Alembic 迁移）。"""
    Base.metadata.create_all(bind=engine)
