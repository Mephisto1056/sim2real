"""
模块名称：src/simdeliver/ingest/__init__.py

功能概述：
    - Step 1 上游粗模接入与初筛子包，提供格式解析、单位嗅探、贴图断链/大小写检查与拓扑基线采集

对外接口清单 (Public Interfaces)：
    - Class `IngestError`
    - Class `TextureLinkReport`
    - Class `UnitSniffResult`
    - Class `TopologyBaseline`
    - Class `AssemblyPartSpec`
    - Class `AssemblyJointSpec`
    - Class `AssemblySpec`
    - Class `IngestBaselineReport`
    - Func `compute_file_sha256`
    - Func `load_raw_trimesh`
    - Func `profile_mesh_topology`
    - Func `ingest_asset`
    - Func `sniff_unit_and_scale`
    - Func `check_texture_and_material_links`

独立运行方式 (Standalone Execution)：
    纯库子包，通过 import 调用；或运行 `python -m simdeliver.ingest.profiler --input <path>`。
"""

from __future__ import annotations

from simdeliver.ingest.models import (
    AssemblyJointSpec,
    AssemblyPartSpec,
    AssemblySpec,
    IngestBaselineReport,
    IngestError,
    TextureLinkReport,
    TopologyBaseline,
    UnitSniffResult,
)
from simdeliver.ingest.profiler import (
    compute_file_sha256,
    ingest_asset,
    load_raw_trimesh,
    profile_mesh_topology,
)
from simdeliver.ingest.sniffer import (
    check_texture_and_material_links,
    sniff_unit_and_scale,
)

__all__ = [
    "IngestError",
    "TextureLinkReport",
    "UnitSniffResult",
    "TopologyBaseline",
    "AssemblyPartSpec",
    "AssemblyJointSpec",
    "AssemblySpec",
    "IngestBaselineReport",
    "compute_file_sha256",
    "load_raw_trimesh",
    "profile_mesh_topology",
    "ingest_asset",
    "sniff_unit_and_scale",
    "check_texture_and_material_links",
]
