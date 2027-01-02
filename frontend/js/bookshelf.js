import { api } from './api.js';
import { esc, openBookTools } from './catalog.js';
import { bindRemoval } from './library.js';
import { copyTextToClipboard, editableBook } from './shared.js';

function readPackageBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || '').split(',')[1] || '');
    reader.onerror = () => reject(reader.error || new Error('读取文件失败'));
    reader.readAsDataURL(file);
  });
}

const OFFICIAL_STATUS_LABELS = {
  not_installed: '未安装',
  up_to_date: '已是最新',
  upgrade_available: '可升级',
  installed_newer: '本地版本更高',
  file_invalid: '文件缺失',
};

function openBatchPreviewModal(openModal, title, count, { prepare, onConfirm, showToast, defaultDisabled }) {
  openModal(title, `
    <div class="book-form" role="status" id="batch-preparing">
      <strong>正在预检 ${count} 册词书…</strong>
      <progress aria-label="正在预检" style="width:100%;accent-color:var(--pine)"></progress>
      <div class="book-note">正在核对版本、已有词条和学习记录。多册预检可能需要几分钟，确认执行前不会修改档案。</div>
    </div>`, async (body, close) => {
    const pending = body.querySelector('#batch-preparing');
    const dialog = body.closest('dialog');
    const active = () => pending.isConnected && dialog.open;
    try {
      const payload = await prepare();
      if (!active()) return;
      const preview = await api.previewBatchWordbooks(payload);
      if (!active()) return;
      renderBatchPreview(body, close, preview, {
        defaultDisabled: defaultDisabled ?? preview.items.some(i => i.action === 'create'),
        showToast,
        onConfirm: (initialEnabled, progress) => onConfirm({
          ...payload, fingerprint: preview.fingerprint,
          ...(initialEnabled === false ? { initial_enabled: false } : {}),
        }, progress),
      });
    } catch (err) {
      if (!active()) return;
      pending.id = 'batch-preview-error';
      pending.setAttribute('role', 'alert');
      pending.textContent = `预检失败，未修改档案：${err.message}`;
    }
  });
}

function renderBatchPreview(body, close, preview, { onConfirm, showToast, defaultDisabled }) {
  const rows = (preview.items || []).map((item) => {
    const actionLabel = item.action === 'roots_only' ? '更新词根索引' : item.action === 'upgrade' ? `升级 ${item.installed_version || '旧版'} → ${item.incoming_version || '新版'}` : '新建词书';
    const note = item.error
      ? `<span class="voice-missing">${esc(item.error)}</span>`
      : item.blocked_count
        ? `<span class="voice-missing">冲突 ${item.blocked_count} 项，请先交卷或处理冲突</span>`
        : `${esc(actionLabel)} · 预计新建 ${item.expected_new} · 复用 ${item.expected_existing}`;
    return `<div class="import-preview-row">
      <div style="flex:1"><strong>${esc(item.title)}</strong> <span class="book-note">(${esc(item.label)})</span>
        <div class="book-note">${note}</div></div>
    </div>`;
  }).join('');

  body.innerHTML = `
    <div class="book-form">
      <p class="book-note">正式执行前将自动锁定档案写入并生成升级前 .vprofile 备份快照；如中途失败将自动回滚，若异常中断下次启动可一键回退。</p>
      ${preview.pending_error ? `<div class="onboarding-banner danger">${esc(preview.pending_error)}</div>` : ''}
      <div style="max-height:40vh;overflow:auto">${rows}</div>
      <div id="batch-progress" class="book-note" role="status"></div>
      ${defaultDisabled ? '<label class="checkbox-row"><input type="checkbox" id="batch-initial-enabled">上架后立即开启每日训练（不勾选则仅用于查词、词根与水平测试）</label>' : ''}
      <div class="toolbar-group" style="justify-content:flex-end">
        <button type="button" class="btn" data-cancel>取消</button>
        <button type="button" class="btn btn-primary" id="batch-confirm" ${preview.can_apply ? '' : 'disabled'}>确认执行</button>
      </div>
    </div>`;
  const cancel = body.querySelector('[data-cancel]');
  cancel.onclick = close;
  body.querySelector('#batch-confirm').onclick = async (e) => {
    const btn = e.currentTarget;
    const progress = body.querySelector('#batch-progress');
    btn.disabled = cancel.disabled = true;
    btn.textContent = '执行中…';
    const initialEnabled = defaultDisabled ? Boolean(body.querySelector('#batch-initial-enabled')?.checked) : null;
    try {
      await onConfirm(initialEnabled, (text) => { progress.textContent = text; });
      if (btn.isConnected) close();
    } catch (err) {
      progress.textContent = err.message;
      showToast(err.message);
      btn.disabled = cancel.disabled = false;
      btn.textContent = '重试';
    }
  };
}

export function renderPendingUpgradeBanner(container, pending, { openModal, showToast, onChanged }) {
  if (!container || !pending) return;
  const targets = Array.isArray(pending.targets) ? pending.targets.length : 0;
  container.innerHTML = `
    <div class="onboarding-banner danger" style="margin-bottom:10px">
      <strong>检测到上次词书批量升级未正常完成</strong>
      <div class="book-note">涉及 ${targets} 本词书。建议立即从升级前自动备份恢复为新档案并切换，以免新旧数据混杂。</div>
      <div class="toolbar-group" style="margin-top:8px">
        <button type="button" class="btn btn-sm btn-primary" data-upgrade-rollback ${pending.backup_exists ? '' : 'disabled'}>回退至升级前备份</button>
        <button type="button" class="btn btn-sm" data-upgrade-dismiss>仅忽略提示</button>
      </div>
    </div>`;

  container.querySelector('[data-upgrade-rollback]')?.addEventListener('click', () => {
    openModal('回退至升级前备份', `
      <form class="book-form" id="rollback-form">
        <p class="book-note">将从升级前快照恢复出一个完整新档案并切换进入，当前状态不会被删除。</p>
        <label>新档案名<input class="input" name="name" maxlength="32" required value="升级前回退档案"></label>
        <label class="checkbox-row"><input type="checkbox" name="dismiss" checked>回退后清除未完成升级提示</label>
        <button type="submit" class="btn btn-primary btn-sm">确认回退</button>
      </form>`, (body, close) => {
      body.querySelector('#rollback-form').onsubmit = async (e) => {
        e.preventDefault();
        const form = e.currentTarget;
        form.inert = true;
        try {
          const { profile } = await api.rollbackWordbookUpgrade({
            name: form.elements.name.value.trim(),
            kind: 'longterm',
            dismiss: form.elements.dismiss.checked,
          });
          await api.switchProfile(profile.id);
          close();
          location.replace('/');
        } catch (err) {
          showToast(err.message);
          form.inert = false;
        }
      };
    });
  });

  container.querySelector('[data-upgrade-dismiss]')?.addEventListener('click', async () => {
    if (!confirm('确认已检查词书状态，仅清除未完成升级提示？')) return;
    try {
      await api.dismissWordbookUpgrade();
      showToast('已清除升级提示');
      onChanged();
    } catch (err) {
      showToast(err.message);
    }
  });
}

export function renderBookshelfPanel({
  el,
  catalog,
  lang,
  seq,
  getViewSeq,
  state,
  levelOptions,
  editBook,
  reload,
  refreshLibraryList,
  startStudy,
  renderPractice,
  openModal,
  showToast,
}) {
  const { books } = catalog;
  const groups = Object.entries({personal:'个人词本', custom:'自建词书', official:'官方词书', external:'第三方词书', mixed:'历史混装', system:'系统词书'});
  const picked = new Set([...el.querySelectorAll('[data-pick]:checked')].map((x) => x.value));
  el.innerHTML = `
    <div id="shelf-upgrade-banner"></div>
    <div id="shelf-mixed-banner"></div>
    <div class="toolbar"><strong>我的书架 · ${books.length} 本</strong><div class="toolbar-group">
      <input id="shelf-vbook-input" type="file" accept=".vbook" multiple hidden>
      <button type="button" class="btn btn-sm" id="shelf-import-vbook">导入 .vbook（可多选）</button>
      <button class="text-btn accent" data-new>＋ 新建词书</button>
      <button class="text-btn" data-practice>自由训练</button>
      <button class="btn btn-sm" data-study>开始训练 →</button>
    </div></div>
    <div id="shelf-official-box" class="shelf-official-box"></div>
    <div class="book-note">录卡可写入个人词本和自建词书。整本 .vbook 按书号独立上架或升级，同一义项跨册共享学习进度。训练开关和等级决定出题范围。</div>
    <div class="toolbar"><label class="checkbox-row"><input type="checkbox" data-select-all>全选可移除词书</label>
      <button type="button" class="btn btn-sm btn-danger" data-bulk-remove disabled>移除所选</button></div>
    ${groups.map(([origin, title]) => {
      const rows = books.filter(b => b.origin === origin);
      if (!rows.length) return '';
      return `<section class="shelf-group" data-origin="${origin}"><h3>${title} <small>${rows.length}</small></h3>
      ${rows.map((b) => `<div class="shelf-row" data-book="${esc(b.id)}">
      <label class="shelf-title">${b.kind !== 'personal' ? `<input type="checkbox" data-pick value="${esc(b.id)}" ${picked.has(b.id) ? 'checked' : ''}>` : '<span class="book-fixed">保留</span>'}
        ${esc(b.title)}${b.study_mode === 'recognition' ? ' · 认读' : ''}</label>
      <label class="checkbox-row"><input type="checkbox" role="switch" data-training ${b.enabled ? 'checked' : ''} aria-label="${esc(b.title)} 参加训练">训练</label>
      <span class="book-note">已练 ${b.studied} / ${b.total}</span>
      <select class="inline-select" aria-label="${esc(b.title)} 训练等级">${levelOptions(b.level)}</select>
      <button class="text-btn" data-browse>查看 ${b.total} 词</button>
      <button class="text-btn" data-exchange>${editableBook(b) ? '导出与补全' : '导出'}</button>
      ${editableBook(b) ? '<button class="text-btn" data-edit>编辑</button>' : ''}
      ${b.source ? `<div class="book-note shelf-source">${esc(b.source)}</div>` : ''}
    </div>`).join('')}</section>`;
    }).join('')}`;

  bindRemoval(el, books, lang, openModal, (ids) => {
    if (seq !== getViewSeq()) return;
    if (ids.includes(state.captureBook)) state.captureBook = '';
    showToast(`已移除 ${ids.length} 本词书，学习进度保留`);
    reload(ids.includes(state.libBook) ? '' : state.libBook);
  }, showToast);

  const personal = books.find((b) => b.kind === 'personal');
  const personalButton = document.getElementById('lib-personal');
  if (personalButton) {
    personalButton.disabled = !personal;
    personalButton.textContent = personal?.title || '个人词本';
    personalButton.onclick = () => {
      state.libLevel = state.libQuery = '';
      reload(personal.id, false);
    };
  }
  el.querySelector('[data-new]').onclick = () => editBook(null, id => reload(id));
  el.querySelector('[data-study]').onclick = () => startStudy(false);
  el.querySelector('[data-practice]').onclick = () => renderPractice(state.libBook === 'unfiled' ? '' : state.libBook);

  // External multi-select .vbook batch import
  const vbookInput = el.querySelector('#shelf-vbook-input');
  el.querySelector('#shelf-import-vbook').onclick = () => vbookInput.click();
  vbookInput.onchange = async () => {
    const files = Array.from(vbookInput.files || []);
    vbookInput.value = '';
    if (!files.length) return;
    if (files.length > 32) {
      showToast('单次最多选择 32 本 .vbook 词书包');
      return;
    }
    openBatchPreviewModal(openModal, `批量导入 ${files.length} 本 .vbook 词书`, files.length, {
      showToast,
      async prepare() {
        const vbooks = [];
        for (const file of files) {
          if (file.size > 16 * 1024 * 1024) throw new Error(`「${file.name}」超过 16 MiB 上限`);
          vbooks.push({ filename: file.name, data: await readPackageBase64(file) });
        }
        return { vbooks };
      },
      async onConfirm(payload) {
        const out = await api.applyBatchWordbooks(payload);
        showToast(`已处理 ${out.results.length} 本词书包（已生成升级前备份）`);
        reload();
      },
    });
  };

  el.querySelectorAll('[data-book]').forEach(row => {
    const book = books.find(b => b.id === row.dataset.book);
    const toggle = row.querySelector('[data-training]');
    const level = row.querySelector('select');
    toggle.onchange = level.onchange = async () => {
      toggle.disabled = level.disabled = true;
      try {
        await api.saveBook({ id: book.id, title: book.title, lang: book.lang, level: level.value, enabled: toggle.checked });
        book.enabled = Number(toggle.checked);
        book.level = level.value;
        if (seq === getViewSeq()) {
          showToast(toggle.checked ? `已启用 · ${level.selectedOptions[0].text}` : '已暂停，学习进度保留');
          await refreshLibraryList(seq);
        }
      } catch (err) {
        toggle.checked = !!book.enabled;
        level.value = book.level;
        showToast(err.message);
      } finally {
        toggle.disabled = level.disabled = false;
      }
    };
    row.querySelector('[data-browse]').onclick = () => reload(book.id, false);
    row.querySelector('[data-exchange]').onclick = () => openBookTools(book, openModal, showToast, copyTextToClipboard);
    row.querySelector('[data-edit]')?.addEventListener('click', () => editBook(book, id => reload(id)));
  });

  // Load official wordbook catalog status & safety banners asynchronously
  api.getOfficialWordbooks().then((official) => {
    if (seq !== getViewSeq() || !el.isConnected) return;
    renderPendingUpgradeBanner(el.querySelector('#shelf-upgrade-banner'), official.pending_upgrade, {
      openModal,
      showToast,
      onChanged: () => reload(),
    });
    const mixed = (official.legacy_mixed_books || []).filter((m) => m.lang === lang);
    const mixedSlot = el.querySelector('#shelf-mixed-banner');
    if (mixed.length && mixedSlot) {
      mixedSlot.innerHTML = `<div class="onboarding-banner warn" style="margin-bottom:10px">
        <strong>历史混装提示：</strong>检测到「${esc(mixed.map((m) => m.title).join('、'))}」中曾导入旧版整册词书。为保护学习进度，系统不会自动拆书；你可保留原状继续学习，或先备份进度后按新版独立重新上架。
      </div>`;
    }
    const officialBox = el.querySelector('#shelf-official-box');
    const items = (official.books || []).filter((b) => b.lang === lang);
    if (!officialBox || !items.length) return;
    const installable = items.filter((b) => b.status === 'not_installed' && b.file_ok).map((b) => b.book_uid);
    const upgradeable = items.filter((b) => b.status === 'upgrade_available' && b.file_ok).map((b) => b.book_uid);

    const runOfficial = (uids, title, defaultDisabled) =>
      openBatchPreviewModal(openModal, title, uids.length, {
        prepare: () => ({ official_uids: uids }),
        defaultDisabled,
        showToast,
        async onConfirm(payload, setProgress) {
          setProgress(`正在启动批量任务（共 ${uids.length} 册）…`);
          await api.startBatchWordbooks(payload);
          let job;
          while (true) {
            await new Promise((r) => setTimeout(r, 500));
            job = await api.getBatchWordbooksStatus();
            if (job.state === 'running') {
              const idx = Math.min(job.completed + 1, job.total || uids.length);
              setProgress(`正在处理第 ${idx} / ${job.total || uids.length} 册：${job.current_title || '准备中…'}`);
              continue;
            }
            if (job.state === 'failed') throw new Error(job.error || '批量处理失败');
            if (job.state !== 'completed') throw new Error('批量任务状态已变更，请刷新书架核对');
            break;
          }
          const count = job?.result?.results?.length ?? uids.length;
          showToast(`已处理 ${count} 本官方词书`);
          reload();
        },
      });

    officialBox.innerHTML = `
      <details class="step-card" ${installable.length || upgradeable.length ? 'open' : ''} style="margin:8px 0">
        <summary><strong>官方词书（${lang.toUpperCase()}）</strong> · 共 ${items.length} 册${installable.length ? ` · 待上架 ${installable.length}` : ''}${upgradeable.length ? ` · 可升级 ${upgradeable.length}` : ''}</summary>
        <div class="toolbar-group" style="margin:8px 0">
          ${installable.length ? `<button type="button" class="btn btn-sm btn-primary" data-official-all-new>一键上架全部未装（默认关训练）</button>` : ''}
          ${upgradeable.length ? `<button type="button" class="btn btn-sm btn-primary" data-official-all-up>一键安全升级（${upgradeable.length} 册）</button>` : ''}
        </div>
        <div class="official-list">
          ${items.map((b) => `
            <div class="profile-line" style="justify-content:space-between;flex-wrap:wrap;gap:6px;padding:4px 0;border-top:1px solid var(--rule)">
              <span><strong>${esc(b.title)}</strong> <span class="book-note">${b.status === 'upgrade_available' && b.installed_version ? `v${esc(b.installed_version)} → ` : ''}v${esc(b.version)} · ${b.entry_count} 词 · ${esc(OFFICIAL_STATUS_LABELS[b.status] || b.status)}</span></span>
              ${(b.status === 'not_installed' || b.status === 'upgrade_available') && b.file_ok
                ? `<button type="button" class="text-btn accent" data-official-one="${esc(b.book_uid)}" data-official-status="${esc(b.status)}">${b.status === 'upgrade_available' ? '升级' : '上架'}</button>`
                : ''}
            </div>`).join('')}
        </div>
      </details>`;

    officialBox.querySelector('[data-official-all-new]')?.addEventListener('click', () =>
      runOfficial(installable, `一键上架 ${installable.length} 本官方词书`, true));
    officialBox.querySelector('[data-official-all-up]')?.addEventListener('click', () =>
      runOfficial(upgradeable, `一键安全升级 ${upgradeable.length} 本官方词书`, false));
    officialBox.querySelectorAll('[data-official-one]').forEach((btn) => {
      btn.onclick = () => runOfficial(
        [btn.dataset.officialOne],
        btn.dataset.officialStatus === 'upgrade_available' ? '升级官方词书' : '上架官方词书',
        btn.dataset.officialStatus === 'not_installed',
      );
    });
  }).catch(() => {});
}
