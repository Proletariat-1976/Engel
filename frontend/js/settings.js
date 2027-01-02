import { api } from "./api.js";
import { describeVoiceAvailability, sound, voiceFields } from "./audio.js";
import { esc, openDictionaries } from "./catalog.js";
import { bindComponentsCenter } from "./components.js";
import { openLegacyMigrationModal, renderPendingAudioConfigCard } from "./legacy-migration.js";
import { bindRelearning } from "./placement.js";
import { bindProfiles } from "./profiles.js";
import { applyTypography, bindTypography, typographyFields } from "./typography.js";
import { state, copyTextToClipboard, showToast, normalizeTheme, applyTheme, setActiveNav, openModal, dailyPlanFields, bindDailyPlan } from "./shared.js";
import { openLearningAudit } from "./audit.js";

// ---------------------------------------------------------------------------
// View 5: Settings
// ---------------------------------------------------------------------------

export function setupRelearning() {
  const panel = document.getElementById('relearning');
  if (panel) bindRelearning(panel, state.currentLang);
}

function bindStorageMaintenance(detailsEl) {
  const body = detailsEl.querySelector(".storage-body");
  if (!body) return;
  let loaded = false;
  let busy = false;

  const fmtMb = (val) => `${Number(val || 0).toFixed(1)} MB`;

  const renderRowHtml = (scope, title, info) => {
    const count = info?.group_count || 0;
    const totalMb = fmtMb(info?.total_mb);
    return `
      <div class="profile-line" data-backup-row="${esc(scope)}" style="align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px;margin-top:10px">
        <span><strong>${esc(title)}</strong>：${count} 组快照（约 ${totalMb}）</span>
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
          <label class="book-note" style="display:inline-flex;align-items:center;gap:6px;margin:0">
            保留最新
            <select class="select" data-keep-select="${esc(scope)}" style="width:auto;min-width:74px">
              <option value="1">1 份</option>
              <option value="2" selected>2 份</option>
              <option value="3">3 份</option>
            </select>
          </label>
          <button type="button" class="btn btn-sm" data-prune-scope="${esc(scope)}" ${count <= 2 ? "disabled" : ""}>清理旧快照</button>
        </div>
      </div>`;
  };

  const renderStatus = (data) => {
    const dbParts = (data.databases || [])
      .filter((d) => d.exists && d.key !== "seed")
      .map((d) => {
        const label = d.key === "user" ? "主库" : d.key === "relations" ? "关系库" : "词根库";
        return `${label} ${fmtMb(d.mb)}`;
      })
      .join(" · ");
    const hasShared = Boolean(data.shared_backups && data.shared_backups.group_count > 0);
    body.innerHTML = `
      <div class="profile-line" style="align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px;margin-top:8px">
        <span><strong>当前档案数据库</strong>：共 ${fmtMb(data.db_total_mb)}${dbParts ? `（${esc(dbParts)}）` : ""}，可回收空闲页约 ${fmtMb(data.reclaimable_mb)}</span>
        <button type="button" class="btn btn-sm" id="btn-vacuum-dbs">整理数据库（VACUUM）</button>
      </div>
      ${renderRowHtml("profile", "当前档案自动快照（backups/）", data.profile_backups)}
      ${hasShared ? renderRowHtml("shared", "历史备份目录（data/user/backups/）", data.shared_backups) : ""}
      <div class="book-note" style="margin-top:8px">清理仅移除旧的自动快照，不影响当前学习进度与已另存的 .vprofile 备份；建议至少保留最新 2 份。</div>
    `;

    const vacuumBtn = body.querySelector("#btn-vacuum-dbs");
    if (vacuumBtn) {
      vacuumBtn.addEventListener("click", async () => {
        if (busy) return;
        busy = true;
        vacuumBtn.disabled = true;
        vacuumBtn.textContent = "整理中…";
        try {
          const res = await api.vacuumDatabases();
          if (!body.isConnected) return;
          renderStatus(res.status);
          const freed = Number(res.freed_mb || 0);
          showToast(freed >= 0.1 ? `数据库整理完成，释放 ${freed.toFixed(1)} MB` : "整理完成，当前已较紧凑");
        } catch (err) {
          showToast(err.message);
          if (body.isConnected && vacuumBtn.isConnected) {
            vacuumBtn.disabled = false;
            vacuumBtn.textContent = "整理数据库（VACUUM）";
          }
        } finally {
          busy = false;
        }
      });
    }

    body.querySelectorAll("[data-backup-row]").forEach((row) => {
      const scope = row.dataset.backupRow;
      const info = scope === "shared" ? data.shared_backups : data.profile_backups;
      const select = row.querySelector(`[data-keep-select="${scope}"]`);
      const btn = row.querySelector(`[data-prune-scope="${scope}"]`);
      if (!select || !btn || !info) return;

      const syncBtn = () => {
        const keep = Number(select.value) || 2;
        btn.disabled = (info.group_count || 0) <= keep;
      };
      select.addEventListener("change", syncBtn);
      syncBtn();

      btn.addEventListener("click", async () => {
        if (busy) return;
        const keep = Number(select.value) || 2;
        const victims = (info.groups || []).slice(keep);
        if (!victims.length) return;
        const estMb = (victims.reduce((acc, g) => acc + Number(g.bytes || 0), 0) / (1024 * 1024)).toFixed(1);
        if (!confirm(`将保留最新 ${keep} 份，永久删除其余 ${victims.length} 组旧快照（约 ${estMb} MB），不影响当前学习进度，是否继续？`)) {
          return;
        }
        busy = true;
        btn.disabled = true;
        btn.textContent = "清理中…";
        try {
          const res = await api.pruneBackups(scope, keep);
          if (!body.isConnected) return;
          renderStatus(res.status);
          showToast(`已清理 ${res.removed_groups} 组旧快照（释放 ${Number(res.freed_mb || 0).toFixed(1)} MB）`);
        } catch (err) {
          showToast(err.message);
          if (body.isConnected && btn.isConnected) {
            btn.textContent = "清理旧快照";
            syncBtn();
          }
        } finally {
          busy = false;
        }
      });
    });
  };

  detailsEl.addEventListener("toggle", async () => {
    if (!detailsEl.open || loaded) return;
    loaded = true;
    body.textContent = "读取存储占用…";
    try {
      const data = await api.getStorageStatus();
      if (!body.isConnected) return;
      renderStatus(data);
    } catch (err) {
      loaded = false;
      if (body.isConnected) body.textContent = `读取失败：${err.message}`;
    }
  });
}

function bindBookPrewarmPanel(panel, lang) {
  if (!panel) return;
  const body = panel.querySelector(".prewarm-body");
  if (!body) return;
  let pollTimer = null;
  let busy = false;
  let loaded = false;

  const stopPolling = () => {
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  };

  const renderJobHtml = (job) => {
    if (!job || job.state === "idle") return "";
    const labels = { running: "正在生成", paused: "已暂停", completed: "已完成", cancelled: "已取消" };
    const total = Math.max(1, (job.total || 0) - (job.skipped || 0));
    const finished = (job.done || 0) + (job.failed || 0);
    return `
      <div class="profile-line" style="align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px;margin-bottom:10px;padding:8px;border:1px solid var(--border);border-radius:6px">
        <span><strong>${esc(job.book_title || "当前任务")}</strong> · ${esc(labels[job.state] || job.state)}：${finished} / ${total}（跳过已缓存 ${job.skipped || 0}${job.failed ? `，失败 ${job.failed}` : ""}）</span>
        <div style="display:flex;gap:8px">
          ${job.state === "running" ? `<button type="button" class="btn btn-sm" data-prewarm-action="pause">暂停</button>` : ""}
          ${job.state === "paused" ? `<button type="button" class="btn btn-sm" data-prewarm-action="resume">继续</button>` : ""}
          ${job.state === "running" || job.state === "paused" ? `<button type="button" class="btn btn-sm" data-prewarm-action="cancel">取消</button>` : ""}
        </div>
      </div>
      ${job.error ? `<div class="book-note voice-missing" style="margin-bottom:8px">${esc(job.error)}</div>` : ""}`;
  };

  const bindJobControls = (container, refresh) => {
    container.querySelectorAll("[data-prewarm-action]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (busy) return;
        busy = true;
        btn.disabled = true;
        const action = btn.dataset.prewarmAction;
        try {
          if (action === "pause") await api.pauseAudioPrewarm();
          else if (action === "resume") await api.resumeAudioPrewarm();
          else if (action === "cancel") await api.cancelAudioPrewarm();
          await refresh();
        } catch (err) {
          showToast(err.message);
        } finally {
          busy = false;
        }
      });
    });
  };

  const renderPanel = (data) => {
    if (!body.isConnected) { stopPolling(); return; }
    const job = data.job || { state: "idle" };
    const active = job.state === "running" || job.state === "paused";
    const rows = (data.books || []).map((b) => `
      <div class="profile-line" style="align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px;margin-top:8px">
        <span><strong>${esc(b.title)}</strong>：共 ${b.total} 词，已缓存 ${b.cached}，待生成 ${b.pending}${b.pending ? `（约 ${Number(b.estimated_mb || 0).toFixed(1)} MB）` : ""}</span>
        <button type="button" class="btn btn-sm" data-prewarm-book="${esc(b.id)}" ${!b.pending || active ? "disabled" : ""}>${b.pending ? "提前生成" : "已就绪"}</button>
      </div>`).join("") || `<div class="book-note">当前语种暂无可生成的词书。</div>`;

    body.innerHTML = `${renderJobHtml(job)}
      <div class="book-note" style="margin-bottom:6px">学习中的即时朗读和后续预取始终优先；生成期间可随时暂停或取消。</div>
      ${rows}`;

    bindJobControls(body, load);
    body.querySelectorAll("[data-prewarm-book]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (busy) return;
        busy = true;
        btn.disabled = true;
        try {
          await api.startAudioPrewarm(btn.dataset.prewarmBook);
          showToast("已开始在后台提前生成本册语音");
          await load();
        } catch (err) {
          showToast(err.message);
          btn.disabled = false;
        } finally {
          busy = false;
        }
      });
    });

    if (job.state === "running") {
      if (!pollTimer) {
        pollTimer = setInterval(async () => {
          if (!body.isConnected) { stopPolling(); return; }
          try {
            const st = await api.getAudioPrewarmStatus();
            if (!body.isConnected) { stopPolling(); return; }
            if (st.job?.state !== "running") {
              stopPolling();
              await load();
            } else {
              const jobSlot = body.querySelector(".profile-line");
              if (jobSlot) {
                const wrapper = document.createElement("div");
                wrapper.innerHTML = renderJobHtml(st.job);
                const nextEl = wrapper.firstElementChild;
                if (nextEl) {
                  jobSlot.replaceWith(nextEl);
                  bindJobControls(body, load);
                }
              }
            }
          } catch {
            stopPolling();
          }
        }, 1200);
      }
    } else {
      stopPolling();
    }
  };

  const load = async () => {
    const data = await api.getAudioPrewarmBooks(lang);
    if (body.isConnected) renderPanel(data);
  };

  panel.addEventListener("toggle", async () => {
    if (!panel.open) { stopPolling(); return; }
    if (!loaded) {
      loaded = true;
      body.textContent = "正在估算各词书语音占用…";
    }
    try {
      await load();
    } catch (err) {
      loaded = false;
      if (body.isConnected) body.textContent = `读取失败：${err.message}`;
    }
  });
}

function bindVoiceStatusControls(vp, audioStatus) {
  const bindOpenSpeech = () => {
    vp.querySelectorAll("[data-open-speech-settings]").forEach((btn) => {
      if (btn.dataset.boundSpeech) return;
      btn.dataset.boundSpeech = "1";
      btn.addEventListener("click", async () => {
        try {
          await api.openWindowsSpeechSettings();
        } catch (err) {
          showToast(err.message);
        }
      });
    });
  };

  const refreshRow = (lang) => {
    const select = vp.querySelector(`#set-audio-engine-${lang}`);
    const slot = vp.querySelector(`[data-voice-status="${lang}"]`);
    if (!select || !slot) return;
    const info = describeVoiceAvailability(lang, select.value, audioStatus);
    slot.className = info.ok ? "book-note" : "book-note voice-missing";
    slot.innerHTML = `当前朗读：${esc(info.active)}${info.needsWindowsVoice ? ` <button type="button" class="text-btn accent" data-open-speech-settings>打开 Windows 语音设置</button>` : ""}`;
    bindOpenSpeech();
  };

  const refreshAll = () => {
    refreshRow("en");
    refreshRow("de");
  };

  vp.querySelector("#set-audio-engine-en")?.addEventListener("change", () => refreshRow("en"));
  vp.querySelector("#set-audio-engine-de")?.addEventListener("change", () => refreshRow("de"));
  bindOpenSpeech();

  const synth = globalThis.window?.speechSynthesis;
  if (synth?.addEventListener) {
    const onVoicesChanged = () => {
      if (!vp.querySelector('[data-voice-status="en"]')) {
        synth.removeEventListener("voiceschanged", onVoicesChanged);
        return;
      }
      refreshAll();
    };
    synth.addEventListener("voiceschanged", onVoicesChanged);
  }
  return refreshAll;
}

export async function renderSettings({ restore = false, components = false } = {}) {
  const seq = setActiveNav("settings");
  const vp = document.getElementById("viewport");
  try {
    const [s, audioStatus, version] = await Promise.all([
      api.getSettings(), api.getAudioStatus(), state.version || api.getVersion().catch(() => null),
    ]);
    if (seq !== state.viewSeq) return;
    state.settings = s;
    sound.setStatus(audioStatus);
    const curTheme = normalizeTheme(s.theme);

    vp.innerHTML = `
      <div class="page-wrap">
        <div class="page-head">
          <div class="settings-heading"><h2>设置</h2>
            ${version ? `<span class="app-version">Engel v${esc(version)}</span>` : ''}
          </div>
          <p>配置保存在当前本地学习档案中。</p>
        </div>
        <section class="sub-block" id="data-and-backup">
          <div class="toolbar"><strong>数据与备份</strong>
            <div class="toolbar-group">
              <button type="button" class="btn btn-sm" id="btn-legacy-migrate">从旧版 Engel 文件夹一键迁移</button>
              <button type="button" class="btn btn-sm" id="btn-open-data-dir">打开数据文件夹</button>
            </div>
          </div>
          <div id="pending-audio-config-slot" hidden style="margin-top:8px"></div>
          <section id="profiles" style="margin-top:10px">读取本地档案…</section>
          <details id="storage-maintenance" style="margin-top:10px">
            <summary>存储与维护（旧快照瘦身 · 数据库整理）</summary>
            <div class="storage-body book-note">展开以读取存储占用…</div>
          </details>
          <div class="book-note" style="margin-top:10px">
            数据分层：<strong>不可再生数据</strong>（学习记录、手改词条、<code>recordings/</code> 自录音）严格保护 ·
            <strong>用户配置</strong>（学习设置、启停、语音偏好）原样保留 ·
            <strong>可重获取资源</strong>（官方词书、模型、词典原件）可校验重装 ·
            <strong>可重建缓存</strong>（<code>cache/audio/</code> 合成音频、临时文件）可安全清理。
          </div>
        </section>
        <details id="relearning" class="sub-block"></details>
        <details id="components-center" class="sub-block">
          <summary>扩展组件中心（高清语音 · 离线词典 · 离线翻译）</summary>
          <div class="toolbar-group"><strong>离线词典</strong>
            <button type="button" class="text-btn accent" data-dictionary="en">管理英语词典</button>
            <button type="button" class="text-btn accent" data-dictionary="de">管理德语词典</button>
          </div>
          <p class="book-note">可查看已安装词典、导入本地文件或卸载。词典用于查词和匹配释义，不会自动生成训练卡。</p>
          <div class="components-body book-note">展开以查看可选组件、依赖关系与许可说明…</div>
        </details>
      <form id="settings-form" class="page-wrap">
        ${typographyFields()}
        <section class="sub-block plan-settings">
          <strong>每日计划</strong>
          ${dailyPlanFields(s)}
        </section>
        <div class="form-grid">
          <div class="form-group">
            <label>每组新词数量（看过即开始盲测，推荐 4 词）</label>
            <input id="set-stage0-batch" class="input" type="number" required min="1" max="20" value="${s.stage0_batch_size || 4}">
          </div>
          <div class="form-group">
            <label>FSRS 目标留存率（默认 0.95，调度上限 0.97）</label>
            <input id="set-retention" class="input" type="number" step="0.01" min="0.70" max="0.98" value="${s.desired_retention}">
            <div class="book-note" style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
              <span>目标越高，通常复习越频繁。保存不会提前已排好的日期，下一次评分才按新目标安排。</span>
              <button type="button" class="text-btn accent" id="btn-retention-audit">查看留存诊断</button>
            </div>
          </div>
          <div class="form-group">
            <label>防摸鱼静置自动暂停（秒）</label>
            <input id="set-idle" class="input" type="number" min="5" max="300" value="${s.idle_timeout_sec}">
          </div>
          <div class="form-group">
            <label for="set-quote-cat">封面语录随机范围</label>
            <select id="set-quote-cat" class="select">
              <option value="all" ${s.quote_category === "all" ? "selected" : ""}>全部随机</option>
              <option value="revolutionary" ${s.quote_category === "revolutionary" ? "selected" : ""}>仅革命语录（含鲁迅）</option>
              <option value="sla" ${s.quote_category === "sla" ? "selected" : ""}>仅科学学法与教育批判</option>
            </select>
            <div class="book-note">固定语录优先显示；可在扉页取消固定。</div>
          </div>
          <div class="form-group">
            <label>界面主题</label>
            <select id="set-theme" class="select">
              <option value="serika" ${curTheme === "serika" ? "selected" : ""}>Serika Dark（Monkeytype 碳灰暖金）</option>
              <option value="paper" ${curTheme === "paper" ? "selected" : ""}>暖纸 · 朱墨</option>
              <option value="night" ${curTheme === "night" ? "selected" : ""}>夜读 · 墨绿</option>
              <option value="gruvbox" ${curTheme === "gruvbox" ? "selected" : ""}>Gruvbox Dark（复古护眼）</option>
            </select>
          </div>
        </div>

        <div class="sub-block">
          <label class="checkbox-row">
            <input id="set-de-ascii" type="checkbox" ${s.german_ascii_grading ? "checked" : ""}>
            <span><strong>德语交卷期目标感知 ASCII 等价识别（ae/oe/ue/ss）</strong> — 输入框绝不乱改字，仅在交卷且标准答案含 ä/ö/ü/ß 时放宽匹配</span>
          </label>
          <label class="checkbox-row">
            <input id="set-auto-easy" type="checkbox" ${s.auto_easy_enabled ? "checked" : ""}>
            <span>连续多日独立答对，且首键快、整题流畅时自动建议「简单」。新词、晋级当次和晋级后首次不自动评简单。</span>
          </label>
          <label class="checkbox-row">
            <input id="set-stage2" type="checkbox" ${s.auto_stage2_enabled ? "checked" : ""}>
            <span>跨日独立答对后改用目标语提示；此时可查看本书的桥接释义，按辅助回忆记录。仅桥接教学的词条继续用本书桥接语言，其他缺目标语释义的词条暂停晋级。</span>
          </label>
          <label class="checkbox-row">
            <input id="set-bare-cue" type="checkbox" ${s.bare_cue_enabled ? "checked" : ""}>
            <span>阶段 3 混入无例句题（需在阶段 2 的不同日期、不同例句下独立答对两次）</span>
          </label>
        </div>

        <div class="sub-block">
          <span style="font-size:13.5px;font-weight:600;color:var(--text)">语音朗读与交互音效</span>
          <div class="form-grid">
            <div class="form-group">
              <label for="set-audio-speed">朗读语速</label>
              <select id="set-audio-speed" class="select">
                <option value="0.8" ${Number(s.audio_speed) === 0.8 ? "selected" : ""}>0.8× 慢速精听</option>
                <option value="0.9" ${Number(s.audio_speed) === 0.9 ? "selected" : ""}>0.9× 稍慢</option>
                <option value="1" ${Number(s.audio_speed) === 1 ? "selected" : ""}>1.0× 常速</option>
                <option value="1.15" ${Number(s.audio_speed) === 1.15 ? "selected" : ""}>1.15× 偏快</option>
              </select>
            </div>
            <div class="form-group">
              <label for="set-audio-volume">朗读音量 · <output for="set-audio-volume" id="audio-volume-label">${Math.round(s.audio_volume * 100)}%</output></label>
              <input type="range" id="set-audio-volume" min="0" max="300" step="10" value="${Math.round(s.audio_volume * 100)}"
                     aria-describedby="audio-volume-note">
            </div>
          </div>
          <div class="book-note" id="audio-volume-note">单词和例句共用音量，100% 为原声。偏轻时可先试 150%，不影响按键和判分音效。系统语音最高 100%。</div>
          <div class="book-note" id="audio-cache-note" style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
            <span id="audio-cache-summary">离线合成缓存 ${audioStatus.cached_files || 0} 条（约 ${Number(audioStatus.cache_mb || 0).toFixed(1)} MB） · 用户自录音 ${audioStatus.recordings_files || 0} 条（约 ${Number(audioStatus.recordings_mb || 0).toFixed(1)} MB，清理缓存不会触碰）</span>
            <button type="button" class="text-btn" id="clear-audio-cache-btn" ${(audioStatus.cached_files || 0) ? "" : "disabled"}>清理离线合成缓存</button>
          </div>
          <label class="checkbox-row">
            <input id="set-audio-autoplay" type="checkbox" ${s.audio_autoplay ? "checked" : ""}>
            <span>自动朗读（新词展示自动读单词，交卷/揭晓自动朗读整句，数字键 5/6/7 复听）</span>
          </label>
          <label class="checkbox-row">
            <input id="set-sfx-enabled" type="checkbox" ${s.sfx_enabled ? "checked" : ""}>
            <span>开启轻量按键与判分音效</span>
          </label>
          ${voiceFields(s, audioStatus)}
        </div>

        <div style="display:flex;justify-content:flex-end">
          <button type="submit" class="btn btn-primary">保存设置</button>
        </div>
      </form>
      </div>
    `;

    const profiles = vp.querySelector('#profiles');
    bindProfiles(profiles, openModal).then(() => {
      if (!restore || !profiles.isConnected) return;
      const details = profiles.querySelector('details');
      if (details) details.open = true;
      profiles.querySelector('#profile-name')?.focus();
    }).catch(err => { profiles.textContent = err.message; });
    const pendingAudioSlot = vp.querySelector('#pending-audio-config-slot');
    const refreshPendingAudio = () => api.getPendingAudioConfig().then(({ pending }) => {
      if (pendingAudioSlot?.isConnected) {
        renderPendingAudioConfigCard(pendingAudioSlot, pending, {
          showToast,
          async onResolved() {
            try {
              const next = await api.getAudioStatus();
              Object.assign(audioStatus, next);
              sound.setStatus(audioStatus);
              refreshVoiceStatus();
            } catch { /* ignore */ }
          },
        });
      }
    }).catch(() => {});
    refreshPendingAudio();
    vp.querySelector('#btn-legacy-migrate')?.addEventListener('click', () => {
      openLegacyMigrationModal({
        openModal,
        showToast,
        onDone: () => {
          refreshPendingAudio();
          bindProfiles(profiles, openModal).catch(() => {});
        },
      });
    });
    vp.querySelector('#btn-open-data-dir')?.addEventListener('click', () => {
      api.openDataDir().catch((err) => showToast(err.message));
    });
    setupRelearning();
    const storageDetails = vp.querySelector("#storage-maintenance");
    if (storageDetails) bindStorageMaintenance(storageDetails);
    const center = vp.querySelector('#components-center');
    const refreshComponents = bindComponentsCenter(center, {
      openModal,
      showToast,
      async onAudioChange() {
        try {
          const next = await api.getAudioStatus();
          Object.assign(audioStatus, next);
          sound.setStatus(audioStatus);
          refreshVoiceStatus();
        } catch { /* keep UI responsive */ }
      },
    });
    center.querySelectorAll('[data-dictionary]').forEach(btn => {
      btn.onclick = () => openDictionaries(btn.dataset.dictionary, openModal, showToast,
        () => refreshComponents().catch(err => showToast(err.message)));
    });
    if (components) {
      center.open = true;
      center.scrollIntoView({block:'start'});
    }
    const refreshVoiceStatus = bindVoiceStatusControls(vp, audioStatus);
    bindBookPrewarmPanel(vp.querySelector("#audio-prewarm-panel"), state.currentLang);
    const readPlan = bindDailyPlan(vp.querySelector('#settings-form'));
    const readType = bindTypography(vp.querySelector('#settings-form'), s.typography);
    const volume = vp.querySelector('#set-audio-volume');
    const volumeLabel = vp.querySelector('#audio-volume-label');
    volume.oninput = () => {
      volumeLabel.value = `${volume.value}%`;
      volume.setAttribute('aria-valuetext', volumeLabel.value);
    };
    volume.oninput();
    document.getElementById("settings-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const updated = {
        ...state.settings,
        ...readPlan(),
        typography: readType(),
        stage0_batch_size: document.getElementById("set-stage0-batch").valueAsNumber,
        desired_retention: Number(document.getElementById("set-retention").value) || 0.95,
        idle_timeout_sec: Number(document.getElementById("set-idle").value) || 15,
        quote_category: document.getElementById("set-quote-cat").value,
        theme: document.getElementById("set-theme").value,
        german_ascii_grading: document.getElementById("set-de-ascii").checked,
        auto_easy_enabled: document.getElementById("set-auto-easy").checked,
        auto_stage2_enabled: document.getElementById("set-stage2").checked,
        bare_cue_enabled: document.getElementById("set-bare-cue").checked,
        audio_autoplay: document.getElementById("set-audio-autoplay").checked,
        audio_speed: Number(document.getElementById("set-audio-speed").value) || 1.0,
        audio_volume: volume.valueAsNumber / 100,
        sfx_enabled: document.getElementById("set-sfx-enabled").checked,
        audio_engine_en: document.getElementById("set-audio-engine-en")?.value || "auto",
        audio_engine_de: document.getElementById("set-audio-engine-de")?.value || "auto",
        ...(audioStatus.capabilities?.kokoro ? {
          english_voice: document.getElementById("set-english-voice").value,
          wikimedia_enabled: document.getElementById("set-wikimedia").checked,
          proxy_url: document.getElementById("set-proxy").value.trim(),
        } : {}),
      };
      try {
        state.settings = await api.saveSettings(updated);
        applyTheme(state.settings.theme);
        applyTypography(state.settings.typography);
        sound.configure(state.settings);
        showToast("设置已保存");
      } catch (err) {
        showToast(err.message);
      }
    });

    const retentionAuditBtn = vp.querySelector("#btn-retention-audit");
    if (retentionAuditBtn) {
      retentionAuditBtn.addEventListener("click", () => {
        openLearningAudit({ lang: state.currentLang, openModal, showToast, copyTextToClipboard });
      });
    }

    const clearCacheBtn = vp.querySelector("#clear-audio-cache-btn");
    const cacheSummary = vp.querySelector("#audio-cache-summary");
    if (clearCacheBtn && cacheSummary) {
      clearCacheBtn.addEventListener("click", async () => {
        clearCacheBtn.disabled = true;
        clearCacheBtn.textContent = "清理中…";
        try {
          const res = await api.clearAudioCache(true);
          const st = res.status || {};
          audioStatus.cached_files = st.cached_files || 0;
          audioStatus.cache_bytes = st.cache_bytes || 0;
          audioStatus.cache_mb = st.cache_mb || 0;
          audioStatus.recordings_files = st.recordings_files ?? audioStatus.recordings_files ?? 0;
          audioStatus.recordings_mb = st.recordings_mb ?? audioStatus.recordings_mb ?? 0;
          cacheSummary.textContent = `离线合成缓存 ${audioStatus.cached_files} 条（约 ${Number(audioStatus.cache_mb).toFixed(1)} MB） · 用户自录音 ${audioStatus.recordings_files} 条（约 ${Number(audioStatus.recordings_mb).toFixed(1)} MB，清理缓存不会触碰）`;
          clearCacheBtn.textContent = "清理离线合成缓存";
          clearCacheBtn.disabled = audioStatus.cached_files === 0;
          showToast(`已清理 ${res.removed_files} 条离线缓存（释放 ${Number(res.freed_mb || 0).toFixed(1)} MB）`);
        } catch (err) {
          showToast(err.message);
          if (state.view === "settings" && clearCacheBtn.isConnected) {
            clearCacheBtn.disabled = false;
            clearCacheBtn.textContent = "清理离线合成缓存";
          }
        }
      });
    }

    vp.querySelectorAll("[data-dl-model]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const code = btn.dataset.dlModel;
        btn.disabled = true;
        btn.textContent = "下载中…";
        try {
          await api.downloadAudioModel(code);
          audioStatus.models[code].installed = true;
          refreshVoiceStatus();
          showToast(`${code.toUpperCase()} 离线语音模型已下载就绪`);
          if (btn.isConnected) {
            // Keep unsaved voice and other form choices intact.
            const ready = document.createElement('span');
            ready.className = 'book-note';
            ready.textContent = '离线模型已就绪';
            btn.replaceWith(ready);
          }
        } catch (err) {
          showToast(err.message);
          if (state.view === "settings" && btn.isConnected) {
            btn.disabled = false;
            btn.textContent = "重试下载";
          }
        }
      });
    });
  } catch (err) {
    vp.innerHTML = `<div class="page-wrap">加载设置失败：${esc(err.message)}</div>`;
  }
}

