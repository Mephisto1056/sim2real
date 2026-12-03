# SimDeliver (sim2real)

**语言切换 / Language**: 简体中文 | [English](./README_EN.md)

**SimDeliver (`sim2real`)** 是面向具身智能（Embodied AI / Real2Sim）后道工程的 **3D 数据标准化、物理质检与版本化交付自动化引擎**。系统能够像仿真工程师一样清洗与实测原始 3D 扫描粗模，完整保留凹腔几何特征与铰链/滑轨关节运动学结构，并通过无头 Python 管线自动化执行**从粗模接入、多格式物理化导出到客户定制切片打包的全链路闭环**——消除手工改包返工，拦截物理坏包漏网。

专为**企业级具身数据生产与交付**而构建，SimDeliver 具备以下核心特性：

- **全栈三维工作台：** 内置后台自动常驻的 SimDeliver Studio（集成 `<model-viewer>` WebGL 3D 交互检视、四视角渲染对比与七步可视化产线），与终端 CLI 保持 100% 双向实时互通。
- **高可靠数据后端：** 基于 FastAPI 与 SQLAlchemy 2.0，集成 PostgreSQL 16（原生 `JSONB` + GIN 索引）、Alembic 与 MinIO（S3 兼容）/ CAS 内容寻址去重存储——原生支持多 Worker 并发准入。
- **容器化无头架构：** 无头 Blender 4.2 LTS、MuJoCo 物理引擎、PostgreSQL 16 与 MinIO 解耦编排在标准容器中，兼容 macOS Apple Silicon 本地开发与 Linux 集群批处理。
- **物理原生资产标准化：** 自动完成 `Y-up` 至 `Z-up` 规整、底面裁切归零、`CoACD` 凹面凸分解与关节限位绑定，一次导出 `OpenUSD (.usda/.usdc)`、`URDF` 与 `MuJoCo MJCF` 三大仿真格式。
- **三重门禁与定制切片引擎：** 集成 Pixar `usdchecker`、500 步 `MuJoCo` 无头重力沉降冒烟与文档 SHA256 双盲反查，自动生成五维《数据质量报告》，并支持按客户仿真器规格秒级切包与交付台账溯源。
- **Harbor 模型厂商沙箱大题与轨迹回流：** 原生集成 [Harbor Framework](https://harborframework.com)「一出一回」双通道——向外将母仓资产一键裂变导出为带脱库分段物理 Verifier、Oracle 双盲预检与角色化独占锁防撞题的 RL/Benchmark 沙箱大题包；向内将批处理拦截疑难件异步修模重入主仓，并脱敏收割黄金 ATIF 示范轨迹（SFT Trajectories）。

---

工作台默认内置 `simdeliver.daemon` 自动保活守护机制：执行任意 `simdeliver` 命令会自动确保 `http://127.0.0.1:8000` 可视化工作台在线；未启动 Docker 容器时自动平滑回退至本地持久化 SQLite 与本地 CAS 对象池。传入 `--no-auto-web` 或设置 `SIMDELIVER_AUTO_WEB=0` 可切换为纯静默批处理模式。详见 [系统架构与实施设计文档](./docs/02_系统架构与实施设计文档.md)。

<h2 id="快速开始">快速开始</h2>

#### 前置条件

开始前请确保系统满足以下任一运行模式：

1. **容器生产模式（推荐）**：已安装 **Docker** 和 **Docker Compose v2**
2. **本地开发模式**：已安装 **Python 3.11+** 与 **Blender 4.2 LTS**（用于本地无头网格清洗与渲染）

#### 安装步骤

##### 1. 克隆仓库与配置环境

```bash
# 克隆仓库
git clone https://github.com/Mephisto1056/sim2real.git
cd sim2real

# （可选）按需通过环境变量覆盖内置工程默认值：
# - DATABASE_URL（默认连接本地 5433 端口 PostgreSQL，离线自动回退本地 SQLite）
# - STORAGE_URI（本地 CAS 目录或 s3:// 兼容 MinIO 对象存储路径）
# - BLENDER_BIN（本地 Blender 可执行文件路径）
```

##### 2. 构建并启动服务

```bash
# 方式 A：Docker Compose 一键启动完整生产栈（PostgreSQL 16 + MinIO + 无头 Registry 工作台）
docker compose up -d --build
docker compose logs -f registry

# 方式 B：本地虚拟环境安装并拉起常驻全栈三维工作台
python3.11 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
simdeliver up --open
```

> **注意**：请确保使用 Docker Compose v2（可通过 `docker compose version` 检查）。在 macOS 上若使用 Colima，请先执行 `colima start` 再启动容器栈。

#### 开始使用

服务启动后，打开浏览器访问 **`http://127.0.0.1:8000`** 即可进入 SimDeliver Studio 开始资产生产与三维检视。详细配置、CLI 批处理命令与运维选项请参阅[部署指南](#部署指南)。

> **重要提示：** 建议先花 5 分钟浏览 [流程与设计思路（精简版）](./docs/04_架构与流程思路精简版.md) 与 [系统架构设计文档](./docs/02_系统架构与实施设计文档.md)，快速掌握“生产质检 + 版本切片”双引擎闭环逻辑，解锁多进程良率统计与多物体语义场景组装等能力。

---

<h2 id="为什么选择simdeliver">为什么选择 SimDeliver</h2>

### 超越格式转换：物理实测门禁与可溯源交付

传统 3D 转换脚本仅停留在表层的网格格式互转，导出的模型进入仿真器后常面临**杯口凹腔被凸包封死、毫米误作米、贴图大小写路径断链、穿地弹飞爆炸**等工程问题。SimDeliver 通过**物理原生标准化管线 + 内容寻址版本仓库**双引擎协同，打通从原始粗模到客户仿真训练环境的交付闭环：

### 高级工程与质检能力

- **自愈式兼容诊断（Compatibility Doctor）**  
  自动侦测并修复 `macOS` 至 `Linux` 贴图路径大小写失配、外部引用断链、零质量及非正定惯量张量，消除跨平台加载报错。
- **MuJoCo 500 步真机物理冒烟**  
  拒绝仅做静态文件检查，入库前在无头沙箱执行重力沉降与关节驱动行程实测，拦截穿地穿透、速度发散爆炸与假关节卡死。
- **CoACD 凹腔保留与可动关节组装**  
  针对马克杯、收纳盒与带门抽屉柜执行自适应凹面凸分解及铰链/滑轨绑定，兼顾机械臂交互保真度与碰撞计算性能。
- **CAS 内容寻址去重与 SemVer 演进**  
  采用 SHA256 内容寻址存储，升级碰撞体或物理参数时高分辨率贴图零重复占盘，支持任意两个版本间指标与哈希级 `Version Diff`。
- **多进程批处理与 FPY 良率报表**  
  支持整批资产多 Worker 隔离并发与断点续跑，自动汇总一次通过率（FPY）与不良原因帕累托（Pareto）统计报告。
- **多物体语义场景组装（Scene-Level Real2Sim）**  
  通过声明式 `scene.yaml` 引用仓内定版资产（`asset_id@semver`），一键拼装带语义标签与可操作属性的桌面或房间级 USD 与 MJCF 场景。

---

<h2 id="核心能力">核心双引擎能力</h2>

### 引擎一：标准化 3D 后道生产、门禁与自动报告管线

> **有缺陷的粗模拦在库外，过检的资产一次跑通主流仿真器**  
> 用 Blender 规整几何，用 CoACD 刻画碰撞，用 MuJoCo 实测物理——全自动闭环执行。

- **上游粗模基线嗅探（`ingest/`）**  
  支持 `.glb / .obj / .ply / .fbx` 及分体关节配置 `assembly.yaml` 接入，自动识别毫米/厘米尺度异常、轴向偏差与贴图断链，冻结清洗前拓扑基线。
- **无头 Blender 4.2 标准化与出图（`blender_ops/`）**  
  子进程隔离调用 `bpy_worker.py`，执行 `Y-up` 至 `Z-up` 旋转、桌面残片裁切与底部 `Z=0` 归零、离散噪点剥离、贴图相对路径固化，并自动渲染 4 视角高清目录预览图。
- **多格式物理化导出（`sim_export/`）**  
  自动估算品类合理质量与正定惯量，绑定 `UsdShade` / `UsdPhysics` 材质与关节限位，同步导出 `OpenUSD (.usda/.usdc)`、`URDF` 与 `MuJoCo MJCF (scene.xml)`。
- **三重准入门禁（`doctor/` + `qa_gate/`）**
  - **Gate A（几何与 OpenUSD 合规）**：面数预算、零退化面、凹腔保真度及 Pixar 原生 `usdchecker` 合规校验。
  - **Gate B（MuJoCo 无头物理冒烟）**：500 步重力沉降峰值速度与穿地极值检测、关节目标行程跟踪验证，可选录制 `Rerun.io` 运动轨迹（`.rrd`）。
  - **Gate C（契约与文档双盲反查）**：Draft 2020-12 `JSON Schema` 校验，反向解析 `DELIVERY_README.md` 核对文件字节大小与 SHA256 与实物 100% 吻合。
- **五维数据质量报告引擎（`reporting/`）**
  - 每次运行自动产出 `manifest.json`、机器可读 `quality_report.json` 与可视化 `QUALITY_REPORT.md / .html`。
  - 涵盖**几何拓扑、跨平台兼容、碰撞保真、物理冒烟、文档一致性**五大维度 18 项量化指标与 `S / A / B / REJECT` 综合评级。

### 引擎二：版本化数据仓库、Sample 切片与全栈三维工作台

> **告别手工网盘发包，告别重复占盘与版本失联**  
> 仓内保存完整不可变快照，对外按客户仿真器规格秒级切出专属压缩包，全程留痕可溯源。

**SimDeliver** 采用工业级 **「PostgreSQL 16 原生 `JSONB` 7 表元数据仓 + CAS / MinIO 对象存储」** 分离架构。每件通过门禁的资产以语义化版本号（`v1.0.0 -> v1.1.0`）原子入库并记录完整数据血缘（原始扫描哈希、父版本、管线配置指纹）；面对使用不同仿真栈的下游团队或客户，无需重新处理模型，直接基于预置 Profile（`isaac_usd` / `mujoco_xml` / `sapien_urdf`）在数秒内切出确定性 `.tar.gz` 专属交付包并自动写入客户交付溯源台账。

### 扩展层：Harbor 模型厂商沙箱大题切片与轨迹回流（`harbor/`）

> **一套底层物理资产仓，同时交付「静态仿真资产包」、「RL/评测沙箱大题包」与「黄金 SFT 轨迹集」**

- **覆盖四类模型厂商「长程综合大题」诉求**：支持导出 `ASSET_REPAIR`（面向 Coding/3D Agent 组的实景粗模全栈物理修复）、`SCENE_SYNTHESIS`（面向世界模型/空间智能组的多单品候选池零穿模与 `<5mm` 沉降场景合成）与 `ARTICULATED_MANIPULATION`（面向具身 VLA/评测组的铰链家具行程交互），支持逆向注入 `EASY / MEDIUM / HARD / FRONTIER` 分级病灶。
- **脱库分段物理 Verifier 与发包双盲预检**：`simdeliver.harbor.verifier_cli` 在断网沙箱内独立运行 MuJoCo 与几何审计，按 Harbor 标准写出 `/logs/verifier/reward.txt`（支持 RL `dense` 连续分与评测 `binary` 0/1 分）和分段里程碑病历单 `reward.json`；打包前强制执行 `solve.sh = 1.0` 且 `raw < 1.0` 双盲预检。
- **M:N 角色化防撞题独占锁与轨迹双回流**：通过 `harbor_task_assets` 区分 `RAW_TARGET` 核心考题件与通用 `SCENE_CATALOG` 背景道具，精准拦截跨客户独占评测/训练撞题；`ingest-harbor-runs` 自动擦除敏感密钥归档 ATIF 轨迹、认证高区分度 `FRONTIER` 大题并将修通疑难件重入主仓。详见 [Harbor 沙箱集成与模型厂商大题交付架构](./docs/05_Harbor沙箱集成与模型厂商大题交付架构.md)。

---

<h2 id="系统架构">系统架构与工作流</h2>

SimDeliver 的管道设计遵循**物理实测优先**、**内容寻址不可变（CAS）**和**生产质检与定制交付解耦**原则。所有架构图均为纯矢量 `.svg` 格式，支持任意比例缩放查看，并提供中英双语版本。

### 1. 选品检索与客户定制切片流程

多维 `JSONB` 检索 -> CAS/MinIO 快照物化 -> 按客户 Profile 裁剪打包与交付台账留痕：

![选品检索与定制切片架构（中文版）](./assets/delivery_slicing_zh.svg)

<details>
<summary>切换查看英文版架构图 (English Diagram)</summary>

![Delivery Slicing Architecture (English)](./assets/delivery_slicing_en.svg)

</details>

### 2. 粗模接入、无头物理化与版本入库流程

原始扫描粗模接入 -> 无头 Blender 清洗与 `CoACD` 物理化 -> 三重门禁检验与 CAS 去重入库：

![粗模接入与版本入库架构（中文版）](./assets/ingest_pipeline_zh.svg)

<details>
<summary>切换查看英文版架构图 (English Diagram)</summary>

![Ingest and Production Pipeline Architecture (English)](./assets/ingest_pipeline_en.svg)

</details>

### 3. 工作流执行（全链路质检与自愈编排）

**事件驱动**的**多阶段门禁与自愈诊断**执行时序：

1. **触发与基线画像**
   - Web 工作台或 CLI 提交原始扫描粗模（或分体关节配置 `assembly.yaml`）与产线参数。
   - `Ingest` 嗅探器执行单位尺度识别、关联贴图大小写预检并冻结清洗前拓扑基线。
2. **无头几何清洗与物理化编排**
   - 隔离调起无头 `Blender 4.2` 子进程完成 `Z-up` 规整、底面裁切归零与 4 视角渲染出图。
   - 执行 `CoACD` 凹面凸分解与惯量正定化计算，同步生成 `OpenUSD / URDF / MJCF` 多格式产物。
3. **自愈诊断与仿真沙箱实测**
   - `Compatibility Doctor` 扫描跨平台大小写路径断链与非正定惯量并执行自动修复。
   - `QA Gate` 联合 Pixar `usdchecker`、无头 `MuJoCo`（500 步沉降 + 关节驱动）与 `Gate C` 文档哈希反查执行闭环验收。
4. **可观测性与原子准入**
   - 作业阶段进度、三维模型预览与五维《数据质量报告》实时同步至 Web 工作台。
   - 过检资产经 SHA256 内容寻址去重后写入 `CAS / MinIO`，并通过 `PostgreSQL` 事务原子注册新版本。

![工作流执行时序图（中文版）](./assets/workflow_execution_zh.svg)

<details>
<summary>切换查看英文版时序图 (English Diagram)</summary>

![Workflow Execution Sequence (English)](./assets/workflow_execution_en.svg)

</details>

---

<h2 id="技术栈">技术栈</h2>

**前端与三维交互可视化**：
`HTML5 / Vanilla JS`, `CSS Design Tokens`, `<model-viewer> (WebGL 3D)`, `Rerun.io (.rrd 轨迹回放)`, `Jinja2`

**后端与数据基础设施**：
`FastAPI`, `SQLAlchemy 2.0`, `Alembic`, `PostgreSQL 16 (JSONB + GIN)`, `MinIO (S3)`, `SQLite (本地回退)`, `Docker Compose`

**3D 几何与物理仿真引擎**：

- 几何清洗与凸分解：`Headless Blender 4.2 LTS (bpy)`, `Trimesh`, `CoACD`, `Pillow`
- 物理仿真与契约校验：`MuJoCo 3.1+`, `OpenUSD (pxr / usdchecker)`, `Pydantic V2`, `JSON Schema (Draft 2020-12)`

---

<h2 id="部署指南">部署指南</h2>

#### 双模式存储与平滑回退说明

- **容器生产模式**：默认编排 `simdeliver-postgres`（宿主机映射端口 `5433`）、`simdeliver-minio`（API `9000` / 控制台 `9001`）与 `simdeliver-registry`（Web 工作台 `8000`），元数据采用 PostgreSQL 16 原生 `JSONB` + GIN 索引查询，二进制资产支持本地共享卷或 `S3_ENDPOINT_URL` 对接 MinIO。
- **本地开发常驻模式**：未启动 Docker 时，宿主机 CLI 与后台守护进程自动回退至 `warehouse_store/warehouse.db`（持久化 SQLite）与 `warehouse_store/blobs/`（本地 CAS 对象池），两者共享同一套 ORM 与业务契约。
- 验证迁移或清空测试数据前，请勿随意执行 `docker compose down -v`，以免误删 `simdeliver_pgdata` 与 `simdeliver_miniodata` 持久化卷。

#### 前提条件

1. 容器部署：已安装 **Docker** 和 **Docker Compose v2**
2. 本地宿主机开发：已安装 **Python 3.11+** 及 **Blender 4.2+**（默认路径 `/Applications/Blender.app/Contents/MacOS/Blender` 或通过 `BLENDER_BIN` 指定）

#### 安装与运行示例

##### 1. 容器化全栈部署（推荐生产与 Linux 环境）

```bash
git clone https://github.com/Mephisto1056/sim2real.git
cd sim2real
docker compose up -d --build
docker compose logs -f registry  # 查看无头工作台启动日志
```

##### 2. 本地 CLI 与 Web 对等实操示例

```bash
python3.11 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

# 执行全链路生产质检并自动发布入库（同步刷新至 http://127.0.0.1:8000 工作台）
simdeliver run \
  --input sample_data/synthetic_upstream/mug_raw.glb \
  --output-dir deliveries/mug_v1 \
  --asset-id mug_raw \
  --category tabletop \
  --material ceramic \
  --ingest \
  --auto-publish

# 按客户仿真器规格切出定制 Sample .tar.gz 并写入交付溯源台账
simdeliver export-sample \
  --asset-id mug_raw \
  --semver 1.0.0 \
  --profile isaac_usd \
  --client-name "Demo Robotics Lab"

# 面向大模型厂商导出 Harbor 沙箱综合大题包（自动执行 Oracle 双盲预检与防撞题独占锁登记）
simdeliver export-harbor \
  --mode repair \
  --asset-id mug_raw \
  --semver 1.0.0 \
  --difficulty HARD \
  --reward-mode dense \
  --client-name "ModelVendor_PostTrain" \
  --exclusivity EXCLUSIVE_EVAL

# 回流 Harbor 沙箱试跑/修模目录（脱敏归档 ATIF 轨迹、认证 FRONTIER 大题、将修通资产重入主仓）
simdeliver ingest-harbor-runs \
  --jobs-dir deliveries/harbor_jobs \
  --purpose MODEL_PROFILING
```

> **注意**：在终端执行任意 `simdeliver` 子命令时，默认会自动检测并拉起后台 Web 工作台；在 CI 或纯无头批处理脚本中可附加 `--no-auto-web` 参数关闭该行为。

#### 故障排除指南

若容器服务或后台工作台出现异常：

```bash
# 查看后台守护进程状态、PID 与当前生效的数据库连接：
simdeliver status
simdeliver logs --lines 100

# 容器模式下排查具体组件日志：
docker compose logs postgres minio registry
```

针对外部资产包或环境问题的常用诊断修复命令：

```bash
# 对已有资产包执行跨平台路径大小写与惯量张量自动修复：
simdeliver doctor --package-dir deliveries/mug_v1 --fix

# 独立校验资产包 JSON Schema 契约与 Gate C 文档 SHA256 一致性：
simdeliver validate --package-dir deliveries/mug_v1

# 运行完整单元测试与坏包拦截回归集（Bad Case Suite）：
pytest -v
```

#### 服务管理命令

**按需选择容器栈或本地守护进程操作：**

| 场景 | 命令 | 效果 |
| --- | --- | --- |
| **查看工作台状态** | `simdeliver status` | 显示后台 Web 守护进程健康度与数据库地址 |
| **启动并打开工作台** | `simdeliver up --open` | 确保后台 Web 服务在线并自动在浏览器打开 |
| **停止本地守护进程** | `simdeliver down` | 优雅停止本地后台常驻 Web 进程 |
| **开机登录自启（macOS）** | `simdeliver service install` | 写入 `LaunchAgent`，登录系统后自动后台常驻 |
| **批量并发生产与良率统计** | `simdeliver batch-run --input-dir <dir> --output-dir <out> --workers 4 --resume` | 多进程隔离批处理并生成 `BATCH_YIELD_REPORT.md`（可附加 `--export-failed-to-harbor` 将疑难失败件转为待修大题） |
| **多物体语义场景组装** | `simdeliver assemble-scene --scene <scene.yaml> --output-dir <out>` | 从仓内定版资产组装桌面/房间级 USD 与 MJCF 场景 |
| **导出 Harbor 沙箱大题包** | `simdeliver export-harbor --mode repair --asset-id <id> --difficulty HARD` | 逆向注入分级病灶、通过 Oracle 双盲预检并锁独占台账 |
| **回流 Harbor 跑分与轨迹** | `simdeliver ingest-harbor-runs --jobs-dir <dir>` | 脱敏归档 ATIF 轨迹、筛选 `FRONTIER` 大题并重入库修复件 |
| **容器栈停止 / 重启** | `docker compose stop` / `docker compose start` | 停止或恢复容器运行并完整保留卷内数据 |
| **代码更新后重建容器** | `docker compose up -d --build` | 重新构建无头 Blender + Registry 镜像并滚动更新 |
| **彻底清理容器数据卷** | `docker compose down -v` | 警告：销毁容器并永久清空 PostgreSQL 与 MinIO 数据卷 |

#### 重要维护事项

1. **数据库结构迁移**：首次直接连接外部全新 PostgreSQL 实例时，可执行迁移脚本初始化表结构与 `JSONB` GIN 索引：

   ```bash
   alembic upgrade head
   ```

2. **同步更新 Schema 契约**：修改 Pydantic 数据模型后，请重新导出标准 Schema 文件以通过 CI 一致性检查：

   ```bash
   simdeliver export-schemas --output-dir schemas
   ```

3. **验证本地无头 Blender 路径**：

   ```bash
   ${BLENDER_BIN:-/Applications/Blender.app/Contents/MacOS/Blender} --version
   ```

4. **接入真实手机扫描模型**：
   - 使用 iPhone **Scaniverse / Polycam** 导出 `.glb` 或 `.obj` 放入 `sample_data/iphone_scans/`。
   - 若扫描件底部粘连桌面残片，可在 Web 工作台勾选或 CLI 传入底面平面自动裁切参数，确保质心与碰撞包络准确。

#### 关键细节与文档导航

- `docker compose down -v` **数据清理警告**：该参数会永久删除 PostgreSQL 元数据、交付台账与 MinIO 对象池中的所有资产快照。
- **修改 `Dockerfile` 或后端源码后**：容器部署请携带 `--build` 重新构建镜像。
- **深入设计文档**：
  - [系统架构与实施设计文档](./docs/02_系统架构与实施设计文档.md)（五维质量报告规范、ER 模型、CAS 版本控制与架构演进细节）
  - [流程与设计思路（精简版）](./docs/04_架构与流程思路精简版.md)（核心业务痛点、七步工作台操作流与四大工程权衡）
  - [Harbor 沙箱集成与模型厂商大题交付架构](./docs/05_Harbor沙箱集成与模型厂商大题交付架构.md)（四类模型厂商「大题」诉求、7 表 + CAS 落库模型、防撞题独占锁与轨迹双回流 SOP）

> **技术说明**：本项目支持 Docker 全容器化无头部署与 macOS / Linux 原生虚拟环境双栖运行，内置 GitHub Actions Linux CI 自动执行 Schema 一致性、全套 `pytest` 与容器构建验证。

#### 未来演进路线

后续架构已预留接口扩展支持：`Ray` 多机 K8s/GPU 分布式无头批处理、`PostgreSQL + pgvector` 多模态以图搜 3D 选品、`lakeFS` TB 级数据湖零拷贝分支管理，以及 `Hugging Face LeRobot` 端到端策略训练数据集切片。
