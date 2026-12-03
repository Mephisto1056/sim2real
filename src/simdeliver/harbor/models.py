"""
模块名称：src/simdeliver/harbor/models.py

功能概述：
    - 定义 SimDeliver × Harbor 沙箱编排与评测集成层的核心 Pydantic V2 数据契约
    - 覆盖四类模型厂商「长程综合大题」定义、分段物理里程碑 Rubric、可控破损配方、多资产角色绑定、
      防撞题独占锁范围及沙箱执行/轨迹回流记录

对外接口清单 (Public Interfaces)：
    - Class `RubricMilestone`: 单个物理或几何判分里程碑权重与状态明细
    - Class `HarborRubricConfig`: 大题分段判分配置（支持 `dense` 连续奖励与 `binary` 评测门禁）
    - Class `MutationRecipe`: 可控逆向缺陷注入配方（尺度、轴向、贴图大小写、碰撞退化、关节轴扰动）
    - Class `BenchmarkSummary`: 主流模型试跑区分度与长程步数统计画像
    - Class `HarborTaskAssetLink`: 大题与仓库资产版本的角色化关联契约
    - Class `HarborTaskRecord`: Harbor 大题完整元数据契约（对应 `harbor_tasks`）
    - Class `VerifierRewardPayload`: 脱库独立 Verifier 写入 `/logs/verifier/reward.json` 的结构化病历单
    - Class `HarborRolloutRecord`: Harbor 沙箱运行与 ATIF 轨迹回流记录契约（对应 `harbor_rollout_runs`）
    - Func  `default_repair_rubric(is_articulated: bool = False) -> HarborRubricConfig`: 生成工程修复大题默认五阶 Rubric
    - Func  `default_scene_rubric() -> HarborRubricConfig`: 生成多资产空间场景合成大题默认四阶 Rubric

独立运行方式 (Standalone Execution)：
    纯库模块，通过 import 调用。
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import Field

from simdeliver.models.common import SemVerStr, SHA256Str, StrictModel

__all__ = [
    "TaskArchetype",
    "DifficultyTier",
    "TaskSourceOrigin",
    "RewardMode",
    "HarborAssetRole",
    "ExclusivityScope",
    "RolloutPurpose",
    "RubricMilestone",
    "HarborRubricConfig",
    "MutationRecipe",
    "BenchmarkSummary",
    "HarborTaskAssetLink",
    "HarborTaskRecord",
    "VerifierRewardPayload",
    "HarborRolloutRecord",
    "default_repair_rubric",
    "default_scene_rubric",
]

logger = logging.getLogger(__name__)

# 默认长程大题最少有效交互步数阈值（用于拦截过简单的单步“水题”）
MIN_FRONTIER_HORIZON_STEPS = 12
MAX_FRONTIER_PASS_RATE = 0.60
MIN_FRONTIER_PASS_RATE = 0.05
DEFAULT_SCENE_MAX_SETTLE_DISP_M = 0.005
DEFAULT_MIN_GROUND_Z_M = -0.02

TaskArchetype = Literal["ASSET_REPAIR", "SCENE_SYNTHESIS", "ARTICULATED_MANIPULATION"]
DifficultyTier = Literal["EASY", "MEDIUM", "HARD", "FRONTIER"]
TaskSourceOrigin = Literal["BATCH_FAIL_REAL", "MUTATED_SYNTHETIC", "COMPOSITE_CURATED"]
RewardMode = Literal["dense", "binary"]
HarborAssetRole = Literal["RAW_TARGET", "SCENE_CATALOG", "DISTRACTOR", "ORACLE_REF"]
ExclusivityScope = Literal["PUBLIC_POC", "EXCLUSIVE_EVAL", "EXCLUSIVE_TRAIN"]
RolloutPurpose = Literal[
    "ORACLE_PREFLIGHT",
    "MODEL_PROFILING",
    "INTERNAL_AUTO_REPAIR",
    "SFT_HARVEST",
]


class RubricMilestone(StrictModel):
    """大题内部单个物理或工程判分里程碑配置与结果。"""

    milestone_id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    weight: float = Field(ge=0.0, le=1.0)
    passed: bool = False
    score_ratio: float = Field(default=0.0, ge=0.0, le=1.0)
    detail: str = ""


class HarborRubricConfig(StrictModel):
    """大题分段里程碑判分规则与物理门禁阈值配置（长度单位：米 m，速度单位：m/s）。"""

    archetype: TaskArchetype
    reward_mode: RewardMode = "dense"
    max_faces_budget: int = Field(default=15000, gt=0)
    max_convex_hulls: int = Field(default=32, gt=0)
    max_volume_diff_pct: float = Field(default=8.0, ge=0.0)
    min_ground_z_m: float = Field(default=DEFAULT_MIN_GROUND_Z_M)
    max_settle_displacement_m: float = Field(default=DEFAULT_SCENE_MAX_SETTLE_DISP_M, ge=0.0)
    require_articulation_travel: bool = False
    required_catalog_assets: list[str] = Field(default_factory=list)
    milestones: list[RubricMilestone] = Field(default_factory=list)


class MutationRecipe(StrictModel):
    """针对干净母本逆向注入可控工程病灶的配方（角度单位：弧度 rad）。"""

    tier: DifficultyTier = "MEDIUM"
    seed: int = 42
    scale_factor: float = Field(default=1.0, gt=0.0, description="顶点尺度缩放倍率（如 1000.0 模拟毫米错配）。")
    rotate_x_rad: float = Field(default=0.0, description="绕 X 轴旋转弧度（如 -pi/2 模拟 Z-up 转回 Y-up）。")
    corrupt_texture_case: bool = False
    strip_convex_collisions: bool = False
    inject_ground_clutter: bool = False
    perturb_joint_axis_rad: float = Field(default=0.0, ge=0.0, description="铰链关节轴向偏移弧度。")


class BenchmarkSummary(StrictModel):
    """主流模型在该 Harbor 大题上的试跑通过率与区分度画像。"""

    oracle_verified: bool = False
    total_trials: int = Field(default=0, ge=0)
    avg_horizon_steps: float = Field(default=0.0, ge=0.0)
    model_pass_rates: dict[str, float] = Field(default_factory=dict)
    mean_pass_rate: float | None = Field(default=None, ge=0.0, le=1.0)
    top_failure_milestone: str | None = None
    is_frontier_big_task: bool = False
    too_easy_warning: bool = False


class HarborTaskAssetLink(StrictModel):
    """大题与仓库资产版本的 M:N 角色化绑定记录。"""

    task_id: str = Field(min_length=1)
    asset_version_id: UUID | None = None
    asset_ref: str = Field(min_length=1, description="资产引用标识（如 mug_demo@1.0.0 或 raw:broken_scan）。")
    asset_role: HarborAssetRole = "RAW_TARGET"


class HarborTaskRecord(StrictModel):
    """Harbor 大题主表完整业务契约。"""

    task_id: str = Field(min_length=1)
    semver: SemVerStr = "1.0.0"
    title: str = Field(min_length=1)
    task_archetype: TaskArchetype
    difficulty_tier: DifficultyTier
    target_horizon_steps: int = Field(default=20, ge=1)
    source_origin: TaskSourceOrigin
    reward_mode_default: RewardMode = "dense"
    mutation_recipe: MutationRecipe | None = None
    rubric_config: HarborRubricConfig
    oracle_verified: bool = False
    benchmark_summary: BenchmarkSummary = Field(default_factory=BenchmarkSummary)
    task_snapshot_uri: str = ""
    sft_trajectory_hashes: list[SHA256Str] = Field(default_factory=list)
    asset_links: list[HarborTaskAssetLink] = Field(default_factory=list)
    created_at: datetime


class VerifierRewardPayload(StrictModel):
    """独立 Verifier 落盘至 `/logs/verifier/reward.json` 的结构化评分与物理诊断病历单。"""

    task_id: str = "unknown_task"
    archetype: TaskArchetype = "ASSET_REPAIR"
    reward_mode: RewardMode = "dense"
    reward_scalar: float = Field(ge=0.0, le=1.0)
    binary_passed: bool
    overall_status: Literal["PASS", "FAIL"]
    milestones: list[RubricMilestone] = Field(default_factory=list)
    failed_milestones: list[str] = Field(default_factory=list)
    blocking_codes: list[str] = Field(default_factory=list)
    physics_diagnostics: dict[str, Any] = Field(default_factory=dict)
    evaluated_at: datetime


class HarborRolloutRecord(StrictModel):
    """Harbor 沙箱 Trial 执行与轨迹回流记录契约。"""

    run_id: str = Field(min_length=1)
    task_id: str = Field(min_length=1)
    run_purpose: RolloutPurpose
    agent_id: str = Field(default="unknown_agent", min_length=1)
    model_name: str = Field(default="unknown_model", min_length=1)
    reward_scalar: float = Field(ge=0.0, le=1.0)
    passed: bool
    interaction_steps: int = Field(default=0, ge=0)
    milestone_scores: dict[str, Any] = Field(default_factory=dict)
    trajectory_sha256: SHA256Str | None = None
    produced_asset_version_id: UUID | None = None
    created_at: datetime


def default_repair_rubric(is_articulated: bool = False) -> HarborRubricConfig:
    """构建面向 Coding/3D Agent 的工程修复大题默认五阶分段 Rubric。

    Args:
        is_articulated: 目标资产是否包含活动铰链/滑轨关节（决定第 5 阶权重分配）。

    Returns:
        HarborRubricConfig: 权重总和严格为 1.0 的五阶物理判分配置。
    """
    if is_articulated:
        milestones = [
            RubricMilestone(milestone_id="M1_scale_and_zup", title="尺度米制归一与 Z-up 底面归零", weight=0.15),
            RubricMilestone(milestone_id="M2_topology_and_faces", title="网格拓扑合规与跨平台贴图完整", weight=0.15),
            RubricMilestone(milestone_id="M3_concave_collision", title="CoACD 凹面碰撞保真与正定惯量", weight=0.25),
            RubricMilestone(milestone_id="M4_mujoco_settle_stability", title="MuJoCo 500 步重力沉降零穿地零爆炸", weight=0.25),
            RubricMilestone(milestone_id="M5_articulation_travel", title="铰链/抽屉物理开合行程无卡死", weight=0.20),
        ]
    else:
        milestones = [
            RubricMilestone(milestone_id="M1_scale_and_zup", title="尺度米制归一与 Z-up 底面归零", weight=0.20),
            RubricMilestone(milestone_id="M2_topology_and_faces", title="网格拓扑合规与跨平台贴图完整", weight=0.20),
            RubricMilestone(milestone_id="M3_concave_collision", title="CoACD 凹面碰撞保真与正定惯量", weight=0.25),
            RubricMilestone(milestone_id="M4_mujoco_settle_stability", title="MuJoCo 500 步重力沉降零穿地零爆炸", weight=0.35),
        ]
    return HarborRubricConfig(
        archetype="ASSET_REPAIR",
        reward_mode="dense",
        require_articulation_travel=is_articulated,
        milestones=milestones,
    )


def default_scene_rubric(required_assets: list[str] | None = None) -> HarborRubricConfig:
    """构建面向空间智能/世界模型的多资产场景布局大题默认四阶物理 Rubric。

    Args:
        required_assets: 场景指令要求必须出现的资产 ID 或引用列表。

    Returns:
        HarborRubricConfig: 权重总和严格为 1.0 的四阶空间物理判分配置。
    """
    milestones = [
        RubricMilestone(milestone_id="M1_catalog_and_budget", title="候选资产合法引用与总面数预算", weight=0.20),
        RubricMilestone(milestone_id="M2_zero_aabb_penetration", title="多物体静态 AABB 零非法穿模干涉", weight=0.25),
        RubricMilestone(milestone_id="M3_gravity_settle_under_5mm", title="MuJoCo 重力释放沉降位移小于 5mm", weight=0.30),
        RubricMilestone(milestone_id="M4_dual_engine_and_clearance", title="USD+MJCF 双格式完备与关节开启无遮挡", weight=0.25),
    ]
    return HarborRubricConfig(
        archetype="SCENE_SYNTHESIS",
        reward_mode="dense",
        required_catalog_assets=list(required_assets or []),
        milestones=milestones,
    )
