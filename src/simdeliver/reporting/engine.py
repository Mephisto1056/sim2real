"""
模块名称：src/simdeliver/reporting/engine.py

功能概述：
    - 实现 Step 5 契约与自动数据质量报告引擎：
      1. 自动生成并随包导出 JSON Schema（`schemas/*.schema.json`）与 `manifest.json`
      2. 自动生成客户交付规格与 Python 加载指南 `DELIVERY_README.md`（含全文件 SHA256 核对表）
      3. 汇总 Gate A/B/C 指标生成 `quality_report.json` 及图文并茂的 `QUALITY_REPORT.md` / `QUALITY_REPORT.html`

对外接口清单 (Public Interfaces)：
    - Func `compute_config_hash(qa_config: dict[str, Any]) -> str`: 计算管线配置确定性指纹
    - Func `build_and_write_manifest(...) -> tuple[Manifest, Path]`: 生成 `manifest.json` 与随包 Schema
    - Func `render_delivery_readme(manifest: Manifest, stage_dir: Path) -> Path`: 生成 `DELIVERY_README.md`
    - Func `build_and_write_quality_report(...) -> tuple[QualityReport, Path, Path, Path]`: 生成三格式质量报告

独立运行方式 (Standalone Execution)：
    纯库模块，通过 import 调用。
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from jinja2 import BaseLoader, Environment

from simdeliver import __version__
from simdeliver.blender_ops.models import BlenderStandardizeResult
from simdeliver.ingest.models import IngestBaselineReport
from simdeliver.models.common import CoordinateSystem, FileEntry, LineageInfo, QualityGrade, SemVerStr
from simdeliver.models.manifest import AssetMetadata, ExportEntries, JointSpec, Manifest, PhysicsSummary
from simdeliver.models.quality_report import (
    BeforeAfterComparison,
    CollisionDimension,
    CompatibilityDimension,
    CoordinateComparison,
    DocParityDimension,
    FacesComparison,
    FloatingComponentsComparison,
    GeometryDimension,
    PhysicsSmokeDimension,
    QualityDimensions,
    QualityIssue,
    QualityReport,
)
from simdeliver.models.schema_export import export_all_schemas
from simdeliver.qa_gate.gates import load_qa_config
from simdeliver.sim_export.models import SimExportResult
from simdeliver.sim_export.physics import load_material_densities

__all__ = [
    "compute_config_hash",
    "build_and_write_manifest",
    "render_delivery_readme",
    "render_quality_report_docs",
    "build_and_write_quality_report",
]

logger = logging.getLogger(__name__)

_EXCLUDE_FROM_MANIFEST_FILES = frozenset(
    {
        "blender_metrics.json",
        "manifest.json",
        "quality_report.json",
        "DELIVERY_README.md",
        "QUALITY_REPORT.md",
        "QUALITY_REPORT.html",
    }
)

_DELIVERY_README_TEMPLATE = """# {{ manifest.asset_id }} (`v{{ manifest.version }}`) 3D 仿真资产交付说明

> 由 **SimDeliver v{{ toolchain_version }}** 自动生成并经过三重物理/文档门禁校验。

## 1. 资产规格总表

| 属性项 | 数值 / 说明 |
| :--- | :--- |
| **Asset ID** | `{{ manifest.asset_id }}` |
| **版本号 (SemVer)** | `v{{ manifest.version }}` |
| **资产分类** | `{{ manifest.metadata.category }}` |
| **是否可动关节资产** | `{{ manifest.metadata.is_articulated }}` |
| **视觉三角面数** | `{{ manifest.metadata.visual_faces }}` |
| **CoACD 碰撞凸包数** | `{{ manifest.metadata.collision_hulls }}` |
| **包围盒尺寸 (m)** | `{{ manifest.metadata.bounding_box_m[0] }} × {{ manifest.metadata.bounding_box_m[1] }} × {{ manifest.metadata.bounding_box_m[2] }}` |
| **估算总质量 (kg)** | `{{ manifest.physics.total_mass_kg }}` |

## 2. 坐标系与物理参数说明

- **标准坐标系与单位**：`{{ manifest.metadata.coordinate_system }}` 右手坐标系，长度单位 **`{{ manifest.metadata.unit }}` (m)**，质量单位 **kg**，角度单位 **rad**。
- **原点约定**：模型底面中心归零至 `Z = 0.0 m`。
- **物理惯量**：质心 `{{ manifest.physics.center_of_mass }}`，对角惯量 `{{ manifest.physics.diagonal_inertia_kg_m2 if manifest.physics.diagonal_inertia_kg_m2 is defined else manifest.physics.inertia_diagonal }}` kg·m²（正定性校验：`{{ manifest.physics.is_inertia_positive_definite }}`）。
{% if manifest.joints %}
- **可动关节明细**：
{% for j in manifest.joints %}  - `{{ j.name }}` (`{{ j.joint_type }}`): `{{ j.parent_link }}` → `{{ j.child_link }}`，限位 `[{{ j.lower_limit }}, {{ j.upper_limit }}]`，阻尼 `{{ j.damping }}`
{% endfor %}{% endif %}

## 3. Python 加载验证代码
{% if manifest.exports.mjcf %}
### MuJoCo 加载示例
```python
import mujoco

model = mujoco.MjModel.from_xml_path("{{ manifest.exports.mjcf }}")
data = mujoco.MjData(model)
for _ in range(100):
    mujoco.mj_step(model, data)
```
{% endif %}{% if manifest.exports.usd %}
### OpenUSD 加载示例
```python
from pxr import Usd

stage = Usd.Stage.Open("{{ manifest.exports.usd }}")
assert stage.GetDefaultPrim() is not None
```
{% endif %}{% if manifest.exports.urdf %}
### URDF (SAPIEN / ROS) 加载示例
```python
from pathlib import Path

urdf_text = Path("{{ manifest.exports.urdf }}").read_text(encoding="utf-8")
assert "<robot" in urdf_text
```
{% endif %}{% if manifest.exports.visual_glb and not manifest.exports.mjcf and not manifest.exports.usd and not manifest.exports.urdf %}
### glTF / GLB 视觉网格加载示例
```python
import trimesh

scene = trimesh.load("{{ manifest.exports.visual_glb }}")
assert scene is not None
```
{% endif %}

## 4. 全文件清单与 SHA256 核对表

| 相对路径 | 格式 | 字节大小 (Bytes) | SHA256 指纹 |
| :--- | :--- | ---: | :--- |
{% for f in manifest.files %}| `{{ f.path }}` | `{{ f.format }}` | {{ f.size_bytes }} | `{{ f.sha256 }}` |
{% endfor %}
"""

_QUALITY_MD_TEMPLATE = """# 3D 仿真资产数据质量体检报告 (`{{ report.asset_id }}` v{{ report.version }})

- **报告编号**：`{{ report.report_id }}`
- **生成时间**：`{{ report.generated_at.isoformat() }}`
- **门禁总状态**：**{{ report.overall_status }}**
- **综合评级 / 得分**：**{{ report.quality_grade }} 级**（`{{ report.quality_score }} / 100.0`）

## 1. 清洗前后对比 (Before / After)

| 指标 | 清洗前 (Before) | 清洗后 (After) | 改善说明 |
| :--- | :--- | :--- | :--- |
| **坐标系** | `{{ report.before_after_comparison.coordinate_system.before }}` | `{{ report.before_after_comparison.coordinate_system.after }}` | 对齐标准 Z-up |
| **视觉面数** | {{ report.before_after_comparison.visual_faces.before }} | {{ report.before_after_comparison.visual_faces.after }} | 压缩率 `{{ report.before_after_comparison.visual_faces.reduction_pct }}%` |
| **悬浮连通块** | {{ report.before_after_comparison.floating_components.before }} | {{ report.before_after_comparison.floating_components.after }} | 已剔除 {{ report.before_after_comparison.floating_components.removed }} 块噪点 |

## 2. 五维质量评估明细

| 维度 | 状态 | 得分 | 关键量化实测指标 |
| :--- | :--- | ---: | :--- |
| **1. 几何与拓扑 (Geometry)** | {{ report.dimensions.geometry.status }} | {{ report.dimensions.geometry.score }} | 清洗后面数={{ report.dimensions.geometry.cleaned_faces }}，退化面={{ report.dimensions.geometry.degenerate_faces }}，Z 偏移={{ report.dimensions.geometry.z_min_offset_m }}m |
| **2. 材质与跨平台兼容 (Compatibility)** | {{ report.dimensions.compatibility.status }} | {{ report.dimensions.compatibility.score }} | 缺图={{ report.dimensions.compatibility.missing_textures }}，绝对路径={{ report.dimensions.compatibility.absolute_paths_found }}，Linux 大小写失配={{ report.dimensions.compatibility.linux_case_mismatches }} |
| **3. 碰撞体保真度 (Collision)** | {{ report.dimensions.collision.status }} | {{ report.dimensions.collision.score }} | CoACD 凸包={{ report.dimensions.collision.convex_hulls }}，顶点数={{ report.dimensions.collision.total_collision_vertices }}，体积偏差={{ report.dimensions.collision.volume_diff_pct }}% |
| **4. 物理仿真冒烟 (Physics Smoke)** | {{ report.dimensions.physics_smoke.status }} | {{ report.dimensions.physics_smoke.score }} | 质量={{ report.dimensions.physics_smoke.estimated_mass_kg }}kg，步数={{ report.dimensions.physics_smoke.sim_steps }}，峰值速度={{ report.dimensions.physics_smoke.max_vel_mps }}m/s，最低 Z={{ report.dimensions.physics_smoke.min_z_m }}m |
| **5. 交付文档一致性 (Doc Parity)** | {{ report.dimensions.doc_parity.status }} | {{ report.dimensions.doc_parity.score }} | 章节完备率={{ report.dimensions.doc_parity.required_sections_present_rate }}，核对文件={{ report.dimensions.doc_parity.verified_files_count }}，哈希失配={{ report.dimensions.doc_parity.hash_mismatches }} |

{% if previews %}## 3. 多角度标准化预览图

| Front | Side | Top | Iso |
| :---: | :---: | :---: | :---: |
| ![front]({{ previews.get('front', '') }}) | ![side]({{ previews.get('side', '') }}) | ![top]({{ previews.get('top', '') }}) | ![iso]({{ previews.get('iso', '') }}) |
{% endif %}

{% if report.blocking_issues %}## 4. 阻断性问题 (Blocking Issues)
{% for issue in report.blocking_issues %}- **[{{ issue.code }}]** ({{ issue.dimension }}): {{ issue.message }}
{% endfor %}{% endif %}
{% if report.warnings %}## 告警提示 (Warnings)
{% for w in report.warnings %}- **[{{ w.code }}]** ({{ w.dimension }}): {{ w.message }}
{% endfor %}{% endif %}
"""

_QUALITY_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <title>SimDeliver 质量体检报告 - {{ report.asset_id }} v{{ report.version }}</title>
  <style>
    body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; margin: 32px auto; max-width: 980px; color: #1f2937; line-height: 1.6; }
    .header { display: flex; justify-content: space-between; align-items: center; border-bottom: 2px solid #e5e7eb; padding-bottom: 16px; }
    .badge { padding: 6px 14px; border-radius: 999px; font-weight: 700; color: #fff; background: {{ '#10b981' if report.overall_status == 'PASS' else '#ef4444' }}; }
    table { width: 100%; border-collapse: collapse; margin: 16px 0; }
    th, td { border: 1px solid #e5e7eb; padding: 10px 12px; text-align: left; }
    th { background: #f9fafb; }
    .previews { display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; margin-top: 12px; }
    .previews img { width: 100%; border-radius: 8px; border: 1px solid #e5e7eb; }
  </style>
</head>
<body>
  <div class="header">
    <div>
      <h1>3D 仿真资产数据质量体检报告</h1>
      <p>Asset: <strong>{{ report.asset_id }}</strong> | Version: <strong>v{{ report.version }}</strong> | Report ID: <code>{{ report.report_id }}</code></p>
    </div>
    <div class="badge">{{ report.overall_status }} · {{ report.quality_grade }} ({{ report.quality_score }})</div>
  </div>
  <h2>五维质量评估明细</h2>
  <table>
    <thead><tr><th>维度</th><th>状态</th><th>得分</th><th>核心指标摘要</th></tr></thead>
    <tbody>
      <tr><td>1. 几何与拓扑</td><td>{{ report.dimensions.geometry.status }}</td><td>{{ report.dimensions.geometry.score }}</td><td>面数 {{ report.dimensions.geometry.original_faces }} → {{ report.dimensions.geometry.cleaned_faces }}，退化面 {{ report.dimensions.geometry.degenerate_faces }}</td></tr>
      <tr><td>2. 材质与兼容</td><td>{{ report.dimensions.compatibility.status }}</td><td>{{ report.dimensions.compatibility.score }}</td><td>缺图 {{ report.dimensions.compatibility.missing_textures }}，绝对路径 {{ report.dimensions.compatibility.absolute_paths_found }}，Linux 大小写失配 {{ report.dimensions.compatibility.linux_case_mismatches }}</td></tr>
      <tr><td>3. 碰撞体保真度</td><td>{{ report.dimensions.collision.status }}</td><td>{{ report.dimensions.collision.score }}</td><td>凸包 {{ report.dimensions.collision.convex_hulls }}，体积偏差 {{ report.dimensions.collision.volume_diff_pct }}%</td></tr>
      <tr><td>4. 物理仿真冒烟</td><td>{{ report.dimensions.physics_smoke.status }}</td><td>{{ report.dimensions.physics_smoke.score }}</td><td>质量 {{ report.dimensions.physics_smoke.estimated_mass_kg }} kg，v_max {{ report.dimensions.physics_smoke.max_vel_mps }} m/s，min_z {{ report.dimensions.physics_smoke.min_z_m }} m</td></tr>
      <tr><td>5. 交付文档一致性</td><td>{{ report.dimensions.doc_parity.status }}</td><td>{{ report.dimensions.doc_parity.score }}</td><td>核对文件 {{ report.dimensions.doc_parity.verified_files_count }}，哈希失配 {{ report.dimensions.doc_parity.hash_mismatches }}</td></tr>
    </tbody>
  </table>
  {% if previews %}
  <h2>四视角标准化渲染图</h2>
  <div class="previews">
    {% for k in ['front', 'side', 'top', 'iso'] %}{% if previews.get(k) %}<div><img src="{{ previews[k] }}" alt="{{ k }}" /><div style="text-align:center;font-size:12px;">{{ k }}</div></div>{% endif %}{% endfor %}
  </div>
  {% endif %}
</body>
</html>
"""


def compute_config_hash(qa_config: dict[str, Any] | None = None) -> str:
    """计算当前管线配置的确定性 SHA256 指纹，用于血缘追溯。"""
    cfg = qa_config if qa_config is not None else load_qa_config()
    canonical = json.dumps(cfg, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def build_and_write_manifest(
    asset_id: str,
    version: SemVerStr,
    stage_dir: Path,
    baseline: IngestBaselineReport,
    blender_res: BlenderStandardizeResult,
    sim_res: SimExportResult,
    parent_semver: SemVerStr | None = None,
    qa_config: dict[str, Any] | None = None,
) -> tuple[Manifest, Path]:
    """扫描交付目录全量文件并生成 `manifest.json` 与随包 `schemas/*.schema.json`。"""
    resolved_stage = stage_dir.resolve()
    export_all_schemas(resolved_stage / "schemas")

    files = _collect_package_files(resolved_stage)
    total_size = sum(f.size_bytes for f in files)

    densities = load_material_densities()
    primary_mat = sim_res.parts[0].material
    primary_density = densities.get(primary_mat, densities["default"])

    joints_list: list[JointSpec] = []
    if baseline.assembly_spec is not None:
        for j in baseline.assembly_spec.joints:
            joints_list.append(
                JointSpec(
                    name=j.name,
                    joint_type=j.joint_type,
                    parent_link=j.parent,
                    child_link=j.child,
                    axis=(j.axis[0], j.axis[1], j.axis[2]),
                    lower_limit=j.limits[0],
                    upper_limit=j.limits[1],
                    damping=j.damping,
                )
            )

    rel_previews = {
        k: Path(v).resolve().relative_to(resolved_stage).as_posix()
        for k, v in blender_res.previews.items()
        if Path(v).is_file()
    }
    rel_collisions = [h.obj_rel_path for p in sim_res.parts for h in p.collision.hulls]
    rel_textures = [
        p.relative_to(resolved_stage).as_posix()
        for p in sorted((resolved_stage / "textures").glob("*"))
        if p.is_file()
    ]

    ext = blender_res.extents_m
    category = baseline.assembly_spec.category if baseline.assembly_spec else "tabletop"
    com = sim_res.parts[0].inertia.center_of_mass_m
    diag = sim_res.parts[0].inertia.diagonal_inertia_kg_m2

    manifest = Manifest(
        asset_id=asset_id,
        version=version,
        created_at=datetime.now(timezone.utc),
        metadata=AssetMetadata(
            asset_id=asset_id,
            name=asset_id,
            category=category,
            is_articulated=sim_res.is_articulated,
            coordinate_system="Z-up",
            unit="meter",
            bounding_box_m=(ext[0], ext[1], ext[2]),
            visual_faces=blender_res.after_faces,
            collision_hulls=sim_res.total_convex_hulls,
        ),
        physics=PhysicsSummary(
            total_mass_kg=sim_res.total_mass_kg,
            center_of_mass=(com[0], com[1], com[2]),
            inertia_diagonal=(diag[0], diag[1], diag[2]),
            is_inertia_positive_definite=all(p.inertia.is_positive_definite for p in sim_res.parts),
            material_name=primary_mat,
            density_kg_m3=primary_density,
        ),
        joints=joints_list,
        exports=ExportEntries(
            usd=Path(sim_res.usd_path).resolve().relative_to(resolved_stage).as_posix(),
            urdf=Path(sim_res.urdf_path).resolve().relative_to(resolved_stage).as_posix(),
            mjcf=Path(sim_res.mjcf_path).resolve().relative_to(resolved_stage).as_posix(),
            visual_glb=sim_res.parts[0].visual_glb_rel,
            visual_obj=sim_res.parts[0].visual_obj_rel,
            collisions=rel_collisions,
            textures=rel_textures,
            previews=rel_previews,
        ),
        lineage=LineageInfo(
            source_sha256=baseline.source_sha256,
            parent_semver=parent_semver,
            config_hash=compute_config_hash(qa_config),
            toolchain_version=f"simdeliver-{__version__}",
        ),
        files=files,
        total_size_bytes=total_size,
    )

    manifest_path = resolved_stage / "manifest.json"
    manifest_path.write_text(manifest.model_dump_json(indent=2), encoding="utf-8")
    return manifest, manifest_path


def render_delivery_readme(manifest: Manifest, stage_dir: Path) -> Path:
    """使用 Jinja2 模板生成绑定 SHA256 核对表的 `DELIVERY_README.md`。"""
    env = Environment(loader=BaseLoader(), autoescape=False)
    template = env.from_string(_DELIVERY_README_TEMPLATE)
    rendered = template.render(manifest=manifest, toolchain_version=__version__)
    out_path = stage_dir.resolve() / "DELIVERY_README.md"
    out_path.write_text(rendered, encoding="utf-8")
    return out_path


def build_and_write_quality_report(
    asset_id: str,
    version: SemVerStr,
    stage_dir: Path,
    baseline: IngestBaselineReport,
    blender_res: BlenderStandardizeResult,
    geometry_dim: GeometryDimension,
    compatibility_dim: CompatibilityDimension,
    collision_dim: CollisionDimension,
    physics_dim: PhysicsSmokeDimension,
    doc_dim: DocParityDimension,
    issues: list[QualityIssue],
    qa_config: dict[str, Any] | None = None,
) -> tuple[QualityReport, Path, Path, Path]:
    """汇总五维评估指标并写出 `quality_report.json`、`QUALITY_REPORT.md` 与 `QUALITY_REPORT.html`。"""
    cfg = qa_config if qa_config is not None else load_qa_config()
    scoring = cfg.get("quality_scoring", {})
    weights = scoring.get(
        "weights",
        {"geometry": 0.25, "compatibility": 0.20, "collision": 0.20, "physics_smoke": 0.25, "doc_parity": 0.10},
    )
    thresholds = scoring.get("grade_thresholds", {"S": 97.0, "A": 90.0, "B": 75.0})

    weighted_score = (
        geometry_dim.score * float(weights.get("geometry", 0.25))
        + compatibility_dim.score * float(weights.get("compatibility", 0.20))
        + collision_dim.score * float(weights.get("collision", 0.20))
        + physics_dim.score * float(weights.get("physics_smoke", 0.25))
        + doc_dim.score * float(weights.get("doc_parity", 0.10))
    )
    weighted_score = round(weighted_score, 2)

    blocking = [i for i in issues if i.severity == "BLOCKING"]
    warnings = [i for i in issues if i.severity == "WARNING"]

    overall_status = "PASS" if not blocking else "FAIL"
    grade: QualityGrade
    if overall_status == "FAIL":
        grade = "REJECT"
    elif weighted_score >= float(thresholds.get("S", 97.0)):
        grade = "S"
    elif weighted_score >= float(thresholds.get("A", 90.0)):
        grade = "A"
    elif weighted_score >= float(thresholds.get("B", 75.0)):
        grade = "B"
    else:
        grade = "REJECT"
        overall_status = "FAIL"

    before_coord: CoordinateSystem = "Y-up" if baseline.input_format in {"glb", "gltf"} else "Z-up"
    before_comp = baseline.topology.connected_components
    after_comp = (
        blender_res.after_components
        if blender_res.after_components is not None
        else max(1, before_comp - blender_res.removed_floaters)
    )

    now = datetime.now(timezone.utc)
    report = QualityReport(
        report_id=f"qr_{now.strftime('%Y%m%d%H%M%S')}_{asset_id}_v{version}",
        asset_id=asset_id,
        version=version,
        generated_at=now,
        overall_status=overall_status,  # type: ignore[arg-type]
        quality_grade=grade,
        quality_score=weighted_score,
        before_after_comparison=BeforeAfterComparison(
            coordinate_system=CoordinateComparison(before=before_coord, after="Z-up"),
            visual_faces=FacesComparison(
                before=geometry_dim.original_faces,
                after=geometry_dim.cleaned_faces,
                reduction_pct=geometry_dim.face_reduction_pct,
            ),
            floating_components=FloatingComponentsComparison(
                before=before_comp,
                after=after_comp,
                removed=blender_res.removed_floaters,
            ),
        ),
        dimensions=QualityDimensions(
            geometry=geometry_dim,
            compatibility=compatibility_dim,
            collision=collision_dim,
            physics_smoke=physics_dim,
            doc_parity=doc_dim,
        ),
        blocking_issues=blocking,
        warnings=warnings,
    )

    resolved_stage = stage_dir.resolve()
    json_path = resolved_stage / "quality_report.json"
    md_path = resolved_stage / "QUALITY_REPORT.md"
    html_path = resolved_stage / "QUALITY_REPORT.html"

    json_path.write_text(report.model_dump_json(indent=2), encoding="utf-8")

    rel_previews = {
        k: Path(v).resolve().relative_to(resolved_stage).as_posix()
        for k, v in blender_res.previews.items()
        if Path(v).is_file()
    }
    md_path, html_path = render_quality_report_docs(report, resolved_stage, previews=rel_previews)
    return report, json_path, md_path, html_path


def render_quality_report_docs(
    report: QualityReport,
    stage_dir: Path,
    previews: dict[str, str] | None = None,
) -> tuple[Path, Path]:
    """根据 `QualityReport` 对象渲染 `QUALITY_REPORT.md` 与 `QUALITY_REPORT.html`（供切片器复用）。"""
    resolved_stage = stage_dir.resolve()
    md_path = resolved_stage / "QUALITY_REPORT.md"
    html_path = resolved_stage / "QUALITY_REPORT.html"
    env = Environment(loader=BaseLoader(), autoescape=False)
    rel_previews = previews or {}
    md_path.write_text(
        env.from_string(_QUALITY_MD_TEMPLATE).render(report=report, previews=rel_previews),
        encoding="utf-8",
    )
    html_path.write_text(
        env.from_string(_QUALITY_HTML_TEMPLATE).render(report=report, previews=rel_previews),
        encoding="utf-8",
    )
    return md_path, html_path


def _collect_package_files(stage_dir: Path) -> list[FileEntry]:
    """收集交付目录内的全部实体文件并计算字节大小与 SHA256。"""
    entries: list[FileEntry] = []
    for path in sorted(stage_dir.rglob("*")):
        if not path.is_file():
            continue
        if path.name in _EXCLUDE_FROM_MANIFEST_FILES:
            continue
        rel = path.relative_to(stage_dir).as_posix()
        fmt = path.suffix.lstrip(".").lower() or "bin"
        entries.append(
            FileEntry(
                path=rel,
                format=fmt,
                size_bytes=path.stat().st_size,
                sha256=_sha256_file(path),
            )
        )
    return entries


def _sha256_file(path: Path) -> str:
    """流式计算文件小写 SHA256。"""
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()
