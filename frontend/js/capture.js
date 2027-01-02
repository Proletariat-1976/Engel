import { api } from "./api.js";
import { esc, bindBatch } from "./catalog.js";
import { readingNotes } from "./lexicon.js";
import { state, nav, copyTextToClipboard, showToast, setActiveNav, openModal, currentPluginMeta, hasUnsavedCaptureDraft, makeEmptyContext, editableBook } from "./shared.js";

export { makeEmptyContext } from "./shared.js";

// ---------------------------------------------------------------------------
// View 3: Quick Capture
// ---------------------------------------------------------------------------


export async function renderCapture() {
  if (state.view !== 'capture') state.captureBook = '';
  const seq = setActiveNav("capture");
  const vp = document.getElementById("viewport");
  vp.textContent = '读取词书…';
  try {
    const catalog = await api.books(state.currentLang);
    if (seq !== state.viewSeq) return;
    state.books = catalog.books;
  } catch (e) {
    if (seq === state.viewSeq) vp.textContent = e.message;
    return;
  }
  const tab = state.captureTab || "batch";
  const meta = currentPluginMeta();
  const targets = state.books.filter(editableBook);
  if (!targets.some(b => b.id === state.captureBook)) {
    state.captureBook = targets.find(b => b.kind === 'personal')?.id || '';
  }

  vp.innerHTML = `
    <div class="page-wrap" style="gap:.85rem">
      <div class="page-head toolbar">
        <h2>${esc(meta.display_name)} · 录入新词</h2>
        <div class="toolbar-group">
          <button class="btn btn-sm" id="capture-lookup">查词</button>
          <button class="text-btn accent" id="btn-capture-to-bookshelf">我的书架 · 导入 .vbook →</button>
        </div>
      </div>

      <div class="tab-strip" role="tablist">
        <button class="tab-btn ${tab === "batch" ? "active" : ""}" data-cap-tab="batch">批量录词</button>
        <button class="tab-btn ${tab === "single" ? "active" : ""}" data-cap-tab="single">单条手填</button>
      </div>

      <div class="book-target"><label for="capture-book">保存到词书</label>
        <select class="select" id="capture-book">${targets.map(b => `<option value="${esc(b.id)}" ${state.captureBook === b.id ? 'selected' : ''}>${esc(b.title)}${b.enabled ? (b.level ? ' · 仅练 '+esc(b.level) : '') : ' · 已暂停'}</option>`).join('')}</select>
        <button class="text-btn accent" id="capture-new-book">＋ 新建词书</button>
      </div>
      <div class="book-note">新词保存到个人词本或自建词书。批量录词时，缺少释义的词会自动匹配本地词库和离线词典。<button type="button" class="text-btn" id="capture-components">管理离线词典 →</button></div>
      <div id="capture-tab-body"></div>
    </div>
  `;

  const target = vp.querySelector('#capture-book');
  state.captureBook = target.value;
  target.onchange = () => { state.captureBook = target.value; };
  vp.querySelector('#capture-new-book').onclick = () => nav.editBook(null, (id, title, study_mode) => {
    if (seq !== state.viewSeq) return;
    state.books.push({id, title, study_mode, origin:'custom', kind:'custom', can_capture:true});
    target.add(new Option(title, id, false, true));
    target.dispatchEvent(new Event('change'));
  });
  const canLeave = () => !hasUnsavedCaptureDraft() || confirm('离开录卡页将清空当前草稿，继续？');
  vp.querySelector('#btn-capture-to-bookshelf').onclick = () => { if (canLeave()) nav.renderLibrary(true); };
  vp.querySelector('#capture-components').onclick = () => { if (canLeave()) nav.renderSettings({ components: true }); };
  vp.querySelector('#capture-lookup').onclick = () => {
    const lang = state.currentLang;
    openModal('本地查词', `<form class="book-form"><label>单词或短语<input class="input" maxlength="80" required></label>
      <button class="btn btn-primary btn-sm">查询</button><div role="status"></div></form>`, body => {
      const input = body.querySelector('input');
      const result = body.querySelector('[role=status]');
      input.value = vp.querySelector('#cap-headword')?.value || '';
      input.focus();
      body.querySelector('form').onsubmit = async e => {
        e.preventDefault();
        const text = input.value.trim();
        if (!text) return;
        const button = body.querySelector('button');
        button.disabled = true;
        result.textContent = '查询中…';
        try {
          const hit = await api.lookup({lang, text});
          const source = {card:'本地词库',dictionary:'离线词典',translation:'离线翻译'}[hit.source];
          result.textContent = source ? `${source} · ${hit.headword} ${hit.pos || ''}　${hit.gloss_zh || ''}` : '本地未查到';
        } catch (err) { result.textContent = err.message; }
        finally { button.disabled = false; }
      };
    });
  };
  vp.querySelectorAll("[data-cap-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (btn.dataset.capTab === state.captureTab) return;
      if (hasUnsavedCaptureDraft() && !confirm('切换录卡方式将清空当前草稿，继续？')) return;
      state.captureTab = btn.dataset.capTab;
      renderCapture();
    });
  });

  if (tab === "batch") {
    renderBatchImportPanel();
  } else {
    renderSingleCapturePanel();
  }
}

export function renderBatchImportPanel() {
  const box = document.getElementById("capture-tab-body");
  if (!box) return;
  const lang = state.currentLang;
  const meta = currentPluginMeta();

  box.innerHTML = `
    <div style="display:flex;flex-direction:column;gap:0.4rem">
      <div class="toolbar-group">
        <label>语种 <select id="imp-lang" class="inline-select">
          ${state.plugins.map(p => `<option value="${esc(p.code)}" ${p.code === lang ? 'selected' : ''}>${esc(p.native_label || p.display_name)}</option>`).join('')}
        </select></label>
        <label>领域 <input id="imp-domain" class="input" style="width:10rem" placeholder="选填，如金融"></label>
        <label>等级 <select id="imp-level" class="inline-select">
          <option value="">自动</option>${['A1','A2','B1','B2','C1','C2'].map(l=>`<option>${l}</option>`).join('')}
        </select></label>
      </div>
      <details class="entry-examples">
        <summary>可选：复制 ${esc(meta.display_name)} 提示词给外部 AI</summary>
        <div class="step-card">
            <label for="imp-words">每行一个词、短语或句子。留空可复制通用模板。</label>
            <textarea id="imp-words" class="textarea" rows="3" placeholder="${lang === "de" ? "der Mann&#10;abfahren&#10;sich erinnern an + Akk" : "evidently&#10;put up with&#10;take ... for granted"}"></textarea>
        <div style="display:flex;align-items:center;gap:0.85rem;flex-wrap:wrap">
          <button id="btn-copy-prompt" type="button" class="btn btn-primary">一键复制 ${esc(meta.display_name)} 提示词</button>
          <button id="btn-toggle-prompt" type="button" class="text-btn">展开查看完整提示词</button>
        </div>
        <pre id="imp-prompt-preview" class="prompt-pre" hidden></pre>
        </div>
      </details>

      <div class="step-card">
        <div class="toolbar-group">
          <label class="step-title" for="imp-raw-text"><span class="step-num">01</span>粘贴词表或导入文本文件</label>
          <input id="imp-file-input" type="file" accept=".txt,.json,.jsonl,.md,.csv" hidden>
          <button id="btn-pick-file" type="button" class="btn btn-sm">选择文件</button>
          <span id="imp-file-name" class="book-note" style="overflow-wrap:anywhere">TXT、CSV、JSON / JSONL</span>
        </div>
        <textarea id="imp-raw-text" class="textarea" rows="5" style="font-family:var(--font-mono);font-size:0.84rem"
          placeholder="每行一个词或「词目 | 释义」，也可粘贴带 === 分隔的词块。&#10;CSV 列：词目、释义、例句、译文（后两列可省）。&#10;没有释义的词先查本地词库和离线词典，仍未匹配则标为待补全。"></textarea>
        <div style="display:flex;align-items:center;justify-content:space-between;gap:0.8rem;flex-wrap:wrap">
          <button id="btn-imp-clear" type="button" class="text-btn">清空内容</button>
          <button id="btn-imp-preview" type="button" class="btn btn-primary">解析并预览</button>
        </div>
      </div>

      <div id="batch-preview-slot"></div>
    </div>
  `;

  const langSel = document.getElementById("imp-lang");
  const wordsEl = document.getElementById("imp-words");
  const promptPre = document.getElementById("imp-prompt-preview");

  const fetchPrompt = async () => {
    const res = await api.getImportPrompt(langSel.value, wordsEl.value);
    return res.prompt;
  };

  langSel.addEventListener("change", () => {
    nav.switchLanguageWorkspace(langSel.value);
  });


  document.getElementById("btn-copy-prompt").addEventListener("click", async () => {
    try {
      const prompt = await fetchPrompt();
      await copyTextToClipboard(prompt);
      promptPre.textContent = prompt;
      showToast(`${meta.display_name} 提示词已复制，直接粘贴给任意 AI 即可`);
    } catch (err) {
      showToast(err.message);
    }
  });

  document.getElementById("btn-toggle-prompt").addEventListener("click", async (e) => {
    if (promptPre.hidden) {
      try {
        promptPre.textContent = await fetchPrompt();
        promptPre.hidden = false;
        e.target.textContent = "收起提示词预览";
      } catch (err) {
        showToast(err.message);
      }
    } else {
      promptPre.hidden = true;
      e.target.textContent = "展开查看完整提示词";
    }
  });

  let promptRefreshTimer = null;
  wordsEl.addEventListener("input", () => {
    if (promptPre.hidden) return;
    clearTimeout(promptRefreshTimer);
    promptRefreshTimer = setTimeout(async () => {
      try {
        promptPre.textContent = await fetchPrompt();
      } catch {
        // ignore
      }
    }, 250);
  });

  bindBatch({ lang, showToast, renderNotes: readingNotes, study: () => nav.startStudy(false), browse: id => {
    state.libBook = id;
    state.libLevel = state.libQuery = '';
    state.libOffset = 0;
    nav.renderLibrary();
  }});
}

export function renderSingleCapturePanel() {
  if (!state.captureContexts.length) state.captureContexts = [makeEmptyContext(0)];
  const box = document.getElementById("capture-tab-body");
  if (!box) return;
  const isDe = state.currentLang === "de";
  const target = document.getElementById('capture-book');
  const recognition = () => state.books.find(b=>b.id===target.value)?.study_mode === 'recognition';

  box.innerHTML = `
    <form id="capture-form" style="display:flex;flex-direction:column;gap:1.25rem;padding-top:0.5rem">
      <div class="form-grid">
        <div class="form-group">
          <label>语种</label>
          <select id="cap-lang" class="select">
            ${state.plugins
              .map(
                (p) =>
                  `<option value="${esc(p.code)}" ${p.code === state.currentLang ? "selected" : ""}>${esc(p.native_label || p.display_name)}</option>`
              )
              .join("")}
          </select>
        </div>
        <div class="form-group">
          <label>类型</label>
          <select id="cap-type" class="select">
            <option value="word_sense">单义项词条</option>
            <option value="chunk">固定搭配 / 短语</option>
            <option value="valency_frame">动词配价框架（动词 + 介词/格）</option>
          </select>
        </div>
        <div class="form-group full">
          <label>词目 / 表达${isDe ? "（名词带定冠词，动词写不定式原型）" : ""}</label>
          <input id="cap-headword" class="input" required placeholder="${isDe ? "如 der Überblick / abnehmen / sich erinnern an + Akk" : "如 evidently / bear a resemblance to / put up with"}">
        </div>
      </div>

      <div class="sub-block">
        <div class="form-grid">
          <div class="form-group">
            <label>桥接释义 *</label>
            <input id="cap-gloss-zh" class="input" required placeholder="只填当前这一义项（勿剧透答案或冠词性别）">
          </div>
          <div class="form-group">
            <label>目标语简明释义（晋级后使用，勿含答案）</label>
            <input id="cap-gloss-l2" class="input" placeholder="${isDe ? "简明德语释义" : "简明英语释义"}">
          </div>
          <div class="form-group">
            <label>词性</label>
            <input id="cap-pos" class="input" placeholder="${isDe ? "Verb / Nomen / Adj. / Wendung" : "v. / n. / adj. / phr. v."}">
          </div>
          <div class="form-group">
            <label>音标 (IPA) · 难度级别</label>
            <div style="display:flex;gap:8px">
              <input id="cap-ipa" class="input" placeholder="/.../">
              <input id="cap-cefr" class="input" style="max-width:90px" placeholder="B1">
            </div>
          </div>
          <div class="form-group full">
            <label>词源 / 构词锚点</label>
            <input id="cap-etym" class="input" placeholder="${isDe ? "如 可分前缀 ab- + 强变化母词根 nehmen" : "如 拉丁语词根与同源联想"}">
          </div>
        </div>
      </div>

      <div id="cap-morph-box" class="sub-block"></div>

      <div class="sub-block">
        <div style="display:flex;align-items:center;justify-content:space-between">
          <span id="cap-context-label" style="font-size:0.9rem;color:var(--muted)"></span>
          <button id="btn-add-ctx-row" type="button" class="text-btn accent">+ 加一条例句</button>
        </div>
        <div id="cap-contexts-list" style="display:flex;flex-direction:column;gap:12px"></div>
      </div>

      <label class="checkbox-row" id="cap-skip-label">
        <input id="cap-skip-stage0" type="checkbox">
        <span>我已了解含义，跳过新词预览直接进入盲测</span>
      </label>

      <div style="display:flex;justify-content:flex-end;gap:10px">
        <button type="button" id="btn-cap-reset" class="btn">清空</button>
        <button id="btn-cap-save" type="submit" class="btn btn-primary">保存到本地词库</button>
      </div>
    </form>
  `;

  const langSel = document.getElementById("cap-lang");
  const renderMorphFields = (morph = {}) => {
    const lang = langSel.value;
    const box = document.getElementById("cap-morph-box");
    if (lang === "de") {
      box.innerHTML = `
        <span style="font-size:13px;color:var(--muted)">德语形态字段（按词性选填）</span>
        <div class="form-grid">
          <div class="form-group">
            <label>名词定冠词 · 复数</label>
            <div style="display:flex;gap:8px">
              <select id="m-gender" class="select" style="max-width:100px">
                <option value="">非名词</option>
                <option value="der" ${morph.gender === "der" ? "selected" : ""}>der</option>
                <option value="die" ${morph.gender === "die" ? "selected" : ""}>die</option>
                <option value="das" ${morph.gender === "das" ? "selected" : ""}>das</option>
              </select>
              <input id="m-plural" class="input" value="${esc(morph.plural || "")}" placeholder="die Tische">
            </div>
          </div>
          <div class="form-group">
            <label>动词变化类型（弱变化跳过机械三态死背）</label>
            <select id="m-vclass" class="select">
              <option value="">非动词</option>
              <option value="regular" ${morph.verb_class === "regular" ? "selected" : ""}>规则弱变化 (regular)</option>
              <option value="strong" ${morph.verb_class === "strong" ? "selected" : ""}>强变化 (strong)</option>
              <option value="mixed" ${morph.verb_class === "mixed" ? "selected" : ""}>混合变化 (mixed)</option>
              <option value="irregular" ${morph.verb_class === "irregular" ? "selected" : ""}>不规则 (irregular)</option>
            </select>
          </div>
          <div class="form-group">
            <label>现在时三单 / 过去时 (Präteritum)</label>
            <div style="display:flex;gap:8px">
              <input id="m-pres3" class="input" value="${esc(morph.pres_3sg || "")}" placeholder="nimmt mit">
              <input id="m-praet" class="input" value="${esc(morph.praeteritum || "")}" placeholder="nahm mit">
            </div>
          </div>
          <div class="form-group">
            <label>助动词 + 过去分词 / 可分前缀</label>
            <div style="display:flex;gap:8px">
              <select id="m-aux" class="select" style="max-width:80px">
                <option value="hat" ${(morph.perfekt_aux || "hat") === "hat" ? "selected" : ""}>hat</option>
                <option value="ist" ${morph.perfekt_aux === "ist" ? "selected" : ""}>ist</option>
              </select>
              <input id="m-p2" class="input" value="${esc(morph.partizip_ii || "")}" placeholder="mitgenommen">
              <input id="m-prefix" class="input" style="max-width:85px" value="${esc(morph.prefix || "")}" placeholder="前缀">
            </div>
          </div>
          <div class="form-group full">
            <label>配价 / 格支配（选填，如 an + Akk）</label>
            <input id="m-case" class="input" value="${esc(morph.case_gov || "")}" placeholder="an + Akk">
          </div>
        </div>
      `;
    } else {
      box.innerHTML = `
        <span style="font-size:13px;color:var(--muted)">英语形态字段（不规则动词选填）</span>
        <div class="form-grid">
          <div class="form-group">
            <label>动词类型</label>
            <select id="m-vclass" class="select">
              <option value="">非动词 / 默认</option>
              <option value="regular" ${morph.verb_class === "regular" ? "selected" : ""}>规则 (regular)</option>
              <option value="irregular" ${morph.verb_class === "irregular" ? "selected" : ""}>不规则 (irregular)</option>
            </select>
          </div>
          <div class="form-group">
            <label>过去时 / 过去分词</label>
            <div style="display:flex;gap:8px">
              <input id="m-past" class="input" value="${esc(morph.past || "")}" placeholder="forbade">
              <input id="m-pp" class="input" value="${esc(morph.past_participle || "")}" placeholder="forbidden">
            </div>
          </div>
        </div>
      `;
    }
  };

  const renderContextRows = () => {
    const list = document.getElementById("cap-contexts-list");
    const read = recognition();
    document.getElementById('cap-context-label').textContent = read ? '完整例句与中译（可不填，最多两条）' : '挖空例句池（每个空位用 ___ 表示）';
    document.getElementById('cap-skip-label').hidden = read;
    document.getElementById('btn-add-ctx-row').disabled = read && state.captureContexts.length >= 2;
    list.innerHTML = state.captureContexts
      .map(
        (ctx, idx) => `
      <div class="ctx-row-box" data-ctx-idx="${idx}">
        <div style="display:flex;justify-content:space-between;align-items:center">
          <span style="font-family:var(--font-mono);font-size:12px;color:var(--sub)">#${idx + 1}</span>
          ${state.captureContexts.length > 1 ? `<button type="button" class="text-btn btn-danger" data-del-ctx="${idx}">删除</button>` : ""}
        </div>
        <div class="form-grid">
          <div class="form-group full">
            <label>${read ? '目标语完整例句' : '挖空例句（含 ___）'}</label>
            <input class="input ctx-sentence" value="${esc(ctx.sentence)}" placeholder="${isDe ? "Gestern ___ er das Buch ___." : "The team remains ___ about the final outcome."}">
          </div>
          <div class="form-group" ${read ? 'hidden' : ''}>
            <label>空位答案（多空用 | 分隔）*</label>
            <input class="input ctx-answers" value="${esc((ctx.blank_answers || [ctx.target_form || ""]).join("|"))}" placeholder="${isDe ? "der Tisch 或 nahm|mit" : "optimistic 或 take|for granted"}">
          </div>
          <div class="form-group" ${read ? 'hidden' : ''}>
            <label>难度层级 · 时态提示</label>
            <div style="display:flex;gap:8px">
              <select class="select ctx-tier" style="max-width:130px">
                <option value="0" ${Number(ctx.inflection_tier) === 0 ? "selected" : ""}>基础原型</option>
                <option value="1" ${Number(ctx.inflection_tier) === 1 ? "selected" : ""}>常用变形</option>
                <option value="2" ${Number(ctx.inflection_tier) === 2 ? "selected" : ""}>高阶变形</option>
              </select>
              <input class="input ctx-tense" value="${esc(ctx.tense_hint || "")}" placeholder="时态/格提示">
            </div>
          </div>
          <div class="form-group">
            <label>${read ? '中文译文' : '例句译文'}</label>
            <input class="input ctx-trans" value="${esc(ctx.translation_zh || "")}" placeholder="例句译文">
          </div>
          <div class="form-group" ${read ? 'hidden' : ''}>
            <label>句级近义词白名单（逗号分隔）</label>
            <input class="input ctx-syns" value="${esc((ctx.valid_synonyms || []).join(", "))}" placeholder="hopeful, confident">
          </div>
        </div>
      </div>
    `
      )
      .join("");

    list.querySelectorAll("[data-del-ctx]").forEach((btn) => {
      btn.addEventListener("click", () => {
        syncContextRowsFromDom();
        state.captureContexts.splice(Number(btn.dataset.delCtx), 1);
        renderContextRows();
      });
    });
  };

  const syncContextRowsFromDom = () => {
    const rows = document.querySelectorAll("#cap-contexts-list [data-ctx-idx]");
    state.captureContexts = Array.from(rows).map((row) => {
      const sentence = row.querySelector(".ctx-sentence").value.trim();
      const rawAns = row.querySelector(".ctx-answers").value.trim();
      const blankAnswers = rawAns ? rawAns.split("|").map((s) => s.trim()).filter(Boolean) : [];
      const synsRaw = row.querySelector(".ctx-syns").value.trim();
      const validSynonyms = synsRaw ? synsRaw.split(/[,，]/).map((s) => s.trim()).filter(Boolean) : [];
      return {
        sentence,
        target_form: blankAnswers.join(" ... "),
        blank_answers: blankAnswers,
        inflection_tier: Number(row.querySelector(".ctx-tier").value || 0),
        tense_hint: row.querySelector(".ctx-tense").value.trim() || null,
        translation_zh: row.querySelector(".ctx-trans").value.trim(),
        collocation_hint: "",
        valid_synonyms: validSynonyms,
        difficulty: 1,
      };
    });
  };

  renderMorphFields();
  renderContextRows();
  target.onchange = () => {
    state.captureBook = target.value;
    syncContextRowsFromDom();
    renderContextRows();
  };
  langSel.addEventListener("change", () => {
    if (langSel.value !== state.currentLang) {
      nav.switchLanguageWorkspace(langSel.value);
    } else {
      renderMorphFields();
    }
  });

  document.getElementById("btn-add-ctx-row").addEventListener("click", () => {
    syncContextRowsFromDom();
    state.captureContexts.push(makeEmptyContext(0));
    renderContextRows();
  });

  document.getElementById("btn-cap-reset").addEventListener("click", () => {
    state.captureContexts = [makeEmptyContext(0)];
    renderCapture();
  });

  document.getElementById("capture-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (state.savingEntry) return;
    syncContextRowsFromDom();
    const lang = langSel.value;
    const headword = document.getElementById("cap-headword").value.trim();
    const glossZh = document.getElementById("cap-gloss-zh").value.trim();
    if (!headword || !glossZh) {
      showToast("词目和桥接释义不能为空");
      return;
    }

    const morphology = {};
    if (lang === "de") {
      const gender = document.getElementById("m-gender")?.value || "";
      const plural = document.getElementById("m-plural")?.value.trim() || "";
      const vclass = document.getElementById("m-vclass")?.value || "";
      const pres3 = document.getElementById("m-pres3")?.value.trim() || "";
      const praet = document.getElementById("m-praet")?.value.trim() || "";
      const aux = document.getElementById("m-aux")?.value || "hat";
      const p2 = document.getElementById("m-p2")?.value.trim() || "";
      const prefix = document.getElementById("m-prefix")?.value.trim() || "";
      const caseGov = document.getElementById("m-case")?.value.trim() || "";
      if (gender) {
        morphology.gender = gender;
        morphology.lemma = headword.split(" ").slice(-1)[0];
      }
      if (plural) morphology.plural = plural.includes(" ") ? plural : `die ${plural}`;
      if (vclass) {
        morphology.verb_class = vclass;
        morphology.infinitive = headword.split("+")[0].trim().replace(/^sich\s+/i, "").split(" ")[0];
      }
      if (pres3) morphology.pres_3sg = pres3;
      if (praet) morphology.praeteritum = praet;
      if (p2) {
        morphology.perfekt_aux = aux;
        morphology.partizip_ii = p2;
      }
      if (prefix) {
        morphology.separable = true;
        morphology.prefix = prefix;
      }
      if (caseGov) morphology.case_gov = caseGov;
    } else {
      const vclass = document.getElementById("m-vclass")?.value || "";
      const past = document.getElementById("m-past")?.value.trim() || "";
      const pp = document.getElementById("m-pp")?.value.trim() || "";
      if (vclass) {
        morphology.verb_class = vclass;
        morphology.base = headword;
      }
      if (past) morphology.past = past;
      if (pp) morphology.past_participle = pp;
    }

    const read = recognition();
    const rawValid = state.captureContexts.filter(c=>c.sentence || (read ? c.translation_zh : c.blank_answers.length));
    for (const c of rawValid) {
      if (read) {
        if (!c.sentence || c.sentence.includes('___') || !c.translation_zh) {
          showToast('认读例句必须是无挖空的完整句，并填写中文译文');
          return;
        }
        continue;
      }
      if (!c.sentence || !c.blank_answers.length) {
        showToast("已填写的例句必须同时包含挖空句与空位答案");
        return;
      }
      c.sentence = c.sentence.replace(/_{3,}/g, "___");
      const slotCount = (c.sentence.match(/___/g) || []).length;
      if (slotCount === 0) {
        showToast("每条挖空例句必须包含 ___ 占位符");
        return;
      }
      if (slotCount !== c.blank_answers.length) {
        showToast(`例句空位数（${slotCount}）与答案数量（${c.blank_answers.length}）不一致`);
        return;
      }
    }
    if (read && rawValid.length > 2) return showToast('每个认读义项最多两条例句');
    const validContexts = read ? rawValid.map(({sentence,translation_zh})=>({sentence,translation_zh})) : rawValid.length
      ? rawValid
      : [
          {
            sentence: "___",
            target_form: headword,
            blank_answers: [headword],
            inflection_tier: 0,
            tense_hint: null,
            translation_zh: "",
            collocation_hint: "",
            valid_synonyms: [],
            difficulty: 1,
          },
        ];

    const saveBtn = document.getElementById("btn-cap-save");
    state.savingEntry = true;
    if (saveBtn) {
      saveBtn.disabled = true;
      saveBtn.textContent = "保存中…";
    }
    try {
      const saved = await api.createEntry({
        book_id: state.captureBook,
        lang,
        entry_type: document.getElementById("cap-type").value,
        headword,
        pos: document.getElementById("cap-pos").value.trim(),
        cefr_level: document.getElementById("cap-cefr").value.trim().toUpperCase(),
        ipa: document.getElementById("cap-ipa").value.trim(),
        gloss_zh: glossZh,
        gloss_l2: document.getElementById("cap-gloss-l2").value.trim(),
        etymology_note: document.getElementById("cap-etym").value.trim(),
        morphology,
        contexts: validContexts,
        skip_stage0: !read && document.getElementById("cap-skip-stage0").checked,
      });
      if (!saveBtn?.isConnected) return;
      showToast(saved.reused ? `已沿用「${headword}」的学习记录，保留原词条并合并新例句` : `已保存「${headword}」`);
      state.captureContexts = [makeEmptyContext(0)];
      renderCapture();
    } catch (err) {
      showToast(err.message);
      if (saveBtn) {
        saveBtn.disabled = false;
        saveBtn.textContent = "保存到本地词库";
      }
    } finally {
      state.savingEntry = false;
    }
  });
}
