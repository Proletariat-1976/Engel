import { api } from './api.js';
import { esc } from './catalog.js';
import { openLegacyMigrationModal } from './legacy-migration.js';

export const ONBOARDING_WIZARD_KEY = 'engel_onboarding_wizard';

export function readOnboardingWizard() {
  try {
    const raw = sessionStorage.getItem(ONBOARDING_WIZARD_KEY);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

export function clearOnboardingWizard() {
  try {
    sessionStorage.removeItem(ONBOARDING_WIZARD_KEY);
  } catch {
    // ignore
  }
}

function setOnboardingWizard(payload) {
  try {
    sessionStorage.setItem(ONBOARDING_WIZARD_KEY, JSON.stringify(payload));
  } catch {
    // ignore
  }
}

export function renderWelcomeScreen({ onboarding, openModal, showToast }) {
  const vp = document.getElementById('viewport');
  const state = onboarding.state;

  if (state === 'corrupted') {
    const healthyProfiles = (onboarding.profiles || []).filter((p) => p.id !== onboarding.profile?.id);
    vp.innerHTML = `
      <div class="welcome-screen">
        <section class="welcome-card">
          <div class="kicker">数据安全保护</div>
          <h1 class="welcome-title">检测到档案文件异常</h1>
          <p class="welcome-sub">为防止数据丢失，Engel 未自动创建空库覆盖原有文件。</p>
          <div class="onboarding-banner danger">
            <strong>异常详情：</strong>${esc(onboarding.detail || '档案文件缺失或损坏')}
            <div class="book-note" style="margin-top:6px">数据目录：<code>${esc(onboarding.data_dir || '')}</code></div>
          </div>
          <div class="welcome-actions">
            <button type="button" class="btn btn-primary" id="rec-restore-btn">从 .vprofile 备份恢复</button>
            <button type="button" class="btn" id="rec-legacy-btn">从旧版 Engel 文件夹迁移</button>
            <button type="button" class="btn" id="rec-open-dir">打开数据文件夹</button>
            <button type="button" class="text-btn" id="rec-new-empty">新建全新空白档案（保留原损坏文件）</button>
          </div>
          ${healthyProfiles.length ? `
            <div class="step-card" style="margin-top:16px">
              <strong>尝试切换到其他档案：</strong>
              <div class="toolbar-group" style="margin-top:8px">
                ${healthyProfiles.map((p) => `<button type="button" class="btn btn-sm" data-rec-switch="${esc(p.id)}">${esc(p.name)}</button>`).join('')}
              </div>
            </div>` : ''}
          <div id="rec-panel" style="margin-top:12px"></div>
        </section>
      </div>`;

    const panel = vp.querySelector('#rec-panel');
    vp.querySelector('#rec-open-dir').onclick = () => api.openDataDir().catch((e) => showToast(e.message));
    vp.querySelector('#rec-legacy-btn').onclick = () => openLegacyMigrationModal({
      openModal, showToast, activateFirst: true, onDone: (res) => {
        if (res?.activated_profile) location.replace('/');
      },
    });
    vp.querySelectorAll('[data-rec-switch]').forEach((btn) => {
      btn.onclick = async () => {
        btn.disabled = true;
        try {
          await api.switchProfile(btn.dataset.recSwitch);
          location.replace('/');
        } catch (err) {
          showToast(err.message);
          btn.disabled = false;
        }
      };
    });
    vp.querySelector('#rec-restore-btn').onclick = () => {
      panel.innerHTML = `
        <form class="step-card book-form" id="rec-restore-form">
          <label>新档案名<input class="input" name="name" required maxlength="32" value="恢复的学习档案"></label>
          <label>选择 .vprofile 备份<input class="input" name="file" type="file" required accept=".vprofile"></label>
          <button class="btn btn-primary btn-sm" type="submit">恢复并进入</button>
        </form>`;
      panel.querySelector('#rec-restore-form').onsubmit = async (e) => {
        e.preventDefault();
        const form = e.currentTarget;
        const file = form.elements.file.files[0];
        if (!file) return;
        form.inert = true;
        try {
          await api.restoreOnboardingProfile({ name: form.elements.name.value.trim(), kind: 'longterm' }, file, true);
          location.replace('/');
        } catch (err) {
          showToast(err.message);
          form.inert = false;
        }
      };
    };
    vp.querySelector('#rec-new-empty').onclick = () => {
      if (!confirm('将新建一个空白档案（不会删除原有损坏文件，损坏的索引会自动备份）。确定继续？')) return;
      api.startCustomOnboarding({ name: '我的学习' })
        .then(() => location.replace('/'))
        .catch((err) => showToast(err.message));
    };
    return;
  }

  const interruptedNotice = state === 'interrupted_restore'
    ? `<div class="onboarding-banner warn" style="margin-bottom:18px">
         <strong>检测到上次恢复操作中断</strong>（${onboarding.interrupted_restores.length} 个残留临时目录）。不会影响现有数据。
         <button type="button" class="text-btn accent" id="welcome-clean-temp">清理残留目录</button>
       </div>`
    : '';

  vp.innerHTML = `
    <div class="welcome-screen">
      <section class="welcome-card">
        <div class="welcome-epigraph">Willkommen</div>
        <h1 class="welcome-title">Engel</h1>
        <p class="welcome-sub">主动输出 · 语境回忆 · 本地优先的英德词汇训练</p>
        ${interruptedNotice}
        <div class="welcome-actions">
          <button type="button" class="btn btn-primary" id="welcome-start-fresh">开始新的学习</button>
          <button type="button" class="btn" id="welcome-restore">恢复已有进度</button>
          <button type="button" class="btn" id="welcome-custom">仅使用自己的词书</button>
        </div>
        <div id="welcome-panel" style="margin-top:18px"></div>
        <div class="book-note" style="margin-top:20px">「实验档案」仍保留在「设置 → 数据与备份 → 学习档案」中，随时可切换或管理。</div>
      </section>
    </div>`;

  const panel = vp.querySelector('#welcome-panel');
  vp.querySelector('#welcome-clean-temp')?.addEventListener('click', async (e) => {
    const button = e.currentTarget;
    button.disabled = true;
    try {
      const { removed } = await api.cleanupInterruptedRestores();
      showToast(`已清理 ${removed} 个中断残留目录`);
      button.closest('.onboarding-banner')?.remove();
    } catch (err) {
      showToast(err.message);
      button.disabled = false;
    }
  });

  vp.querySelector('#welcome-start-fresh').onclick = () => {
    panel.innerHTML = `
      <form class="step-card book-form" id="welcome-fresh-form">
        <label>学习档案名称<input class="input" name="name" maxlength="32" value="我的学习" required></label>
        <div class="form-group">
          <span>先从哪种语言开始？</span>
          <div class="toolbar-group" style="margin-top:6px">
            <label class="checkbox-row"><input type="radio" name="lang" value="en" checked>英语 English</label>
            <label class="checkbox-row"><input type="radio" name="lang" value="de">德语 Deutsch</label>
          </div>
        </div>
        <button type="submit" class="btn btn-primary">创建档案并选书 →</button>
      </form>`;
    panel.querySelector('#welcome-fresh-form').onsubmit = async (e) => {
      e.preventDefault();
      const form = e.currentTarget;
      const name = form.elements.name.value.trim() || '我的学习';
      const lang = form.elements.lang.value || 'en';
      form.inert = true;
      try {
        await api.startFreshOnboarding({ name, lang });
        setOnboardingWizard({ step: 'shelve', lang });
        location.replace('/');
      } catch (err) {
        showToast(err.message);
        form.inert = false;
      }
    };
  };

  vp.querySelector('#welcome-restore').onclick = () => {
    panel.innerHTML = `
      <div class="step-card book-form">
        <form id="welcome-restore-form" class="book-form">
          <strong>方式一：从 .vprofile 备份文件恢复</strong>
          <label>新档案名<input class="input" name="name" maxlength="32" value="恢复的学习档案" required></label>
          <label>选择备份文件<input class="input" name="file" type="file" accept=".vprofile" required></label>
          <button type="submit" class="btn btn-primary btn-sm">恢复并进入</button>
        </form>
        <hr style="border:0;border-top:1px solid var(--rule);margin:8px 0">
        <div>
          <strong>方式二：从旧版 Engel 文件夹一键迁移</strong>
          <p class="book-note">只读复制旧目录的档案、模型与受保护录音，绝不删除原文件。</p>
          <button type="button" class="btn btn-sm" id="welcome-legacy-btn">打开文件夹迁移向导…</button>
        </div>
      </div>`;
    panel.querySelector('#welcome-legacy-btn').onclick = () => openLegacyMigrationModal({
      openModal, showToast, activateFirst: true, onDone: (res) => {
        if (res?.activated_profile) location.replace('/');
      },
    });
    panel.querySelector('#welcome-restore-form').onsubmit = async (e) => {
      e.preventDefault();
      const form = e.currentTarget;
      const file = form.elements.file.files[0];
      if (!file) return;
      if (file.size > 512 * 1024 * 1024) {
        showToast('档案不能超过 512 MiB');
        return;
      }
      form.inert = true;
      try {
        await api.restoreOnboardingProfile({ name: form.elements.name.value.trim(), kind: 'longterm' }, file, true);
        location.replace('/');
      } catch (err) {
        showToast(err.message);
        form.inert = false;
      }
    };
  };

  vp.querySelector('#welcome-custom').onclick = () => {
    panel.innerHTML = `
      <form class="step-card book-form" id="welcome-custom-form">
        <label>学习档案名称<input class="input" name="name" maxlength="32" value="我的学习" required></label>
        <p class="book-note">将创建空白正式档案，你可以直接导入自己的 .vbook 词书或手工录卡。</p>
        <button type="submit" class="btn btn-primary">创建空白档案并进入</button>
      </form>`;
    panel.querySelector('#welcome-custom-form').onsubmit = async (e) => {
      e.preventDefault();
      const form = e.currentTarget;
      form.inert = true;
      try {
        await api.startCustomOnboarding({ name: form.elements.name.value.trim() || '我的学习' });
        location.replace('/');
      } catch (err) {
        showToast(err.message);
        form.inert = false;
      }
    };
  };
}

export async function renderOfficialShelvingWizard({
  lang,
  showToast,
  onFinish,
  onPlacement,
  onManageBooks,
  onLangChanged = () => {},
}) {
  const vp = document.getElementById('viewport');
  vp.innerHTML = `<div class="welcome-screen"><section class="welcome-card"><p class="book-note">正在读取官方词书清单…</p></section></div>`;
  let official;
  try {
    official = await api.getOfficialWordbooks();
  } catch (err) {
    clearOnboardingWizard();
    showToast(`读取官方词书清单失败：${err.message}`);
    onFinish();
    return;
  }

  const books = (official.books || []).filter((b) => b.file_ok);
  if (!books.length) {
    clearOnboardingWizard();
    vp.innerHTML = `
      <div class="welcome-screen">
        <section class="welcome-card">
          <h1 class="welcome-title">档案已就绪</h1>
          <p class="welcome-sub">当前目录暂未内置官方词书包（wordbooks/catalog.json）。你可以前往「管理词书」导入 .vbook 词书，或先进入扉页。</p>
          <div class="welcome-actions">
            <button type="button" class="btn btn-primary" id="wiz-manage">前往管理词书</button>
            <button type="button" class="btn" id="wiz-home">进入扉页</button>
          </div>
        </section>
      </div>`;
    vp.querySelector('#wiz-manage').onclick = () => onManageBooks();
    vp.querySelector('#wiz-home').onclick = () => onFinish();
    return;
  }

  const hasLang = (code) => books.some((b) => b.lang === code);
  const renderStep2 = async (selectedLangs) => {
    const langs = selectedLangs?.length ? selectedLangs : [lang];
    const primaryLang = langs.includes(lang) ? lang : langs[0];
    if (primaryLang !== lang) {
      try {
        const curSettings = await api.getSettings();
        await api.saveSettings({ ...curSettings, current_lang: primaryLang, active_langs: [primaryLang] });
      } catch {
        // non-fatal
      }
      onLangChanged(primaryLang);
    }
    const groups = await Promise.all(
      langs.map(async (code) => {
        const { books: installed } = await api.books(code);
        return {
          code,
          books: installed.filter((b) => b.kind !== 'personal' && b.total > 0),
        };
      }),
    );
    const listHtml = groups.map((g) => `
      <div style="margin-top:8px">
        <div class="book-note"><strong>${g.code === 'de' ? '德语' : '英语'}</strong></div>
        ${g.books.map((b) => `
          <label class="checkbox-row" style="justify-content:space-between;padding:8px 0;border-bottom:1px solid var(--rule)">
            <span style="display:flex;align-items:center;gap:8px">
              <input type="checkbox" data-wiz-book-lang="${esc(g.code)}" value="${esc(b.id)}">
              <strong>${esc(b.title)}</strong>
              <span class="book-note">${b.study_mode === 'recognition' ? '认读' : '默写'} · ${b.total} 词</span>
            </span>
          </label>`).join('')}
      </div>`).join('');
    vp.innerHTML = `
      <div class="welcome-screen">
        <section class="welcome-card" style="max-width:640px">
          <div class="kicker">第二步 · 选择起点</div>
          <h1 class="welcome-title" style="font-size:2rem">官方词书已上架</h1>
          <p class="welcome-sub">所有册子默认关闭每日训练开关，以便完整打通词根族谱与跨册辨析而不淹没每日计划。请勾选你现在想开始训练的级别，或先做一次水平测试。</p>
          <div class="scope-books" id="wiz-books" style="text-align:left;margin:14px 0">
            ${listHtml}
          </div>
          <div class="welcome-actions">
            <button type="button" class="btn btn-primary" id="wiz-start-selected">开启所选并开始学习</button>
            <button type="button" class="btn" id="wiz-placement">先做水平测试，帮我选起点</button>
            <button type="button" class="text-btn" id="wiz-skip">稍后在扉页再选</button>
          </div>
        </section>
      </div>`;

    vp.querySelector('#wiz-skip').onclick = () => {
      clearOnboardingWizard();
      onFinish();
    };
    vp.querySelector('#wiz-placement').onclick = () => {
      clearOnboardingWizard();
      onPlacement();
    };
    vp.querySelector('#wiz-start-selected').onclick = async (e) => {
      const btn = e.currentTarget;
      const byLang = {};
      vp.querySelectorAll('#wiz-books input:checked').forEach((i) => {
        const code = i.dataset.wizBookLang || primaryLang;
        (byLang[code] ||= {})[i.value] = true;
      });
      const codes = Object.keys(byLang);
      if (!codes.length) {
        clearOnboardingWizard();
        onFinish();
        return;
      }
      btn.disabled = true;
      try {
        for (const code of codes) {
          await api.updateBookScope(code, byLang[code]);
        }
        if (!codes.includes(primaryLang)) {
          const next = codes[0];
          await api.saveSettings({ ...await api.getSettings(), current_lang: next, active_langs: [next] });
          onLangChanged(next);
        }
        clearOnboardingWizard();
        onFinish(true);
      } catch (err) {
        showToast(err.message);
        btn.disabled = false;
      }
    };
  };

  vp.innerHTML = `
    <div class="welcome-screen">
      <section class="welcome-card" style="max-width:640px">
        <div class="kicker">第一步 · 一键上架官方词书</div>
        <h1 class="welcome-title" style="font-size:2rem">选择要上架的语种词书</h1>
        <p class="welcome-sub">上架后词书默认关闭每日训练，但可立即查词、浏览完整词根族谱及做水平测试。</p>
        <div class="step-card" style="text-align:left;margin:14px 0">
          ${hasLang('en') ? `<label class="checkbox-row"><input type="checkbox" value="en" data-wiz-lang="en" ${lang === 'en' ? 'checked' : ''}><span><strong>英语官方词书</strong>（${books.filter((b) => b.lang === 'en').length} 册）</span></label>` : ''}
          ${hasLang('de') ? `<label class="checkbox-row"><input type="checkbox" value="de" data-wiz-lang="de" ${lang === 'de' ? 'checked' : ''}><span><strong>德语官方词书</strong>（${books.filter((b) => b.lang === 'de').length} 册）</span></label>` : ''}
        </div>
        <div id="wiz-status" class="book-note" role="status"></div>
        <div class="welcome-actions">
          <button type="button" class="btn btn-primary" id="wiz-shelve">一键上架所选官方词书</button>
          <button type="button" class="text-btn" id="wiz-later">跳过，进入扉页</button>
        </div>
      </section>
    </div>`;

  vp.querySelector('#wiz-later').onclick = () => {
    clearOnboardingWizard();
    onFinish();
  };
  vp.querySelector('#wiz-shelve').onclick = async (e) => {
    const btn = e.currentTarget;
    const status = vp.querySelector('#wiz-status');
    const langs = [...vp.querySelectorAll('[data-wiz-lang]:checked')].map((el) => el.dataset.wizLang || el.value);
    const uids = books
      .filter((b) => langs.includes(b.lang) && b.status === 'not_installed')
      .map((b) => b.book_uid);
    if (!langs.length) {
      showToast('请至少选择一个语种');
      return;
    }
    if (!uids.length) {
      await renderStep2(langs);
      return;
    }
    btn.disabled = true;
    status.textContent = `正在预检 ${uids.length} 册官方词书…`;
    try {
      const preview = await api.previewBatchWordbooks({ official_uids: uids });
      if (!preview.can_apply) {
        status.textContent = preview.pending_error || '预检发现冲突，请前往「管理词书」查看详情。';
        btn.disabled = false;
        return;
      }
      await api.startBatchWordbooks({
        official_uids: uids,
        fingerprint: preview.fingerprint,
        initial_enabled: false,
      });
      while (btn.isConnected) {
        await new Promise((r) => setTimeout(r, 600));
        const job = await api.getBatchWordbooksStatus();
        if (job.state === 'running') {
          const done = Math.min(job.completed + 1, job.total || uids.length);
          status.textContent = `正在上架第 ${done} / ${job.total || uids.length} 册：${job.current_title || '准备中…'}`;
          continue;
        }
        if (job.state === 'failed') {
          status.textContent = job.error || '上架失败，请稍后重试。';
          btn.disabled = false;
          return;
        }
        if (job.state !== 'completed') throw new Error('上架状态已变更，请回书架核对');
        break;
      }
      if (!btn.isConnected) return;
      await renderStep2(langs);
    } catch (err) {
      status.textContent = err.message;
      btn.disabled = false;
    }
  };
}
