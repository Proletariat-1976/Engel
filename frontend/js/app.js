import { api } from "./api.js";
import { sound } from "./audio.js";
import { displayGloss, displayTranslation, esc, openBookTools, openDictionaries } from "./catalog.js";
import { coverMarkup, bindEpigraph } from "./cover.js";
import { openCoverScope } from "./cover-scope.js";
import { bindComparisons } from "./lexicon.js";
import { bindRootLinks, rootBrowser } from "./roots.js";
import { bindLookup } from "./lookup.js";
import { bindPager, bindRemoval, bindIndex } from "./library.js";
import { inComposition } from "./answer-input.js";
import { applyTypography } from "./typography.js";
import { state, timer, nav, copyTextToClipboard, showToast, normalizeTheme, applyTheme, setActiveNav, openModal, insertAtCursor, currentPluginMeta, hasUnsavedCaptureDraft, buildSpecialCharMap, getDigitKey, getNumpadDigitKey, isEnterKey, LIFECYCLE_LABELS, tagLabel, reviewModes, editDailyPlan, makeEmptyContext, editableBook, promptCustomFamiliarity, openAddContextModal } from "./shared.js";
import { renderPractice, renderPlacement, startStudy, scoreRecognition, renderActiveBody, playZeroSpoilerCueAudio, triggerHint, submitCurrentAnswer, recallNote, renderFeedback } from "./study.js";
import { renderCapture } from "./capture.js";
import { setupRelearning, renderSettings } from "./settings.js";
import { openLearningAudit } from "./audit.js";

// ---------------------------------------------------------------------------
// Topbar Language Workspace Switcher
// ---------------------------------------------------------------------------

function renderTopbarLangSwitcher() {
  const el = document.getElementById("lang-workspace-switcher");
  if (!el) return;
  el.innerHTML = state.plugins
    .map(
      (p) =>
        `<button type="button" class="lang-pack-btn ${p.code === state.currentLang ? "active" : ""}" data-switch-lang="${esc(p.code)}" title="切换到 ${esc(p.native_label || p.display_name)} 独立空间">${esc(p.display_name)}</button>`
    )
    .join("");
  el.querySelectorAll("[data-switch-lang]").forEach((btn) => {
    btn.addEventListener("click", () => switchLanguageWorkspace(btn.dataset.switchLang));
  });
}

async function switchLanguageWorkspace(langCode) {
  if (!langCode || langCode === state.currentLang) return;
  if (hasUnsavedCaptureDraft()) {
    if (!confirm("切换语种空间将清空当前未保存的录卡草稿，确认切换？")) {
      const impSel = document.getElementById("imp-lang");
      if (impSel) impSel.value = state.currentLang;
      const capSel = document.getElementById("cap-lang");
      if (capSel) capSel.value = state.currentLang;
      return;
    }
  }
  state.currentLang = langCode;
  if (state.view === 'settings') setupRelearning();
  state.studyFilter = 'all';
  state.libBook = state.libLevel = state.libQuery = state.captureBook = "";
  state.libOffset = 0;
  state.books = [];
  state.captureContexts = [makeEmptyContext(0)];
  renderTopbarLangSwitcher();
  if (state.settings) {
    state.settings.current_lang = langCode;
    state.settings.active_langs = [langCode];
    try {
      await api.saveSettings(state.settings);
    } catch {
      // ignore
    }
  }
  const meta = currentPluginMeta();
  showToast(`已切换至 ${meta.native_label || meta.display_name}`);
  if (state.view === 'practice') renderPractice();
  else if (state.view === 'placement') renderPlacement();
  else if (state.view === "cover") await renderCover();
  else if (state.view === "study") await startStudy(false);
  else if (state.view === "capture") renderCapture();
  else if (state.view === "library") await renderLibrary();
  else if (state.view === "roots") await renderRoots();
  // On Settings view, keep unsaved form edits intact; current_lang is already persisted!
}

// ---------------------------------------------------------------------------
// View 1: Cover (Editorial Epigraph Page)
// ---------------------------------------------------------------------------

async function renderCover() {
  const seq = setActiveNav("cover");
  const reqLang = state.currentLang;
  const vp = document.getElementById("viewport");
  try {
    const data = await api.getCover(reqLang);
    state.version = data.version;
    if (seq !== state.viewSeq || reqLang !== state.currentLang) return;
    sound.setStatus(data.audio_status);
    if (data.plugins?.length) {
      state.plugins = data.plugins;
    }
    if (data.current_lang) {
      state.currentLang = data.current_lang;
    }
    renderTopbarLangSwitcher();

    const s = data.queue_summary;
    vp.innerHTML = coverMarkup(data, currentPluginMeta().display_name, reviewModes);
    const isCurrent = () => seq === state.viewSeq && reqLang === state.currentLang;
    const manage = () => renderLibrary(true);
    const choose = () => openCoverScope({lang:reqLang, openModal, refresh:renderCover, manage, isCurrent, showToast});
    vp.querySelectorAll('[data-choose-books]').forEach(button => { button.onclick = choose; });
    bindEpigraph(vp.querySelector('#epigraph-slot'), data, {
      openModal,
      isCurrent,
      onError: showToast,
      async savePreferences(patch) {
        const saved = await api.saveQuotePreferences(patch);
        if (state.settings) for (const key of Object.keys(patch)) state.settings[key] = saved[key];
        return saved;
      },
    });
    vp.querySelector('#btn-daily-plan').onclick = () => editDailyPlan(s);
    vp.querySelector('#cover-profile').onclick = renderSettings;
    vp.querySelector('#cover-restore')?.addEventListener('click', () => renderSettings({ restore: true }));
    vp.querySelector('#btn-practice').onclick = () => renderPractice();
    const placement = vp.querySelector('#btn-placement');
    placement.onclick = renderPlacement;
    const remind = ({verify_count}) => {
      if (seq === state.viewSeq && verify_count > 0) placement.textContent = `水平测试与过筛 · ${verify_count} 词待复验`;
    };
    if (data.verify_count != null) remind(data);
    else api.placementOverview(state.currentLang,true).then(remind).catch(() => {});
    vp.querySelector('#cover-books').onclick = manage;
    vp.querySelector('#btn-start-study').onclick = data.scope_count ? () => startStudy(false) : choose;
    document.getElementById("btn-go-capture").addEventListener("click", () => renderCapture());
  } catch (err) {
    if (seq !== state.viewSeq || reqLang !== state.currentLang) return;
    vp.innerHTML = `<div class="page-wrap"><p>加载封面失败：${esc(err.message)}</p></div>`;
  }
}

// ---------------------------------------------------------------------------
// View 4: Library & Sovereignty Index (decoupled shell + list for zero IME loss)
// ---------------------------------------------------------------------------


const realExamples = e => (e.contexts || []).filter(c => c.sentence.trim() !== '___');
const levelOptions = selected => ['', 'A1','A2','B1','B2','C1','C2','?'].map(level =>
  `<option value="${level}" ${level === selected ? 'selected' : ''}>${level === '?' ? '未分级' : level || '全部等级'}</option>`).join('');

function editBook(book, reload) {
  const lang = state.currentLang;
  openModal(book ? '编辑词书' : '新建词书', `
    <form class="book-form">
      <label>词书名称<input class="input" required maxlength="50" name="title" value="${esc(book?.title || '')}" placeholder="例如：阅读摘录"></label>
      <label>训练等级<select class="select" name="level">${levelOptions(book?.level)}</select></label>
      ${book ? '' : '<label>学习模式<select class="select" name="study_mode"><option value="recall">主动默写</option><option value="recognition">阅读认读</option></select></label>'}
      <label class="checkbox-row"><input type="checkbox" name="enabled" ${book?.enabled === 0 ? '' : 'checked'}>加入当前语种训练</label>
      <button class="btn btn-primary">保存词书</button>
      ${book?.kind === 'custom' ? '<button type="button" class="text-btn btn-danger" data-remove>仅移除词书</button>' : ''}
    </form>`, (body,close) => {
    const form = body.querySelector('form');
    form.onsubmit = async e => {
      e.preventDefault();
      if (form.dataset.busy) return;
      form.dataset.busy = '1';
      try {
        const {id} = await api.saveBook({id:book?.id,lang,title:form.elements.title.value,
          enabled:form.elements.enabled.checked,level:form.elements.level.value,study_mode:form.elements.study_mode?.value});
        if (!body.contains(form) || lang !== state.currentLang) return;
        close();
        state.captureBook = id;
        reload(id, form.elements.title.value.trim());
      } catch (err) { showToast(err.message); }
      finally { delete form.dataset.busy; }
    };
    form.querySelector('[data-remove]')?.addEventListener('click', async () => {
      if (!confirm('卸载这本词书？词条和学习进度保留，专属例句退出当前训练。')) return;
      try { await api.removeBook(book.id); close(); reload(''); }
      catch (err) { showToast(err.message); }
    });
  });
}

function renderShelf(catalog, seq) {
  const el = document.getElementById('book-shelf');
  const {books} = catalog;
  const reload = (book = state.libBook) => {
    if (seq !== state.viewSeq) return;
    if (state.libBook !== book) state.libLevel = state.libQuery = '';
    state.libSelection = '';
    state.libBook = book;
    state.libOffset = 0;
    renderLibrary();
  };
  const picked = new Set([...el.querySelectorAll('[data-pick]:checked')].map(x=>x.value));
  el.innerHTML = `
    <div class="toolbar"><strong>管理词书</strong><div class="toolbar-group">
      <button class="text-btn" id="btn-dictionaries">离线词典</button>
      <button class="text-btn accent" data-new>＋ 新建词书</button>
      <button class="text-btn" data-practice>自由训练</button>
      <button class="btn btn-sm" data-study>开始训练 →</button>
    </div></div>
    <div class="book-note">左侧勾选用于移除；右侧训练开关和等级决定出题范围。相同义项共享学习进度。</div>
    <div class="toolbar"><label class="checkbox-row"><input type="checkbox" data-select-all>全选可移除词书</label>
      <button type="button" class="btn btn-sm btn-danger" data-bulk-remove disabled>移除所选</button></div>
    ${books.map(b => `<div class="shelf-row" data-book="${esc(b.id)}">
      <label class="shelf-title">${b.kind !== 'personal' ? `<input type="checkbox" data-pick value="${esc(b.id)}" ${picked.has(b.id)?'checked':''}>` : '<span class="book-fixed">保留</span>'}
        ${esc(b.title)}${b.study_mode==='recognition' ? ' · 认读' : ''}</label>
      <label class="checkbox-row"><input type="checkbox" role="switch" data-training ${b.enabled ? 'checked' : ''} aria-label="${esc(b.title)} 参加训练">训练</label>
      <span class="book-note">已练 ${b.studied} / ${b.total}</span>
      <select class="inline-select" aria-label="${esc(b.title)} 训练等级">${levelOptions(b.level)}</select>
      <button class="text-btn" data-browse>查看 ${b.total} 词</button>
      <button class="text-btn" data-exchange>导出与补全</button>
      ${editableBook(b) ? '<button class="text-btn" data-edit>编辑</button>' : ''}
      ${b.source ? `<div class="book-note shelf-source">${esc(b.source)}</div>` : ''}
    </div>`).join('')}`;
  bindRemoval(el,books,state.currentLang,openModal,ids=>{
    if (seq !== state.viewSeq) return;
    if (ids.includes(state.captureBook)) state.captureBook = '';
    showToast(`已移除 ${ids.length} 本词书，学习进度保留`);
    reload(ids.includes(state.libBook) ? '' : state.libBook);
  },showToast);
  const personal = books.find(b=>b.kind==='personal');
  const personalButton = document.getElementById('lib-personal');
  personalButton.disabled = !personal;
  personalButton.textContent = personal?.title || '个人词本';
  personalButton.onclick = ()=>{
    state.libLevel = state.libQuery = '';
    reload(personal.id);
  };
  el.querySelector('[data-new]').onclick = () => editBook(null,reload);
  el.querySelector('#btn-dictionaries').onclick = () => openDictionaries(state.currentLang, openModal, showToast);
  el.querySelector('[data-study]').onclick = () => startStudy(false);
  el.querySelector('[data-practice]').onclick = () => renderPractice(state.libBook === 'unfiled' ? '' : state.libBook);
  el.querySelectorAll('[data-book]').forEach((row,i) => {
    const book = books[i];
    const toggle = row.querySelector('[data-training]');
    const level = row.querySelector('select');
    toggle.onchange = level.onchange = async () => {
      toggle.disabled = level.disabled = true;
      try {
        await api.saveBook({id:book.id,title:book.title,lang:book.lang,level:level.value,enabled:toggle.checked});
        book.enabled = Number(toggle.checked); book.level = level.value;
        if (seq === state.viewSeq) {
          showToast(toggle.checked ? `已启用 · ${level.selectedOptions[0].text}` : '已暂停，学习进度保留');
          await refreshLibraryList(seq);
        }
      } catch(err) { toggle.checked = !!book.enabled; level.value = book.level; showToast(err.message); }
      finally { toggle.disabled = level.disabled = false; }
    };
    row.querySelector('[data-browse]').onclick = () => reload(book.id);
    row.querySelector('[data-exchange]').onclick = () => openBookTools(book, openModal, showToast, copyTextToClipboard);
    row.querySelector('[data-edit]')?.addEventListener('click',() => editBook(book,reload));
  });
}

function manageMembership(item,seq) {
  const books = state.books.filter(editableBook);
  openModal(`归入词书 · ${item.entry.headword}`,`<div class="book-note">所选词书使用同一份学习记录。移出最后一本词书后可从「未归类」找回。</div>
    ${books.map(b => `<label class="checkbox-row"><input type="checkbox" ${item.book_ids.includes(b.id)?'checked':''}>${esc(b.title)}</label>`).join('')}
    <button class="btn btn-primary btn-sm" data-close>完成</button>`,(body,close)=>{
      body.querySelector('[data-close]').onclick = close;
      body.querySelectorAll('input').forEach((box,i) => {
        box.onchange = async () => {
          const book = books[i];
          if (!box.checked && Object.values(item.scopes).includes(book.id) && !confirm('移出后，原书专属例句将不再参与训练，重新加入可恢复。继续？')) {
            box.checked = true; return;
          }
          box.disabled = true;
          try {
            await api.membership(book.id,item.entry,box.checked);
            if (seq === state.viewSeq) refreshLibraryList(seq);
          } catch(err) { showToast(err.message); box.checked = !box.checked; }
          finally { box.disabled = false; }
        };
      });
  });
}

async function renderLibrary(manage = false) {
  const seq = setActiveNav("library");
  const vp = document.getElementById("viewport");
  const meta = currentPluginMeta();
  const searchLabel = state.currentLang === 'en' ? '搜索词目、随学词或中文释义' : '搜索词目或释义';

  vp.innerHTML = `
    <div class="page-wrap folio-library">
      <section class="dictionary">
      <div class="toolbar">
        <div class="toolbar-group">
          <h2>${esc(meta.display_name)} 词库</h2>
          <select id="lib-book" class="inline-select" aria-label="筛选词书"></select>
          <select id="lib-level" class="inline-select" aria-label="筛选词条等级">${levelOptions(state.libLevel)}</select>
          <input id="lib-search" type="search" aria-label="${searchLabel}" class="input" value="${esc(state.libQuery)}" placeholder="${searchLabel}…">
          <label class="checkbox-row" style="font-size:0.86rem">
            <input id="lib-show-susp" type="checkbox" ${state.libIncludeSuspended ? "checked" : ""}>
            <span>显示已封存</span>
          </label>
        </div>
        <div class="toolbar-group"><button class="text-btn accent" id="lib-roots">词根族谱</button>
          <button class="text-btn accent" id="lib-audit">学习诊断</button>
          <button class="text-btn accent" id="lib-manage" aria-expanded="${manage}" aria-controls="book-shelf">管理词书</button>
          <button class="btn btn-sm" id="lib-personal" disabled>个人词本</button></div>
      </div>
      <aside ${manage ? '' : 'hidden'} id="book-shelf" class="book-shelf">正在读取词书…</aside>
      <div class="folio-grid">
        <section class="folio-index" aria-label="词目索引">
          <div class="folio-range"><strong id="lib-range" aria-live="polite">正在读取…</strong><span>浏览不改变训练范围</span>
            <div class="index-voice">${sound.voicePicker(state.currentLang)}</div></div>
          <div id="lib-list-slot" class="entry-index"></div>
          <footer id="lib-pagination" aria-label="词库分页"></footer>
        </section>
        <div id="lib-reader" aria-label="词典正文"></div>
      </div>
      <div class="toolbar library-reports">
      <details class="book-note" id="recall-stats"><summary>独立回忆统计</summary><div></div></details>
        <button id="btn-export-backup" class="btn btn-sm" title="仅供查阅；完整备份在设置中">导出 JSON 数据</button>
      </div>
      <div id="lib-err-strip" class="err-strip">
        <span>${esc(meta.display_name)} 高频错因：</span><span>加载中…</span>
      </div>
      </section>
    </div>
  `;

  const searchEl = document.getElementById("lib-search");
  vp.querySelector('#lib-roots').onclick = renderRoots;
  vp.querySelector('#lib-audit').onclick = () => openLearningAudit({
    lang: state.currentLang, openModal, showToast, copyTextToClipboard,
  });
  const shelf = vp.querySelector('#book-shelf');
  vp.querySelector('#lib-manage').onclick = e=>{
    shelf.hidden = !shelf.hidden;
    e.currentTarget.setAttribute('aria-expanded',String(!shelf.hidden));
  };
  vp.querySelector('#lib-book').onchange = e => {
    state.libBook = e.target.value; state.libOffset = 0; refreshLibraryList(seq);
  };
  vp.querySelector('#lib-level').onchange = e => {
    state.libLevel = e.target.value; state.libOffset = 0; refreshLibraryList(seq);
  };
  let deb = null;
  let composing = false;
  const triggerSearch = () => {
    clearTimeout(deb);
    deb = setTimeout(() => {
      if (seq !== state.viewSeq) return;
      state.libOffset = 0;
      state.libQuery = searchEl.value.trim();
      refreshLibraryList(seq);
    }, 200);
  };
  searchEl.addEventListener("compositionstart", () => {
    composing = true;
  });
  searchEl.addEventListener("compositionend", () => {
    composing = false;
    triggerSearch();
  });
  searchEl.addEventListener("input", (e) => {
    if (composing || e.isComposing) return;
    triggerSearch();
  });
  document.getElementById("lib-show-susp").addEventListener("change", (e) => {
    state.libIncludeSuspended = e.target.checked;
    state.libOffset = 0;
    refreshLibraryList(seq);
  });
  document.getElementById("btn-export-backup").addEventListener("click", async () => {
    try {
      const data = await api.exportBackup();
      const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `engel-backup-${new Date().toISOString().slice(0, 10)}.json`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 3000);
      showToast("已请求导出 JSON 数据。可恢复的档案请在设置中备份。");
    } catch (err) {
      showToast(err.message);
    }
  });

  await refreshLibraryList(seq);
}

async function renderRoots() {
  setActiveNav('roots');
  document.querySelector('[data-nav="library"]').classList.add('active');
  await rootBrowser(document.getElementById('viewport'), state.currentLang, () => renderLibrary());
}

let libReqSeq = 0;
async function refreshLibraryList(expectedViewSeq) {
  if (expectedViewSeq !== state.viewSeq) return;
  const myLibReq = ++libReqSeq;
  const reqLang = state.currentLang;
  const meta = currentPluginMeta();
  const listSlot = document.getElementById("lib-list-slot");
  const errStrip = document.getElementById("lib-err-strip");
  if (!listSlot) return;

  try {
    const [res, stats, catalog] = await Promise.all([
      api.listEntries({
        lang: reqLang,
        q: state.libQuery,
        includeSuspended: state.libIncludeSuspended,
        book: state.libBook, level: state.libLevel, offset: state.libOffset,
        limit: state.settings?.library_page_size || 50,
      }),
      api.getStats(reqLang),
      api.books(reqLang),
    ]);
    if (expectedViewSeq !== state.viewSeq || myLibReq !== libReqSeq || reqLang !== state.currentLang) return;
    if (res.offset && res.offset >= res.total) {
      state.libOffset = Math.max(0, Math.ceil(res.total/res.limit)-1) * res.limit;
      return refreshLibraryList(expectedViewSeq);
    }
    state.books = catalog.books;
    renderShelf(catalog,expectedViewSeq);
    const filter = document.getElementById('lib-book');
    filter.innerHTML = '<option value="">全部词书</option><option value="unfiled">未归类</option>' +
      state.books.map(b => `<option value="${esc(b.id)}">${esc(b.title)}</option>`).join('');
    filter.value = state.libBook;
    const pager = document.getElementById('lib-pagination');
    bindPager(pager,res,async (offset,limit)=>{
      if (expectedViewSeq!==state.viewSeq || myLibReq!==libReqSeq) return;
      if (limit!==res.limit) {
        try {
          const saved = await api.saveSettings({...state.settings,library_page_size:limit});
          state.settings.library_page_size = saved.library_page_size;
        } catch (err) {
          pager.querySelector('select').value = res.limit;
          showToast(err.message);return;
        }
      }
      if (expectedViewSeq!==state.viewSeq || myLibReq!==libReqSeq) return;
      state.libSelection = '';
      state.libOffset = offset;
      refreshLibraryList(expectedViewSeq);
    });

    const recall = stats.recall;
    const report = document.getElementById('recall-stats');
    const groupNames = {'1':'释义提示','2':'语境回忆','3':'撤例句阶段',form:'形态练习'};
    report.querySelector('summary').textContent = recall.total
      ? `最近 ${recall.total} 题 · 独立首答正确 ${recall.independent} 题 · 使用辅助 ${recall.assisted} 题`
      : '独立回忆统计 · 暂无正式首答';
    const cal = recall.calibration;
    report.querySelector('div').innerHTML = `
      <p>${esc(meta.display_name)} · 当前档案全部词书，最多 ${recall.limit} 道正式首答。重试、延迟复测、自由训练和旧版无行为记录的题目不计入。改分不改变首次表现。</p>
      ${Object.entries(recall.stages).map(([stage,g])=>`${esc(groupNames[stage])} ${g.independent}/${g.total}`).join('　')}
      ${recall.holdout?.total ? `<p>其中满级新语境：独立首答正确 ${recall.holdout.independent}/${recall.holdout.total}。每张概念卡只测一次。</p>` : ''}
      <p>首次手误 ${recall.typos}　直接揭晓 ${recall.revealed}　桥接辅助 ${(recall.aids.zh||0)+(recall.aids.bridge||0)}　听音 ${recall.aids.audio||0}　文字 ${recall.aids.text||0}　字母 ${recall.aids.letters||0}　粘贴 ${recall.aids.paste||0}（辅助可重叠）</p>
      ${cal.count ? `<p>已有记忆状态的 ${cal.count} 道概念题：作答前 FSRS 平均预测 ${(cal.mean*100).toFixed(1)}%，实际独立首答正确 ${cal.independent}/${cal.count}。独立拼写比记得词义要求更高，两者不直接等价。</p>` : ''}`;
    const errHtml = (stats.error_tags || []).length
      ? stats.error_tags
          .map((e) => `<span class="err-chip">${esc(tagLabel(e.tag))} ×${e.count}</span>`)
          .join("")
      : `<span>尚无错因记录</span>`;
    if (errStrip) {
      errStrip.innerHTML = `<span>${esc(meta.display_name)} 高频错因：</span>${errHtml}`;
    }

    const query = reqLang === 'en' ? state.libQuery.toLowerCase() : '';
    const rowsHtml = res.items
      .map((item,index) => {
        const e = item.entry;
        const family = e.extra_fields?.family_notes;
        const familyHit = query && !e.headword.toLowerCase().includes(query) && Array.isArray(family) &&
          family.find(n => String(n?.word || '').toLowerCase().includes(query) || String(n?.meaning || '').includes(query));
        const membership = state.books.filter(b=>item.book_ids.includes(b.id));
        const examples = realExamples(e);
        const readingBook = state.books.find(b=>b.id===state.libBook)?.study_mode === 'recognition';
        const hasEnglishBridge = !readingBook && (e.bridge_lang || e.extra_fields?.bridge_lang) === 'en';
        const bridge = hasEnglishBridge ? (e.gloss_en?.trim() || e.extra_fields?.gloss_en?.trim() || e.gloss_bridge?.trim()) : e.gloss_zh?.trim();
        const pending = !bridge;
        const gloss = readingBook ? bridge : displayGloss(e);
        const concept = !pending && (item.cards.find(c=>c.card_type===(readingBook ? 'recognition' : 'concept_recall')) || (!readingBook && item.cards[0]));
        const drill = !pending && !readingBook && item.cards.find((c) => c.card_type === "form_drill");
        const isSuspended = concept && concept.lifecycle_state === "suspended";
        const stab = concept?.fsrs_state?.stability ? `${Number(concept.fsrs_state.stability).toFixed(1)}天` : "未开始";
        const level = item.book_levels[state.libBook] || e.cefr_level;
        const metaChips = [
          e.pos ? esc(e.pos) : null,
          e.domain ? esc(e.domain) : null,
          level && level !== '?' ? esc(level) : null,
          e.entry_source === "custom" ? "自建" : "内置",
          examples.length ? `${examples.length}句` : '无例句',
        ].filter(Boolean);

        const conceptLine = concept
          ? concept.lifecycle_state === "active"
            ? `概念：阶段 ${Number(concept.stage)} · 稳定度 ${stab} · 下次 ${esc(concept.next_due_human)}`
            : `概念：${esc(LIFECYCLE_LABELS[concept.lifecycle_state] || concept.next_due_human)}`
          : "";
        const drillLine = drill
          ? ` &nbsp;|&nbsp; 形态卡：${esc(LIFECYCLE_LABELS[drill.lifecycle_state] || drill.lifecycle_state)}${drill.lifecycle_state === "active" ? ` · 下次 ${esc(drill.next_due_human)}` : ""}`
          : "";

        return `
          <div class="entry-item ${isSuspended ? "suspended" : ""}" style="overflow-wrap:anywhere">
            <button type="button" class="index-select" data-select-entry="${index}">
              <span class="entry-hw">${esc(e.headword)}${familyHit ? ` · 随学词 ${esc(familyHit.word)}` : ''}</span>
              <span class="entry-lang">${level && level!=='?' ? esc(level) : esc(e.pos)}</span>
              <span class="entry-gloss">${gloss ? esc(gloss) : ''}${pending ? `${gloss ? ' · ' : ''}待补全 · 暂不参与训练` : ''}</span>
            </button>
            <details class="index-tools"><summary aria-label="管理 ${esc(e.headword)}" title="词条操作">•••</summary>
                <span class="entry-meta-mono">${metaChips.join(" · ")}</span>
                <button type="button" class="audio-btn" data-lib-play="${index}" title="朗读词目">🔊 听读</button>
              <div class="entry-actions">
                ${
                  concept
                    ? `<select class="inline-select" data-lib-fam="${esc(concept.card_id)}">
                         <option value="">调熟度</option>
                         <option value="fresh_1d">1天</option>
                         <option value="familiar_7d">7天</option>
                         <option value="known_30d">30天</option>
                         <option value="mastered_90d">满级 · 90天</option>
                         <option value="custom">自定义…</option>
                         <option value="reset">重置</option>
                       </select>
                       <button class="text-btn" data-lib-suspend="${esc(concept.card_id)}" data-next-susp="${!isSuspended}">
                         ${isSuspended ? "恢复" : "踢出队列"}
                       </button>`
                    : ""
                }
                <button class="text-btn" data-lib-addctx="1" data-entry-source="${esc(e.entry_source)}" data-entry-id="${esc(e.id)}" data-entry-lang="${esc(e.lang)}">+例句</button>
                <button class="text-btn" data-books-for="${index}">归入词书</button>
                ${e.entry_source === "custom" ? `<button class="text-btn btn-danger" data-lib-del="${esc(e.id)}">删除</button>` : ""}
              </div>
            <div class="book-note">${membership.map(b=>esc(b.title)).join(' · ') || '未归类 · 暂停训练'}</div>
            ${examples.length ? `<details class="entry-examples"><summary>查看语境</summary>${examples.map(ctx=>{
              let i = 0;
              const sentence = ctx.sentence.replace(/___/g,()=>ctx.blank_answers[i++] || ctx.target_form);
              const scope = membership.find(b=>b.id===item.scopes[ctx.id]);
              const note = [displayTranslation(ctx), scope?.title || (item.scopes[ctx.id] ? '原书专属' : '共享语境')];
              return `<p>${esc(sentence)}<br><span class="book-note">${note.filter(Boolean).map(esc).join(' · ')}</span></p>`;
            }).join('')}</details>` : ''}
            <div class="entry-meta-mono">${conceptLine}${drillLine}</div>
            </details>
          </div>
        `;
      })
      .join("");

    listSlot.innerHTML = rowsHtml || `<p style="color:var(--sub)">无匹配词条</p>`;
    listSlot.scrollTop = 0;
    bindIndex(res.items,state.books,sound,openModal,()=>refreshLibraryList(expectedViewSeq),showToast,
              state.libSelection,uid=>{state.libSelection=uid;});
    listSlot.querySelectorAll('[data-lib-play]').forEach(btn => {
      const entry = res.items[Number(btn.dataset.libPlay)].entry;
      sound.bindRead(btn, entry.lang, entry.headword, 'word');
    });
    listSlot.querySelectorAll('[data-books-for]').forEach(btn=>{
      btn.onclick = () => manageMembership(res.items[Number(btn.dataset.booksFor)],expectedViewSeq);
    });

    listSlot.querySelectorAll("[data-lib-fam]").forEach((sel) => {
      sel.addEventListener("change", async () => {
        const val = sel.value;
        const cardId = sel.dataset.libFam;
        if (!val) return;
        sel.value = "";
        if (val === "custom") {
          promptCustomFamiliarity(cardId, () => refreshLibraryList(expectedViewSeq));
          return;
        }
        try {
          const r = await api.setFamiliarity(cardId, { preset: val });
          showToast(`已调整 → ${r.next_due_human}`);
          refreshLibraryList(expectedViewSeq);
        } catch (err) {
          showToast(err.message);
        }
      });
    });

    listSlot.querySelectorAll("[data-lib-suspend]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const cardId = btn.dataset.libSuspend;
        const susp = btn.dataset.nextSusp === "true";
        try {
          await api.suspendCard(cardId, susp);
          showToast(susp ? "已封存踢出队列" : "已恢复进队列");
          refreshLibraryList(expectedViewSeq);
        } catch (err) {
          showToast(err.message);
        }
      });
    });

    listSlot.querySelectorAll("[data-lib-addctx]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const item = res.items.find(r=>r.entry.id===btn.dataset.entryId && r.entry.entry_source===btn.dataset.entrySource);
        openAddContextModal(
          btn.dataset.entrySource,
          btn.dataset.entryId,
          btn.dataset.entryLang,
          0,
          () => refreshLibraryList(expectedViewSeq),
          item?.book_ids,
          item?.entry.extra_fields?.usages || [],
          state.libBook
        );
      });
    });

    listSlot.querySelectorAll("[data-lib-del]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (!confirm("确定彻底删除该自定义词条及其复习记录？")) return;
        try {
          await api.deleteEntry(btn.dataset.libDel);
          showToast("已删除");
          refreshLibraryList(expectedViewSeq);
        } catch (err) {
          showToast(err.message);
        }
      });
    });
  } catch (err) {
    if (expectedViewSeq === state.viewSeq && listSlot) {
      listSlot.innerHTML = `<p style="color:var(--err)">加载词库失败：${esc(err.message)}</p>`;
    }
  }
}

// ---------------------------------------------------------------------------
// Global Events & Bootstrap
// ---------------------------------------------------------------------------

function bindGlobalEvents() {
  bindComparisons(openModal,sound,()=>state.currentLang,showToast);
  bindRootLinks(openModal,()=>state.currentLang,showToast,id=>renderPractice('',id));
  bindLookup(state,openModal,sound,showToast);
  document.querySelectorAll("[data-nav]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = btn.dataset.nav;
      if (target === "cover") renderCover();
      else if (target === "study") startStudy(false);
      else if (target === "capture") renderCapture();
      else if (target === "library") renderLibrary();
      else if (target === "settings") renderSettings();
    });
  });

  document.getElementById('reading-toggle').onclick = async event => {
    if (!state.settings) return;
    const btn = event.currentTarget;
    const previous = state.settings.theme;
    const theme = normalizeTheme(previous) === 'paper' ? 'night' : 'paper';
    btn.disabled = true;
    applyTheme(theme);
    state.settings.theme = theme;
    try { await api.saveSettings(state.settings); }
    catch (err) { state.settings.theme = previous; applyTheme(previous); showToast(err.message); }
    finally { btn.disabled = false; }
  };

  const muteBtn = document.getElementById("mute-toggle");
  if (muteBtn) {
    muteBtn.textContent = sound.muted ? "🔇" : "🔊";
    muteBtn.addEventListener("click", async () => {
      if (!state.settings) return;
      sound.muted = !sound.muted;
      state.settings.muted = sound.muted;
      if (sound.muted) sound.stopSpeech();
      muteBtn.textContent = sound.muted ? "🔇" : "🔊";
      showToast(sound.muted ? "已静音（仍可手动点击播放按钮）" : "已恢复声音");
      muteBtn.disabled = true;
      try { await api.saveSettings(state.settings); }
      catch { showToast('声音已切换，但未能保存到档案'); }
      finally { muteBtn.disabled = false; }
    });
  }

  document.getElementById("modal-close").addEventListener("click", () => {
    const dlg = document.getElementById("app-modal");
    if (dlg && dlg.open) dlg.close();
  });

  document.addEventListener("keydown", (e) => {
    if (e.defaultPrevented || inComposition(e)) return;

    if (document.querySelector('dialog[open]')) return;

    if (state.view === 'placement') {
      if (e.ctrlKey || e.metaKey) return;
      const listen = e.key==='F2' || getNumpadDigitKey(e)==='2' || (e.altKey && ['2','l'].includes(e.key.toLowerCase()));
      const selector = listen ? '[data-listen]' : !e.altKey && !e.target.matches('input,textarea,select') &&
        ({5:'[data-say-word]',6:'[data-say-line]',7:'[data-say-slow]'})[e.key];
      const play = selector && document.querySelector(`#placement-answer ${selector}`);
      if (play) { e.preventDefault(); if (!e.repeat) play.click(); return; }
      if (e.altKey) return;
      const onPage = e.target === document.body || e.target === document.documentElement;
      if (onPage && isEnterKey(e)) {
        const next = document.querySelector('#placement-answer [type=submit], #placement-confirm');
        if (next) { e.preventDefault(); if (!e.repeat) next.click(); }
      } else if ((onPage || e.target.matches('#placement-answer button')) && /^\p{Script=Latin}$/u.test(e.key)) {
        const input = document.querySelector('#placement-answer [data-active-blank]');
        if (input && !input.disabled) { e.preventDefault(); insertAtCursor(input,e.key); }
      }
      return;
    }
    if (!e.ctrlKey && !e.metaKey && !e.altKey && (state.view === 'practice' || state.view === 'study')) {
      const practice = state.view === 'practice';
      if (!e.shiftKey && e.key === 'F2') {
        const play = document.querySelector(practice ? '#practice-answer [data-listen]' : '#btn-audio-clue');
        if (play && !play.disabled) {
          e.preventDefault();
          if (!e.repeat) play.click();
        }
        return;
      }
      // After clicking the page, resume the last blank without dropping the
      // first letter. Never intercept typing inside a focused field or dialog.
      const onPage = e.target === document.body || e.target === document.documentElement;
      if (onPage || e.target.matches('#practice-answer button, #stage-body button')) {
        const form = practice ? document.getElementById('practice-answer') : null;
        if (onPage && form && isEnterKey(e)) {
          e.preventDefault();
          if (!e.repeat) form.requestSubmit();
          return;
        }
        if (/^\p{Script=Latin}$/u.test(e.key)) {
          const input = practice ? form?.querySelector('[data-active-blank]') : state.lastFocusedInput;
          if (input?.isConnected && !input.disabled && !input.readOnly && input.getClientRects().length) {
            e.preventDefault();
            insertAtCursor(input,e.key);
            return;
          }
        }
      }
    }

    // Keep Alt+R / Alt+L working outside modals
    if (e.altKey && !e.ctrlKey && !e.metaKey) {
      const k = e.key.toLowerCase();
      if (k === "r") {
        e.preventDefault();
        sound.replay();
        return;
      }
      if (k === "l" && state.view === "study" && state.cue && state.cue.mode !== "stage0_encode") {
        e.preventDefault();
        playZeroSpoilerCueAudio();
        return;
      }
    }

    const activeEl = document.activeElement;
    const tag = activeEl ? activeEl.tagName : "";
    const inField =
      (tag === "INPUT" && !activeEl.disabled) ||
      (tag === "TEXTAREA" && !activeEl.disabled) ||
      (tag === "SELECT" && !activeEl.disabled);
    const onInteractiveBtn = tag === "BUTTON" || tag === "A";

    if (state.view === "cover" && isEnterKey(e) && !inField && !onInteractiveBtn && tag !== 'SUMMARY') {
      e.preventDefault();
      if (!e.repeat) document.getElementById('btn-start-study')?.click();
      return;
    }

    if (state.view === "study" && !inField && !state.studyLoading) {
      const digit = getDigitKey(e);
      if (state.cue?.mode === 'recognition') {
        if (e.ctrlKey || e.altKey || e.metaKey) return;
        if (!state.cue.flipped && (e.code==='Space' && !onInteractiveBtn || e.key.toLowerCase()==='e')) {
          e.preventDefault();
          if (!e.repeat) document.getElementById(e.code==='Space' ? 'recognition-flip' : 'recognition-example')?.click();
        } else if (state.cue.flipped && digit >= 1 && digit <= 4) {
          e.preventDefault();
          if (!e.repeat) scoreRecognition(Number(digit));
        }
        return;
      }

      // Phase 1: Stage 0 new word micro-batch (supports back/forward & early quiz)
      if (state.cue?.mode === "stage0_encode") {
        if ((isEnterKey(e) && !onInteractiveBtn) || e.key === "ArrowRight") {
          e.preventDefault();
          document.getElementById("btn-stage0-done")?.click();
          return;
        }
        if (e.key === "ArrowLeft" || e.key === "Backspace") {
          e.preventDefault();
          document.getElementById("btn-s0-prev")?.click();
          return;
        }
        if (digit === "1") {
          e.preventDefault();
          document.getElementById("btn-s0-play-word")?.click();
          return;
        }
        if (digit === "2") {
          e.preventDefault();
          document.getElementById("btn-s0-play-sent")?.click();
          return;
        }
        if (digit === "3") {
          e.preventDefault();
          document.getElementById("btn-s0-quiz-now")?.click();
          return;
        }
        return;
      }

      // Phase 3: Committed / queued feedback screen
      if (state.lastSubmit && (state.lastSubmit.committed || state.lastSubmit.queued_retest)) {
        // Escape skips pending retype even if #retype-input lost focus
        if (e.key === "Escape" && !state.retypeCompleted) {
          e.preventDefault();
          state.retypeCompleted = true;
          renderFeedback(state.lastSubmit);
          return;
        }
        // Pause rating & audio digit shortcuts while retype strip is still pending (prevents 3-way keycap collision)
        if (!state.retypeCompleted) {
          return;
        }
        if (isEnterKey(e) && !onInteractiveBtn) {
          e.preventDefault();
          startStudy(false);
          return;
        }
        if (digit && ["1", "2", "3", "4"].includes(digit) && state.lastSubmit.log_id) {
          e.preventDefault();
          document.querySelector(`[data-override="${digit}"]`)?.click();
          return;
        }
        if (digit === "5") {
          e.preventDefault();
          document.getElementById("btn-play-word")?.click();
          return;
        }
        if (digit === "6") {
          e.preventDefault();
          document.getElementById("btn-play-sent")?.click();
          return;
        }
        if (digit === "7") {
          e.preventDefault();
          document.getElementById("btn-play-slow")?.click();
          return;
        }
        return;
      }

      // Phase 2: Active answering when focus is outside blank inputs
      if (state.cue) {
        if (digit === "1") {
          e.preventDefault();
          triggerHint();
          return;
        }
        if (digit === "2") {
          e.preventDefault();
          playZeroSpoilerCueAudio();
          return;
        }
        if (digit === "3") {
          e.preventDefault();
          submitCurrentAnswer(true);
          return;
        }
        if (digit && state.cue.special_chars?.length) {
          const specialMap = buildSpecialCharMap(state.cue.special_chars);
          if (specialMap[digit]) {
            const target = state.lastFocusedInput || document.querySelector("#stage-body .blank-input");
            if (target && !target.disabled) {
              e.preventDefault();
              insertAtCursor(target, specialMap[digit]);
              timer.recordKeystroke();
            }
            return;
          }
        }
        if (isEnterKey(e) && !onInteractiveBtn) {
          e.preventDefault();
          document.getElementById("btn-submit")?.click();
          return;
        }
      }
    }
  });
}


Object.assign(nav, {
  renderCover,
  startStudy,
  renderCapture,
  renderLibrary,
  renderRoots,
  renderSettings,
  renderPractice,
  renderPlacement,
  setupRelearning,
  switchLanguageWorkspace,
  editBook,
  renderTopbarLangSwitcher,
});

async function init() {
  sound.onError = (msg) => showToast(msg);
  sound.initReadingControls();
  try {
    state.settings = await api.getSettings();
    sound.muted = state.settings.muted;
    applyTheme(state.settings.theme);
    applyTypography(state.settings.typography);
    sound.configure(state.settings);
    if (state.settings.current_lang) {
      state.currentLang = state.settings.current_lang;
    } else if (state.settings.active_langs?.length) {
      state.currentLang = state.settings.active_langs[0];
    }
  } catch {
    applyTheme("serika");
  }
  bindGlobalEvents();
  renderTopbarLangSwitcher();
  await renderCover();
}

init();
