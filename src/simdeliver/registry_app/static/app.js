/* SimDeliver Studio — Unified Web & CLI Frontend Controller */

const state = {
  currentView: "overview",
  warehouseLayout: "cards",
  assets: [],
  profiles: [],
  selectedProfileId: "isaac_usd",
  workspaceInputs: { upstream_inputs: [], package_dirs: [], batch_dirs: [] },
  activeJobId: null,
  pollTimer: null,
  sceneObjects: [],
  currentDetail: null,
};

const VIEW_META = {
  overview: ["总览驾驶舱 (Executive Overview)", "实时监控具身 3D 资产良率、版本仓存储指标与双引擎工具链就绪状态"],
  studio: ["3D 后道生产中心 (Engine 1 Pipeline Studio)", "支持拖拽上传粗模或选择扫描件，在线运行 Blender 清洗、CoACD 凸分解、MuJoCo 门禁与入库"],
  "batch-scene": ["批量产线与多物体语义场景组装", "并发执行数据集良率统计 (FPY) 与一键组装 OpenUSD / MuJoCo 语义桌面场景"],
  warehouse: ["资产入库总仓 (PostgreSQL JSONB Warehouse)", "支持按分类、评级、关节、面数与凸包上限毫秒级检索不可变资产快照"],
  inspector: ["三维交互检视与五维质量报告中心", "在线旋转 3D GLB 网格、查看四视角标准渲染图、核验五维得分与单文件 CAS 下载"],
  diff: ["SemVer 版本演进树与跨版本 Diff", "管理资产版本状态流转 (VERIFIED → PUBLISHED → DEPRECATED) 并对比跨版本指标变化"],
  samples: ["售前定制 Sample 切片与客户交付台账", "按客户仿真器规格 10 秒切出确定性 .tar.gz 交付包并自动记录溯源台账"],
};

function esc(val) {
  if (val === null || val === undefined) return "";
  return String(val)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function showToast(msg) {
  const stack = document.getElementById("toast-stack");
  const el = document.createElement("div");
  el.className = "toast";
  el.textContent = msg;
  stack.appendChild(el);
  setTimeout(() => el.remove(), 3400);
}

function copyText(text) {
  navigator.clipboard.writeText(text).then(() => showToast("已复制到剪贴板"));
}

function copyTextById(id) {
  const el = document.getElementById(id);
  if (el) copyText(el.textContent.trim());
}

/* ==================== 导航切换 ==================== */
document.querySelectorAll(".nav-item").forEach((btn) => {
  btn.addEventListener("click", () => switchView(btn.dataset.view));
});

function switchView(name) {
  state.currentView = name;
  document.querySelectorAll(".nav-item").forEach((b) =>
    b.classList.toggle("active", b.dataset.view === name)
  );
  document.querySelectorAll(".view-pane").forEach((v) =>
    v.classList.toggle("active", v.id === "view-" + name)
  );
  const meta = VIEW_META[name] || [name, ""];
  document.getElementById("topbar-heading").textContent = meta[0];
  document.getElementById("topbar-subtitle").textContent = meta[1];

  if (name === "overview") loadOverview();
  if (name === "warehouse") loadAssets();
  if (name === "inspector" && !state.currentDetail) populateAssetSelectors(true);
  if (name === "diff") populateDiffSelectors();
  if (name === "samples") {
    populateSampleSelectors();
    loadDeliveries();
  }
  if (name === "batch-scene") {
    populateSceneAssetDropdown();
    loadAssembledScenes();
  }
}

function switchStudioTab(tab, btn) {
  btn.parentElement.querySelectorAll(".sub-tab").forEach((b) => b.classList.remove("active"));
  btn.classList.add("active");
  document.getElementById("studio-pane-run").style.display = tab === "run" ? "block" : "none";
  document.getElementById("studio-pane-tools").style.display = tab === "tools" ? "block" : "none";
}

function switchInspectorSubTab(tab, btn) {
  btn.parentElement.querySelectorAll(".sub-tab").forEach((b) => b.classList.remove("active"));
  btn.classList.add("active");
  ["files", "readme", "html-report", "raw-json"].forEach((k) => {
    document.getElementById("insp-tab-" + k).style.display = k === tab ? "block" : "none";
  });
}

function toggleJobDrawer(open) {
  document.getElementById("drawer-backdrop").classList.toggle("open", open);
  document.getElementById("job-drawer").classList.toggle("open", open);
  if (open) loadJobsList();
}

/* ==================== 全局总览与资源初始化 ==================== */
async function loadOverview() {
  const res = await fetch("/api/overview");
  if (!res.ok) return;
  const data = await res.json();

  document.getElementById("sb-dialect").textContent = data.database_dialect.toUpperCase();
  document.getElementById("sb-blobs").textContent = data.cas_blob_count;
  document.getElementById("health-chip").textContent = `🟢 在线 (${data.database_dialect.toUpperCase()})`;

  const k = data.kpis;
  document.getElementById("kpi-assets").textContent = k.total_assets;
  document.getElementById("kpi-published").textContent = k.published_assets;
  document.getElementById("kpi-articulated").textContent = k.articulated_assets;
  document.getElementById("kpi-versions").textContent = k.total_versions;
  document.getElementById("kpi-blobs").textContent = data.cas_blob_count;
  document.getElementById("kpi-score").textContent = k.avg_qa_score.toFixed(1);
  document.getElementById("kpi-deliveries").textContent = k.total_deliveries;
  document.getElementById("kpi-samples").textContent = k.total_samples;
  document.getElementById("kpi-profiles").textContent = data.profiles_count;
  document.getElementById("nav-asset-count").textContent = k.total_assets;
  document.getElementById("nav-dlv-count").textContent = k.total_deliveries;
  updateRunningBadge(k.running_jobs);

  // 材质下拉填充
  const matSel = document.getElementById("run-material");
  if (matSel && matSel.options.length === 0 && data.materials) {
    matSel.innerHTML = Object.entries(data.materials)
      .map(([name, rho]) => `<option value="${esc(name)}" ${name === "default" ? "selected" : ""}>${esc(name)} (${rho} kg/m³)</option>`)
      .join("");
    updateRunCliPreview();
  }

  // 质量等级进度条
  const totalG = Math.max(1, k.total_assets);
  const gDist = data.grade_distribution || {};
  document.getElementById("ov-grade-bars").innerHTML = ["S", "A", "B", "REJECT"]
    .map((g) => {
      const cnt = gDist[g] || 0;
      const pct = Math.round((cnt / totalG) * 100);
      return `
        <div style="margin-bottom:8px;">
          <div style="display:flex; justify-content:space-between; font-size:12px; margin-bottom:3px;">
            <span><span class="badge grade-${g}">${g}</span> 评级资产</span>
            <span class="mono">${cnt} (${pct}%)</span>
          </div>
          <div class="progress-track"><div class="progress-fill" style="width:${pct}%;"></div></div>
        </div>`;
    })
    .join("");

  // 工具链矩阵
  document.getElementById("ov-toolchain-grid").innerHTML = Object.entries(data.toolchain || {})
    .map(
      ([k, v]) => `
      <div style="background:var(--bg-card-alt); border:1px solid var(--border); border-radius:6px; padding:7px 10px; font-size:12px;">
        <div>${v.ready ? "🟢" : "🟠"} <strong style="text-transform:uppercase;">${esc(k)}</strong></div>
        <div class="mono" style="color:var(--text-dim); font-size:11px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;" title="${esc(v.detail)}">${esc(v.detail)}</div>
      </div>`
    )
    .join("");

  // 最近入库卡片
  const recentBox = document.getElementById("ov-recent-assets");
  if ((data.recent_assets || []).length === 0) {
    recentBox.innerHTML = `<div style="color:var(--text-muted); padding:20px 0;">仓库暂无资产，点击右上角「＋ 新建 3D 生产任务」一键体验全链路标准化入库！</div>`;
  } else {
    recentBox.innerHTML = data.recent_assets.map(renderAssetCardHtml).join("");
  }

  // 最近作业流
  const jobsBox = document.getElementById("ov-recent-jobs");
  const rJobs = data.recent_jobs || [];
  jobsBox.innerHTML =
    rJobs
      .slice(0, 5)
      .map(
        (j) => `
      <div style="padding:8px 0; border-bottom:1px solid var(--border); display:flex; justify-content:space-between; align-items:center; gap:8px;">
        <div style="min-width:0;">
          <div style="font-size:12.5px; font-weight:600; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">
            <span class="mono" style="color:var(--accent);">[${esc(j.source.toUpperCase())}]</span> ${esc(j.title)}
          </div>
          <div style="font-size:11px; color:var(--text-dim);">${esc(j.current_stage)} · ${j.elapsed_s}s</div>
        </div>
        <span class="badge status-${esc(j.status)}">${esc(j.status)}</span>
      </div>`
      )
      .join("") || `<div style="color:var(--text-muted); font-size:12px;">暂无任务执行记录</div>`;
}

async function loadWorkspaceInputs() {
  const res = await fetch("/api/workspace/inputs");
  if (!res.ok) return;
  const data = await res.json();
  state.workspaceInputs = data;

  const presetSel = document.getElementById("run-preset-select");
  const currentVal = presetSel.value;
  presetSel.innerHTML =
    `<option value="">-- 选择示例扫描粗模或 Web 上传模型 (${data.upstream_inputs.length} 个可用) --</option>` +
    data.upstream_inputs
      .map((item) => `<option value="${esc(item.path)}" data-cat="${esc(item.category)}">${esc(item.label)}</option>`)
      .join("");
  if (currentVal) presetSel.value = currentVal;
  if (!document.getElementById("run-input-path").value && data.upstream_inputs.length > 0) {
    document.getElementById("run-input-path").value = data.upstream_inputs[0].path;
    updateRunCliPreview();
  }

  document.getElementById("pkg-dirs-datalist").innerHTML = (data.package_dirs || [])
    .map((d) => `<option value="${esc(d)}"></option>`)
    .join("");
  document.getElementById("batch-dirs-datalist").innerHTML = (data.batch_dirs || [])
    .map((d) => `<option value="${esc(d)}"></option>`)
    .join("");
}

/* ==================== 生产中心 (Studio: Upload & Run & Tools) ==================== */
function setupDropzone() {
  const dz = document.getElementById("upload-dropzone");
  if (!dz) return;
  ["dragenter", "dragover"].forEach((ev) =>
    dz.addEventListener(ev, (e) => {
      e.preventDefault();
      dz.classList.add("dragover");
    })
  );
  ["dragleave", "drop"].forEach((ev) =>
    dz.addEventListener(ev, (e) => {
      e.preventDefault();
      dz.classList.remove("dragover");
    })
  );
  dz.addEventListener("drop", (e) => {
    const file = e.dataTransfer?.files?.[0];
    if (file) uploadModelFile(file);
  });
}

function handleFileSelected(event) {
  const file = event.target.files?.[0];
  if (file) uploadModelFile(file);
}

async function uploadModelFile(file) {
  const hint = document.getElementById("upload-status-hint");
  hint.textContent = `⏳ 正在流式上传 ${file.name} (${(file.size / 1024 / 1024).toFixed(2)} MB)...`;
  const res = await fetch(`/api/workspace/upload?filename=${encodeURIComponent(file.name)}`, {
    method: "POST",
    body: file,
  });
  const data = await res.json();
  if (!res.ok) {
    hint.textContent = `❌ 上传失败: ${data.detail || "未知错误"}`;
    return;
  }
  hint.textContent = `✅ 已上传至工作区: ${data.input_path}`;
  document.getElementById("run-input-path").value = data.input_path;
  document.getElementById("run-asset-id").value = data.suggested_asset_id;
  updateRunCliPreview();
  await loadWorkspaceInputs();
  showToast(`模型上传成功: ${file.name}`);
}

function applyPresetInput() {
  const sel = document.getElementById("run-preset-select");
  const chosen = sel.options[sel.selectedIndex];
  if (!sel.value) return;
  document.getElementById("run-input-path").value = sel.value;
  if (chosen?.dataset?.cat) {
    document.getElementById("run-category").value = chosen.dataset.cat;
  }
  const parts = sel.value.split("/");
  const last = parts[parts.length - 1];
  const stem = last === "assembly.yaml" ? parts[parts.length - 2] : last.replace(/\.[^.]+$/, "");
  document.getElementById("run-asset-id").value = stem;
  updateRunCliPreview();
}

function collectRunFormPayload() {
  const inputPath = document.getElementById("run-input-path").value.trim();
  const assetId = document.getElementById("run-asset-id").value.trim() || null;
  const version = document.getElementById("run-version").value.trim() || "1.0.0";
  return {
    input_path: inputPath,
    asset_id: assetId,
    version,
    auto_bump: true,
    bump: document.getElementById("run-bump").value,
    category: document.getElementById("run-category").value,
    material: document.getElementById("run-material").value || "default",
    target_faces: parseInt(document.getElementById("run-faces").value || "5000", 10),
    crop_ground: document.getElementById("run-crop-ground").checked,
    skip_render: document.getElementById("run-skip-render").checked,
    ingest: document.getElementById("run-ingest").checked,
    auto_publish: document.getElementById("run-publish").checked,
    notes: document.getElementById("run-notes").value.trim(),
  };
}

function updateRunCliPreview() {
  const p = collectRunFormPayload();
  const inferredId = p.asset_id || (p.input_path ? p.input_path.split("/").pop().replace(/\.[^.]+$/, "") : "my_asset");
  const outDir = `deliveries/${inferredId}_v${p.version}`;
  const args = [
    "simdeliver run",
    `--input ${p.input_path || "<path>"}`,
    `--output-dir ${outDir}`,
    `--asset-id ${inferredId}`,
    `--version ${p.version}`,
    `--category ${p.category}`,
    `--material ${p.material}`,
    `--target-faces ${p.target_faces}`,
  ];
  if (p.crop_ground) args.push("--crop-ground");
  if (p.skip_render) args.push("--skip-render");
  if (p.ingest) args.push("--ingest");
  if (p.ingest && p.auto_publish) args.push("--auto-publish");
  document.getElementById("run-cli-preview").textContent = args.join(" ");
}

async function submitPipelineRun() {
  const payload = collectRunFormPayload();
  if (!payload.input_path) {
    showToast("请先上传模型或输入模型路径");
    return;
  }
  const btn = document.getElementById("btn-launch-run");
  btn.disabled = true;
  document.getElementById("active-job-result-box").innerHTML = "";
  try {
    const res = await fetch("/api/ops/run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const job = await res.json();
    if (!res.ok) {
      showToast(`提交失败: ${job.detail || "参数错误"}`);
      return;
    }
    state.activeJobId = job.job_id;
    renderActiveJobConsole(job);
    ensureJobPolling();
    showToast(`任务已启动: ${job.title}`);
  } finally {
    btn.disabled = false;
  }
}

async function quickSniffFromRunForm() {
  const path = document.getElementById("run-input-path").value.trim();
  if (!path) {
    showToast("请先选择输入模型路径");
    return;
  }
  document.getElementById("tool-sniff-path").value = path;
  document.getElementById("tool-sniff-cat").value = document.getElementById("run-category").value;
  const tabs = document.querySelectorAll("#view-studio .sub-tab");
  switchStudioTab("tools", tabs[1]);
  await runToolSniff();
}

async function runToolSniff() {
  const path = document.getElementById("tool-sniff-path").value.trim();
  const category = document.getElementById("tool-sniff-cat").value;
  const out = document.getElementById("tool-sniff-out");
  out.textContent = "正在嗅探网格尺度与拓扑基线...";
  const res = await fetch("/api/ops/ingest-sniff", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ input_path: path, category }),
  });
  const data = await res.json();
  out.textContent = JSON.stringify(data, null, 2);
}

async function runToolDoctor() {
  const dir = document.getElementById("tool-pkg-dir").value.trim();
  const fix = document.getElementById("tool-doc-fix").checked;
  const out = document.getElementById("tool-doc-out");
  out.textContent = "正在运行 Compatibility Doctor...";
  const res = await fetch("/api/ops/doctor", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ package_dir: dir, auto_fix: fix }),
  });
  out.textContent = JSON.stringify(await res.json(), null, 2);
}

async function runToolValidate() {
  const dir = document.getElementById("tool-pkg-dir").value.trim();
  const out = document.getElementById("tool-doc-out");
  out.textContent = "正在校验 JSON Schema 与 Gate C SHA-256 文档一致性...";
  const res = await fetch("/api/ops/validate", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ package_dir: dir }),
  });
  out.textContent = JSON.stringify(await res.json(), null, 2);
}

async function runToolWarehouseIngest() {
  const dir = document.getElementById("tool-wh-dir").value.trim();
  const semver = document.getElementById("tool-wh-ver").value.trim() || null;
  const bump = document.getElementById("tool-wh-bump").value;
  const autoPub = document.getElementById("tool-wh-pub").checked;
  const box = document.getElementById("tool-wh-out");
  box.textContent = "正在写入版本仓与 CAS...";
  const res = await fetch("/api/ops/warehouse-ingest", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ package_dir: dir, semver, bump, auto_publish: autoPub }),
  });
  const data = await res.json();
  if (!res.ok) {
    box.innerHTML = `<span style="color:var(--red);">入库失败: ${esc(data.detail)}</span>`;
    return;
  }
  box.innerHTML = `<span style="color:var(--green);">✅ 入库成功: <strong>${esc(data.asset_id)} v${esc(data.semver)}</strong> (${esc(data.lifecycle_status)})</span> · <button class="btn btn-secondary btn-sm" onclick="inspectAsset('${esc(data.asset_id)}', '${esc(data.semver)}')">打开三维检视</button>`;
  await refreshAllData();
}

/* ==================== 异步任务轮询与实时控制台 ==================== */
function updateRunningBadge(cnt) {
  const el = document.getElementById("running-jobs-count");
  const pill = document.getElementById("jobs-pill-btn");
  el.textContent = cnt;
  pill.classList.toggle("running", cnt > 0);
}

function renderActiveJobConsole(job) {
  const badge = document.getElementById("active-job-badge");
  badge.className = `badge status-${job.status}`;
  badge.textContent = job.status;
  document.getElementById("active-job-stage").textContent = job.current_stage;
  document.getElementById("active-job-pct").textContent = `${job.progress_pct}%`;
  document.getElementById("active-job-bar").style.width = `${job.progress_pct}%`;

  const consoleEl = document.getElementById("active-job-console");
  consoleEl.textContent = (job.logs || []).join("\n");
  consoleEl.scrollTop = consoleEl.scrollHeight;

  const resBox = document.getElementById("active-job-result-box");
  if (job.status === "SUCCEEDED" && job.result) {
    const r = job.result;
    if (job.job_type === "pipeline_run") {
      const ver = r.ingested_version ? r.ingested_version.semver : r.version;
      resBox.innerHTML = `
        <div style="background:var(--green-bg); border:1px solid rgba(34,197,94,0.4); border-radius:8px; padding:12px; display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:10px;">
          <div>
            <strong>🎉 生产完成: ${esc(r.asset_id)} v${esc(ver)}</strong> · 门禁 <strong>${esc(r.overall_status)}</strong> · 评级 <span class="badge grade-${esc(r.quality_grade)}">${esc(r.quality_grade)} (${r.quality_score})</span>
          </div>
          ${r.ingested_version ? `<button class="btn btn-primary btn-sm" onclick="inspectAsset('${esc(r.asset_id)}', '${esc(ver)}')">🔬 查看 3D 资产与五维报告</button>` : ""}
        </div>`;
    }
  } else if (job.status === "FAILED") {
    resBox.innerHTML = `<div style="background:var(--red-bg); border:1px solid rgba(239,68,68,0.4); border-radius:8px; padding:10px; color:#fca5a5;">执行失败: ${esc(job.error || "查看上方日志")}</div>`;
  }
}

function ensureJobPolling() {
  if (state.pollTimer) return;
  state.pollTimer = setInterval(pollJobsTick, 1200);
}

async function pollJobsTick() {
  const res = await fetch("/api/jobs?limit=20");
  if (!res.ok) return;
  const jobs = await res.json();
  const runningCnt = jobs.filter((j) => j.status === "RUNNING" || j.status === "QUEUED").length;
  updateRunningBadge(runningCnt);

  if (state.activeJobId) {
    const match = jobs.find((j) => j.job_id === state.activeJobId);
    if (match) {
      renderActiveJobConsole(match);
      if (match.job_type === "batch_run" && match.status === "SUCCEEDED" && match.result) {
        renderBatchResult(match.result);
      }
      if (match.status === "SUCCEEDED" || match.status === "FAILED") {
        state.activeJobId = null;
        await refreshAllData();
      }
    }
  }
  if (document.getElementById("job-drawer").classList.contains("open")) {
    renderDrawerJobs(jobs);
  }
  if (runningCnt === 0 && !state.activeJobId) {
    clearInterval(state.pollTimer);
    state.pollTimer = null;
  }
}

async function loadJobsList() {
  const res = await fetch("/api/jobs?limit=30");
  if (!res.ok) return;
  renderDrawerJobs(await res.json());
}

function renderDrawerJobs(jobs) {
  const box = document.getElementById("drawer-jobs-list");
  box.innerHTML =
    jobs
      .map(
        (j) => `
      <div style="background:var(--bg-card); border:1px solid var(--border); border-radius:8px; padding:12px;">
        <div style="display:flex; justify-content:space-between; align-items:center; gap:8px;">
          <strong>[${esc(j.source.toUpperCase())}] ${esc(j.title)}</strong>
          <span class="badge status-${esc(j.status)}">${esc(j.status)}</span>
        </div>
        <div style="font-size:12px; color:var(--text-muted); margin:4px 0;">${esc(j.current_stage)} (${j.progress_pct}% · ${j.elapsed_s}s)</div>
        ${j.cli_equiv ? `<div class="mono" style="background:#050811; padding:6px 8px; border-radius:4px; color:#7dd3fc; overflow-x:auto; white-space:nowrap; margin-top:6px;">${esc(j.cli_equiv)}</div>` : ""}
      </div>`
      )
      .join("") || `<div style="color:var(--text-muted);">暂无任务记录</div>`;
}

/* ==================== 批量产线与多物体语义场景 ==================== */
async function submitBatchRun() {
  const payload = {
    input_dir: document.getElementById("batch-in-dir").value.trim(),
    workers: parseInt(document.getElementById("batch-workers").value || "2", 10),
    target_faces: parseInt(document.getElementById("batch-faces").value || "5000", 10),
    resume: document.getElementById("batch-resume").checked,
    skip_render: document.getElementById("batch-skip-render").checked,
    auto_ingest_passed: document.getElementById("batch-auto-ingest").checked,
  };
  document.getElementById("batch-result-panel").innerHTML = `<div style="color:var(--accent);">⏳ 批量产线已在后台启动，正在并发处理...</div>`;
  const res = await fetch("/api/ops/batch-run", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const job = await res.json();
  if (!res.ok) {
    document.getElementById("batch-result-panel").innerHTML = `<span style="color:var(--red);">${esc(job.detail)}</span>`;
    return;
  }
  state.activeJobId = job.job_id;
  ensureJobPolling();
  showToast("批量任务已提交至后台队列");
}

function renderBatchResult(r) {
  document.getElementById("batch-result-panel").innerHTML = `
    <div style="background:var(--bg-card-alt); border:1px solid var(--border); border-radius:8px; padding:12px;">
      <div style="display:flex; justify-content:space-between; margin-bottom:8px;">
        <strong>批次 ${esc(r.batch_id)} 完成</strong>
        <span class="badge grade-A">FPY 一次良率: ${r.first_pass_yield_pct}%</span>
      </div>
      <div style="font-size:12px; color:var(--text-muted); margin-bottom:8px;">
        总计 ${r.total_assets} · 通过 ${r.passed_count} · 拦截 ${r.failed_count} · 异常 ${r.error_count} · 续跑跳过 ${r.skipped_count}
      </div>
      <table>
        <thead><tr><th>Asset</th><th>状态</th><th>评级</th><th>得分</th><th>耗时</th></tr></thead>
        <tbody>
          ${(r.results || [])
            .map(
              (item) => `<tr>
                <td class="mono">${esc(item.asset_id)}</td>
                <td>${esc(item.status)}</td>
                <td><span class="badge grade-${esc(item.quality_grade)}">${esc(item.quality_grade)}</span></td>
                <td>${item.quality_score}</td>
                <td class="mono">${item.elapsed_s}s</td>
              </tr>`
            )
            .join("")}
        </tbody>
      </table>
    </div>`;
}

function populateSceneAssetDropdown() {
  const sel = document.getElementById("scene-asset-select");
  sel.innerHTML =
    state.assets
      .map((r) => {
        const ref = `${r.asset.asset_id}@${r.latest_version.semver}`;
        return `<option value="${esc(ref)}">${esc(ref)} (${esc(r.latest_version.qa_grade)})</option>`;
      })
      .join("") || `<option value="">暂无已入库资产</option>`;
  if (state.sceneObjects.length === 0 && state.assets.length > 0) {
    const firstRef = `${state.assets[0].asset.asset_id}@${state.assets[0].latest_version.semver}`;
    state.sceneObjects = [
      {
        instance_id: "obj_01",
        asset_ref: firstRef,
        pose_xyz_m: [0.0, 0.0, 0.02],
        rpy_rad: [0.0, 0.0, 0.0],
        semantic_class: "tabletop_object",
        affordance: ["graspable"],
      },
    ];
  }
  renderSceneObjectsTable();
}

function addSceneObjectRow() {
  const ref = document.getElementById("scene-asset-select").value;
  if (!ref) {
    showToast("仓库暂无可用资产");
    return;
  }
  const inst = document.getElementById("scene-inst-id").value.trim() || `obj_${state.sceneObjects.length + 1}`;
  const sem = document.getElementById("scene-sem-class").value.trim() || "object";
  const xyz = document
    .getElementById("scene-xyz")
    .value.split(",")
    .map((x) => parseFloat(x.trim()) || 0.0)
    .slice(0, 3);
  while (xyz.length < 3) xyz.push(0.0);
  const aff = document
    .getElementById("scene-affordance")
    .value.split(",")
    .map((s) => s.trim())
    .filter(Boolean);

  state.sceneObjects.push({
    instance_id: inst,
    asset_ref: ref,
    pose_xyz_m: xyz,
    rpy_rad: [0.0, 0.0, 0.0],
    semantic_class: sem,
    affordance: aff,
  });
  document.getElementById("scene-inst-id").value = `obj_0${state.sceneObjects.length + 1}`;
  renderSceneObjectsTable();
}

function removeSceneObject(idx) {
  state.sceneObjects.splice(idx, 1);
  renderSceneObjectsTable();
}

function renderSceneObjectsTable() {
  const box = document.getElementById("scene-objects-list");
  if (state.sceneObjects.length === 0) {
    box.innerHTML = `<div style="color:var(--text-muted); font-size:12px;">请至少向场景中添加 1 个资产实例</div>`;
    return;
  }
  box.innerHTML = `
    <table>
      <thead><tr><th>Instance</th><th>引用资产</th><th>XYZ (m)</th><th>语义 / Affordance</th><th></th></tr></thead>
      <tbody>
        ${state.sceneObjects
          .map(
            (o, idx) => `<tr>
              <td class="mono">${esc(o.instance_id)}</td>
              <td class="mono">${esc(o.asset_ref)}</td>
              <td class="mono">[${o.pose_xyz_m.join(", ")}]</td>
              <td>${esc(o.semantic_class)} (${esc(o.affordance.join("/"))})</td>
              <td><button class="btn btn-danger btn-sm" onclick="removeSceneObject(${idx})">移除</button></td>
            </tr>`
          )
          .join("")}
      </tbody>
    </table>`;
}

async function submitAssembleScene() {
  if (state.sceneObjects.length === 0) {
    showToast("请先添加至少一个场景物体实例");
    return;
  }
  const payload = {
    scene_id: document.getElementById("scene-id").value.trim() || "demo_scene",
    description: document.getElementById("scene-desc").value.trim(),
    objects: state.sceneObjects,
  };
  const out = document.getElementById("scene-assemble-out");
  out.textContent = "正在物化快照并组装 OpenUSD + MuJoCo 场景...";
  const res = await fetch("/api/ops/assemble-scene", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await res.json();
  if (!res.ok) {
    out.innerHTML = `<span style="color:var(--red);">组装失败: ${esc(data.detail)}</span>`;
    return;
  }
  const sid = data.scene_manifest.scene_id;
  out.innerHTML = `
    <div style="background:var(--green-bg); border:1px solid rgba(34,197,94,0.4); border-radius:8px; padding:10px;">
      <strong>✅ 场景组装成功: ${esc(sid)}</strong> (${data.scene_manifest.objects.length} 个实例)
      <div style="margin-top:6px; display:flex; gap:8px; flex-wrap:wrap;">
        <a class="btn btn-secondary btn-sm" href="/api/scenes/${encodeURIComponent(sid)}/file/scene.usda" download>下载 OpenUSD (scene.usda)</a>
        <a class="btn btn-secondary btn-sm" href="/api/scenes/${encodeURIComponent(sid)}/file/scene.xml" download>下载 MuJoCo (scene.xml)</a>
        <a class="btn btn-secondary btn-sm" href="/api/scenes/${encodeURIComponent(sid)}/file/scene_manifest.json" target="_blank">查看 scene_manifest.json</a>
      </div>
    </div>`;
  loadAssembledScenes();
}

async function loadAssembledScenes() {
  const res = await fetch("/api/scenes");
  if (!res.ok) return;
  const scenes = await res.json();
  document.getElementById("scenes-history-list").innerHTML =
    scenes
      .map(
        (s) => `
      <div style="display:flex; justify-content:space-between; align-items:center; padding:6px 0; border-bottom:1px solid var(--border); font-size:12.5px;">
        <span><strong class="mono">${esc(s.scene_id)}</strong> (${(s.objects || []).length} 物体)</span>
        <span style="display:flex; gap:6px;">
          <a class="btn btn-secondary btn-sm" href="/api/scenes/${encodeURIComponent(s.scene_id)}/file/scene.usda" download>USD</a>
          <a class="btn btn-secondary btn-sm" href="/api/scenes/${encodeURIComponent(s.scene_id)}/file/scene.xml" download>MJCF</a>
        </span>
      </div>`
      )
      .join("") || `<div style="color:var(--text-dim); font-size:12px;">尚无历史组装场景</div>`;
}

/* ==================== 资产总仓 (Warehouse Cards & Table) ==================== */
function setWarehouseLayout(mode) {
  state.warehouseLayout = mode;
  document.getElementById("wh-mode-cards").classList.toggle("active", mode === "cards");
  document.getElementById("wh-mode-table").classList.toggle("active", mode === "table");
  document.getElementById("wh-cards-container").style.display = mode === "cards" ? "grid" : "none";
  document.getElementById("wh-table-container").style.display = mode === "table" ? "block" : "none";
}

function resetAssetFilters() {
  ["f-search", "f-category", "f-grade", "f-articulated", "f-hulls", "f-faces", "f-min-score"].forEach((id) => {
    const el = document.getElementById(id);
    if (el) el.value = "";
  });
  loadAssets();
}

function renderAssetCardHtml(r) {
  const aid = r.asset.asset_id;
  const ver = r.latest_version.semver;
  const thumbUrl = `/api/assets/${encodeURIComponent(aid)}/versions/${encodeURIComponent(ver)}/previews/iso.png`;
  const fallbackUrl = `/api/assets/${encodeURIComponent(aid)}/versions/${encodeURIComponent(ver)}/previews/front.png`;
  return `
    <div class="asset-card">
      <div class="asset-thumb" onclick="inspectAsset('${esc(aid)}', '${esc(ver)}')" style="cursor:pointer;">
        <img src="${thumbUrl}" onerror="this.onerror=null;this.src='${fallbackUrl}';" alt="${esc(aid)}" />
        <div class="asset-thumb-badges">
          <span class="badge status-${esc(r.latest_version.lifecycle_status)}">${esc(r.latest_version.lifecycle_status)}</span>
          <span class="badge grade-${esc(r.latest_version.qa_grade)}">${esc(r.latest_version.qa_grade)} · ${r.latest_version.qa_score.toFixed(1)}</span>
        </div>
      </div>
      <div class="asset-body">
        <div style="display:flex; justify-content:space-between; align-items:baseline;">
          <strong class="mono" style="font-size:14px;">${esc(aid)}</strong>
          <span class="mono" style="color:var(--accent);">v${esc(ver)} (${r.version_count}版)</span>
        </div>
        <div class="asset-meta-row">
          <span>${esc(r.asset.category)} · ${r.asset.is_articulated ? "可动关节" : "刚体"}</span>
          <span class="mono">${r.latest_version.visual_faces} faces / ${r.latest_version.collision_hulls} hulls</span>
        </div>
        <div class="asset-actions">
          <button class="btn btn-primary btn-sm" style="flex:1;" onclick="inspectAsset('${esc(aid)}', '${esc(ver)}')">🔬 3D 检视</button>
          <button class="btn btn-secondary btn-sm" onclick="openDiff('${esc(aid)}')">版本树</button>
          <button class="btn btn-secondary btn-sm" onclick="prefillSample('${esc(aid)}', '${esc(ver)}')">切片</button>
        </div>
      </div>
    </div>`;
}

async function loadAssets() {
  const p = new URLSearchParams();
  const map = {
    search: "f-search",
    category: "f-category",
    qa_grade: "f-grade",
    is_articulated: "f-articulated",
    max_convex_hulls: "f-hulls",
    max_faces: "f-faces",
    min_score: "f-min-score",
  };
  Object.entries(map).forEach(([param, id]) => {
    const val = document.getElementById(id)?.value?.trim();
    if (val) p.set(param, val);
  });

  const res = await fetch("/api/assets?" + p.toString());
  if (!res.ok) return;
  const rows = await res.json();
  if (p.toString() === "") {
    state.assets = rows;
    document.getElementById("nav-asset-count").textContent = rows.length;
  }

  document.getElementById("wh-cards-container").innerHTML =
    rows.map(renderAssetCardHtml).join("") ||
    `<div class="card" style="grid-column:1/-1; color:var(--text-muted);">未匹配到符合筛选条件的资产。</div>`;

  document.getElementById("assets-tbody").innerHTML =
    rows
      .map(
        (r) => `
      <tr>
        <td class="mono"><strong>${esc(r.asset.asset_id)}</strong><br/><span style="color:var(--text-muted)">${esc(r.asset.name)}</span></td>
        <td>${esc(r.asset.category)} · ${r.asset.is_articulated ? "可动关节" : "刚体"}</td>
        <td class="mono">v${esc(r.latest_version.semver)} (${r.version_count}版)</td>
        <td><span class="badge status-${esc(r.latest_version.lifecycle_status)}">${esc(r.latest_version.lifecycle_status)}</span></td>
        <td><span class="badge grade-${esc(r.latest_version.qa_grade)}">${esc(r.latest_version.qa_grade)}</span> ${r.latest_version.qa_score.toFixed(1)}</td>
        <td class="mono">${r.latest_version.visual_faces} faces / ${r.latest_version.collision_hulls} hulls</td>
        <td style="display:flex; gap:6px;">
          <button class="btn btn-primary btn-sm" onclick="inspectAsset('${esc(r.asset.asset_id)}', '${esc(r.latest_version.semver)}')">3D 报告</button>
          <button class="btn btn-secondary btn-sm" onclick="openDiff('${esc(r.asset.asset_id)}')">版本</button>
          <button class="btn btn-secondary btn-sm" onclick="prefillSample('${esc(r.asset.asset_id)}', '${esc(r.latest_version.semver)}')">切片</button>
        </td>
      </tr>`
      )
      .join("") || `<tr><td colspan="7" style="color:var(--text-muted);">暂无入库资产</td></tr>`;
}

/* ==================== 三维检视与五维质量中心 (Inspector) ==================== */
async function inspectAsset(assetId, semver) {
  switchView("inspector");
  await populateAssetSelectors(false, assetId, semver);
  await loadQualityDetail();
}

async function populateAssetSelectors(autoLoadFirst = false, targetAsset = null, targetVer = null) {
  if (state.assets.length === 0) await loadAssets();
  const assetSel = document.getElementById("q-asset-select");
  assetSel.innerHTML =
    state.assets.map((r) => `<option value="${esc(r.asset.asset_id)}">${esc(r.asset.asset_id)} (${esc(r.asset.category)})</option>`).join("") ||
    `<option value="">暂无资产</option>`;
  if (targetAsset) assetSel.value = targetAsset;
  await onInspectorAssetChanged(targetVer, autoLoadFirst);
}

async function onInspectorAssetChanged(preferredVer = null, autoLoad = true) {
  const assetId = document.getElementById("q-asset-select").value;
  const verSel = document.getElementById("q-semver-select");
  if (!assetId) {
    verSel.innerHTML = "";
    return;
  }
  const res = await fetch(`/api/assets/${encodeURIComponent(assetId)}/versions`);
  if (!res.ok) return;
  const versions = await res.json();
  verSel.innerHTML = versions
    .map((v) => `<option value="${esc(v.semver)}">v${esc(v.semver)} (${esc(v.lifecycle_status)} · ${esc(v.qa_grade)})</option>`)
    .join("");
  if (preferredVer) verSel.value = preferredVer;
  if (autoLoad) await loadQualityDetail();
}

async function loadQualityDetail() {
  const assetId = document.getElementById("q-asset-select").value;
  const semver = document.getElementById("q-semver-select").value;
  if (!assetId || !semver) return;

  const res = await fetch(`/api/assets/${encodeURIComponent(assetId)}/versions/${encodeURIComponent(semver)}`);
  if (!res.ok) return;
  const data = await res.json();
  state.currentDetail = { assetId, semver, data };

  const m = data.manifest;
  const qr = data.quality_report;

  // 1. 3D Model Viewer + 物理指标角标
  const glbPath = m.exports?.visual_glb;
  const rrdEntry = (m.files || []).find((f) => f.path.endsWith(".rrd"));
  document.getElementById("inspector-3d-links").innerHTML = `
    ${m.exports?.usd ? `<a class="btn btn-secondary btn-sm" href="/api/assets/${encodeURIComponent(assetId)}/versions/${encodeURIComponent(semver)}/file/${m.exports.usd}" download>下载 USD</a>` : ""}
    ${m.exports?.urdf ? `<a class="btn btn-secondary btn-sm" href="/api/assets/${encodeURIComponent(assetId)}/versions/${encodeURIComponent(semver)}/file/${m.exports.urdf}" download>下载 URDF</a>` : ""}
    ${m.exports?.mjcf ? `<a class="btn btn-secondary btn-sm" href="/api/assets/${encodeURIComponent(assetId)}/versions/${encodeURIComponent(semver)}/file/${m.exports.mjcf}" download>下载 MJCF</a>` : ""}
    ${rrdEntry ? `<a class="btn btn-secondary btn-sm" style="color:var(--green);" href="/api/assets/${encodeURIComponent(assetId)}/versions/${encodeURIComponent(semver)}/file/${rrdEntry.path}" download>Rerun 物理回放 (.rrd)</a>` : ""}
  `;

  const bbox = (m.metadata?.bounding_box_m || [0, 0, 0]).map((v) => Number(v).toFixed(3)).join(" × ");
  document.getElementById("inspector-viewer-stage").innerHTML = glbPath
    ? `<div style="position:relative; background:#050811; border:1px solid var(--border); border-radius:10px; overflow:hidden;">
        <model-viewer src="/api/assets/${encodeURIComponent(assetId)}/versions/${encodeURIComponent(semver)}/file/${glbPath}" camera-controls auto-rotate shadow-intensity="1" style="width:100%; height:340px; background:radial-gradient(circle,#172033 0%,#050811 100%);"></model-viewer>
        <div style="position:absolute; bottom:10px; left:12px; right:12px; display:flex; justify-content:space-between; pointer-events:none; font-size:11.5px; color:var(--text-muted);">
          <span style="background:rgba(7,11,20,0.82); padding:3px 8px; border-radius:6px;">包围盒: ${bbox} m (Z-up)</span>
          <span style="background:rgba(7,11,20,0.82); padding:3px 8px; border-radius:6px;">估算质量: ${Number(m.physics?.total_mass_kg || 0).toFixed(3)} kg (${esc(m.physics?.material_name)})</span>
        </div>
      </div>`
    : `<div style="color:var(--text-muted); padding:24px;">当前版本未包含 GLB 视觉网格</div>`;

  const views = Object.keys(m.exports?.previews || {});
  document.getElementById("preview-gallery").innerHTML =
    views
      .map(
        (v) => `
      <div class="preview-item">
        <a href="/api/assets/${encodeURIComponent(assetId)}/versions/${encodeURIComponent(semver)}/previews/${encodeURIComponent(v)}.png" target="_blank">
          <img src="/api/assets/${encodeURIComponent(assetId)}/versions/${encodeURIComponent(semver)}/previews/${encodeURIComponent(v)}.png" alt="${esc(v)}" />
        </a>
        <div class="mono" style="color:var(--text-muted); margin-top:4px;">${esc(v)}</div>
      </div>`
      )
      .join("") || `<div style="grid-column:1/-1; color:var(--text-muted); font-size:12px;">未生成渲染预览图 (--skip-render)</div>`;

  // 2. 五维评分仪表
  document.getElementById("inspector-grade-badge").innerHTML = `<span class="badge grade-${esc(qr.quality_grade)}" style="font-size:13px; padding:4px 12px;">${esc(qr.overall_status)} · ${esc(qr.quality_grade)} 级 (${qr.quality_score} / 100)</span>`;

  const ba = qr.before_after_comparison;
  document.getElementById("inspector-ba-cards").innerHTML = `
    <div class="grid-3" style="gap:10px;">
      <div style="background:var(--bg-sidebar); border:1px solid var(--border); border-radius:8px; padding:10px;">
        <div style="font-size:11px; color:var(--text-muted);">坐标系对齐</div>
        <div class="mono" style="font-weight:700; margin-top:3px;">${esc(ba.coordinate_system.before)} → <span style="color:var(--accent);">${esc(ba.coordinate_system.after)}</span></div>
      </div>
      <div style="background:var(--bg-sidebar); border:1px solid var(--border); border-radius:8px; padding:10px;">
        <div style="font-size:11px; color:var(--text-muted);">三角面精简 (${ba.visual_faces.reduction_pct}%)</div>
        <div class="mono" style="font-weight:700; margin-top:3px;">${ba.visual_faces.before} → <span style="color:var(--green);">${ba.visual_faces.after}</span></div>
      </div>
      <div style="background:var(--bg-sidebar); border:1px solid var(--border); border-radius:8px; padding:10px;">
        <div style="font-size:11px; color:var(--text-muted);">悬浮噪点剔除</div>
        <div class="mono" style="font-weight:700; margin-top:3px;">剔除 ${ba.floating_components.removed} 块 (${ba.floating_components.before}→${ba.floating_components.after})</div>
      </div>
    </div>`;

  const d = qr.dimensions;
  const dimSpecs = [
    ["1. 几何与拓扑 (Geometry · 25%)", d.geometry.score, d.geometry.status, `清洗后面数 ${d.geometry.cleaned_faces} · 退化面 ${d.geometry.degenerate_faces} · 底面 Z 偏移 ${d.geometry.z_min_offset_m}m`],
    ["2. 材质与跨平台兼容 (Compatibility · 20%)", d.compatibility.score, d.compatibility.status, `缺图 ${d.compatibility.missing_textures} · 绝对路径残留 ${d.compatibility.absolute_paths_found} · Linux 大小写失配 ${d.compatibility.linux_case_mismatches}`],
    ["3. 碰撞体保真度 (Collision · 20%)", d.collision.score, d.collision.status, `CoACD 凸包数 ${d.collision.convex_hulls} · 碰撞总顶点 ${d.collision.total_collision_vertices} · 体积偏差 ${d.collision.volume_diff_pct}%`],
    ["4. 物理仿真冒烟 (MuJoCo Smoke · 25%)", d.physics_smoke.score, d.physics_smoke.status, `${d.physics_smoke.sim_steps} 步测试 · 峰值速度 ${d.physics_smoke.max_vel_mps} m/s · 最低 Z=${d.physics_smoke.min_z_m} m`],
    ["5. 交付文档一致性 (Doc Parity · 10%)", d.doc_parity.score, d.doc_parity.status, `核验文件 ${d.doc_parity.verified_files_count} 个 · SHA-256 失配 ${d.doc_parity.hash_mismatches}`],
  ];
  document.getElementById("inspector-5d-bars").innerHTML = dimSpecs
    .map(
      ([label, score, st, detail]) => `
      <div class="dim-row">
        <div class="dim-head">
          <span>${esc(label)}</span>
          <span><span class="badge ${st === "PASS" ? "badge-pass" : "badge-fail"}">${esc(st)}</span> <strong class="mono">${score}</strong></span>
        </div>
        <div class="progress-track"><div class="progress-fill" style="width:${score}%;"></div></div>
        <div class="dim-metrics">${esc(detail)}</div>
      </div>`
    )
    .join("");

  const issues = [...(qr.blocking_issues || []), ...(qr.warnings || [])];
  document.getElementById("inspector-issues-box").innerHTML = issues.length
    ? issues
        .map(
          (i) => `<div style="font-size:12px; padding:6px 10px; border-radius:6px; margin-bottom:6px; background:${i.severity === "BLOCKING" ? "var(--red-bg)" : "var(--amber-bg)"};">[${esc(i.severity)}] <strong>${esc(i.code)}</strong>: ${esc(i.message)}</div>`
        )
        .join("")
    : `<div style="font-size:12px; color:var(--green);">✓ 零阻断缺陷，零异常告警，满足黄金交付准入标准。</div>`;

  // 3. 底部文件树与辅助文档
  document.getElementById("insp-tab-files").innerHTML = `
    <table>
      <thead><tr><th>包内相对路径</th><th>格式</th><th>大小 (KB)</th><th>SHA-256 内容寻址指纹</th><th>下载</th></tr></thead>
      <tbody>
        ${(m.files || [])
          .map(
            (f) => `<tr>
              <td class="mono">${esc(f.path)}</td>
              <td class="mono">${esc(f.format)}</td>
              <td class="mono">${(f.size_bytes / 1024).toFixed(1)} KB</td>
              <td class="mono" style="color:var(--text-muted);">${esc(f.sha256.slice(0, 20))}...</td>
              <td><a class="btn btn-secondary btn-sm" href="/api/assets/${encodeURIComponent(assetId)}/versions/${encodeURIComponent(semver)}/file/${f.path}" download>下载</a></td>
            </tr>`
          )
          .join("")}
      </tbody>
    </table>`;

  document.getElementById("qr-json-output").textContent = JSON.stringify({ manifest: m, quality_report: qr }, null, 2);
  document.getElementById("insp-html-iframe").src = `/api/assets/${encodeURIComponent(assetId)}/versions/${encodeURIComponent(semver)}/aux/QUALITY_REPORT.html`;

  const readmeRes = await fetch(`/api/assets/${encodeURIComponent(assetId)}/versions/${encodeURIComponent(semver)}/aux/DELIVERY_README.md`);
  if (readmeRes.ok) {
    document.getElementById("insp-readme-content").textContent = await readmeRes.text();
  }
}

function jumpToSliceFromInspector() {
  if (!state.currentDetail) return;
  prefillSample(state.currentDetail.assetId, state.currentDetail.semver);
}

/* ==================== 版本演进树与跨版本 Diff ==================== */
async function openDiff(assetId) {
  switchView("diff");
  await populateDiffSelectors(assetId);
}

async function populateDiffSelectors(preferredAsset = null) {
  if (state.assets.length === 0) await loadAssets();
  const sel = document.getElementById("d-asset-select");
  sel.innerHTML =
    state.assets.map((r) => `<option value="${esc(r.asset.asset_id)}">${esc(r.asset.asset_id)} (${r.version_count} 个版本)</option>`).join("") ||
    `<option value="">暂无资产</option>`;
  if (preferredAsset) sel.value = preferredAsset;
  await loadVersions();
}

async function loadVersions() {
  const assetId = document.getElementById("d-asset-select").value;
  if (!assetId) return;
  const res = await fetch(`/api/assets/${encodeURIComponent(assetId)}/versions`);
  if (!res.ok) return;
  const versions = await res.json();

  document.getElementById("versions-tbody").innerHTML = versions
    .map(
      (v) => `
      <tr>
        <td class="mono"><strong>v${esc(v.semver)}</strong></td>
        <td class="mono">${v.parent_semver ? "v" + esc(v.parent_semver) : "-"}</td>
        <td><span class="badge status-${esc(v.lifecycle_status)}">${esc(v.lifecycle_status)}</span></td>
        <td><span class="badge grade-${esc(v.qa_grade)}">${esc(v.qa_grade)}</span> ${v.qa_score.toFixed(1)}</td>
        <td style="display:flex; gap:6px; flex-wrap:wrap;">
          <button class="btn btn-secondary btn-sm" onclick="inspectAsset('${esc(assetId)}','${esc(v.semver)}')">检视</button>
          ${v.lifecycle_status === "VERIFIED" ? `<button class="btn btn-primary btn-sm" onclick="setStatus('${esc(assetId)}','${esc(v.semver)}','PUBLISHED')">晋升 PUBLISHED</button>` : ""}
          ${v.lifecycle_status !== "DEPRECATED" ? `<button class="btn btn-danger btn-sm" onclick="setStatus('${esc(assetId)}','${esc(v.semver)}','DEPRECATED')">废弃</button>` : ""}
        </td>
      </tr>`
    )
    .join("");

  const opts = versions.map((v) => `<option value="${esc(v.semver)}">v${esc(v.semver)} (${esc(v.lifecycle_status)})</option>`).join("");
  document.getElementById("d-from-ver").innerHTML = opts;
  document.getElementById("d-to-ver").innerHTML = opts;
  if (versions.length >= 2) {
    document.getElementById("d-from-ver").value = versions[1].semver;
    document.getElementById("d-to-ver").value = versions[0].semver;
    await runDiff();
  } else if (versions.length === 1) {
    document.getElementById("diff-delta-cards").innerHTML = "";
    document.getElementById("diff-output").textContent = versions[0].changelog_md || "当前资产仅有单个初始版本 v" + versions[0].semver;
  }
}

async function setStatus(assetId, semver, targetStatus) {
  const res = await fetch(`/api/assets/${encodeURIComponent(assetId)}/versions/${encodeURIComponent(semver)}/status`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ target_status: targetStatus }),
  });
  if (!res.ok) {
    showToast("状态流转失败: " + (await res.text()));
    return;
  }
  showToast(`${assetId} v${semver} 已流转为 ${targetStatus}`);
  await loadVersions();
  await loadAssets();
}

async function runDiff() {
  const assetId = document.getElementById("d-asset-select").value;
  const fromVer = document.getElementById("d-from-ver").value;
  const toVer = document.getElementById("d-to-ver").value;
  if (!assetId || !fromVer || !toVer) return;
  const res = await fetch(
    `/api/assets/${encodeURIComponent(assetId)}/diff?from_ver=${encodeURIComponent(fromVer)}&to_ver=${encodeURIComponent(toVer)}`
  );
  const data = await res.json();
  if (!res.ok) {
    document.getElementById("diff-output").textContent = data.detail || "Diff 失败";
    return;
  }
  const df = data.diff;
  const fmtDelta = (n, unit = "") => (n > 0 ? `+${n}${unit}` : `${n}${unit}`);
  document.getElementById("diff-delta-cards").innerHTML = `
    <div class="grid-3" style="gap:10px;">
      <div style="background:var(--bg-sidebar); border:1px solid var(--border); border-radius:8px; padding:10px;">
        <div style="font-size:11px; color:var(--text-muted);">三角面数变化</div>
        <div class="mono" style="font-size:15px; font-weight:700;">${fmtDelta(df.faces_delta)} faces</div>
      </div>
      <div style="background:var(--bg-sidebar); border:1px solid var(--border); border-radius:8px; padding:10px;">
        <div style="font-size:11px; color:var(--text-muted);">碰撞凸包变化</div>
        <div class="mono" style="font-size:15px; font-weight:700;">${fmtDelta(df.hulls_delta)} hulls</div>
      </div>
      <div style="background:var(--bg-sidebar); border:1px solid var(--border); border-radius:8px; padding:10px;">
        <div style="font-size:11px; color:var(--text-muted);">五维质量分变化</div>
        <div class="mono" style="font-size:15px; font-weight:700; color:var(--accent);">${fmtDelta(Number(df.qa_score_delta).toFixed(2))} 分</div>
      </div>
    </div>`;
  document.getElementById("diff-output").textContent = data.changelog_md;
}

/* ==================== Sample 定制切片与客户交付台账 ==================== */
async function loadProfiles() {
  const res = await fetch("/api/profiles");
  if (!res.ok) return;
  state.profiles = await res.json();
  if (state.profiles.length > 0 && !state.profiles.some((p) => p.profile_id === state.selectedProfileId)) {
    state.selectedProfileId = state.profiles[0].profile_id;
  }
  renderProfileCards();
}

function renderProfileCards() {
  const box = document.getElementById("profile-cards-box");
  if (!box) return;
  box.innerHTML = state.profiles
    .map(
      (p) => `
      <div class="profile-card ${p.profile_id === state.selectedProfileId ? "selected" : ""}" onclick="selectProfileCard('${esc(p.profile_id)}')">
        <div style="display:flex; justify-content:space-between; align-items:center;">
          <strong>${esc(p.display_name)}</strong>
          <span class="badge status-PUBLISHED">${esc(p.coordinate_system)}</span>
        </div>
        <div class="mono" style="color:var(--accent); margin:4px 0;">ID: ${esc(p.profile_id)}</div>
        <div style="font-size:12px; color:var(--text-muted);">
          格式: ${esc((p.required_formats || []).join(", "))}<br/>
          预算: ≤${p.target_faces} faces / ≤${p.max_convex_hulls} hulls
        </div>
      </div>`
    )
    .join("");
  updateSampleCliPreview();
}

function selectProfileCard(profileId) {
  state.selectedProfileId = profileId;
  renderProfileCards();
}

async function prefillSample(assetId, semver) {
  switchView("samples");
  await populateSampleSelectors(assetId, semver);
}

async function populateSampleSelectors(preferredAsset = null, preferredVer = null) {
  if (state.assets.length === 0) await loadAssets();
  const sel = document.getElementById("s-asset-select");
  sel.innerHTML =
    state.assets.map((r) => `<option value="${esc(r.asset.asset_id)}">${esc(r.asset.asset_id)}</option>`).join("") ||
    `<option value="">暂无入库资产</option>`;
  if (preferredAsset) sel.value = preferredAsset;
  await onSampleAssetChanged(preferredVer);
}

async function onSampleAssetChanged(preferredVer = null) {
  const assetId = document.getElementById("s-asset-select").value;
  const verSel = document.getElementById("s-semver-select");
  if (!assetId) {
    verSel.innerHTML = "";
    return;
  }
  const res = await fetch(`/api/assets/${encodeURIComponent(assetId)}/versions`);
  if (!res.ok) return;
  const versions = (await res.json()).filter((v) => v.lifecycle_status !== "DEPRECATED");
  verSel.innerHTML = versions.map((v) => `<option value="${esc(v.semver)}">v${esc(v.semver)} (${esc(v.lifecycle_status)})</option>`).join("");
  if (preferredVer) verSel.value = preferredVer;
  updateSampleCliPreview();
}

function updateSampleCliPreview() {
  const aid = document.getElementById("s-asset-select")?.value || "<asset_id>";
  const ver = document.getElementById("s-semver-select")?.value || "1.0.0";
  const client = document.getElementById("s-client")?.value?.trim();
  const purpose = document.getElementById("s-purpose")?.value?.trim() || "POC售前测试";
  let cmd = `simdeliver export-sample --asset-id ${aid} --semver ${ver} --profile ${state.selectedProfileId}`;
  if (client) cmd += ` --client-name "${client}"`;
  if (purpose) cmd += ` --purpose "${purpose}"`;
  const el = document.getElementById("sample-cli-preview");
  if (el) el.textContent = cmd;
}

async function exportSample() {
  const payload = {
    asset_id: document.getElementById("s-asset-select").value,
    semver: document.getElementById("s-semver-select").value,
    profile_id: state.selectedProfileId,
    sample_type: document.getElementById("s-sample-type").value,
    client_name: document.getElementById("s-client").value.trim() || null,
    purpose: document.getElementById("s-purpose").value.trim() || "POC售前测试",
  };
  const box = document.getElementById("sample-export-status");
  box.innerHTML = `<span style="color:var(--accent);">⏳ 正在物化快照、转换规格并执行 Gate C 文档反查...</span>`;
  const res = await fetch("/api/samples/export", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await res.json();
  if (!res.ok) {
    box.innerHTML = `<span style="color:var(--red);">❌ 切片失败: ${esc(data.detail)}</span>`;
    return;
  }
  const warnHtml = (data.warnings || []).length
    ? `<div style="color:var(--amber); font-size:12px; margin-top:4px;">提示: ${esc(data.warnings.join(" | "))}</div>`
    : "";
  box.innerHTML = `
    <div style="background:var(--green-bg); border:1px solid rgba(34,197,94,0.4); border-radius:8px; padding:10px 14px;">
      <strong>✅ Sample 切片打包完成: <code class="mono">${esc(data.sample.sample_id)}</code></strong>
      · <a class="btn btn-primary btn-sm" href="/api/samples/${encodeURIComponent(data.sample.sample_id)}/download" style="margin-left:8px;">⬇ 点击下载 .tar.gz</a>
      ${warnHtml}
    </div>`;
  await loadDeliveries();
  await loadOverview();
}

async function loadDeliveries() {
  const client = document.getElementById("dlv-filter-client")?.value?.trim() || "";
  const q = client ? `?client_name=${encodeURIComponent(client)}` : "";
  const res = await fetch("/api/deliveries" + q);
  if (!res.ok) return;
  const rows = await res.json();
  document.getElementById("deliveries-tbody").innerHTML =
    rows
      .map(
        (r) => `
      <tr>
        <td class="mono">${esc(r.delivery_id)}</td>
        <td><strong>${esc(r.client_name)}</strong></td>
        <td class="mono">${esc(r.asset_id)} v${esc(r.semver)}</td>
        <td class="mono">${esc(r.client_profile)}</td>
        <td>${esc(r.purpose)}</td>
        <td>${r.doc_gate_verified ? '<span class="badge badge-pass">PASS</span>' : '<span class="badge badge-fail">FAIL</span>'}</td>
        <td class="mono" title="${esc(r.archive_sha256)}">${esc(r.archive_sha256.slice(0, 14))}...</td>
        <td><a class="btn btn-secondary btn-sm" href="/api/samples/${encodeURIComponent(r.sample_id)}/download">下载 .tar.gz</a></td>
      </tr>`
      )
      .join("") || `<tr><td colspan="8" style="color:var(--text-muted);">暂无客户交付记录（在上方填写「客户名称」并切片即可自动生成台账）</td></tr>`;
}

/* ==================== 统一刷新与后台常驻同步 ==================== */
async function refreshAllData() {
  await Promise.all([loadAssets(), loadProfiles(), loadWorkspaceInputs(), loadOverview(), loadDeliveries()]);
}

window.addEventListener("DOMContentLoaded", async () => {
  setupDropzone();
  await refreshAllData();
  ensureJobPolling();
  // 每 12 秒静默同步一次仓库指标，终端执行 CLI 入库后无需手动刷新也能在页面看到新资产
  setInterval(() => {
    if (document.visibilityState === "visible") {
      if (state.currentView === "overview") loadOverview();
      else if (state.currentView === "warehouse") loadAssets();
    }
  }, 12000);
});
