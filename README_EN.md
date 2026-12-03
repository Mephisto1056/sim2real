# SimDeliver (sim2real)

**Language / 语言切换**: [简体中文](./README.md) | English

**SimDeliver (`sim2real`)** is a physics-native **3D data standardization, automated quality verification, and versioned delivery engine** built for Embodied AI and Real2Sim post-processing pipelines. It cleans, decomposes, and validates raw 3D scans while preserving concave collision cavities and articulated joint kinematics, executing the full lifecycle from raw mesh ingestion and multi-format physics export to client-tailored bundle slicing through headless Python automation.

Engineered for **enterprise-grade embodied 3D asset production and delivery**, SimDeliver provides:

- **Full-Stack 3D Web Studio:** Built-in auto-daemonized SimDeliver Studio featuring interactive `<model-viewer>` WebGL inspection, 4-view render galleries, and a 7-stage visual pipeline with 100% real-time parity with the CLI.
- **High-Reliability Warehouse Backend:** Powered by FastAPI and SQLAlchemy 2.0, integrating PostgreSQL 16 (native `JSONB` + GIN indexes), Alembic, and MinIO (S3-compatible) / CAS content-addressable deduplicated storage for concurrent multi-worker ingestion.
- **Containerized Headless Architecture:** Headless Blender 4.2 LTS, MuJoCo physics engine, PostgreSQL 16, and MinIO run in decoupled containers, compatible with both macOS Apple Silicon local development and Linux batch clusters.
- **Physics-Native Standardization:** Automates `Y-up` to `Z-up` alignment, ground-plane cropping, `CoACD` concave convex decomposition, and revolute/prismatic joint binding, exporting `OpenUSD (.usda/.usdc)`, `URDF`, and `MuJoCo MJCF` in one pass.
- **Triple Release Gates & Client Slicer:** Combines Pixar `usdchecker`, 500-step headless `MuJoCo` gravity settling smoke tests, and `Gate C` SHA256 documentation parity verification, generating 5-dimensional Quality Reports and deterministic client `.tar.gz` slices with full ledger traceability.
- **Harbor Sandbox Integration & Trajectory Loop:** Native outbound/inbound integration with [Harbor Framework](https://harborframework.com) for foundation model vendors—exporting multi-step RL/benchmark task sandboxes (`ASSET_REPAIR`, `SCENE_SYNTHESIS`, `ARTICULATED_MANIPULATION`) with standalone milestone physics verifiers, Oracle double-blind preflight checks, role-based exclusivity locks, and scrubbed ATIF SFT trajectory harvesting.

---

SimDeliver includes an automatic background daemon (`simdeliver.daemon`): running any `simdeliver` CLI command keeps the Web Studio live at `http://127.0.0.1:8000` and seamlessly falls back to persistent local SQLite + local CAS storage when Docker is offline. Pass `--no-auto-web` or set `SIMDELIVER_AUTO_WEB=0` for silent headless batch scripts.

<h2 id="quick-start">Quick Start</h2>

#### Prerequisites

Ensure your environment meets either runtime mode:

1. **Container Production Mode (Recommended)**: **Docker** and **Docker Compose v2**
2. **Local Development Mode**: **Python 3.11+** and **Blender 4.2 LTS**

#### Installation

##### 1. Clone Repository & Configure Environment

```bash
git clone https://github.com/Mephisto1056/sim2real.git
cd sim2real

# Optional environment overrides (sensible defaults are built in):
# - DATABASE_URL (defaults to local port 5433 PostgreSQL, auto-falls back to SQLite offline)
# - STORAGE_URI (local CAS directory or s3:// URI for MinIO / S3)
# - BLENDER_BIN (path to local headless Blender executable)
```

##### 2. Build & Launch Services

```bash
# Option A: Launch full production stack via Docker Compose (PostgreSQL 16 + MinIO + Registry Studio)
docker compose up -d --build
docker compose logs -f registry

# Option B: Local virtualenv setup with auto-started 3D Web Studio
python3.11 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
simdeliver up --open
```

> **Note**: Verify Docker Compose v2 via `docker compose version`. On macOS with Colima, run `colima start` prior to `docker compose up`.

#### Getting Started

Once running, open **`http://127.0.0.1:8000`** in your browser to access SimDeliver Studio. See the [Deployment Guide](#deployment-guide) below for full CLI and operations commands.

---

<h2 id="why-simdeliver">Why SimDeliver</h2>

### Beyond Format Conversion: Verified Physics & Traceable Delivery

Conventional 3D conversion scripts stop at surface mesh translation, leaving downstream simulation teams with **sealed mug cavities, millimeter-as-meter scale blowups, case-sensitive Linux texture breaks, and unstable inertia explosions**. SimDeliver bridges raw scans to simulation-ready training environments through two tightly integrated engines:

### Key Engineering Capabilities

- **Self-Healing Compatibility Doctor**  
  Detects and auto-fixes `macOS` to `Linux` case-mismatched relative paths, broken texture links, zero-mass bodies, and non-positive-definite inertia tensors.
- **MuJoCo 500-Step Headless Physics Smoke Test**  
  Simulates gravity settling and joint trajectory tracking in a headless sandbox prior to warehouse admission, blocking floor penetration, velocity divergence, and stuck joints.
- **CoACD Concavity Preservation & Articulated Assembly**  
  Performs adaptive convex decomposition and hinge/slide joint binding for mugs, bins, and articulated cabinets.
- **CAS Deduplication & SemVer Lineage**  
  Stores binary blobs by SHA256 digest so collision updates never duplicate large textures across versions, with built-in cross-version metric and file `Version Diff`.
- **Multi-Worker Batch Runner & FPY Yield Reports**  
  Processes asset batches concurrently with fault isolation, checkpoint resume, First-Pass Yield (FPY), and defect Pareto aggregation.
- **Scene-Level Semantic Assembly**  
  Composes multi-object tabletop or room scenes (`OpenUSD` + `MJCF`) from published warehouse assets (`asset_id@semver`) via declarative `scene.yaml` specs.

---

<h2 id="system-architecture">System Architecture & Workflow</h2>

SimDeliver's architecture follows **physics-verification-first**, **immutable content-addressable storage (CAS)**, and **decoupled production vs. client slicing** principles. All diagrams are pure vector `.svg` assets rendered at native sharpness across any display resolution.

### 1. Asset Filtering & Client Profile Slicing Flow

Multi-dimensional `JSONB` search -> CAS/MinIO snapshot materialization -> Client Profile pruning, deterministic `.tar.gz` packaging, and ledger recording:

![Delivery Slicing Architecture (English)](./assets/delivery_slicing_en.svg)

<details>
<summary>View Chinese Diagram (切换查看中文版架构图)</summary>

![选品检索与定制切片架构（中文版）](./assets/delivery_slicing_zh.svg)

</details>

### 2. Raw Scan Ingestion, Headless Standardization & Warehouse Flow

Upstream scan ingestion -> Headless Blender standardization & `CoACD` physics export -> Triple QA gates & CAS deduplicated ingestion:

![Ingest and Production Pipeline Architecture (English)](./assets/ingest_pipeline_en.svg)

<details>
<summary>View Chinese Diagram (切换查看中文版架构图)</summary>

![粗模接入与版本入库架构（中文版）](./assets/ingest_pipeline_zh.svg)

</details>

### 3. End-to-End Workflow Execution Sequence

Event-driven **multi-stage quality gating and self-healing diagnostics** execution sequence:

1. **Ingestion & Topology Baseline**
   - Web Studio or CLI submits a raw scan (or `assembly.yaml` articulated spec) with pipeline parameters.
   - `Ingest` sniffs unit scale, checks texture case-sensitivity, and freezes the pre-clean topology profile.
2. **Headless Geometry Clean & Multi-Format Physics Export**
   - Isolated headless `Blender 4.2` worker executes `Z-up` rotation, ground-plane cropping, `Z=0` alignment, and 4-view PNG rendering.
   - `CoACD` generates convex collision hulls alongside positive-definite inertia estimation and `OpenUSD / URDF / MJCF` exports.
3. **Self-Healing Diagnostics & Simulation Sandbox Verification**
   - `Compatibility Doctor` heals cross-platform path casing and invalid inertia tensors.
   - `QA Gate` runs Pixar `usdchecker`, headless `MuJoCo` (500-step settling + joint actuation), and `Gate C` documentation SHA256 parity checks.
4. **Observability & Atomic Warehouse Admission**
   - Live stage progress, interactive 3D previews, and 5D Quality Reports (`S / A / B / REJECT`) sync to Web Studio.
   - Passed assets are deduplicated into `CAS / MinIO` and atomically registered in `PostgreSQL 16` under a new SemVer record.

![Workflow Execution Sequence (English)](./assets/workflow_execution_en.svg)

<details>
<summary>View Chinese Diagram (切换查看中文版时序图)</summary>

![工作流执行时序图（中文版）](./assets/workflow_execution_zh.svg)

</details>

---

<h2 id="tech-stack">Tech Stack</h2>

**Frontend & 3D Visualization**:
`HTML5 / Vanilla JS`, `CSS Design Tokens`, `<model-viewer> (WebGL 3D)`, `Rerun.io (.rrd Trajectory Replay)`, `Jinja2`

**Backend & Data Infrastructure**:
`FastAPI`, `SQLAlchemy 2.0`, `Alembic`, `PostgreSQL 16 (JSONB + GIN)`, `MinIO (S3)`, `SQLite (Offline Fallback)`, `Docker Compose`

**3D Geometry & Physics Simulation**:

- Geometry & Convex Decomposition: `Headless Blender 4.2 LTS (bpy)`, `Trimesh`, `CoACD`, `Pillow`
- Physics & Contract Validation: `MuJoCo 3.1+`, `OpenUSD (pxr / usdchecker)`, `Pydantic V2`, `JSON Schema (Draft 2020-12)`

---

<h2 id="deployment-guide">Deployment Guide</h2>

#### CLI & Web Parity Example

```bash
python3.11 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

# Run full standardization, QA gating, warehouse ingestion, and auto-publish
simdeliver run \
  --input sample_data/synthetic_upstream/mug_raw.glb \
  --output-dir deliveries/mug_v1 \
  --asset-id mug_raw \
  --category tabletop \
  --material ceramic \
  --ingest \
  --auto-publish

# Slice a client-tailored Sample .tar.gz and log traceability ledger entry
simdeliver export-sample \
  --asset-id mug_raw \
  --semver 1.0.0 \
  --profile isaac_usd \
  --client-name "Demo Robotics Lab"

# Export a Harbor long-horizon sandbox task with Oracle preflight & exclusivity lock
simdeliver export-harbor \
  --mode repair \
  --asset-id mug_raw \
  --semver 1.0.0 \
  --difficulty HARD \
  --reward-mode dense \
  --client-name "ModelVendor_PostTrain" \
  --exclusivity EXCLUSIVE_EVAL

# Ingest Harbor rollout logs (scrubbed SFT trajectories, FRONTIER certification & repaired assets)
simdeliver ingest-harbor-runs \
  --jobs-dir deliveries/harbor_jobs \
  --purpose MODEL_PROFILING
```

#### Operations & Management Commands

| Scenario | Command | Description |
| --- | --- | --- |
| **Check Studio Status** | `simdeliver status` | Show background Web daemon health and active DB URL |
| **Start & Open Studio** | `simdeliver up --open` | Ensure background Studio is live and open browser |
| **Stop Local Daemon** | `simdeliver down` | Gracefully stop background Web Studio process |
| **Batch Production & FPY** | `simdeliver batch-run --input-dir <dir> --output-dir <out> --workers 4 --resume` | Parallel isolated batch run (`--export-failed-to-harbor` converts failures to repair tasks) |
| **Scene Assembly** | `simdeliver assemble-scene --scene <scene.yaml> --output-dir <out>` | Compose multi-object USD & MJCF scene from warehouse |
| **Export Harbor Task Pack** | `simdeliver export-harbor --mode repair --asset-id <id> --difficulty HARD` | Build Harbor RL/eval sandbox task with Oracle preflight & exclusivity lock |
| **Ingest Harbor Rollouts** | `simdeliver ingest-harbor-runs --jobs-dir <dir>` | Archive scrubbed ATIF trajectories, certify `FRONTIER` tasks & re-ingest repairs |
| **Self-Heal Package** | `simdeliver doctor --package-dir <dir> --fix` | Auto-repair Linux path casing and inertia tensors |
| **Contract Validation** | `simdeliver validate --package-dir <dir>` | Verify JSON Schemas and Gate C SHA256 parity |
| **Run Test Suite** | `pytest -v` | Execute unit tests and bad-package regression suite |
| **Rebuild Containers** | `docker compose up -d --build` | Rebuild headless Blender + Registry image |
| **Purge Volumes** | `docker compose down -v` | Warning: Destroy containers and wipe PG/MinIO volumes |
