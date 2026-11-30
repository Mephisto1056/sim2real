"""
模块名称：src/simdeliver/warehouse/diff.py

功能概述：
    - 实现跨版本资产对比引擎（`Version Diff`）与自动 `CHANGELOG.md` 生成器
    - 对比任意两版（如 `v1.0.0` vs `v1.1.0`）的质量得分、视觉面数、碰撞凸包数、总质量、物理沉降峰值速度及文件 SHA-256 增删改清单

对外接口清单 (Public Interfaces)：
    - Func `compute_version_diff(from_manifest, from_qr, to_manifest, to_qr) -> VersionDiff`: 计算量化指标与文件哈希差异
    - Func `render_changelog_md(diff: VersionDiff, from_grade: str, to_grade: str, notes: str = "") -> str`: 渲染 `CHANGELOG.md`

独立运行方式 (Standalone Execution)：
    纯库模块，通过 import 调用。
"""

from __future__ import annotations

from datetime import datetime, timezone

from simdeliver.models.asset_version import VersionDiff
from simdeliver.models.manifest import Manifest
from simdeliver.models.quality_report import QualityReport

__all__ = [
    "compute_version_diff",
    "render_changelog_md",
]


def compute_version_diff(
    from_manifest: Manifest,
    from_qr: QualityReport,
    to_manifest: Manifest,
    to_qr: QualityReport,
) -> VersionDiff:
    """计算同一资产两个版本之间的量化指标变化与文件 SHA-256 差异。

    Args:
        from_manifest: 基准旧版本 Manifest。
        from_qr: 基准旧版本五维质量报告。
        to_manifest: 目标新版本 Manifest。
        to_qr: 目标新版本五维质量报告。

    Returns:
        VersionDiff: 跨版本量化与文件差异契约对象。
    """
    if from_manifest.asset_id != to_manifest.asset_id:
        raise ValueError(
            f"Cannot diff different assets: {from_manifest.asset_id} vs {to_manifest.asset_id}"
        )

    from_files = {entry.path: entry.sha256 for entry in from_manifest.files}
    to_files = {entry.path: entry.sha256 for entry in to_manifest.files}

    added_files = sorted(path for path in to_files if path not in from_files)
    removed_files = sorted(path for path in from_files if path not in to_files)
    modified_files = sorted(
        path for path in to_files if path in from_files and to_files[path] != from_files[path]
    )

    return VersionDiff(
        asset_id=to_manifest.asset_id,
        from_version=from_manifest.version,
        to_version=to_manifest.version,
        score_delta=round(to_qr.quality_score - from_qr.quality_score, 2),
        faces_delta=to_manifest.metadata.visual_faces - from_manifest.metadata.visual_faces,
        convex_hulls_delta=to_manifest.metadata.collision_hulls - from_manifest.metadata.collision_hulls,
        mass_delta_kg=round(
            to_manifest.physics.total_mass_kg - from_manifest.physics.total_mass_kg, 6
        ),
        max_vel_delta_mps=round(
            to_qr.dimensions.physics_smoke.max_vel_mps
            - from_qr.dimensions.physics_smoke.max_vel_mps,
            4,
        ),
        added_files=added_files,
        modified_files=modified_files,
        removed_files=removed_files,
    )


def render_changelog_md(
    diff: VersionDiff,
    from_grade: str = "",
    to_grade: str = "",
    notes: str = "",
) -> str:
    """根据 `VersionDiff` 自动生成结构化 `CHANGELOG.md` 文本。"""
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    grade_line = f"{from_grade} → {to_grade}" if from_grade and to_grade else "N/A"
    lines = [
        f"# CHANGELOG — `{diff.asset_id}` (`v{diff.from_version}` → `v{diff.to_version}`)",
        "",
        f"> 生成时间：{ts}",
        "",
        "## 1. 量化指标变化",
        "",
        "| 指标 | 变更量 (Delta) |",
        "| :--- | :--- |",
        f"| 质量评级 (Grade) | {grade_line} |",
        f"| 综合得分 (Score) | {diff.score_delta:+.2f} |",
        f"| 视觉面数 (Faces) | {diff.faces_delta:+d} |",
        f"| 碰撞凸包数 (CoACD Hulls) | {diff.convex_hulls_delta:+d} |",
        f"| 估算总质量 (kg) | {diff.mass_delta_kg:+.6f} |",
        f"| 沉降峰值速度 (m/s) | {diff.max_vel_delta_mps:+.4f} |",
        "",
        "## 2. 文件 SHA-256 变更明细",
        "",
        f"- **新增文件 ({len(diff.added_files)})**: "
        + (", ".join(f"`{p}`" for p in diff.added_files) if diff.added_files else "无"),
        f"- **变更文件 ({len(diff.modified_files)})**: "
        + (", ".join(f"`{p}`" for p in diff.modified_files) if diff.modified_files else "无"),
        f"- **移除文件 ({len(diff.removed_files)})**: "
        + (", ".join(f"`{p}`" for p in diff.removed_files) if diff.removed_files else "无"),
    ]
    if notes.strip():
        lines.extend(["", "## 3. 工程变更备注", "", notes.strip()])
    lines.append("")
    return "\n".join(lines)
