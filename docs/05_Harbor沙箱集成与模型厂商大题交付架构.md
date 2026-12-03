# SimDeliver × Harbor 沙箱集成与模型厂商「大题」交付架构设计

## 一、 业务定位与核心架构原则

面向大模型厂商（基座 Post-Training Agent 组、空间智能/世界模型组、具身智能 VLA 组、评测榜单组）的数据商业化场景中，单纯交付静态 3D 压缩包已不足以覆盖其强化学习（RL Rollout）与能力评测需求；客户高溢价采购的核心标的，是**带确定性物理 Verifier 的标准化 Docker 沙箱环境（Harbor Task）**以及**通过物理真实验收的黄金 SFT 轨迹**。

`SimDeliver` 与 **Harbor Framework** 采用 **「底座不动、一出一回薄层挂载」** 的架构准则：
- **核心底座不变**：引擎一（Blender 无头清洗 + CoACD 凸分解 + MuJoCo 500 步沉降与关节物理门禁 Gate A/B/C）与引擎二（PostgreSQL/SQLite + CAS 去重仓库）保持原有契约与稳定性；
- **输出管道扩展（Outbound）**：新增 `simdeliver.harbor` 子包，支持从母仓按客户诉求组装「单品工程修复大题」「多资产空间场景合成大题」「铰链家具灵巧交互大题」，执行 **Oracle 双盲预检（`solve.sh = 1.0` 且 `empty = 0.0`）** 与**客户独占锁（Exclusivity）防撞题校验**后打包交付；
- **回流管道扩展（Inbound）**：批处理未过门禁的真实疑难脏件可一键转为内部 Harbor 待修任务，夜间调度 Agent 修复后重过门禁回流扩充主仓；同时将沙箱产出的各模型试跑得分（筛选高区分度难题）与 ATIF 交互轨迹归档至 CAS 变现。

---

## 二、 不同模型厂商客户的「长程综合大题」诉求拆解

单步简单任务（“小题”，如单一格式转换）在主流基座模型上 Pass@1 已超 90%，既无评测区分度，RL 训练也无法提供有效梯度（Advantage ≈ 0）。本系统聚焦生产 **15~50 步交互链路、跨多工具/多资产协同、带分段里程碑判分的「综合大题」**：

| 客户团队类型 | 核心「大题」形态（15~50 步 Horizon） | 沙箱初始输入物料（`/workspace`） | 多步博弈与推理链难点 | 分段里程碑判分（写入 `/logs/verifier/reward.json`） |
| :--- | :--- | :--- | :--- | :--- |
| **1. 基座后训练 / Coding & Terminal Agent 组** | **实景脏扫描 → 全栈可训练数字孪生工程大题** (`ASSET_REPAIR`) | 原始粗扫网格（含尺度/轴向错位、底面残影粘连、贴图断链）+ 多部件装配规格说明 | 自主探查网格拓扑 → 编写无头 `bpy` 切除噪点与重映射贴图 → 拆分活动部件并推算铰链轴向 → 调用 CoACD 控制凹腔留空 → 生成 URDF/MJCF 配平正定惯量 → 运行 MuJoCo 迭代排障 | **5 阶密集奖励（总和 1.0）**：<br>• `M1_scale_and_zup` (`0.15`)<br>• `M2_topology_and_faces` (`0.15`)<br>• `M3_concave_collision` (`0.25`)<br>• `M4_mujoco_settle_stability` (`0.25`)<br>• `M5_articulation_travel` (`0.20`) |
| **2. 多模态 / 空间智能与世界模型组** | **多约束桌面/房间级语义场景合成与物理排障大题** (`SCENE_SYNTHESIS`) | 本地预置多个定版单品资产目录（`catalog/`，含干扰项）+ 空间方位与功能无干涉约束 | Agent 需筛选合规单品、计算三维位姿矩阵输出 `scene.yaml` / `scene.usda` / `scene.xml`，渲染检视朝向并在物理引擎验证重力沉降稳固性与柜门开合无碰撞干涉 | **4 阶空间物理奖励**：<br>• `M1_catalog_and_budget` (`0.20`)<br>• `M2_zero_aabb_penetration` (`0.25`)<br>• `M3_gravity_settle_under_5mm` (`0.25`)<br>• `M4_spatial_and_clearance` (`0.30`) |
| **3. 具身智能 VLA / 机器人规划组** | **多阶段因果依赖的关节交互与状态编排大题** (`ARTICULATED_MANIPULATION`) | 预组装交互场景 MJCF + 带阻尼铰链家具 + 遮挡/目标物体 + 纯 CPU/EGL 轻量控制环境 | 长程因果链（如先开下层抽屉移走阻碍物并关回抽屉，再开上层柜门放入目标物并闭锁），顺序或力控失误即发生物理干涉锁死 | **时序状态机奖励**：<br>按物理关键帧校验各关节 `qpos` 行程、接触力峰值安全界与目标物体终态包围盒落点 |
| **4. 模型评测基准（Benchmark）榜单组** | **高区分度（Pass@1 10%~35%）对抗诊断独占大题** | 经内部多模型试跑筛选出的复合病灶难题（常源自真实产线拦截件） | 要求 `solution/solve.sh` 100% 满分可解、主流模型有明确失分梯度，且签署客户评测独占锁后严禁向竞品二次交付 | **严格 Binary 门禁 (`0` / `1`)** + 细粒度失败里程碑归因码 |

---

## 三、 核心落库架构：PostgreSQL 7 表 + JSONB + CAS 三层设计

### 1. 三层存储职责边界
1. **CAS 内容寻址对象池（`warehouse_store/blobs/` & `artifacts/`）**：
   - `blobs/` 按 SHA-256 去重存储：**修前原始粗模归档（Raw Source）**、**修后标准真值资产（Clean Snapshot）**、**回流收割的脱敏 ATIF 轨迹（`.atif.jsonl`）**。多道场景大题复用同一套高精度家具与贴图时实现零冗余占用。
   - `artifacts/harbor_tasks/` 存储通过双盲预检的确定性 `.tar.gz` Harbor 任务包。
2. **PostgreSQL / SQLite 关系事务层（7 张核心表）**：
   - 在原有 4 张表（`assets`、`asset_versions`、`samples_catalog`、`delivery_records`）基础上，新增 3 张 Harbor 业务表（`harbor_tasks`、`harbor_task_assets`、`harbor_rollout_runs`），解决**多资产 `M:N` 组合血缘**、**角色化防撞题独占锁传导**与**试跑/修模轨迹回流溯源**。
3. **`JSONB` 弹性指标层**：
   - 存储分段里程碑判分配置（`rubric_config_json`）、可控破损注入配方（`mutation_recipe_json`）与多模型试跑区分度画像（`benchmark_summary_json`），支持无需 DDL 扩展新题型并直接按模型通过率检索。

### 2. 数据库 ER 关系图

```mermaid
erDiagram
    ASSETS ||--o{ ASSET_VERSIONS : "1:N 版本演进"
    ASSET_VERSIONS ||--o{ HARBOR_TASK_ASSETS : "按角色被大题引用"
    HARBOR_TASKS ||--|{ HARBOR_TASK_ASSETS : "M:N 关联1~N个资产"
    HARBOR_TASKS ||--o{ HARBOR_ROLLOUT_RUNS : "预检/试跑/修模回流记录"
    HARBOR_ROLLOUT_RUNS o|--o| ASSET_VERSIONS : "修模成功回流生成新版本"
    ASSET_VERSIONS o|--o{ SAMPLES_CATALOG : "静态单品Sample"
    HARBOR_TASKS o|--o{ SAMPLES_CATALOG : "Harbor大题Sample"
    SAMPLES_CATALOG ||--o{ DELIVERY_RECORDS : "交付溯源与独占锁台账"
```

### 3. 新增与扩展字段契约说明
- **`asset_versions`（增量扩展）**：
  - `raw_source_sha256`（可选 `String(64)`）：记录入库前原始粗模文件或装配体归档的 CAS SHA-256，锁死「脏考题输入 ↔ 干净真值答案」配对关系。
- **`harbor_tasks`（新增主表）**：
  - `task_id`（主键，如 `hb_repair_mug_raw_medium`）、`semver`、`title`、`task_archetype`（`ASSET_REPAIR` / `SCENE_SYNTHESIS` / `ARTICULATED_MANIPULATION`）、`difficulty_tier`（`EASY` / `MEDIUM` / `HARD` / `FRONTIER`）、`target_horizon_steps`、`source_origin`（`BATCH_FAIL_REAL` / `MUTATED_SYNTHETIC` / `COMPOSITE_CURATED`）、`reward_mode_default`（`dense` / `binary`）、`mutation_recipe_json`、`rubric_config_json`、`oracle_verified`、`benchmark_summary_json`、`task_snapshot_uri`。
- **`harbor_task_assets`（新增 `M:N` 血缘关联表）**：
  - `task_id` + `asset_version_id`（外键，针对纯未入库失败粗模可为空并记录 `raw_asset_ref`）+ `asset_role`（`RAW_TARGET` 核心考题件 / `SCENE_CATALOG` 场景候选道具 / `DISTRACTOR` 干扰项 / `ORACLE_REF` 判分真值参照）。
  - **独占传导规则**：若某次交付将某大题设为 `EXCLUSIVE_EVAL` 或 `EXCLUSIVE_TRAIN`，系统锁定该 `task_id` 及其关联的 `RAW_TARGET` 资产不可再切给其他客户的互斥包，但 `SCENE_CATALOG` 通用道具不受连带封锁。
- **`harbor_rollout_runs`（新增执行与回流表）**：
  - `run_id`、`task_id`、`run_purpose`（`ORACLE_PREFLIGHT` / `MODEL_PROFILING` / `INTERNAL_AUTO_REPAIR` / `SFT_HARVEST`）、`agent_id`、`model_name`、`reward_scalar`、`passed`、`interaction_steps`、`milestone_scores_json`、`trajectory_sha256`（CAS 中脱敏 ATIF 轨迹）、`produced_asset_version_id`（内部修模成功入仓的新版本 UUID）。
- **`samples_catalog` & `delivery_records`（增量扩展）**：
  - `samples_catalog.asset_version_id` 改为可空，新增可选外键 `harbor_task_id`，统一纳管单品静态包与多资产 Harbor 大题包；
  - `delivery_records` 新增 `exclusivity_scope`（`PUBLIC_POC` / `EXCLUSIVE_EVAL` / `EXCLUSIVE_TRAIN`）、`exclusive_until` 与 `include_trajectories` 标记。

---

## 四、 全链路四大业务流程（SOP）

```mermaid
flowchart LR
    A["1. 原料分流 SOP\n80%过检入主仓(留Raw哈希)\n20%失败件转内部待修大题"] --> B["2. 大题工厂与定级 SOP\n缺陷裂变/多资产组题\n→ Oracle双盲预检\n→ 模型试跑筛掉水题"]
    B --> C["3. 售前切片与防撞题 SOP\n按客户团队选大题+Reward模式\n→ 独占锁冲突拦截\n→ 导出秒启动Harbor包"]
    A -.-> D["4. 夜间修模与轨迹回流 SOP\nHarbor跑Agent修疑难件\n→ 过Gate重入主仓\n→ 收割ATIF黄金轨迹随包变现"]
    D -.-> B
```

1. **SOP 1（原料双轨分流）**：日常 `simdeliver run / batch-run` 过检资产入 `asset_versions` 并保存原始粗模 Blob；未过检的 20% 真实扫描脏件通过 `--export-failed-to-harbor` 自动登记为 `BATCH_FAIL_REAL` 待修任务，不丢弃任何高价值疑难样本。
2. **SOP 2（大题构造、双盲预检与防“水题”定级）**：
   - 利用 `mutator` 对干净母本注入分级复合病灶（Easy 尺度轴向 / Medium 贴图断链+碰撞退化 / Hard 关节轴偏置+底面粘连），或组合多单品构建空间场景大题；
   - 强制执行 **Oracle Pre-flight**：验证 `solution/solve.sh` 拿满分且空工作区得低分/零分；
   - 导入模型试跑日志后自动计算平均步数与通过率：若主流模型通过率 `> 80%` 或步数过短则拒绝认证为 `FRONTIER` 大题，倒逼叠加约束升难。
3. **SOP 3（定制打样与独占锁防撞题交付）**：面向不同客户部门一键切出标准 Harbor 目录（共享预装 Blender 4.2 + MuJoCo 的 `Dockerfile.harbor-base` 实现秒级拉起），提交前校验 `delivery_records` 独占锁，可选随包附带 CAS 中已验证的黄金 SFT 轨迹。
4. **SOP 4（内部疑难件修复与轨迹双回流）**：通过 `simdeliver ingest-harbor-runs` 扫描 Harbor 执行目录，达标产物经原有三重门禁复核后入库为新版本，成功交互轨迹自动脱敏入 CAS 沉淀为高毛利 SFT 数据资产。

---

## 五、 代码模块与命令行接口清单

- **核心模块**：`src/simdeliver/harbor/`
  - `models.py`：Harbor 大题、分段里程碑 Rubric、独占策略与回流轨迹 Pydantic V2 契约
  - `verifier_cli.py`：脱库独立物理判分器（支持 `repair` 单品五阶评分与 `scene` 多资产四阶空间物理评分，输出 `reward.txt` + `reward.json`）
  - `mutator.py`：可控缺陷逆向注入器（`easy` / `medium` / `hard` 确定性破损生成）
  - `exporter.py`：标准 Harbor 任务包生成器、Oracle 双盲预检器与独占锁校验打包器
  - `ingestor.py`：Harbor Rollout 跑分画像、ATIF 轨迹收割与修复资产重入仓回流器
- **CLI 命令**：
  - `simdeliver export-harbor`：从已入库资产、场景配置或缺陷裂变构建并导出标准 Harbor 大题包（记入交付台账）
  - `simdeliver ingest-harbor-runs`：回流解析 Harbor 执行目录（更新模型区分度画像、归档 SFT 轨迹、将修通资产入仓）
  - `simdeliver batch-run --export-failed-to-harbor <dir>`：批处理拦截失败件自动转化为 Harbor 修复任务
