(() => {
  "use strict";

  const csrfMeta = document.querySelector('meta[name="csrf-token"]');
  const csrfToken = csrfMeta ? csrfMeta.content : "";
  const toastEl = document.getElementById("toast");
  let toastTimer = null;
  const fsPicker = document.getElementById("fs-picker");
  const pickerState = {
    mode: "dir",
    targetInput: null,
    onFile: null,
    path: "",
    parent: null,
  };
  const cloudState = {
    path: "",
    parent: null,
    selected: new Set(),
    requestSeq: 0,
    loading: false,
  };

  function showToast(message, isError = false) {
    if (!toastEl) return;
    toastEl.textContent = message;
    toastEl.classList.toggle("error", Boolean(isError));
    toastEl.classList.add("show");
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => {
      toastEl.classList.remove("show");
    }, 3600);
  }

  async function api(path, options = {}) {
    const { timeoutMs = 120000, ...fetchOptions } = options;
    const headers = new Headers(fetchOptions.headers || {});
    headers.set("Accept", "application/json");
    headers.set("X-CSRF-Token", csrfToken);
    if (fetchOptions.body && !(fetchOptions.body instanceof FormData) && !headers.has("Content-Type")) {
      headers.set("Content-Type", "application/json");
    }
    const controller = new AbortController();
    const timer = window.setTimeout(() => controller.abort(), timeoutMs);
    let response;
    try {
      response = await fetch(path, {
        ...fetchOptions,
        headers,
        credentials: "same-origin",
        signal: controller.signal,
      });
    } catch (error) {
      if (error.name === "AbortError") {
        throw new Error("请求超时，请刷新后重试");
      }
      throw error;
    } finally {
      window.clearTimeout(timer);
    }
    let payload = null;
    try {
      payload = await response.json();
    } catch (_error) {
      payload = null;
    }
    if (response.status === 401) {
      window.location.href = "/login";
      throw new Error("登录已失效");
    }
    if (!response.ok || (payload && payload.ok === false)) {
      throw new Error((payload && payload.error) || `请求失败（HTTP ${response.status}）`);
    }
    if (payload && Object.prototype.hasOwnProperty.call(payload, "data")) {
      return payload.data;
    }
    return payload;
  }

  function setText(id, value) {
    const element = document.getElementById(id);
    if (element) element.textContent = value;
  }

  function formatBytes(value) {
    const number = Number(value || 0);
    const units = ["B", "KB", "MB", "GB", "TB"];
    let size = number;
    let index = 0;
    while (size >= 1024 && index < units.length - 1) {
      size /= 1024;
      index += 1;
    }
    return `${size.toFixed(index === 0 ? 0 : 1)} ${units[index]}`;
  }

  function formatTime(value) {
    if (!value) return "-";
    const date = new Date(Number(value) * 1000);
    if (Number.isNaN(date.getTime())) return "-";
    return new Intl.DateTimeFormat("zh-CN", {
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      hour12: false,
    }).format(date);
  }

  function statusLabel(status) {
    return {
      queued: "队列中",
      downloading: "下载中",
      processing: "处理中",
      success: "成功",
      failed: "失败",
      skipped: "跳过",
      pending: "待处理",
    }[status] || status || "未知";
  }

  function statusClass(status) {
    return {
      queued: "badge-muted",
      processing: "badge-blue",
      success: "badge-green",
      failed: "badge-red",
      skipped: "badge-muted",
      pending: "badge-orange",
    }[status] || "badge-muted";
  }

  function stageLabel(stage) {
    return {
      queued: "等待中",
      starting: "准备",
      extracting: "抽音频",
      asr: "识别",
      resegmenting: "断句",
      translating: "翻译",
      writing: "写字幕",
      deleting: "删源",
      done: "完成",
      failed: "失败",
    }[stage] || stage || "-";
  }

  function stageProgress(stage) {
    return {
      queued: 2,
      starting: 5,
      extracting: 16,
      asr: 45,
      resegmenting: 58,
      translating: 72,
      writing: 90,
      deleting: 96,
      done: 100,
      failed: 100,
    }[stage] || 5;
  }

  function makeElement(tag, className, text) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== undefined) element.textContent = text;
    return element;
  }

  function setGlobalStatus(text, tone) {
    const pill = document.getElementById("global-status");
    if (!pill) return;
    pill.className = `status-pill ${tone}`;
    setText("global-status-text", text);
  }

  function renderFsPicker(data) {
    if (!fsPicker) return;
    pickerState.path = data.path || "";
    pickerState.parent = data.parent || null;
    setText("fs-picker-title", pickerState.mode === "video" ? "选择视频文件" : "选择目录");
    setText("fs-picker-path", data.path || "根目录");
    setText(
      "fs-picker-hint",
      pickerState.mode === "video"
        ? "只显示当前监听目录内的视频；换目录请先修改监听目录。"
        : "选择当前目录，或进入子目录后选择。"
    );
    const upButton = document.getElementById("fs-picker-up");
    if (upButton) upButton.disabled = !data.parent;
    const selectButton = document.getElementById("fs-picker-select");
    if (selectButton) {
      selectButton.disabled = pickerState.mode !== "dir" || !data.path;
      selectButton.classList.toggle("hidden", pickerState.mode !== "dir");
    }

    const list = document.getElementById("fs-picker-list");
    if (!list) return;
    list.replaceChildren();
    if (!Array.isArray(data.entries) || data.entries.length === 0) {
      list.appendChild(makeElement("div", "fs-empty", "这个目录里没有可选项"));
      return;
    }
    for (const entry of data.entries) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = `fs-row${entry.type === "dir" ? " is-dir" : ""}`;
      const name = makeElement(
        "span",
        "fs-name",
        `${entry.type === "dir" ? "📁 " : "🎞 "}${entry.name}`
      );
      const meta = makeElement(
        "span",
        "fs-meta",
        entry.type === "file" ? formatBytes(entry.size) : "目录"
      );
      button.append(name, meta);
      button.addEventListener("click", () => {
        if (entry.type === "dir") {
          fsNavigate(entry.path);
        } else {
          selectPickerFile(entry.path);
        }
      });
      list.appendChild(button);
    }
  }

  async function fsNavigate(path) {
    try {
      const query = new URLSearchParams({ mode: pickerState.mode });
      if (path) query.set("path", path);
      const data = await api(`/api/fs?${query.toString()}`);
      renderFsPicker(data);
    } catch (error) {
      showToast(error.message, true);
    }
  }

  function openFsPicker(mode, targetInput, onFile = null, initialPath = "") {
    if (!fsPicker) return;
    pickerState.mode = mode;
    pickerState.targetInput = targetInput;
    pickerState.onFile = onFile;
    fsPicker.showModal();
    fsNavigate(initialPath || (targetInput ? targetInput.value.trim() : ""));
  }

  function closeFsPicker() {
    if (fsPicker && fsPicker.open) fsPicker.close();
  }

  function selectPickerDirectory() {
    if (pickerState.mode !== "dir" || !pickerState.path || !pickerState.targetInput) return;
    pickerState.targetInput.value = pickerState.path;
    pickerState.targetInput.dispatchEvent(new Event("input", { bubbles: true }));
    closeFsPicker();
    showToast("目录已填入，保存设置后生效");
  }

  async function selectPickerFile(path) {
    closeFsPicker();
    if (pickerState.onFile) {
      await pickerState.onFile(path);
    }
  }

  function wireFilePicker() {
    if (!fsPicker) return;
    document.querySelectorAll("[data-picker-target]").forEach((button) => {
      button.addEventListener("click", () => {
        const target = document.getElementById(button.dataset.pickerTarget);
        openFsPicker(button.dataset.pickerMode || "dir", target);
      });
    });
    document.getElementById("fs-picker-close")?.addEventListener("click", closeFsPicker);
    document.getElementById("fs-picker-cancel")?.addEventListener("click", closeFsPicker);
    document.getElementById("fs-picker-up")?.addEventListener("click", () => {
      if (pickerState.parent) fsNavigate(pickerState.parent);
    });
    document.getElementById("fs-picker-select")?.addEventListener("click", selectPickerDirectory);
    fsPicker.addEventListener("click", (event) => {
      if (event.target === fsPicker) closeFsPicker();
    });

    const pickFileButton = document.getElementById("btn-pick-file");
    const dashboard = document.getElementById("dashboard");
    if (pickFileButton && dashboard) {
      pickFileButton.addEventListener("click", () => {
        openFsPicker(
          "video",
          null,
          async (path) => {
            try {
              await api("/api/process", {
                method: "POST",
                body: JSON.stringify({ path }),
              });
              showToast("已加入队列");
              await Promise.all([refreshStatus(), loadJobs()]);
            } catch (error) {
              showToast(error.message, true);
            }
          },
          dashboard.dataset.watchDir || ""
        );
      });
    }
  }

  function cloudSelectedLabel() {
    const label = document.getElementById("cloud115-selected");
    const badge = document.getElementById("cloud115-selected-badge");
    const queueButton = document.getElementById("cloud115-queue");
    const count = cloudState.selected.size;
    if (label) {
      label.textContent = count ? `已选择 ${count} 个文件` : "未选择文件";
    }
    if (badge) {
      badge.textContent = `${count} 个已选`;
      badge.className = `badge ${count ? "badge-blue" : "badge-muted"}`;
    }
    if (queueButton) {
      queueButton.disabled = count === 0 || cloudState.loading;
    }
  }

  function renderCloudBreadcrumb(path) {
    const breadcrumb = document.getElementById("cloud115-breadcrumb");
    if (!breadcrumb) return;
    breadcrumb.replaceChildren();
    const rootButton = document.createElement("button");
    rootButton.type = "button";
    rootButton.className = `crumb${path ? "" : " is-current"}`;
    rootButton.textContent = "根目录";
    rootButton.addEventListener("click", () => loadCloud115(""));
    breadcrumb.appendChild(rootButton);
    if (!path) return;
    let cumulative = "";
    for (const part of path.split("/").filter(Boolean)) {
      cumulative = cumulative ? `${cumulative}/${part}` : part;
      breadcrumb.appendChild(makeElement("span", "crumb-sep", "/"));
      const button = document.createElement("button");
      button.type = "button";
      button.className = "crumb";
      button.textContent = part;
      button.addEventListener("click", () => loadCloud115(cumulative));
      breadcrumb.appendChild(button);
    }
  }

  async function loadCloud115(path = "") {
    const list = document.getElementById("cloud115-list");
    if (!list) return;
    const seq = ++cloudState.requestSeq;
    cloudState.loading = true;
    cloudSelectedLabel();
    list.setAttribute("aria-busy", "true");
    const loading = document.createElement("div");
    loading.className = "fs-empty loading-state";
    loading.appendChild(makeElement("span", "spinner"));
    loading.appendChild(document.createTextNode(" 加载目录..."));
    list.replaceChildren(loading);
    try {
      const query = new URLSearchParams();
      if (path) query.set("path", path);
      const data = await api(`/api/115/list?${query.toString()}`, { timeoutMs: 30000 });
      if (seq !== cloudState.requestSeq) return;
      cloudState.path = data.path || "";
      cloudState.parent = data.parent === undefined ? null : data.parent;
      setText("cloud115-root-label", data.root || "未配置");
      renderCloudBreadcrumb(cloudState.path);
      const upButton = document.getElementById("cloud115-up");
      if (upButton) {
        upButton.disabled = cloudState.parent === null;
        upButton.classList.toggle("hidden", cloudState.parent === null);
      }
      list.replaceChildren();
      if (!Array.isArray(data.entries) || data.entries.length === 0) {
        list.appendChild(makeElement("div", "fs-empty", "这个目录里没有目录或视频文件"));
        return;
      }
      for (const entry of data.entries) {
        if (entry.type === "dir") {
          const button = document.createElement("button");
          button.type = "button";
          button.className = "fs-row is-dir";
          button.append(
            makeElement("span", "fs-name", `📁 ${entry.name}`),
            makeElement("span", "fs-meta", "目录")
          );
          button.addEventListener("click", () => loadCloud115(entry.path));
          list.appendChild(button);
          continue;
        }
        const row = document.createElement("label");
        row.className = "fs-row";
        const checkbox = document.createElement("input");
        checkbox.type = "checkbox";
        checkbox.checked = cloudState.selected.has(entry.path);
        checkbox.addEventListener("change", () => {
          if (checkbox.checked) cloudState.selected.add(entry.path);
          else cloudState.selected.delete(entry.path);
          cloudSelectedLabel();
        });
        const name = makeElement("span", "fs-name", `🎞 ${entry.name}`);
        const meta = makeElement("span", "fs-meta", formatBytes(entry.size));
        const left = document.createElement("span");
        left.className = "fs-name";
        left.append(checkbox, name);
        row.append(left, meta);
        list.appendChild(row);
      }
    } catch (error) {
      if (seq !== cloudState.requestSeq) return;
      list.replaceChildren(makeElement("div", "fs-empty", error.message));
      showToast(error.message, true);
    } finally {
      if (seq === cloudState.requestSeq) {
        cloudState.loading = false;
        list.removeAttribute("aria-busy");
        cloudSelectedLabel();
      }
    }
  }

  async function loadCloud115Jobs() {
    const body = document.getElementById("cloud115-jobs");
    if (!body) return;
    try {
      const jobs = await api("/api/115/status");
      body.replaceChildren();
      if (!Array.isArray(jobs) || jobs.length === 0) {
        const row = document.createElement("tr");
        const cell = makeElement("td", "empty", "暂无下载任务");
        cell.colSpan = 4;
        row.appendChild(cell);
        body.appendChild(row);
        return;
      }
      for (const job of jobs) {
        const row = document.createElement("tr");
        const file = makeElement("span", "file-name", job.filename);
        file.title = job.source || "";
        const fileCell = document.createElement("td");
        fileCell.appendChild(file);
        const sizeCell = makeElement("td", "tabular-nums", formatBytes(job.size));
        const stateCell = document.createElement("td");
        const stateClass = {
          queued: "badge-muted",
          downloading: "badge-blue",
          success: "badge-green",
          failed: "badge-red",
        }[job.status] || "badge-muted";
        stateCell.appendChild(makeElement("span", `badge ${stateClass}`, statusLabel(job.status)));
        const detailCell = makeElement("td", "", job.error || job.detail || "-");
        row.append(fileCell, sizeCell, stateCell, detailCell);
        body.appendChild(row);
      }
    } catch (error) {
      showToast(error.message, true);
    }
  }

  function wireCloud115() {
    if (!document.getElementById("cloud115-page")) return;
    const page = document.getElementById("cloud115-page");
    const root = page.dataset.root || "";
    if (!root) return;
    cloudSelectedLabel();
    loadCloud115("");
    loadCloud115Jobs();
    document.getElementById("cloud115-refresh")?.addEventListener("click", () => loadCloud115(cloudState.path));
    document.getElementById("cloud115-up")?.addEventListener("click", () => {
      if (cloudState.parent === null) return;
      loadCloud115(cloudState.parent);
    });
    document.getElementById("cloud115-queue")?.addEventListener("click", async () => {
      if (cloudState.selected.size === 0) {
        showToast("请先选择文件", true);
        return;
      }
      const button = document.getElementById("cloud115-queue");
      button.disabled = true;
      try {
        await api("/api/115/queue", {
          method: "POST",
          body: JSON.stringify({ paths: [...cloudState.selected] }),
        });
        cloudState.selected.clear();
        cloudSelectedLabel();
        showToast("已加入下载队列");
        await loadCloud115Jobs();
      } catch (error) {
        showToast(error.message, true);
      } finally {
        button.disabled = false;
      }
    });
    window.setInterval(loadCloud115Jobs, 4000);
  }

  function updateCurrentJob(job) {
    const card = document.getElementById("current-job");
    if (!card) return;
    if (!job) {
      card.classList.add("hidden");
      return;
    }
    card.classList.remove("hidden");
    setText("current-job-name", job.filename || job.path || "-");
    setText("current-job-stage", stageLabel(job.stage));
    setText("current-job-detail", job.detail || "处理中");
    const progress = document.getElementById("current-job-progress");
    if (progress) progress.value = stageProgress(job.stage);
  }

  function renderCounts(counts) {
    setText("stat-queued", counts.queued || 0);
    setText("stat-processing", counts.processing || 0);
    setText("stat-success", counts.success || 0);
    setText("stat-failed", counts.failed || 0);
  }

  async function refreshStatus() {
    if (!document.getElementById("dashboard")) return;
    try {
      const status = await api("/api/status");
      renderCounts(status.counts || {});
      updateCurrentJob(status.current_job);
      const configError = document.getElementById("config-error");
      if (configError) {
        if (status.config_error) {
          configError.textContent = `配置未生效：${status.config_error}`;
          configError.classList.remove("hidden");
        } else {
          configError.classList.add("hidden");
        }
      }
      const pauseButton = document.getElementById("btn-pause");
      const resumeButton = document.getElementById("btn-resume");
      if (pauseButton && resumeButton) {
        pauseButton.classList.toggle("hidden", Boolean(status.paused));
        resumeButton.classList.toggle("hidden", !status.paused);
      }
      if (!status.running) {
        setGlobalStatus("服务未运行", "status-bad");
      } else if (status.paused) {
        setGlobalStatus("已暂停", "status-warn");
      } else if (status.current_job) {
        setGlobalStatus("正在处理", "status-good");
      } else {
        setGlobalStatus("监听中", "status-good");
      }
    } catch (error) {
      setGlobalStatus("连接失败", "status-bad");
    }
  }

  function renderJobs(jobs) {
    const body = document.getElementById("jobs-body");
    if (!body) return;
    body.replaceChildren();
    if (!Array.isArray(jobs) || jobs.length === 0) {
      const row = document.createElement("tr");
      const cell = makeElement("td", "empty", "暂无任务");
      cell.colSpan = 4;
      row.appendChild(cell);
      body.appendChild(row);
      return;
    }
    for (const job of jobs) {
      const row = document.createElement("tr");

      const fileCell = document.createElement("td");
      const file = makeElement("span", "file-name", job.filename || job.path);
      file.title = job.path || "";
      fileCell.appendChild(file);

      const statusCell = document.createElement("td");
      statusCell.appendChild(
        makeElement("span", `badge ${statusClass(job.status)}`, statusLabel(job.status))
      );

      const failureText =
        job.status === "failed" && job.error
          ? job.error.replace(/^[A-Za-z]+Error:\s*/, "").trim()
          : "";
      const stageText = failureText
        ? failureText.length > 54
          ? `${failureText.slice(0, 54)}…`
          : failureText
        : stageLabel(job.stage);
      const stageCell = makeElement("td", "", stageText);
      if (failureText) stageCell.title = failureText;
      const timeCell = makeElement("td", "", formatTime(job.finished_at || job.started_at || job.created_at));

      row.append(fileCell, statusCell, stageCell, timeCell);
      body.appendChild(row);
    }
  }

  async function loadJobs() {
    if (!document.getElementById("jobs-body")) return;
    try {
      renderJobs(await api("/api/jobs?limit=100"));
    } catch (error) {
      showToast(error.message, true);
    }
  }

  async function loadFiles() {
    const body = document.getElementById("files-body");
    if (!body) return;
    try {
      const files = await api("/api/files");
      body.replaceChildren();
      if (!Array.isArray(files) || files.length === 0) {
        const row = document.createElement("tr");
        const cell = makeElement("td", "empty", "暂无视频文件");
        cell.colSpan = 4;
        row.appendChild(cell);
        body.appendChild(row);
        return;
      }
      for (const file of files) {
        const row = document.createElement("tr");
        const nameCell = document.createElement("td");
        const name = makeElement("span", "file-name", file.name || file.path);
        name.title = file.path || "";
        nameCell.appendChild(name);

        const sizeCell = makeElement("td", "tabular-nums", formatBytes(file.size));
        const stateCell = document.createElement("td");
        stateCell.appendChild(
          makeElement("span", `badge ${statusClass(file.status)}`, statusLabel(file.status))
        );
        const actionCell = document.createElement("td");
        const button = makeElement("button", "btn btn-ghost btn-sm", "处理");
        button.type = "button";
        button.dataset.processPath = file.path;
        actionCell.appendChild(button);
        row.append(nameCell, sizeCell, stateCell, actionCell);
        body.appendChild(row);
      }
    } catch (error) {
      showToast(error.message, true);
    }
  }

  async function loadLogs() {
    const logsEl = document.getElementById("logs");
    if (!logsEl) return;
    try {
      const entries = await api("/api/logs?limit=200");
      const nearBottom =
        logsEl.scrollTop + logsEl.clientHeight >= logsEl.scrollHeight - 48;
      logsEl.textContent = entries.length
        ? entries
            .map((entry) => `[${formatTime(entry.time)}] ${entry.level.padEnd(7)} ${entry.message}`)
            .join("\n")
        : "暂无日志";
      if (nearBottom) logsEl.scrollTop = logsEl.scrollHeight;
    } catch (error) {
      showToast(error.message, true);
    }
  }

  function wireDashboard() {
    if (!document.getElementById("dashboard")) return;

    const scanButton = document.getElementById("btn-scan");
    const pauseButton = document.getElementById("btn-pause");
    const resumeButton = document.getElementById("btn-resume");
    const refreshLogs = document.getElementById("btn-refresh-logs");
    const filesBody = document.getElementById("files-body");

    scanButton?.addEventListener("click", async () => {
      scanButton.disabled = true;
      try {
        await api("/api/scan", { method: "POST" });
        showToast("已触发扫描");
        await refreshStatus();
      } catch (error) {
        showToast(error.message, true);
      } finally {
        scanButton.disabled = false;
      }
    });

    pauseButton?.addEventListener("click", async () => {
      try {
        await api("/api/pause", { method: "POST" });
        showToast("已暂停，当前任务会继续完成");
        await refreshStatus();
      } catch (error) {
        showToast(error.message, true);
      }
    });

    resumeButton?.addEventListener("click", async () => {
      try {
        await api("/api/resume", { method: "POST" });
        showToast("已继续");
        await refreshStatus();
      } catch (error) {
        showToast(error.message, true);
      }
    });

    refreshLogs?.addEventListener("click", loadLogs);
    filesBody?.addEventListener("click", async (event) => {
      const button = event.target.closest("[data-process-path]");
      if (!button) return;
      button.disabled = true;
      try {
        await api("/api/process", {
          method: "POST",
          body: JSON.stringify({ path: button.dataset.processPath }),
        });
        showToast("已加入队列");
        await Promise.all([refreshStatus(), loadJobs()]);
      } catch (error) {
        showToast(error.message, true);
      } finally {
        button.disabled = false;
      }
    });

    refreshStatus();
    loadJobs();
    loadFiles();
    loadLogs();
    window.setInterval(refreshStatus, 3000);
    window.setInterval(loadJobs, 5000);
    window.setInterval(loadFiles, 9000);
    window.setInterval(loadLogs, 5000);
  }

  function collectSettings(form) {
    const payload = {};
    for (const field of form.elements) {
      if (!field.name || field.name === "_csrf") continue;
      if (field.type === "checkbox") {
        payload[field.name] = field.checked;
      } else {
        payload[field.name] = field.value;
      }
    }
    return payload;
  }

  function wireSettings() {
    const form = document.getElementById("settings-form");
    if (!form) return;
    const message = document.getElementById("settings-message");
    const llmButton = document.getElementById("btn-test-llm");
    const fallbackButton = document.getElementById("btn-test-llm-fallback");
    const asrButton = document.getElementById("btn-test-asr");

    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const submitButton = form.querySelector('button[type="submit"]');
      if (submitButton) submitButton.disabled = true;
      if (message) message.textContent = "正在保存...";
      try {
        await api("/api/settings", {
          method: "POST",
          body: JSON.stringify(collectSettings(form)),
        });
        if (message) message.textContent = "已保存，新配置将在当前任务完成后生效。";
        showToast("设置已保存");
        window.setTimeout(() => window.location.reload(), 700);
      } catch (error) {
        if (message) message.textContent = error.message;
        showToast(error.message, true);
      } finally {
        if (submitButton) submitButton.disabled = false;
      }
    });

    async function runLlmTest(button, label, endpoint) {
      if (!button) return;
      button.disabled = true;
      if (message) message.textContent = `正在测试${label}...`;
      try {
        const result = await api(endpoint, { method: "POST" });
        const model = result.model ? `（${result.model}）` : "";
        const disabledNote = result.enabled === false ? "；自动切换当前未启用" : "";
        if (message) {
          message.textContent = `${label}可用${model}：${result.message || "OK"}${disabledNote}`;
        }
        showToast(`${label}测试通过`);
      } catch (error) {
        if (message) message.textContent = error.message;
        showToast(error.message, true);
      } finally {
        button.disabled = false;
      }
    }

    llmButton?.addEventListener("click", () => {
      runLlmTest(llmButton, "主 LLM", "/api/test/llm");
    });

    fallbackButton?.addEventListener("click", () => {
      runLlmTest(fallbackButton, "备用 LLM", "/api/test/llm/fallback");
    });

    asrButton?.addEventListener("click", async () => {
      asrButton.disabled = true;
      if (message) message.textContent = "正在测试 ASR...";
      try {
        const result = await api("/api/test/asr", { method: "POST" });
        if (message) message.textContent = result.message || "ASR 接口可用";
        if (result.supported === false) {
          showToast("ASR 可访问，但不支持时间戳", true);
        } else {
          showToast("ASR 测试通过");
        }
      } catch (error) {
        if (message) message.textContent = error.message;
        showToast(error.message, true);
      } finally {
        asrButton.disabled = false;
      }
    });
  }

  async function refreshGlobal() {
    if (!document.getElementById("global-status")) return;
    if (document.getElementById("dashboard")) return;
    try {
      const status = await api("/api/status");
      if (!status.running) setGlobalStatus("服务未运行", "status-bad");
      else if (status.paused) setGlobalStatus("已暂停", "status-warn");
      else setGlobalStatus("监听中", "status-good");
    } catch (error) {
      setGlobalStatus("连接失败", "status-bad");
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    wireFilePicker();
    wireCloud115();
    wireDashboard();
    wireSettings();
    refreshGlobal();
    window.setInterval(refreshGlobal, 8000);
  });
})();
