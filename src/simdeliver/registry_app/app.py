"""
模块名称：src/simdeliver/registry_app/app.py

功能概述：
    - 提供引擎二 FastAPI REST API 与四大核心管理视图（资产入库总仓 / 版本演进与 Diff / 质量报告与 Schema / Sample 切片与客户交付台账）
    - 支持基于 PostgreSQL `JSONB` 的多维检索、CAS 预览图直接读取、在线版本状态流转及 10 秒级客户定制 Sample `.tar.gz` 切片下载

对外接口清单 (Public Interfaces)：
    - Func `create_app(warehouse: WarehouseService | None = None) -> FastAPI`: 构建并返回配置好路由的 FastAPI 应用

独立运行方式 (Standalone Execution)：
    uvicorn simdeliver.registry_app.app:create_app --factory --host 127.0.0.1 --port 8000
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from pydantic import Field

from simdeliver import __version__
from simdeliver.config import get_settings
from simdeliver.models.common import LifecycleStatus, StrictModel
from simdeliver.models.manifest import Manifest
from simdeliver.models.schema_export import export_all_schemas
from simdeliver.packager import export_custom_sample, list_client_profiles
from simdeliver.warehouse.db import init_db
from simdeliver.warehouse.service import WarehouseService

__all__ = ["create_app"]

logger = logging.getLogger(__name__)

_UI_TEMPLATE_PATH = Path(__file__).resolve().parent / "templates" / "index.html"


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


def create_app(warehouse: WarehouseService | None = None) -> FastAPI:
    """构建 SimDeliver 引擎二 FastAPI 应用并挂载四大视图 API 与单页工作台。"""
    svc = warehouse or WarehouseService()
    init_db(svc.engine)

    app = FastAPI(
        title="SimDeliver Registry & Delivery Workbench",
        version=__version__,
        description="Embodied 3D Data Warehouse, Version Diff, Quality Hub & Sample Slicer",
    )
    app.state.warehouse = svc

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

    @app.get("/api/assets/{asset_id}/versions/{semver}/file/{rel_path:path}")
    def get_version_file(asset_id: str, semver: str, rel_path: str) -> Response:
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

        media_type = "model/gltf-binary" if rel_path.endswith(".glb") else "application/octet-stream"
        return Response(content=raw_bytes, media_type=media_type)

    @app.get("/api/schemas/{schema_name}")
    def download_schema(schema_name: str) -> JSONResponse:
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
        import json

        return JSONResponse(content=json.loads(target.read_text(encoding="utf-8")))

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

    return app
