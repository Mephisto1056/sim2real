#!/usr/bin/env python3
"""
模块名称：src/simdeliver/harbor/verifier_cli.py

功能概述：
    - Harbor 沙箱外部只读挂载的「脱库独立物理判分器（Standalone Deterministic Verifier）」
    - 完全不依赖 PostgreSQL/SQLite 数据库或后台 Web 进程，在断网容器内直接对 Agent 产出目录执行
      几何拓扑、跨平台引用、CoACD 凹腔保真与无头 MuJoCo 500 步重力沉降/关节推拉实测
    - 按 Harbor 官方契约向 `/logs/verifier/reward.txt` 输出标量奖励（支持 `dense` 连续分与 `binary` 0/1 分），
      并向 `/logs/verifier/reward.json` 输出分段里程碑病历单，彻底杜绝 Agent 伪造报告作弊（Reward Hacking）

对外接口清单 (Public Interfaces)：
    - Func `evaluate_workspace(workspace_dir: Path, rubric: HarborRubricConfig, task_id: str) -> VerifierRewardPayload`
    - Func `write_harbor_reward_files(payload: VerifierRewardPayload, logs_dir: Path) -> tuple[Path, Path]`
    - Func `build_arg_parser() -> argparse.ArgumentParser`
    - Func `main(argv: list[str] | None = None) -> int`

独立运行方式 (Standalone Execution)：
    python -m simdeliver.harbor.verifier_cli --workspace /workspace/output --logs-dir /logs/verifier --reward-mode dense
"""

from __future__ import annotations

import argparse
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import mujoco
import numpy as np
import trimesh
from pxr import Usd, UsdGeom

from simdeliver.doctor import diagnose_and_fix
from simdeliver.harbor.models import (
    HarborRubricConfig,
    RewardMode,
    RubricMilestone,
    TaskArchetype,
    VerifierRewardPayload,
    default_repair_rubric,
    default_scene_rubric,
)
from simdeliver.qa_gate import verify_gate_c_doc_parity

__all__ = [
    "evaluate_workspace",
    "write_harbor_reward_files",
    "build_arg_parser",
    "main",
]

logger = logging.getLogger(__name__)

# 物理与几何工程判定常量（长度：米 m，速度：米每秒 m/s，体积比：无量纲）
DEFAULT_SIM_STEPS = 500
MAX_SAFE_VELOCITY_MPS = 5.0
MAX_Z_ORIGIN_OFFSET_M = 0.015
MIN_VALID_ASSET_EXTENT_M = 0.01
MAX_VALID_ASSET_EXTENT_M = 6.0
CONCAVE_SOLIDITY_THRESHOLD = 0.88


def evaluate_workspace(
    workspace_dir: Path,
    rubric: HarborRubricConfig | None = None,
    task_id: str = "harbor_task",
    reward_mode_override: RewardMode | None = None,
) -> VerifierRewardPayload:
    """在沙箱本地目录执行确定性物理与几何验收，生成分段里程碑评分结果。

    Args:
        workspace_dir: Agent 提交的仿真产物根目录（如 `/workspace/output`）。
        rubric: 分段里程碑判分规则配置；为空时默认使用单品修复五阶配置。
        task_id: 当前评估的 Harbor 任务 ID。
        reward_mode_override: 可选覆盖 `dense`（连续奖励）或 `binary`（0/1 评测门禁）模式。

    Returns:
        VerifierRewardPayload: 含总分、里程碑细项、阻塞码与物理诊断指标的结构化结果。
    """
    cfg = rubric or default_repair_rubric()
    effective_mode: RewardMode = reward_mode_override or cfg.reward_mode
    resolved = workspace_dir.resolve()

    if cfg.archetype == "SCENE_SYNTHESIS":
        milestones, blocking, diag = _evaluate_scene_synthesis(resolved, cfg)
    else:
        milestones, blocking, diag = _evaluate_asset_repair_or_manipulation(resolved, cfg)

    binary_passed = bool(milestones) and all(m.passed for m in milestones) and len(blocking) == 0
    dense_raw = sum(m.weight * m.score_ratio for m in milestones)
    # 若物理推演出现 NaN 发散，强行压低连续奖励上限，防止模型学习病态高能碰撞姿态
    if "PHYSICS_NAN_INF" in blocking:
        dense_raw = min(dense_raw, 0.15)

    if effective_mode == "binary":
        scalar = 1.0 if binary_passed else 0.0
    else:
        scalar = 1.0 if binary_passed else round(max(0.0, min(0.99, dense_raw)), 4)

    failed_ids = [m.milestone_id for m in milestones if not m.passed]
    return VerifierRewardPayload(
        task_id=task_id,
        archetype=cfg.archetype,
        reward_mode=effective_mode,
        reward_scalar=scalar,
        binary_passed=binary_passed,
        overall_status="PASS" if binary_passed else "FAIL",
        milestones=milestones,
        failed_milestones=failed_ids,
        blocking_codes=blocking,
        physics_diagnostics=diag,
        evaluated_at=datetime.now(timezone.utc),
    )


def write_harbor_reward_files(payload: VerifierRewardPayload, logs_dir: Path) -> tuple[Path, Path]:
    """按 Harbor Framework 契约写出 `/logs/verifier/reward.txt` 与 `reward.json`。

    Args:
        payload: 物理校验计算完成的评分结构体。
        logs_dir: Harbor Verifier 日志输出目录（标准路径为 `/logs/verifier`）。

    Returns:
        tuple[Path, Path]: `(reward.txt 路径, reward.json 路径)`。
    """
    out = logs_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    reward_txt = out / "reward.txt"
    reward_json = out / "reward.json"

    if payload.reward_mode == "binary":
        txt_val = "1\n" if payload.binary_passed else "0\n"
    else:
        txt_val = "1.0\n" if payload.binary_passed else f"{payload.reward_scalar:.4f}\n"

    reward_txt.write_text(txt_val, encoding="utf-8")
    reward_json.write_text(payload.model_dump_json(indent=2), encoding="utf-8")
    return reward_txt, reward_json


def _evaluate_asset_repair_or_manipulation(
    ws: Path,
    cfg: HarborRubricConfig,
) -> tuple[list[RubricMilestone], list[str], dict[str, Any]]:
    """评估单品/铰链资产修复与操作大题（M1 尺度轴向 → M2 拓扑兼容 → M3 凹腔碰撞 → M4 沉降 → M5 关节行程）。"""
    blocking: list[str] = []
    diag: dict[str, Any] = {}
    if not ws.is_dir():
        empty_ms = [m.model_copy(update={"passed": False, "score_ratio": 0.0, "detail": "输出目录不存在"}) for m in cfg.milestones]
        return empty_ms, ["WORKSPACE_MISSING"], diag

    vis_meshes = _load_visual_meshes(ws)
    m1_ok, m1_ratio, m1_msg, geom_diag = _check_m1_scale_and_zup(vis_meshes)
    diag.update(geom_diag)
    if not m1_ok:
        blocking.append("M1_SCALE_OR_ZUP_INVALID")

    m2_ok, m2_ratio, m2_msg, comp_diag = _check_m2_topology_and_compat(ws, vis_meshes, cfg.max_faces_budget)
    diag.update(comp_diag)
    if not m2_ok:
        blocking.append("M2_TOPOLOGY_OR_COMPAT_FAILED")

    m3_ok, m3_ratio, m3_msg, col_diag = _check_m3_concave_collision(ws, vis_meshes, cfg.max_convex_hulls)
    diag.update(col_diag)
    if not m3_ok:
        blocking.append("M3_COLLISION_INVALID")

    mjcf_file = _find_primary_mjcf(ws)
    m4_ok, m4_ratio, m4_msg, m5_ok, m5_ratio, m5_msg, phys_codes, phys_diag = _check_m4_m5_mujoco(
        mjcf_file,
        min_ground_z_m=cfg.min_ground_z_m,
        require_articulation=cfg.require_articulation_travel or cfg.archetype == "ARTICULATED_MANIPULATION",
    )
    diag.update(phys_diag)
    blocking.extend(phys_codes)

    results_map: dict[str, tuple[bool, float, str]] = {
        "M1_scale_and_zup": (m1_ok, m1_ratio, m1_msg),
        "M2_topology_and_faces": (m2_ok, m2_ratio, m2_msg),
        "M3_concave_collision": (m3_ok, m3_ratio, m3_msg),
        "M4_mujoco_settle_stability": (m4_ok, m4_ratio, m4_msg),
        "M5_articulation_travel": (m5_ok, m5_ratio, m5_msg),
    }

    evaluated: list[RubricMilestone] = []
    for m in cfg.milestones:
        ok, ratio, detail = results_map.get(m.milestone_id, (False, 0.0, "未知里程碑"))
        evaluated.append(m.model_copy(update={"passed": ok, "score_ratio": round(ratio, 4), "detail": detail}))
    return evaluated, blocking, diag


def _load_visual_meshes(ws: Path) -> list[trimesh.Trimesh]:
    """从 `visual/` 或 `parts/` 目录加载全部三角网格，用于独立核验尺度、底面高度与凹度。"""
    candidates = sorted((ws / "visual").glob("*.obj")) if (ws / "visual").is_dir() else []
    if not candidates and (ws / "parts").is_dir():
        candidates = sorted((ws / "parts").rglob("visual.obj"))
    if not candidates and (ws / "visual").is_dir():
        candidates = sorted((ws / "visual").glob("*.glb"))

    meshes: list[trimesh.Trimesh] = []
    for path in candidates:
        try:
            loaded = trimesh.load(path, force="mesh", process=False)
            if isinstance(loaded, trimesh.Trimesh) and len(loaded.vertices) > 0:
                meshes.append(loaded)
        except Exception as exc:  # noqa: BLE001
            logger.debug("跳过无法解析的网格文件 %s: %s", path, exc)
    return meshes


def _check_m1_scale_and_zup(meshes: list[trimesh.Trimesh]) -> tuple[bool, float, str, dict[str, Any]]:
    """校验 M1：物理尺寸落在合理米制区间（拦截毫米 `×1000` 错配）且 Z-up 底面贴地归零。"""
    if not meshes:
        return False, 0.0, "未找到有效视觉网格（visual/*.obj 或 parts/*/visual.obj）", {"visual_mesh_count": 0}

    combined = trimesh.util.concatenate(meshes) if len(meshes) > 1 else meshes[0]
    bounds = combined.bounds
    extents = bounds[1] - bounds[0]
    max_ext_m = float(np.max(extents))
    z_min_m = float(bounds[0][2])

    scale_ok = MIN_VALID_ASSET_EXTENT_M <= max_ext_m <= MAX_VALID_ASSET_EXTENT_M
    z_ok = abs(z_min_m) <= MAX_Z_ORIGIN_OFFSET_M
    ratio = (0.5 if scale_ok else 0.0) + (0.5 if z_ok else 0.0)
    msg = f"max_extent={max_ext_m:.4f}m, z_min={z_min_m:.4f}m"
    return (scale_ok and z_ok), ratio, msg, {"max_extent_m": round(max_ext_m, 5), "z_min_m": round(z_min_m, 5)}


def _check_m2_topology_and_compat(
    ws: Path,
    meshes: list[trimesh.Trimesh],
    max_faces_budget: int,
) -> tuple[bool, float, str, dict[str, Any]]:
    """校验 M2：总面数符合预算，且只读运行 Doctor 审计无断链贴图、无宿主机绝对路径与大小写错配。"""
    if not meshes:
        return False, 0.0, "缺少视觉网格无法执行拓扑与兼容性校验", {}

    total_faces = sum(int(len(m.faces)) for m in meshes)
    faces_ok = 0 < total_faces <= max_faces_budget

    # 注意：Verifier 运行期严禁 auto_fix=True 替 Agent 偷偷修包，必须只读审计真实状态
    doc_report = diagnose_and_fix(ws, auto_fix=False)
    blocking_doc = [
        i for i in doc_report.issues
        if i.code in {
            "MISSING_RESOURCE",
            "ABSOLUTE_PATH",
            "LINUX_CASE_MISMATCH",
            "USD_OPEN_FAILED",
            "USD_COMPLIANCE_ERROR",
            "NON_POSITIVE_INERTIA",
            "NON_POSITIVE_MASS",
        }
    ]
    readme_ok = True
    readme_path = ws / "DELIVERY_README.md"
    if readme_path.is_file():
        gate_c_dim, _ = verify_gate_c_doc_parity(ws, readme_path)
        readme_ok = gate_c_dim.status == "PASS"

    compat_ok = len(blocking_doc) == 0 and readme_ok
    ratio = (0.5 if faces_ok else 0.0) + (0.5 if compat_ok else 0.0)
    detail = f"faces={total_faces}/{max_faces_budget}, compat_errors={len(blocking_doc)}, doc_parity={readme_ok}"
    return (faces_ok and compat_ok), ratio, detail, {
        "total_visual_faces": total_faces,
        "compat_error_count": len(blocking_doc),
    }


def _check_m3_concave_collision(
    ws: Path,
    vis_meshes: list[trimesh.Trimesh],
    max_hulls: int,
) -> tuple[bool, float, str, dict[str, Any]]:
    """校验 M3：碰撞体凸包数量合规，且对凹腔网格（如杯口、柜腔）未退化为单个封口凸包。"""
    hull_files = sorted((ws / "collisions").glob("*.obj")) if (ws / "collisions").is_dir() else []
    if not hull_files and (ws / "parts").is_dir():
        hull_files = sorted((ws / "parts").rglob("hull_*.obj"))

    hull_count = len(hull_files)
    if hull_count == 0 or hull_count > max_hulls:
        return False, 0.0, f"碰撞凸包数异常: {hull_count} (允许 1~{max_hulls})", {"collision_hulls": hull_count}

    concavity_ok = True
    if vis_meshes and len(vis_meshes) == 1:
        vis = vis_meshes[0]
        try:
            ch_vol = float(vis.convex_hull.volume)
            vis_vol = float(abs(vis.volume))
            # 当网格显著非凸（实体体积 / 凸包体积 < 0.88）却只有 1 个碰撞凸包时，判定凹口被封死
            if ch_vol > 1e-9 and (vis_vol / ch_vol) < CONCAVE_SOLIDITY_THRESHOLD and hull_count < 2:
                concavity_ok = False
        except Exception:  # noqa: BLE001
            pass

    ratio = 1.0 if concavity_ok else 0.35
    msg = f"hulls={hull_count}, concavity_preserved={concavity_ok}"
    return concavity_ok, ratio, msg, {"collision_hulls": hull_count, "concavity_preserved": concavity_ok}


def _check_m4_m5_mujoco(
    mjcf_path: Path | None,
    min_ground_z_m: float,
    require_articulation: bool,
) -> tuple[bool, float, str, bool, float, str, list[str], dict[str, Any]]:
    """校验 M4（500 步重力沉降零穿地零爆炸）与 M5（铰链/抽屉推拉有效行程）。"""
    if mjcf_path is None or not mjcf_path.is_file():
        return (
            False, 0.0, "缺少 MJCF 物理场景文件",
            not require_articulation, 1.0 if not require_articulation else 0.0, "未找到 MJCF 无法测关节",
            ["MJCF_MISSING"], {},
        )

    codes: list[str] = []
    try:
        model = mujoco.MjModel.from_xml_path(str(mjcf_path))
        data = mujoco.MjData(model)
    except Exception as exc:  # noqa: BLE001
        return (
            False, 0.0, f"MuJoCo 加载失败: {exc}",
            not require_articulation, 0.0, "MJCF 加载失败",
            ["MJCF_LOAD_ERROR"], {},
        )

    actuated: list[tuple[int, int, float, float, float]] = []
    for act_idx in range(model.nu):
        jnt_id = int(model.actuator_trnid[act_idx, 0])
        if 0 <= jnt_id < model.njnt:
            q_adr = int(model.jnt_qposadr[jnt_id])
            low, high = float(model.actuator_ctrlrange[act_idx, 0]), float(model.actuator_ctrlrange[act_idx, 1])
            actuated.append((act_idx, q_adr, low, high, float(data.qpos[q_adr])))

    has_nan = False
    max_vel = 0.0
    min_z = float("inf")
    q_mid: dict[int, float] = {}

    for step in range(DEFAULT_SIM_STEPS):
        for act_idx, _, low, high, _ in actuated:
            data.ctrl[act_idx] = low + 0.6 * (high - low) if step < DEFAULT_SIM_STEPS // 2 else low
        mujoco.mj_step(model, data)
        if step == (DEFAULT_SIM_STEPS // 2) - 1:
            for act_idx, q_adr, _, _, _ in actuated:
                q_mid[act_idx] = float(data.qpos[q_adr])

        if not (np.all(np.isfinite(data.qpos)) and np.all(np.isfinite(data.qvel))):
            has_nan = True
            break
        if model.nbody > 1:
            body_z = float(np.min(data.xpos[1:, 2]))
            pen = min((float(data.contact[i].dist) for i in range(data.ncon)), default=0.0)
            min_z = min(min_z, body_z, pen)
        if len(data.qvel) > 0:
            max_vel = max(max_vel, float(np.max(np.abs(data.qvel))))

    if min_z == float("inf"):
        min_z = 0.0

    if has_nan:
        codes.append("PHYSICS_NAN_INF")
    if max_vel >= MAX_SAFE_VELOCITY_MPS:
        codes.append("PHYSICS_VELOCITY_EXPLOSION")
    if min_z < min_ground_z_m:
        codes.append("PHYSICS_GROUND_PENETRATION")

    m4_ok = not has_nan and max_vel < MAX_SAFE_VELOCITY_MPS and min_z >= min_ground_z_m
    m4_ratio = 1.0 if m4_ok else (0.0 if has_nan else 0.25)
    m4_msg = f"has_nan={has_nan}, max_vel={max_vel:.3f}m/s, min_z={min_z:.4f}m"

    m5_ok = True
    m5_ratio = 1.0
    m5_msg = "静态单品无需关节行程测试"
    if require_articulation:
        if not actuated:
            m5_ok, m5_ratio, m5_msg = False, 0.0, "要求带活动关节但 MJCF 中无可用执行器/关节"
            codes.append("PHYSICS_NO_ACTUATED_JOINT")
        else:
            frozen: list[str] = []
            for act_idx, q_adr, low, high, q_init in actuated:
                span = abs(high - low)
                travel = abs(q_mid.get(act_idx, float(data.qpos[q_adr])) - q_init)
                if span > 1e-3 and travel < 0.05 * span:
                    frozen.append(f"actuator_{act_idx}")
            if frozen:
                m5_ok, m5_ratio = False, 0.2
                m5_msg = f"关节卡死或行程不足: {', '.join(frozen)}"
                codes.append("PHYSICS_JOINT_FROZEN")
            else:
                m5_msg = f"全部 {len(actuated)} 个受控关节完成 60% 行程推拉测试"

    return m4_ok, m4_ratio, m4_msg, m5_ok, m5_ratio, m5_msg, codes, {
        "max_velocity_mps": round(max_vel, 4),
        "min_z_m": round(min_z, 5),
        "actuated_joint_count": len(actuated),
    }


def _evaluate_scene_synthesis(
    ws: Path,
    cfg: HarborRubricConfig,
) -> tuple[list[RubricMilestone], list[str], dict[str, Any]]:
    """评估空间智能/世界模型多资产场景合成大题（选品合规 + 零穿模 + 沉降位移 < 5mm + 双引擎导出）。"""
    blocking: list[str] = []
    diag: dict[str, Any] = {}
    mjcf_path = ws / "scene.xml"
    usd_path = ws / "scene.usda"
    manifest_path = ws / "scene_manifest.json"

    # M1: 必需资产选品与清单完整度
    placed_refs: set[str] = set()
    if manifest_path.is_file():
        try:
            raw_sm = json.loads(manifest_path.read_text(encoding="utf-8"))
            for obj in raw_sm.get("objects", []):
                ref = str(obj.get("asset_ref", ""))
                placed_refs.add(ref)
                placed_refs.add(ref.split("@")[0])
        except Exception:  # noqa: BLE001
            pass

    missing_req = [r for r in cfg.required_catalog_assets if r not in placed_refs and r.split("@")[0] not in placed_refs]
    m1_ok = manifest_path.is_file() and len(missing_req) == 0
    if not m1_ok:
        blocking.append("SCENE_MISSING_REQUIRED_ASSETS")

    # M2 & M3: 在无头 MuJoCo 中校验初始接触穿模与 500 步重力沉降位移
    m2_ok, m3_ok = False, False
    min_init_dist = 0.0
    max_disp_m = 999.0
    if mjcf_path.is_file():
        try:
            model = mujoco.MjModel.from_xml_path(str(mjcf_path))
            data = mujoco.MjData(model)
            mujoco.mj_forward(model, data)
            min_init_dist = min((float(data.contact[i].dist) for i in range(data.ncon)), default=0.0)
            m2_ok = min_init_dist >= -0.015

            init_xpos = np.array(data.xpos[1:], copy=True) if model.nbody > 1 else np.zeros((0, 3))
            has_nan = False
            for _ in range(DEFAULT_SIM_STEPS):
                mujoco.mj_step(model, data)
                if not np.all(np.isfinite(data.qpos)):
                    has_nan = True
                    break
            if not has_nan and len(init_xpos) > 0:
                max_disp_m = float(np.max(np.linalg.norm(data.xpos[1:] - init_xpos, axis=1)))
                m3_ok = max_disp_m <= cfg.max_settle_displacement_m
        except Exception as exc:  # noqa: BLE001
            logger.warning("场景 MuJoCo 校验异常: %s", exc)
            blocking.append("SCENE_MJCF_INVALID")
    else:
        blocking.append("SCENE_MJCF_MISSING")

    if not m2_ok:
        blocking.append("SCENE_OBJECT_PENETRATION")
    if not m3_ok:
        blocking.append("SCENE_UNSTABLE_SETTLE")

    # M4: OpenUSD Z-up 舞台与 MJCF 双端完备性
    usd_ok = False
    if usd_path.is_file():
        stage = Usd.Stage.Open(str(usd_path))
        usd_ok = stage is not None and UsdGeom.GetStageUpAxis(stage) == UsdGeom.Tokens.z
    m4_ok = usd_ok and mjcf_path.is_file()
    if not m4_ok:
        blocking.append("SCENE_USD_OR_MJCF_INCOMPLETE")

    diag.update({
        "missing_required_assets": missing_req,
        "min_initial_contact_dist_m": round(min_init_dist, 5),
        "max_settle_displacement_m": round(max_disp_m, 5),
        "usd_z_up_valid": usd_ok,
    })

    mapping = {
        "M1_catalog_and_budget": (m1_ok, 1.0 if m1_ok else 0.0, f"missing_assets={missing_req}"),
        "M2_zero_aabb_penetration": (m2_ok, 1.0 if m2_ok else 0.0, f"min_contact_dist={min_init_dist:.4f}m"),
        "M3_gravity_settle_under_5mm": (
            m3_ok,
            1.0 if m3_ok else max(0.0, 1.0 - max_disp_m / 0.05),
            f"max_settle_disp={max_disp_m:.4f}m (limit={cfg.max_settle_displacement_m}m)",
        ),
        "M4_dual_engine_and_clearance": (m4_ok, 1.0 if m4_ok else 0.0, f"usd_valid={usd_ok}"),
    }
    evaluated = [
        m.model_copy(
            update={
                "passed": mapping.get(m.milestone_id, (False, 0.0, ""))[0],
                "score_ratio": round(mapping.get(m.milestone_id, (False, 0.0, ""))[1], 4),
                "detail": mapping.get(m.milestone_id, (False, 0.0, ""))[2],
            }
        )
        for m in cfg.milestones
    ]
    return evaluated, blocking, diag


def _find_primary_mjcf(ws: Path) -> Path | None:
    """在 Agent 输出目录中定位主 MJCF XML 文件。"""
    direct = ws / "mjcf" / "scene.xml"
    if direct.is_file():
        return direct
    if (ws / "mjcf").is_dir():
        xmls = sorted((ws / "mjcf").glob("*.xml"))
        if xmls:
            return xmls[0]
    root_xml = ws / "scene.xml"
    return root_xml if root_xml.is_file() else None


def build_arg_parser() -> argparse.ArgumentParser:
    """构建脱库独立 Verifier 命令行参数解析器。"""
    parser = argparse.ArgumentParser(description="SimDeliver Standalone Physical Verifier for Harbor Sandboxes")
    parser.add_argument("--workspace", type=Path, required=True, help="Agent 仿真产物目录（如 /workspace/output）。")
    parser.add_argument("--logs-dir", type=Path, default=Path("/logs/verifier"), help="Harbor Verifier 日志目录。")
    parser.add_argument("--rubric-json", type=Path, default=None, help="可选分段 Rubric JSON 配置文件路径。")
    parser.add_argument("--archetype", choices=["ASSET_REPAIR", "SCENE_SYNTHESIS", "ARTICULATED_MANIPULATION"], default="ASSET_REPAIR")
    parser.add_argument("--reward-mode", choices=["dense", "binary"], default=None, help="覆盖输出连续奖励或 0/1 门禁。")
    parser.add_argument("--task-id", type=str, default="harbor_task", help="任务标识。")
    return parser


def main(argv: list[str] | None = None) -> int:
    """独立 Verifier 命令行主入口。

    跨进程边界说明：Harbor Framework 通过读取 `/logs/verifier/reward.txt` 判定得分，
    若 `test.sh` 返回非 0 退出码会被视为 Verifier 容器崩溃而非 Agent 得 0 分，故正常验分结束统一返回 0。
    """
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    args = build_arg_parser().parse_args(argv)

    if args.rubric_json is not None and args.rubric_json.is_file():
        rubric = HarborRubricConfig.model_validate_json(args.rubric_json.read_text(encoding="utf-8"))
    elif args.archetype == "SCENE_SYNTHESIS":
        rubric = default_scene_rubric()
    else:
        rubric = default_repair_rubric(is_articulated=(args.archetype == "ARTICULATED_MANIPULATION"))

    payload = evaluate_workspace(
        workspace_dir=args.workspace,
        rubric=rubric,
        task_id=args.task_id,
        reward_mode_override=args.reward_mode,  # type: ignore[arg-type]
    )
    reward_txt, reward_json = write_harbor_reward_files(payload, args.logs_dir)
    logger.info(
        "Harbor Verifier 完成: task=%s status=%s reward=%s -> %s, %s",
        payload.task_id,
        payload.overall_status,
        reward_txt.read_text(encoding="utf-8").strip(),
        reward_txt,
        reward_json,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
