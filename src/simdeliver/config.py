"""
模块名称：src/simdeliver/config.py

功能概述：
    - 统一管理 SimDeliver 全局运行配置（数据库连接、CAS 存储路径、交付产物目录、Blender 路径与 Web 守护进程参数）
    - 支持通过环境变量覆盖所有本地默认值，保证宿主机 CLI、后台守护前端与 Docker 容器行为一致

对外接口清单 (Public Interfaces)：
    - Const `PROJECT_ROOT`: 工程根目录绝对路径
    - Class `Settings`: 不可变全局配置数据类
    - Func  `get_settings() -> Settings`: 读取当前环境变量并返回最新配置实例

独立运行方式 (Standalone Execution)：
    纯库模块，通过 import 调用。
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

__all__ = [
    "PROJECT_ROOT",
    "Settings",
    "get_settings",
]

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_WEB_HOST = "127.0.0.1"
DEFAULT_WEB_PORT = 8000
DEFAULT_POSTGRES_URL = "postgresql+psycopg://simdeliver:simdeliver@localhost:5433/simdeliver"


def _parse_bool_env(name: str, default: bool = True) -> bool:
    """解析布尔型环境变量（0/false/no/off 视为 False）。"""
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off"}


@dataclass(frozen=True)
class Settings:
    """从环境变量加载的全局配置快照（含工程级默认回退值）。"""

    project_root: Path = PROJECT_ROOT
    database_url: str = field(
        default_factory=lambda: os.environ.get("DATABASE_URL", DEFAULT_POSTGRES_URL)
    )
    storage_uri: str = field(
        default_factory=lambda: os.environ.get(
            "STORAGE_URI",
            str(PROJECT_ROOT / "warehouse_store"),
        )
    )
    deliveries_dir: Path = field(
        default_factory=lambda: Path(
            os.environ.get("DELIVERIES_DIR", str(PROJECT_ROOT / "deliveries"))
        )
    )
    schemas_dir: Path = field(
        default_factory=lambda: Path(
            os.environ.get("SCHEMAS_DIR", str(PROJECT_ROOT / "schemas"))
        )
    )
    configs_dir: Path = field(
        default_factory=lambda: Path(
            os.environ.get("CONFIGS_DIR", str(PROJECT_ROOT / "configs"))
        )
    )
    runtime_dir: Path = field(
        default_factory=lambda: Path(
            os.environ.get(
                "SIMDELIVER_RUNTIME_DIR",
                str(PROJECT_ROOT / "warehouse_store" / "runtime"),
            )
        )
    )
    blender_bin: str = field(
        default_factory=lambda: os.environ.get(
            "BLENDER_BIN",
            "/Applications/Blender.app/Contents/MacOS/Blender",
        )
    )
    web_host: str = field(
        default_factory=lambda: os.environ.get("SIMDELIVER_WEB_HOST", DEFAULT_WEB_HOST)
    )
    web_port: int = field(
        default_factory=lambda: int(os.environ.get("SIMDELIVER_WEB_PORT", str(DEFAULT_WEB_PORT)))
    )
    auto_web: bool = field(
        default_factory=lambda: _parse_bool_env("SIMDELIVER_AUTO_WEB", default=True)
    )


def get_settings() -> Settings:
    """读取当前环境变量并返回全新的 `Settings` 实例。"""
    return Settings()
