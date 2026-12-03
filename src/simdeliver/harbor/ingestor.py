"""
模块名称：src/simdeliver/harbor/ingestor.py

功能概述：
    - Harbor 异步回流管道（Inbound Pipeline）：衔接异常件外发修模与沙箱运行结果归档
    - 支持将批处理拦截的 20% 疑难失败粗模一键封装为内部 `BATCH_FAIL_REAL` Harbor 待修大题
    - 扫描 Harbor 执行目录（`/logs/verifier`、`/logs/agent` 与修复后产物目录）：
      1. 脱敏归档成功交互轨迹（ATIF JSONL）至 CAS 去重池，沉淀高溢价 SFT 数据资产；
      2. 自动统计各模型通过率与交互步数，识别“水题”并认证高区分度 `FRONTIER` 黄金大题；
      3. 将通过物理门禁的修复后资产自动调回 `WarehouseService.ingest_package()` 验收入主仓

对外接口清单 (Public Interfaces)：
    - Class `HarborInboundSummary`: 批量回流处理汇总报告模型
    - Func  `export_failed_asset_to_harbor_task(...) -> HarborTaskRecord`: 将未过检原始资产封装为 Harbor 修复任务并落库
    - Func  `ingest_harbor_rollout_runs(...) -> HarborInboundSummary`: 扫描回流 Harbor Trial 目录（跑分 + 轨迹 + 修复件入仓）
    - Func  `list_harbor_tasks(...) -> list[dict[str, Any]]`: 查询仓库中已登记的 Harbor 大题及区分度画像

独立运行方式 (Standalone Execution)：
    纯库模块，通过 import 调用；命令行可通过 `simdeliver ingest-harbor-runs` 触发。
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import Field
from sqlalchemy import select

from simdeliver.harbor.exporter import DEFAULT_AGENT_TIMEOUT_SEC, DEFAULT_SANDBOX_BASE_IMAGE, DEFAULT_VERIFIER_TIMEOUT_SEC
from simdeliver.harbor.models import (
    MAX_FRONTIER_PASS_RATE,
    MIN_FRONTIER_HORIZON_STEPS,
    MIN_FRONTIER_PASS_RATE,
    BenchmarkSummary,
    HarborAssetRole,
    HarborRolloutRecord,
    HarborTaskAssetLink,
    HarborTaskRecord,
    RolloutPurpose,
    default_repair_rubric,
)
from simdeliver.models.common import StrictModel
from simdeliver.warehouse.orm import HarborRolloutRunORM, HarborTaskAssetORM, HarborTaskORM
from simdeliver.warehouse.service import WarehouseService
from simdeliver.warehouse.storage import compute_sha256_bytes

__all__ = [
    "HarborInboundSummary",
    "export_failed_asset_to_harbor_task",
    "ingest_harbor_rollout_runs",
    "list_harbor_tasks",
]

logger = logging.getLogger(__name__)

# 轨迹入库前脱敏正则：擦除常见模型 API Key，防止内部修模日志外售时泄露密钥
_SECRET_TOKEN_RE = re.compile(r"(sk-[A-Za-z0-9_\-]{16,}|AIza[0-9A-Za-z_\-]{20,})")


class HarborInboundSummary(StrictModel):
    """Harbor 沙箱结果与轨迹批量回流汇总契约。"""

    scanned_trials: int = Field(default=0, ge=0)
    recorded_runs: int = Field(default=0, ge=0)
    archived_trajectories: int = Field(default=0, ge=0)
    reingested_assets: list[str] = Field(default_factory=list)
    frontier_certified_tasks: list[str] = Field(default_factory=list)
    too_easy_flagged_tasks: list[str] = Field(default_factory=list)
    runs: list[HarborRolloutRecord] = Field(default_factory=list)


def export_failed_asset_to_harbor_task(
    warehouse: WarehouseService,
    asset_id: str,
    raw_input_path: Path,
    output_tasks_root: Path,
    blocking_codes: list[str] | None = None,
    error_hint: str | None = None,
    is_articulated: bool = False,
) -> HarborTaskRecord:
    """将批处理未通过门禁的真实疑难粗模封装为内部 Harbor 待修任务并注册入库。

    Args:
        warehouse: 引擎二版本仓库实例。
        asset_id: 失败资产标识。
        raw_input_path: 原始粗模单文件或装配体目录。
        output_tasks_root: 生成 Harbor 任务目录的根路径。
        blocking_codes: 引擎一已探测到的门禁阻塞缺陷码列表。
        error_hint: 可选异常报错上下文。
        is_articulated: 是否包含可动关节。

    Returns:
        HarborTaskRecord: 已登记入 `harbor_tasks` 表的原生难题记录。
    """
    src = raw_input_path.resolve()
    if not src.exists():
        raise FileNotFoundError(f"未找到待转换的失败粗模输入: {src}")

    task_id = f"hb_fail_repair_{asset_id}"
    task_dir = output_tasks_root.resolve() / task_id
    if task_dir.exists():
        shutil.rmtree(task_dir)

    ws_raw = task_dir / "environment" / "workspace" / "raw"
    ws_raw.mkdir(parents=True, exist_ok=True)
    if src.is_dir():
        shutil.copytree(src, ws_raw, dirs_exist_ok=True)
    else:
        shutil.copy2(src, ws_raw / src.name)

    rubric = default_repair_rubric(is_articulated=is_articulated)
    codes_str = ", ".join(blocking_codes or ["UNCLASSIFIED_RAW_DEFECT"])

    (task_dir / "task.toml").write_text(
        f'version = "1.0"\n\n[metadata]\ntask_id = "{task_id}"\narchetype = "ASSET_REPAIR"\n'
        f'difficulty = "HARD"\nexpected_horizon_steps = 25\n\n[agent]\ntimeout_sec = {DEFAULT_AGENT_TIMEOUT_SEC}\n\n'
        f"[verifier]\ntimeout_sec = {DEFAULT_VERIFIER_TIMEOUT_SEC}\n\n[environment]\n"
        f'base_image = "{DEFAULT_SANDBOX_BASE_IMAGE}"\ncpus = 4\nmemory_mb = 8192\nallow_internet = false\n',
        encoding="utf-8",
    )

    hint_line = f"\n- **产线初筛拦截信息**：`{error_hint}`\n" if error_hint else ""
    (task_dir / "instruction.md").write_text(
        f"# Harbor 真实产线疑难件自愈任务：`{task_id}`\n\n"
        f"`/workspace/raw` 下存放了确定性流水线未能自动修通的真实上游资产 `{asset_id}`。\n"
        f"- **已识别阻塞缺陷码**：`{codes_str}`{hint_line}\n"
        f"请结合 Blender (`bpy`)、`trimesh` 与无头 `MuJoCo` 排查几何、贴图及碰撞问题，"
        f"将修复后可通过全套门禁的标准包输出至 `/workspace/output`（需含 `manifest.json`、`quality_report.json`、"
        f"`DELIVERY_README.md`、`mjcf/scene.xml` 与 `usd/`）。\n",
        encoding="utf-8",
    )

    (task_dir / "environment" / "Dockerfile").write_text(
        f"FROM {DEFAULT_SANDBOX_BASE_IMAGE}\nWORKDIR /workspace\nCOPY workspace/ /workspace/\n"
        "RUN mkdir -p /workspace/output /logs/agent /logs/verifier\n",
        encoding="utf-8",
    )

    tests_dir = task_dir / "tests"
    tests_dir.mkdir(parents=True, exist_ok=True)
    (tests_dir / "rubric.json").write_text(rubric.model_dump_json(indent=2), encoding="utf-8")
    test_sh = tests_dir / "test.sh"
    test_sh.write_text(
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        'SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"\n'
        'OUT_DIR="${HARBOR_OUTPUT_DIR:-/workspace/output}"\n'
        'LOGS_DIR="${HARBOR_VERIFIER_LOGS_DIR:-/logs/verifier}"\n'
        'mkdir -p "${LOGS_DIR}"\n'
        "python3 -m simdeliver.harbor.verifier_cli \\\n"
        '  --workspace "${OUT_DIR}" \\\n'
        '  --logs-dir "${LOGS_DIR}" \\\n'
        '  --rubric-json "${SCRIPT_DIR}/rubric.json" \\\n'
        f'  --task-id "{task_id}"\n',
        encoding="utf-8",
    )
    test_sh.chmod(0o755)

    now = datetime.now(timezone.utc)
    bench = BenchmarkSummary(oracle_verified=False)
    link = HarborTaskAssetLink(
        task_id=task_id,
        asset_version_id=None,
        asset_ref=f"raw:{asset_id}",
        asset_role="RAW_TARGET",
    )

    with warehouse.session_factory() as session:
        with session.begin():
            existing = session.get(HarborTaskORM, task_id)
            if existing is None:
                session.add(
                    HarborTaskORM(
                        task_id=task_id,
                        semver="1.0.0",
                        title=f"[产线疑难件] {asset_id} 异步 Agent 修复任务 ({codes_str})",
                        task_archetype="ASSET_REPAIR",
                        difficulty_tier="HARD",
                        target_horizon_steps=25,
                        source_origin="BATCH_FAIL_REAL",
                        reward_mode_default="dense",
                        mutation_recipe_json=None,
                        rubric_config_json=rubric.model_dump(mode="json"),
                        oracle_verified=False,
                        benchmark_summary_json=bench.model_dump(mode="json"),
                        sft_trajectory_hashes=[],
                        task_snapshot_uri=str(task_dir),
                        created_at=now,
                    )
                )
                session.flush()
                session.add(
                    HarborTaskAssetORM(
                        id=uuid.uuid4(),
                        task_id=task_id,
                        asset_version_id=None,
                        asset_ref=link.asset_ref,
                        asset_role=link.asset_role,
                    )
                )
            else:
                existing.task_snapshot_uri = str(task_dir)

    return HarborTaskRecord(
        task_id=task_id,
        semver="1.0.0",
        title=f"[产线疑难件] {asset_id} 异步 Agent 修复任务 ({codes_str})",
        task_archetype="ASSET_REPAIR",
        difficulty_tier="HARD",
        target_horizon_steps=25,
        source_origin="BATCH_FAIL_REAL",
        reward_mode_default="dense",
        mutation_recipe=None,
        rubric_config=rubric,
        oracle_verified=False,
        benchmark_summary=bench,
        task_snapshot_uri=str(task_dir),
        asset_links=[link],
        created_at=now,
    )


def ingest_harbor_rollout_runs(
    warehouse: WarehouseService,
    jobs_dir: Path,
    run_purpose: RolloutPurpose = "MODEL_PROFILING",
    default_agent_id: str = "harbor_cli_agent",
    default_model_name: str = "unknown_model",
    reingest_repaired_assets: bool = True,
) -> HarborInboundSummary:
    """扫描 Harbor 任务执行产物目录，回流评分画像、脱敏 SFT 轨迹及修复达标资产。

    支持两种标准目录层级：
        - 单 Trial 目录（含 `logs/verifier/reward.txt` 或 `reward.json`）
        - 多 Trial 父目录（子目录各自包含 `logs/verifier/...`）
    """
    root = jobs_dir.resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"Harbor 运行结果目录不存在: {root}")

    trial_dirs = _discover_trial_dirs(root)
    touched_tasks: set[str] = set()
    recorded: list[HarborRolloutRecord] = []
    reingested: list[str] = []
    traj_count = 0

    for t_dir in trial_dirs:
        rec, new_asset_ref = _process_single_trial_dir(
            warehouse=warehouse,
            trial_dir=t_dir,
            run_purpose=run_purpose,
            default_agent_id=default_agent_id,
            default_model_name=default_model_name,
            reingest_repaired_assets=reingest_repaired_assets,
        )
        if rec is None:
            continue
        recorded.append(rec)
        touched_tasks.add(rec.task_id)
        if rec.trajectory_sha256 is not None:
            traj_count += 1
        if new_asset_ref is not None:
            reingested.append(new_asset_ref)

    frontier_tasks: list[str] = []
    easy_tasks: list[str] = []
    for tid in sorted(touched_tasks):
        is_frontier, is_easy = _refresh_task_benchmark_summary(warehouse, tid)
        if is_frontier:
            frontier_tasks.append(tid)
        if is_easy:
            easy_tasks.append(tid)

    return HarborInboundSummary(
        scanned_trials=len(trial_dirs),
        recorded_runs=len(recorded),
        archived_trajectories=traj_count,
        reingested_assets=reingested,
        frontier_certified_tasks=frontier_tasks,
        too_easy_flagged_tasks=easy_tasks,
        runs=recorded,
    )


def list_harbor_tasks(
    warehouse: WarehouseService,
    archetype: str | None = None,
    frontier_only: bool = False,
) -> list[dict[str, Any]]:
    """查询仓库中全部已登记的 Harbor 大题、关联资产数量、SFT 轨迹数量及区分度画像。"""
    with warehouse.session_factory() as session:
        stmt = select(HarborTaskORM).order_by(HarborTaskORM.created_at.desc())
        if archetype:
            stmt = stmt.where(HarborTaskORM.task_archetype == archetype)
        tasks = list(session.execute(stmt).scalars())

        results: list[dict[str, Any]] = []
        for t in tasks:
            bench = t.benchmark_summary_json or {}
            if frontier_only and not bench.get("is_frontier_big_task", False):
                continue
            links = list(
                session.execute(
                    select(HarborTaskAssetORM).where(HarborTaskAssetORM.task_id == t.task_id)
                ).scalars()
            )
            results.append(
                {
                    "task_id": t.task_id,
                    "semver": t.semver,
                    "title": t.title,
                    "task_archetype": t.task_archetype,
                    "difficulty_tier": t.difficulty_tier,
                    "target_horizon_steps": t.target_horizon_steps,
                    "source_origin": t.source_origin,
                    "reward_mode_default": t.reward_mode_default,
                    "oracle_verified": t.oracle_verified,
                    "sft_trajectory_count": len(t.sft_trajectory_hashes or []),
                    "asset_count": len(links),
                    "assets": [{"ref": lk.asset_ref, "role": lk.asset_role} for lk in links],
                    "benchmark_summary": bench,
                    "task_snapshot_uri": t.task_snapshot_uri,
                    "created_at": t.created_at.isoformat(),
                }
            )
        return results


def _discover_trial_dirs(root: Path) -> list[Path]:
    """递归发现所有包含 `logs/verifier/reward.txt` 或 `logs/verifier/reward.json` 的 Trial 目录。"""
    found: set[Path] = set()
    for marker in ("reward.json", "reward.txt"):
        for p in root.rglob(f"logs/verifier/{marker}"):
            found.add(p.parents[2].resolve())
    return sorted(found)


def _process_single_trial_dir(
    warehouse: WarehouseService,
    trial_dir: Path,
    run_purpose: RolloutPurpose,
    default_agent_id: str,
    default_model_name: str,
    reingest_repaired_assets: bool,
) -> tuple[HarborRolloutRecord | None, str | None]:
    """解析单个 Trial 的得分、脱敏归档轨迹、可选重入库修复资产，并写入 `harbor_rollout_runs`。"""
    verifier_dir = trial_dir / "logs" / "verifier"
    reward_json_path = verifier_dir / "reward.json"
    reward_txt_path = verifier_dir / "reward.txt"

    meta_path = trial_dir / "trial_meta.json"
    meta: dict[str, Any] = {}
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            meta = {}

    milestone_data: dict[str, Any] = {}
    task_id = str(meta.get("task_id", ""))
    reward_scalar = 0.0
    passed = False

    if reward_json_path.is_file():
        raw_rj = json.loads(reward_json_path.read_text(encoding="utf-8"))
        milestone_data = raw_rj
        task_id = task_id or str(raw_rj.get("task_id", ""))
        reward_scalar = float(raw_rj.get("reward_scalar", 0.0))
        passed = bool(raw_rj.get("binary_passed", reward_scalar >= 1.0))
    elif reward_txt_path.is_file():
        val_str = reward_txt_path.read_text(encoding="utf-8").strip()
        reward_scalar = float(val_str) if val_str else 0.0
        passed = reward_scalar >= 0.9999

    if not task_id or task_id == "harbor_task":
        # 支持从标准命名目录 `<task_id>__<model>` 提取 task_id
        task_id = trial_dir.name.split("__")[0]

    agent_id = str(meta.get("agent_id", default_agent_id))
    model_name = str(meta.get("model_name", default_model_name))
    if model_name == "unknown_model" and "__" in trial_dir.name:
        model_name = trial_dir.name.split("__", 1)[1]

    traj_sha, steps = _extract_and_scrub_trajectory(warehouse, trial_dir / "logs" / "agent")
    if steps == 0 and "interaction_steps" in meta:
        steps = int(meta["interaction_steps"])

    produced_ver_id: uuid.UUID | None = None
    new_asset_ref: str | None = None
    candidate_out = trial_dir / "workspace" / "output"
    if (
        reingest_repaired_assets
        and passed
        and (candidate_out / "manifest.json").is_file()
        and (candidate_out / "quality_report.json").is_file()
    ):
        try:
            ver = warehouse.ingest_package(
                candidate_out,
                bump="patch",
                auto_publish=False,
                notes=f"Harbor 沙箱自动修复回流入库 (task={task_id}, agent={agent_id}, model={model_name})",
            )
            produced_ver_id = ver.id
            new_asset_ref = f"{ver.asset_id}@{ver.semver}"
        except Exception as exc:  # noqa: BLE001
            logger.info("跳过修复件自动重入库 (%s): %s", candidate_out, exc)

    now = datetime.now(timezone.utc)
    run_id = str(meta.get("run_id") or f"run_{task_id}_{uuid.uuid4().hex[:8]}")

    with warehouse.session_factory() as session:
        with session.begin():
            task_orm = session.get(HarborTaskORM, task_id)
            if task_orm is None:
                # 若回流的是外部直接构造的 Harbor 任务，自动补建主表记录保证外键完整
                task_orm = HarborTaskORM(
                    task_id=task_id,
                    semver="1.0.0",
                    title=f"Harbor 回流登记大题 ({task_id})",
                    task_archetype=str(milestone_data.get("archetype", "ASSET_REPAIR")),
                    difficulty_tier="HARD",
                    target_horizon_steps=max(15, steps),
                    source_origin="COMPOSITE_CURATED",
                    reward_mode_default="dense",
                    rubric_config_json=default_repair_rubric().model_dump(mode="json"),
                    oracle_verified=passed,
                    benchmark_summary_json=BenchmarkSummary().model_dump(mode="json"),
                    sft_trajectory_hashes=[],
                    task_snapshot_uri=str(trial_dir),
                    created_at=now,
                )
                session.add(task_orm)
                session.flush()

            if passed and traj_sha is not None:
                cur_hashes = list(task_orm.sft_trajectory_hashes or [])
                if traj_sha not in cur_hashes:
                    cur_hashes.append(traj_sha)
                    task_orm.sft_trajectory_hashes = cur_hashes

            existing_run = session.get(HarborRolloutRunORM, run_id)
            if existing_run is None:
                session.add(
                    HarborRolloutRunORM(
                        run_id=run_id,
                        task_id=task_id,
                        run_purpose=run_purpose,
                        agent_id=agent_id,
                        model_name=model_name,
                        reward_scalar=reward_scalar,
                        passed=passed,
                        interaction_steps=steps,
                        milestone_scores_json=milestone_data,
                        trajectory_sha256=traj_sha,
                        produced_asset_version_id=produced_ver_id,
                        created_at=now,
                    )
                )

    return (
        HarborRolloutRecord(
            run_id=run_id,
            task_id=task_id,
            run_purpose=run_purpose,
            agent_id=agent_id,
            model_name=model_name,
            reward_scalar=reward_scalar,
            passed=passed,
            interaction_steps=steps,
            milestone_scores=milestone_data,
            trajectory_sha256=traj_sha,
            produced_asset_version_id=produced_ver_id,
            created_at=now,
        ),
        new_asset_ref,
    )


def _extract_and_scrub_trajectory(
    warehouse: WarehouseService,
    agent_logs_dir: Path,
) -> tuple[str | None, int]:
    """提取 `/logs/agent/` 下的 ATIF / JSONL 轨迹，统计交互步数并脱敏存入 CAS 去重池。"""
    if not agent_logs_dir.is_dir():
        return None, 0

    candidates = sorted(agent_logs_dir.glob("*.jsonl")) + sorted(agent_logs_dir.glob("*.json"))
    if not candidates:
        return None, 0

    traj_file = candidates[0]
    raw_text = traj_file.read_text(encoding="utf-8", errors="replace")
    scrubbed_text = _SECRET_TOKEN_RE.sub("[REDACTED_API_KEY]", raw_text)

    step_count = 0
    if traj_file.suffix == ".jsonl":
        lines = [ln for ln in scrubbed_text.splitlines() if ln.strip()]
        step_count = len(lines)
    else:
        try:
            parsed = json.loads(scrubbed_text)
            if isinstance(parsed, dict) and isinstance(parsed.get("steps"), list):
                step_count = len(parsed["steps"])
            elif isinstance(parsed, list):
                step_count = len(parsed)
        except Exception:  # noqa: BLE001
            step_count = 1

    payload_bytes = scrubbed_text.encode("utf-8")
    sha = compute_sha256_bytes(payload_bytes)
    warehouse.store.put_blob(sha, payload_bytes)
    return sha, step_count


def _refresh_task_benchmark_summary(warehouse: WarehouseService, task_id: str) -> tuple[bool, bool]:
    """根据非 Oracle 试跑记录重算各模型 Pass@1、平均步数与失败集中点，拦截水题并认证 FRONTIER 大题。"""
    with warehouse.session_factory() as session:
        with session.begin():
            task_orm = session.get(HarborTaskORM, task_id)
            if task_orm is None:
                return False, False

            runs = list(
                session.execute(
                    select(HarborRolloutRunORM).where(
                        HarborRolloutRunORM.task_id == task_id,
                        HarborRolloutRunORM.run_purpose != "ORACLE_PREFLIGHT",
                    )
                ).scalars()
            )
            if not runs:
                return False, False

            by_model_total: Counter[str] = Counter()
            by_model_pass: Counter[str] = Counter()
            failure_milestones: Counter[str] = Counter()
            total_steps = 0

            for r in runs:
                by_model_total[r.model_name] += 1
                if r.passed:
                    by_model_pass[r.model_name] += 1
                total_steps += r.interaction_steps
                for fm in (r.milestone_scores_json or {}).get("failed_milestones", []):
                    failure_milestones[str(fm)] += 1

            pass_rates = {
                m: round(by_model_pass[m] / cnt, 4) for m, cnt in sorted(by_model_total.items()) if cnt > 0
            }
            mean_rate = round(sum(pass_rates.values()) / len(pass_rates), 4) if pass_rates else 0.0
            avg_steps = round(total_steps / len(runs), 2)
            top_fail = failure_milestones.most_common(1)[0][0] if failure_milestones else None

            # 水题拦截规则：主流模型平均通过率高于 80% 或平均不到 5 步即秒过
            too_easy = mean_rate > 0.80 or (0 < avg_steps < 5)
            # 黄金 FRONTIER 大题认证规则：Oracle 已验证可解 + 模型平均通过率 5%~60% + 平均步数 >= 12
            is_frontier = (
                bool(task_orm.oracle_verified)
                and (MIN_FRONTIER_PASS_RATE <= mean_rate <= MAX_FRONTIER_PASS_RATE)
                and avg_steps >= MIN_FRONTIER_HORIZON_STEPS
            )
            if is_frontier:
                task_orm.difficulty_tier = "FRONTIER"

            summary = BenchmarkSummary(
                oracle_verified=bool(task_orm.oracle_verified),
                total_trials=len(runs),
                avg_horizon_steps=avg_steps,
                model_pass_rates=pass_rates,
                mean_pass_rate=mean_rate,
                top_failure_milestone=top_fail,
                is_frontier_big_task=is_frontier,
                too_easy_warning=too_easy,
            )
            task_orm.benchmark_summary_json = summary.model_dump(mode="json")
            return is_frontier, too_easy
