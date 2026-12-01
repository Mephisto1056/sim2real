"""
模块名称：src/simdeliver/registry_app/ops_routes.py

功能概述：
    - 提供引擎一生产管线与全量 CLI 命令对等的 Web REST 路由（总览看板、工作区文件发现、流式上传、
      全链路异步生产 `run`、基线嗅探 `ingest`、跨平台修复 `doctor`、契约校验 `validate`、手动入库 `warehouse-ingest`、
      批量良率管线 `batch-run` 与多物体语义场景组装 `assemble-scene`）
    - 所有写操作与终端 CLI 共享同一 PostgreSQL/SQLite 数据库、CAS 对象池与 `deliveries/` 目录

对外接口清单 (Public Interfaces)：
    - Class `PipelineRunRequest`: 全链路后道生产任务提交请求体
    - Class `IngestSniffRequest`: Step 1 粗模嗅探请求体
    - Class `DoctorCheckRequest`: Step 4a 跨平台诊断修复请求体
    - Class `ValidatePackageRequest`: 交付包 JSON Schema 与 Gate C 校验请求体
    - Class `WarehouseIngestRequest`: 既有交付目录入库请求体
    - Class `BatchRunRequest`: 批量多进程良率管线请求体
    - Class `SceneAssembleRequest`: 多物体语义场景组装请求体
    - Func  `build_ops_router(warehouse: WarehouseService, job_manager: JobManager) -> APIRouter`: 构建全栈操作路由

独立运行方式 (Standalone Execution)：
    纯库模块，由 `simdeliver.registry_app.app:create_app` 挂载调用。
"""

from __future__ import annotations

import importlib.util
import json
import logging
import re
import shutil
import zipfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

import yaml
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import Field

from simdeliver import __version__
from simdeliver.batch import run_batch_pipeline
from simdeliver.config import get_settings
from simdeliver.doctor import diagnose_and_fix
from simdeliver.ingest import ingest_asset
from simdeliver.models.common import AssetCategory, SemVerStr, StrictModel
from simdeliver.models.scene_manifest import ScenePlacement, SceneSpec
from simdeliver.packager import list_client_profiles
from simdeliver.pipeline import run_production_pipeline
from simdeliver.qa_gate import verify_gate_c_doc_parity
from simdeliver.registry_app.jobs import JobManager
from simdeliver.scene import assemble_scene_from_yaml
from simdeliver.sim_export.physics import load_material_densities
from simdeliver.warehouse.service import WarehouseService, bump_semver

__all__ = [
    "BatchRunRequest",
    "DoctorCheckRequest",
    "IngestSniffRequest",
    "PipelineRunRequest",
    "SceneAssembleRequest",
    "ValidatePackageRequest",
    "WarehouseIngestRequest",
    "build_ops_router",
]

logger = logging.getLogger(__name__)

SUPPORTED_UPLOAD_EXTS = frozenset({".glb", ".gltf", ".obj", ".ply", ".fbx", ".yaml", ".yml", ".zip"})
MAX_UPLOAD_BYTES = 512 * 1024 * 1024  # 512 MB 单次上传上限


class PipelineRunRequest(StrictModel):
    """Web 触发引擎一全链路生产（等价 `simdeliver run`）的请求体。"""

    input_path: str = Field(min_length=1)
    output_dir: str | None = None
    asset_id: str | None = None
    version: SemVerStr = "1.0.0"
    auto_bump: bool = True
    bump: Literal["patch", "minor", "major"] = "minor"
    category: AssetCategory = "tabletop"
    material: str = "default"
    target_faces: int = Field(default=5000, ge=200, le=200000)
    skip_render: bool = False
    crop_ground: bool = False
    ingest: bool = True
    auto_publish: bool = True
    notes: str = ""


class IngestSniffRequest(StrictModel):
    """Step 1 粗模接入嗅探请求体（等价 `simdeliver ingest`）。"""

    input_path: str = Field(min_length=1)
    asset_id: str | None = None
    category: AssetCategory = "tabletop"


class DoctorCheckRequest(StrictModel):
    """跨平台路径与物理诊断请求体（等价 `simdeliver doctor`）。"""

    package_dir: str = Field(min_length=1)
    auto_fix: bool = True


class ValidatePackageRequest(StrictModel):
    """交付包 Schema 与 Gate C 反查请求体（等价 `simdeliver validate`）。"""

    package_dir: str = Field(min_length=1)


class WarehouseIngestRequest(StrictModel):
    """将磁盘既有交付包注册入库请求体（等价 `simdeliver warehouse-ingest`）。"""

    package_dir: str = Field(min_length=1)
    semver: SemVerStr | None = None
    bump: Literal["patch", "minor", "major"] = "minor"
    auto_publish: bool = False
    notes: str = ""


class BatchRunRequest(StrictModel):
    """批量生产良率管线请求体（等价 `simdeliver batch-run`）。"""

    input_dir: str = Field(min_length=1)
    output_dir: str | None = None
    workers: int = Field(default=2, ge=1, le=16)
    resume: bool = True
    category: AssetCategory = "tabletop"
    material: str = "default"
    target_faces: int = Field(default=5000, ge=200, le=200000)
    skip_render: bool = False
    crop_ground: bool = False
    auto_ingest_passed: bool = False


class SceneAssembleRequest(StrictModel):
    """多物体语义场景组装请求体（等价 `simdeliver assemble-scene`）。"""

    scene_id: str = Field(min_length=1)
    description: str = ""
    objects: list[ScenePlacement] = Field(default_factory=list)
    scene_yaml_text: str | None = None
    allow_verified: bool = True


def build_ops_router(warehouse: WarehouseService, job_manager: JobManager) -> APIRouter:
    """构建覆盖全局看板、工作区上传与全量 CLI 对等操作的 `APIRouter`。"""
    router = APIRouter()

    @router.get("/api/overview")
    def get_overview() -> dict[str, Any]:
        return _collect_overview_payload(warehouse, job_manager)

    @router.get("/api/workspace/inputs")
    def list_workspace_inputs() -> dict[str, Any]:
        return _discover_workspace_resources()

    @router.post("/api/workspace/upload")
    async def upload_workspace_model(
        request: Request,
        filename: str = Query(..., min_length=1, description="原始文件名，如 my_scan.glb 或 bundle.zip"),
    ) -> dict[str, Any]:
        return await _handle_streaming_upload(request, filename)

    @router.get("/api/jobs")
    def list_jobs(limit: int = Query(default=30, ge=1, le=100)) -> list[dict[str, Any]]:
        return [j.model_dump(mode="json") for j in job_manager.list_jobs(limit=limit)]

    @router.get("/api/jobs/{job_id}")
    def get_job_detail(job_id: str) -> dict[str, Any]:
        rec = job_manager.get_job(job_id)
        if rec is None:
            raise HTTPException(status_code=404, detail=f"Job not found: {job_id}")
        return rec.model_dump(mode="json")

    @router.post("/api/ops/run")
    def trigger_pipeline_run(body: PipelineRunRequest) -> dict[str, Any]:
        in_path = _resolve_user_path(body.input_path)
        if not in_path.exists():
            raise HTTPException(status_code=404, detail=f"输入路径不存在: {in_path}")
        job = _submit_pipeline_job(warehouse, job_manager, body, in_path)
        return job.model_dump(mode="json")

    @router.post("/api/ops/ingest-sniff")
    def run_ingest_sniff(body: IngestSniffRequest) -> dict[str, Any]:
        in_path = _resolve_user_path(body.input_path)
        if not in_path.exists():
            raise HTTPException(status_code=404, detail=f"输入路径不存在: {in_path}")
        try:
            report = ingest_asset(in_path, asset_id=body.asset_id or None, category=body.category)
            return report.model_dump(mode="json")
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/ops/doctor")
    def run_doctor_check(body: DoctorCheckRequest) -> dict[str, Any]:
        pkg_dir = _resolve_user_path(body.package_dir)
        if not pkg_dir.is_dir():
            raise HTTPException(status_code=404, detail=f"目录不存在: {pkg_dir}")
        try:
            res = diagnose_and_fix(pkg_dir, auto_fix=body.auto_fix)
            return res.model_dump(mode="json")
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/ops/validate")
    def run_package_validate(body: ValidatePackageRequest) -> dict[str, Any]:
        pkg_dir = _resolve_user_path(body.package_dir)
        if not pkg_dir.is_dir():
            raise HTTPException(status_code=404, detail=f"目录不存在: {pkg_dir}")
        return _validate_package_dir(pkg_dir)

    @router.post("/api/ops/warehouse-ingest")
    def run_manual_warehouse_ingest(body: WarehouseIngestRequest) -> dict[str, Any]:
        pkg_dir = _resolve_user_path(body.package_dir)
        if not pkg_dir.is_dir():
            raise HTTPException(status_code=404, detail=f"目录不存在: {pkg_dir}")
        try:
            ver = warehouse.ingest_package(
                pkg_dir,
                semver=body.semver,
                bump=body.bump,
                auto_publish=body.auto_publish,
                notes=body.notes,
            )
            return ver.model_dump(mode="json")
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/ops/batch-run")
    def trigger_batch_run(body: BatchRunRequest) -> dict[str, Any]:
        in_dir = _resolve_user_path(body.input_dir)
        if not in_dir.is_dir():
            raise HTTPException(status_code=404, detail=f"批量输入目录不存在: {in_dir}")
        job = _submit_batch_job(warehouse, job_manager, body, in_dir)
        return job.model_dump(mode="json")

    @router.post("/api/ops/assemble-scene")
    def trigger_scene_assemble(body: SceneAssembleRequest) -> dict[str, Any]:
        try:
            return _execute_scene_assembly(warehouse, body)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/api/scenes")
    def list_assembled_scenes() -> list[dict[str, Any]]:
        return _scan_assembled_scenes()

    @router.get("/api/scenes/{scene_id}/file/{rel_path:path}")
    def download_scene_file(scene_id: str, rel_path: str) -> FileResponse:
        scenes_root = (get_settings().deliveries_dir / "scenes").resolve()
        scene_dir = (scenes_root / _sanitize_slug(scene_id)).resolve()
        target = (scene_dir / rel_path).resolve()
        if not target.is_relative_to(scene_dir) or not target.is_file():
            raise HTTPException(status_code=404, detail=f"场景文件不存在: {rel_path}")
        return FileResponse(path=target, filename=target.name)

    return router


def _collect_overview_payload(warehouse: WarehouseService, job_manager: JobManager) -> dict[str, Any]:
    """汇总全局资产指标、质量等级分布、工具链就绪状态与最近作业。"""
    settings = get_settings()
    assets = warehouse.query_assets()
    samples = warehouse.list_samples()
    deliveries = warehouse.list_deliveries()
    jobs = job_manager.list_jobs(limit=12)

    total_versions = sum(int(r.get("version_count", 0)) for r in assets)
    published_assets = sum(
        1 for r in assets if r["asset"].get("latest_published_version") is not None
    )
    articulated_assets = sum(1 for r in assets if r["asset"].get("is_articulated"))
    scores = [float(r["latest_version"]["qa_score"]) for r in assets]
    avg_score = round(sum(scores) / len(scores), 2) if scores else 0.0

    grade_counts = Counter(str(r["latest_version"]["qa_grade"]) for r in assets)
    cat_counts = Counter(str(r["asset"]["category"]) for r in assets)
    blender_path = Path(settings.blender_bin)
    blender_ok = blender_path.is_file() or shutil.which(settings.blender_bin) is not None

    cas_blobs = 0
    store_root = Path(settings.storage_uri)
    if store_root.is_dir() and (store_root / "blobs").is_dir():
        cas_blobs = sum(1 for p in (store_root / "blobs").rglob("*") if p.is_file())

    return {
        "version": __version__,
        "database_dialect": warehouse.engine.dialect.name,
        "storage_uri": settings.storage_uri,
        "cas_blob_count": cas_blobs,
        "kpis": {
            "total_assets": len(assets),
            "total_versions": total_versions,
            "published_assets": published_assets,
            "articulated_assets": articulated_assets,
            "avg_qa_score": avg_score,
            "total_samples": len(samples),
            "total_deliveries": len(deliveries),
            "running_jobs": sum(1 for j in jobs if j.status in {"QUEUED", "RUNNING"}),
        },
        "grade_distribution": {
            "S": grade_counts.get("S", 0),
            "A": grade_counts.get("A", 0),
            "B": grade_counts.get("B", 0),
            "REJECT": grade_counts.get("REJECT", 0),
        },
        "category_distribution": dict(cat_counts),
        "toolchain": {
            "blender": {"ready": blender_ok, "detail": settings.blender_bin},
            "mujoco": {"ready": importlib.util.find_spec("mujoco") is not None, "detail": "MuJoCo >= 3.1"},
            "openusd": {"ready": importlib.util.find_spec("pxr") is not None, "detail": "Pixar OpenUSD"},
            "coacd": {"ready": importlib.util.find_spec("coacd") is not None, "detail": "CoACD Convex Hull"},
            "trimesh": {"ready": importlib.util.find_spec("trimesh") is not None, "detail": "Trimesh Geometry"},
            "database": {
                "ready": True,
                "detail": f"{warehouse.engine.dialect.name.upper()} Connected",
            },
        },
        "materials": load_material_densities(),
        "profiles_count": len(list_client_profiles()),
        "recent_assets": assets[:6],
        "recent_jobs": [j.model_dump(mode="json") for j in jobs[:8]],
    }


def _discover_workspace_resources() -> dict[str, Any]:
    """扫描工作区内的示例上游粗模、用户上传文件、可诊断交付包与批量输入目录。"""
    settings = get_settings()
    root = settings.project_root.resolve()
    upstream_files: list[dict[str, str]] = []

    for base_label, scan_dir in (
        ("示例数据", root / "sample_data"),
        ("Web 上传", settings.runtime_dir.parent / "uploads"),
    ):
        if not scan_dir.is_dir():
            continue
        asm_parents: set[Path] = set()
        for asm in sorted(scan_dir.rglob("assembly.yaml")):
            asm_parents.add(asm.parent.resolve())
            rel = _rel_or_abs(asm, root)
            upstream_files.append(
                {"label": f"[{base_label}·可动装配] {asm.parent.name}/assembly.yaml", "path": rel, "category": "articulated_furniture"}
            )
        for p in sorted(scan_dir.rglob("*")):
            if not p.is_file() or p.suffix.lower() not in {".glb", ".gltf", ".obj", ".ply", ".fbx"}:
                continue
            if any(parent in p.resolve().parents or p.parent.resolve() == parent for parent in asm_parents):
                continue
            rel = _rel_or_abs(p, root)
            upstream_files.append({"label": f"[{base_label}] {p.name} ({rel})", "path": rel, "category": "tabletop"})

    package_dirs: list[str] = []
    if settings.deliveries_dir.is_dir():
        for child in sorted(settings.deliveries_dir.iterdir()):
            if child.is_dir() and (child / "manifest.json").is_file():
                package_dirs.append(_rel_or_abs(child, root))

    batch_dirs: list[str] = []
    for candidate in (
        root / "sample_data" / "synthetic_upstream",
        root / "sample_data" / "iphone_scans",
        settings.runtime_dir.parent / "uploads",
    ):
        if candidate.is_dir():
            batch_dirs.append(_rel_or_abs(candidate, root))

    return {
        "upstream_inputs": upstream_files,
        "package_dirs": package_dirs,
        "batch_dirs": batch_dirs,
    }


async def _handle_streaming_upload(request: Request, filename: str) -> dict[str, Any]:
    """流式接收浏览器上传的 3D 网格或 `.zip` 资产包，零第三方表单解析依赖。"""
    clean_name = Path(filename).name
    ext = Path(clean_name).suffix.lower()
    if ext not in SUPPORTED_UPLOAD_EXTS:
        raise HTTPException(status_code=400, detail=f"不支持的上传文件后缀: {ext}")

    settings = get_settings()
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    stem = _sanitize_slug(Path(clean_name).stem) or "uploaded_asset"
    upload_dir = (settings.runtime_dir.parent / "uploads" / f"{ts}_{stem}").resolve()
    upload_dir.mkdir(parents=True, exist_ok=True)
    saved_file = upload_dir / clean_name

    total_bytes = 0
    with saved_file.open("wb") as fh:
        async for chunk in request.stream():
            total_bytes += len(chunk)
            if total_bytes > MAX_UPLOAD_BYTES:
                saved_file.unlink(missing_ok=True)
                raise HTTPException(status_code=413, detail="上传文件超过 512MB 限制")
            fh.write(chunk)

    entry_target = saved_file
    if ext == ".zip":
        entry_target = _safe_extract_bundle(saved_file, upload_dir / "extracted")

    rel = _rel_or_abs(entry_target, settings.project_root.resolve())
    return {
        "filename": clean_name,
        "size_bytes": total_bytes,
        "input_path": rel,
        "suggested_asset_id": stem,
    }


def _safe_extract_bundle(zip_path: Path, extract_dir: Path) -> Path:
    """安全解压多文件 3D 资源包（防御 Zip-Slip 路径穿越）并自动定位主入口模型或 `assembly.yaml`。"""
    extract_dir.mkdir(parents=True, exist_ok=True)
    resolved_root = extract_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            dest = (resolved_root / member.filename).resolve()
            if not dest.is_relative_to(resolved_root):
                raise HTTPException(status_code=400, detail=f"压缩包包含非法越界路径: {member.filename}")
        zf.extractall(resolved_root)

    assemblies = sorted(resolved_root.rglob("assembly.yaml"))
    if assemblies:
        return assemblies[0]
    for ext in (".glb", ".gltf", ".obj", ".ply", ".fbx"):
        found = sorted(
            p for p in resolved_root.rglob(f"*{ext}") if not p.name.startswith("._")
        )
        if found:
            return found[0]
    raise HTTPException(status_code=400, detail="ZIP 包内未找到可识别的 3D 模型或 assembly.yaml")


def _submit_pipeline_job(
    warehouse: WarehouseService,
    job_manager: JobManager,
    body: PipelineRunRequest,
    in_path: Path,
) -> Any:
    """构造等价 CLI 命令并将全链路引擎一生产 + 可选引擎二入库提交至后台线程池。"""
    settings = get_settings()
    inferred_id = body.asset_id.strip() if body.asset_id else (
        in_path.parent.name if in_path.name == "assembly.yaml" else in_path.stem
    )
    safe_id = _sanitize_slug(inferred_id) or "asset"
    existing_vers = warehouse.list_versions(safe_id)
    target_ver = body.version
    parent_ver: str | None = None
    if existing_vers:
        parent_ver = existing_vers[0].semver
        if body.auto_bump and any(v.semver == target_ver for v in existing_vers):
            target_ver = bump_semver(existing_vers[0].semver, body.bump)

    out_dir = (
        _resolve_user_path(body.output_dir)
        if body.output_dir
        else (settings.deliveries_dir / f"{safe_id}_v{target_ver}").resolve()
    )
    rel_in = _rel_or_abs(in_path, settings.project_root.resolve())
    rel_out = _rel_or_abs(out_dir, settings.project_root.resolve())
    cli_cmd = _build_run_cli_string(body, rel_in, rel_out, safe_id, target_ver)

    def _runner(on_progress: Any, _on_log: Any) -> dict[str, Any]:
        run_res = run_production_pipeline(
            input_path=in_path,
            output_dir=out_dir,
            asset_id=safe_id,
            version=target_ver,
            category=body.category,
            material=body.material,
            target_faces=body.target_faces,
            skip_render=body.skip_render,
            crop_ground=body.crop_ground,
            parent_semver=parent_ver,
            progress_callback=on_progress,
        )
        ingested_ver: dict[str, Any] | None = None
        if body.ingest and run_res.overall_status == "PASS":
            on_progress("Step 5/5: 正在将通过门禁的资产事务性写入版本仓与 CAS", 96)
            ver = warehouse.ingest_package(
                out_dir,
                semver=target_ver,
                parent_semver=parent_ver,
                auto_publish=body.auto_publish,
                notes=body.notes,
            )
            ingested_ver = ver.model_dump(mode="json")
        return {
            "asset_id": run_res.asset_id,
            "version": run_res.version,
            "output_dir": rel_out,
            "overall_status": run_res.overall_status,
            "quality_grade": run_res.quality_grade,
            "quality_score": run_res.quality_score,
            "ingested_version": ingested_ver,
            "blocking_issues": [i.model_dump(mode="json") for i in run_res.quality_report.blocking_issues],
            "warnings": [w.model_dump(mode="json") for w in run_res.quality_report.warnings],
        }

    return job_manager.submit(
        job_type="pipeline_run",
        title=f"全链路标准化生产: {safe_id} v{target_ver}",
        cli_equiv=cli_cmd,
        runner=_runner,
    )


def _submit_batch_job(
    warehouse: WarehouseService,
    job_manager: JobManager,
    body: BatchRunRequest,
    in_dir: Path,
) -> Any:
    """将批量多进程生产任务提交至后台线程池执行。"""
    settings = get_settings()
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    out_dir = (
        _resolve_user_path(body.output_dir)
        if body.output_dir
        else (settings.deliveries_dir / f"batch_{ts}").resolve()
    )
    rel_in = _rel_or_abs(in_dir, settings.project_root.resolve())
    rel_out = _rel_or_abs(out_dir, settings.project_root.resolve())
    cli_parts = [
        f"simdeliver batch-run -i {rel_in} -o {rel_out} -w {body.workers}",
        f"--category {body.category} --material {body.material} --target-faces {body.target_faces}",
    ]
    if body.resume:
        cli_parts.append("--resume")
    if body.skip_render:
        cli_parts.append("--skip-render")
    if body.crop_ground:
        cli_parts.append("--crop-ground")
    cli_cmd = " ".join(cli_parts)

    def _runner(on_progress: Any, _on_log: Any) -> dict[str, Any]:
        on_progress(f"正在并发执行批量标准化产线 (workers={body.workers})", 25)
        report = run_batch_pipeline(
            input_dir=in_dir,
            output_dir=out_dir,
            workers=body.workers,
            resume=body.resume,
            category=body.category,
            material=body.material,
            target_faces=body.target_faces,
            skip_render=body.skip_render,
            crop_ground=body.crop_ground,
        )
        ingested_ids: list[str] = []
        if body.auto_ingest_passed:
            on_progress("正在将批次内 PASS 资产自动注册入库", 88)
            for item in report.results:
                if item.status in {"PASS", "SKIPPED"}:
                    try:
                        ver = warehouse.ingest_package(Path(item.output_dir), bump="minor", auto_publish=True)
                        ingested_ids.append(f"{ver.asset_id}@{ver.semver}")
                    except Exception as exc:
                        logger.warning("批量自动入库跳过 %s: %s", item.asset_id, exc)
        payload = report.model_dump(mode="json")
        payload["ingested_refs"] = ingested_ids
        return payload

    return job_manager.submit(
        job_type="batch_run",
        title=f"批量产线任务: {in_dir.name} ({body.workers} workers)",
        cli_equiv=cli_cmd,
        runner=_runner,
    )


def _validate_package_dir(pkg_dir: Path) -> dict[str, Any]:
    """执行 JSON Schema 合规校验与 Gate C 全文件 SHA-256 一致性核查。"""
    import jsonschema

    schemas_dir = pkg_dir / "schemas"
    if not schemas_dir.is_dir():
        schemas_dir = get_settings().schemas_dir

    schema_checks: list[dict[str, Any]] = []
    all_ok = True
    for data_name, schema_name in (
        ("manifest.json", "manifest.schema.json"),
        ("quality_report.json", "quality_report.schema.json"),
    ):
        data_path = pkg_dir / data_name
        schema_path = schemas_dir / schema_name
        if not data_path.is_file():
            all_ok = False
            schema_checks.append({"file": data_name, "valid": False, "error": "文件缺失"})
            continue
        try:
            jsonschema.validate(
                instance=json.loads(data_path.read_text(encoding="utf-8")),
                schema=json.loads(schema_path.read_text(encoding="utf-8")),
            )
            schema_checks.append({"file": data_name, "valid": True, "error": None})
        except Exception as exc:
            all_ok = False
            schema_checks.append({"file": data_name, "valid": False, "error": str(exc)})

    doc_dim, issues = verify_gate_c_doc_parity(pkg_dir, pkg_dir / "DELIVERY_README.md")
    if doc_dim.status != "PASS":
        all_ok = False
    return {
        "valid": all_ok,
        "package_dir": str(pkg_dir),
        "schema_checks": schema_checks,
        "gate_c": doc_dim.model_dump(mode="json"),
        "issues": [i.model_dump(mode="json") for i in issues],
    }


def _execute_scene_assembly(warehouse: WarehouseService, body: SceneAssembleRequest) -> dict[str, Any]:
    """根据可视化表单或 YAML 文本落盘 `scene.yaml` 并组装 OpenUSD + MuJoCo 多物体语义场景。"""
    settings = get_settings()
    safe_scene = _sanitize_slug(body.scene_id) or "demo_scene"
    scene_dir = (settings.deliveries_dir / "scenes" / safe_scene).resolve()
    scene_dir.mkdir(parents=True, exist_ok=True)
    yaml_path = scene_dir / "scene.yaml"

    if body.scene_yaml_text and body.scene_yaml_text.strip():
        parsed = yaml.safe_load(body.scene_yaml_text) or {}
        parsed["scene_id"] = safe_scene
        spec = SceneSpec.model_validate(parsed)
    else:
        spec = SceneSpec(
            scene_id=safe_scene,
            description=body.description,
            objects=body.objects,
        )

    yaml_text = yaml.safe_dump(spec.model_dump(mode="json"), sort_keys=False, allow_unicode=True)
    yaml_path.write_text(yaml_text, encoding="utf-8")
    manifest = assemble_scene_from_yaml(
        yaml_path,
        scene_dir,
        warehouse=warehouse,
        allow_verified=body.allow_verified,
    )
    rel_dir = _rel_or_abs(scene_dir, settings.project_root.resolve())
    return {
        "scene_manifest": manifest.model_dump(mode="json"),
        "output_dir": rel_dir,
        "scene_yaml": yaml_text,
        "cli_equiv": f"simdeliver assemble-scene --scene {rel_dir}/scene.yaml --output-dir {rel_dir}",
    }


def _scan_assembled_scenes() -> list[dict[str, Any]]:
    """列出 `deliveries/scenes/` 下已组装完成的多物体语义场景包。"""
    scenes_root = get_settings().deliveries_dir / "scenes"
    if not scenes_root.is_dir():
        return []
    items: list[dict[str, Any]] = []
    for sub in sorted(scenes_root.iterdir(), reverse=True):
        manifest_file = sub / "scene_manifest.json"
        if sub.is_dir() and manifest_file.is_file():
            try:
                items.append(json.loads(manifest_file.read_text(encoding="utf-8")))
            except Exception:
                continue
    return items


def _build_run_cli_string(
    body: PipelineRunRequest,
    rel_in: str,
    rel_out: str,
    asset_id: str,
    version: str,
) -> str:
    parts = [
        "simdeliver run",
        f"--input {rel_in}",
        f"--output-dir {rel_out}",
        f"--asset-id {asset_id}",
        f"--version {version}",
        f"--category {body.category}",
        f"--material {body.material}",
        f"--target-faces {body.target_faces}",
    ]
    if body.crop_ground:
        parts.append("--crop-ground")
    if body.skip_render:
        parts.append("--skip-render")
    if body.ingest:
        parts.append("--ingest")
    if body.ingest and body.auto_publish:
        parts.append("--auto-publish")
    return " ".join(parts)


def _resolve_user_path(raw_path: str) -> Path:
    p = Path(raw_path.strip()).expanduser()
    if p.is_absolute():
        return p.resolve()
    return (get_settings().project_root / p).resolve()


def _rel_or_abs(target: Path, root: Path) -> str:
    resolved = target.resolve()
    if resolved.is_relative_to(root):
        return resolved.relative_to(root).as_posix()
    return str(resolved)


def _sanitize_slug(raw: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_.-]+", "_", raw.strip()).strip("_.-")
