#!/usr/bin/env python3
"""
模块名称：src/simdeliver/cli.py

功能概述：
    - SimDeliver 统一命令行总入口，调度引擎一后道生产管线、Schema 导出、引擎二版本仓管理及后台 Web 守护进程
    - 默认在执行任意 CLI 操作时无感自动拉起后台全栈 Web 工作台（`http://127.0.0.1:8000`），并将 CLI 执行轨迹同步至
      共享任务历史，实现“浏览器直接输入网址即可操作，前端与 CLI 完全双向互通”

对外接口清单 (Public Interfaces)：
    - Func `build_parser() -> argparse.ArgumentParser`: 构建顶层 CLI 参数解析器
    - Func `main(argv: list[str] | None = None) -> int`: CLI 主入口函数

独立运行方式 (Standalone Execution)：
    simdeliver up
    simdeliver run --input sample_data/synthetic_upstream/mug_raw.glb --output-dir deliveries/mug_v1 --ingest --auto-publish
"""

from __future__ import annotations

import argparse
import json
import logging
import shlex
import time
import webbrowser
from pathlib import Path

from simdeliver import __version__
from simdeliver.batch import run_batch_pipeline
from simdeliver.blender_ops import standardize_from_ingest
from simdeliver.config import get_settings
from simdeliver.daemon import (
    ensure_workbench_running,
    get_workbench_status,
    install_macos_launch_agent,
    read_workbench_logs,
    render_macos_launchd_plist,
    start_workbench_daemon,
    stop_workbench_daemon,
    uninstall_macos_launch_agent,
)
from simdeliver.doctor import diagnose_and_fix
from simdeliver.harbor import (
    export_harbor_repair_task,
    export_harbor_scene_task,
    ingest_harbor_rollout_runs,
    list_harbor_tasks,
)
from simdeliver.ingest import ingest_asset
from simdeliver.models.schema_export import export_all_schemas
from simdeliver.packager import export_custom_sample
from simdeliver.pipeline import run_production_pipeline
from simdeliver.registry_app.jobs import record_cli_job_event
from simdeliver.scene import assemble_scene_from_yaml
from simdeliver.sim_export import run_sim_export
from simdeliver.warehouse import WarehouseService, init_db

__all__ = [
    "build_parser",
    "main",
]

logger = logging.getLogger(__name__)

_CATEGORY_CHOICES = ["tabletop", "articulated_furniture", "scene", "other"]


def build_parser() -> argparse.ArgumentParser:
    """构建顶层 `simdeliver` 命令行参数解析器。"""
    parser = argparse.ArgumentParser(
        prog="simdeliver",
        description="SimDeliver: Embodied 3D Data Standardization, Warehouse & Auto-Started Web Studio CLI",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--no-auto-web",
        action="store_true",
        help="禁止在当前 CLI 命令执行时自动检测或拉起后台 Web 前端守护进程。",
    )

    subparsers = parser.add_subparsers(dest="command")
    _register_daemon_subcommands(subparsers)
    _register_engine1_subcommands(subparsers)
    _register_engine2_subcommands(subparsers)
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI 主入口函数。"""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    parser = build_parser()
    args = parser.parse_args(argv)
    cli_line = "simdeliver " + " ".join(shlex.quote(a) for a in (argv if argv is not None else []))

    if args.command in {"up", "down", "status", "logs", "service", "serve"}:
        return _dispatch_daemon_command(args)

    if not args.no_auto_web:
        wb = ensure_workbench_running()
        if args.command is None and wb is not None:
            print(f"🌐 SimDeliver Web 工作台已在后台就绪: {wb.url} (PID={wb.pid})")

    if args.command is None:
        parser.print_help()
        return 0

    if args.command in {"export-schemas", "ingest", "standardize", "export-sim", "doctor", "run"}:
        return _dispatch_engine1_command(args, cli_line)

    return _dispatch_engine2_command(args, cli_line)


def _register_daemon_subcommands(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """注册后台 Web 前端守护管理与 macOS 开机自启相关子命令。"""
    up_cmd = subparsers.add_parser("up", help="启动（或确认）后台常驻 Web 全栈工作台。")
    up_cmd.add_argument("--host", type=str, default=None, help="监听地址（默认 127.0.0.1）。")
    up_cmd.add_argument("--port", type=int, default=None, help="监听端口（默认 8000）。")
    up_cmd.add_argument("--open", action="store_true", help="就绪后自动在默认浏览器打开网址。")

    down_cmd = subparsers.add_parser("down", help="优雅停止后台常驻 Web 工作台进程。")
    down_cmd.add_argument("--host", type=str, default=None)
    down_cmd.add_argument("--port", type=int, default=None)

    stat_cmd = subparsers.add_parser("status", help="查看后台 Web 工作台运行状态与数据库连接信息。")
    stat_cmd.add_argument("--host", type=str, default=None)
    stat_cmd.add_argument("--port", type=int, default=None)

    logs_cmd = subparsers.add_parser("logs", help="查看后台 Web 工作台最近运行日志。")
    logs_cmd.add_argument("--lines", "-n", type=int, default=80, help="显示末尾行数。")

    svc_cmd = subparsers.add_parser("service", help="管理 macOS launchd 系统登录自动启动服务。")
    svc_cmd.add_argument("service_action", choices=["install", "uninstall", "plist"])
    svc_cmd.add_argument("--host", type=str, default=None)
    svc_cmd.add_argument("--port", type=int, default=None)

    serve_cmd = subparsers.add_parser(
        "serve",
        help="前台阻塞运行 FastAPI 全栈管理工作台（供容器或调试使用，日常无需手动调用）。",
    )
    serve_cmd.add_argument("--host", type=str, default="127.0.0.1")
    serve_cmd.add_argument("--port", type=int, default=8000)


def _register_engine1_subcommands(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """注册引擎一（标准化生产、嗅探、Doctor 与全链路门禁）子命令。"""
    export_cmd = subparsers.add_parser("export-schemas", help="导出核心契约的 Draft 2020-12 JSON Schema。")
    export_cmd.add_argument("--output-dir", type=Path, default=None)

    ingest_cmd = subparsers.add_parser("ingest", help="Step 1: 嗅探粗模尺度、贴图断链与清洗前拓扑基线。")
    ingest_cmd.add_argument("--input", "-i", type=Path, required=True)
    ingest_cmd.add_argument("--asset-id", type=str, default=None)
    ingest_cmd.add_argument("--category", type=str, default="tabletop", choices=_CATEGORY_CHOICES)
    ingest_cmd.add_argument("--output", "-o", type=Path, default=None)

    std_cmd = subparsers.add_parser("standardize", help="Step 2: 无头 Blender Z-up 清洗与四视角渲染。")
    std_cmd.add_argument("--input", "-i", type=Path, required=True)
    std_cmd.add_argument("--output-dir", "-o", type=Path, required=True)
    std_cmd.add_argument("--category", type=str, default="tabletop", choices=_CATEGORY_CHOICES)
    std_cmd.add_argument("--target-faces", type=int, default=5000)
    std_cmd.add_argument("--skip-render", action="store_true")
    std_cmd.add_argument("--crop-ground", action="store_true")

    sim_cmd = subparsers.add_parser("export-sim", help="Step 1-3: 清洗、CoACD 分解并导出 USD/URDF/MJCF。")
    sim_cmd.add_argument("--input", "-i", type=Path, required=True)
    sim_cmd.add_argument("--output-dir", "-o", type=Path, required=True)
    sim_cmd.add_argument("--category", type=str, default="tabletop", choices=_CATEGORY_CHOICES)
    sim_cmd.add_argument("--material", type=str, default="default")
    sim_cmd.add_argument("--target-faces", type=int, default=5000)
    sim_cmd.add_argument("--skip-render", action="store_true")
    sim_cmd.add_argument("--crop-ground", action="store_true")

    doc_cmd = subparsers.add_parser("doctor", help="Step 4a: 跨平台路径与物理惯量诊断修复。")
    doc_cmd.add_argument("--dir", "-d", type=Path, required=True)
    doc_cmd.add_argument("--no-fix", action="store_true")

    run_cmd = subparsers.add_parser("run", help="执行引擎一 Step 1->5 全链路生产质检及可选入库。")
    run_cmd.add_argument("--input", "-i", type=Path, required=True)
    run_cmd.add_argument("--output-dir", "-o", type=Path, required=True)
    run_cmd.add_argument("--asset-id", type=str, default=None)
    run_cmd.add_argument("--version", type=str, default="1.0.0")
    run_cmd.add_argument("--category", type=str, default="tabletop", choices=_CATEGORY_CHOICES)
    run_cmd.add_argument("--material", type=str, default="default")
    run_cmd.add_argument("--target-faces", type=int, default=5000)
    run_cmd.add_argument("--skip-render", action="store_true")
    run_cmd.add_argument("--crop-ground", action="store_true")
    run_cmd.add_argument("--ingest", action="store_true")
    run_cmd.add_argument("--auto-publish", action="store_true")


def _register_engine2_subcommands(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """注册引擎二（版本仓管理、Sample 定制切片、批量良率与多物体场景组装）子命令。"""
    wh_ingest_cmd = subparsers.add_parser("warehouse-ingest", help="将通过门禁的交付目录事务性入库。")
    wh_ingest_cmd.add_argument("--dir", "-d", type=Path, required=True)
    wh_ingest_cmd.add_argument("--semver", type=str, default=None)
    wh_ingest_cmd.add_argument("--bump", type=str, default="minor", choices=["patch", "minor", "major"])
    wh_ingest_cmd.add_argument("--auto-publish", action="store_true")
    wh_ingest_cmd.add_argument("--notes", type=str, default="")

    ver_cmd = subparsers.add_parser("version", help="列出资产版本、计算 Diff 或流转状态。")
    ver_sub = ver_cmd.add_subparsers(dest="version_action")
    ver_list = ver_sub.add_parser("list", help="列出指定资产的所有版本。")
    ver_list.add_argument("asset_id", type=str)
    ver_diff = ver_sub.add_parser("diff", help="计算两个版本间的指标与文件 Diff。")
    ver_diff.add_argument("asset_id", type=str)
    ver_diff.add_argument("from_ver", type=str)
    ver_diff.add_argument("to_ver", type=str)
    ver_status = ver_sub.add_parser("promote", help="流转版本生命周期状态。")
    ver_status.add_argument("asset_id", type=str)
    ver_status.add_argument("semver", type=str)
    ver_status.add_argument("--status", type=str, required=True, choices=["VERIFIED", "PUBLISHED", "DEPRECATED"])

    sample_cmd = subparsers.add_parser("export-sample", help="按客户 Profile 切出定制 .tar.gz 并写入台账。")
    sample_cmd.add_argument("--asset-id", type=str, required=True)
    sample_cmd.add_argument("--semver", type=str, required=True)
    sample_cmd.add_argument("--profile", type=str, required=True)
    sample_cmd.add_argument("--client-name", type=str, default=None)
    sample_cmd.add_argument("--purpose", type=str, default="POC售前测试")
    sample_cmd.add_argument("--output-dir", type=Path, default=None)

    batch_cmd = subparsers.add_parser("batch-run", help="多进程并发批量生产并输出 FPY 良率报告。")
    batch_cmd.add_argument("--input-dir", "-i", type=Path, required=True)
    batch_cmd.add_argument("--output-dir", "-o", type=Path, required=True)
    batch_cmd.add_argument("--workers", "-w", type=int, default=2)
    batch_cmd.add_argument("--resume", action="store_true")
    batch_cmd.add_argument("--category", type=str, default="tabletop", choices=_CATEGORY_CHOICES)
    batch_cmd.add_argument("--material", type=str, default="default")
    batch_cmd.add_argument("--target-faces", type=int, default=5000)
    batch_cmd.add_argument("--skip-render", action="store_true")
    batch_cmd.add_argument("--crop-ground", action="store_true")
    batch_cmd.add_argument(
        "--export-failed-to-harbor",
        type=Path,
        default=None,
        help="可选：将批处理未过门禁的疑难失败件自动封装为内部 Harbor 待修任务目录。",
    )

    hb_export_cmd = subparsers.add_parser(
        "export-harbor",
        help="面向模型厂商导出标准 Harbor 沙箱大题包（内置 Oracle 双盲预检与防撞题独占锁）。",
    )
    hb_export_cmd.add_argument("--mode", choices=["repair", "scene"], default="repair")
    hb_export_cmd.add_argument("--asset-id", type=str, default=None, help="单品/铰链模式下的目标资产 ID。")
    hb_export_cmd.add_argument("--semver", type=str, default="1.0.0", help="单品/铰链模式下的目标版本号。")
    hb_export_cmd.add_argument("--scene", type=Path, default=None, help="场景合成模式下的参考 scene.yaml 路径。")
    hb_export_cmd.add_argument("--distractors", type=str, nargs="*", default=None, help="场景候选池附加干扰项引用。")
    hb_export_cmd.add_argument("--archetype", choices=["ASSET_REPAIR", "ARTICULATED_MANIPULATION"], default="ASSET_REPAIR")
    hb_export_cmd.add_argument("--difficulty", choices=["EASY", "MEDIUM", "HARD", "FRONTIER"], default="MEDIUM")
    hb_export_cmd.add_argument("--reward-mode", choices=["dense", "binary"], default="dense")
    hb_export_cmd.add_argument("--seed", type=int, default=42)
    hb_export_cmd.add_argument("--client-name", type=str, default=None)
    hb_export_cmd.add_argument("--purpose", type=str, default="模型厂商 Harbor 沙箱打样")
    hb_export_cmd.add_argument(
        "--exclusivity",
        choices=["PUBLIC_POC", "EXCLUSIVE_EVAL", "EXCLUSIVE_TRAIN"],
        default="PUBLIC_POC",
    )
    hb_export_cmd.add_argument("--with-trajectories", action="store_true", help="随包附带 CAS 中已验证的黄金 SFT 轨迹。")
    hb_export_cmd.add_argument("--no-preflight", action="store_true", help="跳过发包前 Oracle 双盲预检。")
    hb_export_cmd.add_argument("--output-dir", type=Path, default=None)

    hb_ingest_cmd = subparsers.add_parser(
        "ingest-harbor-runs",
        help="回流解析 Harbor 执行目录（归档脱敏 SFT 轨迹、更新模型区分度画像、重入库达标修复件）。",
    )
    hb_ingest_cmd.add_argument("--jobs-dir", "-j", type=Path, required=True)
    hb_ingest_cmd.add_argument(
        "--purpose",
        choices=["MODEL_PROFILING", "INTERNAL_AUTO_REPAIR", "SFT_HARVEST"],
        default="MODEL_PROFILING",
    )
    hb_ingest_cmd.add_argument("--agent-id", type=str, default="harbor_cli_agent")
    hb_ingest_cmd.add_argument("--model-name", type=str, default="unknown_model")
    hb_ingest_cmd.add_argument("--no-reingest", action="store_true", help="禁止自动将修复后资产入库主仓。")

    hb_list_cmd = subparsers.add_parser("harbor-tasks", help="列出总仓已登记的 Harbor 大题与 Frontier 区分度画像。")
    hb_list_cmd.add_argument("--archetype", type=str, default=None)
    hb_list_cmd.add_argument("--frontier-only", action="store_true")

    scene_cmd = subparsers.add_parser("assemble-scene", help="从 scene.yaml 组装多物体 USD + MJCF 语义场景。")
    scene_cmd.add_argument("--scene", "-s", type=Path, required=True)
    scene_cmd.add_argument("--output-dir", "-o", type=Path, required=True)

    val_cmd = subparsers.add_parser("validate", help="校验交付包的 JSON Schema 与 Gate C 文档一致性。")
    val_cmd.add_argument("pkg_dir", type=Path)


def _dispatch_daemon_command(args: argparse.Namespace) -> int:
    """处理后台 Web 守护进程生命周期与服务安装命令。"""
    if args.command == "up":
        st = start_workbench_daemon(host=args.host, port=args.port)
        print(f"✅ SimDeliver Web 工作台已运行: {st.url} (PID={st.pid}, DB={st.health.get('dialect') if st.health else 'ok'})")
        if args.open:
            webbrowser.open(st.url)
        return 0
    if args.command == "down":
        st = stop_workbench_daemon(host=args.host, port=args.port)
        print(f"⏹ Web 工作台已停止 ({st.url})")
        return 0
    if args.command == "status":
        st = get_workbench_status(host=args.host, port=args.port)
        print(st.model_dump_json(indent=2))
        return 0 if st.running else 1
    if args.command == "logs":
        print(read_workbench_logs(tail_lines=args.lines))
        return 0
    if args.command == "service":
        if args.service_action == "plist":
            print(render_macos_launchd_plist(host=args.host, port=args.port))
            return 0
        if args.service_action == "install":
            plist_path = install_macos_launch_agent(host=args.host, port=args.port)
            print(f"✅ 已安装并启用 macOS 登录自动启动服务: {plist_path}")
            return 0
        removed = uninstall_macos_launch_agent()
        print("✅ 已卸载 macOS 自动启动服务" if removed else "未检测到已安装的 LaunchAgent")
        return 0

    import uvicorn
    from simdeliver.registry_app import create_app

    uvicorn.run(create_app(), host=args.host, port=args.port)
    return 0


def _dispatch_engine1_command(args: argparse.Namespace, cli_line: str) -> int:
    """分发引擎一相关子命令，并在 `run` 完成后同步写入统一任务历史。"""
    if args.command == "export-schemas":
        target_dir = args.output_dir or get_settings().schemas_dir
        for path in export_all_schemas(target_dir):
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
        res = standardize_from_ingest(
            baseline=baseline,
            output_dir=args.output_dir,
            target_faces=args.target_faces,
            skip_render=args.skip_render,
            crop_ground=args.crop_ground,
        )
        print(res.model_dump_json(indent=2))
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

    t0 = time.monotonic()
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
            raw_source_path=args.input,
        )
        logger.info("Ingested %s v%s (%s)", ver.asset_id, ver.semver, ver.lifecycle_status)

    passed = run_res.overall_status == "PASS"
    record_cli_job_event(
        job_type="pipeline_run",
        title=f"CLI 全链路生产: {run_res.asset_id} v{run_res.version}",
        cli_equiv=cli_line,
        succeeded=passed,
        elapsed_s=time.monotonic() - t0,
        result={"asset_id": run_res.asset_id, "version": run_res.version, "quality_grade": run_res.quality_grade},
    )
    return 0 if passed else 1


def _dispatch_engine2_command(args: argparse.Namespace, cli_line: str) -> int:
    """分发引擎二版本仓、定制切片、批量与场景组装命令。"""
    if args.command == "warehouse-ingest":
        svc = WarehouseService()
        init_db(svc.engine)
        ver = svc.ingest_package(
            args.dir, semver=args.semver, bump=args.bump, auto_publish=args.auto_publish, notes=args.notes
        )
        record_cli_job_event(
            job_type="warehouse_ingest",
            title=f"CLI 入库: {ver.asset_id} v{ver.semver}",
            cli_equiv=cli_line,
            succeeded=True,
        )
        print(ver.model_dump_json(indent=2))
        return 0

    if args.command == "version":
        svc = WarehouseService()
        init_db(svc.engine)
        if args.version_action == "list":
            versions = svc.list_versions(args.asset_id)
            print(json.dumps([v.model_dump(mode="json") for v in versions], indent=2, ensure_ascii=False))
            return 0
        if args.version_action == "diff":
            _, changelog = svc.diff_versions(args.asset_id, args.from_ver, args.to_ver)
            print(changelog)
            return 0
        if args.version_action == "promote":
            updated = svc.transition_status(args.asset_id, args.semver, args.status)
            print(updated.model_dump_json(indent=2))
            return 0
        return 1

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
        record_cli_job_event(
            job_type="export_sample",
            title=f"CLI 切片导出: {args.asset_id} v{args.semver} ({args.profile})",
            cli_equiv=cli_line,
            succeeded=True,
        )
        print(res.model_dump_json(indent=2))
        return 0

    if args.command == "batch-run":
        t0 = time.monotonic()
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
            export_failed_to_harbor_dir=args.export_failed_to_harbor,
        )
        ok = report.error_count == 0 and report.failed_count == 0
        record_cli_job_event(
            job_type="batch_run",
            title=f"CLI 批量产线: {args.input_dir.name} (FPY {report.first_pass_yield_pct}%)",
            cli_equiv=cli_line,
            succeeded=ok,
            elapsed_s=time.monotonic() - t0,
        )
        print(report.model_dump_json(indent=2))
        return 0 if ok else 1

    if args.command == "export-harbor":
        from simdeliver.models.scene_manifest import SceneSpec

        svc = WarehouseService()
        init_db(svc.engine)
        if args.mode == "scene":
            if args.scene is None:
                raise SystemExit("export-harbor --mode scene 必须通过 --scene 指定参考 scene.yaml")
            spec = SceneSpec.from_yaml(args.scene)
            hb_res = export_harbor_scene_task(
                warehouse=svc,
                scene_id=spec.scene_id,
                required_placements=spec.objects,
                distractor_refs=args.distractors,
                difficulty=args.difficulty,
                reward_mode=args.reward_mode,
                client_name=args.client_name,
                purpose=args.purpose,
                exclusivity_scope=args.exclusivity,
                include_trajectories=args.with_trajectories,
                run_preflight=not args.no_preflight,
                output_dir=args.output_dir,
            )
        else:
            if not args.asset_id:
                raise SystemExit("export-harbor --mode repair 必须通过 --asset-id 指定目标资产")
            hb_res = export_harbor_repair_task(
                warehouse=svc,
                asset_id=args.asset_id,
                semver=args.semver,
                difficulty=args.difficulty,
                reward_mode=args.reward_mode,
                archetype=args.archetype,
                seed=args.seed,
                client_name=args.client_name,
                purpose=args.purpose,
                exclusivity_scope=args.exclusivity,
                include_trajectories=args.with_trajectories,
                run_preflight=not args.no_preflight,
                output_dir=args.output_dir,
            )
        record_cli_job_event(
            job_type="export_harbor",
            title=f"CLI 导出 Harbor 大题: {hb_res.task.task_id}",
            cli_equiv=cli_line,
            succeeded=True,
        )
        print(hb_res.model_dump_json(indent=2))
        return 0

    if args.command == "ingest-harbor-runs":
        svc = WarehouseService()
        init_db(svc.engine)
        summary = ingest_harbor_rollout_runs(
            warehouse=svc,
            jobs_dir=args.jobs_dir,
            run_purpose=args.purpose,
            default_agent_id=args.agent_id,
            default_model_name=args.model_name,
            reingest_repaired_assets=not args.no_reingest,
        )
        record_cli_job_event(
            job_type="ingest_harbor_runs",
            title=f"CLI 回流 Harbor 结果: {summary.recorded_runs} trials / {summary.archived_trajectories} 轨迹",
            cli_equiv=cli_line,
            succeeded=True,
        )
        print(summary.model_dump_json(indent=2))
        return 0

    if args.command == "harbor-tasks":
        svc = WarehouseService()
        init_db(svc.engine)
        rows = list_harbor_tasks(svc, archetype=args.archetype, frontier_only=args.frontier_only)
        print(json.dumps(rows, indent=2, ensure_ascii=False))
        return 0

    if args.command == "assemble-scene":
        scene_manifest = assemble_scene_from_yaml(args.scene, args.output_dir)
        record_cli_job_event(
            job_type="assemble_scene",
            title=f"CLI 组装场景: {scene_manifest.scene_id}",
            cli_equiv=cli_line,
            succeeded=True,
        )
        print(scene_manifest.model_dump_json(indent=2))
        return 0

    if args.command == "validate":
        return _run_validate_command(args.pkg_dir)

    return 0


def _run_validate_command(pkg_dir: Path) -> int:
    """独立校验交付目录的 JSON Schema 合规性与 Gate C SHA256 一致性。"""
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
