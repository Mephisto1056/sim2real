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
from simdeliver.blender_ops import standardize_from_ingest
from simdeliver.config import get_settings
from simdeliver.doctor import diagnose_and_fix
from simdeliver.ingest import ingest_asset
from simdeliver.models.schema_export import export_all_schemas
from simdeliver.pipeline import run_production_pipeline
from simdeliver.sim_export import run_sim_export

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
        )
        print(run_res.quality_report.model_dump_json(indent=2))
        return 0 if run_res.overall_status == "PASS" else 1

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
