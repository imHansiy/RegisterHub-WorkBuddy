const state = {
  data: null,
  selectedJobId: null,
  showPasswords: new Set(),
  exportBusy: new Set(),
  exportDone: {},
  previewEntries: [],
  previewSeed: null,
  previewTimer: null,
  proxyPrefilled: false,
  timer: null,
};

const $ = (id) => document.getElementById(id);

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

function fmtTime(value) {
  if (!value) return "--";
  return String(value).slice(0, 19);
}

function toast(message, type = "ok") {
  const el = $("toast");
  el.textContent = message;
  el.className = `toast show ${type}`;
  clearTimeout(el._timer);
  el._timer = setTimeout(() => { el.className = "toast"; }, 3200);
}

async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

async function refreshState() {
  try {
    state.data = await api("/api/state");
    $("connectionText").textContent = "本地引擎已连接";
    const defaultProxy = state.data?.settings?.proxy;
    if (!state.proxyPrefilled && defaultProxy && (defaultProxy.server || defaultProxy.host)) {
      $("proxyEnabled").checked = true;
      if (defaultProxy.server) {
        $("proxyServer").value = defaultProxy.server;
      } else if (defaultProxy.host) {
        $("proxyServer").value = `${defaultProxy.host}:${defaultProxy.port || ""}:${defaultProxy.username || ""}:${defaultProxy.password || ""}`;
      }
      $("proxyFields").hidden = false;
      state.proxyPrefilled = true;
    }
    render();
  } catch (err) {
    $("connectionText").textContent = "连接断开";
  }
}

function isDomestic() {
  return $("provider").value === "workbuddy";
}

function renderPhonePreview() {
  const box = $("phonePreview");
  const lines = ($("phoneInput").value || "").split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
  if (!lines.length) {
    box.innerHTML = "输入手机号后显示预览";
    return;
  }
  box.innerHTML = lines.map((line) => {
    const parts = line.split("|");
    const phone = (parts[0] || "").trim();
    const code = (parts.slice(1).join("|") || "").trim();
    const display = phone.startsWith("+") ? phone : (/^\d{8}$/.test(phone) ? `+852${phone}` : phone);
    return `
      <div class="preview-entry">
        <div class="preview-base">${escapeHtml(display)}</div>
        <div class="preview-code">${code ? `取码：${escapeHtml(code.slice(0, 76))}${code.length > 76 ? "…" : ""}` : "取码：未填写"}</div>
      </div>`;
  }).join("");
}

function renderEmailPreview() {
  const box = $("emailPreview");
  if (!state.previewEntries.length) {
    box.innerHTML = "输入邮箱后显示预览";
    return;
  }
  box.innerHTML = state.previewEntries.map((entry) => {
    const aliases = entry.aliases || [];
    const shown = aliases.slice(0, 12).map((alias, idx) => (
      `<div class="preview-alias ${idx === 0 && alias === entry.email ? "original" : ""}">${escapeHtml(alias)}</div>`
    )).join("");
    const more = aliases.length > 12 ? `<div class="preview-more">… 另 ${aliases.length - 12} 个</div>` : "";
    return `
      <div class="preview-entry">
        <div class="preview-base">${escapeHtml(entry.email)}</div>
        <div class="preview-code">${entry.code_url ? `取码：${escapeHtml(entry.code_url.slice(0, 72))}${entry.code_url.length > 72 ? "…" : ""}` : "取码：使用全局/默认地址"}</div>
        <div class="preview-aliases">${shown}${more}</div>
      </div>`;
  }).join("");
}

function schedulePreview() {
  clearTimeout(state.previewTimer);
  if (isDomestic()) {
    renderPhonePreview();
    return;
  }
  state.previewSeed = null;
  state.previewTimer = setTimeout(requestPreview, 250);
}

async function requestPreview() {
  if (isDomestic()) {
    renderPhonePreview();
    return;
  }
  const emailText = ($("emailInput").value || "").trim();
  if (!emailText) {
    state.previewEntries = [];
    state.previewSeed = null;
    renderEmailPreview();
    return;
  }
  try {
    const data = await api("/api/preview", {
      method: "POST",
      body: JSON.stringify({
        email_text: emailText,
        split_count: Number($("splitCount").value || 0),
        split_suffix: $("splitSuffix").value.trim(),
        include_original: $("includeOriginal").checked,
        split_seed: state.previewSeed,
      }),
    });
    state.previewSeed = data.seed;
    state.previewEntries = data.entries || [];
    renderEmailPreview();
  } catch (err) {
    state.previewEntries = [];
    state.previewSeed = null;
    renderEmailPreview();
  }
}

function render() {
  if (!state.data) return;
  const { stats, accounts, jobs } = state.data;

  $("statSuccess").textContent = stats.success || 0;
  $("statRunning").textContent = stats.running || 0;
  $("statFailed").textContent = stats.failed || 0;
  $("statTotal").textContent = stats.total || 0;
  $("miniAccounts").textContent = stats.success || 0;
  $("miniJobs").textContent = jobs.length || 0;

  renderJobs(jobs);
  renderJobFailures(jobs);
  renderAccounts(accounts);
  renderLogs(jobs);
}

function renderJobs(jobs) {
  const list = $("jobsList");
  if (!jobs.length) {
    list.innerHTML = `<div class="empty-state">暂无任务，右侧填写信息开始。</div>`;
    $("stopBtn").hidden = true;
    return;
  }
  if (!state.selectedJobId || !jobs.some((j) => j.id === state.selectedJobId)) {
    state.selectedJobId = jobs[0].id;
  }
  list.innerHTML = jobs.map((job) => {
    const active = job.id === state.selectedJobId ? "selected" : "";
    const counts = (job.accounts || []).reduce((acc, a) => {
      if (a.status === "success") acc.ok += 1;
      if (a.status === "failed") acc.fail += 1;
      return acc;
    }, { ok: 0, fail: 0 });
    const statusText = ({
      queued: "排队中", running: "执行中", stopping: "停止中",
      stopped: "已停止", completed: "已完成", failed: "已失败",
    })[job.status] || job.status;
    return `
      <div class="job-row ${active}" data-job-id="${escapeHtml(job.id)}">
        <div class="job-top">
          <div class="job-email">${escapeHtml(job.email)}</div>
          <div class="pill ${escapeHtml(job.status)}">${escapeHtml(statusText)}</div>
        </div>
        <div class="job-meta">
          ${job.provider === "workbuddy"
            ? `国内版 · 手机号 ${(job.phone_entries || []).length || 1} 个 · 成功 ${counts.ok} · 失败 ${counts.fail}`
            : `${job.email_entries && job.email_entries.length > 1 ? `${job.email_entries.length} 个邮箱 · ` : ""}分裂 ${job.split_count} · 后缀 ${escapeHtml(job.split_suffix || "+{rand}")} · ${job.include_original ? "含原始邮箱" : "不含原始邮箱"} · 成功 ${counts.ok} · 失败 ${counts.fail}`}
          ${job.proxy_server ? ` · 代理 ${escapeHtml(job.proxy_server)}` : ""} · ${escapeHtml(job.created_at || "")}
        </div>
      </div>`;
  }).join("");
  list.querySelectorAll(".job-row").forEach((row) => {
    row.addEventListener("click", () => {
      state.selectedJobId = row.dataset.jobId;
      render();
    });
  });
  const activeJob = jobs.find((j) => j.id === state.selectedJobId);
  $("stopBtn").hidden = !(activeJob && ["queued", "running", "stopping"].includes(activeJob.status));
}

function renderJobFailures(jobs) {
  const box = $("jobFailures");
  const job = jobs.find((j) => j.id === state.selectedJobId) || jobs[0];
  if (!job) {
    box.hidden = true;
    box.innerHTML = "";
    return;
  }
  const failures = (job.accounts || []).filter((a) => a.status === "failed");
  if (!failures.length) {
    box.hidden = true;
    box.innerHTML = "";
    return;
  }
  box.hidden = false;
  box.innerHTML = `
    <div class="failure-head"><span class="failure-title">最后卡点 / 失败截图</span><span class="job-meta">${failures.length} 条</span></div>
    ${failures.map((a) => {
      const shot = a.screenshot ? String(a.screenshot).split("/").pop() : "";
      const img = shot
        ? `<a class="failure-shot-link" href="/api/screenshots/${encodeURIComponent(shot)}" target="_blank"><img class="failure-shot" src="/api/screenshots/${encodeURIComponent(shot)}" alt="失败截图"></a>`
        : `<div class="failure-placeholder">无截图</div>`;
      return `
        <div class="failure-card">
          <div>
            <div class="failure-email">${escapeHtml(a.email || "-")}</div>
            <div class="failure-error">${escapeHtml(a.error || "注册未完成")}</div>
          </div>
          ${img}
        </div>`;
    }).join("")}`;
}

function renderAccounts(accounts) {
  const query = ($("accountSearch").value || "").trim().toLowerCase();
  const filtered = (accounts || []).filter((a) => {
    if (!query) return true;
    return [a.email, a.uid, a.nickname, a.x_username].some((v) => String(v || "").toLowerCase().includes(query));
  });
  const body = $("accountsBody");
  if (!filtered.length) {
    body.innerHTML = `<tr><td colspan="7"><div class="empty-state">${query ? "没有匹配账号" : "暂无成功账号"}</div></td></tr>`;
    return;
  }
  body.innerHTML = filtered.map((a) => {
    const uid = escapeHtml(a.uid || a.email);
    const password = a.password || a.x_password || "";
    const show = state.showPasswords.has(uid);
    const cn = a.account_type === "WorkBuddy CN";
    return `
      <tr>
        <td>
          <div class="account-email">${escapeHtml(a.email || "-")}</div>
          <div class="account-sub">${escapeHtml(a.nickname || a.x_username || "")}</div>
        </td>
        <td>
          <div class="password-cell">
            <span class="password-text" title="${escapeHtml(password)}">${show ? escapeHtml(password || "—") : "••••••••••"}</span>
            <button class="icon-btn" data-password-toggle="${uid}" title="显示/隐藏">${show ? "◉" : "◌"}</button>
            <button class="icon-btn" data-password-copy="${escapeHtml(password)}" title="复制密码">⧉</button>
          </div>
        </td>
        <td><span class="type-tag">${escapeHtml(a.account_type || "WorkBuddy AI")}</span></td>
        <td><span class="uid-text">${escapeHtml(a.uid || "—")}</span></td>
        <td><span class="${a.status === "success" ? "status-ok" : "status-fail"}">${a.status === "success" ? "成功" : escapeHtml(a.status || "—")}</span></td>
        <td>
          <button class="export-btn" data-export="${uid}" ${cn || (a.status && a.status !== "success") ? "disabled" : ""}>${cn ? "国内版无插件" : (state.exportDone[uid] ? "下载 .info ⬇" : (state.exportBusy.has(uid) ? "导出中…" : "导出凭据"))}</button>
        </td>
        <td class="right">
          <button class="login-btn" data-login="${uid}" ${a.status && a.status !== "success" ? "disabled" : ""}>一键登录 ↗</button>
        </td>
      </tr>`;
  }).join("");

  body.querySelectorAll("[data-login]").forEach((btn) => {
    btn.addEventListener("click", () => loginAccount(btn.dataset.login));
  });
  body.querySelectorAll("[data-export]").forEach((btn) => {
    btn.addEventListener("click", () => exportAccount(btn.dataset.export));
  });
  body.querySelectorAll("[data-password-toggle]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const key = btn.dataset.passwordToggle;
      if (state.showPasswords.has(key)) state.showPasswords.delete(key);
      else state.showPasswords.add(key);
      render();
    });
  });
  body.querySelectorAll("[data-password-copy]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(btn.dataset.passwordCopy || "");
        toast("密码已复制");
      } catch { toast("复制失败，请手动选择", "err"); }
    });
  });
}

function renderLogs(jobs) {
  const job = jobs.find((j) => j.id === state.selectedJobId) || jobs[0];
  const box = $("logConsole");
  if (!job) {
    box.innerHTML = `<div class="log-line muted"><span class="log-ts">--:--:--</span><span>等待任务...</span></div>`;
    $("logStatus").textContent = "IDLE";
    return;
  }
  $("logStatus").textContent = (job.status || "idle").toUpperCase();
  const logs = job.logs || [];
  if (!logs.length) {
    box.innerHTML = `<div class="log-line muted"><span class="log-ts">--:--:--</span><span>日志缓冲中...</span></div>`;
    return;
  }
  box.innerHTML = logs.map((line) => {
    let cls = "info";
    if (/失败|异常|error|failed/i.test(line.text)) cls = "err";
    else if (/成功|已创建|完成|saved/i.test(line.text)) cls = "ok";
    return `<div class="log-line"><span class="log-ts">${escapeHtml(line.ts)}</span><span class="${cls}">${escapeHtml(line.text)}</span></div>`;
  }).join("");
  box.scrollTop = box.scrollHeight;
}

function getProxyConfig() {
  if (!$("proxyEnabled").checked) return null;
  const server = $("proxyServer").value.trim();
  if (!server) throw new Error("请填写住宅代理地址");
  return { server };
}

async function testProxy() {
  const status = $("proxyStatus");
  let proxy;
  try {
    proxy = getProxyConfig();
    if (!proxy) throw new Error("请先勾选“使用住宅代理”并填写地址");
  } catch (err) {
    status.className = "proxy-status err";
    status.textContent = err.message;
    return;
  }
  status.className = "proxy-status";
  status.textContent = "测试中…";
  try {
    const data = await api("/api/proxy/test", { method: "POST", body: JSON.stringify({ proxy }) });
    const hosting = data.hosting === true ? "机房 IP（高风险）" : (data.hosting === false ? "住宅/非机房 IP" : "hosting 未知");
    const transport = data.protocol === "socks5" && String(data.browser_server || "").startsWith("http")
      ? " · 浏览器 HTTP 兼容"
      : "";
    status.className = `proxy-status ${data.hosting === true ? "warn" : "ok"}`;
    status.textContent = `${data.ip || "?"} · ${data.org || data.isp || "未知机构"} · ${hosting}${transport} · ${data.elapsed}s`;
    toast(data.hosting === true ? "代理生效，但这是机房 IP，X 会触发活体验证" : "代理已生效，出口为住宅/非机房 IP", data.hosting === true ? "err" : "ok");
  } catch (err) {
    status.className = "proxy-status err";
    status.textContent = err.message;
  }
}

async function startJob(event) {
  event.preventDefault();
  const provider = $("provider").value;
  const domestic = provider === "workbuddy";
  const emailText = ($("emailInput").value || "").trim();
  const phoneText = ($("phoneInput").value || "").trim();
  const splitCount = Math.max(0, Number($("splitCount").value || 0));
  if (domestic) {
    if (!phoneText) return toast("请输入手机号", "err");
    if (!/[0-9]{6,}/.test(phoneText)) return toast("手机号格式无效，应为 手机号|取码地址", "err");
  } else if (!emailText.includes("@")) {
    return toast("请输入有效邮箱", "err");
  }
  let proxy;
  try {
    proxy = getProxyConfig();
  } catch (err) {
    return toast(err.message, "err");
  }
  $("startBtn").disabled = true;
  $("startBtn").querySelector("span:nth-child(2)").textContent = "任务已提交";
  try {
    if (!domestic) {
      await requestPreview();
      if (!state.previewSeed) throw new Error("邮箱预览失败，请检查格式");
    }
    const payload = {
      provider,
      phone: "",
      proxy,
      email_text: domestic ? "" : emailText,
      phone_text: domestic ? phoneText : "",
      split_count: domestic ? 0 : splitCount,
      split_suffix: domestic ? "" : $("splitSuffix").value.trim(),
      include_original: domestic ? false : $("includeOriginal").checked,
      split_seed: domestic ? null : state.previewSeed,
    };
    const data = await api("/api/jobs", { method: "POST", body: JSON.stringify(payload) });
    state.selectedJobId = data.job.id;
    if (domestic) {
      toast(`任务已启动：${(data.job.phone_entries || []).length} 个手机号`);
    } else {
      const entries = (data.job.email_entries || []).length || 1;
      toast(`任务已启动：${entries} 个邮箱 / ${data.job.split_count} 个分裂别名`);
    }
    await refreshState();
  } catch (err) {
    toast(err.message, "err");
  } finally {
    $("startBtn").disabled = false;
    $("startBtn").querySelector("span:nth-child(2)").textContent = domestic ? "开始手机号注册" : "开始批量注册";
  }
}

async function stopJob() {
  const job = (state.data?.jobs || []).find((j) => j.id === state.selectedJobId);
  if (!job) return;
  try {
    await api(`/api/jobs/${encodeURIComponent(job.id)}/stop`, { method: "POST", body: "{}" });
    toast("已请求停止");
    refreshState();
  } catch (err) { toast(err.message, "err"); }
}

async function exportAccount(uid) {
  const done = state.exportDone[uid];
  if (done) {
    window.open(`/api/exports/${encodeURIComponent(done.id)}/file/workbuddy-desktop-ai.info`, "_blank");
    return;
  }
  if (state.exportBusy.has(uid)) return;
  state.exportBusy.add(uid);
  render();
  try {
    const data = await api(`/api/accounts/${encodeURIComponent(uid)}/export-plugin`, { method: "POST", body: "{}" });
    toast("导出任务已启动：浏览器会自动打开授权页");
    const id = data.export.id;
    for (let i = 0; i < 80; i += 1) {
      await new Promise((r) => setTimeout(r, 3000));
      const res = await api(`/api/exports/${id}`);
      const task = res.export;
      if (task.status === "success") {
        state.exportDone[uid] = task;
        toast("插件凭据已导出，点击“下载 .info”保存");
        break;
      }
      if (task.status === "failed") throw new Error(task.error || "导出失败");
    }
  } catch (err) {
    toast(err.message, "err");
  } finally {
    state.exportBusy.delete(uid);
    render();
  }
}

async function loginAccount(uid) {
  try {
    const data = await api(`/api/accounts/${encodeURIComponent(uid)}/login`, { method: "POST", body: "{}" });
    if (data.url) {
      window.open(data.url, "_blank", "noopener");
      toast("已在本机 Chrome 打开 WorkBuddy 工作区");
    } else {
      toast("登录入口已生成");
    }
  } catch (err) { toast(err.message, "err"); }
}

function updateProviderUI() {
  const domestic = isDomestic();
  $("emailMode").hidden = domestic;
  $("phoneMode").hidden = !domestic;
  $("startBtn").querySelector("span:nth-child(2)").textContent = domestic ? "开始手机号注册" : "开始批量注册";
  if (domestic) renderPhonePreview();
  else schedulePreview();
}

function updateSplitUI() {
  const count = Math.max(0, Math.min(50, Number($("splitCount").value || 0)));
  $("splitCount").value = count;
  const original = $("includeOriginal").checked ? 1 : 0;
  $("splitHint").textContent = `${count} 个分裂 + ${original} 个原始邮箱`;
  schedulePreview();
}

function bind() {
  $("jobForm").addEventListener("submit", startJob);
  $("stopBtn").addEventListener("click", stopJob);
  $("refreshBtn").addEventListener("click", refreshState);
  $("accountSearch").addEventListener("input", render);
  $("emailInput").addEventListener("input", schedulePreview);
  $("phoneInput").addEventListener("input", renderPhonePreview);
  $("provider").addEventListener("change", updateProviderUI);
  $("splitCount").addEventListener("input", updateSplitUI);
  $("splitSuffix").addEventListener("input", schedulePreview);
  $("includeOriginal").addEventListener("change", updateSplitUI);
  $("previewBtn").addEventListener("click", requestPreview);
  $("proxyEnabled").addEventListener("change", () => {
    $("proxyFields").hidden = !$("proxyEnabled").checked;
  });
  $("proxyTestBtn").addEventListener("click", testProxy);
  $("proxyFields").hidden = !$("proxyEnabled").checked;
  document.querySelectorAll(".step-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const current = Number($("splitCount").value || 0);
      $("splitCount").value = Math.max(0, Math.min(50, current + Number(btn.dataset.step)));
      updateSplitUI();
    });
  });
  setInterval(() => {
    $("clock").textContent = new Date().toLocaleTimeString("zh-CN", { hour12: false });
  }, 1000);
}

bind();
updateProviderUI();
updateSplitUI();
refreshState();
state.timer = setInterval(refreshState, 1400);
