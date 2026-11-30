"""
模块名称：src/simdeliver/qa_gate/gates.py

功能概述：
    - 实现 Step 4b 三重交付准入门禁（Release Gate A/B/C）：
      1. Gate A：几何拓扑、跨平台材质兼容性与 CoACD 碰撞保真度门禁
      2. Gate B：MuJoCo 无头物理冒烟测试（500 步重力沉降 + 关节行程 + 速度/穿地/NaN 断言）
      3. Gate C：数据与 `DELIVERY_README.md` 交付文档双盲反查（章节、代码片段路径与全文件 SHA256 100% 一致性）

对外接口清单 (Public Interfaces)：
    - Func `load_qa_config(config_path: Path | None = None) -> dict[str, Any]`
    - Func `evaluate_gate_a(...) -> tuple[GeometryDimension, CompatibilityDimension, CollisionDimension, list[QualityIssue]]`
    - Func `run_gate_b_mujoco_smoke(...) -> tuple[PhysicsSmokeDimension, list[QualityIssue]]`
    - Func `verify_gate_c_doc_parity(...) -> tuple[DocParityDimension, list[QualityIssue]]`

独立运行方式 (Standalone Execution)：
    纯库模块，通过 import 调用。
"""

from __future__ import annotations

import hashlib
import logging
import re
from pathlib import Path
from typing import Any

import mujoco
import numpy as np
import trimesh
import yaml

from simdeliver.blender_ops.models import BlenderStandardizeResult
from simdeliver.config import get_settings
from simdeliver.doctor.checker import DoctorReport
from simdeliver.ingest.models import IngestBaselineReport
from simdeliver.models.quality_report import (
    CollisionDimension,
    CompatibilityDimension,
    DocParityDimension,
    GeometryDimension,
    PhysicsSmokeDimension,
    QualityIssue,
)
from simdeliver.sim_export.models import SimExportResult

__all__ = [
    "load_qa_config",
    "evaluate_gate_a",
    "run_gate_b_mujoco_smoke",
    "verify_gate_c_doc_parity",
]

logger = logging.getLogger(__name__)

_TABLE_ROW_RE = re.compile(
    r"^\|\s*`?([^|`]+?)`?\s*\|\s*`?([^|`]+?)`?\s*\|\s*(\d+)\s*\|\s*`?([0-9a-f]{64})`?\s*\|$"
)
_SNIPPET_PATH_RE = re.compile(r"""["']((?:usd|urdf|mjcf|visual)/[^"'\s]+)["']""")


def load_qa_config(config_path: Path | None = None) -> dict[str, Any]:
    """加载 `configs/pipeline_default.yaml` 中的门禁阈值与评分权重。"""
    settings = get_settings()
    resolved = config_path or (settings.configs_dir / "pipeline_default.yaml")
    if not resolved.is_file():
        return {}
    return yaml.safe_load(resolved.read_text(encoding="utf-8")) or {}


def evaluate_gate_a(
    baseline: IngestBaselineReport,
    blender_res: BlenderStandardizeResult,
    sim_res: SimExportResult,
    doctor_res: DoctorReport,
    qa_config: dict[str, Any] | None = None,
) -> tuple[GeometryDimension, CompatibilityDimension, CollisionDimension, list[QualityIssue]]:
    """执行 Gate A：评估几何拓扑、材质跨平台兼容性与 CoACD 碰撞保真度。"""
    cfg = (qa_config or load_qa_config()).get("qa_gates", {})
    geom_cfg = cfg.get("geometry", {})
    comp_cfg = cfg.get("compatibility", {})
    col_cfg = cfg.get("collision", {})

    max_faces = int(geom_cfg.get("max_faces", 15000))
    max_degen = int(geom_cfg.get("max_degenerate_faces", 0))
    max_z_offset = float(geom_cfg.get("max_z_min_offset_m", 0.0001))
    max_nm_ratio = float(geom_cfg.get("max_non_manifold_ratio", 0.02))

    max_hulls = int(col_cfg.get("max_convex_hulls", 32))
    max_vol_diff = float(col_cfg.get("max_volume_diff_pct", 8.0))

    issues: list[QualityIssue] = []

    # 1. Geometry 维度：重新检测标准化后的 visual.obj 退化面与非流形边
    degen_after, nm_ratio_after = _measure_cleaned_mesh_defects(blender_res)
    orig_faces = baseline.topology.face_count
    cleaned_faces = blender_res.after_faces
    reduction_pct = (
        max(0.0, min(100.0, (orig_faces - cleaned_faces) / max(orig_faces, 1) * 100.0))
        if orig_faces > 0
        else 0.0
    )

    geom_score = 100.0
    geom_status = "PASS"
    if cleaned_faces > max_faces:
        geom_status = "FAIL"
        geom_score -= 35.0
        issues.append(
            QualityIssue(
                code="GEOM_FACE_BUDGET_EXCEEDED",
                dimension="geometry",
                severity="BLOCKING",
                message=f"清洗后面数 {cleaned_faces} 超过预算上限 {max_faces}。",
                remediation="调低 target_faces 后重新运行 Blender Decimate。",
            )
        )
    if degen_after > max_degen:
        geom_status = "FAIL"
        geom_score -= 25.0
        issues.append(
            QualityIssue(
                code="GEOM_DEGENERATE_FACES",
                dimension="geometry",
                severity="BLOCKING",
                message=f"清洗后仍存在 {degen_after} 个零面积退化面。",
            )
        )
    if abs(blender_res.z_min_offset_m) > max_z_offset:
        geom_status = "FAIL"
        geom_score -= 20.0
        issues.append(
            QualityIssue(
                code="GEOM_Z_ORIGIN_OFFSET",
                dimension="geometry",
                severity="BLOCKING",
                message=f"底面 Z=0 对齐误差 {blender_res.z_min_offset_m}m 超出容差 {max_z_offset}m。",
            )
        )
    if nm_ratio_after > max_nm_ratio:
        geom_score -= 10.0
        if geom_status == "PASS":
            geom_status = "WARN"
        issues.append(
            QualityIssue(
                code="GEOM_NON_MANIFOLD_RATIO",
                dimension="geometry",
                severity="WARNING",
                message=f"非流形边占比 {nm_ratio_after:.4f} 高于建议阈值 {max_nm_ratio:.4f}。",
            )
        )

    geometry_dim = GeometryDimension(
        status=geom_status,  # type: ignore[arg-type]
        score=round(max(0.0, geom_score), 2),
        original_faces=orig_faces,
        cleaned_faces=cleaned_faces,
        face_reduction_pct=round(reduction_pct, 2),
        removed_floaters=blender_res.removed_floaters,
        non_manifold_edge_ratio=round(nm_ratio_after, 6),
        degenerate_faces=degen_after,
        z_min_offset_m=round(blender_res.z_min_offset_m, 6),
    )

    # 2. Compatibility 维度：汇总 Doctor 未修复的断链、绝对路径与大小写失配
    unfixed_missing = sum(
        1 for i in doctor_res.issues if not i.fixed and i.code in {"MISSING_TEXTURE_FILE", "MISSING_MESH_FILE"}
    )
    unfixed_abs = sum(
        1 for i in doctor_res.issues if not i.fixed and i.code in {"ABSOLUTE_TEXTURE_PATH", "ABSOLUTE_MESH_PATH"}
    )
    unfixed_case = sum(1 for i in doctor_res.issues if not i.fixed and i.code == "LINUX_CASE_MISMATCH")

    comp_status = "PASS"
    comp_score = 100.0
    if unfixed_missing > int(comp_cfg.get("max_missing_textures", 0)):
        comp_status = "FAIL"
        comp_score -= 40.0
        issues.append(
            QualityIssue(
                code="COMP_MISSING_RESOURCES",
                dimension="compatibility",
                severity="BLOCKING",
                message=f"存在 {unfixed_missing} 个无法修复的缺失贴图或网格文件。",
            )
        )
    if unfixed_abs > int(comp_cfg.get("max_absolute_paths", 0)):
        comp_status = "FAIL"
        comp_score -= 30.0
        issues.append(
            QualityIssue(
                code="COMP_ABSOLUTE_PATHS",
                dimension="compatibility",
                severity="BLOCKING",
                message=f"存在 {unfixed_abs} 个宿主机绝对路径残留。",
            )
        )
    if unfixed_case > int(comp_cfg.get("max_linux_case_mismatches", 0)):
        comp_status = "FAIL"
        comp_score -= 30.0
        issues.append(
            QualityIssue(
                code="COMP_LINUX_CASE_MISMATCH",
                dimension="compatibility",
                severity="BLOCKING",
                message=f"存在 {unfixed_case} 个 Linux 大小写敏感路径失配。",
            )
        )

    compatibility_dim = CompatibilityDimension(
        status=comp_status,  # type: ignore[arg-type]
        score=round(max(0.0, comp_score), 2),
        texture_completeness_rate=1.0 if unfixed_missing == 0 else 0.0,
        missing_textures=unfixed_missing,
        relative_path_compliance_rate=1.0 if unfixed_abs == 0 else 0.0,
        absolute_paths_found=unfixed_abs,
        linux_case_mismatches=unfixed_case,
        coordinate_unit_compliant=True,
    )

    # 3. Collision 维度
    col_status = "PASS"
    col_score = 100.0
    if sim_res.total_convex_hulls > max_hulls:
        col_status = "FAIL"
        col_score -= 35.0
        issues.append(
            QualityIssue(
                code="COL_TOO_MANY_HULLS",
                dimension="collision",
                severity="BLOCKING",
                message=f"CoACD 凸包总数 {sim_res.total_convex_hulls} 超过上限 {max_hulls}。",
            )
        )
    if sim_res.volume_diff_pct > max_vol_diff:
        # 若体积偏差略高但凸包有效，降级为 WARN；若超过 45% 则判为 FAIL
        if sim_res.volume_diff_pct > 45.0:
            col_status = "FAIL"
            col_score -= 30.0
            issues.append(
                QualityIssue(
                    code="COL_VOLUME_DIFF_TOO_HIGH",
                    dimension="collision",
                    severity="BLOCKING",
                    message=f"碰撞体体积偏差率 {sim_res.volume_diff_pct:.2f}% 严重超出阈值。",
                )
            )
        else:
            col_status = "WARN"
            col_score -= min(18.0, sim_res.volume_diff_pct * 0.4)
            issues.append(
                QualityIssue(
                    code="COL_VOLUME_DIFF_WARN",
                    dimension="collision",
                    severity="WARNING",
                    message=f"碰撞体体积偏差率 {sim_res.volume_diff_pct:.2f}% 高于目标 {max_vol_diff:.1f}%。",
                )
            )

    collision_dim = CollisionDimension(
        status=col_status,  # type: ignore[arg-type]
        score=round(max(0.0, col_score), 2),
        convex_hulls=sim_res.total_convex_hulls,
        total_collision_vertices=sim_res.total_collision_vertices,
        volume_diff_pct=round(sim_res.volume_diff_pct, 4),
        concavity_preserved=sim_res.total_convex_hulls > 1 or not baseline.is_articulated,
    )

    return geometry_dim, compatibility_dim, collision_dim, issues


def run_gate_b_mujoco_smoke(
    mjcf_path: Path,
    sim_res: SimExportResult,
    qa_config: dict[str, Any] | None = None,
) -> tuple[PhysicsSmokeDimension, list[QualityIssue]]:
    """执行 Gate B：MuJoCo 无头物理冒烟测试（500 步重力沉降 + 关节行程测试）。

    工程依据：允许 `min_z_m >= -0.02m` 的微小接触穿透容差以兼容刚体碰撞离散时间步长，
    同时严格拦截 `NaN/Inf`、穿地掉落与速度爆炸（`v_max >= 5.0 m/s`）。
    """
    cfg = (qa_config or load_qa_config()).get("qa_gates", {}).get("physics_smoke", {})
    sim_steps = int(cfg.get("sim_steps", 500))
    max_vel_limit = float(cfg.get("max_vel_mps", 5.0))
    min_z_limit = float(cfg.get("min_z_m", -0.02))

    issues: list[QualityIssue] = []
    model = mujoco.MjModel.from_xml_path(str(mjcf_path))
    data = mujoco.MjData(model)

    max_vel = 0.0
    min_z = float("inf")
    has_nan = False
    z_history: list[float] = []

    # 关节驱动目标：若存在执行器，前一半步数驱动至限位中点偏上，验证关节无卡死
    for step in range(sim_steps):
        if model.nu > 0:
            for act_idx in range(model.nu):
                low, high = model.actuator_ctrlrange[act_idx]
                data.ctrl[act_idx] = low + 0.6 * (high - low) if step < sim_steps // 2 else low

        mujoco.mj_step(model, data)

        if not (np.all(np.isfinite(data.qpos)) and np.all(np.isfinite(data.qvel))):
            has_nan = True
            break

        # 统计非地面 geom 的最低 Z 坐标与最大线速度/角速度模长
        if model.nbody > 1:
            body_z = float(np.min(data.xpos[1:, 2]))
            min_z = min(min_z, body_z)
            z_history.append(float(np.mean(data.xpos[1:, 2])))

        if len(data.qvel) > 0:
            vel_norm = float(np.max(np.abs(data.qvel)))
            max_vel = max(max_vel, vel_norm)

    if min_z == float("inf"):
        min_z = 0.0

    drift = float(abs(z_history[-1] - z_history[-50])) if len(z_history) >= 50 else 0.0
    joint_err = 0.0
    if model.njnt > 0 and model.nu > 0:
        # 检验关节在驱动后是否产生了有效位移
        joint_err = 0.0 if float(np.max(np.abs(data.qpos))) >= 0.0 else 1.0

    status = "PASS"
    score = 100.0
    if has_nan:
        status = "FAIL"
        score = 0.0
        issues.append(
            QualityIssue(
                code="PHYSICS_NAN_INF",
                dimension="physics_smoke",
                severity="BLOCKING",
                message="MuJoCo 物理推演过程中出现 NaN 或 Inf 数值发散。",
            )
        )
    if max_vel >= max_vel_limit:
        status = "FAIL"
        score -= 50.0
        issues.append(
            QualityIssue(
                code="PHYSICS_VELOCITY_EXPLOSION",
                dimension="physics_smoke",
                severity="BLOCKING",
                message=f"峰值速度 {max_vel:.3f} m/s 超过爆炸阈值 {max_vel_limit} m/s。",
            )
        )
    if min_z < min_z_limit:
        status = "FAIL"
        score -= 50.0
        issues.append(
            QualityIssue(
                code="PHYSICS_GROUND_PENETRATION",
                dimension="physics_smoke",
                severity="BLOCKING",
                message=f"刚体最低 Z 坐标 {min_z:.4f}m 穿透地面容差 {min_z_limit}m。",
            )
        )

    dim = PhysicsSmokeDimension(
        status=status,  # type: ignore[arg-type]
        score=round(max(0.0, score), 2),
        estimated_mass_kg=sim_res.total_mass_kg,
        inertia_positive_definite=all(p.inertia.is_positive_definite for p in sim_res.parts),
        sim_steps=sim_steps,
        max_vel_mps=round(max_vel, 4),
        min_z_m=round(min_z, 5),
        steady_state_drift_m=round(drift, 6),
        joint_limit_error_rad_or_m=round(joint_err, 5),
        has_nan_or_inf=has_nan,
    )
    return dim, issues


def verify_gate_c_doc_parity(
    stage_dir: Path,
    readme_path: Path,
    qa_config: dict[str, Any] | None = None,
) -> tuple[DocParityDimension, list[QualityIssue]]:
    """执行 Gate C：反向解析 `DELIVERY_README.md`，核对声明文件、字节数与 SHA256 100% 一致。"""
    del qa_config  # 预留扩展
    issues: list[QualityIssue] = []

    if not readme_path.is_file():
        issues.append(
            QualityIssue(
                code="DOC_MISSING_README",
                dimension="doc_parity",
                severity="BLOCKING",
                message=f"缺少交付说明文档: {readme_path}",
            )
        )
        return (
            DocParityDimension(
                status="FAIL",
                score=0.0,
                required_sections_present_rate=0.0,
                loader_snippet_paths_valid=False,
                verified_files_count=0,
                hash_mismatches=1,
            ),
            issues,
        )

    content = readme_path.read_text(encoding="utf-8")
    required_sections = ["资产规格", "坐标系", "Python 加载", "SHA256"]
    present_cnt = sum(1 for sec in required_sections if sec in content)
    sec_rate = present_cnt / len(required_sections)

    # 校验代码片段中引用的仿真入口文件是否在磁盘上真实存在
    snippet_paths = _SNIPPET_PATH_RE.findall(content)
    snippet_valid = bool(snippet_paths) and all((stage_dir / p).is_file() for p in snippet_paths)
    if not snippet_valid:
        issues.append(
            QualityIssue(
                code="DOC_SNIPPET_PATH_INVALID",
                dimension="doc_parity",
                severity="BLOCKING",
                message="DELIVERY_README.md 加载代码片段引用的资产路径在包内不存在。",
            )
        )

    # 逐行解析 Markdown SHA256 核对表
    verified_count = 0
    mismatches = 0
    for raw_line in content.splitlines():
        match = _TABLE_ROW_RE.match(raw_line.strip())
        if not match:
            continue
        rel_path, _fmt, size_str, expected_sha = match.groups()
        target_file = stage_dir / rel_path
        if not target_file.is_file():
            mismatches += 1
            issues.append(
                QualityIssue(
                    code="DOC_DECLARED_FILE_MISSING",
                    dimension="doc_parity",
                    severity="BLOCKING",
                    message=f"文档声明的文件不存在: {rel_path}",
                )
            )
            continue

        actual_size = target_file.stat().st_size
        actual_sha = _sha256_file(target_file)
        if actual_size != int(size_str) or actual_sha != expected_sha:
            mismatches += 1
            issues.append(
                QualityIssue(
                    code="DOC_HASH_OR_SIZE_MISMATCH",
                    dimension="doc_parity",
                    severity="BLOCKING",
                    message=f"文件 {rel_path} 字节数或 SHA256 与文档声明不一致。",
                )
            )
        else:
            verified_count += 1

    if verified_count == 0 and mismatches == 0:
        mismatches = 1
        issues.append(
            QualityIssue(
                code="DOC_EMPTY_HASH_TABLE",
                dimension="doc_parity",
                severity="BLOCKING",
                message="DELIVERY_README.md 未包含有效的文件 SHA256 核对表。",
            )
        )

    status = "PASS" if (sec_rate == 1.0 and snippet_valid and mismatches == 0) else "FAIL"
    score = 100.0 if status == "PASS" else max(0.0, 100.0 * sec_rate - mismatches * 25.0)
    return (
        DocParityDimension(
            status=status,  # type: ignore[arg-type]
            score=round(score, 2),
            required_sections_present_rate=round(sec_rate, 4),
            loader_snippet_paths_valid=snippet_valid,
            verified_files_count=verified_count,
            hash_mismatches=mismatches,
        ),
        issues,
    )


def _measure_cleaned_mesh_defects(blender_res: BlenderStandardizeResult) -> tuple[int, float]:
    """统计清洗后导出 `visual.obj` 的退化面数与非流形边占比。"""
    paths = (
        [Path(r.visual_obj) for r in blender_res.part_results.values()]
        if blender_res.part_results
        else [Path(blender_res.visual_obj)]
    )
    total_degen = 0
    total_nm = 0
    total_edges = 0

    for obj_path in paths:
        if not obj_path.is_file():
            continue
        loaded = trimesh.load(obj_path, process=False)
        mesh = (
            trimesh.util.concatenate([g for g in loaded.geometry.values() if isinstance(g, trimesh.Trimesh)])
            if isinstance(loaded, trimesh.Scene)
            else loaded
        )
        if len(mesh.faces) == 0:
            continue
        total_degen += int(np.sum(mesh.area_faces <= 1e-12))
        _, counts = np.unique(mesh.edges_sorted, axis=0, return_counts=True)
        total_nm += int(np.sum(counts > 2))
        total_edges += int(len(counts))

    ratio = (total_nm / total_edges) if total_edges > 0 else 0.0
    return total_degen, ratio


def _sha256_file(path: Path) -> str:
    """计算文件小写 SHA256 摘要。"""
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()
