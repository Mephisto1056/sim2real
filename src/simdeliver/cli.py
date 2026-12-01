#!/usr/bin/env python3
"""
模块名称：src/simdeliver/cli.py

功能概述：
    - SimDeliver 统一命令行总入口，调度后道生产管线、Schema 导出及版本仓管理命令
    - 当前已接入 `export-schemas`（导出 Draft 2020-12 JSON Schema）与 `ingest`（Step 1 粗模接入与基线画像）

对外接口清单 (Public Interfaces)：
    - Func `build_parser() -> argparse.ArgumentParser`: 构建顶层 CLI 参数解析器
    - Func `main(argv: list[str] | None = None) -> int`: CLI 主入口函数

独立运行方式 (Standalone Execution)：
    simdeliver export-schemas
    simdeliver ingest --input sample_data/synthetic_upstream/mug_raw.glb --category tabletop
"""

from __future__ import annotations

import argparse
import logging
from pathlib import Path

from simdeliver import __version__
from simdeliver.batch import run_batch_pipeline
from simdeliver.blender_ops import standardize_from_ingest
from simdeliver.scene import assemble_scene_from_yaml
from simdeliver.config import get_settings
from simdeliver.doctor import diagnose_and_fix
from simdeliver.ingest import ingest_asset
from simdeliver.models.schema_export import export_all_schemas
from simdeliver.packager import export_custom_sample
from simdeliver.pipeline import run_production_pipeline
from simdeliver.sim_export import run_sim_export
from simdeliver.warehouse import WarehouseService, init_db

__all__ = [
    "build_parser",
    "main",
]

logger = logging.getLogger(__name__)


def build_parser() -> argparse.ArgumentParser:
    """构建顶层 `simdeliver` 命令行参数解析器。"""
    parser = argparse.ArgumentParser(
        prog="simdeliver",
        description="SimDeliver: Embodied 3D Data Standardization & Versioned Warehouse CLI",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    subparsers = parser.add_subparsers(dest="command")

    export_cmd = subparsers.add_parser(
        "export-schemas",
        help="Export Draft 2020-12 JSON Schema files for core contracts.",
    )
    export_cmd.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Target directory for *.schema.json files (defaults to settings.schemas_dir).",
    )

    ingest_cmd = subparsers.add_parser(
        "ingest",
        help="Step 1: Sniff coarse mesh unit/textures and capture baseline topology metrics.",
    )
    ingest_cmd.add_argument(
        "--input",
        "-i",
        type=Path,
        required=True,
        help="Path to raw mesh (.glb/.gltf/.obj/.ply) or assembly.yaml.",
    )
    ingest_cmd.add_argument(
        "--asset-id",
        type=str,
        default=None,
        help="Optional asset identifier override.",
    )
    ingest_cmd.add_argument(
        "--category",
        type=str,
        default="tabletop",
        choices=["tabletop", "articulated_furniture", "scene", "other"],
        help="Asset category used for unit scale heuristics.",
    )
    ingest_cmd.add_argument(
        "--output",
        "-o",
        type=Path,
        default=None,
        help="Optional output path for baseline report JSON.",
    )

    std_cmd = subparsers.add_parser(
        "standardize",
        help="Step 2: Run headless Blender standardization and 4-view preview rendering.",
    )
    std_cmd.add_argument("--input", "-i", type=Path, required=True, help="Raw mesh or assembly.yaml.")
    std_cmd.add_argument("--output-dir", "-o", type=Path, required=True, help="Output stage directory.")
    std_cmd.add_argument(
        "--category",
        type=str,
        default="tabletop",
        choices=["tabletop", "articulated_furniture", "scene", "other"],
        help="Asset category used for unit scale heuristics.",
    )
    std_cmd.add_argument("--target-faces", type=int, default=5000, help="Target triangle face budget.")
    std_cmd.add_argument("--skip-render", action="store_true", help="Skip 4-view preview rendering.")
    std_cmd.add_argument("--crop-ground", action="store_true", help="Crop bottom ground scan plane.")

    sim_cmd = subparsers.add_parser(
        "export-sim",
        help="Step 1-3: Ingest, Blender standardize, CoACD decompose, and export USD/URDF/MJCF.",
    )
    sim_cmd.add_argument("--input", "-i", type=Path, required=True, help="Raw mesh or assembly.yaml.")
    sim_cmd.add_argument("--output-dir", "-o", type=Path, required=True, help="Output stage directory.")
    sim_cmd.add_argument(
        "--category",
        type=str,
        default="tabletop",
        choices=["tabletop", "articulated_furniture", "scene", "other"],
        help="Asset category used for unit scale heuristics.",
    )
    sim_cmd.add_argument("--material", type=str, default="default", help="Default material density key.")
    sim_cmd.add_argument("--target-faces", type=int, default=5000, help="Target triangle face budget.")
    sim_cmd.add_argument("--skip-render", action="store_true", help="Skip 4-view preview rendering.")
    sim_cmd.add_argument("--crop-ground", action="store_true", help="Crop bottom ground scan plane.")

    doc_cmd = subparsers.add_parser(
        "doctor",
        help="Step 4a: Diagnose and auto-fix cross-platform paths and physics issues.",
    )
    doc_cmd.add_argument("--dir", "-d", type=Path, required=True, help="Stage/package directory to check.")
    doc_cmd.add_argument("--no-fix", action="store_true", help="Diagnose only without modifying files.")

    run_cmd = subparsers.add_parser(
        "run",
        help="Run full Engine A pipeline (Step 1->5: ingest, Blender, CoACD, Doctor, QA gates, reports).",
    )
    run_cmd.add_argument("--input", "-i", type=Path, required=True, help="Raw mesh or assembly.yaml.")
    run_cmd.add_argument("--output-dir", "-o", type=Path, required=True, help="Output package directory.")
    run_cmd.add_argument("--asset-id", type=str, default=None, help="Optional asset identifier.")
    run_cmd.add_argument("--version", type=str, default="1.0.0", help="SemVer version string (default 1.0.0).")
    run_cmd.add_argument(
        "--category",
        type=str,
        default="tabletop",
        choices=["tabletop", "articulated_furniture", "scene", "other"],
        help="Asset category used for unit scale heuristics.",
    )
    run_cmd.add_argument("--material", type=str, default="default", help="Default material density key.")
    run_cmd.add_argument("--target-faces", type=int, default=5000, help="Target triangle face budget.")
    run_cmd.add_argument("--skip-render", action="store_true", help="Skip 4-view preview rendering.")
    run_cmd.add_argument(
        "--crop-ground",
        action="store_true",
        help="Crop bottom ground/tabletop scan plane fragments before cleaning.",
    )
    run_cmd.add_argument(
        "--ingest",
        action="store_true",
        help="Automatically ingest passing output into the versioned warehouse.",
    )
    run_cmd.add_argument(
        "--auto-publish",
        action="store_true",
        help="When --ingest is set, promote ingested version directly to PUBLISHED.",
    )

    wh_ingest_cmd = subparsers.add_parser(
        "warehouse-ingest",
        help="Engine 2: Ingest a passing Engine 1 package directory into PostgreSQL + CAS.",
    )
    wh_ingest_cmd.add_argument("--dir", "-d", type=Path, required=True, help="Package directory to ingest.")
    wh_ingest_cmd.add_argument("--semver", type=str, default=None, help="Explicit SemVer override.")
    wh_ingest_cmd.add_argument(
        "--bump",
        type=str,
        default="minor",
        choices=["patch", "minor", "major"],
        help="SemVer bump level when asset already exists and --semver is omitted.",
    )
    wh_ingest_cmd.add_argument("--auto-publish", action="store_true", help="Promote directly to PUBLISHED.")
    wh_ingest_cmd.add_argument("--notes", type=str, default="", help="Optional changelog notes.")

    ver_cmd = subparsers.add_parser(
        "version",
        help="Engine 2: List versions, compute Version Diff, or transition lifecycle status.",
    )
    ver_sub = ver_cmd.add_subparsers(dest="version_action")

    ver_list = ver_sub.add_parser("list", help="List all ingested versions for an asset.")
    ver_list.add_argument("asset_id", type=str)

    ver_diff = ver_sub.add_parser("diff", help="Compute Version Diff & CHANGELOG between two versions.")
    ver_diff.add_argument("asset_id", type=str)
    ver_diff.add_argument("from_ver", type=str)
    ver_diff.add_argument("to_ver", type=str)

    ver_status = ver_sub.add_parser("promote", help="Transition asset version lifecycle status.")
    ver_status.add_argument("asset_id", type=str)
    ver_status.add_argument("semver", type=str)
    ver_status.add_argument(
        "--status",
        type=str,
        required=True,
        choices=["VERIFIED", "PUBLISHED", "DEPRECATED"],
        help="Target lifecycle status.",
    )

    sample_cmd = subparsers.add_parser(
        "export-sample",
        help="Engine 2: Slice a client-specific Sample .tar.gz and record Delivery Ledger.",
    )
    sample_cmd.add_argument("--asset-id", type=str, required=True)
    sample_cmd.add_argument("--semver", type=str, required=True)
    sample_cmd.add_argument("--profile", type=str, required=True, help="Profile ID (e.g. isaac_usd).")
    sample_cmd.add_argument("--client-name", type=str, default=None, help="Client name for Delivery Ledger.")
    sample_cmd.add_argument("--purpose", type=str, default="POC售前测试", help="Delivery purpose.")
    sample_cmd.add_argument("--output-dir", type=Path, default=None, help="Output directory for .tar.gz.")

    serve_cmd = subparsers.add_parser(
        "serve",
        help="Engine 2: Launch the FastAPI 4-view Registry & Delivery Workbench.",
    )
    serve_cmd.add_argument("--host", type=str, default="127.0.0.1")
    serve_cmd.add_argument("--port", type=int, default=8000)

    batch_cmd = subparsers.add_parser(
        "batch-run",
        help="Run multi-worker batch pipeline with failure isolation, --resume, and yield report.",
    )
    batch_cmd.add_argument("--input-dir", "-i", type=Path, required=True, help="Directory of raw assets/assemblies.")
    batch_cmd.add_argument("--output-dir", "-o", type=Path, required=True, help="Batch output root directory.")
    batch_cmd.add_argument("--workers", "-w", type=int, default=2, help="Number of parallel worker processes.")
    batch_cmd.add_argument("--resume", action="store_true", help="Skip assets that already have a PASS quality_report.json.")
    batch_cmd.add_argument("--category", type=str, default="tabletop", choices=["tabletop", "articulated_furniture", "scene", "other"])
    batch_cmd.add_argument("--material", type=str, default="default")
    batch_cmd.add_argument("--target-faces", type=int, default=5000)
    batch_cmd.add_argument("--skip-render", action="store_true")
    batch_cmd.add_argument("--crop-ground", action="store_true")

    scene_cmd = subparsers.add_parser(
        "assemble-scene",
        help="Assemble a multi-object semantic scene (USD + MJCF) from scene.yaml.",
    )
    scene_cmd.add_argument("--scene", "-s", type=Path, required=True, help="Path to scene.yaml.")
    scene_cmd.add_argument("--output-dir", "-o", type=Path, required=True, help="Output scene package dir.")

    val_cmd = subparsers.add_parser(
        "validate",
        help="Validate a delivery package against JSON Schemas and Gate C SHA-256 doc parity.",
    )
    val_cmd.add_argument("pkg_dir", type=Path, help="Delivery package directory to validate.")

    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI 主入口函数。"""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "export-schemas":
        settings = get_settings()
        target_dir = args.output_dir or settings.schemas_dir
        written = export_all_schemas(target_dir)
        for path in written:
            print(f"Exported: {path}")
        return 0

    if args.command == "ingest":
        report = ingest_asset(args.input, asset_id=args.asset_id, category=args.category)
        json_str = report.model_dump_json(indent=2)
        if args.output is not None:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json_str, encoding="utf-8")
            logger.info("Baseline report written to: %s", args.output)
        else:
            print(json_str)
        return 0

    if args.command == "standardize":
        baseline = ingest_asset(args.input, category=args.category)
        result = standardize_from_ingest(
            baseline=baseline,
            output_dir=args.output_dir,
            target_faces=args.target_faces,
            skip_render=args.skip_render,
            crop_ground=args.crop_ground,
        )
        print(result.model_dump_json(indent=2))
        return 0

    if args.command == "export-sim":
        baseline = ingest_asset(args.input, category=args.category)
        blender_res = standardize_from_ingest(
            baseline=baseline,
            output_dir=args.output_dir,
            target_faces=args.target_faces,
            skip_render=args.skip_render,
            crop_ground=args.crop_ground,
        )
        sim_res = run_sim_export(
            asset_id=baseline.asset_id,
            stage_dir=args.output_dir,
            blender_result=blender_res,
            baseline=baseline,
            default_material=args.material,
        )
        print(sim_res.model_dump_json(indent=2))
        return 0

    if args.command == "doctor":
        doc_res = diagnose_and_fix(args.dir, auto_fix=not args.no_fix)
        print(doc_res.model_dump_json(indent=2))
        return 0 if doc_res.is_healthy else 1

    if args.command == "run":
        run_res = run_production_pipeline(
            input_path=args.input,
            output_dir=args.output_dir,
            asset_id=args.asset_id,
            version=args.version,
            category=args.category,
            material=args.material,
            target_faces=args.target_faces,
            skip_render=args.skip_render,
            crop_ground=args.crop_ground,
        )
        print(run_res.quality_report.model_dump_json(indent=2))
        if args.ingest and run_res.overall_status == "PASS":
            svc = WarehouseService()
            init_db(svc.engine)
            ver = svc.ingest_package(
                args.output_dir,
                semver=args.version,
                auto_publish=args.auto_publish,
            )
            logger.info("Ingested %s v%s (%s)", ver.asset_id, ver.semver, ver.lifecycle_status)
        return 0 if run_res.overall_status == "PASS" else 1

    if args.command == "warehouse-ingest":
        svc = WarehouseService()
        init_db(svc.engine)
        ver = svc.ingest_package(
            args.dir,
            semver=args.semver,
            bump=args.bump,
            auto_publish=args.auto_publish,
            notes=args.notes,
        )
        print(ver.model_dump_json(indent=2))
        return 0

    if args.command == "version":
        svc = WarehouseService()
        init_db(svc.engine)
        if args.version_action == "list":
            import json

            versions = svc.list_versions(args.asset_id)
            print(json.dumps([v.model_dump(mode="json") for v in versions], indent=2, ensure_ascii=False))
            return 0
        if args.version_action == "diff":
            diff, changelog = svc.diff_versions(args.asset_id, args.from_ver, args.to_ver)
            print(changelog)
            return 0
        if args.version_action == "promote":
            updated = svc.transition_status(args.asset_id, args.semver, args.status)
            print(updated.model_dump_json(indent=2))
            return 0

    if args.command == "export-sample":
        svc = WarehouseService()
        init_db(svc.engine)
        res = export_custom_sample(
            warehouse=svc,
            asset_id=args.asset_id,
            semver=args.semver,
            profile_id=args.profile,
            client_name=args.client_name,
            purpose=args.purpose,
            output_dir=args.output_dir,
        )
        print(res.model_dump_json(indent=2))
        return 0

    if args.command == "serve":
        import uvicorn
        from simdeliver.registry_app import create_app

        app = create_app()
        uvicorn.run(app, host=args.host, port=args.port)
        return 0

    if args.command == "batch-run":
        report = run_batch_pipeline(
            input_dir=args.input_dir,
            output_dir=args.output_dir,
            workers=args.workers,
            resume=args.resume,
            category=args.category,
            material=args.material,
            target_faces=args.target_faces,
            skip_render=args.skip_render,
            crop_ground=args.crop_ground,
        )
        print(report.model_dump_json(indent=2))
        return 0 if report.error_count == 0 and report.failed_count == 0 else 1

    if args.command == "assemble-scene":
        scene_manifest = assemble_scene_from_yaml(args.scene, args.output_dir)
        print(scene_manifest.model_dump_json(indent=2))
        return 0

    if args.command == "validate":
        return _run_validate_command(args.pkg_dir)

    parser.print_help()
    return 0


def _run_validate_command(pkg_dir: Path) -> int:
    """独立校验交付目录的 JSON Schema 合规性（manifest/quality_report）与 Gate C SHA256 一致性。"""
    import json
    import jsonschema
    from simdeliver.qa_gate import verify_gate_c_doc_parity

    resolved = pkg_dir.resolve()
    schemas_dir = resolved / "schemas"
    if not schemas_dir.is_dir():
        schemas_dir = get_settings().schemas_dir

    for data_name, schema_name in (
        ("manifest.json", "manifest.schema.json"),
        ("quality_report.json", "quality_report.schema.json"),
    ):
        data_path = resolved / data_name
        schema_path = schemas_dir / schema_name
        if not data_path.is_file():
            print(f"FAIL: Missing {data_path}")
            return 1
        data_obj = json.loads(data_path.read_text(encoding="utf-8"))
        schema_obj = json.loads(schema_path.read_text(encoding="utf-8"))
        jsonschema.validate(instance=data_obj, schema=schema_obj)

    doc_dim, issues = verify_gate_c_doc_parity(resolved, resolved / "DELIVERY_README.md")
    if doc_dim.status != "PASS":
        print(f"FAIL: Gate C failed: {[i.message for i in issues]}")
        return 1
    print(f"PASS: {resolved} validated (JSON Schema + Gate C {doc_dim.verified_files_count} files)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
