"""
模块名称：src/simdeliver/warehouse/db.py

功能概述：
    - 管理引擎二 SQLAlchemy 2.0 数据库连接池、Session 工厂与表结构初始化
    - 默认优先连接 PostgreSQL 16（支持原生 JSONB + GIN 索引），当未显式锁定 `DATABASE_URL` 且本地 PostgreSQL 未启动时，
      自动平滑回退至本地持久化 SQLite 数据库，并对历史本地库执行幂等增量列补齐

对外接口清单 (Public Interfaces)：
    - Func `resolve_database_url(database_url: str | None = None) -> tuple[str, bool]`: 解析可用数据库 URL 及是否触发回退
    - Func `create_db_engine(database_url: str | None = None) -> Engine`: 创建数据库引擎
    - Func `create_session_factory(engine: Engine) -> sessionmaker[Session]`: 创建事务会话工厂
    - Func `init_db(engine: Engine) -> None`: 创建全部 ORM 表结构并幂等补齐增量列

独立运行方式 (Standalone Execution)：
    纯库模块，通过 import 调用。
"""

from __future__ import annotations

import logging
import os
import socket
from urllib.parse import urlparse

from sqlalchemy import Engine, create_engine, inspect, text
from sqlalchemy.orm import Session, sessionmaker

from simdeliver.config import get_settings
from simdeliver.warehouse.orm import Base

__all__ = [
    "create_db_engine",
    "create_session_factory",
    "init_db",
    "resolve_database_url",
]

logger = logging.getLogger(__name__)

DB_PROBE_TIMEOUT_S = 0.35

# 针对本地已存在的旧版 SQLite/PostgreSQL 数据库执行轻量级幂等增量列升级，避免未跑 Alembic 时报缺列错误
_ADDITIVE_COLUMN_DDL: tuple[tuple[str, str, str], ...] = (
    ("asset_versions", "raw_source_sha256", "VARCHAR(64)"),
    ("samples_catalog", "harbor_task_id", "VARCHAR(128)"),
    ("delivery_records", "exclusivity_scope", "VARCHAR(32) NOT NULL DEFAULT 'PUBLIC_POC'"),
    ("delivery_records", "exclusive_until", "TIMESTAMP"),
    ("delivery_records", "include_trajectories", "BOOLEAN NOT NULL DEFAULT 0"),
)


def resolve_database_url(database_url: str | None = None) -> tuple[str, bool]:
    """解析目标数据库连接串；若默认 PostgreSQL 不可达则平滑回退至本地持久化 SQLite。

    Args:
        database_url: 调用方显式传入的数据库 URL；若提供则直接使用不回退。

    Returns:
        tuple[str, bool]: `(最终生效的数据库 URL, 是否触发了本地 SQLite 自动回退)`。
    """
    if database_url is not None:
        return database_url, False

    settings = get_settings()
    if "DATABASE_URL" in os.environ:
        return settings.database_url, False

    candidate = settings.database_url
    if candidate.startswith("postgresql") and not _is_tcp_endpoint_reachable(candidate):
        fallback_dir = settings.runtime_dir.parent
        fallback_dir.mkdir(parents=True, exist_ok=True)
        sqlite_path = (fallback_dir / "simdeliver_local.db").resolve()
        fallback_url = f"sqlite:///{sqlite_path}"
        logger.warning(
            "默认 PostgreSQL 端点当前不可达，已自动切换至本地持久化 SQLite: %s",
            sqlite_path,
        )
        return fallback_url, True

    return candidate, False


def create_db_engine(database_url: str | None = None) -> Engine:
    """根据 `DATABASE_URL` 创建 SQLAlchemy 2.0 引擎（兼容 PostgreSQL 与 SQLite）。"""
    url, _ = resolve_database_url(database_url)
    kwargs: dict[str, object] = {"future": True}
    if url.startswith("sqlite"):
        # FastAPI 异步线程池与 CLI 并发访问 SQLite 文件库时需关闭同线程检查并启用 busy_timeout
        kwargs["connect_args"] = {"check_same_thread": False, "timeout": 15.0}
    else:
        kwargs["pool_pre_ping"] = True
    return create_engine(url, **kwargs)


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    """创建关闭 `expire_on_commit` 的 Session 工厂，便于事务提交后直接读取模型属性。"""
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def init_db(engine: Engine) -> None:
    """在目标数据库上创建尚未存在的 ORM 表与索引，并对既有旧表幂等补齐 Harbor 增量字段。"""
    Base.metadata.create_all(bind=engine)
    _ensure_additive_columns(engine)


def _ensure_additive_columns(engine: Engine) -> None:
    """检查旧版持久化表是否缺少 Harbor 新增列，缺失时在事务内执行 `ALTER TABLE ADD COLUMN`。"""
    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())
    is_pg = engine.dialect.name == "postgresql"

    with engine.begin() as conn:
        for table_name, col_name, col_ddl in _ADDITIVE_COLUMN_DDL:
            if table_name not in existing_tables:
                continue
            cols = {c["name"] for c in inspector.get_columns(table_name)}
            if col_name in cols:
                continue
            ddl_spec = col_ddl.replace("DEFAULT 0", "DEFAULT FALSE") if is_pg else col_ddl
            conn.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {ddl_spec}"))


def _is_tcp_endpoint_reachable(db_url: str) -> bool:
    """快速探测数据库 TCP 端口可达性，避免后台自启动前端在无容器环境下阻塞报错。"""
    parsed = urlparse(db_url)
    host = parsed.hostname or "localhost"
    port = parsed.port or 5432
    try:
        with socket.create_connection((host, port), timeout=DB_PROBE_TIMEOUT_S):
            return True
    except OSError:
        return False
