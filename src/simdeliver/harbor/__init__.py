"""
模块名称：src/simdeliver/harbor/__init__.py

功能概述：
    - SimDeliver × Harbor Framework 集成子包入口（覆盖「针对性输出管道 Outbound」与「异步回流管道 Inbound」）
    - 统一暴露大题契约、脱库物理 Verifier、可控缺陷逆向注入器、防撞题大题包切片器及异常件/轨迹回流器

对外接口清单 (Public Interfaces)：
    - Class `HarborExportResult` / `ExclusivityConflictError`: 大题包导出与独占锁异常
    - Class `HarborInboundSummary`: 试跑评分与 SFT 轨迹回流汇总
    - Func  `evaluate_workspace` / `write_harbor_reward_files`: 脱库独立物理判分
    - Func  `build_mutation_recipe` / `mutate_clean_package`: 逆向可控病灶裂变
    - Func  `export_harbor_repair_task` / `export_harbor_scene_task` / `list_harbor_profiles`: 大题输出管道
    - Func  `export_failed_asset_to_harbor_task` / `ingest_harbor_rollout_runs` / `list_harbor_tasks`: 回流管道

独立运行方式 (Standalone Execution)：
    纯库模块，通过 import 调用；脱库判分入口支持 `python -m simdeliver.harbor.verifier_cli`。
"""

from __future__ import annotations

from simdeliver.harbor.exporter import (
    ExclusivityConflictError,
    HarborExportResult,
    check_exclusivity_conflict,
    export_harbor_repair_task,
    export_harbor_scene_task,
    list_harbor_profiles,
)
from simdeliver.harbor.ingestor import (
    HarborInboundSummary,
    export_failed_asset_to_harbor_task,
    ingest_harbor_rollout_runs,
    list_harbor_tasks,
)
from simdeliver.harbor.models import (
    BenchmarkSummary,
    DifficultyTier,
    ExclusivityScope,
    HarborAssetRole,
    HarborRolloutRecord,
    HarborRubricConfig,
    HarborTaskAssetLink,
    HarborTaskRecord,
    MutationRecipe,
    RewardMode,
    RolloutPurpose,
    RubricMilestone,
    TaskArchetype,
    TaskSourceOrigin,
    VerifierRewardPayload,
    default_repair_rubric,
    default_scene_rubric,
)
from simdeliver.harbor.mutator import build_mutation_recipe, mutate_clean_package
from simdeliver.harbor.verifier_cli import evaluate_workspace, write_harbor_reward_files

__all__ = [
    "BenchmarkSummary",
    "DifficultyTier",
    "ExclusivityConflictError",
    "ExclusivityScope",
    "HarborAssetRole",
    "HarborExportResult",
    "HarborInboundSummary",
    "HarborRolloutRecord",
    "HarborRubricConfig",
    "HarborTaskAssetLink",
    "HarborTaskRecord",
    "MutationRecipe",
    "RewardMode",
    "RolloutPurpose",
    "RubricMilestone",
    "TaskArchetype",
    "TaskSourceOrigin",
    "VerifierRewardPayload",
    "build_mutation_recipe",
    "check_exclusivity_conflict",
    "default_repair_rubric",
    "default_scene_rubric",
    "evaluate_workspace",
    "export_failed_asset_to_harbor_task",
    "export_harbor_repair_task",
    "export_harbor_scene_task",
    "ingest_harbor_rollout_runs",
    "list_harbor_profiles",
    "list_harbor_tasks",
    "mutate_clean_package",
    "write_harbor_reward_files",
]
