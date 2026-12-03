"""
模块名称：src/simdeliver/harbor/exporter.py

功能概述：
    - Harbor 针对性输出管道（Outbound Pipeline）：从版本化总仓一键组装面向不同大模型厂商团队的「长程综合大题」包
    - 覆盖三类核心大题：`ASSET_REPAIR`（单品/铰链全栈物理修复）、`SCENE_SYNTHESIS`（多单品候选池约束场景合成）
      与 `ARTICULATED_MANIPULATION`（可动家具行程交互）
    - 强制执行「发包前 Oracle 双盲预检（`solve=1.0` 且 `raw<1.0`）」与「角色化客户独占锁（Exclusivity）防撞题拦截」，
      可选随包附带 CAS 中已验证的黄金 SFT 示范轨迹，并统一记入 `samples_catalog` 与 `delivery_records`

对外接口清单 (Public Interfaces)：
    - Class `ExclusivityConflictError`: 客户评测/训练独占锁撞题冲突异常
    - Class `HarborExportResult`: Harbor 大题包导出、双盲预检与交付台账登记结果
    - Func  `check_exclusivity_conflict(...) -> None`: 校验目标大题或 `RAW_TARGET` 核心资产是否存在跨客户独占冲突
    - Func  `export_harbor_repair_task(...) -> HarborExportResult`: 构造并导出单品/铰链修复或操作 Harbor 大题包
    - Func  `export_harbor_scene_task(...) -> HarborExportResult`: 构造并导出多资产组合空间场景合成 Harbor 大题包
    - Func  `list_harbor_profiles() -> list[dict[str, Any]]`: 列出 `configs/harbor_profiles/` 下全部客户模板

独立运行方式 (Standalone Execution)：
    纯库模块，通过 import 调用；命令行可通过 `simdeliver export-harbor` 触发。
"""

from __future__ import annotations

import json
import logging
import shutil
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import select

from simdeliver.config import get_settings
from simdeliver.harbor.models import (
    BenchmarkSummary,
    DifficultyTier,
    ExclusivityScope,
    HarborAssetRole,
    HarborRubricConfig,
    HarborTaskAssetLink,
    HarborTaskRecord,
    MutationRecipe,
    RewardMode,
    TaskArchetype,
    VerifierRewardPayload,
    default_repair_rubric,
    default_scene_rubric,
)
from simdeliver.harbor.mutator import build_mutation_recipe, mutate_clean_package
from simdeliver.harbor.verifier_cli import evaluate_workspace
from simdeliver.models.asset_version import DeliveryRecord, SampleCatalogEntry
from simdeliver.models.common import StrictModel
from simdeliver.models.scene_manifest import ScenePlacement, SceneSpec
from simdeliver.packager.slicer import build_deterministic_tar_gz
from simdeliver.scene.assembler import assemble_scene_from_yaml
from simdeliver.warehouse.orm import (
    AssetVersionORM,
    DeliveryRecordORM,
    HarborRolloutRunORM,
    HarborTaskAssetORM,
    HarborTaskORM,
    SampleCatalogORM,
)
from simdeliver.warehouse.service import WarehouseService

__all__ = [
    "ExclusivityConflictError",
    "HarborExportResult",
    "check_exclusivity_conflict",
    "export_harbor_repair_task",
    "export_harbor_scene_task",
    "list_harbor_profiles",
]

logger = logging.getLogger(__name__)

DEFAULT_SANDBOX_BASE_IMAGE = "genux/simdeliver-sandbox-base:v1"
DEFAULT_AGENT_TIMEOUT_SEC = 900
DEFAULT_VERIFIER_TIMEOUT_SEC = 180


class ExclusivityConflictError(ValueError):
    """当请求的 Harbor 大题或其核心 `RAW_TARGET` 资产已被其他模型厂商独占锁定时抛出。"""


class HarborExportResult(StrictModel):
    """Harbor 大题包构建、Oracle 预检与交付台账写入结果汇总。"""

    task: HarborTaskRecord
    sample: SampleCatalogEntry
    delivery: DeliveryRecord | None = None
    archive_path: str
    task_dir_preview: str | None = None
    oracle_preflight_passed: bool
    negative_preflight_score: float
    oracle_preflight_score: float
    bundled_trajectory_count: int = 0
    warnings: list[str] = []


def list_harbor_profiles() -> list[dict[str, Any]]:
    """加载 `configs/harbor_profiles/` 下所有面向模型厂商不同部门的 Harbor 模板配置。"""
    profiles_dir = get_settings().configs_dir / "harbor_profiles"
    if not profiles_dir.is_dir():
        return []
    items: list[dict[str, Any]] = []
    for path in sorted(profiles_dir.glob("*.yaml")):
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if "profile_id" in raw:
            items.append(raw)
    return items


def check_exclusivity_conflict(
    warehouse: WarehouseService,
    task_id: str,
    raw_target_version_ids: list[uuid.UUID],
    client_name: str | None,
    requested_scope: ExclusivityScope = "PUBLIC_POC",
) -> None:
    """在数据库层校验客户独占锁冲突（锁定 `task_id` 与 `RAW_TARGET`，放行通用 `SCENE_CATALOG` 道具）。

    商务防撞题依据：
        1. 若某题目或 `RAW_TARGET` 核心考题资产已被客户 A 以 `EXCLUSIVE_EVAL` 或 `EXCLUSIVE_TRAIN` 锁定且未过期，
           严禁再交付给客户 B；
        2. 若本次客户 B 要求签署 `EXCLUSIVE_EVAL`（独占评测集），而该题此前已被交付给其他客户，同样拦截预警。
    """
    if not client_name:
        return

    now = datetime.now(timezone.utc)
    norm_client = client_name.strip().lower()

    with warehouse.session_factory() as session:
        stmt = (
            select(DeliveryRecordORM, SampleCatalogORM)
            .join(SampleCatalogORM, DeliveryRecordORM.sample_id == SampleCatalogORM.sample_id)
            .where(SampleCatalogORM.sample_type == "HARBOR_TASK_PACK")
        )
        rows = session.execute(stmt).all()

        # 查找所有与当前 raw_target_version_ids 共享核心考题件的历史 task_id 集合
        overlapping_tasks: set[str] = {task_id}
        if raw_target_version_ids:
            linked_task_ids = session.execute(
                select(HarborTaskAssetORM.task_id).where(
                    HarborTaskAssetORM.asset_version_id.in_(raw_target_version_ids),
                    HarborTaskAssetORM.asset_role == "RAW_TARGET",
                )
            ).scalars()
            overlapping_tasks.update(linked_task_ids)

        for dlv, smp in rows:
            other_client = dlv.client_name.strip().lower()
            if other_client == norm_client:
                continue
            if smp.harbor_task_id not in overlapping_tasks:
                continue

            # 检查历史独占是否仍在有效期内（SQLite 取出的 naive datetime 统一补齐 UTC 时区比较）
            exp = dlv.exclusive_until
            if exp is not None and exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)
            still_active = exp is None or exp > now

            if dlv.exclusivity_scope in {"EXCLUSIVE_EVAL", "EXCLUSIVE_TRAIN"} and still_active:
                raise ExclusivityConflictError(
                    f"防撞题独占拦截：任务/核心资产 '{smp.harbor_task_id}' 已被客户 '{dlv.client_name}' "
                    f"锁定为 {dlv.exclusivity_scope}（单号 {dlv.delivery_id}），禁止切给 '{client_name}'。"
                )
            if requested_scope in {"EXCLUSIVE_EVAL", "EXCLUSIVE_TRAIN"}:
                raise ExclusivityConflictError(
                    f"防撞题独占拦截：任务/核心资产 '{smp.harbor_task_id}' 此前已交付给客户 '{dlv.client_name}' "
                    f"（单号 {dlv.delivery_id}），无法再向 '{client_name}' 承诺 {requested_scope} 独占。"
                )


def export_harbor_repair_task(
    warehouse: WarehouseService,
    asset_id: str,
    semver: str,
    difficulty: DifficultyTier = "MEDIUM",
    reward_mode: RewardMode = "dense",
    archetype: TaskArchetype = "ASSET_REPAIR",
    seed: int = 42,
    client_name: str | None = None,
    purpose: str = "模型厂商 Harbor 沙箱打样",
    exclusivity_scope: ExclusivityScope = "PUBLIC_POC",
    exclusive_until: datetime | None = None,
    include_trajectories: bool = False,
    run_preflight: bool = True,
    output_dir: Path | None = None,
    keep_unpacked_dir: Path | None = None,
    notes: str = "",
) -> HarborExportResult:
    """从总仓干净资产逆向构造病灶（或提取修前粗模），导出符合 Harbor 规范的修复/交互大题包。"""
    settings = get_settings()
    deliveries_root = (output_dir or settings.deliveries_dir).resolve()
    deliveries_root.mkdir(parents=True, exist_ok=True)
    task_id = f"hb_{archetype.lower()}_{asset_id}_v{semver.replace('.', '_')}_{difficulty.lower()}_s{seed}"

    with tempfile.TemporaryDirectory(prefix="simdeliver_hb_repair_") as tmp:
        tmp_root = Path(tmp)
        clean_dir = tmp_root / "clean_oracle"
        ver_row, manifest, _ = warehouse.materialize_version(asset_id, semver, clean_dir)
        if ver_row.lifecycle_status in {"DEPRECATED", "STAGED"}:
            raise ValueError(f"仅允许从 VERIFIED 或 PUBLISHED 资产构造 Harbor 大题，当前为 {ver_row.lifecycle_status}")

        check_exclusivity_conflict(
            warehouse=warehouse,
            task_id=task_id,
            raw_target_version_ids=[ver_row.id],
            client_name=client_name,
            requested_scope=exclusivity_scope,
        )

        is_art = manifest.metadata.is_articulated or archetype == "ARTICULATED_MANIPULATION"
        rubric = default_repair_rubric(is_articulated=is_art).model_copy(
            update={
                "archetype": archetype,
                "reward_mode": reward_mode,
                "max_faces_budget": max(15000, manifest.metadata.visual_faces),
                "max_convex_hulls": max(32, manifest.metadata.collision_hulls),
            }
        )
        recipe = build_mutation_recipe(tier=difficulty, seed=seed, is_articulated=is_art)

        task_pkg_dir = tmp_root / task_id
        ws_raw_dir = task_pkg_dir / "environment" / "workspace" / "raw"
        mutate_clean_package(clean_dir, ws_raw_dir, recipe)

        # 构造 Harbor 标准五件套：task.toml, instruction.md, environment/Dockerfile, solution/solve.sh, tests/test.sh
        horizon = 30 if difficulty in {"HARD", "FRONTIER"} else (22 if difficulty == "MEDIUM" else 14)
        _write_harbor_repair_scaffold(
            task_pkg_dir=task_pkg_dir,
            clean_oracle_dir=clean_dir,
            task_id=task_id,
            asset_id=asset_id,
            difficulty=difficulty,
            horizon_steps=horizon,
            rubric=rubric,
            is_articulated=is_art,
        )

        neg_score, pos_score, preflight_ok = 0.0, 1.0, True
        if run_preflight:
            neg_payload = evaluate_workspace(ws_raw_dir, rubric=rubric, task_id=task_id)
            pos_payload = evaluate_workspace(clean_dir, rubric=rubric, task_id=task_id)
            neg_score = neg_payload.reward_scalar
            pos_score = pos_payload.reward_scalar
            preflight_ok = (not neg_payload.binary_passed) and pos_payload.binary_passed
            if not preflight_ok:
                raise RuntimeError(
                    f"Harbor 发包前 Oracle 双盲预检未通过 (task={task_id}): "
                    f"raw_passed={neg_payload.binary_passed}(score={neg_score}), "
                    f"oracle_passed={pos_payload.binary_passed}(score={pos_score}, "
                    f"failed={pos_payload.failed_milestones})"
                )

        bundled_traj = _bundle_sft_trajectories_if_requested(
            warehouse=warehouse,
            task_id=task_id,
            task_pkg_dir=task_pkg_dir,
            include_trajectories=include_trajectories,
        )

        if keep_unpacked_dir is not None:
            if keep_unpacked_dir.exists():
                shutil.rmtree(keep_unpacked_dir)
            shutil.copytree(task_pkg_dir, keep_unpacked_dir)

        tar_path = deliveries_root / f"{task_id}.tar.gz"
        tar_path, tar_sha256 = build_deterministic_tar_gz(task_pkg_dir, tar_path)
        readme_path = task_pkg_dir / "instruction.md"
        archive_uri = warehouse.store.put_artifact(f"harbor_tasks/{tar_path.name}", tar_path)
        readme_uri = warehouse.store.put_artifact(f"harbor_tasks/{task_id}_instruction.md", readme_path)

    asset_links = [
        HarborTaskAssetLink(
            task_id=task_id,
            asset_version_id=ver_row.id,
            asset_ref=f"{asset_id}@{semver}",
            asset_role="RAW_TARGET",
        ),
        HarborTaskAssetLink(
            task_id=task_id,
            asset_version_id=ver_row.id,
            asset_ref=f"{asset_id}@{semver}",
            asset_role="ORACLE_REF",
        ),
    ]
    return _persist_harbor_export_records(
        warehouse=warehouse,
        task_id=task_id,
        title=f"[{difficulty}] {asset_id} 实景扫描全栈物理修复与关节标定大题",
        archetype=archetype,
        difficulty=difficulty,
        horizon_steps=horizon,
        source_origin="MUTATED_SYNTHETIC",
        reward_mode=reward_mode,
        recipe=recipe,
        rubric=rubric,
        asset_links=asset_links,
        primary_asset_version_id=ver_row.id,
        target_faces=rubric.max_faces_budget,
        archive_uri=archive_uri,
        archive_sha256=tar_sha256,
        readme_uri=readme_uri,
        archive_path=tar_path,
        keep_unpacked_dir=keep_unpacked_dir,
        preflight_ok=preflight_ok,
        neg_score=neg_score,
        pos_score=pos_score,
        bundled_traj=bundled_traj,
        client_name=client_name,
        purpose=purpose,
        exclusivity_scope=exclusivity_scope,
        exclusive_until=exclusive_until,
        include_trajectories=include_trajectories,
        notes=notes,
    )


def export_harbor_scene_task(
    warehouse: WarehouseService,
    scene_id: str,
    required_placements: list[ScenePlacement],
    distractor_refs: list[str] | None = None,
    difficulty: DifficultyTier = "HARD",
    reward_mode: RewardMode = "dense",
    client_name: str | None = None,
    purpose: str = "世界模型/空间智能场景合成大题打样",
    exclusivity_scope: ExclusivityScope = "PUBLIC_POC",
    exclusive_until: datetime | None = None,
    include_trajectories: bool = False,
    run_preflight: bool = True,
    output_dir: Path | None = None,
    keep_unpacked_dir: Path | None = None,
    notes: str = "",
) -> HarborExportResult:
    """组装多单品候选池（含必需件与干扰件），导出面向空间智能/世界模型的语义场景合成 Harbor 大题包。"""
    if not required_placements:
        raise ValueError("多资产场景大题至少需要 1 个目标摆放资产配置。")

    settings = get_settings()
    deliveries_root = (output_dir or settings.deliveries_dir).resolve()
    deliveries_root.mkdir(parents=True, exist_ok=True)
    task_id = f"hb_scene_{scene_id}_{difficulty.lower()}"

    check_exclusivity_conflict(
        warehouse=warehouse,
        task_id=task_id,
        raw_target_version_ids=[],
        client_name=client_name,
        requested_scope=exclusivity_scope,
    )

    req_refs = [p.asset_ref for p in required_placements]
    all_refs = list(dict.fromkeys(req_refs + list(distractor_refs or [])))
    rubric = default_scene_rubric(required_assets=req_refs).model_copy(update={"reward_mode": reward_mode})

    asset_links: list[HarborTaskAssetLink] = []
    primary_ver_id: uuid.UUID | None = None

    with tempfile.TemporaryDirectory(prefix="simdeliver_hb_scene_") as tmp:
        tmp_root = Path(tmp)
        task_pkg_dir = tmp_root / task_id
        catalog_dir = task_pkg_dir / "environment" / "workspace" / "catalog"
        catalog_dir.mkdir(parents=True, exist_ok=True)

        for ref in all_refs:
            aid, ver = ref.split("@", 1)
            dest = catalog_dir / f"{aid}_v{ver}"
            ver_row, _, _ = warehouse.materialize_version(aid, ver, dest)
            if primary_ver_id is None:
                primary_ver_id = ver_row.id
            role: HarborAssetRole = "SCENE_CATALOG" if ref in req_refs else "DISTRACTOR"
            asset_links.append(
                HarborTaskAssetLink(
                    task_id=task_id,
                    asset_version_id=ver_row.id,
                    asset_ref=ref,
                    asset_role=role,
                )
            )

        oracle_spec = SceneSpec(
            scene_id=scene_id,
            description=f"Harbor multi-asset spatial synthesis task: {scene_id}",
            objects=required_placements,
        )
        oracle_yaml = tmp_root / "oracle_scene.yaml"
        oracle_yaml.write_text(
            yaml.safe_dump(oracle_spec.model_dump(mode="json"), sort_keys=False, allow_unicode=True),
            encoding="utf-8",
        )
        oracle_out_dir = tmp_root / "oracle_scene_out"
        assemble_scene_from_yaml(oracle_yaml, oracle_out_dir, warehouse=warehouse)

        _write_harbor_scene_scaffold(
            task_pkg_dir=task_pkg_dir,
            oracle_out_dir=oracle_out_dir,
            task_id=task_id,
            scene_id=scene_id,
            required_placements=required_placements,
            all_catalog_refs=all_refs,
            rubric=rubric,
        )

        neg_score, pos_score, preflight_ok = 0.0, 1.0, True
        if run_preflight:
            empty_out = tmp_root / "empty_scene_out"
            empty_out.mkdir(parents=True, exist_ok=True)
            neg_payload = evaluate_workspace(empty_out, rubric=rubric, task_id=task_id)
            pos_payload = evaluate_workspace(oracle_out_dir, rubric=rubric, task_id=task_id)
            neg_score = neg_payload.reward_scalar
            pos_score = pos_payload.reward_scalar
            preflight_ok = (not neg_payload.binary_passed) and pos_payload.binary_passed
            if not preflight_ok:
                raise RuntimeError(
                    f"场景大题 Oracle 双盲预检失败 (task={task_id}): "
                    f"empty_passed={neg_payload.binary_passed}, oracle_passed={pos_payload.binary_passed} "
                    f"(failed={pos_payload.failed_milestones})"
                )

        bundled_traj = _bundle_sft_trajectories_if_requested(
            warehouse=warehouse,
            task_id=task_id,
            task_pkg_dir=task_pkg_dir,
            include_trajectories=include_trajectories,
        )

        if keep_unpacked_dir is not None:
            if keep_unpacked_dir.exists():
                shutil.rmtree(keep_unpacked_dir)
            shutil.copytree(task_pkg_dir, keep_unpacked_dir)

        tar_path = deliveries_root / f"{task_id}.tar.gz"
        tar_path, tar_sha256 = build_deterministic_tar_gz(task_pkg_dir, tar_path)
        readme_path = task_pkg_dir / "instruction.md"
        archive_uri = warehouse.store.put_artifact(f"harbor_tasks/{tar_path.name}", tar_path)
        readme_uri = warehouse.store.put_artifact(f"harbor_tasks/{task_id}_instruction.md", readme_path)

    return _persist_harbor_export_records(
        warehouse=warehouse,
        task_id=task_id,
        title=f"[{difficulty}] 多资产空间约束语义场景合成大题 ({scene_id}, {len(all_refs)} 候选单品)",
        archetype="SCENE_SYNTHESIS",
        difficulty=difficulty,
        horizon_steps=24,
        source_origin="COMPOSITE_CURATED",
        reward_mode=reward_mode,
        recipe=None,
        rubric=rubric,
        asset_links=asset_links,
        primary_asset_version_id=primary_ver_id,
        target_faces=rubric.max_faces_budget,
        archive_uri=archive_uri,
        archive_sha256=tar_sha256,
        readme_uri=readme_uri,
        archive_path=tar_path,
        keep_unpacked_dir=keep_unpacked_dir,
        preflight_ok=preflight_ok,
        neg_score=neg_score,
        pos_score=pos_score,
        bundled_traj=bundled_traj,
        client_name=client_name,
        purpose=purpose,
        exclusivity_scope=exclusivity_scope,
        exclusive_until=exclusive_until,
        include_trajectories=include_trajectories,
        notes=notes,
    )


def _write_harbor_repair_scaffold(
    task_pkg_dir: Path,
    clean_oracle_dir: Path,
    task_id: str,
    asset_id: str,
    difficulty: DifficultyTier,
    horizon_steps: int,
    rubric: HarborRubricConfig,
    is_articulated: bool,
) -> None:
    """生成符合 Harbor 官方规范的单品/铰链大题五件套目录结构。"""
    env_dir = task_pkg_dir / "environment"
    sol_dir = task_pkg_dir / "solution"
    tests_dir = task_pkg_dir / "tests"
    env_dir.mkdir(parents=True, exist_ok=True)
    sol_dir.mkdir(parents=True, exist_ok=True)
    tests_dir.mkdir(parents=True, exist_ok=True)

    task_toml = (
        f'version = "1.0"\n\n'
        f"[metadata]\n"
        f'task_id = "{task_id}"\n'
        f'archetype = "{rubric.archetype}"\n'
        f'difficulty = "{difficulty}"\n'
        f"expected_horizon_steps = {horizon_steps}\n\n"
        f"[agent]\n"
        f"timeout_sec = {DEFAULT_AGENT_TIMEOUT_SEC}\n\n"
        f"[verifier]\n"
        f"timeout_sec = {DEFAULT_VERIFIER_TIMEOUT_SEC}\n\n"
        f"[environment]\n"
        f'base_image = "{DEFAULT_SANDBOX_BASE_IMAGE}"\n'
        f"cpus = 4\n"
        f"memory_mb = 8192\n"
        f"allow_internet = false\n"
    )
    (task_pkg_dir / "task.toml").write_text(task_toml, encoding="utf-8")

    art_clause = (
        "- **关节运动学要求**：该资产含活动铰链/抽屉部件，必须保证 MJCF 中执行器驱动 500 步能完成有效开合行程且不自碰撞卡死。\n"
        if is_articulated
        else "- **凹腔碰撞保真**：若网格包含杯腔/容器凹口，严禁使用单个封口凸包，必须使用 CoACD 凸分解保留凹腔。\n"
    )
    instruction = (
        f"# Harbor 3D 物理工程综合大题：`{task_id}`\n\n"
        f"## 任务背景与目标\n"
        f"工作区 `/workspace/raw` 下存放了一份存在多处工程缺陷的原始三维资产（`{asset_id}`）。\n"
        f"请在断网终端环境中自主探查其网格拓扑、尺度轴向、贴图引用与物理配置，完成全链路清洗修复，"
        f"并将最终 Sim-Ready 标准化产物输出至 `/workspace/output`。\n\n"
        f"## 验收硬性约束（由外部独立物理 Verifier 实测判分）\n"
        f"- **尺度与坐标系**：统一转换为 `Z-up` 右手系、单位 `meter`（米），切除底面离群噪点并使模型底面贴合 `Z = 0`（容差 `±0.015m`）；\n"
        f"- **跨平台兼容**：修复所有 Linux 大小写敏感贴图/网格路径断链，禁止残留宿主机绝对路径，总面数 `<= {rubric.max_faces_budget}`；\n"
        f"{art_clause}"
        f"- **物理沉降稳定**：输出可被无头 MuJoCo 直接加载的 `/workspace/output/mjcf/scene.xml` 与 `/workspace/output/usd/`，"
        f"500 步重力沉降无 `NaN`、无速度爆炸（`< 5.0 m/s`）、无穿地掉落（`min_z >= {rubric.min_ground_z_m}m`）。\n"
    )
    (task_pkg_dir / "instruction.md").write_text(instruction, encoding="utf-8")

    dockerfile = (
        f"FROM {DEFAULT_SANDBOX_BASE_IMAGE}\n"
        f"WORKDIR /workspace\n"
        f"COPY workspace/ /workspace/\n"
        f"RUN mkdir -p /workspace/output /logs/agent /logs/verifier\n"
    )
    (env_dir / "Dockerfile").write_text(dockerfile, encoding="utf-8")

    # 在 solution/ 中封存 Oracle 参考包与可执行 solve.sh（Harbor 仅在 CI 预检时挂载 solution/，Agent 运行期不可见）
    oracle_payload_dir = sol_dir / "oracle_package"
    shutil.copytree(clean_oracle_dir, oracle_payload_dir)
    solve_sh = (
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        'SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"\n'
        'OUT_DIR="${HARBOR_OUTPUT_DIR:-/workspace/output}"\n'
        'rm -rf "${OUT_DIR}" && mkdir -p "${OUT_DIR}"\n'
        'cp -R "${SCRIPT_DIR}/oracle_package/." "${OUT_DIR}/"\n'
    )
    solve_path = sol_dir / "solve.sh"
    solve_path.write_text(solve_sh, encoding="utf-8")
    solve_path.chmod(0o755)

    (tests_dir / "rubric.json").write_text(rubric.model_dump_json(indent=2), encoding="utf-8")
    test_sh = (
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        'SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"\n'
        'OUT_DIR="${HARBOR_OUTPUT_DIR:-/workspace/output}"\n'
        'LOGS_DIR="${HARBOR_VERIFIER_LOGS_DIR:-/logs/verifier}"\n'
        "mkdir -p \"${LOGS_DIR}\"\n"
        "python3 -m simdeliver.harbor.verifier_cli \\\n"
        '  --workspace "${OUT_DIR}" \\\n'
        '  --logs-dir "${LOGS_DIR}" \\\n'
        '  --rubric-json "${SCRIPT_DIR}/rubric.json" \\\n'
        f'  --task-id "{task_id}" \\\n'
        f'  --reward-mode "{rubric.reward_mode}"\n'
    )
    test_path = tests_dir / "test.sh"
    test_path.write_text(test_sh, encoding="utf-8")
    test_path.chmod(0o755)


def _write_harbor_scene_scaffold(
    task_pkg_dir: Path,
    oracle_out_dir: Path,
    task_id: str,
    scene_id: str,
    required_placements: list[ScenePlacement],
    all_catalog_refs: list[str],
    rubric: HarborRubricConfig,
) -> None:
    """生成多资产空间场景合成大题的 Harbor 标准目录（含候选资产目录、约束说明与四阶空间 Verifier）。"""
    env_dir = task_pkg_dir / "environment"
    sol_dir = task_pkg_dir / "solution"
    tests_dir = task_pkg_dir / "tests"
    env_dir.mkdir(parents=True, exist_ok=True)
    sol_dir.mkdir(parents=True, exist_ok=True)
    tests_dir.mkdir(parents=True, exist_ok=True)

    task_toml = (
        f'version = "1.0"\n\n'
        f"[metadata]\n"
        f'task_id = "{task_id}"\n'
        f'archetype = "SCENE_SYNTHESIS"\n'
        f'difficulty = "HARD"\n'
        f"expected_horizon_steps = 24\n\n"
        f"[agent]\n"
        f"timeout_sec = {DEFAULT_AGENT_TIMEOUT_SEC}\n\n"
        f"[verifier]\n"
        f"timeout_sec = {DEFAULT_VERIFIER_TIMEOUT_SEC}\n\n"
        f"[environment]\n"
        f'base_image = "{DEFAULT_SANDBOX_BASE_IMAGE}"\n'
        f"cpus = 4\n"
        f"memory_mb = 8192\n"
        f"allow_internet = false\n"
    )
    (task_pkg_dir / "task.toml").write_text(task_toml, encoding="utf-8")

    req_bullets = "\n".join(
        f"- 必需实例 `{p.instance_id}`：引用资产 `{p.asset_ref}`，语义类别 `{p.semantic_class}`"
        for p in required_placements
    )
    instruction = (
        f"# Harbor 空间智能场景合成大题：`{task_id}`\n\n"
        f"## 任务目标\n"
        f"`/workspace/catalog/` 下提供了 {len(all_catalog_refs)} 个候选三维单品资产（含干扰项）。\n"
        f"请筛选必需单品并在 `/workspace/output` 下合成多物体语义场景（需包含 `scene.usda`、`scene.xml` 与 `scene_manifest.json`）：\n"
        f"{req_bullets}\n\n"
        f"## 物理排障验收要求\n"
        f"1. 所有必需资产齐全，坐标系严格为 `Z-up`（单位 `meter`）；\n"
        f"2. 物体间初始接触零非法穿模（`min_contact_dist >= -0.015m`）；\n"
        f"3. 在无头 MuJoCo 中执行 500 步重力释放后，所有物体最大位移 `<= {rubric.max_settle_displacement_m}m`（严禁悬空跌落或倾覆）。\n"
    )
    (task_pkg_dir / "instruction.md").write_text(instruction, encoding="utf-8")

    (env_dir / "Dockerfile").write_text(
        f"FROM {DEFAULT_SANDBOX_BASE_IMAGE}\nWORKDIR /workspace\nCOPY workspace/ /workspace/\n"
        "RUN mkdir -p /workspace/output /logs/agent /logs/verifier\n",
        encoding="utf-8",
    )

    shutil.copytree(oracle_out_dir, sol_dir / "oracle_scene")
    solve_path = sol_dir / "solve.sh"
    solve_path.write_text(
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        'SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"\n'
        'OUT_DIR="${HARBOR_OUTPUT_DIR:-/workspace/output}"\n'
        'rm -rf "${OUT_DIR}" && mkdir -p "${OUT_DIR}"\n'
        'cp -R "${SCRIPT_DIR}/oracle_scene/." "${OUT_DIR}/"\n',
        encoding="utf-8",
    )
    solve_path.chmod(0o755)

    (tests_dir / "rubric.json").write_text(rubric.model_dump_json(indent=2), encoding="utf-8")
    test_path = tests_dir / "test.sh"
    test_path.write_text(
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        'SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"\n'
        'OUT_DIR="${HARBOR_OUTPUT_DIR:-/workspace/output}"\n'
        'LOGS_DIR="${HARBOR_VERIFIER_LOGS_DIR:-/logs/verifier}"\n'
        'mkdir -p "${LOGS_DIR}"\n'
        "python3 -m simdeliver.harbor.verifier_cli \\\n"
        '  --workspace "${OUT_DIR}" \\\n'
        '  --logs-dir "${LOGS_DIR}" \\\n'
        '  --rubric-json "${SCRIPT_DIR}/rubric.json" \\\n'
        f'  --archetype "SCENE_SYNTHESIS" \\\n'
        f'  --task-id "{task_id}" \\\n'
        f'  --reward-mode "{rubric.reward_mode}"\n',
        encoding="utf-8",
    )
    test_path.chmod(0o755)


def _bundle_sft_trajectories_if_requested(
    warehouse: WarehouseService,
    task_id: str,
    task_pkg_dir: Path,
    include_trajectories: bool,
) -> int:
    """若客户订单包含黄金 SFT 示范轨迹，从 CAS 物化该大题下已验证通过的 ATIF 轨迹随包交付。"""
    if not include_trajectories:
        return 0

    traj_hashes: list[str] = []
    with warehouse.session_factory() as session:
        task_row = session.get(HarborTaskORM, task_id)
        if task_row is not None and task_row.sft_trajectory_hashes:
            traj_hashes = list(task_row.sft_trajectory_hashes)

    if not traj_hashes:
        return 0

    traj_dir = task_pkg_dir / "sft_trajectories"
    traj_dir.mkdir(parents=True, exist_ok=True)
    count = 0
    for idx, sha in enumerate(traj_hashes):
        if warehouse.store.has_blob(sha):
            (traj_dir / f"golden_traj_{idx:03d}_{sha[:10]}.atif.jsonl").write_bytes(
                warehouse.store.get_blob(sha)
            )
            count += 1
    return count


def _persist_harbor_export_records(
    warehouse: WarehouseService,
    task_id: str,
    title: str,
    archetype: TaskArchetype,
    difficulty: DifficultyTier,
    horizon_steps: int,
    source_origin: str,
    reward_mode: RewardMode,
    recipe: MutationRecipe | None,
    rubric: HarborRubricConfig,
    asset_links: list[HarborTaskAssetLink],
    primary_asset_version_id: uuid.UUID | None,
    target_faces: int,
    archive_uri: str,
    archive_sha256: str,
    readme_uri: str,
    archive_path: Path,
    keep_unpacked_dir: Path | None,
    preflight_ok: bool,
    neg_score: float,
    pos_score: float,
    bundled_traj: int,
    client_name: str | None,
    purpose: str,
    exclusivity_scope: ExclusivityScope,
    exclusive_until: datetime | None,
    include_trajectories: bool,
    notes: str,
) -> HarborExportResult:
    """在单一数据库事务中幂等更新 `harbor_tasks`、`harbor_task_assets`、`samples_catalog` 与 `delivery_records`。"""
    now = datetime.now(timezone.utc)
    ts_tag = now.strftime("%Y%m%d%H%M%S")
    short_id = uuid.uuid4().hex[:6]
    sample_id = f"smp_{task_id}_{ts_tag}_{short_id}"
    profile_tag = f"harbor_{archetype.lower()}_{reward_mode}"

    delivery_model: DeliveryRecord | None = None
    existing_traj_hashes: list[str] = []
    bench = BenchmarkSummary(oracle_verified=preflight_ok)

    with warehouse.session_factory() as session:
        with session.begin():
            task_orm = session.get(HarborTaskORM, task_id)
            if task_orm is None:
                task_orm = HarborTaskORM(
                    task_id=task_id,
                    semver="1.0.0",
                    title=title,
                    task_archetype=archetype,
                    difficulty_tier=difficulty,
                    target_horizon_steps=horizon_steps,
                    source_origin=source_origin,
                    reward_mode_default=reward_mode,
                    mutation_recipe_json=recipe.model_dump(mode="json") if recipe else None,
                    rubric_config_json=rubric.model_dump(mode="json"),
                    oracle_verified=preflight_ok,
                    benchmark_summary_json=bench.model_dump(mode="json"),
                    sft_trajectory_hashes=[],
                    task_snapshot_uri=archive_uri,
                    created_at=now,
                )
                session.add(task_orm)
                session.flush()
                for link in asset_links:
                    session.add(
                        HarborTaskAssetORM(
                            id=uuid.uuid4(),
                            task_id=task_id,
                            asset_version_id=link.asset_version_id,
                            asset_ref=link.asset_ref,
                            asset_role=link.asset_role,
                        )
                    )
            else:
                task_orm.oracle_verified = task_orm.oracle_verified or preflight_ok
                task_orm.task_snapshot_uri = archive_uri
                existing_traj_hashes = list(task_orm.sft_trajectory_hashes or [])
                if task_orm.benchmark_summary_json:
                    bench = BenchmarkSummary.model_validate(task_orm.benchmark_summary_json)

            if preflight_ok:
                session.add(
                    HarborRolloutRunORM(
                        run_id=f"run_oracle_{ts_tag}_{short_id}",
                        task_id=task_id,
                        run_purpose="ORACLE_PREFLIGHT",
                        agent_id="simdeliver_oracle",
                        model_name="deterministic_pipeline",
                        reward_scalar=pos_score,
                        passed=True,
                        interaction_steps=1,
                        milestone_scores_json={"negative_raw_score": neg_score, "oracle_score": pos_score},
                        created_at=now,
                    )
                )

            sample_orm = SampleCatalogORM(
                sample_id=sample_id,
                asset_version_id=primary_asset_version_id,
                harbor_task_id=task_id,
                sample_type="HARBOR_TASK_PACK",
                client_profile=profile_tag,
                target_faces=target_faces,
                archive_uri=archive_uri,
                archive_sha256=archive_sha256,
                delivery_readme_uri=readme_uri,
                created_at=now,
            )
            session.add(sample_orm)

            if client_name:
                delivery_id = f"dlv_hb_{ts_tag}_{short_id}"
                session.add(
                    DeliveryRecordORM(
                        delivery_id=delivery_id,
                        sample_id=sample_id,
                        client_name=client_name,
                        purpose=purpose,
                        exclusivity_scope=exclusivity_scope,
                        exclusive_until=exclusive_until,
                        include_trajectories=include_trajectories,
                        doc_gate_verified=preflight_ok,
                        notes=notes,
                        delivered_at=now,
                    )
                )
                delivery_model = DeliveryRecord(
                    delivery_id=delivery_id,
                    sample_id=sample_id,
                    client_name=client_name,
                    purpose=purpose,
                    exclusivity_scope=exclusivity_scope,
                    exclusive_until=exclusive_until,
                    include_trajectories=include_trajectories,
                    doc_gate_verified=preflight_ok,
                    notes=notes,
                    delivered_at=now,
                )

    task_model = HarborTaskRecord(
        task_id=task_id,
        semver="1.0.0",
        title=title,
        task_archetype=archetype,
        difficulty_tier=difficulty,
        target_horizon_steps=horizon_steps,
        source_origin=source_origin,  # type: ignore[arg-type]
        reward_mode_default=reward_mode,
        mutation_recipe=recipe,
        rubric_config=rubric,
        oracle_verified=preflight_ok,
        benchmark_summary=bench,
        task_snapshot_uri=archive_uri,
        sft_trajectory_hashes=existing_traj_hashes,
        asset_links=asset_links,
        created_at=now,
    )
    sample_model = SampleCatalogEntry(
        sample_id=sample_id,
        asset_version_id=primary_asset_version_id,
        harbor_task_id=task_id,
        sample_type="HARBOR_TASK_PACK",
        client_profile=profile_tag,
        target_faces=target_faces,
        archive_uri=archive_uri,
        archive_sha256=archive_sha256,
        delivery_readme_uri=readme_uri,
        created_at=now,
    )
    return HarborExportResult(
        task=task_model,
        sample=sample_model,
        delivery=delivery_model,
        archive_path=str(archive_path),
        task_dir_preview=str(keep_unpacked_dir) if keep_unpacked_dir else None,
        oracle_preflight_passed=preflight_ok,
        negative_preflight_score=neg_score,
        oracle_preflight_score=pos_score,
        bundled_trajectory_count=bundled_traj,
    )
