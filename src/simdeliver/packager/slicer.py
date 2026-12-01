"""
模块名称：src/simdeliver/packager/slicer.py

功能概述：
    - 实现确定性 `.tar.gz` 打包工具与基于客户 `ClientProfile` 的 Sample 一键切片器
    - 从 CAS 对象存储物化已入库资产版本，按仿真器规格（Isaac Sim / MuJoCo / SAPIEN）筛选格式与贴图，重建局部 `manifest.json` 与 `DELIVERY_README.md`
    - 打包前强制执行 Gate C（文档与实物 SHA-256 100% 一致性反查），随后落盘 `.tar.gz` 并在事务中写入 `samples_catalog` 与 `delivery_records`

对外接口清单 (Public Interfaces)：
    - Class `SampleExportResult`: Sample 切片打包与交付台账写入结果
    - Func `build_deterministic_tar_gz(source_dir: Path, output_tar_gz: Path) -> tuple[Path, str]`: 生成确定性归档与 SHA-256
    - Func `load_client_profile(profile_id: str) -> ClientProfile`: 加载指定客户 Profile YAML
    - Func `list_client_profiles() -> list[ClientProfile]`: 列出 `configs/client_profiles/` 下全部 Profile
    - Func `export_custom_sample(...) -> SampleExportResult`: 切片、校验、打包并入库登记

独立运行方式 (Standalone Execution)：
    纯库模块，通过 import 调用；命令行可通过 `simdeliver export-sample` 触发。
"""

from __future__ import annotations

import gzip
import logging
import shutil
import tarfile
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from sqlalchemy import select

from simdeliver.config import get_settings
from simdeliver.models.asset_version import DeliveryRecord, SampleCatalogEntry
from simdeliver.models.client_profile import ClientProfile
from simdeliver.models.common import FileEntry, StrictModel
from simdeliver.models.manifest import ExportEntries, Manifest
from simdeliver.models.schema_export import export_all_schemas
from simdeliver.qa_gate import verify_gate_c_doc_parity
from simdeliver.reporting import render_delivery_readme
from simdeliver.reporting.engine import render_quality_report_docs
from simdeliver.warehouse.orm import AssetVersionORM, DeliveryRecordORM, SampleCatalogORM
from simdeliver.warehouse.service import WarehouseService
from simdeliver.warehouse.storage import compute_sha256_file

__all__ = [
    "SampleExportResult",
    "build_deterministic_tar_gz",
    "load_client_profile",
    "list_client_profiles",
    "export_custom_sample",
]

logger = logging.getLogger(__name__)


class SampleExportResult(StrictModel):
    """Sample 定制切片导出与客户交付台账记录汇总。"""

    sample: SampleCatalogEntry
    delivery: DeliveryRecord | None = None
    archive_path: str
    doc_gate_passed: bool
    warnings: list[str] = []


def build_deterministic_tar_gz(source_dir: Path, output_tar_gz: Path) -> tuple[Path, str]:
    """将目录打包为跨平台确定性 `.tar.gz`（固定排序、mtime=0、uid/gid=0）并计算 SHA-256。

    Args:
        source_dir: 待打包的本地目录。
        output_tar_gz: 目标 `.tar.gz` 输出路径。

    Returns:
        tuple[Path, str]: `(归档路径, 归档 SHA-256 摘要)`。
    """
    src = source_dir.resolve()
    out = output_tar_gz.resolve()
    out.parent.mkdir(parents=True, exist_ok=True)

    def _normalize_tarinfo(info: tarfile.TarInfo) -> tarfile.TarInfo:
        # 归零时间戳与属主信息，确保相同输入在 macOS 与 Linux 容器产出完全一致的 SHA-256
        info.uid = 0
        info.gid = 0
        info.uname = "simdeliver"
        info.gname = "simdeliver"
        info.mtime = 0
        return info

    all_files = sorted(p for p in src.rglob("*") if p.is_file())
    with out.open("wb") as raw_fh:
        # 显式置空 gzip header 中的 filename 与 mtime，保证不同文件名/时间下归档 SHA-256 严格一致
        with gzip.GzipFile(filename="", fileobj=raw_fh, mode="wb", mtime=0) as gz_fh:
            with tarfile.open(fileobj=gz_fh, mode="w") as tar:
                for file_path in all_files:
                    rel_name = file_path.relative_to(src).as_posix()
                    tar.add(file_path, arcname=rel_name, filter=_normalize_tarinfo)

    return out, compute_sha256_file(out)


def load_client_profile(profile_id: str) -> ClientProfile:
    """从 `configs/client_profiles/` 加载指定 `profile_id` 的 YAML 配置。"""
    profiles_dir = get_settings().configs_dir / "client_profiles"
    candidate = profiles_dir / f"{profile_id}.yaml"
    if not candidate.is_file():
        raise FileNotFoundError(f"Client profile not found: {profile_id} (expected {candidate})")
    return ClientProfile.from_yaml(candidate)


def list_client_profiles() -> list[ClientProfile]:
    """列出 `configs/client_profiles/` 下的全部可用客户 Profile。"""
    profiles_dir = get_settings().configs_dir / "client_profiles"
    if not profiles_dir.is_dir():
        return []
    return [ClientProfile.from_yaml(p) for p in sorted(profiles_dir.glob("*.yaml"))]


def _select_files_for_profile(manifest: Manifest, profile: ClientProfile) -> tuple[list[FileEntry], ExportEntries]:
    """依据客户 Profile 过滤所需仿真格式、碰撞体、贴图与预览图文件列表。"""
    wanted = set(profile.required_formats)
    allowed_paths: set[str] = set()
    exports = manifest.exports

    new_usd = exports.usd if ("usd" in wanted and exports.usd) else None
    new_urdf = exports.urdf if ("urdf" in wanted and exports.urdf) else None
    new_mjcf = exports.mjcf if ("mjcf" in wanted and exports.mjcf) else None
    new_glb = exports.visual_glb if ("visual_glb" in wanted and exports.visual_glb) else None
    new_obj = exports.visual_obj if ("visual_obj" in wanted and exports.visual_obj) else None
    new_collisions = list(exports.collisions) if "collisions" in wanted else []
    new_textures = list(exports.textures) if profile.include_textures else []
    new_previews = dict(exports.previews) if "previews" in wanted else {}

    for p in (new_usd, new_urdf, new_mjcf, new_glb, new_obj):
        if p:
            allowed_paths.add(p)
    allowed_paths.update(new_collisions)
    allowed_paths.update(new_textures)
    allowed_paths.update(new_previews.values())

    # 若包含 OBJ 或 URDF/MJCF/USD，保留关联的 visual/collisions/meshes 依赖以防加载断链
    for entry in manifest.files:
        if entry.path in allowed_paths:
            continue
        if ("urdf" in wanted or "mjcf" in wanted or "usd" in wanted) and (
            entry.path.startswith("visual/") or entry.path.startswith("collisions/")
        ):
            if entry.path.endswith(".mtl") or entry.path.endswith(".obj"):
                allowed_paths.add(entry.path)

    selected_entries = [e for e in manifest.files if e.path in allowed_paths]
    new_exports = ExportEntries(
        usd=new_usd,
        urdf=new_urdf,
        mjcf=new_mjcf,
        visual_glb=new_glb,
        visual_obj=new_obj,
        collisions=new_collisions,
        textures=new_textures,
        previews=new_previews,
    )
    return selected_entries, new_exports


def export_custom_sample(
    warehouse: WarehouseService,
    asset_id: str,
    semver: str,
    profile_id: str,
    sample_type: Literal["GOLDEN_STANDARD", "CLIENT_CUSTOM"] = "CLIENT_CUSTOM",
    client_name: str | None = None,
    purpose: str = "POC售前测试",
    notes: str = "",
    output_dir: Path | None = None,
    allow_unverified_published: bool = False,
) -> SampleExportResult:
    """从仓库物化资产版本，按客户 Profile 切片打包并写入 Sample 目录与交付台账。

    Args:
        warehouse: 引擎二仓库服务实例。
        asset_id: 资产标识。
        semver: 目标语义化版本号。
        profile_id: 客户 Profile ID（如 `isaac_usd` / `mujoco_xml` / `sapien_urdf`）。
        sample_type: `GOLDEN_STANDARD` 或 `CLIENT_CUSTOM`。
        client_name: 客户名称；提供时自动写入 `delivery_records` 溯源台账。
        purpose: 交付用途说明。
        notes: 客户兼容备注。
        output_dir: 可选交付包落盘目录（默认为 `settings.deliveries_dir`）。
        allow_unverified_published: 是否允许从未正式 `PUBLISHED` 的 `VERIFIED` 版本切片（默认允许 `VERIFIED`/`PUBLISHED`，禁止 `DEPRECATED`/`STAGED`）。

    Returns:
        SampleExportResult: Sample 记录、交付台账记录与本地 `.tar.gz` 路径。
    """
    profile = load_client_profile(profile_id)
    settings = get_settings()
    deliveries_root = (output_dir or settings.deliveries_dir).resolve()
    deliveries_root.mkdir(parents=True, exist_ok=True)

    warnings: list[str] = []

    with tempfile.TemporaryDirectory(prefix="simdeliver_slice_") as tmp:
        tmp_path = Path(tmp)
        raw_dir = tmp_path / "raw"
        slice_dir = tmp_path / "sliced"
        slice_dir.mkdir(parents=True, exist_ok=True)

        ver_row, manifest, qr = warehouse.materialize_version(asset_id, semver, raw_dir)
        if ver_row.lifecycle_status == "DEPRECATED":
            raise ValueError(f"Cannot export sample from DEPRECATED version: {asset_id} v{semver}")
        if ver_row.lifecycle_status == "STAGED" and not allow_unverified_published:
            raise ValueError(f"Cannot export sample from STAGED version: {asset_id} v{semver}")

        if manifest.metadata.visual_faces > profile.target_faces:
            warnings.append(
                f"Asset faces ({manifest.metadata.visual_faces}) exceeds profile target_faces ({profile.target_faces}). "
                f"如需严格压减面数请重跑: simdeliver run --target-faces {profile.target_faces}"
            )
        if manifest.metadata.collision_hulls > profile.max_convex_hulls:
            warnings.append(
                f"Asset collision hulls ({manifest.metadata.collision_hulls}) exceeds profile max ({profile.max_convex_hulls})."
            )

        selected_entries, sliced_exports = _select_files_for_profile(manifest, profile)
        for entry in selected_entries:
            src_file = raw_dir / entry.path
            dst_file = slice_dir / entry.path
            dst_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src_file, dst_file)

        if profile.include_quality_report:
            for qr_name in ("quality_report.json", "QUALITY_REPORT.md", "QUALITY_REPORT.html", "CHANGELOG.md"):
                src_qr = raw_dir / qr_name
                if src_qr.is_file():
                    shutil.copyfile(src_qr, slice_dir / qr_name)
            if not (slice_dir / "QUALITY_REPORT.md").is_file() or not (slice_dir / "QUALITY_REPORT.html").is_file():
                render_quality_report_docs(qr, slice_dir, previews=dict(sliced_exports.previews))

        if profile.include_schemas:
            export_all_schemas(slice_dir / "schemas")

        sliced_metadata = manifest.metadata
        if profile.coordinate_system != manifest.metadata.coordinate_system:
            _convert_slice_coordinate_system(slice_dir, manifest.metadata.coordinate_system, profile.coordinate_system)
            sliced_metadata = manifest.metadata.model_copy(
                update={"coordinate_system": profile.coordinate_system}
            )
            # 坐标转换后刷新已切片文件的字节数与 SHA-256
            refreshed: list[FileEntry] = []
            for entry in selected_entries:
                p = slice_dir / entry.path
                refreshed.append(
                    FileEntry(
                        path=entry.path,
                        size_bytes=p.stat().st_size,
                        sha256=compute_sha256_file(p),
                        role=entry.role,
                    )
                )
            selected_entries = refreshed

        sliced_manifest = manifest.model_copy(
            update={
                "metadata": sliced_metadata,
                "exports": sliced_exports,
                "files": selected_entries,
                "total_size_bytes": sum(e.size_bytes for e in selected_entries),
            }
        )
        (slice_dir / "manifest.json").write_text(sliced_manifest.model_dump_json(indent=2), encoding="utf-8")

        readme_path = render_delivery_readme(sliced_manifest, slice_dir)
        gate_c_dim, gate_c_issues = verify_gate_c_doc_parity(slice_dir, readme_path)
        if gate_c_dim.status != "PASS":
            raise RuntimeError(
                f"Sample slice failed Gate C doc parity: {[i.message for i in gate_c_issues]}"
            )

        ts_tag = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
        short_id = uuid.uuid4().hex[:6]
        sample_id = f"smp_{asset_id}_v{semver}_{profile.profile_id}_{ts_tag}_{short_id}"
        tar_path = deliveries_root / f"{sample_id}.tar.gz"
        tar_path, tar_sha256 = build_deterministic_tar_gz(slice_dir, tar_path)

        archive_uri = warehouse.store.put_artifact(f"samples/{tar_path.name}", tar_path)
        readme_uri = warehouse.store.put_artifact(f"readmes/{sample_id}_DELIVERY_README.md", readme_path)

    now = datetime.now(timezone.utc)
    delivery_model: DeliveryRecord | None = None

    with warehouse.session_factory() as session:
        with session.begin():
            ver_orm = session.execute(
                select(AssetVersionORM).where(
                    AssetVersionORM.asset_id == asset_id,
                    AssetVersionORM.semver == semver,
                )
            ).scalar_one()

            sample_orm = SampleCatalogORM(
                sample_id=sample_id,
                asset_version_id=ver_orm.id,
                sample_type=sample_type,
                client_profile=profile.profile_id,
                target_faces=profile.target_faces,
                archive_uri=archive_uri,
                archive_sha256=tar_sha256,
                delivery_readme_uri=readme_uri,
                created_at=now,
            )
            session.add(sample_orm)

            if client_name:
                delivery_id = f"dlv_{ts_tag}_{short_id}"
                delivery_orm = DeliveryRecordORM(
                    delivery_id=delivery_id,
                    sample_id=sample_id,
                    client_name=client_name,
                    purpose=purpose,
                    doc_gate_verified=True,
                    notes=notes,
                    delivered_at=now,
                )
                session.add(delivery_orm)
                delivery_model = DeliveryRecord(
                    delivery_id=delivery_id,
                    sample_id=sample_id,
                    client_name=client_name,
                    purpose=purpose,
                    doc_gate_verified=True,
                    notes=notes,
                    delivered_at=now,
                )

    sample_model = SampleCatalogEntry(
        sample_id=sample_id,
        asset_version_id=ver_row.id,
        sample_type=sample_type,
        client_profile=profile.profile_id,
        target_faces=profile.target_faces,
        archive_uri=archive_uri,
        archive_sha256=tar_sha256,
        delivery_readme_uri=readme_uri,
        created_at=now,
    )
    return SampleExportResult(
        sample=sample_model,
        delivery=delivery_model,
        archive_path=str(tar_path),
        doc_gate_passed=True,
        warnings=warnings,
    )


def _convert_slice_coordinate_system(slice_dir: Path, src_up: str, dst_up: str) -> None:
    """按客户 Profile 要求在切片副本上执行 Z-up ↔ Y-up 坐标转换（不修改仓内原始快照）。"""
    if src_up == dst_up:
        return
    import math
    import trimesh
    from pxr import Usd, UsdGeom

    angle = -math.pi / 2.0 if (src_up == "Z-up" and dst_up == "Y-up") else math.pi / 2.0
    rot = trimesh.transformations.rotation_matrix(angle, [1.0, 0.0, 0.0])

    for obj_path in sorted(slice_dir.rglob("*.obj")):
        mesh = trimesh.load(obj_path, process=False)
        mesh.apply_transform(rot)
        mesh.export(obj_path)

    for usd_path in sorted(slice_dir.rglob("*.usd*")):
        if usd_path.suffix.lower() not in {".usda", ".usdc", ".usd"}:
            continue
        stage = Usd.Stage.Open(str(usd_path))
        if stage is not None:
            UsdGeom.SetStageUpAxis(
                stage, UsdGeom.Tokens.y if dst_up == "Y-up" else UsdGeom.Tokens.z
            )
            stage.GetRootLayer().Save()
