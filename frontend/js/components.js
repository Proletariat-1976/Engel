// Lightweight extension component center UI (Kokoro, ECDICT/WikDict, Argos).

import { api } from "./api.js";
import { esc } from "./catalog.js";

const CATEGORY_LABELS = {
  voice: "高清离线语音（Kokoro）",
  dictionary: "离线词典（ECDICT / WikDict）",
  translation: "离线划词翻译（Argos）",
};

function fmtMb(bytes) {
  return `${(Number(bytes || 0) / (1024 * 1024)).toFixed(1)} MB`;
}

function renderJobBanner(job) {
  if (!job || job.state === "idle") return "";
  const stateLabels = {
    running: "正在处理",
    completed: "已完成",
    failed: "失败",
    cancelled: "已取消",
  };
  const pct = job.total_bytes > 0
    ? Math.min(100, Math.round((job.downloaded_bytes / job.total_bytes) * 100))
    : 0;
  const progress = job.total_bytes > 0
    ? ` · ${fmtMb(job.downloaded_bytes)} / ${fmtMb(job.total_bytes)}（${pct}%）`
    : job.downloaded_bytes > 0
      ? ` · ${fmtMb(job.downloaded_bytes)}`
      : "";
  return `
    <div class="profile-line" data-comp-job style="align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px;margin-bottom:10px;padding:8px 10px;border:1px solid var(--border);border-radius:6px">
      <div>
        <strong>${esc(stateLabels[job.state] || job.state)}</strong>：${esc(job.step || "")}${esc(job.asset ? ` (${job.asset})` : "")}${esc(progress)}
        ${job.message ? `<div class="book-note">${esc(job.message)}</div>` : ""}
        ${job.error ? `<div class="book-note voice-missing">${esc(job.error)}</div>` : ""}
      </div>
      ${job.state === "running" ? `<button type="button" class="btn btn-sm" data-comp-cancel>取消（保留断点）</button>` : ""}
    </div>`;
}

function openInstallConfirm(item, openModal, onConfirm) {
  const totalKnown = item.assets.reduce((acc, a) => acc + Number(a.size || 0), 0);
  const assetRows = item.assets.map((a) => `
    <li style="margin-bottom:6px;overflow-wrap:anywhere">
      <strong>${esc(a.filename)}</strong>${a.size ? `（约 ${fmtMb(a.size)}）` : ""}
      <div class="book-note">来源：${esc(a.source_label || "官方上游")} · ${esc(a.url)}</div>
      <div class="book-note">SHA-256：${esc(a.sha256)}</div>
    </li>`).join("");
  openModal(`确认下载并安装 · ${item.name}`, `
    <div class="book-note"><strong>用途：</strong>${esc(item.purpose)}</div>
    <div class="book-note" style="margin-top:6px"><strong>许可说明：</strong>${esc(item.license_summary)}</div>
    ${item.license_warning ? `<div class="book-note voice-missing" style="margin-top:6px"><strong>提示：</strong>${esc(item.license_warning)}</div>` : ""}
    <div class="book-note" style="margin-top:8px">以下文件均从官方上游直链下载并做严格 SHA-256 校验${totalKnown ? `（已知大小合计约 ${fmtMb(totalKnown)}）` : ""}：</div>
    <ul style="max-height:30vh;overflow:auto;padding-left:18px;margin-top:6px">${assetRows}</ul>
    <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:12px">
      <button type="button" class="btn btn-sm" data-cancel-confirm>暂不安装</button>
      <button type="button" class="btn btn-primary btn-sm" data-do-confirm>确认下载并安装</button>
    </div>`, (body, close) => {
    body.querySelector("[data-cancel-confirm]").onclick = close;
    body.querySelector("[data-do-confirm]").onclick = () => {
      close();
      onConfirm();
    };
  });
}

export function bindComponentsCenter(detailsEl, { openModal, showToast, onAudioChange = () => {} }) {
  if (!detailsEl) return;
  const body = detailsEl.querySelector(".components-body");
  if (!body) return;
  let loaded = false;
  let pollTimer = null;
  let busy = false;
  let latestData = null;

  const stopPolling = () => {
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  };

  const renderCard = (item, activeJob) => {
    const depNames = (item.depends_on || []).map((d) => `${d.name}${d.installed ? "（已就绪）" : "（将自动安装）"}`).join("、");
    const reqNames = (item.required_by || []).length ? `被其他组件依赖：${item.required_by.join("、")}` : "";
    const statusText = item.partial
      ? `缺少运行依赖（${(item.missing_deps || []).join("、")}）`
      : item.installed
        ? `已安装${item.disk_bytes ? `（${fmtMb(item.disk_bytes)}）` : ""}`
        : "未安装";
    const actionButtons = item.partial
      ? `<button type="button" class="btn btn-primary btn-sm" data-comp-install="${esc(item.id)}" ${activeJob ? "disabled" : ""}>补装缺失依赖</button>
         <button type="button" class="btn btn-sm" data-comp-uninstall="${esc(item.id)}" ${activeJob ? "disabled" : ""}>卸载</button>`
      : item.installed
        ? `<button type="button" class="btn btn-sm" data-comp-verify="${esc(item.id)}" ${activeJob ? "disabled" : ""}>自检</button>
           <button type="button" class="btn btn-sm" data-comp-uninstall="${esc(item.id)}" ${activeJob ? "disabled" : ""}>卸载</button>`
        : `<button type="button" class="btn btn-primary btn-sm" data-comp-install="${esc(item.id)}" ${activeJob ? "disabled" : ""}>下载并安装</button>`;
    const verifyText = item.verified
      ? (item.verified.ok ? `自检通过：${item.verified.detail}` : `自检未通过：${item.verified.detail}`)
      : "";
    const readyFiles = (item.local_ready_files || []).length
      ? `已复用本地校验文件：${item.local_ready_files.length} 个`
      : "";
    return `
      <div class="profile-line" data-comp-id="${esc(item.id)}" style="flex-direction:column;align-items:stretch;gap:6px;padding:10px;border:1px solid var(--border);border-radius:6px;margin-top:8px">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
          <div>
            <strong>${esc(item.name)}</strong> <span class="book-note">v${esc(item.version)} · ${esc(statusText)}</span>
          </div>
          <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center">
            <label class="text-btn" style="cursor:pointer;margin:0">导入本地文件
              <input type="file" multiple data-comp-upload="${esc(item.id)}" hidden>
            </label>
            ${actionButtons}
          </div>
        </div>
        <div class="book-note">${esc(item.description)}</div>
        ${depNames ? `<div class="book-note">依赖：${esc(depNames)}</div>` : ""}
        ${reqNames ? `<div class="book-note">${esc(reqNames)}</div>` : ""}
        <div class="book-note">许可：${esc(item.license_summary)}</div>
        ${item.license_warning ? `<div class="book-note voice-missing">${esc(item.license_warning)}</div>` : ""}
        ${readyFiles ? `<div class="book-note">${esc(readyFiles)}</div>` : ""}
        ${verifyText ? `<div class="book-note ${item.verified.ok ? "" : "voice-missing"}">${esc(verifyText)}</div>` : ""}
      </div>`;
  };

  const render = (data) => {
    if (!body.isConnected) { stopPolling(); return; }
    latestData = data;
    const job = data.job || { state: "idle" };
    const activeJob = job.state === "running";
    const byId = new Map((data.components || []).map((c) => [c.id, c]));
    const groups = ["voice", "dictionary", "translation"].map((cat) => {
      const rows = (data.components || []).filter((c) => c.category === cat);
      if (!rows.length) return "";
      return `<div style="margin-top:12px"><strong>${esc(CATEGORY_LABELS[cat])}</strong>${rows.map((item) => renderCard(item, activeJob)).join("")}</div>`;
    }).join("");

    body.innerHTML = `
      ${renderJobBanner(job)}
      <div class="book-note">全部组件均从官方上游直链获取并做严格 SHA-256 校验，支持断点续传与本地已下载文件导入。安装新组件不会覆盖你指定的语音引擎偏好。</div>
      ${groups}`;

    body.querySelector("[data-comp-cancel]")?.addEventListener("click", async () => {
      try {
        await api.cancelComponentJob();
        await load();
      } catch (err) { showToast(err.message); }
    });

    body.querySelectorAll("[data-comp-install]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const item = byId.get(btn.dataset.compInstall);
        if (!item || busy) return;
        openInstallConfirm(item, openModal, async () => {
          busy = true;
          try {
            await api.installComponent(item.id, true);
            showToast(`已开始安装 ${item.name}`);
            await load();
          } catch (err) {
            showToast(err.message);
          } finally {
            busy = false;
          }
        });
      });
    });

    body.querySelectorAll("[data-comp-verify]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (busy) return;
        busy = true;
        btn.disabled = true;
        btn.textContent = "自检中…";
        try {
          const res = await api.verifyComponent(btn.dataset.compVerify);
          showToast(res.verified?.ok ? `自检通过：${res.verified.detail}` : `自检未通过：${res.verified?.detail || "请检查组件完整性"}`);
          await load();
        } catch (err) {
          showToast(err.message);
        } finally {
          busy = false;
        }
      });
    });

    body.querySelectorAll("[data-comp-uninstall]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const item = byId.get(btn.dataset.compUninstall);
        if (!item || busy) return;
        if (!confirm(`确认卸载「${item.name}」？若其他已安装组件仍依赖它或其共享运行库，将自动保留依赖。`)) return;
        busy = true;
        btn.disabled = true;
        try {
          const res = await api.uninstallComponent(item.id);
          showToast(res.message || "已处理卸载");
          if (item.category === "voice") onAudioChange();
          await load();
        } catch (err) {
          showToast(err.message);
        } finally {
          busy = false;
        }
      });
    });

    body.querySelectorAll("[data-comp-upload]").forEach((input) => {
      input.addEventListener("change", async () => {
        const cid = input.dataset.compUpload;
        const files = [...(input.files || [])];
        input.value = "";
        if (!files.length || busy) return;
        busy = true;
        let okCount = 0;
        try {
          for (const file of files) {
            await api.uploadComponentFile(cid, file.name, file);
            okCount += 1;
          }
          showToast(`已校验并导入 ${okCount} 个本地文件`);
          await load();
        } catch (err) {
          showToast(err.message);
        } finally {
          busy = false;
        }
      });
    });

    if (activeJob) {
      if (!pollTimer) {
        pollTimer = setInterval(async () => {
          if (!body.isConnected) { stopPolling(); return; }
          try {
            const st = await api.getComponentJob();
            if (!body.isConnected) { stopPolling(); return; }
            if (st.job?.state !== "running") {
              stopPolling();
              if (st.job?.state === "completed") {
                showToast(st.job.message || "组件安装完成");
                if (String(st.job.component_id || "").startsWith("kokoro_")) onAudioChange();
              } else if (st.job?.state === "failed" && st.job.error) {
                showToast(st.job.error);
              }
              await load();
            } else {
              const slot = body.querySelector("[data-comp-job]");
              if (slot) {
                const wrapper = document.createElement("div");
                wrapper.innerHTML = renderJobBanner(st.job);
                if (wrapper.firstElementChild) slot.replaceWith(wrapper.firstElementChild);
                body.querySelector("[data-comp-cancel]")?.addEventListener("click", async () => {
                  try { await api.cancelComponentJob(); } catch (err) { showToast(err.message); }
                });
              }
            }
          } catch {
            stopPolling();
          }
        }, 1000);
      }
    } else {
      stopPolling();
    }
  };

  const load = async () => {
    const data = await api.getComponents();
    if (body.isConnected) render(data);
  };

  detailsEl.addEventListener("toggle", async () => {
    if (!detailsEl.open) { stopPolling(); return; }
    if (!loaded) {
      loaded = true;
      body.textContent = "读取扩展组件状态…";
    }
    try {
      await load();
    } catch (err) {
      loaded = false;
      if (body.isConnected) body.textContent = `读取失败：${err.message}`;
    }
  });
  return load;
}
