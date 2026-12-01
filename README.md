# Sim2Real (SimDeliver)

面向具身智能（Embodied AI / Real2Sim）后道工程的 **3D 数据标准化交付管线、自动数据质量报告引擎与版本化数据入库管理系统**。

---

## 系统双引擎总体架构图

```mermaid
flowchart TD
    subgraph Upstream["上游粗模输入源 (免前道重建)"]
        U1["合成缺陷测试粗模 / 开源扫描模型 (.glb/.obj/.ply/assembly.yaml)"]
        U2["iPhone Scaniverse / Polycam 直出模型 (sample_data/iphone_scans/)"]
    end

    subgraph EngineA["引擎一：标准化 3D 后道生产、门禁与自动报告管线"]
        S1["Step 1 (ingest/): 粗模接入与初筛\n单位尺度嗅探 / 贴图断链检查 / 清洗前拓扑画像"]
        S2["Step 2 (blender_ops/ + scripts/bpy_worker.py): 无头 Blender 标准化\nY-up→Z-up / 底部归零 / 清碎块减面 / 贴图固化 / 4视角渲染"]
        S3["Step 3 (sim_export/): Sim-Ready 物理化与多格式导出\nCoACD 凹面凸分解 + 质量惯量 + 关节绑定 + OpenUSD / URDF / MJCF"]
        S4["Step 4 (doctor/ + qa_gate/): 诊断修复与三重门禁\nGate A 几何碰撞 + Pixar usdchecker + Gate B MuJoCo 500步冒烟/Rerun录制 + Gate C 文档反查"]
        S5["Step 5 (reporting/ + schemas/): 契约与质量报告引擎\nManifest + Draft 2020-12 JSON Schema + 五维质量报告 (JSON/MD/HTML)"]
        S1 --> S2 --> S3 --> S4 --> S5
    end

    U1 --> S1
    U2 --> S1

    S4 -.->|"Compatibility Doctor 自动修复"| S4

    subgraph EngineB["引擎二：数据版本控制、Sample 库与入库管理系统"]
        W1["warehouse/: PostgreSQL 16 (JSONB + GIN) & MinIO(S3)/CAS 对象存储\nSemVer 并发事务入库 / 血缘指纹 / Version Diff / 生命周期状态机"]
        W2["packager/: 确定性 .tar.gz 打包与客户 Profile 切片器\n按 isaac_usd / mujoco_xml / sapien_urdf 裁剪并绑定 DELIVERY_README.md"]
        W3["registry_app/ + daemon.py: 自动常驻全栈三维工作台 (Web & CLI 双栖互通)\n总览驾驶舱 / 在线上传生产 / 批量与场景组装 / 3D检视与五维报告 / 版本Diff / Sample切片台账"]
        W1 --> W2 --> W3
    end

    S5 -->|"PASS 事务准入注册"| W1
    W3 -.->|"在线触发引擎一全链路任务"| S1
```

---

## 核心能力双引擎

1. **引擎一（标准化生产、门禁与自动报告管线）**：上游粗模（含 iPhone 实拍导出 `.glb/.obj` 与可动家具 `assembly.yaml`）接入 → Blender `bpy` 无头清洗与 4 视角出图 → `CoACD` 凹面凸分解 + 关节绑定 + `OpenUSD / URDF / MJCF` 导出 → `Compatibility Doctor` 诊断与 `MuJoCo` 物理冒烟门禁 → **自动生成 `Manifest`、`JSON Schema` 与五维《数据质量报告》（JSON / Markdown / HTML）**。
2. **引擎二（版本化数据入库与 Sample 交付管理系统）**：基于 **PostgreSQL 16（原生 `JSONB` + GIN 索引）+ SQLAlchemy 2.0 / Alembic + CAS 内容寻址对象存储（兼容本地仓与 MinIO/S3）**，支持多 Worker 并发准入、SemVer 版本演进（`v1.0.0 → v1.1.0`）、跨版本指标/哈希 `Version Diff`、资产状态机、配套交付文档自动绑定、客户定制 Sample 一键切片及客户交付溯源台账。

---

## 快速开始

### 1. 打开浏览器即用（后台自动常驻前端 + CLI 双向实时互通）

本工程内置后台守护进程管理器（`simdeliver.daemon`）与工作区自启动任务（`.vscode/tasks.json`）：
- **直接访问网址**：打开浏览器输入 **`http://127.0.0.1:8000`** 即可进入 **SimDeliver Studio 全栈三维工作台**（无需手动前台阻塞执行 `serve`）。
- **前端与 CLI 完全对等互通**：Web 界面可执行粗模拖拽上传、全链路生产（`run`）、基线嗅探（`ingest`）、跨平台修复（`doctor`）、批量良率（`batch-run`）、多物体场景组装（`assemble-scene`）、三维 GLB 交互检视、版本演进 Diff 与 Sample 切片；在终端执行任意 `simdeliver` CLI 命令也会自动保活后台前端并实时同步同一数据库（PostgreSQL 16 优先，离线自动平滑回退本地持久化 SQLite）。

```bash
cd /Users/liruoyu/code/sim2real
source .venv/bin/activate

# （可选）查看后台 Web 服务状态 / 手动启停 / 安装 macOS 登录开机自启
simdeliver status
simdeliver up --open
# simdeliver service install   # 写入 macOS LaunchAgent，开机登录自动常驻

# （推荐生产模式）一键启动完整容器栈（PostgreSQL 16 + MinIO + Registry Web 前端）
colima start && docker compose up -d
alembic upgrade head
```

### 2. CLI 与 Web 对等操作示例（双向实时同步）

```bash
# 方式一：直接在浏览器打开 http://127.0.0.1:8000 拖拽模型并点击「启动全链路生产与质检」
# 方式二：在终端使用 CLI 运行全链路生产并入库（完成后刷新或等待前端自动同步即可直接 3D 检视）
simdeliver run \
  --input sample_data/synthetic_upstream/mug_raw.glb \
  --output-dir deliveries/mug_v1 \
  --asset-id mug_raw \
  --category tabletop \
  --material ceramic \
  --ingest \
  --auto-publish

# 通过 CLI 切出客户定制 Sample .tar.gz 并写入交付台账（同步展示在 Web「Sample 切片与台账」视图）
simdeliver export-sample \
  --asset-id mug_raw \
  --semver 1.0.0 \
  --profile isaac_usd \
  --client-name "Demo Client"
```

### 4. 运行自动化测试

```bash
pytest
```

---

## 文档导航

1. **[目标公司与岗位 JD 详情归档](./docs/01_JD详情与目标公司分析.md)**（含原始 JD 截图与匹配度拆解）
2. **[系统架构与实施设计文档](./docs/02_系统架构与实施设计文档.md)**（含五维质量报告规范、ER 数据库模型、CAS 版本控制设计与开发路线图）
