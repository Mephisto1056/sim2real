#!/usr/bin/env python3
"""
模块名称：src/simdeliver/doctor/checker.py

功能概述：
    - 实现 Step 4a `Compatibility Doctor` 跨平台兼容诊断与自动修复器
    - 专治宿主机绝对路径残留、macOS→Linux 文件名大小写失配、贴图/网格断链及零质量/非正定惯量参数异常

对外接口清单 (Public Interfaces)：
    - Class `DoctorIssue`: 单条诊断发现的问题描述与修复状态
    - Class `DoctorReport`: 全包兼容诊断与自动修复汇总报告
    - Func `diagnose_and_fix(stage_dir: Path, auto_fix: bool = True) -> DoctorReport`: 扫描并可选自动修复目录内兼容问题

独立运行方式 (Standalone Execution)：
    python -m simdeliver.doctor.checker --dir deliveries/mug_001 --fix
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Literal

import numpy as np
from pydantic import Field
from pxr import Sdf, Usd, UsdValidation

from simdeliver.models.common import StrictModel

__all__ = [
    "DoctorIssue",
    "DoctorReport",
    "diagnose_and_fix",
    "run_usd_compliance_check",
    "build_arg_parser",
    "main",
]

logger = logging.getLogger(__name__)

MIN_SAFE_MASS_KG = 0.01
MIN_SAFE_INERTIA_KG_M2 = 1e-6
_WINDOWS_ABS_RE = re.compile(r"^[A-Za-z]:[\\/]")
_MTL_TEX_PREFIXES = ("map_ka", "map_kd", "map_ks", "map_ke", "map_ns", "map_d", "map_bump", "bump", "norm", "disp")


class DoctorIssue(StrictModel):
    """Compatibility Doctor 检出的单条兼容问题记录。"""

    code: str = Field(min_length=1)
    file_path: str = Field(min_length=1)
    severity: Literal["ERROR", "WARNING"]
    message: str = Field(min_length=1)
    fixed: bool = False
    fix_action: str | None = None


class DoctorReport(StrictModel):
    """Compatibility Doctor 全量诊断与修复结果。"""

    stage_dir: str = Field(min_length=1)
    issues_found: int = Field(ge=0)
    issues_fixed: int = Field(ge=0)
    unfixable_issues: int = Field(ge=0)
    is_healthy: bool
    issues: list[DoctorIssue] = Field(default_factory=list)


def diagnose_and_fix(stage_dir: Path, auto_fix: bool = True) -> DoctorReport:
    """对标准化/导出产物目录执行跨平台路径、贴图引用与物理惯量诊断及自动修复。

    Args:
        stage_dir: 资产交付工作目录（包含 `visual/`、`textures/`、`collisions/`、`urdf/`、`mjcf/`）。
        auto_fix: 为 True 时自动修正可恢复的大小写失配、绝对路径与非正定惯量。

    Returns:
        DoctorReport: 诊断与修复明细报告。
    """
    resolved = stage_dir.resolve()
    issues: list[DoctorIssue] = []

    if not resolved.is_dir():
        issues.append(
            DoctorIssue(
                code="MISSING_STAGE_DIR",
                file_path=str(resolved),
                severity="ERROR",
                message=f"目标目录不存在: {resolved}",
                fixed=False,
            )
        )
        return DoctorReport(
            stage_dir=str(resolved),
            issues_found=1,
            issues_fixed=0,
            unfixable_issues=1,
            is_healthy=False,
            issues=issues,
        )

    for mtl_path in sorted(resolved.rglob("*.mtl")):
        issues.extend(_check_and_fix_mtl(mtl_path, resolved, auto_fix=auto_fix))

    for urdf_path in sorted(resolved.rglob("*.urdf")):
        issues.extend(_check_and_fix_urdf(urdf_path, resolved, auto_fix=auto_fix))

    for mjcf_path in sorted(resolved.rglob("*.xml")):
        if mjcf_path.name == "scene.xml" or mjcf_path.parent.name == "mjcf":
            issues.extend(_check_and_fix_mjcf(mjcf_path, resolved, auto_fix=auto_fix))

    for usd_path in sorted(resolved.rglob("*.usd*")):
        if usd_path.suffix.lower() in {".usda", ".usdc", ".usd"}:
            issues.extend(_check_and_fix_usd(usd_path, resolved, auto_fix=auto_fix))
            issues.extend(run_usd_compliance_check(usd_path))

    for glb_path in sorted(resolved.rglob("*.glb")):
        issues.extend(_check_gltf_validator(glb_path))

    fixed_count = sum(1 for item in issues if item.fixed)
    unfixable = sum(1 for item in issues if not item.fixed and item.severity == "ERROR")
    return DoctorReport(
        stage_dir=str(resolved),
        issues_found=len(issues),
        issues_fixed=fixed_count,
        unfixable_issues=unfixable,
        is_healthy=unfixable == 0,
        issues=issues,
    )


def _is_abs_ref(ref: str) -> bool:
    """判断路径引用是否为绝对路径（POSIX `/` 或 Windows 盘符）。"""
    return ref.startswith("/") or bool(_WINDOWS_ABS_RE.match(ref))


def _resolve_exact_case(base_dir: Path, rel_ref: str) -> tuple[bool, bool, Path | None]:
    """逐级校验相对路径在大小写敏感文件系统下的存在性，并返回真实磁盘路径。"""
    normalized = rel_ref.replace("\\", "/")
    parts = [p for p in Path(normalized).parts if p not in (".", "")]
    current = base_dir
    case_mismatch = False

    for part in parts:
        if part == "..":
            current = current.parent
            if not current.exists():
                return False, False, None
            continue
        if not current.is_dir():
            return False, False, None
        entries = {entry.name: entry for entry in current.iterdir()}
        if part in entries:
            current = entries[part]
            continue
        lower_map = {name.lower(): entry for name, entry in entries.items()}
        matched = lower_map.get(part.lower())
        if matched is None:
            return False, False, None
        case_mismatch = True
        current = matched

    return True, case_mismatch, current


def _find_candidate_in_stage(stage_dir: Path, filename: str) -> Path | None:
    """在 `stage_dir` 下忽略大小写搜索同名文件（用于挽救宿主机绝对路径残留）。"""
    target_lower = filename.lower()
    for candidate in stage_dir.rglob("*"):
        if candidate.is_file() and candidate.name.lower() == target_lower:
            return candidate
    return None


def _relpath_posix(from_dir: Path, target_file: Path) -> str:
    """计算从 `from_dir` 到 `target_file` 的标准 POSIX 相对路径。"""
    import os

    return Path(os.path.relpath(target_file.resolve(), from_dir.resolve())).as_posix()


def _check_and_fix_mtl(mtl_path: Path, stage_dir: Path, auto_fix: bool) -> list[DoctorIssue]:
    """检查并修复 `.mtl` 中的绝对路径与大小写失配贴图引用。"""
    issues: list[DoctorIssue] = []
    lines = mtl_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    modified = False

    for idx, raw_line in enumerate(lines):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        tokens = stripped.split(maxsplit=1)
        if len(tokens) != 2 or tokens[0].lower() not in _MTL_TEX_PREFIXES:
            continue

        arg_parts = tokens[1].split()
        if not arg_parts:
            continue
        ref = arg_parts[-1]

        if _is_abs_ref(ref):
            candidate = _find_candidate_in_stage(stage_dir, Path(ref.replace("\\", "/")).name)
            fixed = False
            action = None
            if auto_fix and candidate is not None:
                rel_new = _relpath_posix(mtl_path.parent, candidate)
                arg_parts[-1] = rel_new
                lines[idx] = f"{tokens[0]} {' '.join(arg_parts)}"
                modified = True
                fixed = True
                action = f"已将绝对路径替换为相对路径: {rel_new}"
            issues.append(
                DoctorIssue(
                    code="ABSOLUTE_TEXTURE_PATH",
                    file_path=str(mtl_path),
                    severity="ERROR",
                    message=f"MTL 包含宿主机绝对路径引用: {ref}",
                    fixed=fixed,
                    fix_action=action,
                )
            )
            continue

        exists, mismatched, real_path = _resolve_exact_case(mtl_path.parent, ref)
        if not exists:
            issues.append(
                DoctorIssue(
                    code="MISSING_TEXTURE_FILE",
                    file_path=str(mtl_path),
                    severity="ERROR",
                    message=f"MTL 引用的贴图文件不存在: {ref}",
                    fixed=False,
                )
            )
        elif mismatched and real_path is not None:
            fixed = False
            action = None
            if auto_fix:
                rel_new = _relpath_posix(mtl_path.parent, real_path)
                arg_parts[-1] = rel_new
                lines[idx] = f"{tokens[0]} {' '.join(arg_parts)}"
                modified = True
                fixed = True
                action = f"已修正大小写失配路径: {ref} -> {rel_new}"
            issues.append(
                DoctorIssue(
                    code="LINUX_CASE_MISMATCH",
                    file_path=str(mtl_path),
                    severity="ERROR",
                    message=f"MTL 贴图路径在大小写敏感文件系统 (Linux) 下将断链: {ref}",
                    fixed=fixed,
                    fix_action=action,
                )
            )

    if modified:
        mtl_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return issues


def _check_and_fix_urdf(urdf_path: Path, stage_dir: Path, auto_fix: bool) -> list[DoctorIssue]:
    """检查并修复 `.urdf` 中的网格路径与质量/惯量参数异常。"""
    issues: list[DoctorIssue] = []
    tree = ET.parse(urdf_path)
    root = tree.getroot()
    modified = False

    for mesh_el in root.findall(".//mesh"):
        ref = mesh_el.attrib.get("filename", "")
        if not ref:
            continue
        issue, new_ref = _inspect_mesh_ref(urdf_path, stage_dir, ref, auto_fix=auto_fix)
        if issue is not None:
            issues.append(issue)
            if new_ref is not None:
                mesh_el.attrib["filename"] = new_ref
                modified = True

    for mass_el in root.findall(".//inertial/mass"):
        try:
            val = float(mass_el.attrib.get("value", "0"))
        except ValueError:
            val = 0.0
        if val <= 0.0:
            fixed = False
            action = None
            if auto_fix:
                mass_el.attrib["value"] = f"{MIN_SAFE_MASS_KG:.6f}"
                modified = True
                fixed = True
                action = f"已将零/负质量修正为安全下限 {MIN_SAFE_MASS_KG} kg"
            issues.append(
                DoctorIssue(
                    code="NON_POSITIVE_MASS",
                    file_path=str(urdf_path),
                    severity="ERROR",
                    message=f"URDF 存在非正质量: {val}",
                    fixed=fixed,
                    fix_action=action,
                )
            )

    for inertia_el in root.findall(".//inertial/inertia"):
        ixx = float(inertia_el.attrib.get("ixx", "0"))
        iyy = float(inertia_el.attrib.get("iyy", "0"))
        izz = float(inertia_el.attrib.get("izz", "0"))
        ixy = float(inertia_el.attrib.get("ixy", "0"))
        ixz = float(inertia_el.attrib.get("ixz", "0"))
        iyz = float(inertia_el.attrib.get("iyz", "0"))
        mat = np.array([[ixx, ixy, ixz], [ixy, iyy, iyz], [ixz, iyz, izz]], dtype=np.float64)
        if not _is_valid_inertia_matrix(mat):
            fixed = False
            action = None
            if auto_fix:
                fixed_mat = _project_positive_definite_inertia(mat)
                inertia_el.attrib["ixx"] = f"{fixed_mat[0, 0]:.8f}"
                inertia_el.attrib["iyy"] = f"{fixed_mat[1, 1]:.8f}"
                inertia_el.attrib["izz"] = f"{fixed_mat[2, 2]:.8f}"
                inertia_el.attrib["ixy"] = f"{fixed_mat[0, 1]:.8f}"
                inertia_el.attrib["ixz"] = f"{fixed_mat[0, 2]:.8f}"
                inertia_el.attrib["iyz"] = f"{fixed_mat[1, 2]:.8f}"
                modified = True
                fixed = True
                action = "已修正非正定或违反三角不等式的 URDF 惯量张量"
            issues.append(
                DoctorIssue(
                    code="NON_POSITIVE_INERTIA",
                    file_path=str(urdf_path),
                    severity="ERROR",
                    message=f"URDF 惯量张量非正定或违反主惯量三角不等式: diag={[ixx, iyy, izz]}",
                    fixed=fixed,
                    fix_action=action,
                )
            )

    if modified:
        ET.indent(root, space="  ")
        tree.write(urdf_path, encoding="utf-8", xml_declaration=True)
    return issues


def _check_and_fix_mjcf(mjcf_path: Path, stage_dir: Path, auto_fix: bool) -> list[DoctorIssue]:
    """检查并修复 MJCF `scene.xml` 中的网格路径与质量/惯量参数异常。"""
    issues: list[DoctorIssue] = []
    tree = ET.parse(mjcf_path)
    root = tree.getroot()
    modified = False

    compiler = root.find("compiler")
    meshdir = compiler.attrib.get("meshdir", ".") if compiler is not None else "."
    mesh_base = (mjcf_path.parent / meshdir).resolve()

    for mesh_el in root.findall(".//asset/mesh"):
        ref = mesh_el.attrib.get("file", "")
        if not ref:
            continue
        issue, new_ref = _inspect_mesh_ref(mjcf_path, stage_dir, ref, auto_fix=auto_fix, base_override=mesh_base)
        if issue is not None:
            issues.append(issue)
            if new_ref is not None:
                mesh_el.attrib["file"] = new_ref
                modified = True

    for inertial_el in root.findall(".//inertial"):
        try:
            mass_val = float(inertial_el.attrib.get("mass", "0"))
        except ValueError:
            mass_val = 0.0
        if mass_val <= 0.0:
            fixed = False
            action = None
            if auto_fix:
                inertial_el.attrib["mass"] = f"{MIN_SAFE_MASS_KG:.6f}"
                modified = True
                fixed = True
                action = f"已将 MJCF 非正质量修正为 {MIN_SAFE_MASS_KG} kg"
            issues.append(
                DoctorIssue(
                    code="NON_POSITIVE_MASS",
                    file_path=str(mjcf_path),
                    severity="ERROR",
                    message=f"MJCF 存在非正质量: {mass_val}",
                    fixed=fixed,
                    fix_action=action,
                )
            )

        if "fullinertia" in inertial_el.attrib:
            vals = [float(x) for x in inertial_el.attrib["fullinertia"].split()]
            if len(vals) == 6:
                ixx, iyy, izz, ixy, ixz, iyz = vals
                mat = np.array([[ixx, ixy, ixz], [ixy, iyy, iyz], [ixz, iyz, izz]], dtype=np.float64)
                if not _is_valid_inertia_matrix(mat):
                    fixed = False
                    action = None
                    if auto_fix:
                        fm = _project_positive_definite_inertia(mat)
                        inertial_el.attrib["fullinertia"] = (
                            f"{fm[0, 0]:.8f} {fm[1, 1]:.8f} {fm[2, 2]:.8f} "
                            f"{fm[0, 1]:.8f} {fm[0, 2]:.8f} {fm[1, 2]:.8f}"
                        )
                        modified = True
                        fixed = True
                        action = "已修正 MJCF fullinertia 为严格正定"
                    issues.append(
                        DoctorIssue(
                            code="NON_POSITIVE_INERTIA",
                            file_path=str(mjcf_path),
                            severity="ERROR",
                            message=f"MJCF fullinertia 非正定或违反三角不等式: {vals}",
                            fixed=fixed,
                            fix_action=action,
                        )
                    )

        if "diaginertia" in inertial_el.attrib:
            vals = [float(x) for x in inertial_el.attrib["diaginertia"].split()]
            if len(vals) == 3:
                mat = np.diag(vals)
                if not _is_valid_inertia_matrix(mat):
                    fixed = False
                    action = None
                    if auto_fix:
                        fm = _project_positive_definite_inertia(mat)
                        inertial_el.attrib["diaginertia"] = f"{fm[0, 0]:.8f} {fm[1, 1]:.8f} {fm[2, 2]:.8f}"
                        modified = True
                        fixed = True
                        action = "已修正 MJCF diaginertia 为严格正定"
                    issues.append(
                        DoctorIssue(
                            code="NON_POSITIVE_INERTIA",
                            file_path=str(mjcf_path),
                            severity="ERROR",
                            message=f"MJCF diaginertia 非正定或违反三角不等式: {vals}",
                            fixed=fixed,
                            fix_action=action,
                        )
                    )

    if modified:
        ET.indent(root, space="  ")
        tree.write(mjcf_path, encoding="utf-8", xml_declaration=True)
    return issues


def _inspect_mesh_ref(
    doc_path: Path,
    stage_dir: Path,
    ref: str,
    auto_fix: bool,
    base_override: Path | None = None,
) -> tuple[DoctorIssue | None, str | None]:
    """检查单个仿真描述文件中的网格引用路径，并在 `auto_fix=True` 时返回修复后的相对路径。"""
    base_dir = base_override or doc_path.parent
    if _is_abs_ref(ref):
        candidate = _find_candidate_in_stage(stage_dir, Path(ref.replace("\\", "/")).name)
        if auto_fix and candidate is not None:
            rel_new = _relpath_posix(base_dir, candidate)
            return (
                DoctorIssue(
                    code="ABSOLUTE_MESH_PATH",
                    file_path=str(doc_path),
                    severity="ERROR",
                    message=f"包含绝对网格路径: {ref}",
                    fixed=True,
                    fix_action=f"已替换为相对路径: {rel_new}",
                ),
                rel_new,
            )
        return (
            DoctorIssue(
                code="ABSOLUTE_MESH_PATH",
                file_path=str(doc_path),
                severity="ERROR",
                message=f"包含绝对网格路径且无法在仓内匹配: {ref}",
                fixed=False,
            ),
            None,
        )

    exists, mismatched, real_path = _resolve_exact_case(base_dir, ref)
    if not exists:
        return (
            DoctorIssue(
                code="MISSING_MESH_FILE",
                file_path=str(doc_path),
                severity="ERROR",
                message=f"引用的网格文件不存在: {ref}",
                fixed=False,
            ),
            None,
        )
    if mismatched and real_path is not None:
        if auto_fix:
            rel_new = _relpath_posix(base_dir, real_path)
            return (
                DoctorIssue(
                    code="LINUX_CASE_MISMATCH",
                    file_path=str(doc_path),
                    severity="ERROR",
                    message=f"网格路径大小写失配: {ref}",
                    fixed=True,
                    fix_action=f"已修正大小写: {ref} -> {rel_new}",
                ),
                rel_new,
            )
        return (
            DoctorIssue(
                code="LINUX_CASE_MISMATCH",
                file_path=str(doc_path),
                severity="ERROR",
                message=f"网格路径大小写失配: {ref}",
                fixed=False,
            ),
            None,
        )
    return None, None


def _is_valid_inertia_matrix(mat: np.ndarray) -> bool:
    """校验 3x3 惯量张量是否严格正定且满足主惯量三角不等式 (I1 + I2 > I3)。"""
    sym = 0.5 * (mat + mat.T)
    eigvals = np.linalg.eigvalsh(sym)
    if np.any(eigvals <= 0.0):
        return False
    s = np.sort(eigvals)
    return bool(s[0] + s[1] > s[2])


def _project_positive_definite_inertia(mat: np.ndarray) -> np.ndarray:
    """将非正定或违反三角不等式的 3x3 惯量张量投影到合法物理正定空间。"""
    sym = 0.5 * (mat + mat.T)
    eigvals, eigvecs = np.linalg.eigh(sym)
    clamped = np.maximum(eigvals, MIN_SAFE_INERTIA_KG_M2)
    order = np.argsort(clamped)
    # 若最小两个主惯量之和仍不大于最大主惯量，则等比例抬升最小特征值满足三角不等式
    if clamped[order[0]] + clamped[order[1]] <= clamped[order[2]]:
        deficit = clamped[order[2]] - (clamped[order[0]] + clamped[order[1]]) + MIN_SAFE_INERTIA_KG_M2
        clamped[order[0]] += 0.5 * deficit
        clamped[order[1]] += 0.5 * deficit
    fixed = eigvecs @ np.diag(clamped) @ eigvecs.T
    return 0.5 * (fixed + fixed.T)


def _check_and_fix_usd(usd_path: Path, stage_dir: Path, auto_fix: bool) -> list[DoctorIssue]:
    """检查并修复 OpenUSD (`.usda`/`.usdc`) 中的 AssetPath 贴图/引用断链、绝对路径与大小写失配。"""
    issues: list[DoctorIssue] = []
    try:
        stage = Usd.Stage.Open(str(usd_path))
    except Exception as exc:
        issues.append(
            DoctorIssue(
                code="USD_OPEN_FAILED",
                file_path=str(usd_path),
                severity="ERROR",
                message=f"无法打开 USD Stage: {exc}",
                fixed=False,
            )
        )
        return issues

    if stage is None:
        return issues

    modified = False
    for prim in stage.Traverse():
        for attr in prim.GetAttributes():
            val = attr.Get()
            if not isinstance(val, Sdf.AssetPath) or not val.path:
                continue
            ref = val.path
            if _is_abs_ref(ref):
                candidate = _find_candidate_in_stage(stage_dir, Path(ref.replace("\\", "/")).name)
                fixed = False
                action = None
                if auto_fix and candidate is not None:
                    rel_new = _relpath_posix(usd_path.parent, candidate)
                    attr.Set(Sdf.AssetPath(rel_new))
                    modified = True
                    fixed = True
                    action = f"已将 USD 绝对引用替换为相对路径: {rel_new}"
                issues.append(
                    DoctorIssue(
                        code="ABSOLUTE_TEXTURE_PATH",
                        file_path=str(usd_path),
                        severity="ERROR",
                        message=f"USD Prim {prim.GetPath()} 包含宿主机绝对路径: {ref}",
                        fixed=fixed,
                        fix_action=action,
                    )
                )
                continue

            exists, mismatched, real_path = _resolve_exact_case(usd_path.parent, ref)
            if not exists:
                issues.append(
                    DoctorIssue(
                        code="MISSING_TEXTURE_FILE",
                        file_path=str(usd_path),
                        severity="ERROR",
                        message=f"USD Prim {prim.GetPath()} 引用的外部资源不存在: {ref}",
                        fixed=False,
                    )
                )
            elif mismatched and real_path is not None:
                fixed = False
                action = None
                if auto_fix:
                    rel_new = _relpath_posix(usd_path.parent, real_path)
                    attr.Set(Sdf.AssetPath(rel_new))
                    modified = True
                    fixed = True
                    action = f"已修正 USD 引用大小写失配: {ref} -> {rel_new}"
                issues.append(
                    DoctorIssue(
                        code="LINUX_CASE_MISMATCH",
                        file_path=str(usd_path),
                        severity="ERROR",
                        message=f"USD 引用路径在 Linux 下大小写失配: {ref}",
                        fixed=fixed,
                        fix_action=action,
                    )
                )

    if modified:
        stage.GetRootLayer().Save()
    return issues


def run_usd_compliance_check(usd_path: Path) -> list[DoctorIssue]:
    """调用 Pixar 官方 `pxr.UsdValidation`（原 `usdchecker` 内核）执行 OpenUSD 合规性校验。

    说明：零新增外部依赖直接复用 `usd-core` 附带的 `UsdValidation.ValidationRegistry`，
    后续如需扩展 NVIDIA `usd-validation-nvidia` 插件规则，只需在同一 Registry 加载对应插件即可。
    """
    issues: list[DoctorIssue] = []
    try:
        stage = Usd.Stage.Open(str(usd_path))
    except Exception as exc:
        issues.append(
            DoctorIssue(
                code="USD_COMPLIANCE_ERROR",
                file_path=str(usd_path),
                severity="ERROR",
                message=f"UsdValidation 无法加载 Stage: {exc}",
                fixed=False,
            )
        )
        return issues

    if stage is None:
        return issues

    registry = UsdValidation.ValidationRegistry()
    validators = []
    for meta in registry.GetAllValidatorMetadata():
        validator = registry.GetOrLoadValidatorByName(meta.name)
        if validator is not None:
            validators.append(validator)

    if not validators:
        return issues

    ctx = UsdValidation.ValidationContext(validators)
    for err in ctx.Validate(stage):
        err_type = err.GetType()
        if err_type == UsdValidation.ValidationErrorType.Error:
            issues.append(
                DoctorIssue(
                    code="USD_COMPLIANCE_ERROR",
                    file_path=str(usd_path),
                    severity="ERROR",
                    message=f"[UsdValidation] {err.GetMessage()}",
                    fixed=False,
                )
            )
        elif err_type == UsdValidation.ValidationErrorType.Warn:
            issues.append(
                DoctorIssue(
                    code="USD_COMPLIANCE_WARN",
                    file_path=str(usd_path),
                    severity="WARNING",
                    message=f"[UsdValidation] {err.GetMessage()}",
                    fixed=False,
                )
            )
    return issues


def _check_gltf_validator(glb_path: Path) -> list[DoctorIssue]:
    """若系统安装 Khronos `gltf_validator`，对 `.glb` 执行官方规范校验（未安装则跳过）。"""
    bin_path = shutil.which("gltf_validator")
    if not bin_path:
        return []
    proc = subprocess.run([bin_path, "-o", "-p", str(glb_path)], capture_output=True, text=True, check=False)
    if proc.returncode == 0:
        return []
    try:
        payload = json.loads(proc.stdout or "{}")
        num_errors = int(payload.get("issues", {}).get("numErrors", 1))
    except Exception:
        num_errors = 1
    if num_errors <= 0:
        return []
    return [
        DoctorIssue(
            code="GLTF_VALIDATOR_ERROR",
            file_path=str(glb_path),
            severity="ERROR",
            message=f"Khronos glTF-Validator 发现 {num_errors} 处规范错误",
            fixed=False,
        )
    ]


def build_arg_parser() -> argparse.ArgumentParser:
    """构建独立运行参数解析器。"""
    parser = argparse.ArgumentParser(
        prog="simdeliver-doctor",
        description="Step 4a: Compatibility Doctor 跨平台兼容诊断与自动修复工具",
    )
    parser.add_argument("--dir", "-d", type=Path, required=True, help="待检查的资产交付目录")
    parser.add_argument("--no-fix", action="store_true", help="仅诊断不自动修复")
    return parser


def main(argv: list[str] | None = None) -> int:
    """独立命令行入口。"""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    report = diagnose_and_fix(args.dir, auto_fix=not args.no_fix)
    print(report.model_dump_json(indent=2))
    return 0 if report.is_healthy else 1


if __name__ == "__main__":
    raise SystemExit(main())
