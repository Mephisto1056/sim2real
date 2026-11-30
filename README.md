# Sim2Real (SimDeliver)

面向具身智能（Embodied AI / Real2Sim）后道工程的 **3D 数据标准化交付管线、自动数据质量报告引擎与版本化数据入库管理系统**。

## 核心能力双引擎

1. **标准化生产、门禁与自动报告管线**：上游粗模（含 iPhone 实拍导出 `.glb/.obj`）接入 → Blender `bpy` 无头清洗与 4 视角出图 → `CoACD` 凹面凸分解 + 关节绑定 + `OpenUSD / URDF / MJCF` 导出 → `Compatibility Doctor` 诊断与 `MuJoCo` 物理冒烟门禁 → **自动生成 `Manifest`、`JSON Schema` 与五维《数据质量报告》（JSON / Markdown / HTML）**。
2. **版本化数据入库与 Sample 交付管理系统**：基于 **PostgreSQL 16（原生 `JSONB` + GIN 索引）+ SQLAlchemy 2.0 / Alembic + CAS 内容寻址对象存储（兼容本地仓与 MinIO/S3）**，支持多 Worker 并发准入、SemVer 版本演进（`v1.0.0 → v1.1.0`）、跨版本指标/哈希 `Version Diff`、资产状态机、配套交付文档自动绑定、黄金与客户定制 Sample 一键切片及客户交付溯源台账。

## 文档导航

1. **[目标公司与岗位 JD 详情归档](./docs/01_JD详情与目标公司分析.md)**（含原始 JD 截图与匹配度拆解）
2. **[系统架构与实施设计文档](./docs/02_系统架构与实施设计文档.md)**（含双引擎总体架构图、五维质量报告规范、ER 数据库模型、CAS 版本控制设计与开发路线图）
