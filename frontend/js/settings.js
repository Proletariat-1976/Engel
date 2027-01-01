import { api } from "./api.js";
import { sound, audioGuide } from "./audio.js";
import { esc } from "./catalog.js";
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

export async function renderSettings({ restore = false } = {}) {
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
        <section id="profiles" class="sub-block">读取本地档案…</section>
        <details id="relearning" class="sub-block"></details>
        <details id="storage-maintenance" class="sub-block">
          <summary>存储与维护（旧快照瘦身 · 数据库整理）</summary>
          <div class="storage-body book-note">展开以读取存储占用…</div>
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
              <label>本地音频缓存</label>
              <div style="font-family:var(--font-mono);font-size:13px;color:var(--sub);padding:9px 0">
                已缓存 ${audioStatus.cached_files || 0} 条音频
              </div>
            </div>
          </div>
          <label class="checkbox-row">
            <input id="set-audio-autoplay" type="checkbox" ${s.audio_autoplay ? "checked" : ""}>
            <span>自动朗读（新词展示自动读单词，交卷/揭晓自动朗读整句，数字键 5/6/7 复听）</span>
          </label>
          <label class="checkbox-row">
            <input id="set-sfx-enabled" type="checkbox" ${s.sfx_enabled ? "checked" : ""}>
            <span>开启轻量按键与判分音效</span>
          </label>
          <p class="book-note">优先播放本地缓存。没有音频时可照常学习，听音提示未播放不计辅助。外部程序配置由本机各档案共用，缓存按档案分开。</p>
          <button id="audio-guide" type="button" class="text-btn" title="${audioGuide}">查看外部音频生成器下载与导入教程</button>
        </div>

        <div style="display:flex;justify-content:flex-end">
          <button type="submit" class="btn btn-primary">保存设置</button>
        </div>
      </form>
      </div>
    `;

    vp.querySelector('#audio-guide').onclick = async () => {
      try {
        const {text} = await api.audioGuide();
        if (seq === state.viewSeq) openModal('外部音频生成器下载与导入教程',
          '<pre style="white-space:pre-wrap;overflow-wrap:anywhere;font:inherit;line-height:1.7"></pre>',
          body => { body.querySelector('pre').textContent = text; });
      } catch { showToast(`请在项目目录打开 ${audioGuide}`); }
    };

    const profiles = vp.querySelector('#profiles');
    bindProfiles(profiles, openModal).then(() => {
      if (!restore || !profiles.isConnected) return;
      profiles.querySelector('details').open = true;
      profiles.querySelector('#profile-name').focus();
    }).catch(err => { profiles.textContent = err.message; });
    setupRelearning();
    const storageDetails = vp.querySelector("#storage-maintenance");
    if (storageDetails) bindStorageMaintenance(storageDetails);
    const readPlan = bindDailyPlan(vp.querySelector('#settings-form'));
    const readType = bindTypography(vp.querySelector('#settings-form'), s.typography);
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
        sfx_enabled: document.getElementById("set-sfx-enabled").checked,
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

  } catch (err) {
    vp.innerHTML = `<div class="page-wrap">加载设置失败：${esc(err.message)}</div>`;
  }
}

