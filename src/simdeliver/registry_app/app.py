"""
模块名称：src/simdeliver/registry_app/app.py

功能概述：
    - 提供 SimDeliver 全栈 Web 管理工作台与 REST API 总入口，整合引擎一（在线标准化生产、诊断、批量与场景组装）
      与引擎二（资产入库总仓、版本演进与 Diff、五维质量报告与三维检视、客户定制 Sample 切片与交付台账）
    - 支持静态前端资源服务、PostgreSQL `JSONB` 多维检索、CAS 预览图与单文件直读，并与终端 CLI 共享同一仓库状态

对外接口清单 (Public Interfaces)：
    - Func `create_app(warehouse: WarehouseService | None = None, job_manager: JobManager | None = None) -> FastAPI`: 构建 FastAPI 应用

独立运行方式 (Standalone Execution)：
    uvicorn simdeliver.registry_app.app:create_app --factory --host 127.0.0.1 --port 8000
"""

from __future__ import annotations

import json
import logging
import tempfile
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import Field

from simdeliver import __version__
from simdeliver.config import get_settings
from simdeliver.harbor import (
    DifficultyTier,
    ExclusivityConflictError,
    ExclusivityScope,
    RewardMode,
    RolloutPurpose,
    TaskArchetype,
    export_harbor_repair_task,
    export_harbor_scene_task,
    ingest_harbor_rollout_runs,
    list_harbor_profiles,
    list_harbor_tasks,
)
from simdeliver.models.common import LifecycleStatus, StrictModel
from simdeliver.models.manifest import Manifest
from simdeliver.models.quality_report import QualityReport
from simdeliver.models.scene_manifest import ScenePlacement
from simdeliver.models.schema_export import export_all_schemas
from simdeliver.packager import export_custom_sample, list_client_profiles
from simdeliver.registry_app.jobs import JobManager
from simdeliver.registry_app.ops_routes import build_ops_router
from simdeliver.reporting import render_delivery_readme
from simdeliver.reporting.engine import render_quality_report_docs
from simdeliver.warehouse.db import init_db
from simdeliver.warehouse.service import WarehouseService

__all__ = ["create_app"]

logger = logging.getLogger(__name__)

_APP_DIR = Path(__file__).resolve().parent
_UI_TEMPLATE_PATH = _APP_DIR / "templates" / "index.html"
_STATIC_DIR = _APP_DIR / "static"


class StatusTransitionRequest(StrictModel):
    """版本生命周期状态流转请求体。"""

    target_status: LifecycleStatus


class SampleExportRequest(StrictModel):
    """客户定制 Sample 一键切片请求体。"""

    asset_id: str = Field(min_length=1)
    semver: str = Field(min_length=1)
    profile_id: str = Field(min_length=1)
    sample_type: Literal["GOLDEN_STANDARD", "CLIENT_CUSTOM"] = "CLIENT_CUSTOM"
    client_name: str | None = None
    purpose: str = "POC售前测试"
    notes: str = ""


class HarborRepairExportRequest(StrictModel):
    """面向模型厂商导出单品/铰链 Harbor 大题包请求体。"""

    asset_id: str = Field(min_length=1)
    semver: str = Field(default="1.0.0", min_length=1)
    archetype: TaskArchetype = "ASSET_REPAIR"
    difficulty: DifficultyTier = "MEDIUM"
    reward_mode: RewardMode = "dense"
    seed: int = 42
    client_name: str | None = None
    purpose: str = "模型厂商 Harbor 沙箱打样"
    exclusivity_scope: ExclusivityScope = "PUBLIC_POC"
    include_trajectories: bool = False
    run_preflight: bool = True
    notes: str = ""


class HarborSceneExportRequest(StrictModel):
    """面向世界模型/空间智能团队导出多资产场景 Harbor 大题包请求体。"""

    scene_id: str = Field(min_length=1)
    required_placements: list[ScenePlacement] = Field(min_length=1)
    distractor_refs: list[str] = Field(default_factory=list)
    difficulty: DifficultyTier = "HARD"
    reward_mode: RewardMode = "dense"
    client_name: str | None = None
    purpose: str = "空间智能场景合成大题打样"
    exclusivity_scope: ExclusivityScope = "PUBLIC_POC"
    include_trajectories: bool = False
    run_preflight: bool = True
    notes: str = ""


class HarborIngestRunsRequest(StrictModel):
    """Harbor 沙箱结果与轨迹回流请求体。"""

    jobs_dir: str = Field(min_length=1)
    run_purpose: RolloutPurpose = "MODEL_PROFILING"
    agent_id: str = "harbor_cli_agent"
    model_name: str = "unknown_model"
    reingest_repaired_assets: bool = True


def create_app(
    warehouse: WarehouseService | None = None,
    job_manager: JobManager | None = None,
) -> FastAPI:
    """构建 SimDeliver 全栈 FastAPI 应用并挂载双引擎 API、静态资源与单页工作台。"""
    svc = warehouse or WarehouseService()
    init_db(svc.engine)
    jobs = job_manager or JobManager()

    app = FastAPI(
        title="SimDeliver Studio — Embodied 3D Pipeline & Warehouse Workbench",
        version=__version__,
        description="Unified Web & CLI Platform for 3D Standardization, QA Gates, Versioned Warehouse & Sample Slicing",
    )
    app.state.warehouse = svc
    app.state.job_manager = jobs

    if _STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")

    app.include_router(build_ops_router(svc, jobs))
    _register_warehouse_routes(app, svc)
    return app


def _register_warehouse_routes(app: FastAPI, svc: WarehouseService) -> None:
    """注册引擎二核心仓库、预览图、辅助文档渲染与 Sample 交付台账路由。"""

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        if not _UI_TEMPLATE_PATH.is_file():
            return HTMLResponse("<h1>SimDeliver Registry UI template missing</h1>", status_code=500)
        return HTMLResponse(_UI_TEMPLATE_PATH.read_text(encoding="utf-8"))

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "version": __version__, "dialect": svc.engine.dialect.name}

    @app.get("/api/assets")
    def list_assets(
        category: str | None = None,
        qa_grade: str | None = None,
        is_articulated: bool | None = None,
        max_convex_hulls: int | None = Query(default=None, ge=1),
        max_faces: int | None = Query(default=None, ge=1),
        min_score: float | None = Query(default=None, ge=0.0, le=100.0),
        tag: str | None = None,
        search: str | None = None,
    ) -> list[dict[str, Any]]:
        return svc.query_assets(
            category=category or None,
            qa_grade=qa_grade or None,
            is_articulated=is_articulated,
            max_convex_hulls=max_convex_hulls,
            max_faces=max_faces,
            min_score=min_score,
            tag=tag or None,
            search=search or None,
        )

    @app.get("/api/assets/{asset_id}/versions")
    def list_asset_versions(asset_id: str) -> list[dict[str, Any]]:
        versions = svc.list_versions(asset_id)
        if not versions:
            raise HTTPException(status_code=404, detail=f"Asset not found: {asset_id}")
        return [v.model_dump(mode="json") for v in versions]

    @app.get("/api/assets/{asset_id}/versions/{semver}")
    def get_asset_version_detail(asset_id: str, semver: str) -> dict[str, Any]:
        try:
            return svc.get_version_detail(asset_id, semver)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/assets/{asset_id}/versions/{semver}/status")
    def update_version_status(
        asset_id: str,
        semver: str,
        body: StatusTransitionRequest,
    ) -> dict[str, Any]:
        try:
            updated = svc.transition_status(asset_id, semver, body.target_status)
            return updated.model_dump(mode="json")
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/assets/{asset_id}/diff")
    def diff_asset_versions(
        asset_id: str,
        from_ver: str = Query(..., alias="from_ver"),
        to_ver: str = Query(..., alias="to_ver"),
    ) -> dict[str, Any]:
        try:
            diff, changelog = svc.diff_versions(asset_id, from_ver, to_ver)
            return {"diff": diff.model_dump(mode="json"), "changelog_md": changelog}
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/assets/{asset_id}/versions/{semver}/previews/{view}.png")
    def get_preview_image(asset_id: str, semver: str, view: str) -> Response:
        return _serve_version_preview(svc, asset_id, semver, view)

    @app.get("/api/assets/{asset_id}/versions/{semver}/file/{rel_path:path}")
    def get_version_file(asset_id: str, semver: str, rel_path: str) -> Response:
        return _serve_version_blob(svc, asset_id, semver, rel_path)

    @app.get("/api/assets/{asset_id}/versions/{semver}/aux/{doc_name}")
    def get_version_aux_doc(asset_id: str, semver: str, doc_name: str) -> Response:
        return _serve_version_aux_doc(svc, asset_id, semver, doc_name)

    @app.get("/api/schemas/{schema_name}")
    def download_schema(schema_name: str) -> JSONResponse:
        return _serve_json_schema(schema_name)

    @app.get("/api/profiles")
    def get_profiles() -> list[dict[str, Any]]:
        return [p.model_dump(mode="json") for p in list_client_profiles()]

    @app.get("/api/samples")
    def get_samples(asset_id: str | None = None) -> list[dict[str, Any]]:
        return svc.list_samples(asset_id=asset_id or None)

    @app.post("/api/samples/export")
    def create_sample_export(body: SampleExportRequest) -> dict[str, Any]:
        try:
            result = export_custom_sample(
                warehouse=svc,
                asset_id=body.asset_id,
                semver=body.semver,
                profile_id=body.profile_id,
                sample_type=body.sample_type,
                client_name=body.client_name or None,
                purpose=body.purpose,
                notes=body.notes,
            )
            return result.model_dump(mode="json")
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/samples/{sample_id}/download")
    def download_sample_archive(sample_id: str) -> FileResponse:
        samples = svc.list_samples()
        match = next((s for s in samples if s["sample_id"] == sample_id), None)
        if match is None:
            raise HTTPException(status_code=404, detail=f"Sample not found: {sample_id}")
        try:
            archive_path = svc.store.get_artifact_path(match["archive_uri"])
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return FileResponse(
            path=archive_path,
            filename=f"{sample_id}.tar.gz",
            media_type="application/gzip",
        )

    @app.get("/api/deliveries")
    def get_deliveries(
        client_name: str | None = None,
        delivery_id: str | None = None,
    ) -> list[dict[str, Any]]:
        return svc.list_deliveries(client_name=client_name or None, delivery_id=delivery_id or None)

    @app.get("/api/harbor/profiles")
    def get_harbor_profiles() -> list[dict[str, Any]]:
        return list_harbor_profiles()

    @app.get("/api/harbor/tasks")
    def get_harbor_tasks_api(
        archetype: str | None = None,
        frontier_only: bool = False,
    ) -> list[dict[str, Any]]:
        return list_harbor_tasks(svc, archetype=archetype or None, frontier_only=frontier_only)

    @app.post("/api/harbor/export-repair")
    def create_harbor_repair_export(body: HarborRepairExportRequest) -> dict[str, Any]:
        try:
            res = export_harbor_repair_task(
                warehouse=svc,
                asset_id=body.asset_id,
                semver=body.semver,
                difficulty=body.difficulty,
                reward_mode=body.reward_mode,
                archetype=body.archetype,
                seed=body.seed,
                client_name=body.client_name or None,
                purpose=body.purpose,
                exclusivity_scope=body.exclusivity_scope,
                include_trajectories=body.include_trajectories,
                run_preflight=body.run_preflight,
                notes=body.notes,
            )
            return res.model_dump(mode="json")
        except ExclusivityConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/harbor/export-scene")
    def create_harbor_scene_export(body: HarborSceneExportRequest) -> dict[str, Any]:
        try:
            res = export_harbor_scene_task(
                warehouse=svc,
                scene_id=body.scene_id,
                required_placements=body.required_placements,
                distractor_refs=body.distractor_refs,
                difficulty=body.difficulty,
                reward_mode=body.reward_mode,
                client_name=body.client_name or None,
                purpose=body.purpose,
                exclusivity_scope=body.exclusivity_scope,
                include_trajectories=body.include_trajectories,
                run_preflight=body.run_preflight,
                notes=body.notes,
            )
            return res.model_dump(mode="json")
        except ExclusivityConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/harbor/ingest-runs")
    def trigger_harbor_runs_ingest(body: HarborIngestRunsRequest) -> dict[str, Any]:
        try:
            summary = ingest_harbor_rollout_runs(
                warehouse=svc,
                jobs_dir=Path(body.jobs_dir),
                run_purpose=body.run_purpose,
                default_agent_id=body.agent_id,
                default_model_name=body.model_name,
                reingest_repaired_assets=body.reingest_repaired_assets,
            )
            return summary.model_dump(mode="json")
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


def _serve_version_preview(svc: WarehouseService, asset_id: str, semver: str, view: str) -> Response:
    try:
        detail = svc.get_version_detail(asset_id, semver)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    manifest = Manifest.model_validate(detail["manifest"])
    rel_path = manifest.exports.previews.get(view)
    if not rel_path:
        raise HTTPException(status_code=404, detail=f"Preview view not found: {view}")
    entry = next((f for f in manifest.files if f.path == rel_path), None)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"Preview file entry missing: {rel_path}")
    try:
        img_bytes = svc.store.get_blob(entry.sha256)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return Response(content=img_bytes, media_type="image/png")


def _serve_version_blob(svc: WarehouseService, asset_id: str, semver: str, rel_path: str) -> Response:
    try:
        detail = svc.get_version_detail(asset_id, semver)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    manifest = Manifest.model_validate(detail["manifest"])
    entry = next((f for f in manifest.files if f.path == rel_path), None)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"File entry missing: {rel_path}")
    try:
        raw_bytes = svc.store.get_blob(entry.sha256)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    media_map = {
        ".glb": "model/gltf-binary",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".usda": "text/plain; charset=utf-8",
        ".urdf": "application/xml; charset=utf-8",
        ".xml": "application/xml; charset=utf-8",
        ".obj": "text/plain; charset=utf-8",
    }
    ext = Path(rel_path).suffix.lower()
    return Response(content=raw_bytes, media_type=media_map.get(ext, "application/octet-stream"))


def _serve_version_aux_doc(
    svc: WarehouseService,
    asset_id: str,
    semver: str,
    doc_name: str,
) -> Response:
    """动态生成并返回已入库版本的配套文档（`DELIVERY_README.md` / `QUALITY_REPORT.html` / `QUALITY_REPORT.md` / `CHANGELOG.md`）。"""
    allowed = {"DELIVERY_README.md", "QUALITY_REPORT.html", "QUALITY_REPORT.md", "CHANGELOG.md"}
    if doc_name not in allowed:
        raise HTTPException(status_code=404, detail=f"Unsupported aux doc: {doc_name}")
    try:
        detail = svc.get_version_detail(asset_id, semver)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    if doc_name == "CHANGELOG.md":
        return PlainTextResponse(detail.get("changelog_md", ""))

    manifest = Manifest.model_validate(detail["manifest"])
    qr = QualityReport.model_validate(detail["quality_report"])
    with tempfile.TemporaryDirectory(prefix="simdeliver_doc_") as tmp:
        tmp_dir = Path(tmp)
        if doc_name == "DELIVERY_README.md":
            path = render_delivery_readme(manifest, tmp_dir)
            return PlainTextResponse(path.read_text(encoding="utf-8"))
        preview_urls = {
            k: f"/api/assets/{asset_id}/versions/{semver}/previews/{k}.png"
            for k in manifest.exports.previews
        }
        md_path, html_path = render_quality_report_docs(qr, tmp_dir, previews=preview_urls)
        if doc_name == "QUALITY_REPORT.md":
            return PlainTextResponse(md_path.read_text(encoding="utf-8"))
        return HTMLResponse(html_path.read_text(encoding="utf-8"))


def _serve_json_schema(schema_name: str) -> JSONResponse:
    allowed = {
        "manifest.schema.json",
        "quality_report.schema.json",
        "asset_version.schema.json",
        "client_profile.schema.json",
        "scene_manifest.schema.json",
    }
    if schema_name not in allowed:
        raise HTTPException(status_code=404, detail=f"Unknown schema: {schema_name}")
    schemas_dir = get_settings().schemas_dir
    target = schemas_dir / schema_name
    if not target.is_file():
        export_all_schemas(schemas_dir)
    return JSONResponse(content=json.loads(target.read_text(encoding="utf-8")))
