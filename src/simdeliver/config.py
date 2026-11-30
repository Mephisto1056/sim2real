"""Global configuration for SimDeliver."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Settings:
    """Application settings loaded from environment variables with local defaults."""

    project_root: Path = PROJECT_ROOT
    database_url: str = field(
        default_factory=lambda: os.environ.get(
            "DATABASE_URL",
            "postgresql+psycopg://simdeliver:simdeliver@localhost:5432/simdeliver",
        )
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
    blender_bin: str = field(
        default_factory=lambda: os.environ.get(
            "BLENDER_BIN",
            "/Applications/Blender.app/Contents/MacOS/Blender",
        )
    )


def get_settings() -> Settings:
    """Return a fresh Settings instance reflecting current environment variables."""
    return Settings()
