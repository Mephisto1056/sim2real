"""
模块名称：src/simdeliver/ingest/sniffer.py

功能概述：
    - 负责上游粗模的单位尺度异常嗅探（自动识别米 / 厘米 / 毫米误用并推荐缩放系数）
    - 负责 .obj/.mtl、.gltf/.glb、.ply 关联贴图与材质引用完整性检查及跨平台大小写敏感预检

对外接口清单 (Public Interfaces)：
    - Func `sniff_unit_and_scale(extents_raw: Sequence[float], category: AssetCategory = "tabletop") -> UnitSniffResult`
    - Func `check_texture_and_material_links(input_path: Path) -> TextureLinkReport`

独立运行方式 (Standalone Execution)：
    纯库模块，通过 import 调用。
"""

from __future__ import annotations

import json
import logging
import re
import struct
from collections.abc import Sequence
from pathlib import Path

from simdeliver.ingest.models import TextureLinkReport, UnitSniffResult
from simdeliver.models.common import AssetCategory

__all__ = [
    "sniff_unit_and_scale",
    "check_texture_and_material_links",
]

logger = logging.getLogger(__name__)

# 常见桌面物品与家具的尺度阈值（原始数值），用于区分 meter / centimeter / millimeter
_TABLETOP_CM_MIN_EXTENT = 5.0
_TABLETOP_MM_MIN_EXTENT = 50.0
_FURNITURE_CM_MIN_EXTENT = 20.0
_FURNITURE_MM_MIN_EXTENT = 250.0

_MTL_TEXTURE_KEYWORDS = frozenset(
    {
        "map_ka",
        "map_kd",
        "map_ks",
        "map_ke",
        "map_ns",
        "map_d",
        "map_bump",
        "bump",
        "disp",
        "decal",
        "norm",
        "map_pm",
        "map_pr",
        "map_ps",
    }
)
_WINDOWS_ABS_PATTERN = re.compile(r"^[A-Za-z]:[\\/]")


def sniff_unit_and_scale(
    extents_raw: Sequence[float],
    category: AssetCategory = "tabletop",
) -> UnitSniffResult:
    """根据包围盒尺寸与资产分类嗅探原始单位，并给出转为米制 (m) 的推荐缩放系数。

    Args:
        extents_raw: 原始坐标系下包围盒三轴尺寸 `[dx, dy, dz]`。
        category: 资产分类（`tabletop` / `articulated_furniture` / `scene` / `other`）。

    Returns:
        UnitSniffResult: 包含推断单位、缩放系数、原始最大边长与预估米制尺寸的嗅探结果。
    """
    max_extent = float(max(extents_raw)) if extents_raw else 0.0
    if max_extent <= 0.0:
        return UnitSniffResult(
            detected_unit="meter",
            recommended_scale_factor=1.0,
            max_extent_raw=0.0,
            estimated_max_extent_m=0.0,
            confidence="low",
            reason="包围盒最大边长为 0，无法可靠判断原始单位，默认按 meter (m) 处理。",
        )

    # 场景级资产天然可达数十米，仅当尺寸异常超过 200 时才判定为非米制
    if category == "scene":
        if max_extent > 200.0:
            return UnitSniffResult(
                detected_unit="millimeter",
                recommended_scale_factor=0.001,
                max_extent_raw=max_extent,
                estimated_max_extent_m=round(max_extent * 0.001, 6),
                confidence="medium",
                reason=f"场景包围盒最大边长 {max_extent:.2f} 超过 200，推测为 millimeter (mm) 导出。",
            )
        return UnitSniffResult(
            detected_unit="meter",
            recommended_scale_factor=1.0,
            max_extent_raw=max_extent,
            estimated_max_extent_m=round(max_extent, 6),
            confidence="high",
            reason=f"场景包围盒最大边长 {max_extent:.3f} 处于正常米制 (m) 区间。",
        )

    # 可动家具（如柜子、桌椅）通常为 0.3m ~ 3.0m；80cm 对应 80，800mm 对应 800
    if category == "articulated_furniture":
        if max_extent > _FURNITURE_MM_MIN_EXTENT:
            return UnitSniffResult(
                detected_unit="millimeter",
                recommended_scale_factor=0.001,
                max_extent_raw=max_extent,
                estimated_max_extent_m=round(max_extent * 0.001, 6),
                confidence="high",
                reason=(
                    f"家具包围盒最大边长 {max_extent:.2f} > {_FURNITURE_MM_MIN_EXTENT}，"
                    "判定为 millimeter (mm) 误用，建议缩放 0.001 转为米制 (m)。"
                ),
            )
        if max_extent > _FURNITURE_CM_MIN_EXTENT:
            return UnitSniffResult(
                detected_unit="centimeter",
                recommended_scale_factor=0.01,
                max_extent_raw=max_extent,
                estimated_max_extent_m=round(max_extent * 0.01, 6),
                confidence="medium",
                reason=(
                    f"家具包围盒最大边长 {max_extent:.2f} 处于 "
                    f"({_FURNITURE_CM_MIN_EXTENT}, {_FURNITURE_MM_MIN_EXTENT}]，推测为 centimeter (cm)。"
                ),
            )
        return UnitSniffResult(
            detected_unit="meter",
            recommended_scale_factor=1.0,
            max_extent_raw=max_extent,
            estimated_max_extent_m=round(max_extent, 6),
            confidence="high",
            reason=f"家具包围盒最大边长 {max_extent:.3f} 符合标准米制 (m)。",
        )

    # 桌面单品（马克杯、盒子等）通常在 0.05m ~ 0.8m；50mm~500mm 会表现为 50~500
    if max_extent > _TABLETOP_MM_MIN_EXTENT:
        return UnitSniffResult(
            detected_unit="millimeter",
            recommended_scale_factor=0.001,
            max_extent_raw=max_extent,
            estimated_max_extent_m=round(max_extent * 0.001, 6),
            confidence="high",
            reason=(
                f"桌面单品包围盒最大边长 {max_extent:.2f} > {_TABLETOP_MM_MIN_EXTENT}，"
                "判定为 millimeter (mm) 误用，建议缩放 0.001 转为米制 (m)。"
            ),
        )
    if max_extent > _TABLETOP_CM_MIN_EXTENT:
        return UnitSniffResult(
            detected_unit="centimeter",
            recommended_scale_factor=0.01,
            max_extent_raw=max_extent,
            estimated_max_extent_m=round(max_extent * 0.01, 6),
            confidence="medium",
            reason=(
                f"桌面单品包围盒最大边长 {max_extent:.2f} 处于 "
                f"({_TABLETOP_CM_MIN_EXTENT}, {_TABLETOP_MM_MIN_EXTENT}]，推测为 centimeter (cm)。"
            ),
        )

    return UnitSniffResult(
        detected_unit="meter",
        recommended_scale_factor=1.0,
        max_extent_raw=max_extent,
        estimated_max_extent_m=round(max_extent, 6),
        confidence="high",
        reason=f"桌面单品包围盒最大边长 {max_extent:.3f} 符合标准米制 (m)。",
    )


def check_texture_and_material_links(input_path: Path) -> TextureLinkReport:
    """检查网格文件关联的材质、外部贴图路径完整性与跨平台大小写一致性。

    Args:
        input_path: 待检查的网格文件路径（支持 `.obj` / `.gltf` / `.glb` / `.ply`）。

    Returns:
        TextureLinkReport: 贴图引用、缺失、绝对路径及大小写失配明细。
    """
    ext = input_path.suffix.lower()
    if ext == ".obj":
        return _check_obj_links(input_path)
    if ext == ".gltf":
        return _check_gltf_links(input_path)
    if ext == ".glb":
        return _check_glb_links(input_path)
    if ext == ".ply":
        return _check_ply_links(input_path)

    return TextureLinkReport(is_complete=True)


def _is_absolute_ref(ref: str) -> bool:
    """判断贴图/材质引用是否为绝对路径（兼容 POSIX 与 Windows 盘符路径）。"""
    return ref.startswith("/") or bool(_WINDOWS_ABS_PATTERN.match(ref))


def _check_exact_case_exists(base_dir: Path, rel_ref: str) -> tuple[bool, bool]:
    """逐级校验相对路径在大小写敏感文件系统（Linux）下的存在性。

    说明：macOS 默认 APFS 大小写不敏感，`Path.exists()` 会放行 `Textures/Wood.png`
    与实际 `textures/wood.png` 的差异，导致包发往 Linux 仿真容器后贴图断链。
    本函数逐级遍历目录真实条目名称以提前拦截该隐患。

    Returns:
        tuple[bool, bool]: `(exists_any_case, has_case_mismatch)`。
    """
    normalized = rel_ref.replace("\\", "/")
    parts = [p for p in Path(normalized).parts if p not in (".", "")]
    current = base_dir
    case_mismatch = False

    for part in parts:
        if part == "..":
            current = current.parent
            if not current.exists():
                return False, False
            continue
        if not current.is_dir():
            return False, False
        entries = {entry.name: entry for entry in current.iterdir()}
        if part in entries:
            current = entries[part]
            continue
        # 大小写精确匹配失败时，尝试不区分大小写回退以识别“大小写失配”
        lower_map = {name.lower(): entry for name, entry in entries.items()}
        matched = lower_map.get(part.lower())
        if matched is None:
            return False, False
        case_mismatch = True
        current = matched

    return True, case_mismatch


def _record_reference(
    base_dir: Path,
    ref: str,
    referenced: list[str],
    missing: list[str],
    absolute: list[str],
    case_mismatch: list[str],
) -> None:
    """记录单条外部资源引用并执行存在性与大小写检查。"""
    referenced.append(ref)
    if _is_absolute_ref(ref):
        absolute.append(ref)
        if not Path(ref).exists():
            missing.append(ref)
        return

    exists, mismatched = _check_exact_case_exists(base_dir, ref)
    if not exists:
        missing.append(ref)
    elif mismatched:
        case_mismatch.append(ref)


def _check_obj_links(obj_path: Path) -> TextureLinkReport:
    """解析 `.obj` 中的 `mtllib` 与 `.mtl` 中的贴图引用。"""
    mtl_files_checked: list[str] = []
    referenced: list[str] = []
    missing: list[str] = []
    absolute: list[str] = []
    case_mismatch: list[str] = []

    mtl_refs: list[str] = []
    with obj_path.open("r", encoding="utf-8", errors="ignore") as f:
        for raw_line in f:
            line = raw_line.strip()
            if line.startswith("mtllib "):
                mtl_rel = line[len("mtllib ") :].strip()
                if mtl_rel:
                    mtl_refs.append(mtl_rel)

    for mtl_rel in mtl_refs:
        _record_reference(
            obj_path.parent,
            mtl_rel,
            referenced,
            missing,
            absolute,
            case_mismatch,
        )
        mtl_path = Path(mtl_rel) if _is_absolute_ref(mtl_rel) else (obj_path.parent / mtl_rel)
        if not mtl_path.is_file():
            continue
        mtl_files_checked.append(mtl_rel)
        with mtl_path.open("r", encoding="utf-8", errors="ignore") as mf:
            for raw_line in mf:
                stripped = raw_line.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                tokens = stripped.split(maxsplit=1)
                if len(tokens) != 2:
                    continue
                keyword, rest = tokens[0].lower(), tokens[1].strip()
                if keyword in _MTL_TEXTURE_KEYWORDS:
                    # 处理带 `-bm 1.0 tex.png` 等参数的贴图行，取最后一个非选项参数作为路径
                    tex_ref = _extract_mtl_tex_path(rest)
                    if tex_ref:
                        _record_reference(
                            mtl_path.parent,
                            tex_ref,
                            referenced,
                            missing,
                            absolute,
                            case_mismatch,
                        )

    is_complete = not (missing or absolute or case_mismatch)
    return TextureLinkReport(
        mtl_files_checked=mtl_files_checked,
        referenced_files=referenced,
        missing_files=missing,
        absolute_paths=absolute,
        case_mismatch_files=case_mismatch,
        embedded_texture_count=0,
        is_complete=is_complete,
    )


def _extract_mtl_tex_path(arg_str: str) -> str:
    """从 `.mtl` 贴图指令参数中提取文件名（跳过 `-s`、`-o`、`-bm` 等参数）。"""
    parts = arg_str.split()
    return parts[-1] if parts else ""


def _check_gltf_links(gltf_path: Path) -> TextureLinkReport:
    """检查 `.gltf` JSON 中的外部 `buffers` 与 `images` URI。"""
    referenced: list[str] = []
    missing: list[str] = []
    absolute: list[str] = []
    case_mismatch: list[str] = []
    embedded_count = 0

    try:
        payload = json.loads(gltf_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("解析 glTF JSON 失败 (%s): %s", gltf_path, exc)
        return TextureLinkReport(is_complete=False)

    for section in ("images", "buffers"):
        for item in payload.get(section, []):
            uri = item.get("uri")
            if not uri:
                if section == "images":
                    embedded_count += 1
                continue
            if uri.startswith("data:"):
                if section == "images":
                    embedded_count += 1
                continue
            _record_reference(
                gltf_path.parent,
                uri,
                referenced,
                missing,
                absolute,
                case_mismatch,
            )

    is_complete = not (missing or absolute or case_mismatch)
    return TextureLinkReport(
        referenced_files=referenced,
        missing_files=missing,
        absolute_paths=absolute,
        case_mismatch_files=case_mismatch,
        embedded_texture_count=embedded_count,
        is_complete=is_complete,
    )


def _check_glb_links(glb_path: Path) -> TextureLinkReport:
    """读取 `.glb` 二进制 JSON 块，统计内嵌纹理并检查是否存在外部 URI 引用。"""
    referenced: list[str] = []
    missing: list[str] = []
    absolute: list[str] = []
    case_mismatch: list[str] = []
    embedded_count = 0

    try:
        with glb_path.open("rb") as f:
            header = f.read(12)
            if len(header) < 12 or header[:4] != b"glTF":
                return TextureLinkReport(is_complete=True)
            chunk_len, chunk_type = struct.unpack("<II", f.read(8))
            if chunk_type != 0x4E4F534A:  # "JSON"
                return TextureLinkReport(is_complete=True)
            json_bytes = f.read(chunk_len)
        payload = json.loads(json_bytes.decode("utf-8"))
    except (OSError, struct.error, json.JSONDecodeError):
        return TextureLinkReport(is_complete=True)

    for img in payload.get("images", []):
        uri = img.get("uri")
        if not uri or uri.startswith("data:"):
            embedded_count += 1
        else:
            _record_reference(
                glb_path.parent,
                uri,
                referenced,
                missing,
                absolute,
                case_mismatch,
            )

    is_complete = not (missing or absolute or case_mismatch)
    return TextureLinkReport(
        referenced_files=referenced,
        missing_files=missing,
        absolute_paths=absolute,
        case_mismatch_files=case_mismatch,
        embedded_texture_count=embedded_count,
        is_complete=is_complete,
    )


def _check_ply_links(ply_path: Path) -> TextureLinkReport:
    """检查 `.ply` 文件头部的 `comment TextureFile` 外部贴图引用。"""
    referenced: list[str] = []
    missing: list[str] = []
    absolute: list[str] = []
    case_mismatch: list[str] = []

    with ply_path.open("rb") as f:
        for _ in range(64):
            line_bytes = f.readline()
            if not line_bytes:
                break
            line = line_bytes.decode("utf-8", errors="ignore").strip()
            if line == "end_header":
                break
            if line.startswith("comment TextureFile "):
                tex_ref = line[len("comment TextureFile ") :].strip()
                if tex_ref:
                    _record_reference(
                        ply_path.parent,
                        tex_ref,
                        referenced,
                        missing,
                        absolute,
                        case_mismatch,
                    )

    is_complete = not (missing or absolute or case_mismatch)
    return TextureLinkReport(
        referenced_files=referenced,
        missing_files=missing,
        absolute_paths=absolute,
        case_mismatch_files=case_mismatch,
        embedded_texture_count=0,
        is_complete=is_complete,
    )
