import { api } from './api.js';

export function esc(str) {
  return String(str ?? '')
    .replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;').replaceAll("'", '&#39;');
}

const firstText = (...values) => values.find(value => typeof value === 'string' && value.trim())?.trim() || '';

// Display fallback is deliberately broader than the bridge required to study a card.
export const displayGloss = entry => firstText(entry.gloss_en, entry.extra_fields?.gloss_en,
  entry.gloss_bridge, entry.gloss_zh, entry.gloss_l2);
export const displayTranslation = example => firstText(example.translation_en, example.translation_zh, example.translation);

// Keep the original payload and the server's choices together. Discard late reads
// or previews after edits, even when the user switches back to the same book.
export function bindBatch({ lang, showToast, study, browse, renderNotes }) {
  const byId = id => document.getElementById(id);
  const raw = byId('imp-raw-text');
  const book = byId('capture-book');
  const domain = byId('imp-domain');
  const level = byId('imp-level');
  const slot = byId('batch-preview-slot');
  const fileInput = byId('imp-file-input');
  const language = byId('imp-lang');
  const label = byId('imp-file-name');
  const formats = label.textContent;
  const preview = byId('btn-imp-preview');
  let revision = 0;

  function invalidate() {
    revision++;
    if (slot.hasChildNodes()) slot.innerHTML = '<p class="book-note">导入条件已变，请重新解析并预览。</p>';
    preview.disabled = false;
  }
  [book, level, language].forEach(el => el.addEventListener('change', invalidate));
  domain.addEventListener('input', invalidate);
  raw.addEventListener('input', () => { label.textContent = formats; invalidate(); });
  byId('btn-imp-clear').onclick = () => {
    invalidate();
    raw.value = '';
    label.textContent = formats;
    slot.replaceChildren();
    raw.focus();
  };
  byId('btn-pick-file').onclick = () => fileInput.click();
  fileInput.onchange = async () => {
    const file = fileInput.files[0];
    if (!file) return;
    fileInput.value = '';
    invalidate();
    const current = revision;
    try {
      if (file.size > 16 * 1024 * 1024) throw new Error('词书文件不能超过 16 MiB');
      const binary = /\.vbook$/i.test(file.name);
      if (binary) {
        showToast('整本 .vbook 词书包已移至「管理词书」，请前往书架批量导入或升级');
        return;
      }
      const data = await file.text();
      if (!slot.isConnected || current !== revision) return;
      if (!data) throw new Error('文件为空');
      raw.value = data;
      label.textContent = file.name;
      runPreview();
    } catch (err) { showToast(`读取文件失败：${err.message}`); }
  };

  async function runPreview(reviseFields = false) {
    if (!raw.value.trim()) return showToast('请粘贴词表或选择文件');
    const current = ++revision;
    const choice = book.value;
    const data = {
      default_lang: lang, raw_text: raw.value,
      book_id: choice, domain: domain.value.trim(), level: level.value,
      ...(reviseFields === true ? {revise_fields:true} : {}),
    };
    const valid = () => slot.isConnected && revision === current && language.value === lang && book.value === choice &&
      domain.value.trim() === data.domain && level.value === data.level && raw.value === data.raw_text;
    preview.disabled = true;
    slot.innerHTML = '<p class="book-note">正在匹配本地义项…</p>';
    try {
      const res = await api.previewBatchImport(data);
      if (!valid()) return;
      const target = res.target_book;
      const title = target ? `${target.action === 'restore' ? '恢复原册：' : target.action === 'create' ? '新建：' : ''}${target.title}` : book.selectedOptions[0].text;
      renderPreview(slot, res, title, renderNotes, async (selections, skipStage0) => {
        if (!valid()) return invalidate();
        const panel = book.closest('.page-wrap');
        panel.inert = true;
        try {
          const out = await api.commitBatchImport({ ...data, selections, fingerprint: res.fingerprint,
            skip_duplicates: true, skip_stage0: skipStage0 });
          if (!valid()) return;
          const queuedNote = out.audio_queued > 0 ? ` · 语音排队 ${out.audio_queued}` : '';
          const summary = res.root_summary?.only ? '已更新当前档案的词根索引。' : `新建 ${out.imported_count} · 新关联 ${out.linked_count} · 更新 ${out.updated_count} · 补充例句 ${out.added_examples} · 退休 ${out.retired_examples || 0} · 恢复 ${out.restored_examples || 0} · 冲突未导入 ${out.blocked_count || 0} · 待补全 ${out.pending_count}${queuedNote} · 错误 ${out.error_count}`;
          slot.innerHTML = `<div class="step-card">
            <strong style="color:var(--ok)">${esc(summary)}</strong>
            ${importIssues(out.warnings, '导入提醒', 'warn')}
            ${out.pending_count ? '<div class="book-note">待补全的词可以听读，补上释义后才会参与训练。在词库的「导出与补全」中可复制提示词。</div>' : ''}
            <div class="toolbar-group"><button id="btn-imp-go-lib" class="btn btn-primary">查看词库</button>
              <button id="btn-imp-go-study" class="btn">开始当前范围训练</button></div></div>`;
          byId('btn-imp-go-lib').onclick = () => browse(out.book_id);
          byId('btn-imp-go-study').onclick = study;
          slot.scrollIntoView({ block: 'nearest' });
        } catch (err) {
          if (valid()) {
            invalidate();
            slot.textContent = `${err.message} 请重新预览后再导入。`;
          }
        } finally { panel.inert = false; }
      });
      if (res.can_revise_fields) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'text-btn';
        btn.textContent = data.revise_fields ? '返回保守导入预览' : '预览同来源的释义、音标与词形修订';
        btn.onclick = () => runPreview(!data.revise_fields);
        slot.prepend(btn);
      }
      slot.scrollIntoView({ block: 'start' });
    } catch (err) {
      if (valid()) slot.textContent = `解析失败：${err.message}`;
    } finally { if (current === revision) preview.disabled = false; }
  }
  preview.onclick = runPreview;
}

const FORMAT_LABELS = {
  txt_blocks: 'TXT 词块', quick_lines: '极简词表', mixed_txt: '混合 TXT', word_list: '单词清单',
  json: 'JSON / JSONL', csv: 'CSV', vbook: '词书包', empty: '空内容',
};

function importIssues(rows, title, color) {
  if (!rows?.length) return '';
  return `<details ${rows.length < 4 ? 'open' : ''} style="color:var(--${color});font-size:.86rem">
    <summary style="cursor:pointer">${title} · ${rows.length}</summary>
    <div style="max-height:10rem;overflow:auto">${rows.map(e => {
      const where = e.line_number ? `第 ${e.line_number} 行` : e.block_index ? `第 ${e.block_index} 块` : '词表';
      return `<div>${esc(where)} ${esc(e.headword_hint)}：${esc(e.reason)}</div>`;
    }).join('')}</div></details>`;
}

function previewRow(entry, i, selected, renderNotes) {
  const { headword, _pick, _choices, _conflicts, _pending } = entry;
  const multi = entry._bare && _choices.length > 1;
  const options = [..._choices];
  if (_pick === 'new') options.unshift({ uid: 'new', gloss_zh: _pending ? '待补全' : '新建义项' });
  const examples = (entry.contexts || []).filter(c => c.sentence?.trim() && c.sentence.trim() !== '___' &&
    !/^(?:bare|holdout):/.test(c.id || ''));
  const info = [entry.pos, entry.domain, entry.cefr_level, examples.length && `${examples.length} 条例句`].filter(Boolean);
  const changes = entry._example_changes;
  if (changes) info.push(`例句：新增 ${changes.add}、退休 ${changes.retire}、恢复 ${changes.restore}`);
  if (entry._field_changes?.length) info.push(`将修订字段：${entry._field_changes.join('、')}`);
  if (entry.sense_uid) info.push(entry.sense_uid);
  if (entry._blocked) info.push('已阻止导入，原内容和进度不变');
  else if (_pick === 'new' && entry.sense_uid) info.push('独立新建，不继承其他义项的进度');
  const notes = entry.lang === 'de' && renderNotes ? renderNotes(entry) : '';
  const translations = entry.lang === 'de' ? examples.map(displayTranslation).filter(Boolean) : [];
  return `<div class="import-preview-row" data-entry-index="${i}">
    <div style="flex:1 1 12rem">
      <strong>${esc(headword)}</strong> ${esc(entry._gloss ?? displayGloss(entry))}
      <div class="book-note">${info.map(esc).join(' · ')}${multi ? ' 可多选' : ''}</div>
      ${notes || translations.length ? `<details class="book-note"><summary>查看词卡内容</summary>${notes}
        ${translations.length ? `<div>例句译文</div><ul>${translations.map(t => `<li>${esc(t)}</li>`).join('')}</ul>` : ''}</details>` : ''}
      ${entry._duplicate_reason ? `<div class="book-note">${esc(entry._duplicate_reason)}</div>` : ''}
      ${_conflicts?.length ? `<div style="color:var(--warn)">冲突：${_conflicts.map(esc).join('；')}</div>` : ''}
    </div>
    <div style="flex:2 1 18rem;display:grid;gap:.3rem">
      ${options.map(c => `<label class="checkbox-row">
        <input type="${multi ? 'checkbox' : 'radio'}" name="choice-${i}" data-pick value="${esc(c.uid)}" ${selected.includes(c.uid) ? 'checked' : ''}>
        <span>${esc((c.gloss_bridge ?? displayGloss(c)) || '待补全')} <span class="book-note">${[c.pos, c.domain, c.cefr_level, c.source].filter(Boolean).map(esc).join(' · ')}</span>
        ${c.uid === _pick ? '<span class="entry-lang">推荐</span>' : ''}</span>
      </label>`).join('')}
    </div>
    <label class="checkbox-row"><input type="${multi ? 'checkbox' : 'radio'}" name="choice-${i}" data-skip ${entry._blocked ? 'checked disabled' : !selected.length ? 'checked' : ''}>跳过</label>
  </div>`;
}

function renderPreview(slot, res, title, renderNotes, commit) {
  const { entries, metadata, format_detected } = res;
  const roots = res.root_summary;
  const meta = [metadata?.title, metadata?.author, metadata?.version, metadata?.lang, metadata?.domain,
    metadata?.level, metadata?.source, metadata?.license_text].filter(Boolean).map(esc).join(' · ');
  slot.innerHTML = `<section class="step-card" style="overflow-wrap:anywhere">
    <div class="step-title"><span class="step-num">02</span>预览 ${esc(FORMAT_LABELS[format_detected] || format_detected)} → ${roots?.only ? '当前档案的词根索引' : esc(title)}</div>
    ${res.installed_version ? `<p class="book-note">已匹配原册「${esc(title)}」：${esc(res.installed_version)} → ${esc(metadata.version || '未标版本')}。沿用原卡和学习进度。${res.blocked_count ? `存在 ${res.blocked_count} 项冲突，请先交卷或处理冲突，再重新预览。` : '更新前请先备份当前档案。'}</p>` : ''}
    ${meta ? `<div class="book-note">原词书：${meta}</div>` : ''}
    ${roots ? `<div class="book-note">词根包：${roots.nodes} 个词根 · ${roots.edges} 条义项关系 · ${roots.cognates} 对同源词</div>` : ''}
    ${importIssues(res.errors, '无法导入', 'err')}${importIssues(res.warnings, '提醒', 'warn')}
    ${entries.length ? `<div class="toolbar">
      <span id="imp-totals" class="book-note" aria-live="polite"></span>
      <button id="imp-recommend" class="text-btn">恢复全部推荐</button>
    </div>
    <div id="imp-entries" style="max-height:42vh;overflow:auto"></div>
    <div class="toolbar"><span class="book-note">同义项沿用原进度，补入新例句。待补全的词不参与训练。</span>
      <div id="imp-pages" class="toolbar-group book-note"></div></div>
    <div class="toolbar"><label class="checkbox-row"><input id="imp-skip-s0" type="checkbox">跳过新词浏览，直接盲测</label>
      <button id="btn-imp-commit" class="btn btn-primary">确认批量导入</button></div>` : roots?.only ?
      '<button id="btn-imp-commit" class="btn btn-primary">仅更新词根索引</button>' : '未解析出有效词条，请检查文件或文本。'}
  </section>`;
  if (roots?.only) slot.querySelector('#btn-imp-commit').onclick = () => commit({},false);
  if (!entries.length) return;
  const rows = slot.querySelector('#imp-entries');
  const pages = slot.querySelector('#imp-pages');
  const button = slot.querySelector('#btn-imp-commit');
  // Send overrides only. Untouched entries (including other pages) use the
  // fingerprinted server recommendation; [] is an explicit skip.
  const selections = {};
  const pageSize = 50;
  let offset = 0;
  function updateTotals() {
    const edits = Object.values(selections);
    const skipped = edits.filter(list => !list.length).length;
    const blocked = res.blocked_count || 0;
    slot.querySelector('#imp-totals').textContent = `解析 ${entries.length} 条 · 重复 ${res.duplicates.length} · 阻止导入 ${blocked} · 改选 ${edits.length - skipped} · 手动跳过 ${skipped}`;
    button.textContent = blocked ? `仅导入可用项（${entries.length - skipped - blocked}）` : edits.length ? '确认按选择导入' : '一键确认全部推荐';
    if (res.installed_version && blocked) button.textContent = '请先处理冲突';
    button.disabled = skipped + blocked === entries.length || Boolean(res.installed_version && res.blocked_count);
  }
  function renderPage() {
    rows.innerHTML = entries.slice(offset, offset + pageSize).map((entry, idx) =>
      previewRow(entry, offset + idx, selections[offset + idx] || [entry._pick], renderNotes)).join('');
    rows.scrollTop = 0;
    if (entries.length > pageSize) {
      pages.innerHTML = `<button class="text-btn" data-prev ${offset ? '' : 'disabled'}>上一页</button>
        ${1 + offset / pageSize} / ${Math.ceil(entries.length / pageSize)}
        <button class="text-btn" data-next ${offset + pageSize >= entries.length ? 'disabled' : ''}>下一页</button>`;
      pages.querySelector('[data-prev]').onclick = () => { offset -= pageSize; renderPage(); };
      pages.querySelector('[data-next]').onclick = () => { offset += pageSize; renderPage(); };
    }
    updateTotals();
  }
  rows.onchange = e => {
    const row = e.target.closest('[data-entry-index]');
    const i = row.dataset.entryIndex;
    const skip = row.querySelector('[data-skip]');
    const picks = Array.from(row.querySelectorAll('[data-pick]'));
    if (e.target === skip) {
      picks.forEach(el => { el.checked = !skip.checked && el.value === entries[i]._pick; });
    }
    const values = picks.filter(el => el.checked).map(el => el.value);
    skip.checked = !values.length;
    if (values.length === 1 && values[0] === entries[i]._pick) delete selections[i];
    else selections[i] = values;
    updateTotals();
  };
  slot.querySelector('#imp-recommend').onclick = () => {
    for (const i of Object.keys(selections)) delete selections[i];
    renderPage();
  };
  button.onclick = () => {
    button.disabled = true;
    button.textContent = '导入中…';
    commit(selections, slot.querySelector('#imp-skip-s0').checked);
  };
  renderPage();
}

export function openBookTools(book, openModal, showToast, copyText) {
  openModal(`${book.can_capture ? '导出与补全' : '导出'} · ${book.title}`, `
    <div class="book-note">导出这本词书的所有义项，不含个人学习进度。分享前请确认内容授权。</div>
    <div class="toolbar-group">
      <button class="btn btn-sm" data-export="vbook">导出 .vbook 词书包</button>
      <button class="btn btn-sm" data-export="txt">导出 TXT</button>
    </div>
    ${book.can_capture ? `<div class="step-card">
      <div class="book-note">缺少释义或例句？复制提示词给外部 AI，再到「批量录词」粘贴结果，选择目标词书并预览。</div>
      <button class="btn btn-primary btn-sm" id="btn-book-prompt">复制待补全提示词</button>
      <pre class="prompt-pre" hidden></pre>
    </div>` : ''}`, body => {
    body.querySelectorAll('[data-export]').forEach(btn => {
      btn.onclick = async () => {
        btn.disabled = true;
        try {
          const format = btn.dataset.export;
          const { filename, data } = await api.exportBook(book.id, format);
          const bytes = Uint8Array.fromBase64 ? Uint8Array.fromBase64(data) : Uint8Array.from(atob(data), c => c.charCodeAt(0));
          const type = format === 'txt' ? 'text/plain;charset=utf-8' : 'application/octet-stream';
          const url = URL.createObjectURL(new Blob([bytes], { type }));
          const a = document.createElement('a');
          a.href = url;
          a.download = filename;
          a.click();
          setTimeout(() => URL.revokeObjectURL(url), 30000);
        } catch (err) { showToast(err.message); }
        finally { btn.disabled = false; }
      };
    });
    const promptBtn = body.querySelector('#btn-book-prompt');
    if (!promptBtn) return;
    const pre = body.querySelector('pre');
    promptBtn.onclick = async () => {
      promptBtn.disabled = true;
      try {
        const { prompt, count } = await api.bookPrompt(book.id);
        if (!pre.closest('dialog[open]')) return;
        if (!count) return showToast('这本词书没有待补全的词');
        pre.textContent = prompt;
        pre.hidden = false;
        await copyText(prompt);
        showToast(`已复制 ${count} 个待补全词的提示词`);
      } catch (err) { showToast(err.message); }
      finally { promptBtn.disabled = false; }
    };
  });
}

export function openDictionaries(lang, openModal, showToast, onChange = () => {}) {
  openModal(`离线词典 · ${lang.toUpperCase()}`, `
    <div class="book-note">用于导入时匹配义项，不会自动加入训练。卸载不影响已导入的词条和进度。</div>
    <div id="dict-list" style="max-height:24vh;overflow:auto;overflow-wrap:anywhere"></div>
    <form id="dict-form" class="book-form">
      <div class="form-grid">
        <label>名称<input name="name" class="input" required placeholder="同名则更新"></label>
        <label>版本<input name="version" class="input" required placeholder="如 1.0"></label>
      </div>
      <label>授权说明<textarea name="license_text" class="textarea" rows="2" required placeholder="请填写词典的授权或使用许可"></textarea></label>
      <label>本地文件（UTF-8，最大 256 MiB）<input class="input" name="file" type="file" required accept=".jsonl,.txt${lang === 'en' ? ',.csv' : ',.sqlite3,.db'}"></label>
      <div class="book-note">JSONL 每行一个对象，含 headword、gloss_zh。${lang === 'en' ? '也可直接选择带 word、translation 列的 ECDICT CSV。' : '也可直接选择 WikDict sqlite/2 或 wdweb 的 de-zh.sqlite3（自动填入默认名称与署名，无需 convert.py）。'}</div>
      <button class="btn btn-primary btn-sm" type="submit" disabled>安装或更新</button>
    </form>
    <div class="book-note" role="status" id="dict-status"></div>`, body => {
    const list = body.querySelector('#dict-list');
    const form = body.querySelector('#dict-form');
    const submit = form.querySelector('button');
    const status = body.querySelector('#dict-status');
    let items = [];
    async function refresh() {
      list.textContent = '正在读取…';
      submit.disabled = true;
      try {
        items = (await api.dictionaries(lang)).items;
        list.innerHTML = items.map((item, i) => `<div class="import-preview-row">
          <div style="flex:1"><strong>${esc(item.name)}</strong> · ${esc(item.version)} · ${esc(item.count)} 条
            <div class="book-note">${esc(item.license_text)}</div></div>
          <button class="text-btn btn-danger" data-uninstall="${i}">卸载</button></div>`).join('') || '<div class="book-note">还没有安装此语种的词典。</div>';
        submit.disabled = false;
      } catch (err) { list.textContent = err.message; }
    }
    async function change(action) {
      if (form.inert) return;
      form.inert = list.inert = true;
      status.textContent = '正在处理，请稍候…';
      try {
        status.textContent = await action();
        onChange();
        await refresh();
      } catch (err) { status.textContent = err.message; }
      finally { form.inert = list.inert = false; }
    }
    list.onclick = e => {
      const item = items[e.target.dataset.uninstall];
      if (!item || !confirm(`卸载离线词典「${item.name}」？已导入的词条和进度会保留。`)) return;
      change(async () => {
        await api.removeDictionary(lang, item.name);
        return `已卸载「${item.name}」`;
      });
    };
    form.elements.file.addEventListener('change', () => {
      const f = form.elements.file.files?.[0];
      if (!f) return;
      const lower = f.name.toLowerCase();
      if (lang === 'en' && lower === 'ecdict.csv') {
        if (!form.elements.namedItem('name').value.trim()) form.elements.namedItem('name').value = 'ECDICT';
        if (!form.elements.version.value.trim()) form.elements.version.value = '39cfb967';
        if (!form.elements.license_text.value.trim()) form.elements.license_text.value = 'ECDICT · Linwei · MIT · https://github.com/skywind3000/ECDICT';
      } else if (lang === 'de' && (lower.endsWith('.sqlite3') || lower.endsWith('.db'))) {
        if (!form.elements.namedItem('name').value.trim()) form.elements.namedItem('name').value = 'WikDict 德汉';
        if (!form.elements.version.value.trim()) form.elements.version.value = 'sqlite-v2';
        if (!form.elements.license_text.value.trim()) form.elements.license_text.value = 'WikDict / Wiktionary contributors · CC BY-SA 4.0 · https://www.wikdict.com/de-zh/ · 德汉释义合并';
      }
    });
    form.onsubmit = e => {
      e.preventDefault();
      const fields = form.elements;
      const file = fields.file.files[0];
      const name = fields.namedItem('name').value.trim();
      if (submit.disabled || !name) return showToast('请填写词典名称');
      if (file.size > 256 * 1024 * 1024) return showToast('词典文件不能超过 256 MiB');
      if (items.some(item => item.name === name) && !confirm(`用所选文件替换「${name}」的全部内容？`)) return;
      const lower = file.name.toLowerCase();
      change(async () => {
        if (lang === 'de' && (lower.endsWith('.sqlite3') || lower.endsWith('.db'))) {
          const result = await api.installWikdictSqlite({
            name,
            version: fields.version.value.trim(),
            license_text: fields.license_text.value.trim(),
          }, file);
          form.reset();
          return `已直读安装「${result.name}」：${result.count} 条`;
        }
        const result = await api.installDictionary({ name, lang, version: fields.version.value.trim(),
          license_text: fields.license_text.value.trim(), raw_text: await file.text() });
        form.reset();
        return `已安装「${name}」：${result.count} 条，跳过 ${result.skipped} 条`;
      });
    };
    refresh();
  });
}
