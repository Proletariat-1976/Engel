import { api } from './api.js';
import { esc } from './catalog.js';

function formatAudioPreview(preview) {
  const entries = Object.entries(preview || {});
  if (!entries.length) return '<div class="book-note">未检测到外部命令项。</div>';
  return `<div class="legacy-cmd-list">${entries.map(([lang, spec]) => {
    const cmd = Array.isArray(spec?.command) ? spec.command.join(' ') : String(spec?.command ?? '');
    const timeout = spec?.timeout ? `（超时 ${esc(spec.timeout)} 秒）` : '';
    return `<div class="legacy-cmd-row"><strong>${esc(lang)}</strong>：<code>${esc(cmd)}</code>${timeout}</div>`;
  }).join('')}</div>`;
}

export function renderPendingAudioConfigCard(container, pending, { showToast, onResolved = () => {} } = {}) {
  if (!container) return;
  if (!pending || !pending.present) {
    container.hidden = true;
    container.innerHTML = '';
    return;
  }
  container.hidden = false;
  container.innerHTML = `
    <div class="onboarding-banner warn">
      <strong>待二次确认的外部语音命令配置（audio.migrated.pending.json）</strong>
      <p class="book-note">迁移过程未自动启用该外部程序配置。请逐项核对以下将被执行的命令，确认可信后再启用。</p>
      ${pending.error ? `<div class="book-note voice-missing">${esc(pending.error)}</div>` : formatAudioPreview(pending.preview)}
      <div class="book-note">SHA-256：<code>${esc(String(pending.sha256 || '').slice(0, 16))}…</code></div>
      <div class="toolbar-group" style="margin-top:8px">
        <button type="button" class="btn btn-sm btn-primary" data-confirm-audio="yes" ${pending.valid ? '' : 'disabled'}>确认信任并启用</button>
        <button type="button" class="btn btn-sm" data-confirm-audio="no">放弃并删除</button>
      </div>
    </div>`;

  const btns = container.querySelectorAll('[data-confirm-audio]');
  btns.forEach((btn) => {
    btn.onclick = async () => {
      const activate = btn.dataset.confirmAudio === 'yes';
      if (activate && !confirm('确定信任并启用上述外部语音命令？它们会在朗读时由本机执行。')) return;
      btns.forEach((b) => { b.disabled = true; });
      try {
        const res = await api.confirmPendingAudioConfig(pending.sha256, activate);
        showToast(activate ? '已启用迁移的外部语音命令配置' : '已放弃并移除待确认配置');
        container.hidden = true;
        container.innerHTML = '';
        onResolved(res);
      } catch (err) {
        showToast(err.message);
        btns.forEach((b) => { b.disabled = false; });
      }
    };
  });
}

export function openLegacyMigrationModal({ openModal, showToast, onDone = () => {}, activateFirst = false }) {
  openModal('从旧版 Engel 文件夹一键迁移', `
    <div class="legacy-migration-form">
      <p class="book-note">仅以只读方式扫描并复制选中的档案与资源，绝不会修改或删除旧文件夹中的任何文件。</p>
      <div class="profile-line">
        <input id="legacy-path" class="input" placeholder="输入或选择旧版 Engel 目录（或其中的 data 目录）" autocomplete="off">
        <button type="button" class="btn btn-sm" id="legacy-pick">浏览…</button>
        <button type="button" class="btn btn-sm btn-primary" id="legacy-scan">只读扫描</button>
      </div>
      <div id="legacy-status" class="book-note" role="status"></div>
      <div id="legacy-preview"></div>
      <div id="legacy-result"></div>
    </div>`, (body, close) => {
    const pathInput = body.querySelector('#legacy-path');
    const pickBtn = body.querySelector('#legacy-pick');
    const scanBtn = body.querySelector('#legacy-scan');
    const statusEl = body.querySelector('#legacy-status');
    const previewEl = body.querySelector('#legacy-preview');
    const resultEl = body.querySelector('#legacy-result');
    let scanned = null;

    pickBtn.onclick = async () => {
      pickBtn.disabled = true;
      try {
        const { path } = await api.pickFolder();
        if (path) {
          pathInput.value = path;
          scanBtn.click();
        }
      } catch (err) {
        showToast(err.message);
      } finally {
        pickBtn.disabled = false;
      }
    };

    scanBtn.onclick = async () => {
      const sourcePath = pathInput.value.trim();
      if (!sourcePath) {
        statusEl.textContent = '请先输入或选择旧版 Engel 文件夹。';
        return;
      }
      scanBtn.disabled = true;
      previewEl.innerHTML = '';
      resultEl.innerHTML = '';
      statusEl.textContent = '正在只读扫描旧目录…';
      try {
        scanned = await api.inspectLegacyFolder(sourcePath);
        statusEl.textContent = `已识别数据目录：${scanned.source_data_dir}`;
        const profRows = (scanned.profiles || []).map((p, idx) => `
          <div class="import-preview-row" data-legacy-prof="${idx}">
            <label class="checkbox-row" style="flex:1 1 13rem">
              <input type="checkbox" data-prof-pick ${p.healthy ? 'checked' : 'disabled'}>
              <span><strong>${esc(p.name)}</strong> · ${p.healthy ? `${p.entry_count} 词 · ${p.review_count} 条复习 · ${p.book_count} 本词书` : `<span class="voice-missing">${esc(p.error)}</span>`}</span>
            </label>
            ${p.healthy ? `<label class="book-note" style="display:flex;align-items:center;gap:6px">新档案名<input class="input" data-prof-name maxlength="32" value="${esc(p.suggested_name)}" style="width:12rem"></label>` : ''}
            ${p.has_legacy_mixed ? '<div class="book-note">提示：检测到历史混装词书，将原样迁移，不会自动拆书。</div>' : ''}
          </div>`).join('') || '<div class="book-note">未发现可迁移的学习档案。</div>';

        const audioCfg = scanned.audio_config || {};
        previewEl.innerHTML = `
          <div class="step-card" style="margin-top:10px">
            <strong>学习档案</strong>
            ${profRows}
          </div>
          <div class="step-card" style="margin-top:10px">
            <strong>可选资源与配置（仅复制，不删原文件）</strong>
            <label class="checkbox-row">
              <input type="checkbox" id="legacy-copy-models" ${scanned.models.count ? 'checked' : 'disabled'}>
              <span>离线语音/翻译模型：${scanned.models.count} 个文件（约 ${Number(scanned.models.mb || 0).toFixed(1)} MB）</span>
            </label>
            <label class="checkbox-row">
              <input type="checkbox" id="legacy-copy-recordings" ${scanned.recordings.count ? 'checked' : 'disabled'}>
              <span>旧版受保护录音（含来源不明旧音频，跳过 Kokoro 缓存）：${scanned.recordings.count} 个文件（约 ${Number(scanned.recordings.mb || 0).toFixed(1)} MB，复制到受保护的 recordings/）</span>
            </label>
            ${audioCfg.present ? `
              <label class="checkbox-row">
                <input type="checkbox" id="legacy-stage-audio-cfg">
                <span>暂存旧版外部语音命令配置（<code>audio.json</code>）—— <strong>默认不启用，迁移后须二次确认</strong></span>
              </label>
              ${audioCfg.valid ? formatAudioPreview(audioCfg.preview) : `<div class="book-note voice-missing">${esc(audioCfg.error)}</div>`}
            ` : '<div class="book-note">旧目录未包含外部语音命令配置（audio.json）。</div>'}
          </div>
          <div class="toolbar-group" style="margin-top:12px;justify-content:flex-end">
            <button type="button" class="btn" data-legacy-cancel>取消</button>
            <button type="button" class="btn btn-primary" id="legacy-apply">开始复制迁移</button>
          </div>`;

        previewEl.querySelector('[data-legacy-cancel]').onclick = close;
        const applyBtn = previewEl.querySelector('#legacy-apply');
        applyBtn.onclick = async () => {
          const profiles = [];
          previewEl.querySelectorAll('[data-legacy-prof]').forEach((row) => {
            const idx = Number(row.dataset.legacyProf);
            const p = scanned.profiles[idx];
            const pick = row.querySelector('[data-prof-pick]');
            if (!pick?.checked || !p?.healthy) return;
            const nameInput = row.querySelector('[data-prof-name]');
            profiles.push({
              id: p.id,
              target_name: (nameInput?.value || p.suggested_name).trim(),
              kind: p.kind,
            });
          });
          const copyModels = Boolean(previewEl.querySelector('#legacy-copy-models')?.checked);
          const copyRecordings = Boolean(previewEl.querySelector('#legacy-copy-recordings')?.checked);
          const stageAudioCfg = Boolean(previewEl.querySelector('#legacy-stage-audio-cfg')?.checked);
          if (!profiles.length && !copyModels && !copyRecordings && !stageAudioCfg) {
            showToast('请至少选择一项要迁移的内容');
            return;
          }
          applyBtn.disabled = true;
          applyBtn.textContent = '正在复制迁移…';
          statusEl.textContent = '正在复制迁移，请勿关闭窗口…';
          try {
            const res = await api.applyLegacyMigration({
              source_path: scanned.source_data_dir,
              profiles,
              copy_models: copyModels,
              copy_recordings: copyRecordings,
              stage_audio_config: stageAudioCfg,
              activate_profile: activateFirst,
            });
            const summary = [
              `已迁移档案 ${res.migrated_profiles.length} 个`,
              `模型复制 ${res.copied_models} 个（跳过 ${res.skipped_models}）`,
              `受保护录音复制 ${res.copied_recordings} 个（跳过 ${res.skipped_recordings}）`,
            ].join(' · ');
            statusEl.textContent = '迁移完成（旧目录未作任何修改）。';
            resultEl.innerHTML = `
              <div class="step-card" style="margin-top:10px">
                <strong style="color:var(--ok)">${esc(summary)}</strong>
                ${(res.warnings || []).map((w) => `<div class="book-note" style="color:var(--warn)">${esc(w)}</div>`).join('')}
                <div id="legacy-pending-audio"></div>
                <div class="toolbar-group" style="margin-top:10px">
                  ${res.activated_profile ? '<button type="button" class="btn btn-primary btn-sm" id="legacy-reload">立即进入迁移档案</button>' : (res.migrated_profiles.length ? `<button type="button" class="btn btn-primary btn-sm" id="legacy-switch-first">切换到「${esc(res.migrated_profiles[0].name)}」</button>` : '')}
                  <button type="button" class="btn btn-sm" id="legacy-done">完成</button>
                </div>
              </div>`;
            previewEl.innerHTML = '';
            if (res.pending_audio_config) {
              renderPendingAudioConfigCard(resultEl.querySelector('#legacy-pending-audio'), res.pending_audio_config, { showToast });
            }
            resultEl.querySelector('#legacy-reload')?.addEventListener('click', () => location.replace('/'));
            resultEl.querySelector('#legacy-switch-first')?.addEventListener('click', async () => {
              try {
                await api.switchProfile(res.migrated_profiles[0].id);
                location.replace('/');
              } catch (err) {
                showToast(err.message);
              }
            });
            resultEl.querySelector('#legacy-done')?.addEventListener('click', () => {
              close();
              onDone(res);
            });
            onDone(res);
          } catch (err) {
            statusEl.textContent = err.message;
            applyBtn.disabled = false;
            applyBtn.textContent = '重试复制迁移';
          }
        };
      } catch (err) {
        statusEl.textContent = err.message;
      } finally {
        scanBtn.disabled = false;
      }
    };
  });
}
