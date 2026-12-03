/* SimDeliver Studio — Sequential Workflow & Native Web Platform Controller */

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
  deferredToasts: [],
};

const WORKFLOW_ORDER = [
  "studio",
  "batch",
  "warehouse",
  "inspector",
  "diff",
  "scene",
  "samples",
];

const VIEW_META = {
  overview: {
    stepTag: "全局视图",
    title: "总览看板",
    subtitle: "查看仓库良率指标、工具链就绪状态与近期生产记录，或从左侧步骤 1 开始标准作业。",
    nextView: "studio",
    nextLabel: "进入步骤 1：接入生产",
  },
  studio: {
    stepTag: "步骤 1 / 7",
    title: "单品接入与生产",
    subtitle: "上传或选用上游粗模，执行五步标准化清洗、物理仿真门禁校验与自动入库。",
    nextView: "batch",
    nextLabel: "下一步：批量产线入库",
  },
  batch: {
    stepTag: "步骤 2 / 7",
    title: "批量产线入库",
    subtitle: "对上游模型目录执行多进程并发标准化、断点续跑与一次良率 (FPY) 统计。",
    nextView: "warehouse",
    nextLabel: "下一步：资产入库总仓",
  },
  warehouse: {
    stepTag: "步骤 3 / 7",
    title: "资产入库总仓",
    subtitle: "按分类、质量评级、关节属性、面数与凸包上限检索不可变资产快照。",
    nextView: "inspector",
    nextLabel: "下一步：三维检视与质检",
  },
  inspector: {
    stepTag: "步骤 4 / 7",
    title: "三维检视与质检",
    subtitle: "在线交互检视三维网格、核查四视角标准渲染图与五维质量报告，并下载随包单文件。",
    nextView: "diff",
    nextLabel: "下一步：版本评审与发布",
  },
  diff: {
    stepTag: "步骤 5 / 7",
    title: "版本评审与发布",
    subtitle: "对比跨版本面数、凸包与质量分变化，管理版本状态机流转（晋升发布或废弃）。",
    nextView: "scene",
    nextLabel: "下一步：语义场景组装",
  },
  scene: {
    stepTag: "步骤 6 / 7",
    title: "语义场景组装",
    subtitle: "选用仓内达标资产配置空间位姿与语义标签，一键导出 OpenUSD 与 MuJoCo 组合场景。",
    nextView: "samples",
    nextLabel: "下一步：定制切片与交付",
  },
  samples: {
    stepTag: "步骤 7 / 7",
    title: "定制切片与交付",
    subtitle: "按客户目标仿真器规格切出确定性 .tar.gz 样包，自动完成 Gate C 核验并记入交付台账。",
    nextView: "overview",
    nextLabel: "返回全局总览看板",
  },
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

function announceStatus(message) {
  if (typeof document.ariaNotify === "function") {
    document.ariaNotify(message);
    return;
  }
  const region = document.getElementById("sr-announcer");
  if (region) {
    region.textContent = "";
    requestAnimationFrame(() => {
      region.textContent = message;
    });
  }
}

function showToast(msg) {
  const drawer = document.getElementById("job-drawer");
  if (drawer && drawer.open) {
    state.deferredToasts.push(msg);
    return;
  }

  const stack = document.getElementById("toast-stack");
  if (!stack) return;

  const priorFocus = document.activeElement;
  const el = document.createElement("div");
  el.className = "toast";

  const textSpan = document.createElement("span");
  textSpan.textContent = msg;

  const closeBtn = document.createElement("button");
  closeBtn.type = "button";
  closeBtn.className = "btn btn-secondary btn-sm";
  closeBtn.textContent = "关闭";

  const dismiss = (manual = false) => {
    const hadFocus = el.contains(document.activeElement);
    el.remove();
    if (manual && hadFocus) {
      const nextToastBtn = stack.querySelector(".toast button");
      if (nextToastBtn) nextToastBtn.focus();
      else if (priorFocus && typeof priorFocus.focus === "function") priorFocus.focus();
    }
  };

  closeBtn.addEventListener("click", () => dismiss(true));
  el.append(textSpan, closeBtn);
  stack.appendChild(el);
  announceStatus(msg);

  const scheduleAutoDismiss = () => {
    setTimeout(() => {
      if (!el.isConnected) return;
      if (el.matches(":focus-within")) {
        el.addEventListener("focusout", scheduleAutoDismiss, { once: true });
        return;
      }
      dismiss(false);
    }, 3600);
  };
  scheduleAutoDismiss();
}

function copyText(text) {
  if (!navigator.clipboard) return;
  navigator.clipboard.writeText(text).then(() => showToast("命令已复制到剪贴板"));
}

function copyTextById(id) {
  const el = document.getElementById(id);
  if (el) copyText(el.textContent.trim());
}

/* ==================== 顺序业务流视图切换 ==================== */
function switchView(rawName, options = {}) {
  const name = rawName === "batch-scene" ? "batch" : rawName;
  if (!VIEW_META[name]) return;
  state.currentView = name;

  document.querySelectorAll("[data-view]").forEach((btn) => {
    if (btn.dataset.view === name) {
      btn.setAttribute("aria-current", "page");
    } else {
      btn.removeAttribute("aria-current");
    }
  });

  document.querySelectorAll(".view-pane").forEach((pane) => {
    const isActive = pane.id === "view-" + name;
    pane.classList.toggle("active", isActive);
    pane.hidden = !isActive;
  });

  const meta = VIEW_META[name];
  const stepTag = document.getElementById("topbar-step-tag");
  const heading = document.getElementById("topbar-heading");
  const subtitle = document.getElementById("topbar-subtitle");
  const nextBtn = document.getElementById("btn-start-workflow");

  if (stepTag) stepTag.textContent = meta.stepTag;
  if (heading) heading.textContent = meta.title;
  if (subtitle) subtitle.textContent = meta.subtitle;
  document.title = `${meta.title} | SimDeliver 3D 资产工程台`;

  if (nextBtn) {
    nextBtn.dataset.gotoView = meta.nextView;
    nextBtn.textContent = meta.nextLabel;
    nextBtn.className = name === "samples" ? "btn btn-secondary btn-sm" : "btn btn-primary btn-sm";
  }

  if (options.moveFocus && heading) {
    heading.focus();
  }

  if (name === "overview") loadOverview();
  if (name === "warehouse") loadAssets();
  if (name === "inspector" && !state.currentDetail) populateAssetSelectors(true);
  if (name === "diff") populateDiffSelectors();
  if (name === "scene") {
    populateSceneAssetDropdown();
    loadAssembledScenes();
  }
  if (name === "samples") {
    populateSampleSelectors();
    loadHarborTasks();
    loadDeliveries();
  }
}

/* ==================== 无障碍标签页 (Tabs) 控制器 ==================== */
function activateTab(tablist, selectedTab, focusSelected = false) {
  const tabs = Array.from(tablist.querySelectorAll('[role="tab"]'));
  for (const tab of tabs) {
    const isSelected = tab === selectedTab;
    tab.setAttribute("aria-selected", isSelected ? "true" : "false");
    tab.toggleAttribute("focusgroupstart", isSelected);
    if (!Object.hasOwn(HTMLElement.prototype, "focusGroup")) {
      tab.tabIndex = isSelected ? 0 : -1;
    }

    const panel = document.querySelector(`[role="tabpanel"][aria-labelledby="${tab.id}"]`);
    if (panel) {
      if (isSelected) {
        panel.removeAttribute("hidden");
      } else {
        panel.setAttribute("hidden", "until-found");
      }
    }
  }

  if (focusSelected) selectedTab.focus();
  try {
    selectedTab.scrollIntoView({ block: "nearest", inline: "nearest", container: "nearest" });
  } catch {
    selectedTab.scrollIntoView({ block: "nearest", inline: "nearest" });
  }
}

function setupTablists() {
  const hasNativeFocusGroup = Object.hasOwn(HTMLElement.prototype, "focusGroup");

  document.querySelectorAll('[role="tablist"]').forEach((tablist) => {
    const tabs = Array.from(tablist.querySelectorAll('[role="tab"]'));
    if (!hasNativeFocusGroup) {
      tabs.forEach((tab) => {
        tab.tabIndex = tab.getAttribute("aria-selected") === "true" ? 0 : -1;
      });
    }

    tablist.addEventListener("click", (e) => {
      const tab = e.target.closest('[role="tab"]');
      if (tab && tablist.contains(tab)) {
        activateTab(tablist, tab, false);
      }
    });

    if (!hasNativeFocusGroup) {
      tablist.addEventListener("keydown", (e) => {
        const current = e.target.closest('[role="tab"]');
        if (!current) return;
        const idx = tabs.indexOf(current);
        let nextIdx = -1;
        if (e.key === "ArrowRight") nextIdx = (idx + 1) % tabs.length;
        else if (e.key === "ArrowLeft") nextIdx = (idx - 1 + tabs.length) % tabs.length;
        else if (e.key === "Home") nextIdx = 0;
        else if (e.key === "End") nextIdx = tabs.length - 1;

        if (nextIdx >= 0) {
          e.preventDefault();
          activateTab(tablist, tabs[nextIdx], true);
        }
      });
    }

    tabs.forEach((tab) => {
      const panel = document.querySelector(`[role="tabpanel"][aria-labelledby="${tab.id}"]`);
      if (panel) {
        panel.addEventListener("beforematch", () => activateTab(tablist, tab, false));
      }
    });
  });
}

/* ==================== 原生模态任务记录抽屉 (<dialog>) ==================== */
function setupJobDrawer() {
  const dialog = document.getElementById("job-drawer");
  if (!dialog) return;

  // 针对不支持 closedby="any" 的浏览器补充点击遮罩轻关闭回退
  if (!("closedBy" in HTMLDialogElement.prototype)) {
    dialog.addEventListener("click", (event) => {
      if (event.target !== dialog) return;
      const rect = dialog.getBoundingClientRect();
      const inside =
        rect.top <= event.clientY &&
        event.clientY <= rect.top + rect.height &&
        rect.left <= event.clientX &&
        event.clientX <= rect.left + rect.width;
      if (!inside) dialog.close();
    });
  }

  dialog.addEventListener("close", () => {
    dialog.returnValue = "";
    while (state.deferredToasts.length > 0) {
      showToast(state.deferredToasts.shift());
    }
  });
}

function toggleJobDrawer(open) {
  const dialog = document.getElementById("job-drawer");
  if (!dialog) return;
  if (open) {
    if (!dialog.open) dialog.showModal();
    loadJobsList();
  } else if (dialog.open) {
    dialog.close();
  }
}

/* ==================== 全局总览与资源初始化 ==================== */
async function loadOverview() {
  const res = await fetch("/api/overview");
  if (!res.ok) return;
  const data = await res.json();

  const dialectUpper = String(data.database_dialect || "").toUpperCase();
  document.getElementById("sb-dialect").textContent = dialectUpper;
  document.getElementById("sb-blobs").textContent = data.cas_blob_count;
  document.getElementById("health-chip").textContent = `服务在线 · ${dialectUpper}`;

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

  const matSel = document.getElementById("run-material");
  if (matSel && matSel.options.length === 0 && data.materials) {
    matSel.innerHTML = Object.entries(data.materials)
      .map(
        ([name, rho]) =>
          `<option value="${esc(name)}" ${name === "default" ? "selected" : ""}>${esc(name)} (${rho} kg/m³)</option>`
      )
      .join("");
    updateRunCliPreview();
  }

  const totalG = Math.max(1, k.total_assets);
  const gDist = data.grade_distribution || {};
  document.getElementById("ov-grade-bars").innerHTML = ["S", "A", "B", "REJECT"]
    .map((g) => {
      const cnt = gDist[g] || 0;
      const pct = Math.round((cnt / totalG) * 100);
      const labelId = `grade-bar-lbl-${g}`;
      return `
        <div class="mb-14">
          <div class="progress-meta">
            <span id="${labelId}"><span class="badge grade-${g}">${g}</span> 等级资产</span>
            <span class="mono">${cnt} (${pct}%)</span>
          </div>
          <progress max="100" value="${pct}" aria-labelledby="${labelId}"></progress>
        </div>`;
    })
    .join("");

  document.getElementById("ov-toolchain-grid").innerHTML = Object.entries(data.toolchain || {})
    .map(
      ([key, info]) => `
      <div class="toolchain-item">
        <div class="toolchain-item-head">
          <strong style="text-transform:uppercase;">${esc(key)}</strong>
          <span class="badge ${info.ready ? "badge-pass" : "status-RUNNING"}">${info.ready ? "就绪" : "待配置"}</span>
        </div>
        <div class="mono toolchain-item-detail">${esc(info.detail)}</div>
      </div>`
    )
    .join("");

  const recentBox = document.getElementById("ov-recent-assets");
  if ((data.recent_assets || []).length === 0) {
    recentBox.innerHTML = `<div class="empty-hint">仓库暂无资产，请从左侧「步骤 1：单品接入与生产」上传或选用示例模型开始标准化入库。</div>`;
  } else {
    recentBox.innerHTML = data.recent_assets.map(renderAssetCardHtml).join("");
  }

  const jobsBox = document.getElementById("ov-recent-jobs");
  const rJobs = data.recent_jobs || [];
  jobsBox.innerHTML =
    rJobs
      .slice(0, 5)
      .map(
        (j) => `
      <div style="padding-block:0.5rem; border-block-end:1px solid var(--border-subtle); display:flex; justify-content:space-between; align-items:center; gap:0.5rem;">
        <div style="min-inline-size:0;">
          <div style="font-size:0.8125rem; font-weight:600; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">
            <span class="mono" style="color:var(--brand);">[${esc(j.source.toUpperCase())}]</span> ${esc(j.title)}
          </div>
          <div style="font-size:0.6875rem; color:var(--text-subtle);">${esc(j.current_stage)} · ${j.elapsed_s}s</div>
        </div>
        <span class="badge status-${esc(j.status)}">${esc(j.status)}</span>
      </div>`
      )
      .join("") || `<div class="empty-hint">暂无任务执行记录</div>`;
}

async function loadWorkspaceInputs() {
  const res = await fetch("/api/workspace/inputs");
  if (!res.ok) return;
  const data = await res.json();
  state.workspaceInputs = data;

  const presetSel = document.getElementById("run-preset-select");
  const currentVal = presetSel.value;
  presetSel.innerHTML =
    `<option value="">-- 选择示例扫描粗模或已上传模型 (${data.upstream_inputs.length} 个可用) --</option>` +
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

/* ==================== 步骤 1: 单品接入与生产 ==================== */
function setupDropzone() {
  const dz = document.getElementById("upload-dropzone");
  const fileInput = document.getElementById("file-upload-input");
  if (!dz || !fileInput) return;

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
  fileInput.addEventListener("change", (e) => {
    const file = e.target.files?.[0];
    if (file) uploadModelFile(file);
  });
}

async function uploadModelFile(file) {
  const hint = document.getElementById("upload-status-hint");
  hint.textContent = `正在上传 ${file.name} (${(file.size / 1024 / 1024).toFixed(2)} MB)...`;
  const res = await fetch(`/api/workspace/upload?filename=${encodeURIComponent(file.name)}`, {
    method: "POST",
    body: file,
  });
  const data = await res.json();
  if (!res.ok) {
    hint.textContent = `上传失败：${data.detail || "未知错误"}`;
    return;
  }
  hint.textContent = `已上传至工作区：${data.input_path}`;
  document.getElementById("run-input-path").value = data.input_path;
  document.getElementById("run-asset-id").value = data.suggested_asset_id;
  updateRunCliPreview();
  await loadWorkspaceInputs();
  showToast(`模型上传完成：${file.name}`);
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
  const el = document.getElementById("run-cli-preview");
  if (el) el.textContent = args.join(" ");
}

async function submitPipelineRun(event) {
  if (event) event.preventDefault();
  const inputEl = document.getElementById("run-input-path");
  const payload = collectRunFormPayload();
  if (!payload.input_path) {
    inputEl.setAttribute("aria-invalid", "true");
    inputEl.focus();
    showToast("请先上传模型或填写输入模型路径");
    return;
  }
  inputEl.removeAttribute("aria-invalid");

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
      showToast(`提交失败：${job.detail || "参数错误"}`);
      return;
    }
    state.activeJobId = job.job_id;
    renderActiveJobConsole(job);
    ensureJobPolling();
    showToast(`生产任务已启动：${job.title}`);
  } finally {
    btn.disabled = false;
  }
}

async function quickSniffFromRunForm() {
  const path = document.getElementById("run-input-path").value.trim();
  if (!path) {
    document.getElementById("run-input-path").focus();
    showToast("请先选择或填写输入模型路径");
    return;
  }
  document.getElementById("tool-sniff-path").value = path;
  document.getElementById("tool-sniff-cat").value = document.getElementById("run-category").value;
  const toolsTab = document.getElementById("studio-tab-tools");
  if (toolsTab) activateTab(toolsTab.closest('[role="tablist"]'), toolsTab, false);
  await runToolSniff();
}

async function runToolSniff(event) {
  if (event) event.preventDefault();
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

async function runToolDoctor(event) {
  if (event) event.preventDefault();
  const dir = document.getElementById("tool-pkg-dir").value.trim();
  const fix = document.getElementById("tool-doc-fix").checked;
  const out = document.getElementById("tool-doc-out");
  out.textContent = "正在执行兼容性诊断与修复...";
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

async function runToolWarehouseIngest(event) {
  if (event) event.preventDefault();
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
    box.innerHTML = `<div class="alert-banner alert-danger">入库失败：${esc(data.detail)}</div>`;
    return;
  }
  box.innerHTML = `
    <div class="alert-banner alert-success">
      <span>入库成功：<strong>${esc(data.asset_id)} v${esc(data.semver)}</strong> (${esc(data.lifecycle_status)})</span>
      <button type="button" class="btn btn-primary btn-sm" data-action="inspect" data-asset-id="${esc(data.asset_id)}" data-semver="${esc(data.semver)}">前往步骤 4：三维检视</button>
    </div>`;
  await refreshAllData();
}

/* ==================== 异步任务轮询与实时控制台 ==================== */
function updateRunningBadge(cnt) {
  const el = document.getElementById("running-jobs-count");
  const pill = document.getElementById("jobs-pill-btn");
  if (el) el.textContent = cnt;
  if (pill) pill.classList.toggle("running", cnt > 0);
}

function renderActiveJobConsole(job) {
  const badge = document.getElementById("active-job-badge");
  badge.className = `badge status-${job.status}`;
  badge.textContent = job.status;
  document.getElementById("active-job-stage").textContent = job.current_stage;
  document.getElementById("active-job-pct").textContent = `${job.progress_pct}%`;

  const bar = document.getElementById("active-job-bar");
  bar.value = Number(job.progress_pct) || 0;

  const consoleCode = document.getElementById("active-job-console");
  const consolePre = consoleCode.parentElement;
  consoleCode.textContent = (job.logs || []).join("\n");
  if (consolePre) consolePre.scrollTop = consolePre.scrollHeight;

  const resBox = document.getElementById("active-job-result-box");
  if (job.status === "SUCCEEDED" && job.result) {
    const r = job.result;
    if (job.job_type === "pipeline_run") {
      const ver = r.ingested_version ? r.ingested_version.semver : r.version;
      resBox.innerHTML = `
        <div class="alert-banner alert-success">
          <div>
            <strong>生产完成：${esc(r.asset_id)} v${esc(ver)}</strong> · 门禁 <strong>${esc(r.overall_status)}</strong> · 评级 <span class="badge grade-${esc(r.quality_grade)}">${esc(r.quality_grade)} (${r.quality_score})</span>
          </div>
          ${
            r.ingested_version
              ? `<button type="button" class="btn btn-primary btn-sm" data-action="inspect" data-asset-id="${esc(r.asset_id)}" data-semver="${esc(ver)}">进入步骤 4：检视资产</button>`
              : ""
          }
        </div>`;
      announceStatus(`资产 ${r.asset_id} 生产与质检已完成`);
    }
  } else if (job.status === "FAILED") {
    resBox.innerHTML = `<div class="alert-banner alert-danger">执行失败：${esc(job.error || "请检查上方日志输出")}</div>`;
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

  const dialog = document.getElementById("job-drawer");
  if (dialog && dialog.open) {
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
      <div class="job-item-card">
        <div class="job-item-head">
          <strong>[${esc(j.source.toUpperCase())}] ${esc(j.title)}</strong>
          <span class="badge status-${esc(j.status)}">${esc(j.status)}</span>
        </div>
        <div style="font-size:0.75rem; color:var(--text-muted); margin-block:0.25rem;">${esc(j.current_stage)} (${j.progress_pct}% · ${j.elapsed_s}s)</div>
        ${
          j.cli_equiv
            ? `<div class="mono" style="background:var(--bg-subtle); border:1px solid var(--border-subtle); padding:0.375rem 0.5rem; border-radius:4px; overflow-x:auto; white-space:nowrap; margin-block-start:0.375rem;">${esc(j.cli_equiv)}</div>`
            : ""
        }
      </div>`
      )
      .join("") || `<div class="empty-hint">暂无任务记录</div>`;
}

/* ==================== 步骤 2: 批量产线入库 ==================== */
async function submitBatchRun(event) {
  if (event) event.preventDefault();
  const payload = {
    input_dir: document.getElementById("batch-in-dir").value.trim(),
    workers: parseInt(document.getElementById("batch-workers").value || "2", 10),
    target_faces: parseInt(document.getElementById("batch-faces").value || "5000", 10),
    resume: document.getElementById("batch-resume").checked,
    skip_render: document.getElementById("batch-skip-render").checked,
    auto_ingest_passed: document.getElementById("batch-auto-ingest").checked,
  };
  document.getElementById("batch-result-panel").innerHTML = `<div class="alert-banner alert-warning">批量产线任务已在后台启动，正在并发标准化处理...</div>`;
  const res = await fetch("/api/ops/batch-run", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const job = await res.json();
  if (!res.ok) {
    document.getElementById("batch-result-panel").innerHTML = `<div class="alert-banner alert-danger">${esc(job.detail)}</div>`;
    return;
  }
  state.activeJobId = job.job_id;
  ensureJobPolling();
  showToast("批量标准化任务已提交至后台队列");
}

function renderBatchResult(r) {
  document.getElementById("batch-result-panel").innerHTML = `
    <div>
      <div style="display:flex; justify-content:space-between; align-items:center; margin-block-end:0.5rem;">
        <strong>批次 ${esc(r.batch_id)} 执行完成</strong>
        <span class="badge grade-A">FPY 一次良率 ${r.first_pass_yield_pct}%</span>
      </div>
      <div style="font-size:0.75rem; color:var(--text-muted); margin-block-end:0.75rem;">
        总计 ${r.total_assets} · 通过 ${r.passed_count} · 拦截 ${r.failed_count} · 异常 ${r.error_count} · 续跑跳过 ${r.skipped_count}
      </div>
      <div class="table-wrapper" tabindex="0" role="region" aria-label="批次资产质检结果">
        <table>
          <thead><tr><th scope="col">资产 ID</th><th scope="col">状态</th><th scope="col">评级</th><th scope="col">得分</th><th scope="col">耗时</th></tr></thead>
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
      </div>
    </div>`;
}

/* ==================== 步骤 3: 资产入库总仓 ==================== */
function setWarehouseLayout(mode) {
  state.warehouseLayout = mode;
  document.getElementById("wh-mode-cards").setAttribute("aria-pressed", mode === "cards" ? "true" : "false");
  document.getElementById("wh-mode-table").setAttribute("aria-pressed", mode === "table" ? "true" : "false");
  document.getElementById("wh-cards-container").hidden = mode !== "cards";
  document.getElementById("wh-table-container").hidden = mode !== "table";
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
    <article class="asset-card">
      <div class="asset-thumb">
        <button type="button" class="asset-thumb-btn" data-action="inspect" data-asset-id="${esc(aid)}" data-semver="${esc(ver)}" aria-label="检视资产 ${esc(aid)} 版本 v${esc(ver)}">
          <img src="${thumbUrl}" data-fallback-src="${fallbackUrl}" alt="${esc(aid)} 预览图" loading="lazy" width="320" height="200" />
        </button>
        <div class="asset-thumb-badges">
          <span class="badge status-${esc(r.latest_version.lifecycle_status)}">${esc(r.latest_version.lifecycle_status)}</span>
          <span class="badge grade-${esc(r.latest_version.qa_grade)}">${esc(r.latest_version.qa_grade)} · ${r.latest_version.qa_score.toFixed(1)}</span>
        </div>
      </div>
      <div class="asset-body">
        <div class="asset-title-row">
          <strong class="mono">${esc(aid)}</strong>
          <span class="mono" style="color:var(--brand); font-size:0.75rem;">v${esc(ver)} (${r.version_count} 版)</span>
        </div>
        <div class="asset-meta-row">
          <span>${esc(r.asset.category)} · ${r.asset.is_articulated ? "可动关节" : "刚体"}</span>
          <span class="mono">${r.latest_version.visual_faces} 面 / ${r.latest_version.collision_hulls} 凸包</span>
        </div>
        <div class="asset-actions">
          <button type="button" class="btn btn-primary btn-sm" style="flex:1;" data-action="inspect" data-asset-id="${esc(aid)}" data-semver="${esc(ver)}">三维检视</button>
          <button type="button" class="btn btn-secondary btn-sm" data-action="diff" data-asset-id="${esc(aid)}">版本评审</button>
          <button type="button" class="btn btn-secondary btn-sm" data-action="sample" data-asset-id="${esc(aid)}" data-semver="${esc(ver)}">定制切片</button>
        </div>
      </div>
    </article>`;
}

async function loadAssets(event) {
  if (event) event.preventDefault();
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
    `<div class="card span-full empty-hint">未匹配到符合筛选条件的资产。</div>`;

  document.getElementById("assets-tbody").innerHTML =
    rows
      .map(
        (r) => `
      <tr>
        <th scope="row" class="mono">
          <strong>${esc(r.asset.asset_id)}</strong>
          <div style="font-weight:400; color:var(--text-muted); font-size:0.75rem;">${esc(r.asset.name)}</div>
        </th>
        <td>${esc(r.asset.category)} · ${r.asset.is_articulated ? "可动关节" : "刚体"}</td>
        <td class="mono">v${esc(r.latest_version.semver)} (${r.version_count} 版)</td>
        <td><span class="badge status-${esc(r.latest_version.lifecycle_status)}">${esc(r.latest_version.lifecycle_status)}</span></td>
        <td><span class="badge grade-${esc(r.latest_version.qa_grade)}">${esc(r.latest_version.qa_grade)}</span> ${r.latest_version.qa_score.toFixed(1)}</td>
        <td class="mono">${r.latest_version.visual_faces} 面 / ${r.latest_version.collision_hulls} 凸包</td>
        <td>
          <div class="btn-group">
            <button type="button" class="btn btn-primary btn-sm" data-action="inspect" data-asset-id="${esc(r.asset.asset_id)}" data-semver="${esc(r.latest_version.semver)}">三维检视</button>
            <button type="button" class="btn btn-secondary btn-sm" data-action="diff" data-asset-id="${esc(r.asset.asset_id)}">版本</button>
            <button type="button" class="btn btn-secondary btn-sm" data-action="sample" data-asset-id="${esc(r.asset.asset_id)}" data-semver="${esc(r.latest_version.semver)}">切片</button>
          </div>
        </td>
      </tr>`
      )
      .join("") || `<tr><td colspan="7" class="empty-hint">暂无入库资产</td></tr>`;
}

/* ==================== 步骤 4: 三维检视与质检 ==================== */
async function inspectAsset(assetId, semver) {
  switchView("inspector", { moveFocus: true });
  await populateAssetSelectors(false, assetId, semver);
  await loadQualityDetail();
}

async function populateAssetSelectors(autoLoadFirst = false, targetAsset = null, targetVer = null) {
  if (state.assets.length === 0) await loadAssets();
  const assetSel = document.getElementById("q-asset-select");
  assetSel.innerHTML =
    state.assets
      .map((r) => `<option value="${esc(r.asset.asset_id)}">${esc(r.asset.asset_id)} (${esc(r.asset.category)})</option>`)
      .join("") || `<option value="">暂无资产</option>`;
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
  if (preferredVer && typeof preferredVer === "string") verSel.value = preferredVer;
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

  const glbPath = m.exports?.visual_glb;
  const rrdEntry = (m.files || []).find((f) => f.path.endsWith(".rrd"));
  document.getElementById("inspector-3d-links").innerHTML = `
    ${m.exports?.usd ? `<a class="btn btn-secondary btn-sm" href="/api/assets/${encodeURIComponent(assetId)}/versions/${encodeURIComponent(semver)}/file/${m.exports.usd}" download>下载 USD</a>` : ""}
    ${m.exports?.urdf ? `<a class="btn btn-secondary btn-sm" href="/api/assets/${encodeURIComponent(assetId)}/versions/${encodeURIComponent(semver)}/file/${m.exports.urdf}" download>下载 URDF</a>` : ""}
    ${m.exports?.mjcf ? `<a class="btn btn-secondary btn-sm" href="/api/assets/${encodeURIComponent(assetId)}/versions/${encodeURIComponent(semver)}/file/${m.exports.mjcf}" download>下载 MJCF</a>` : ""}
    ${rrdEntry ? `<a class="btn btn-secondary btn-sm" href="/api/assets/${encodeURIComponent(assetId)}/versions/${encodeURIComponent(semver)}/file/${rrdEntry.path}" download>物理回放 (.rrd)</a>` : ""}
  `;

  const bbox = (m.metadata?.bounding_box_m || [0, 0, 0]).map((v) => Number(v).toFixed(3)).join(" × ");
  document.getElementById("inspector-viewer-stage").innerHTML = glbPath
    ? `<div class="viewer-frame">
        <model-viewer src="/api/assets/${encodeURIComponent(assetId)}/versions/${encodeURIComponent(semver)}/file/${glbPath}" alt="${esc(assetId)} 三维交互网格" camera-controls auto-rotate shadow-intensity="0.8"></model-viewer>
        <div class="viewer-meta-bar">
          <span>包围盒尺寸：${bbox} m (Z-up)</span>
          <span>估算质量：${Number(m.physics?.total_mass_kg || 0).toFixed(3)} kg (${esc(m.physics?.material_name)})</span>
        </div>
      </div>`
    : `<div class="empty-hint">当前版本未包含 GLB 视觉网格</div>`;

  const views = Object.keys(m.exports?.previews || {});
  document.getElementById("preview-gallery").innerHTML =
    views
      .map(
        (v) => `
      <div class="preview-item">
        <a href="/api/assets/${encodeURIComponent(assetId)}/versions/${encodeURIComponent(semver)}/previews/${encodeURIComponent(v)}.png" target="_blank" rel="noopener">
          <img src="/api/assets/${encodeURIComponent(assetId)}/versions/${encodeURIComponent(semver)}/previews/${encodeURIComponent(v)}.png" alt="${esc(assetId)} ${esc(v)} 视角预览图" loading="lazy" width="180" height="180" />
        </a>
        <div class="mono" style="color:var(--text-muted); font-size:0.75rem; margin-block-start:0.25rem;">${esc(v)}</div>
      </div>`
      )
      .join("") || `<div class="empty-hint" style="grid-column:1/-1;">未生成渲染预览图 (--skip-render)</div>`;

  document.getElementById("inspector-grade-badge").innerHTML = `<span class="badge grade-${esc(qr.quality_grade)}">${esc(qr.overall_status)} · ${esc(qr.quality_grade)} 级 (${qr.quality_score} / 100)</span>`;

  const ba = qr.before_after_comparison;
  document.getElementById("inspector-ba-cards").innerHTML = `
    <div class="grid-3">
      <div class="stat-mini-card">
        <div class="stat-mini-label">坐标系对齐</div>
        <div class="mono stat-mini-val">${esc(ba.coordinate_system.before)} → <span style="color:var(--brand);">${esc(ba.coordinate_system.after)}</span></div>
      </div>
      <div class="stat-mini-card">
        <div class="stat-mini-label">三角面精简 (${ba.visual_faces.reduction_pct}%)</div>
        <div class="mono stat-mini-val">${ba.visual_faces.before} → <span style="color:var(--success);">${ba.visual_faces.after}</span></div>
      </div>
      <div class="stat-mini-card">
        <div class="stat-mini-label">悬浮噪点剔除</div>
        <div class="mono stat-mini-val">剔除 ${ba.floating_components.removed} 块 (${ba.floating_components.before}→${ba.floating_components.after})</div>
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
      ([label, score, st, detail], idx) => `
      <div class="dim-row">
        <div class="dim-head">
          <span id="dim-lbl-${idx}">${esc(label)}</span>
          <span><span class="badge ${st === "PASS" ? "badge-pass" : "badge-fail"}">${esc(st)}</span> <strong class="mono">${score}</strong></span>
        </div>
        <progress max="100" value="${score}" aria-labelledby="dim-lbl-${idx}"></progress>
        <div class="dim-metrics">${esc(detail)}</div>
      </div>`
    )
    .join("");

  const issues = [...(qr.blocking_issues || []), ...(qr.warnings || [])];
  document.getElementById("inspector-issues-box").innerHTML = issues.length
    ? issues
        .map(
          (i) =>
            `<div class="alert-banner ${i.severity === "BLOCKING" ? "alert-danger" : "alert-warning"}" style="margin-block-end:0.375rem;"><span>[${esc(i.severity)}] <strong>${esc(i.code)}</strong>: ${esc(i.message)}</span></div>`
        )
        .join("")
    : `<div class="alert-banner alert-success">零阻断缺陷与异常告警，满足黄金交付准入标准。</div>`;

  document.getElementById("insp-files-body").innerHTML = `
    <div class="table-wrapper" tabindex="0" role="region" aria-label="随包全文件清单">
      <table class="responsive-table" style="--label-2:'格式'; --label-3:'大小'; --label-4:'SHA-256'; --label-5:'下载';">
        <thead><tr><th scope="col">包内相对路径</th><th scope="col">格式</th><th scope="col">大小 (KB)</th><th scope="col">SHA-256 内容寻址指纹</th><th scope="col">下载</th></tr></thead>
        <tbody>
          ${(m.files || [])
            .map(
              (f) => `<tr>
                <th scope="row" class="mono">${esc(f.path)}</th>
                <td class="mono">${esc(f.format)}</td>
                <td class="mono">${(f.size_bytes / 1024).toFixed(1)} KB</td>
                <td class="mono" style="color:var(--text-muted);">${esc(f.sha256.slice(0, 20))}...</td>
                <td><a class="btn btn-secondary btn-sm" href="/api/assets/${encodeURIComponent(assetId)}/versions/${encodeURIComponent(semver)}/file/${f.path}" download>下载 ${esc(f.path.split("/").pop())}</a></td>
              </tr>`
            )
            .join("")}
        </tbody>
      </table>
    </div>`;

  document.getElementById("qr-json-output").textContent = JSON.stringify({ manifest: m, quality_report: qr }, null, 2);
  document.getElementById("insp-html-iframe").src = `/api/assets/${encodeURIComponent(assetId)}/versions/${encodeURIComponent(semver)}/aux/QUALITY_REPORT.html`;

  const readmeRes = await fetch(`/api/assets/${encodeURIComponent(assetId)}/versions/${encodeURIComponent(semver)}/aux/DELIVERY_README.md`);
  if (readmeRes.ok) {
    document.getElementById("insp-readme-content").textContent = await readmeRes.text();
  }
}

/* ==================== 步骤 5: 版本评审与发布 ==================== */
async function openDiff(assetId) {
  switchView("diff", { moveFocus: true });
  await populateDiffSelectors(assetId);
}

async function populateDiffSelectors(preferredAsset = null) {
  if (state.assets.length === 0) await loadAssets();
  const sel = document.getElementById("d-asset-select");
  sel.innerHTML =
    state.assets
      .map((r) => `<option value="${esc(r.asset.asset_id)}">${esc(r.asset.asset_id)} (${r.version_count} 个版本)</option>`)
      .join("") || `<option value="">暂无资产</option>`;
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
        <th scope="row" class="mono"><strong>v${esc(v.semver)}</strong></th>
        <td class="mono">${v.parent_semver ? "v" + esc(v.parent_semver) : "-"}</td>
        <td><span class="badge status-${esc(v.lifecycle_status)}">${esc(v.lifecycle_status)}</span></td>
        <td><span class="badge grade-${esc(v.qa_grade)}">${esc(v.qa_grade)}</span> ${v.qa_score.toFixed(1)}</td>
        <td>
          <div class="btn-group">
            <button type="button" class="btn btn-secondary btn-sm" data-action="inspect" data-asset-id="${esc(assetId)}" data-semver="${esc(v.semver)}">检视</button>
            ${
              v.lifecycle_status === "VERIFIED"
                ? `<button type="button" class="btn btn-primary btn-sm" data-action="set-status" data-asset-id="${esc(assetId)}" data-semver="${esc(v.semver)}" data-status="PUBLISHED">晋升 PUBLISHED</button>`
                : ""
            }
            ${
              v.lifecycle_status !== "DEPRECATED"
                ? `<button type="button" class="btn btn-danger btn-sm" data-action="set-status" data-asset-id="${esc(assetId)}" data-semver="${esc(v.semver)}" data-status="DEPRECATED">废弃</button>`
                : ""
            }
          </div>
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
    showToast("状态流转失败：" + (await res.text()));
    return;
  }
  showToast(`${assetId} v${semver} 已更新为 ${targetStatus}`);
  await loadVersions();
  await loadAssets();
}

async function runDiff(event) {
  if (event) event.preventDefault();
  const assetId = document.getElementById("d-asset-select").value;
  const fromVer = document.getElementById("d-from-ver").value;
  const toVer = document.getElementById("d-to-ver").value;
  if (!assetId || !fromVer || !toVer) return;
  const res = await fetch(
    `/api/assets/${encodeURIComponent(assetId)}/diff?from_ver=${encodeURIComponent(fromVer)}&to_ver=${encodeURIComponent(toVer)}`
  );
  const data = await res.json();
  if (!res.ok) {
    document.getElementById("diff-output").textContent = data.detail || "跨版对比失败";
    return;
  }
  const df = data.diff;
  const fmtDelta = (n, unit = "") => (n > 0 ? `+${n}${unit}` : `${n}${unit}`);
  document.getElementById("diff-delta-cards").innerHTML = `
    <div class="grid-3">
      <div class="stat-mini-card">
        <div class="stat-mini-label">三角面数变化</div>
        <div class="mono stat-mini-val">${fmtDelta(df.faces_delta)} 面</div>
      </div>
      <div class="stat-mini-card">
        <div class="stat-mini-label">碰撞凸包变化</div>
        <div class="mono stat-mini-val">${fmtDelta(df.hulls_delta)} 凸包</div>
      </div>
      <div class="stat-mini-card">
        <div class="stat-mini-label">五维质量分变化</div>
        <div class="mono stat-mini-val" style="color:var(--brand);">${fmtDelta(Number(df.qa_score_delta).toFixed(2))} 分</div>
      </div>
    </div>`;
  document.getElementById("diff-output").textContent = data.changelog_md;
}

/* ==================== 步骤 6: 语义场景组装 ==================== */
function populateSceneAssetDropdown() {
  const sel = document.getElementById("scene-asset-select");
  if (!sel) return;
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
    showToast("仓库暂无可用资产，请先完成入库");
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

function renderSceneObjectsTable() {
  const box = document.getElementById("scene-objects-list");
  if (!box) return;
  if (state.sceneObjects.length === 0) {
    box.innerHTML = `<div class="empty-hint">请至少向场景清单中添加 1 个资产实例。</div>`;
    return;
  }
  box.innerHTML = `
    <div class="table-wrapper" tabindex="0" role="region" aria-label="待组装场景物体清单">
      <table>
        <thead><tr><th scope="col">实例名</th><th scope="col">引用资产</th><th scope="col">位姿 XYZ (m)</th><th scope="col">语义与操作标签</th><th scope="col">操作</th></tr></thead>
        <tbody>
          ${state.sceneObjects
            .map(
              (o, idx) => `<tr>
                <th scope="row" class="mono">${esc(o.instance_id)}</th>
                <td class="mono">${esc(o.asset_ref)}</td>
                <td class="mono">[${o.pose_xyz_m.join(", ")}]</td>
                <td>${esc(o.semantic_class)} (${esc(o.affordance.join("/"))})</td>
                <td><button type="button" class="btn btn-danger btn-sm" data-action="remove-scene-obj" data-index="${idx}" aria-label="移除实例 ${esc(o.instance_id)}">移除</button></td>
              </tr>`
            )
            .join("")}
        </tbody>
      </table>
    </div>`;
}

async function submitAssembleScene(event) {
  if (event) event.preventDefault();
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
    out.innerHTML = `<div class="alert-banner alert-danger">场景组装失败：${esc(data.detail)}</div>`;
    return;
  }
  const sid = data.scene_manifest.scene_id;
  out.innerHTML = `
    <div class="alert-banner alert-success">
      <div><strong>场景组装完成：${esc(sid)}</strong>（共 ${data.scene_manifest.objects.length} 个实例）</div>
      <div class="btn-group">
        <a class="btn btn-secondary btn-sm" href="/api/scenes/${encodeURIComponent(sid)}/file/scene.usda" download>下载 OpenUSD</a>
        <a class="btn btn-secondary btn-sm" href="/api/scenes/${encodeURIComponent(sid)}/file/scene.xml" download>下载 MuJoCo</a>
        <a class="btn btn-secondary btn-sm" href="/api/scenes/${encodeURIComponent(sid)}/file/scene_manifest.json" target="_blank" rel="noopener">查看场景清单 JSON</a>
      </div>
    </div>`;
  loadAssembledScenes();
}

async function loadAssembledScenes() {
  const res = await fetch("/api/scenes");
  if (!res.ok) return;
  const scenes = await res.json();
  const box = document.getElementById("scenes-history-list");
  if (!box) return;
  box.innerHTML =
    scenes
      .map(
        (s) => `
      <div style="display:flex; justify-content:space-between; align-items:center; padding-block:0.5rem; border-block-end:1px solid var(--border-subtle); gap:0.5rem;">
        <span><strong class="mono">${esc(s.scene_id)}</strong> <span style="color:var(--text-muted); font-size:0.75rem;">(${(s.objects || []).length} 个物体)</span></span>
        <span class="btn-group">
          <a class="btn btn-secondary btn-sm" href="/api/scenes/${encodeURIComponent(s.scene_id)}/file/scene.usda" download aria-label="下载 ${esc(s.scene_id)} USD">USD</a>
          <a class="btn btn-secondary btn-sm" href="/api/scenes/${encodeURIComponent(s.scene_id)}/file/scene.xml" download aria-label="下载 ${esc(s.scene_id)} MJCF">MJCF</a>
        </span>
      </div>`
      )
      .join("") || `<div class="empty-hint">暂无已生成的组装场景包</div>`;
}

/* ==================== 步骤 7: 定制切片与交付 ==================== */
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
    .map((p) => {
      const checked = p.profile_id === state.selectedProfileId;
      const radioId = `profile-radio-${p.profile_id}`;
      return `
      <label class="profile-card ${checked ? "selected" : ""}" for="${esc(radioId)}">
        <span class="profile-card-head">
          <span class="profile-card-title">
            <input type="radio" id="${esc(radioId)}" name="profile_id" value="${esc(p.profile_id)}" ${checked ? "checked" : ""} />
            <span>${esc(p.display_name)}</span>
          </span>
          <span class="badge status-PUBLISHED">${esc(p.coordinate_system)}</span>
        </span>
        <span class="mono" style="color:var(--brand); font-size:0.75rem;">${esc(p.profile_id)}</span>
        <span style="font-size:0.75rem; color:var(--text-muted);">
          格式：${esc((p.required_formats || []).join(", "))}<br/>
          预算：≤${p.target_faces} 面 / ≤${p.max_convex_hulls} 凸包
        </span>
      </label>`;
    })
    .join("");
  updateSampleCliPreview();
}

async function prefillSample(assetId, semver) {
  switchView("samples", { moveFocus: true });
  await populateSampleSelectors(assetId, semver);
}

async function populateSampleSelectors(preferredAsset = null, preferredVer = null) {
  if (state.assets.length === 0) await loadAssets();
  const opts =
    state.assets.map((r) => `<option value="${esc(r.asset.asset_id)}">${esc(r.asset.asset_id)}</option>`).join("") ||
    `<option value="">暂无入库资产</option>`;
  const sel = document.getElementById("s-asset-select");
  if (sel) {
    sel.innerHTML = opts;
    if (preferredAsset) sel.value = preferredAsset;
  }
  const hbSel = document.getElementById("hb-asset-select");
  if (hbSel) {
    hbSel.innerHTML = opts;
    if (preferredAsset) hbSel.value = preferredAsset;
  }
  await onSampleAssetChanged(preferredVer);
  await onHarborAssetChanged(preferredVer);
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
  if (preferredVer && typeof preferredVer === "string") verSel.value = preferredVer;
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

async function exportSample(event) {
  if (event) event.preventDefault();
  const payload = {
    asset_id: document.getElementById("s-asset-select").value,
    semver: document.getElementById("s-semver-select").value,
    profile_id: state.selectedProfileId,
    sample_type: document.getElementById("s-sample-type").value,
    client_name: document.getElementById("s-client").value.trim() || null,
    purpose: document.getElementById("s-purpose").value.trim() || "POC售前测试",
  };
  const box = document.getElementById("sample-export-status");
  box.innerHTML = `<div class="alert-banner alert-warning">正在物化快照、转换规格并执行 Gate C 文档核验...</div>`;
  const res = await fetch("/api/samples/export", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await res.json();
  if (!res.ok) {
    box.innerHTML = `<div class="alert-banner alert-danger">切片失败：${esc(data.detail)}</div>`;
    return;
  }
  const warnHtml = (data.warnings || []).length
    ? `<div style="color:var(--warning); font-size:0.75rem; margin-block-start:0.25rem;">提示：${esc(data.warnings.join(" | "))}</div>`
    : "";
  box.innerHTML = `
    <div class="alert-banner alert-success">
      <div>
        <strong>定制切片打包完成：<code class="mono">${esc(data.sample.sample_id)}</code></strong>
        ${warnHtml}
      </div>
      <a class="btn btn-primary btn-sm" href="/api/samples/${encodeURIComponent(data.sample.sample_id)}/download">下载 .tar.gz</a>
    </div>`;
  await loadDeliveries();
  await loadOverview();
}

async function loadDeliveries(event) {
  if (event) event.preventDefault();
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
        <th scope="row" class="mono">${esc(r.delivery_id)}</th>
        <td><strong>${esc(r.client_name)}</strong></td>
        <td class="mono">${esc(r.asset_id)} v${esc(r.semver)}</td>
        <td class="mono">${esc(r.client_profile)}</td>
        <td>${esc(r.purpose)} ${r.exclusivity_scope && r.exclusivity_scope !== "PUBLIC_POC" ? `<span class="badge status-VERIFIED">${esc(r.exclusivity_scope)}</span>` : ""}</td>
        <td>${r.doc_gate_verified ? '<span class="badge badge-pass">PASS</span>' : '<span class="badge badge-fail">FAIL</span>'}</td>
        <td class="mono">${esc(r.archive_sha256.slice(0, 14))}...</td>
        <td><a class="btn btn-secondary btn-sm" href="/api/samples/${encodeURIComponent(r.sample_id)}/download" aria-label="下载交付单 ${esc(r.delivery_id)} 归档包">下载 .tar.gz</a></td>
      </tr>`
      )
      .join("") || `<tr><td colspan="8" class="empty-hint">暂无客户交付记录（在上方填写客户名称并导出样包后自动登记台账）</td></tr>`;
}

async function onHarborAssetChanged(preferredVer = null) {
  const assetId = document.getElementById("hb-asset-select")?.value;
  const verSel = document.getElementById("hb-semver-select");
  if (!verSel) return;
  if (!assetId) {
    verSel.innerHTML = "";
    return;
  }
  const res = await fetch(`/api/assets/${encodeURIComponent(assetId)}/versions`);
  if (!res.ok) return;
  const versions = (await res.json()).filter((v) => v.lifecycle_status !== "DEPRECATED");
  verSel.innerHTML = versions.map((v) => `<option value="${esc(v.semver)}">v${esc(v.semver)} (${esc(v.lifecycle_status)})</option>`).join("");
  if (preferredVer && typeof preferredVer === "string") verSel.value = preferredVer;
  updateHarborCliPreview();
}

function updateHarborCliPreview() {
  const aid = document.getElementById("hb-asset-select")?.value || "<asset_id>";
  const ver = document.getElementById("hb-semver-select")?.value || "1.0.0";
  const arch = document.getElementById("hb-archetype")?.value || "ASSET_REPAIR";
  const diff = document.getElementById("hb-difficulty")?.value || "MEDIUM";
  const rmode = document.getElementById("hb-reward-mode")?.value || "dense";
  const excl = document.getElementById("hb-exclusivity")?.value || "PUBLIC_POC";
  const client = document.getElementById("hb-client")?.value?.trim();
  const withTraj = document.getElementById("hb-with-traj")?.checked;
  let cmd = `simdeliver export-harbor --mode repair --asset-id ${aid} --semver ${ver} --archetype ${arch} --difficulty ${diff} --reward-mode ${rmode} --exclusivity ${excl}`;
  if (client) cmd += ` --client-name "${client}"`;
  if (withTraj) cmd += ` --with-trajectories`;
  const el = document.getElementById("harbor-cli-preview");
  if (el) el.textContent = cmd;
}

async function exportHarborTask(event) {
  if (event) event.preventDefault();
  const submitBtn = event?.target?.querySelector('button[type="submit"]');
  if (submitBtn) submitBtn.disabled = true;
  const payload = {
    asset_id: document.getElementById("hb-asset-select").value,
    semver: document.getElementById("hb-semver-select").value,
    archetype: document.getElementById("hb-archetype").value,
    difficulty: document.getElementById("hb-difficulty").value,
    reward_mode: document.getElementById("hb-reward-mode").value,
    exclusivity_scope: document.getElementById("hb-exclusivity").value,
    client_name: document.getElementById("hb-client").value.trim() || null,
    include_trajectories: Boolean(document.getElementById("hb-with-traj").checked),
  };
  const box = document.getElementById("harbor-export-status");
  box.innerHTML = `<div class="alert-banner alert-warning">正在注入分级病灶、执行 Oracle 双盲物理预检并核查防撞题独占锁...</div>`;
  try {
    const res = await fetch("/api/harbor/export-repair", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) {
      box.innerHTML = `<div class="alert-banner alert-danger">Harbor 大题导出拦截：${esc(data.detail)}</div>`;
      return;
    }
    box.innerHTML = `
      <div class="alert-banner alert-success">
        <div>
          <strong>Harbor 大题包已就绪：<code class="mono">${esc(data.task.task_id)}</code></strong>
          <div style="font-size:0.75rem;">Oracle 预检得分 ${data.oracle_preflight_score} vs 原始破损得分 ${data.negative_preflight_score} · 随包轨迹 ${data.bundled_trajectory_count} 条</div>
        </div>
        <a class="btn btn-primary btn-sm" href="/api/samples/${encodeURIComponent(data.sample.sample_id)}/download">下载 Harbor .tar.gz</a>
      </div>`;
    await Promise.all([loadHarborTasks(), loadDeliveries(), loadOverview()]);
  } finally {
    if (submitBtn) submitBtn.disabled = false;
  }
}

async function ingestHarborRuns(event) {
  if (event) event.preventDefault();
  const jobsInput = document.getElementById("hb-jobs-dir");
  const jobsDir = jobsInput.value.trim();
  if (!jobsDir) {
    jobsInput.focus();
    return;
  }
  const box = document.getElementById("harbor-ingest-status");
  box.innerHTML = `<div class="alert-banner alert-warning">正在扫描 Harbor Trial 日志、脱敏归档 ATIF 轨迹并更新区分度画像...</div>`;
  const res = await fetch("/api/harbor/ingest-runs", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      jobs_dir: jobsDir,
      run_purpose: document.getElementById("hb-run-purpose").value,
    }),
  });
  const data = await res.json();
  if (!res.ok) {
    box.innerHTML = `<div class="alert-banner alert-danger">回流失败：${esc(data.detail)}</div>`;
    return;
  }
  box.innerHTML = `<div class="alert-banner alert-success">回流完成：登记 ${data.recorded_runs} 个 Trial，归档 ${data.archived_trajectories} 条黄金轨迹，认证 FRONTIER 大题 ${data.frontier_certified_tasks.length} 道，修复重入仓 ${data.reingested_assets.length} 件。</div>`;
  await Promise.all([loadHarborTasks(), loadAssets(), loadOverview()]);
}

async function loadHarborTasks() {
  const tbody = document.getElementById("harbor-tasks-tbody");
  if (!tbody) return;
  const res = await fetch("/api/harbor/tasks");
  if (!res.ok) return;
  const tasks = await res.json();
  tbody.innerHTML =
    tasks
      .map((t) => {
        const b = t.benchmark_summary || {};
        const rateTxt = b.mean_pass_rate != null ? `${Math.round(b.mean_pass_rate * 100)}% (${b.avg_horizon_steps || 0}步)` : "待试跑定级";
        const tierBadge = b.is_frontier_big_task
          ? '<span class="badge status-PUBLISHED">FRONTIER 黄金大题</span>'
          : b.too_easy_warning
            ? '<span class="badge badge-fail">水题预警</span>'
            : `<span class="badge status-VERIFIED">${esc(t.difficulty_tier)}</span>`;
        return `
        <tr>
          <th scope="row" class="mono">${esc(t.task_id)}</th>
          <td class="mono">${esc(t.task_archetype)}</td>
          <td>${tierBadge}</td>
          <td class="mono">${esc(t.source_origin)}</td>
          <td>${t.oracle_verified ? '<span class="badge badge-pass">PASS</span>' : '<span class="badge status-STAGED">PENDING</span>'}</td>
          <td>${esc(rateTxt)}</td>
          <td class="mono">${t.sft_trajectory_count}</td>
        </tr>`;
      })
      .join("") || `<tr><td colspan="7" class="empty-hint">暂未构建 Harbor 大题（在上方选择母本资产即可一键裂变并执行双盲预检）</td></tr>`;
}

/* ==================== 全局事件委托与统一绑定 ==================== */
function bindAllEvents() {
  // 左侧导航切换
  document.querySelectorAll("[data-view]").forEach((btn) => {
    btn.addEventListener("click", () => switchView(btn.dataset.view, { moveFocus: true }));
  });

  // 全局跳转、复制与动态列表操作委托
  document.addEventListener("click", (e) => {
    const gotoBtn = e.target.closest("[data-goto-view]");
    if (gotoBtn) {
      switchView(gotoBtn.dataset.gotoView, { moveFocus: true });
      return;
    }

    const copyBtn = e.target.closest("[data-copy-target]");
    if (copyBtn) {
      copyTextById(copyBtn.dataset.copyTarget);
      return;
    }

    const actionEl = e.target.closest("[data-action]");
    if (!actionEl) return;
    const act = actionEl.dataset.action;
    if (act === "inspect") {
      inspectAsset(actionEl.dataset.assetId, actionEl.dataset.semver);
    } else if (act === "diff") {
      openDiff(actionEl.dataset.assetId);
    } else if (act === "sample") {
      prefillSample(actionEl.dataset.assetId, actionEl.dataset.semver);
    } else if (act === "set-status") {
      setStatus(actionEl.dataset.assetId, actionEl.dataset.semver, actionEl.dataset.status);
    } else if (act === "remove-scene-obj") {
      const idx = parseInt(actionEl.dataset.index, 10);
      if (!Number.isNaN(idx)) {
        state.sceneObjects.splice(idx, 1);
        renderSceneObjectsTable();
      }
    }
  });

  // 缩略图加载失败自动切换备用视角图
  document.addEventListener(
    "error",
    (e) => {
      const img = e.target;
      if (img instanceof HTMLImageElement && img.dataset.fallbackSrc && img.src !== img.dataset.fallbackSrc) {
        const fb = img.dataset.fallbackSrc;
        delete img.dataset.fallbackSrc;
        img.src = fb;
      }
    },
    true
  );

  // 顶栏按钮与任务抽屉
  document.getElementById("jobs-pill-btn")?.addEventListener("click", () => toggleJobDrawer(true));
  document.getElementById("btn-ov-open-jobs")?.addEventListener("click", () => toggleJobDrawer(true));
  document.getElementById("btn-refresh-all")?.addEventListener("click", () => refreshAllData());

  // 步骤 1: 生产表单与诊断工具
  document.getElementById("run-preset-select")?.addEventListener("change", applyPresetInput);
  ["run-input-path", "run-asset-id", "run-version", "run-faces"].forEach((id) => {
    const el = document.getElementById(id);
    el?.addEventListener("input", () => {
      el.removeAttribute("aria-invalid");
      updateRunCliPreview();
    });
  });
  ["run-category", "run-material", "run-crop-ground", "run-skip-render", "run-ingest", "run-publish"].forEach((id) => {
    document.getElementById(id)?.addEventListener("change", updateRunCliPreview);
  });
  document.getElementById("form-pipeline-run")?.addEventListener("submit", submitPipelineRun);
  document.getElementById("btn-quick-sniff")?.addEventListener("click", quickSniffFromRunForm);
  document.getElementById("form-tool-sniff")?.addEventListener("submit", runToolSniff);
  document.getElementById("form-tool-doctor")?.addEventListener("submit", runToolDoctor);
  document.getElementById("btn-tool-validate")?.addEventListener("click", runToolValidate);
  document.getElementById("form-tool-wh-ingest")?.addEventListener("submit", runToolWarehouseIngest);

  // 步骤 2: 批量产线
  document.getElementById("form-batch-run")?.addEventListener("submit", submitBatchRun);

  // 步骤 3: 资产总仓筛选与视图切换
  document.getElementById("wh-mode-cards")?.addEventListener("click", () => setWarehouseLayout("cards"));
  document.getElementById("wh-mode-table")?.addEventListener("click", () => setWarehouseLayout("table"));
  document.getElementById("form-asset-filter")?.addEventListener("submit", loadAssets);
  document.getElementById("btn-reset-filters")?.addEventListener("click", resetAssetFilters);
  ["f-category", "f-grade", "f-articulated"].forEach((id) => {
    document.getElementById(id)?.addEventListener("change", () => loadAssets());
  });

  // 步骤 4: 三维检视与五维报告
  document.getElementById("q-asset-select")?.addEventListener("change", () => onInspectorAssetChanged(null, true));
  document.getElementById("q-semver-select")?.addEventListener("change", () => loadQualityDetail());
  document.getElementById("btn-refresh-inspector")?.addEventListener("click", () => loadQualityDetail());
  document.getElementById("btn-inspector-to-diff")?.addEventListener("click", () => {
    if (state.currentDetail) openDiff(state.currentDetail.assetId);
    else switchView("diff", { moveFocus: true });
  });
  document.getElementById("btn-inspector-to-slice")?.addEventListener("click", () => {
    if (state.currentDetail) prefillSample(state.currentDetail.assetId, state.currentDetail.semver);
    else switchView("samples", { moveFocus: true });
  });

  // 步骤 5: 版本演进与 Diff
  document.getElementById("d-asset-select")?.addEventListener("change", () => loadVersions());
  document.getElementById("form-diff")?.addEventListener("submit", runDiff);
  document.getElementById("btn-refresh-versions")?.addEventListener("click", () => loadVersions());

  // 步骤 6: 语义场景组装
  document.getElementById("btn-add-scene-obj")?.addEventListener("click", addSceneObjectRow);
  document.getElementById("form-scene-assemble")?.addEventListener("submit", submitAssembleScene);

  // 步骤 7: 定制切片与台账
  document.getElementById("profile-cards-box")?.addEventListener("change", (e) => {
    if (e.target.name === "profile_id") {
      state.selectedProfileId = e.target.value;
      document.querySelectorAll("#profile-cards-box .profile-card").forEach((lbl) => {
        const radio = lbl.querySelector('input[type="radio"]');
        lbl.classList.toggle("selected", Boolean(radio && radio.checked));
      });
      updateSampleCliPreview();
    }
  });
  document.getElementById("s-asset-select")?.addEventListener("change", () => onSampleAssetChanged());
  document.getElementById("s-semver-select")?.addEventListener("change", updateSampleCliPreview);
  document.getElementById("s-sample-type")?.addEventListener("change", updateSampleCliPreview);
  document.getElementById("s-client")?.addEventListener("input", updateSampleCliPreview);
  document.getElementById("s-purpose")?.addEventListener("input", updateSampleCliPreview);
  document.getElementById("form-export-sample")?.addEventListener("submit", exportSample);
  document.getElementById("form-delivery-search")?.addEventListener("submit", loadDeliveries);
  document.getElementById("hb-asset-select")?.addEventListener("change", () => onHarborAssetChanged());
  ["hb-semver-select", "hb-archetype", "hb-difficulty", "hb-reward-mode", "hb-exclusivity", "hb-with-traj"].forEach((id) => {
    document.getElementById(id)?.addEventListener("change", updateHarborCliPreview);
  });
  document.getElementById("hb-client")?.addEventListener("input", updateHarborCliPreview);
  document.getElementById("form-export-harbor")?.addEventListener("submit", exportHarborTask);
  document.getElementById("form-ingest-harbor")?.addEventListener("submit", ingestHarborRuns);
}

/* ==================== 统一刷新与后台常驻同步 ==================== */
async function refreshAllData() {
  await Promise.all([loadAssets(), loadProfiles(), loadWorkspaceInputs(), loadOverview(), loadDeliveries()]);
}

window.addEventListener("DOMContentLoaded", async () => {
  setupTablists();
  setupJobDrawer();
  setupDropzone();
  bindAllEvents();
  await refreshAllData();
  ensureJobPolling();

  setInterval(() => {
    if (document.visibilityState === "visible") {
      if (state.currentView === "overview") loadOverview();
      else if (state.currentView === "warehouse") loadAssets();
    }
  }, 12000);
});
