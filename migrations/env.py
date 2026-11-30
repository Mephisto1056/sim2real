"""
模块名称：migrations/env.py

功能概述：
    - Alembic 数据库迁移环境配置脚本
    - 动态读取 `DATABASE_URL`（通过 `simdeliver.config.get_settings()`）并绑定 `Base.metadata`

对外接口清单 (Public Interfaces)：
    - Func `run_migrations_offline() -> None`: 离线 SQL 生成模式
    - Func `run_migrations_online() -> None`: 在线事务迁移模式

独立运行方式 (Standalone Execution)：
    alembic upgrade head
"""

from __future__ import annotations

from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from simdeliver.config import get_settings
from simdeliver.warehouse.orm import Base

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _get_url() -> str:
    return get_settings().database_url


def run_migrations_offline() -> None:
    """以离线模式生成迁移 SQL。"""
    context.configure(
        url=_get_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """以在线连接模式执行 Alembic 数据库迁移。"""
    section = config.get_section(config.config_ini_section, {})
    section["sqlalchemy.url"] = _get_url()
    connectable = engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
