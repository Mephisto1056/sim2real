"""
模块名称：src/simdeliver/warehouse/service.py

功能概述：
    - 引擎二核心仓库服务 `WarehouseService`：负责资产版本事务入库、SemVer 自动演进、状态机流转、JSONB 检索、版本快照物化与跨版本 Diff
    - 强制执行双盲门禁准入约束：未通过 `PASS` 的质量报告严禁入库或交付

对外接口清单 (Public Interfaces)：
    - Class `WarehouseService`: 版本化数据仓库核心业务服务
    - Func `parse_semver(semver: str) -> tuple[int, int, int]`: 解析 SemVer 三元组
    - Func `bump_semver(semver: str, bump: Literal["patch", "minor", "major"]) -> str`: 递增 SemVer

独立运行方式 (Standalone Execution)：
    纯库模块，通过 import 调用。
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import Engine, Integer, cast, func, or_, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session, sessionmaker

from simdeliver.models.asset_version import AssetSummary, AssetVersion, VersionDiff
from simdeliver.models.common import LifecycleStatus, LineageInfo, SemVerStr
from simdeliver.models.manifest import Manifest
from simdeliver.models.quality_report import QualityReport
from simdeliver.warehouse.db import create_db_engine, create_session_factory
from simdeliver.warehouse.diff import compute_version_diff, render_changelog_md
from simdeliver.warehouse.orm import AssetORM, AssetVersionORM, DeliveryRecordORM, SampleCatalogORM
from simdeliver.warehouse.storage import LocalCASBackend, ObjectStoreBackend, compute_sha256_file, get_object_store

__all__ = [
    "WarehouseService",
    "bump_semver",
    "parse_semver",
]

logger = logging.getLogger(__name__)

_VALID_TRANSITIONS: dict[str, set[str]] = {
    "STAGED": {"VERIFIED", "DEPRECATED"},
    "VERIFIED": {"PUBLISHED", "DEPRECATED"},
    "PUBLISHED": {"DEPRECATED"},
    "DEPRECATED": set(),
}

_AUXILIARY_REPORT_FILES = (
    "manifest.json",
    "quality_report.json",
    "DELIVERY_README.md",
    "QUALITY_REPORT.md",
    "QUALITY_REPORT.html",
)


def parse_semver(semver: str) -> tuple[int, int, int]:
    """将 `MAJOR.MINOR.PATCH` 解析为整数三元组以支持语义化排序。"""
    parts = semver.strip().lstrip("v").split(".")
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        raise ValueError(f"Invalid SemVer string: {semver}")
    return int(parts[0]), int(parts[1]), int(parts[2])


def bump_semver(semver: str, bump: Literal["patch", "minor", "major"]) -> str:
    """按指定级别递增 SemVer 版本号。"""
    major, minor, patch = parse_semver(semver)
    if bump == "major":
        return f"{major + 1}.0.0"
    if bump == "minor":
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"


class WarehouseService:
    """PostgreSQL 16 + CAS 对象存储版本化仓库核心服务。"""

    def __init__(
        self,
        engine: Engine | None = None,
        store: ObjectStoreBackend | None = None,
    ) -> None:
        self.engine = engine or create_db_engine()
        self.session_factory: sessionmaker[Session] = create_session_factory(self.engine)
        self.store = store or get_object_store()

    def _is_postgres(self, session: Session) -> bool:
        bind = session.get_bind()
        return bind.dialect.name == "postgresql"

    def ingest_package(
        self,
        package_dir: Path,
        semver: SemVerStr | None = None,
        bump: Literal["patch", "minor", "major"] | None = None,
        parent_semver: SemVerStr | None = None,
        tags: list[str] | None = None,
        auto_publish: bool = False,
        notes: str = "",
        raw_source_path: Path | None = None,
    ) -> AssetVersion:
        """将引擎一产出包以不可变版本快照形式事务性入库至 PostgreSQL + CAS。

        Args:
            package_dir: 引擎一产出的标准化目录（含 `manifest.json` 与 `quality_report.json`）。
            semver: 显式指定目标版本号；为空时自动从最新入库版本递增或初始化为 `1.0.0`。
            bump: 当 `semver` 为空且资产已存在时的递增级别（默认 `minor`）。
            parent_semver: 显式指定血缘父版本号；为空时默认取当前最新入库版本。
            tags: 附加资产检索标签列表。
            auto_publish: 入库后是否直接流转为 `PUBLISHED` 黄金可交付态。
            notes: 写入 `CHANGELOG.md` 的可选工程变更说明。
            raw_source_path: 可选修前原始粗模文件或目录路径；传入时归档入 CAS 以便切 Harbor 考题配对。

        Returns:
            AssetVersion: 入库成功后的版本契约对象。

        Raises:
            FileNotFoundError: 缺少必要契约文件。
            ValueError: 质量报告未通过 `PASS` 门禁或版本号已存在。
        """
        pkg = package_dir.resolve()
        manifest_path = pkg / "manifest.json"
        qr_path = pkg / "quality_report.json"
        if not manifest_path.is_file() or not qr_path.is_file():
            raise FileNotFoundError(
                f"Package directory must contain manifest.json and quality_report.json: {pkg}"
            )

        manifest = Manifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))
        qr = QualityReport.model_validate_json(qr_path.read_text(encoding="utf-8"))

        # 双盲门禁强约束：未通过物理与文档门禁的资产严禁入库
        if qr.overall_status != "PASS":
            raise ValueError(
                f"Refusing to ingest {manifest.asset_id}: quality_report overall_status={qr.overall_status} "
                f"(blocking_issues={len(qr.blocking_issues)})"
            )

        # 1. 将 manifest.files 与报告/文档写入 CAS 去重池
        file_hashes: dict[str, str] = {}
        for entry in manifest.files:
            src_file = (pkg / entry.path).resolve()
            sha, _ = self.store.put_file(src_file, expected_sha256=entry.sha256)
            file_hashes[entry.path] = sha

        for aux_name in _AUXILIARY_REPORT_FILES:
            aux_path = pkg / aux_name
            if aux_path.is_file():
                aux_sha, _ = self.store.put_file(aux_path)
                file_hashes[aux_name] = aux_sha

        raw_source_sha: str | None = None
        if raw_source_path is not None and raw_source_path.exists():
            raw_source_sha = self._store_raw_source_bundle(raw_source_path)

        manifest_sha = compute_sha256_file(manifest_path)
        qr_sha = compute_sha256_file(qr_path)

        # 2. PostgreSQL 事务入库（使用行级锁防止多 Worker 并发版本号竞态）
        with self.session_factory() as session:
            with session.begin():
                stmt = select(AssetORM).where(AssetORM.asset_id == manifest.asset_id)
                if self._is_postgres(session):
                    stmt = stmt.with_for_update()
                asset_row = session.execute(stmt).scalar_one_or_none()

                existing_versions: list[AssetVersionORM] = []
                if asset_row is not None:
                    existing_versions = list(
                        session.execute(
                            select(AssetVersionORM).where(AssetVersionORM.asset_id == manifest.asset_id)
                        ).scalars()
                    )
                    existing_versions.sort(key=lambda v: parse_semver(v.semver), reverse=True)

                resolved_parent = parent_semver or manifest.lineage.parent_semver
                if resolved_parent is None and existing_versions:
                    resolved_parent = existing_versions[0].semver

                if semver is not None:
                    target_semver = semver
                elif existing_versions:
                    target_semver = bump_semver(existing_versions[0].semver, bump or "minor")
                else:
                    target_semver = manifest.version

                # 若版本与包内 manifest 不一致，同步更新快照内记录的语义版本号
                if target_semver != manifest.version:
                    manifest = manifest.model_copy(
                        update={
                            "version": target_semver,
                            "lineage": LineageInfo(
                                source_sha256=manifest.lineage.source_sha256,
                                parent_semver=resolved_parent,
                                config_hash=manifest.lineage.config_hash,
                                toolchain_version=manifest.lineage.toolchain_version,
                            ),
                        }
                    )
                elif resolved_parent != manifest.lineage.parent_semver:
                    manifest = manifest.model_copy(
                        update={
                            "lineage": LineageInfo(
                                source_sha256=manifest.lineage.source_sha256,
                                parent_semver=resolved_parent,
                                config_hash=manifest.lineage.config_hash,
                                toolchain_version=manifest.lineage.toolchain_version,
                            )
                        }
                    )

                dup = session.execute(
                    select(AssetVersionORM).where(
                        AssetVersionORM.asset_id == manifest.asset_id,
                        AssetVersionORM.semver == target_semver,
                    )
                ).scalar_one_or_none()
                if dup is not None:
                    raise ValueError(
                        f"Asset version {manifest.asset_id} v{target_semver} already exists in warehouse."
                    )

                # 计算与父版本的 Diff 并生成 CHANGELOG.md
                changelog_md = f"# CHANGELOG — `{manifest.asset_id}` (`v{target_semver}`)\n\n- 首次准入入库。\n"
                if resolved_parent is not None:
                    parent_row = next((v for v in existing_versions if v.semver == resolved_parent), None)
                    if parent_row is not None:
                        parent_manifest = Manifest.model_validate(parent_row.manifest_json)
                        parent_qr = QualityReport.model_validate(parent_row.quality_report_json)
                        diff = compute_version_diff(parent_manifest, parent_qr, manifest, qr)
                        changelog_md = render_changelog_md(
                            diff,
                            from_grade=parent_row.qa_grade,
                            to_grade=qr.quality_grade,
                            notes=notes,
                        )

                # 将快照索引写入 CAS 存储
                if isinstance(self.store, LocalCASBackend):
                    snapshot_uri = self.store.write_snapshot_index(
                        manifest.asset_id, target_semver, file_hashes
                    )
                else:
                    snapshot_uri = f"cas://remote/snapshots/{manifest.asset_id}/v{target_semver}"

                merged_tags = sorted(set(manifest.metadata.tags) | set(tags or []))
                initial_status: LifecycleStatus = "PUBLISHED" if auto_publish else "VERIFIED"

                if asset_row is None:
                    asset_row = AssetORM(
                        asset_id=manifest.asset_id,
                        name=manifest.metadata.name,
                        category=manifest.metadata.category,
                        tags=merged_tags,
                        is_articulated=manifest.metadata.is_articulated,
                        latest_published_version=target_semver if auto_publish else None,
                    )
                    session.add(asset_row)
                else:
                    asset_row.tags = sorted(set(asset_row.tags or []) | set(merged_tags))
                    asset_row.is_articulated = asset_row.is_articulated or manifest.metadata.is_articulated
                    if auto_publish:
                        asset_row.latest_published_version = target_semver

                ver_row = AssetVersionORM(
                    id=uuid.uuid4(),
                    asset_id=manifest.asset_id,
                    semver=target_semver,
                    parent_semver=resolved_parent,
                    lifecycle_status=initial_status,
                    source_sha256=manifest.lineage.source_sha256,
                    raw_source_sha256=raw_source_sha,
                    config_hash=manifest.lineage.config_hash,
                    qa_grade=qr.quality_grade,
                    qa_score=qr.quality_score,
                    manifest_json=manifest.model_dump(mode="json"),
                    quality_report_json=qr.model_dump(mode="json"),
                    changelog_md=changelog_md,
                    snapshot_uri=snapshot_uri,
                )
                session.add(ver_row)
                session.flush()
                return self._orm_to_asset_version(ver_row, manifest_sha, qr_sha)

    def transition_status(
        self,
        asset_id: str,
        semver: SemVerStr,
        target_status: LifecycleStatus,
    ) -> AssetVersion:
        """执行资产版本生命周期状态流转并同步主表 `latest_published_version`。"""
        with self.session_factory() as session:
            with session.begin():
                ver_row = session.execute(
                    select(AssetVersionORM).where(
                        AssetVersionORM.asset_id == asset_id,
                        AssetVersionORM.semver == semver,
                    )
                ).scalar_one_or_none()
                if ver_row is None:
                    raise FileNotFoundError(f"AssetVersion not found: {asset_id} v{semver}")

                allowed = _VALID_TRANSITIONS.get(ver_row.lifecycle_status, set())
                if target_status not in allowed:
                    raise ValueError(
                        f"Invalid lifecycle transition: {ver_row.lifecycle_status} -> {target_status}"
                    )

                ver_row.lifecycle_status = target_status
                asset_row = session.execute(
                    select(AssetORM).where(AssetORM.asset_id == asset_id)
                ).scalar_one()

                if target_status == "PUBLISHED":
                    asset_row.latest_published_version = semver
                elif target_status == "DEPRECATED" and asset_row.latest_published_version == semver:
                    # 若当前推荐发布版被废弃，回退至剩余最新 PUBLISHED 版本
                    remaining = list(
                        session.execute(
                            select(AssetVersionORM).where(
                                AssetVersionORM.asset_id == asset_id,
                                AssetVersionORM.lifecycle_status == "PUBLISHED",
                                AssetVersionORM.semver != semver,
                            )
                        ).scalars()
                    )
                    remaining.sort(key=lambda v: parse_semver(v.semver), reverse=True)
                    asset_row.latest_published_version = remaining[0].semver if remaining else None

                session.flush()
                return self._orm_to_asset_version(ver_row)

    def query_assets(
        self,
        category: str | None = None,
        qa_grade: str | None = None,
        is_articulated: bool | None = None,
        max_convex_hulls: int | None = None,
        max_faces: int | None = None,
        min_score: float | None = None,
        tag: str | None = None,
        search: str | None = None,
    ) -> list[dict[str, Any]]:
        """多维度检索入库资产（PostgreSQL 下推原生 JSONB SQL 过滤，SQLite 兼容回退）。"""
        with self.session_factory() as session:
            is_pg = session.bind is not None and session.bind.dialect.name == "postgresql"
            if is_pg:
                return self._query_assets_postgresql(
                    session,
                    category=category,
                    qa_grade=qa_grade,
                    is_articulated=is_articulated,
                    max_convex_hulls=max_convex_hulls,
                    max_faces=max_faces,
                    min_score=min_score,
                    tag=tag,
                    search=search,
                )
            return self._query_assets_sqlite_fallback(
                session,
                category=category,
                qa_grade=qa_grade,
                is_articulated=is_articulated,
                max_convex_hulls=max_convex_hulls,
                max_faces=max_faces,
                min_score=min_score,
                tag=tag,
                search=search,
            )

    def _query_assets_postgresql(
        self,
        session: Session,
        category: str | None,
        qa_grade: str | None,
        is_articulated: bool | None,
        max_convex_hulls: int | None,
        max_faces: int | None,
        min_score: float | None,
        tag: str | None,
        search: str | None,
    ) -> list[dict[str, Any]]:
        """PostgreSQL 方言下使用 SQL JOIN + 原生 JSONB 运算符（@> / #>>）下推过滤条件，零 N+1 查询。"""
        ver_stats = (
            select(
                AssetVersionORM.asset_id.label("asset_id"),
                func.count(AssetVersionORM.id).label("version_count"),
                func.max(AssetVersionORM.ingested_at).label("max_ingested_at"),
            )
            .group_by(AssetVersionORM.asset_id)
            .subquery()
        )
        stmt = (
            select(AssetORM, AssetVersionORM, ver_stats.c.version_count)
            .join(ver_stats, AssetORM.asset_id == ver_stats.c.asset_id)
            .join(AssetVersionORM, AssetORM.asset_id == AssetVersionORM.asset_id)
            .where(
                or_(
                    AssetVersionORM.semver == AssetORM.latest_published_version,
                    (AssetORM.latest_published_version.is_(None))
                    & (AssetVersionORM.ingested_at == ver_stats.c.max_ingested_at),
                )
            )
            .order_by(AssetORM.created_at.desc())
        )
        if category:
            stmt = stmt.where(AssetORM.category == category)
        if is_articulated is not None:
            stmt = stmt.where(AssetORM.is_articulated == is_articulated)
        if tag:
            # PostgreSQL JSONB @> 包含查询
            stmt = stmt.where(cast(AssetORM.tags, JSONB).contains([tag]))
        if search:
            pattern = f"%{search}%"
            stmt = stmt.where(or_(AssetORM.asset_id.ilike(pattern), AssetORM.name.ilike(pattern)))
        if qa_grade:
            stmt = stmt.where(AssetVersionORM.qa_grade == qa_grade)
        if min_score is not None:
            stmt = stmt.where(AssetVersionORM.qa_score >= min_score)
        if max_faces is not None:
            stmt = stmt.where(
                cast(
                    func.jsonb_extract_path_text(
                        cast(AssetVersionORM.manifest_json, JSONB), "metadata", "visual_faces"
                    ),
                    Integer,
                )
                <= max_faces
            )
        if max_convex_hulls is not None:
            stmt = stmt.where(
                cast(
                    func.jsonb_extract_path_text(
                        cast(AssetVersionORM.quality_report_json, JSONB),
                        "dimensions",
                        "collision",
                        "convex_hulls",
                    ),
                    Integer,
                )
                <= max_convex_hulls
            )

        rows = session.execute(stmt).all()
        results: list[dict[str, Any]] = []
        for asset, selected, ver_count in rows:
            manifest_meta = selected.manifest_json.get("metadata", {})
            qr_dims = selected.quality_report_json.get("dimensions", {})
            hulls = int(qr_dims.get("collision", {}).get("convex_hulls", manifest_meta.get("collision_hulls", 0)))
            faces = int(manifest_meta.get("visual_faces", 0))
            results.append(
                self._format_query_row(asset, selected, faces=faces, hulls=hulls, version_count=int(ver_count))
            )
        return results

    def _query_assets_sqlite_fallback(
        self,
        session: Session,
        category: str | None,
        qa_grade: str | None,
        is_articulated: bool | None,
        max_convex_hulls: int | None,
        max_faces: int | None,
        min_score: float | None,
        tag: str | None,
        search: str | None,
    ) -> list[dict[str, Any]]:
        """SQLite 单元测试兼容回退（批量拉取避免 N+1 查询）。"""
        stmt = select(AssetORM).order_by(AssetORM.created_at.desc())
        if category:
            stmt = stmt.where(AssetORM.category == category)
        if is_articulated is not None:
            stmt = stmt.where(AssetORM.is_articulated == is_articulated)

        assets = list(session.execute(stmt).scalars())
        if not assets:
            return []

        asset_ids = [a.asset_id for a in assets]
        all_versions = list(
            session.execute(
                select(AssetVersionORM).where(AssetVersionORM.asset_id.in_(asset_ids))
            ).scalars()
        )
        versions_by_asset: dict[str, list[AssetVersionORM]] = {}
        for ver in all_versions:
            versions_by_asset.setdefault(ver.asset_id, []).append(ver)

        results: list[dict[str, Any]] = []
        for asset in assets:
            if tag and tag not in (asset.tags or []):
                continue
            if search and search.lower() not in asset.asset_id.lower() and search.lower() not in asset.name.lower():
                continue

            versions = versions_by_asset.get(asset.asset_id, [])
            if not versions:
                continue
            versions.sort(key=lambda v: parse_semver(v.semver), reverse=True)

            selected = versions[0]
            if asset.latest_published_version:
                pub = next((v for v in versions if v.semver == asset.latest_published_version), None)
                if pub is not None:
                    selected = pub

            manifest_meta = selected.manifest_json.get("metadata", {})
            qr_dims = selected.quality_report_json.get("dimensions", {})
            hulls = int(qr_dims.get("collision", {}).get("convex_hulls", manifest_meta.get("collision_hulls", 0)))
            faces = int(manifest_meta.get("visual_faces", 0))

            if qa_grade and selected.qa_grade != qa_grade:
                continue
            if min_score is not None and selected.qa_score < min_score:
                continue
            if max_convex_hulls is not None and hulls > max_convex_hulls:
                continue
            if max_faces is not None and faces > max_faces:
                continue

            results.append(
                self._format_query_row(asset, selected, faces=faces, hulls=hulls, version_count=len(versions))
            )
        return results

    @staticmethod
    def _format_query_row(
        asset: AssetORM,
        selected: AssetVersionORM,
        faces: int,
        hulls: int,
        version_count: int,
    ) -> dict[str, Any]:
        return {
            "asset": AssetSummary(
                asset_id=asset.asset_id,
                name=asset.name,
                category=asset.category,  # type: ignore[arg-type]
                tags=list(asset.tags or []),
                is_articulated=asset.is_articulated,
                latest_published_version=asset.latest_published_version,
                created_at=asset.created_at,
            ).model_dump(mode="json"),
            "latest_version": {
                "semver": selected.semver,
                "lifecycle_status": selected.lifecycle_status,
                "qa_grade": selected.qa_grade,
                "qa_score": selected.qa_score,
                "visual_faces": faces,
                "collision_hulls": hulls,
                "ingested_at": selected.ingested_at.isoformat(),
            },
            "version_count": version_count,
        }

    def list_versions(self, asset_id: str) -> list[AssetVersion]:
        """列出指定资产的所有入库版本（按 SemVer 降序）。"""
        with self.session_factory() as session:
            rows = list(
                session.execute(
                    select(AssetVersionORM).where(AssetVersionORM.asset_id == asset_id)
                ).scalars()
            )
            rows.sort(key=lambda v: parse_semver(v.semver), reverse=True)
            return [self._orm_to_asset_version(r) for r in rows]

    def get_version_detail(self, asset_id: str, semver: str) -> dict[str, Any]:
        """获取指定资产版本的完整元信息、Manifest、五维质量报告与 Changelog。"""
        with self.session_factory() as session:
            row = session.execute(
                select(AssetVersionORM).where(
                    AssetVersionORM.asset_id == asset_id,
                    AssetVersionORM.semver == semver,
                )
            ).scalar_one_or_none()
            if row is None:
                raise FileNotFoundError(f"AssetVersion not found: {asset_id} v{semver}")
            return {
                "version": self._orm_to_asset_version(row).model_dump(mode="json"),
                "manifest": row.manifest_json,
                "quality_report": row.quality_report_json,
                "changelog_md": row.changelog_md,
            }

    def diff_versions(self, asset_id: str, from_semver: str, to_semver: str) -> tuple[VersionDiff, str]:
        """计算任意两个入库版本之间的 `VersionDiff` 与 `CHANGELOG.md`。"""
        with self.session_factory() as session:
            from_row = session.execute(
                select(AssetVersionORM).where(
                    AssetVersionORM.asset_id == asset_id,
                    AssetVersionORM.semver == from_semver,
                )
            ).scalar_one_or_none()
            to_row = session.execute(
                select(AssetVersionORM).where(
                    AssetVersionORM.asset_id == asset_id,
                    AssetVersionORM.semver == to_semver,
                )
            ).scalar_one_or_none()
            if from_row is None or to_row is None:
                raise FileNotFoundError(
                    f"Version not found for diff: {asset_id} {from_semver} -> {to_semver}"
                )
            diff = compute_version_diff(
                Manifest.model_validate(from_row.manifest_json),
                QualityReport.model_validate(from_row.quality_report_json),
                Manifest.model_validate(to_row.manifest_json),
                QualityReport.model_validate(to_row.quality_report_json),
            )
            changelog = render_changelog_md(diff, from_grade=from_row.qa_grade, to_grade=to_row.qa_grade)
            return diff, changelog

    def materialize_version(self, asset_id: str, semver: str, dest_dir: Path) -> tuple[AssetVersionORM, Manifest, QualityReport]:
        """从 CAS 对象池将指定版本的全部资产文件物化到目标目录。"""
        with self.session_factory() as session:
            row = session.execute(
                select(AssetVersionORM).where(
                    AssetVersionORM.asset_id == asset_id,
                    AssetVersionORM.semver == semver,
                )
            ).scalar_one_or_none()
            if row is None:
                raise FileNotFoundError(f"AssetVersion not found: {asset_id} v{semver}")

            manifest = Manifest.model_validate(row.manifest_json)
            qr = QualityReport.model_validate(row.quality_report_json)
            self.store.materialize_snapshot(manifest, dest_dir)
            (dest_dir / "manifest.json").write_text(manifest.model_dump_json(indent=2), encoding="utf-8")
            (dest_dir / "quality_report.json").write_text(qr.model_dump_json(indent=2), encoding="utf-8")
            (dest_dir / "CHANGELOG.md").write_text(row.changelog_md, encoding="utf-8")
            return row, manifest, qr

    def list_samples(self, asset_id: str | None = None) -> list[dict[str, Any]]:
        """列出已切出的黄金/定制静态 Sample 与 Harbor 大题包记录（LEFT JOIN 兼容多资产大题）。"""
        with self.session_factory() as session:
            stmt = (
                select(SampleCatalogORM, AssetVersionORM)
                .outerjoin(AssetVersionORM, SampleCatalogORM.asset_version_id == AssetVersionORM.id)
                .order_by(SampleCatalogORM.created_at.desc())
            )
            if asset_id:
                stmt = stmt.where(AssetVersionORM.asset_id == asset_id)
            rows = session.execute(stmt).all()
            return [
                {
                    "sample_id": row.sample_id,
                    "asset_version_id": str(row.asset_version_id) if row.asset_version_id else None,
                    "harbor_task_id": row.harbor_task_id,
                    "asset_id": ver.asset_id if ver is not None else (row.harbor_task_id or "composite_scene"),
                    "semver": ver.semver if ver is not None else "1.0.0",
                    "sample_type": row.sample_type,
                    "client_profile": row.client_profile,
                    "target_faces": row.target_faces,
                    "archive_uri": row.archive_uri,
                    "archive_sha256": row.archive_sha256,
                    "delivery_readme_uri": row.delivery_readme_uri,
                    "created_at": row.created_at.isoformat(),
                }
                for row, ver in rows
            ]

    def list_deliveries(self, client_name: str | None = None, delivery_id: str | None = None) -> list[dict[str, Any]]:
        """检索客户交付溯源与独占锁台账（LEFT JOIN 兼容单品静态切片与多资产 Harbor 大题包）。"""
        with self.session_factory() as session:
            stmt = (
                select(DeliveryRecordORM, SampleCatalogORM, AssetVersionORM)
                .join(SampleCatalogORM, DeliveryRecordORM.sample_id == SampleCatalogORM.sample_id)
                .outerjoin(AssetVersionORM, SampleCatalogORM.asset_version_id == AssetVersionORM.id)
                .order_by(DeliveryRecordORM.delivered_at.desc())
            )
            if delivery_id:
                stmt = stmt.where(DeliveryRecordORM.delivery_id == delivery_id)
            if client_name:
                stmt = stmt.where(DeliveryRecordORM.client_name.ilike(f"%{client_name}%"))
            rows = session.execute(stmt).all()
            return [
                {
                    "delivery_id": row.delivery_id,
                    "sample_id": row.sample_id,
                    "harbor_task_id": sample.harbor_task_id,
                    "asset_id": ver.asset_id if ver is not None else (sample.harbor_task_id or "composite_scene"),
                    "semver": ver.semver if ver is not None else "1.0.0",
                    "client_profile": sample.client_profile,
                    "client_name": row.client_name,
                    "purpose": row.purpose,
                    "exclusivity_scope": row.exclusivity_scope,
                    "exclusive_until": row.exclusive_until.isoformat() if row.exclusive_until else None,
                    "include_trajectories": row.include_trajectories,
                    "doc_gate_verified": row.doc_gate_verified,
                    "notes": row.notes,
                    "archive_sha256": sample.archive_sha256,
                    "delivered_at": row.delivered_at.isoformat(),
                }
                for row, sample, ver in rows
            ]

    def _store_raw_source_bundle(self, raw_source_path: Path) -> str:
        """将修前原始输入单文件或装配体目录确定性打包写入 CAS，返回其 SHA-256。"""
        import tempfile
        from simdeliver.packager.slicer import build_deterministic_tar_gz

        resolved = raw_source_path.resolve()
        if resolved.is_file():
            sha, _ = self.store.put_file(resolved)
            return sha
        with tempfile.TemporaryDirectory(prefix="simdeliver_raw_cas_") as tmp:
            tar_file = Path(tmp) / "raw_source.tar.gz"
            _, sha = build_deterministic_tar_gz(resolved, tar_file)
            self.store.put_file(tar_file, expected_sha256=sha)
            return sha

    def _orm_to_asset_version(
        self,
        row: AssetVersionORM,
        manifest_sha: str | None = None,
        qr_sha: str | None = None,
    ) -> AssetVersion:
        import json
        from simdeliver.warehouse.storage import compute_sha256_bytes

        m_sha = manifest_sha or compute_sha256_bytes(
            json.dumps(row.manifest_json, sort_keys=True).encode("utf-8")
        )
        q_sha = qr_sha or compute_sha256_bytes(
            json.dumps(row.quality_report_json, sort_keys=True).encode("utf-8")
        )
        return AssetVersion(
            id=row.id,
            asset_id=row.asset_id,
            semver=row.semver,
            parent_semver=row.parent_semver,
            lifecycle_status=row.lifecycle_status,  # type: ignore[arg-type]
            lineage=LineageInfo(
                source_sha256=row.source_sha256,
                parent_semver=row.parent_semver,
                config_hash=row.config_hash,
                toolchain_version=row.manifest_json.get("lineage", {}).get("toolchain_version", "0.1.0"),
            ),
            raw_source_sha256=row.raw_source_sha256,
            qa_grade=row.qa_grade,  # type: ignore[arg-type]
            qa_score=float(row.qa_score),
            snapshot_uri=row.snapshot_uri,
            manifest_sha256=m_sha,
            quality_report_sha256=q_sha,
            changelog_md=row.changelog_md,
            ingested_at=row.ingested_at,
        )
