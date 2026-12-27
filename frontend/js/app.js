import { api } from "./api.js";
import { audioGuide, sound } from "./audio.js";
import { AntiIdleTimer } from "./timer.js";
import { displayGloss, displayTranslation, esc, bindBatch, openBookTools, openDictionaries } from "./catalog.js";
import { coverMarkup, bindEpigraph, planBreakdown } from './cover.js';
import { openCoverScope } from './cover-scope.js';
import { bindComparisons, formHint, readingNotes } from './lexicon.js';
import { bindRootLinks, rootBrowser } from './roots.js';
import { bindLookup, closeLookup } from './lookup.js';
import { bindPager, bindRemoval, bindIndex } from './library.js';
import { practiceView } from './practice.js';
import { placementView, bindRelearning } from './placement.js';
import { answerReady, bindAnswerInput, inComposition } from './answer-input.js';
import { bindProfiles } from './profiles.js';
import { applyTypography, bindTypography, typographyFields } from './typography.js';

// ---------------------------------------------------------------------------
// State
// ---------------------------------------------------------------------------

const state = {
  version: null,
  view: "cover",
  viewSeq: 0,
  studyReqSeq: 0,
  studyLoading: false,
  submitting: false,
  stage0Navigating: false,
  hintLoading: false,
  overriding: false,
  savingEntry: false,
  settings: null,
  plugins: [
    { code: "en", display_name: "English", native_label: "英语 · English", special_chars: [] },
    { code: "de", display_name: "Deutsch", native_label: "德语 · Deutsch", special_chars: ["ä", "ö", "ü", "ß", "Ä", "Ö", "Ü"] },
  ],
  currentLang: "de",
  studyStatus: "idle",
  cue: null,
  stage0Batch: null,
  stage0Stack: [],
  stage0Pos: 0,
  stage0QuizRemaining: 0,
  attemptNumber: 1,
  aids: {},
  lastSubmit: null,
  retypeCompleted: true,
  lastFocusedInput: null,
  captureTab: "batch",
  captureContexts: [],
  libQuery: "",
  libBook: "",
  libLevel: "",
  libOffset: 0,
  libSelection: '',
  books: [],
  captureBook: "",
  libIncludeSuspended: true,
};

const timer = new AntiIdleTimer(15, (tState) => {
  const el = document.getElementById("timer-status");
  if (!el) return;
  if (tState.paused) {
    el.classList.add("paused");
    el.innerHTML = `<span class="dot"></span>已暂停`;
    el.hidden = false;
  } else {
    el.classList.remove("paused");
    el.hidden = true;
  }
});

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function copyTextToClipboard(text) {
  if (navigator.clipboard && navigator.clipboard.writeText) {
    return navigator.clipboard.writeText(text).catch(() => fallbackCopy(text));
  }
  return Promise.resolve(fallbackCopy(text));
}

function fallbackCopy(text) {
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.style.position = "fixed";
  ta.style.opacity = "0";
  (document.querySelector('dialog[open]') || document.body).appendChild(ta);
  ta.select();
  try {
    if (!document.execCommand("copy")) throw new Error('无法复制，请手动选中提示词复制');
  } finally {
    ta.remove();
  }
}

let toastTimer = null;
function showToast(msg, duration = 2400) {
  const el = document.getElementById("toast");
  if (!el) return;
  el.textContent = msg;
  if (typeof el.showPopover === "function") {
    try {
      if (el.matches(":popover-open")) el.hidePopover();
      el.hidden = false;
      el.showPopover();
    } catch {
      el.hidden = false;
    }
  } else {
    el.hidden = false;
  }
  if (toastTimer) clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    if (typeof el.hidePopover === "function") {
      try {
        if (el.matches(":popover-open")) el.hidePopover();
      } catch {
        // ignore
      }
    }
    el.hidden = true;
  }, duration);
}

function normalizeTheme(theme) {
  if (theme === 'night') return 'night';
  if (theme === "light" || theme === "paper") return "paper";
  if (theme === "gruvbox") return "gruvbox";
  return "serika";
}

function applyTheme(theme) {
  const t = normalizeTheme(theme);
  document.documentElement.setAttribute("data-theme", t);
  document.getElementById('reading-toggle').textContent = t === 'paper' ? '◐ 夜读' : '◑ 暖纸';
  const setThemeSel = document.getElementById("set-theme");
  if (setThemeSel) setThemeSel.value = t;
}

function setActiveNav(view) {
  closeLookup();
  sound.cancelReadings();
  if (state.view === 'practice' || state.view === 'placement') {
    if (view === 'study') sound.stopSpeech();
    sound.lastSpoken = null;
  }
  state.view = view;
  document.body.dataset.view = view;
  window.scrollTo(0, 0);
  state.viewSeq += 1;
  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.nav === view);
  });
  if (view !== "study") {
    timer.stop();
    sound.stopSpeech();
    state.cue = null;
    state.lastSubmit = null;
  }
  return state.viewSeq;
}

function openModal(title, htmlContent, bindFn) {
  closeLookup();
  const dlg = document.getElementById("app-modal");
  document.getElementById("modal-title").textContent = title;
  const body = document.getElementById("modal-body");
  body.innerHTML = htmlContent;
  const shouldResumeTimer = timer._running && !timer._paused;
  if (shouldResumeTimer) {
    timer.pause(false);
  }
  const onClose = () => {
    dlg.removeEventListener("close", onClose);
    if (!dlg.open) {
      if (body.querySelector('.lex-sheet')) sound.stopSpeech();
      body.replaceChildren();
      sound.bufferReadings();
    }
    if (shouldResumeTimer && state.view === "study" && !state.lastSubmit?.committed && document.hasFocus()) {
      timer.resume();
    }
  };
  dlg.addEventListener("close", onClose);
  if (bindFn) bindFn(body, () => { if (dlg.open) dlg.close(); });
  if (!dlg.open) {
    dlg.showModal();
  }
}

function autoSizeInput(inp) {
  if (!inp || !inp.classList.contains("blank-input") || inp.closest(".form-field-box")) return;
  let minCh = 5.5;
  let pad = 2.0;
  if (inp.classList.contains("wide")) {
    minCh = 9;
    pad = 2.2;
  } else if (inp.classList.contains("word-slot")) {
    minCh = 4.2;
    pad = 1.6;
  }
  const len = inp.value.length;
  inp.style.width = `${Math.max(minCh, len + pad)}ch`;
}

function insertAtCursor(input, ch) {
  if (!input || input.disabled) return;
  const start = input.selectionStart ?? input.value.length;
  const end = input.selectionEnd ?? input.value.length;
  input.value = input.value.slice(0, start) + ch + input.value.slice(end);
  const pos = start + ch.length;
  input.setSelectionRange(pos, pos);
  input.focus();
  autoSizeInput(input);
  input.dispatchEvent(new Event("input", { bubbles: true }));
}

function currentPluginMeta() {
  return (
    state.plugins.find((p) => p.code === state.currentLang) ||
    state.plugins[0] || {
      code: state.currentLang,
      display_name: state.currentLang.toUpperCase(),
      native_label: state.currentLang.toUpperCase(),
      special_chars: [],
    }
  );
}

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

function hasUnsavedCaptureDraft() {
  if (state.view !== "capture") return false;
  if (document.getElementById('imp-raw-text')?.dataset.package) return true;
  const fields = ["imp-raw-text", "imp-words", "cap-headword", "cap-gloss-zh"];
  return fields.some((id) => {
    const el = document.getElementById(id);
    return el && el.value.trim().length > 0;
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

const ALT_GERMAN_MAP = { a: "ä", o: "ö", u: "ü", s: "ß", A: "Ä", O: "Ö", U: "Ü" };
const SPECIAL_CHAR_DIGIT_SLOTS = ["4", "5", "6", "7", "8", "9", "0"];

function buildSpecialCharMap(specialChars = []) {
  const map = {};
  for (let i = 0; i < Math.min(specialChars.length, SPECIAL_CHAR_DIGIT_SLOTS.length); i++) {
    map[SPECIAL_CHAR_DIGIT_SLOTS[i]] = specialChars[i];
  }
  return map;
}

function getDigitKey(e) {
  if (e.isComposing || e.keyCode === 229) return null;
  if (e.ctrlKey || e.metaKey || e.altKey || e.shiftKey) return null;
  if (/^[0-9]$/.test(e.key)) return e.key;
  return null;
}

function getNumpadDigitKey(e) {
  if (e.isComposing || e.keyCode === 229) return null;
  if (e.ctrlKey || e.metaKey || e.altKey || e.shiftKey) return null;
  if (e.code && e.code.startsWith("Numpad") && /^[0-9]$/.test(e.key)) return e.key;
  return null;
}

function getAltDigitKey(e) {
  if (e.isComposing || e.keyCode === 229) return null;
  if (!e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return null;
  if (/^[0-9]$/.test(e.key)) return e.key;
  if (e.code && /^Digit[0-9]$/.test(e.code)) return e.code.slice(5);
  return null;
}

function expandGermanAsciiJs(text) {
  return String(text || "")
    .replaceAll("ä", "ae")
    .replaceAll("ö", "oe")
    .replaceAll("ü", "ue")
    .replaceAll("Ä", "Ae")
    .replaceAll("Ö", "Oe")
    .replaceAll("Ü", "Ue")
    .replaceAll("ß", "ss");
}

function isEnterKey(e) {
  if (e.isComposing || e.keyCode === 229) return false;
  return e.key === "Enter" || e.code === "NumpadEnter";
}

function renderSpecialCharBar(specialChars = [], extraBtnClass = "") {
  if (!specialChars || !specialChars.length) return "";
  return `
    <div class="char-bar" aria-label="特殊字符快捷栏">
      ${specialChars
        .map((ch, idx) => {
          const key = SPECIAL_CHAR_DIGIT_SLOTS[idx] || "";
          return `<button type="button" class="char-btn ${extraBtnClass}" data-char="${esc(ch)}" title="${key ? `快捷键 ${key}` : ""}">${esc(ch)}${key ? `<span class="char-key">${key}</span>` : ""}</button>`;
        })
        .join("")}
    </div>
  `;
}

function handleGermanAltShortcut(e, input) {
  if (!e.altKey || e.ctrlKey || e.metaKey) return false;
  const key = e.shiftKey ? e.key.toUpperCase() : e.key.toLowerCase();
  const mapped = ALT_GERMAN_MAP[key];
  if (mapped) {
    e.preventDefault();
    insertAtCursor(input, mapped);
    return true;
  }
  return false;
}

const ERROR_TAG_LABELS = {
  gender_error: "冠词性别错",
  missing_article: "漏冠词",
  plural_error: "复数错",
  case_error: "格支配错",
  strong_verb_stem_error: "强变化词干错",
  irregular_verb_error: "不规则动词错",
  tense_error: "时态/变位错",
  aux_verb_error: "助动词错",
  separable_prefix_error: "可分前缀错",
  preposition_error: "介词搭配错",
  collocation_error: "搭配错",
  capitalization_error: "名词大小写",
  spelling_error: "拼写偏差",
  form_slip: "形态偏差",
  typo: "手误",
  valid_synonym: "有效近义词",
  near:'近义', equiv:'等义', narrower_of:'范围辨析', confusable:'易混',
  form_conflict:'替换条件不符', condition:'适用条件不符', allow:'本题特例', deny:'本题不接受',
  confirmed_allow:'已核准', confirmed_deny:'已核定不接受',
  recall_miss: "未提取",
  revealed: "已揭晓",
};

const LIFECYCLE_LABELS = {
  new: "新卡",
  encoded_pending_first_test: "待首测",
  active: "复习中",
  suspended: "已封存",
};

function tagLabel(tag) {
  return ERROR_TAG_LABELS[tag] || tag;
}

// ---------------------------------------------------------------------------
// View 1: Cover (Editorial Epigraph Page)
// ---------------------------------------------------------------------------

const reviewModes = {due: '全部到期', cap: '限量复习', target: '定量补足'};

function dailyPlanFields(s) {
  return `<div class="plan-fields">
    <label>每日新词（0–500）
      <input id="set-daily-new" class="input" type="number" required min="0" max="500" value="${s.daily_new_limit}">
    </label>
    <label>每日认读新词（0–500）
      <input id="set-recognition-new" class="input" type="number" required min="0" max="500" value="${s.recognition?.daily_new_limit ?? s.daily_recognition_new_limit ?? state.settings?.daily_recognition_new_limit ?? 30}">
    </label>
    <label>复习方式
      <select id="set-review-mode" class="select">${Object.entries(reviewModes).map(([key, label]) =>
        `<option value="${key}" ${key === s.daily_review_mode ? 'selected' : ''}>${label}</option>`).join('')}</select>
    </label>
    <label>每日复习（0–5,000）
      <input id="set-daily-review" class="input" type="number" required min="0" max="5000" value="${s.daily_review_limit}">
    </label>
  </div>
  <div class="book-note" id="plan-description" aria-live="polite"></div>
  <div class="book-note">各语种使用相同计划，进度分开统计，每天零点重算。新词看完预览就计入，设为 0 可暂停引入。复习按义项去重，跳过预览直接盲测的词计入复习。首测、纠错复测和形态专项可继续完成。</div>`;
}

function bindDailyPlan(root) {
  const mode = root.querySelector('#set-review-mode');
  const limit = root.querySelector('#set-daily-review');
  const update = () => {
    limit.disabled = mode.value === 'due';
    limit.closest('label').hidden = limit.disabled;
    root.querySelector('#plan-description').textContent = {
      due: '按记忆曲线复习全部到期词，不设数量上限。',
      cap: '只复习到期词，达到上限就停。剩余词保留原到期日，调高上限即可继续。',
      target: '优先复习到期词，数量不足时按到期顺序提前练习已学词。提前作答也会更新下次复习日期。',
    }[mode.value];
  };
  mode.onchange = update;
  update();
  return () => ({daily_new_limit: root.querySelector('#set-daily-new').valueAsNumber,
    daily_recognition_new_limit: root.querySelector('#set-recognition-new').valueAsNumber,
    daily_review_mode: mode.value, daily_review_limit: limit.disabled ? state.settings.daily_review_limit : limit.valueAsNumber});
}

function editDailyPlan(s) {
  openModal('每日计划', `<form class="book-form" id="daily-plan-form">
    ${dailyPlanFields(s)}
    <button class="btn btn-primary" type="submit">保存并应用</button>
    <div class="book-note" role="alert"></div></form>`, (body, close) => {
    const form = body.querySelector('form');
    const read = bindDailyPlan(form);
    form.onsubmit = async e => {
      e.preventDefault();
      if (form.dataset.busy) return;
      form.dataset.busy = '1';
      form.querySelector('button').disabled = true;
      try {
        state.settings = await api.saveSettings({...state.settings, ...read()});
        if (form.isConnected) close();
        await renderCover();
      } catch (err) {
        form.querySelector('[role=alert]').textContent = err.message;
        delete form.dataset.busy;
        form.querySelector('button').disabled = false;
      }
    };
  });
}

function dailyProgress(s) {
  const mode = s.daily_review_mode;
  const {notes, recognition} = planBreakdown(s);
  if (s.new_available) notes.unshift(`可学新词 ${s.new_available}`);
  return `<div class="daily">
    <span>新学 <b>${s.introduced_today}</b> / ${s.daily_new_limit}</span>
    <span>复习 <b>${s.reviewed_today}</b>${mode === 'due' ? '' : ` / ${s.daily_review_limit}`} · ${reviewModes[mode]}</span>
    <button class="text-btn accent" id="btn-daily-plan">调整每日计划</button>
    <div class="plan-note">${notes.join('　·　') || '当前范围暂无待练任务'}</div>
    ${recognition ? `<div class="plan-note">${recognition}</div>` : ''}
  </div>`;
}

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
// View 2: Focus Study Stage
// ---------------------------------------------------------------------------

function renderPractice(bookId = '', rootId = '') {
  const seq = setActiveNav('practice');
  practiceView({ lang:state.currentLang, bookId, rootId, exit:renderCover, isCurrent:()=>state.viewSeq===seq,
    autoSizeInput, insertAtCursor, showToast });
}

function renderPlacement() {
  const seq = setActiveNav('placement'), lang = state.currentLang;
  sound.lastSpoken = null;
  placementView({lang, exit:renderCover, isCurrent:()=>state.viewSeq===seq && state.currentLang===lang,
    specialChars:currentPluginMeta().special_chars || [], autoSizeInput, insertAtCursor,
    expandGermanAscii:state.settings?.german_ascii_grading ? expandGermanAsciiJs : null,
    handleGermanAltShortcut, renderSpecialCharBar, showToast});
}

async function startStudy(forceBypass = false) {
  const started = performance.now();
  const myViewSeq = setActiveNav("study");
  const reqSeq = ++state.studyReqSeq;
  const reqLang = state.currentLang;
  state.studyLoading = true;
  state.submitting = false;
  state.stage0Navigating = false;
  state.hintLoading = false;
  timer.stop();
  sound.stopSpeech();
  state.cue = null;
  state.lastSubmit = null;
  state.attemptNumber = 1;
  state.aids = {};
  sound.lastSpoken = null;
  state.retypeCompleted = true;
  state.lastFocusedInput = null;

  try {
    const res = await api.nextSessionItem(reqLang, forceBypass, state.studyFilter || 'all');
    if (reqSeq !== state.studyReqSeq || myViewSeq !== state.viewSeq || reqLang !== state.currentLang) return;
    state.studyStatus = res.status;
    state.studySummary = res.queue_summary;
    if (res.status === "item") {
      state.cue = res.cue;
      state.earlyReview = !!res.early_review;
      state.attemptNumber = res.cue.attempt_number || 1;
      for (const [aid,flag] of Object.entries({audio:'used_audio',zh:'used_chinese',text:'used_text',paste:'pasted'})) {
        if (res.cue.aids?.includes(aid)) state.aids[flag] = true;
      }
      state.stage0QuizRemaining = res.stage0_quiz_remaining || 0;
      if (res.cue.mode === "stage0_encode") {
        state.stage0Batch = res.stage0_batch || {
          index: 1,
          target_size: 1,
          viewed_ids: [],
          is_last_in_batch: true,
        };
        const viewed = state.stage0Batch.viewed_ids || [];
        state.stage0Stack = [...viewed, res.cue.card_id];
        state.stage0Pos = state.stage0Stack.length - 1;
      } else {
        state.stage0Batch = null;
        state.stage0Stack = [];
        state.stage0Pos = 0;
      }
      renderStudyItem();
      if (res.cue.mode === 'recognition') performance.measure('engel-recognition-ready', {start:started});
    } else {
      state.cue = null;
      state.stage0Batch = null;
      state.stage0Stack = [];
      state.stage0Pos = 0;
      state.stage0QuizRemaining = 0;
      timer.stop();
      renderStudyDone(res.queue_summary);
    }
  } catch (err) {
    if (reqSeq === state.studyReqSeq && myViewSeq === state.viewSeq) {
      showToast(err.message);
    }
  } finally {
    if (reqSeq === state.studyReqSeq) {
      state.studyLoading = false;
    }
  }
}

async function navigateStage0(delta) {
  if (state.stage0Navigating || state.studyLoading) return;
  if (!state.cue || state.cue.mode !== "stage0_encode") return;
  const targetPos = state.stage0Pos + delta;
  if (targetPos < 0) return;

  const myViewSeq = state.viewSeq;
  state.stage0Navigating = true;
  sound.stopSpeech();

  if (targetPos < state.stage0Stack.length) {
    try {
      const res = await api.getStage0Card(state.stage0Stack[targetPos]);
      if (myViewSeq !== state.viewSeq) return;
      state.stage0Pos = targetPos;
      state.cue = res.cue;
      renderStudyItem();
    } catch (err) {
      showToast(err.message);
    } finally {
      state.stage0Navigating = false;
    }
    return;
  }

  // Advancing past the frontier card encodes it and moves to the next word or starts the batch quiz
  try {
    await api.completeStage0(state.cue.card_id);
    if (myViewSeq !== state.viewSeq) return;
    state.stage0Navigating = false;
    await startStudy(false);
  } catch (err) {
    state.stage0Navigating = false;
    showToast(err.message);
  }
}

function studyFilterBar() {
  if (!state.studySummary?.recognition?.enabled) return '';
  return `<div class="recognition-controls" aria-label="训练筛选">${Object.entries({all:'全部',recall:'仅默写',recognition:'仅认读'}).map(([key,label]) =>
    `<button class="btn btn-sm" data-study-filter="${key}" aria-pressed="${(state.studyFilter || 'all') === key}">${label}</button>`).join('')}</div>`;
}

function bindStudyFilter(root) {
  root.querySelectorAll('[data-study-filter]').forEach(btn => btn.onclick = () => {
    if (state.submitting) return;
    state.studyFilter = btn.dataset.studyFilter;
    startStudy();
  });
}

const recognitionRatings = ['忘了','模糊','记得','很熟'];

function renderRecognition() {
  const cue = state.cue;
  const r = cue.recognition;
  const vp = document.getElementById('viewport');
  const examples = r.examples || [];
  const last = state.lastRecognition?.lang === cue.lang ? state.lastRecognition : null;
  vp.innerHTML = `<div class="study-wrap recognition-study">
    ${studyFilterBar()}
    <div class="stage-crumb"><span>${esc(cue.lang.toUpperCase())} / 认读</span></div>
    <section class="recognition-card" aria-label="认读卡">
      <h2>${esc(r.headword)}</h2><p>${esc(r.ipa || '')} ${esc(r.pos || '')}</p>
      <button id="btn-audio-clue" type="button" class="btn btn-sm">播放读音</button>
      ${sound.voicePicker(cue.lang)}
      ${cue.flipped ? `<div id="recognition-reveal" aria-live="polite">
        <p class="recognition-gloss">${esc(r.gloss_zh)}</p>
        <div data-recognition-roots></div>
        ${r.gloss_l2 ? `<p>${esc(r.gloss_l2)}</p>` : ''}
        ${r.etymology_note ? `<p>${esc(r.etymology_note)}</p>` : ''}
        ${Array.isArray(r.collocations) && r.collocations.length ? `<p>${r.collocations.filter(x=>typeof x==='string').map(esc).join(' · ')}</p>` : ''}
        ${examples.map(x=>`<p>${esc(x.sentence)}<br>${esc(x.translation_zh)}${x.collocation_hint ? `<br>${esc(x.collocation_hint)}` : ''}</p>`).join('')}
        <div class="recognition-controls">${recognitionRatings.map((label,i)=>`<button class="btn" data-recognition-rating="${i+1}">${i+1} ${label}<br><small>${esc(cue.intervals[i])}</small></button>`).join('')}</div>
      </div>` : `<div class="recognition-controls">
        ${examples.length ? '<button id="recognition-example" class="btn">看例句 <kbd>E</kbd></button>' : ''}
        <button id="recognition-flip" class="btn btn-primary">显示释义 <kbd>Space</kbd></button>
      </div>${cue.example_seen ? examples.map(x=>`<p>${esc(x.sentence)}</p>`).join('') : ''}`}
    </section>
    <div class="recognition-controls">
      ${last ? '<button id="recognition-override" class="text-btn">改上一张自评</button>' : ''}
      <button id="recognition-calibrate" class="text-btn">校准熟练度</button>
      <button id="recognition-suspend" class="text-btn">封存此卡</button>
    </div>
  </div>`;
  bindStudyFilter(vp);
  bindRecognitionOverride(vp,last);
  const notes = vp.querySelector('[data-recognition-roots]');
  if (notes) api.entryRelations(cue.entry_source,cue.entry_id).then(({root_data})=>{
    if (notes.isConnected) notes.innerHTML = readingNotes({root_data});
  }).catch(()=>{ if (notes.isConnected) notes.textContent='词根暂时无法读取'; });
  sound.bindRead(vp.querySelector('#btn-audio-clue'),cue.lang,r.headword,'word');
  sound.bufferReadings();
  vp.querySelector('#recognition-flip')?.addEventListener('click',()=>recognitionAction('flip'));
  vp.querySelector('#recognition-example')?.addEventListener('click',()=>recognitionAction('example'));
  vp.querySelectorAll('[data-recognition-rating]').forEach(btn=>btn.onclick=()=>scoreRecognition(Number(btn.dataset.recognitionRating)));
  vp.querySelector('#recognition-calibrate').onclick = () => openModal('校准认读熟练度',
    `<div class="recognition-controls">${Object.entries({reset:'重置排期',fresh_1d:'1 天',familiar_7d:'7 天',known_30d:'30 天',mastered_90d:'90 天'}).map(([key,label])=>`<button class="btn" data-preset="${key}">${label}</button>`).join('')}</div>`,
    (body,close)=>body.querySelectorAll('button').forEach(btn=>btn.onclick=async()=>{
      try { await api.setFamiliarity(cue.card_id,{preset:btn.dataset.preset}); close(); if (state.cue===cue) startStudy(); }
      catch(err) { showToast(err.message); }
    }));
  vp.querySelector('#recognition-suspend').onclick = async () => {
    if (state.submitting || !confirm('封存这张认读卡？同一义项的默写卡不受影响。')) return;
    try { await api.suspendCard(cue.card_id,true); if (state.cue===cue) startStudy(); }
    catch(err) { showToast(err.message); }
  };
}

function bindRecognitionOverride(root,last) {
  if (!last) return;
  root.querySelector('#recognition-override')?.addEventListener('click',()=>{
    openModal('改上一张认读自评', `<div class="recognition-controls">${recognitionRatings.map((label,i)=>
      `<button class="btn" data-rating="${i+1}">${i+1} ${label}</button>`).join('')}</div>`, (body,close)=>{
      body.querySelectorAll('[data-rating]').forEach(btn=>btn.onclick=async()=>{
        try { const res=await api.overrideRating(last.log_id,Number(btn.dataset.rating)); close(); showToast(`已改判 · ${res.next_due_human}`); }
        catch(err) { showToast(err.message); }
      });
    });
  });
}

async function recognitionAction(action) {
  const cue = state.cue;
  if (state.submitting || !cue || cue.flipped || (action==='example' && cue.example_seen)) return;
  state.submitting = true;
  try {
    const res = await api.recognitionAction(cue,action);
    if (state.cue!==cue || state.view!=='study') return;
    cue.flipped = res.flipped;
    cue.example_seen = res.example_seen;
    renderRecognition();
  } catch(err) { if (state.cue===cue) showToast(err.message); }
  finally { if (state.cue===cue) state.submitting=false; }
}

async function scoreRecognition(rating) {
  const cue = state.cue;
  if (!cue?.flipped || state.submitting) return;
  const started = performance.now();
  state.submitting = true;
  try {
    const result = await api.submitRecognition(cue,rating);
    if (state.cue!==cue || state.view!=='study') return;
    state.lastRecognition={...result,lang:cue.lang};
    await startStudy();
    if (state.view==='study' && state.cue?.mode==='recognition') performance.measure('engel-recognition-next',{start:started});
  } catch(err) { if (state.cue===cue) showToast(err.message); }
  finally { if (state.cue===cue) state.submitting=false; }
}

function renderStudyItem() {
  const vp = document.getElementById("viewport");
  const cue = state.cue;
  if (cue.mode === 'recognition') {
    renderRecognition();
    if (sound.autoplay) sound.speak(cue.lang,cue.recognition.headword,'word');
    return;
  }
  const batchTotal = Math.max(state.stage0Batch?.target_size || 1, state.stage0Stack.length || 1);
  const modeMap = {
    stage0_encode: `阶段 0 · 新词 ${state.stage0Pos + 1}/${batchTotal}`,
    cloze: state.stage0QuizRemaining > 0 ? `首测 · 余 ${state.stage0QuizRemaining}` : cue.stage >= 2 ? '语境回忆' : '填空复习',
    bare_cue: "无例句",
    form_drill: "形态专项",
  };

  const crumbs = [
    cue.lang.toUpperCase(),
    cue.pos || null,
    cue.cefr_level || null,
    cue.mode === 'cloze' || cue.mode === 'bare_cue'
      ? cue.zh_only || cue.bridge_only ? `阶段 ${cue.stage} · ${cue.bridge_lang === 'en' ? '英语' : '中文'}释义` : cue.stage >= 2 ? `阶段 ${cue.stage} · ${cue.gloss_l2 ? '目标语' : '缺目标语释义，暂用桥接释义'}` : '阶段 1 · 桥接释义'
      : null,
    cue.is_holdout === true ? '满级 · 新语境' : modeMap[cue.mode] || null,
    cue.is_retest ? "复测" : null,
    state.earlyReview ? '提前复习' : null,
  ].filter(Boolean);

  const showTimer = cue.mode !== "stage0_encode";

  vp.innerHTML = `
    <div class="study-wrap">
      <div class="stage-crumb">
        <div class="stage-crumb-left">
          <span class="crumb-accent">${esc(crumbs[0])}</span>
          ${crumbs.slice(1).map((c) => `<span>/</span><span>${esc(c)}</span>`).join("")}
        </div>
        <div class="stage-crumb-right">
          ${showTimer ? `<span id="timer-status" class="timer-status" hidden><span class="dot"></span>已暂停</span>` : ""}
        </div>
      </div>
      ${studyFilterBar()}

      <div id="stage-body"></div>
      <div id="feedback-slot"></div>
    </div>
  `;
  bindStudyFilter(vp);

  if (cue.mode === "stage0_encode") {
    timer.stop();
    renderStage0Body();
  } else {
    renderActiveBody();
    const idleSec = (state.settings && state.settings.idle_timeout_sec) || 15;
    timer.start(idleSec);
  }
}

function renderSovereigntyInlineControls() {
  return `
    <select id="stage-fam-select" class="inline-select" title="手动调整熟练度">
      <option value="">调熟度</option>
      <option value="fresh_1d">1 天后</option>
      <option value="familiar_7d">7 天后</option>
      <option value="known_30d">30 天后</option>
      <option value="mastered_90d">满级 · 90 天后</option>
      <option value="custom">自定义天数…</option>
      <option value="reset">重置新卡</option>
    </select>
    <button id="btn-stage-suspend" class="text-btn" title="标熟封存，踢出队列">踢出队列</button>
  `;
}

function bindSovereigntyInlineControls() {
  const cue = state.cue;
  const suspBtn = document.getElementById("btn-stage-suspend");
  if (suspBtn) {
    suspBtn.addEventListener("click", async () => {
      try {
        await api.suspendCard(cue.card_id, true);
        showToast("已标熟封存并踢出队列（随时可在「词库」恢复）");
        await startStudy(false);
      } catch (err) {
        showToast(err.message);
      }
    });
  }
  const famSel = document.getElementById("stage-fam-select");
  if (famSel) {
    famSel.addEventListener("change", async (e) => {
      const val = e.target.value;
      if (!val) return;
      e.target.value = "";
      if (val === "custom") {
        promptCustomFamiliarity(cue.card_id, () => startStudy(false));
        return;
      }
      try {
        const res = await api.setFamiliarity(cue.card_id, { preset: val });
        showToast(`已调整 → ${res.next_due_human}`);
        await startStudy(false);
      } catch (err) {
        showToast(err.message);
      }
    });
  }
}

function renderStage0Body() {
  const p = state.cue.encode_preview;
  const body = document.getElementById("stage-body");

  let familyHtml = "";
  if (p.principal_parts && p.principal_parts.length) {
    const startsWithHw =
      String(p.principal_parts[0] || "").trim().toLowerCase() === String(p.headword || "").trim().toLowerCase();
    const partsText = startsWithHw
      ? p.principal_parts.map(esc).join(" · ")
      : `${esc(p.headword)} → ${p.principal_parts.map(esc).join(" · ")}`;
    const classTag =
      state.cue.lang === "de"
        ? p.verb_class === "regular"
          ? "[规则弱变化]"
          : "[强变化主干]"
        : p.verb_class === "regular"
          ? "[规则动词]"
          : "[不规则三态]";
    familyHtml = `<div class="family-line">
         <span>${partsText}</span>
         <span class="tag-sub">${classTag}</span>
       </div>`;
  }

  const nounHtml = p.noun_forms
    ? `<div class="family-line">
         <span>${esc(p.noun_forms.singular)}</span>
         <span class="tag-sub">/ 复数</span>
         <span>${esc(p.noun_forms.plural)}</span>
       </div>`
    : "";

  const gloss = displayGloss(p);
  const glossL2 = p.gloss_l2?.trim();
  const usageIpa = p.usage_ipa || p.extra_fields?.usage_ipa || {};
  const usages = p.usages || p.extra_fields?.usages || [];
  const sampleUsage = usages.find(u => u.id === p.sample_context?.usage_id);
  const sampleMeta = sampleUsage ? [sampleUsage.pos, usageIpa[sampleUsage.id], displayGloss(sampleUsage)].filter(Boolean).join(' · ') : '';
  const sampleHtml = p.sample_context
    ? `<div class="sample-sentence">
         <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap">
           <div class="l2-line">${esc(p.sample_context.sentence_filled)}</div>
           <button id="btn-s0-play-sent" type="button" class="audio-btn" title="朗读例句 (2)">🔊 例句 <kbd>2</kbd></button>
         </div>
         <div class="zh-line">${sampleMeta ? `${esc(sampleMeta)}　` : ''}${esc(displayTranslation(p.sample_context))}</div>
       </div>`
    : "";

  const atFrontier = state.stage0Pos >= state.stage0Stack.length - 1;
  const canGoBack = state.stage0Pos > 0;
  const viewedReadyCount = Math.max(0, state.stage0Stack.length - 1);
  const isLastInBatch = atFrontier && Boolean(state.stage0Batch?.is_last_in_batch);
  const nextLabel = isLastInBatch ? `开始盲测 <kbd>Enter</kbd>` : `下一个 <kbd>Enter</kbd>`;

  body.innerHTML = `
    <div class="encode-stage">
      <div class="encode-headword">
        <span>${esc(p.headword)}</span>
        ${p.ipa ? `<span class="ipa-text">${esc(p.ipa)}</span>` : ""}
        <button id="btn-s0-play-word" type="button" class="audio-btn" title="朗读词条 (1)">🔊 读音 <kbd>1</kbd></button>
        ${sound.voicePicker(state.cue.lang)}
      </div>

      ${familyHtml}
      ${nounHtml}

      <hr class="rule">

      <div>
        <div class="gloss-zh">${esc(gloss)}</div>
        ${glossL2 && glossL2 !== gloss && usages.length < 2 ? `<div class="gloss-l2">${esc(glossL2)}</div>` : ""}
      </div>

      ${p.etymology_note ? `<div class="etym-text">${esc(p.etymology_note)}</div>` : ""}

      ${sampleHtml}
      ${readingNotes(p)}

      <div class="stage-footer">
        <div class="stage-footer-left">
          ${canGoBack ? `<button id="btn-s0-prev" type="button" class="text-btn" title="回到上一个新词 (← / 退格)">← 上一个 <kbd>←</kbd></button>` : ""}
          ${viewedReadyCount > 0 && !isLastInBatch ? `<button id="btn-s0-quiz-now" type="button" class="text-btn accent" title="立刻对已看的新词开始盲测 (3)"><kbd>3</kbd> 提前开测 (${viewedReadyCount})</button>` : ""}
        </div>
        <div class="stage-footer-right">
          ${renderSovereigntyInlineControls()}
          <button id="btn-stage0-done" class="btn btn-primary">${nextLabel}</button>
        </div>
      </div>
    </div>
  `;

  bindSovereigntyInlineControls();
  const s0Lang = state.cue.lang;
  sound.bindRead(body.querySelector('#btn-s0-play-word'), s0Lang, p.headword, 'word');
  sound.bindRead(body.querySelector('#btn-s0-play-sent'), s0Lang, p.sample_context?.sentence_filled, 'sentence');
  sound.bufferReadings();
  document.getElementById("btn-s0-prev")?.addEventListener("click", () => navigateStage0(-1));
  document.getElementById("btn-s0-quiz-now")?.addEventListener("click", () => startStudy(true));
  if (sound.autoplay) {
    sound.speak(s0Lang, p.headword, "word");
  }
  document.getElementById("btn-stage0-done").addEventListener("click", () => navigateStage0(1));
}

function collectCurrentAnswers(cue) {
  const inputs = Array.from(document.querySelectorAll("#stage-body .blank-input"));
  if (cue.mode === "cloze") {
    const groups = Array.from({ length: cue.blank_count || 1 }, () => []);
    for (const inp of inputs) {
      const g = Number(inp.dataset.blankGroup ?? 0);
      const val = inp.value.trim();
      if (val && groups[g]) groups[g].push(val);
    }
    return groups.map((parts) => parts.join(" "));
  }
  return inputs.map((inp) => inp.value);
}

function bridgeAidHtml(cue) {
  if (cue.card_type !== 'concept_recall' || ![2, 3].includes(cue.stage) || !cue.gloss_l2 ||
      !['cloze', 'bare_cue'].includes(cue.mode) || cue.bridge_only || cue.zh_only) return '';
  const english = cue.bridge_lang === 'en';
  if (english && (cue.lang !== 'de' || !['B1','B2','C1','C2'].includes(cue.cefr_level))) return '';
  const shown = english ? cue.assisted_bridge : cue.assisted_zh;
  if (shown) return `<div class="zh-aid">桥接辅助 · ${esc(shown)}</div>`;
  return `<div class="zh-aid" aria-live="polite"><button id="btn-zh-aid" class="text-btn" type="button" title="提供桥接释义，本题按辅助回忆记录">看桥接释义</button></div>`;
}

function renderActiveBody() {
  const cue = state.cue;
  const body = document.getElementById("stage-body");

  let mainStageHtml = "";
  if (cue.mode === "form_drill") {
    mainStageHtml = `
      <div class="form-drill-prompt">${esc(cue.form_prompt)}</div>
      <div class="form-drill-grid">
        ${cue.form_fields
          .map(
            (f, idx) => `
          <div class="form-field-box">
            <label for="blank-${idx}">${esc(f.label)}</label>
            <input id="blank-${idx}" class="blank-input" data-blank-group="${idx}" data-slot-idx="${idx}" type="text"
              autocomplete="off" autocorrect="off" autocapitalize="off" spellcheck="false"
              placeholder="${esc(f.placeholder || "")}">
          </div>
        `
          )
          .join("")}
      </div>
    `;
  } else if (cue.mode === "bare_cue") {
    const bareWords = cue.blank_word_counts?.[0] || 1;
    const bareSub = [
      cue.collocation_hint ? `结构残片：${cue.collocation_hint}` : null,
      bareWords > 1 ? `共 ${bareWords} 词` : null,
    ].filter(Boolean);
    mainStageHtml = `
      <div class="cue-header">
        <div class="cue-meaning">${esc(cue.gloss_l2 || cue.gloss_bridge || cue.gloss_zh)}</div>
        ${bareSub.length ? `<div class="cue-subhint">${bareSub.map(esc).join(" · ")}</div>` : ""}
      </div>
      <div class="cloze-sentence">
        <input id="blank-0" class="blank-input wide" data-blank-group="0" data-slot-idx="0" type="text"
          autocomplete="off" autocorrect="off" autocapitalize="off" spellcheck="false"
          placeholder="直接输出目标表达">
      </div>
    `;
  } else {
    const parts = cue.sentence_parts || ["", ""];
    const wordCounts =
      cue.blank_word_counts && cue.blank_word_counts.length === cue.blank_count
        ? cue.blank_word_counts
        : Array(cue.blank_count).fill(1);
    const totalSlots = wordCounts.reduce((acc, n) => acc + Math.max(1, n || 1), 0);

    let sentenceHtml = "";
    let slotIdx = 0;
    for (let g = 0; g < cue.blank_count; g++) {
      sentenceHtml += esc(parts[g] || "");
      const wc = Math.max(1, wordCounts[g] || 1);
      sentenceHtml += `<span class="word-slot-group" data-blank-group="${g}">`;
      for (let w = 0; w < wc; w++) {
        const cls =
          totalSlots === 1
            ? "blank-input wide"
            : wc > 1
              ? "blank-input word-slot"
              : "blank-input";
        sentenceHtml += `<input id="blank-${slotIdx}" class="${cls}" data-blank-group="${g}" data-word-idx="${w}" data-slot-idx="${slotIdx}" type="text"
          autocomplete="off" autocorrect="off" autocapitalize="off" spellcheck="false">`;
        slotIdx += 1;
      }
      sentenceHtml += `</span>`;
    }
    sentenceHtml += esc(parts[cue.blank_count] || "");

    mainStageHtml = `
      <div class="cue-header${parts.some(part => part.trim()) ? ' cue-context' : ''}">
        ${cue.gloss_bridge || cue.gloss_zh ? `<div class="cue-meaning">${esc(cue.gloss_bridge || cue.gloss_zh)}</div>` : ""}
        ${cue.gloss_l2 ? `<div class="gloss-l2">${esc(cue.gloss_l2)}</div>` : ""}
        ${formHint(cue.tense_hint)}
        ${totalSlots > 1 ? `<div class="cue-subhint">共 ${totalSlots} 词 · 空格跳下一空</div>` : ''}
      </div>
      <div class="cloze-sentence">${sentenceHtml}</div>
    `;
  }

  const charBarHtml = renderSpecialCharBar(cue.special_chars);
  const specialDigitMap = buildSpecialCharMap(cue.special_chars);

  body.innerHTML = `
    <div style="display:flex;flex-direction:column;gap:1.35rem">
      ${mainStageHtml}
      ${cue.resumed ? `<div class="book-note">继续上次的题目${cue.attempt_number>1?' · 重试中':''}${cue.aids?.length?' · 已保留辅助记录':''}</div>` : ''}
      ${bridgeAidHtml(cue)}
      ${charBarHtml}
      <div id="hints-area" class="hints-area">${renderHintsHtml(cue)}</div>

      <div class="stage-footer">
        <div class="stage-footer-left">
          <button id="btn-hint" class="text-btn" title="提示（小键盘 1 / Alt+1 / F1）" ${cue.hint_level >= 2 ? "disabled" : ""}>
            <kbd>1</kbd> ${cue.hint_level === 0 ? "提示" : cue.hint_level === 1 ? "字母骨架" : "已提示"}
          </button>
          <button id="btn-audio-clue" class="text-btn" title="听目标词读音（F2 / 小键盘 2 / Alt+2 / Alt+L）"><kbd>F2</kbd> 听发音</button>
          <button id="btn-reveal" class="text-btn" title="直接看答案（小键盘 3 / Alt+3 / 空框回车）"><kbd>3</kbd> 直接看答案</button>
          <button id="btn-submit" class="text-btn accent" title="空着按 Enter 直接揭晓，填完按 Enter 提交"><kbd>Enter</kbd> 揭晓</button>
        </div>
        <div class="stage-footer-right">
          ${renderSovereigntyInlineControls()}
        </div>
      </div>
    </div>
  `;

  bindSovereigntyInlineControls();

  const inputs = Array.from(body.querySelectorAll(".blank-input"));
  const syncEnterLabel = () => {
    const submitBtn = document.getElementById("btn-submit");
    if (!submitBtn) return;
    const hasText = inputs.some((el) => el.value.trim().length > 0);
    document.getElementById('btn-reveal').hidden = !hasText;
    submitBtn.innerHTML = hasText ? `<kbd>Enter</kbd> 提交` : `<kbd>Enter</kbd> 揭晓`;
  };

  const markPaste = () => {
    if (state.aids.pasted) return;
    state.aids.pasted = true;
    api.recordAid(cue,'paste').catch(() => { if (!state.submitting && !state.lastSubmit) showToast('粘贴记录将在提交时保存'); });
  };
  inputs.forEach((inp, idx) => {
    bindAnswerInput(inp,cue.lang);
    inp.setAttribute('aria-label', `填写答案 ${idx + 1} / ${inputs.length}`);
    autoSizeInput(inp);
    inp.addEventListener("focus", () => {
      state.lastFocusedInput = inp;
    });
    inp.addEventListener("paste", (e) => {
      markPaste();
      if (cue.mode !== "cloze" || inputs.length <= 1) return;
      const raw = (e.clipboardData || window.clipboardData)?.getData("text") || "";
      const words = raw.trim().split(/\s+/).filter(Boolean);
      if (words.length <= 1) return;
      e.preventDefault();
      let cur = idx;
      for (const word of words) {
        if (cur >= inputs.length) break;
        inputs[cur].value = word;
        autoSizeInput(inputs[cur]);
        cur += 1;
      }
      const focusIdx = Math.min(cur - 1, inputs.length - 1);
      inputs[focusIdx].focus();
      syncEnterLabel();
      timer.recordKeystroke();
    });
    inp.addEventListener("input", (e) => {
      if (['insertFromPaste','insertFromDrop','insertReplacementText'].includes(e.inputType)) markPaste();
      autoSizeInput(inp);
      syncEnterLabel();
      timer.recordKeystroke();
      sound.playKey();
    });
    inp.addEventListener("keydown", (e) => {
      if (inComposition(e)) return;

      // Inside typing boxes: Numpad digits OR Alt+1/2/3 trigger actions cleanly without
      // accidental main-row digit mispresses (e.g. touching '3' above E/W while typing).
      const numDigit = getNumpadDigitKey(e);
      const altDigit = getAltDigitKey(e);
      const actionDigit = numDigit ?? altDigit;
      if (actionDigit !== null) {
        if (actionDigit === "1") {
          e.preventDefault();
          e.stopPropagation();
          triggerHint();
          return;
        }
        if (actionDigit === "2") {
          e.preventDefault();
          e.stopPropagation();
          playZeroSpoilerCueAudio();
          return;
        }
        if (actionDigit === "3") {
          e.preventDefault();
          e.stopPropagation();
          submitCurrentAnswer(true);
          return;
        }
        if (specialDigitMap[actionDigit]) {
          e.preventDefault();
          e.stopPropagation();
          insertAtCursor(inp, specialDigitMap[actionDigit]);
          timer.recordKeystroke();
          return;
        }
      }

      if (cue.lang === "de" && handleGermanAltShortcut(e, inp)) {
        timer.recordKeystroke();
        return;
      }

      // Space after typing slot i jumps cleanly to slot i+1 (works for both multi-word & multi-blank)
      if (
        e.key === " " &&
        !e.shiftKey &&
        cue.mode === "cloze" &&
        inputs.length > 1 &&
        idx < inputs.length - 1 &&
        inp.value.trim().length > 0 &&
        inp.selectionStart === inp.value.length
      ) {
        e.preventDefault();
        inputs[idx + 1].focus();
        if (inputs[idx + 1].value) inputs[idx + 1].select();
        return;
      }
      if (
        e.key === "Backspace" &&
        idx > 0 &&
        inp.value.length === 0 &&
        inp.selectionStart === 0 &&
        inp.selectionEnd === 0
      ) {
        e.preventDefault();
        const prev = inputs[idx - 1];
        prev.focus();
        prev.setSelectionRange(prev.value.length, prev.value.length);
        return;
      }
      if (
        e.key === "ArrowRight" &&
        idx < inputs.length - 1 &&
        inp.selectionStart === inp.value.length &&
        inp.selectionEnd === inp.value.length
      ) {
        e.preventDefault();
        inputs[idx + 1].focus();
        inputs[idx + 1].setSelectionRange(0, 0);
        return;
      }
      if (
        e.key === "ArrowLeft" &&
        idx > 0 &&
        inp.selectionStart === 0 &&
        inp.selectionEnd === 0
      ) {
        e.preventDefault();
        const prev = inputs[idx - 1];
        prev.focus();
        prev.setSelectionRange(prev.value.length, prev.value.length);
        return;
      }
      if (e.key === "F1") {
        e.preventDefault();
        triggerHint();
        return;
      }
      if (isEnterKey(e)) {
        e.preventDefault();
        e.stopPropagation();
        const hasAny = inputs.some((el) => el.value.trim().length > 0);
        if (!hasAny) {
          submitCurrentAnswer(true);
          return;
        }
        // If current slot has text and another slot is still empty, jump to the next empty slot first
        if (inputs.length > 1 && inp.value.trim().length > 0) {
          const nextEmpty =
            inputs.slice(idx + 1).find((el) => !el.value.trim()) ||
            inputs.slice(0, idx).find((el) => !el.value.trim());
          if (nextEmpty) {
            nextEmpty.focus();
            return;
          }
        }
        submitCurrentAnswer(false);
      }
    });
  });

  if (inputs[0]) {
    inputs[0].focus();
    state.lastFocusedInput = inputs[0];
  }
  syncEnterLabel();

  body.querySelectorAll(".char-btn").forEach((btn) => {
    btn.addEventListener("mousedown", (e) => e.preventDefault());
    btn.addEventListener("click", () => {
      const target = state.lastFocusedInput || inputs[0];
      insertAtCursor(target, btn.dataset.char);
      timer.recordKeystroke();
    });
  });

  const hintBtn = document.getElementById("btn-hint");
  const audioClueBtn = document.getElementById("btn-audio-clue");
  hintBtn.addEventListener("mousedown", (e) => e.preventDefault());
  audioClueBtn.addEventListener("mousedown", (e) => e.preventDefault());
  hintBtn.addEventListener("click", triggerHint);
  audioClueBtn.addEventListener("click", playZeroSpoilerCueAudio);
  document.getElementById('btn-zh-aid')?.addEventListener('click', async e => {
    const button = e.currentTarget;
    if (state.hintLoading || state.submitting || state.studyLoading) return;
    const seq = state.viewSeq;
    state.hintLoading = true;
    try {
      const result = await api.requestHint({card_id:cue.card_id,question_id:cue.question_id,mode:cue.mode,bridge:true});
      if (seq !== state.viewSeq || !button.isConnected) return;
      const english = cue.bridge_lang === 'en';
      const gloss = english ? result.gloss_en : result.gloss_zh;
      if (!gloss) throw Error('本题没有可切换的桥接释义');
      state.cue[english ? 'assisted_bridge' : 'assisted_zh'] = gloss;
      button.parentElement.textContent = `桥接辅助 · ${gloss}`;
      (state.lastFocusedInput || inputs[0])?.focus();
    } catch (err) { if(seq===state.viewSeq) showToast(err.message); }
    finally { if(seq===state.viewSeq) state.hintLoading=false; }
  });
  document.getElementById("btn-reveal").addEventListener("click", () => submitCurrentAnswer(true));
  document.getElementById("btn-submit").addEventListener("click", () => {
    const hasAny = inputs.some((el) => el.value.trim().length > 0);
    submitCurrentAnswer(!hasAny);
  });
}

async function playZeroSpoilerCueAudio() {
  if (!state.cue || state.submitting || state.lastSubmit?.committed || state.lastSubmit?.queued_retest) return;
  const {cue, aids, viewSeq} = state;
  if (state.hintLoading) return;
  state.hintLoading = true;
  try {
    const played = await sound.speakCardCue(cue.card_id, cue.context_id, 'word', {force:true});
    if (played) {
      aids.used_audio = true;
      await api.recordAid(cue,'audio');
    }
  } catch (err) { if (state.viewSeq === viewSeq) showToast(err.message); }
  finally { if (state.viewSeq === viewSeq) state.hintLoading = false; }
}

function renderHintsHtml(cue) {
  const parts = [];
  if (cue.hint_texts?.length) {
    for (const h of cue.hint_texts) {
      parts.push(`<div class="hint-line">${esc(h)}</div>`);
    }
  }
  if (cue.skeleton_hints?.length) {
    parts.push(
      `<div class="hint-line">骨架：<span class="skeleton-text">${cue.skeleton_hints.map(esc).join("   ···   ")}</span></div>`
    );
  }
  return parts.join("");
}

async function triggerHint() {
  if (state.hintLoading || state.studyLoading || state.submitting) return;
  if (!state.cue || state.cue.hint_level >= 2) return;
  if (state.lastSubmit && (state.lastSubmit.committed || state.lastSubmit.queued_retest)) return;
  const myViewSeq = state.viewSeq;
  const targetCardId = state.cue.card_id;
  state.hintLoading = true;
  try {
    let nextLevel = state.cue.hint_level + 1;
    let res = await api.requestHint({
      question_id: state.cue.question_id,
      card_id: targetCardId,
      context_id: state.cue.context_id,
      mode: state.cue.mode,
      next_hint_level: nextLevel,
      is_retest: state.cue.is_retest,
      retest_reason: state.cue.retest_reason,
    });
    if (myViewSeq !== state.viewSeq || !state.cue || state.cue.card_id !== targetCardId) return;
    // If L1 has no semantic/etymology hint on a thin entry, step straight to L2 skeleton
    if (nextLevel === 1 && (!res.cue.hint_texts || !res.cue.hint_texts.length)) {
      res = await api.requestHint({
        question_id: state.cue.question_id,
        card_id: targetCardId,
        context_id: state.cue.context_id,
        mode: state.cue.mode,
        next_hint_level: 2,
        is_retest: state.cue.is_retest,
        retest_reason: state.cue.retest_reason,
      });
      if (myViewSeq !== state.viewSeq || !state.cue || state.cue.card_id !== targetCardId) return;
    }
    state.cue = res.cue;
    if (state.cue.hint_texts?.length) state.aids.used_text = true;
    const area = document.getElementById("hints-area");
    if (area) area.innerHTML = renderHintsHtml(state.cue);
    const btn = document.getElementById("btn-hint");
    if (btn) {
      if (state.cue.hint_level >= 2) {
        btn.disabled = true;
        btn.innerHTML = `<kbd>1</kbd> 已提示`;
      } else {
        btn.innerHTML = `<kbd>1</kbd> 字母骨架`;
      }
    }
  } catch (err) {
    if (myViewSeq === state.viewSeq) showToast(err.message);
  } finally {
    if (myViewSeq === state.viewSeq) state.hintLoading = false;
  }
}

async function submitCurrentAnswer(reveal = false) {
  if (state.submitting || state.studyLoading || state.hintLoading) return;
  const cue = state.cue;
  if (!cue || cue.mode === "stage0_encode") return;
  if (state.lastSubmit && (state.lastSubmit.committed || state.lastSubmit.queued_retest)) return;

  const myViewSeq = state.viewSeq;
  const targetCardId = cue.card_id;
  const inputs = Array.from(document.querySelectorAll("#stage-body .blank-input"));
  if (!answerReady(inputs,showToast,reveal)) return;
  const answers = collectCurrentAnswers(cue);
  const allBlank = answers.every((a) => !a.trim());
  const effectiveReveal = reveal || allBlank;

  state.submitting = true;
  const submitBtn = document.getElementById("btn-submit");
  const revealBtn = document.getElementById("btn-reveal");
  if (submitBtn) submitBtn.disabled = true;
  if (revealBtn) revealBtn.disabled = true;

  const snap = timer.snapshot();
  sound.stopSpeech();
  try {
    const res = await api.submitAnswer({
      ...state.aids,
      question_id: cue.question_id,
      submission_id: cue.submission_id,
      card_id: targetCardId,
      context_id: cue.context_id,
      mode: cue.mode,
      user_answers: answers,
      hint_level: cue.hint_level,
      ttfk_ms: snap.ttfk_ms,
      active_duration_ms: snap.active_duration_ms,
      was_idle: snap.was_idle,
      attempt_number: state.attemptNumber,
      is_retest: cue.is_retest,
      retest_reason: cue.retest_reason,
      reveal: effectiveReveal,
    });

    if (myViewSeq !== state.viewSeq || !state.cue || state.cue.card_id !== targetCardId) return;

    state.lastSubmit = res;

    // Tactile verdict audio cue
    if (res.grade.verdict === "exact") {
      sound.playExact();
    } else if (res.grade.verdict === "miss") {
      sound.playMiss();
    } else {
      sound.playSlip();
    }

    if (res.grade.free_retry) {
      // Increment attemptNumber for BOTH typo AND valid_synonym so synonym retries cannot falsely earn Auto-Easy
      state.attemptNumber += 1;
      state.cue.submission_id = res.next_submission_id;
      if (submitBtn) submitBtn.disabled = false;
      if (revealBtn) revealBtn.disabled = false;
      renderFeedback(res);
      // Focus the first blank group that actually differed instead of blindly selecting inputs[0]
      let targetInput = inputs[0];
      if (res.grade.verdict === "typo" && Number.isInteger(res.grade.retry_blank)) {
        targetInput = inputs.find(el => Number(el.dataset.blankGroup) === res.grade.retry_blank) || inputs[0];
      }
      if (targetInput) {
        targetInput.focus();
        targetInput.select();
      }
      return;
    }

    timer.stop();
    inputs.forEach((inp) => {
      inp.disabled = true;
      inp.blur();
    });
    ["btn-submit", "btn-hint", "btn-reveal", "btn-audio-clue", "btn-zh-aid"].forEach((id) => {
      const b = document.getElementById(id);
      if (b) b.disabled = true;
    });

    state.retypeCompleted = !res.grade.require_retype;
    renderFeedback(res);

    // Auto-read full sentence (or headword) right after reveal/grading (cancellable by manual replay)
    if (sound.autoplay && res.reveal_info) {
      const r = res.reveal_info;
      const toRead = r.sentence_filled || r.headword;
      const kind = r.sentence_filled ? "sentence" : "word";
      sound.scheduleAutoplay(170, () => {
        if (state.view === "study" && state.lastSubmit === res) {
          sound.speak(cue.lang, toRead, kind);
        }
      });
    }
  } catch (err) {
    if (myViewSeq === state.viewSeq) {
      if (submitBtn) submitBtn.disabled = false;
      if (revealBtn) revealBtn.disabled = false;
      showToast(err.message);
    }
  } finally {
    state.submitting = false;
  }
}

function renderDiffHtml(diffSpansList, expectedAnswers) {
  if (!diffSpansList || !diffSpansList.length) return "";
  const lines = diffSpansList
    .map((spans, idx) => {
      if (!spans || !spans.length) return "";
      const inner = spans.map((sp) => `<span class="diff-${esc(sp.kind)}">${esc(sp.text)}</span>`).join("");
      const exp = expectedAnswers[idx]
        ? `<span style="color:var(--sub);font-size:0.84rem">→ ${esc(expectedAnswers[idx])}</span>`
        : "";
      return `<div class="diff-line">${inner}${exp}</div>`;
    })
    .filter(Boolean);
  return lines.join("");
}

function renderHighlightedSentence(revealInfo) {
  if (!revealInfo) return "";
  if (revealInfo.sentence_template && revealInfo.blank_answers?.length) {
    const parts = revealInfo.sentence_template.split("___");
    let out = "";
    for (let i = 0; i < revealInfo.blank_answers.length; i++) {
      out += esc(parts[i] || "");
      out += `<mark class="answer-hl">${esc(revealInfo.blank_answers[i])}</mark>`;
    }
    out += esc(parts[revealInfo.blank_answers.length] || "");
    return out;
  }
  return esc(revealInfo.sentence_filled || "");
}

function recallNote(res) {
  const event = res.recall;
  if (!event) return '';
  const labels={audio:'听音',zh:'桥接辅助',bridge:'桥接辅助',text:'文字提示',letters:'字母提示',paste:'粘贴',reveal:'揭晓'};
  const notes=event.aids.map(key=>labels[key]);
  if (event.retry) notes.push('重试');
  if (event.retest) notes.push('复测');
  if (event.independent) notes.push('独立答对');
  const stage=res.card_snapshot.stage;
  const stageTwo = event.zh_only ? '中文＋语境' : '目标语＋语境';
  if (stage!==event.stage) notes.push(`阶段 ${event.stage} → ${stage} · ${stage===3?'已解锁撤例句':stage===2?stageTwo:'恢复释义提示'}`);
  return notes.filter(Boolean).join('　·　');
}

function renderFeedback(res) {
  const slot = document.getElementById("feedback-slot");
  if (!slot) return;
  const g = res.grade;
  const cue = state.cue;

  const diagHtml = (g.diagnostics || [])
    .filter(t => tagLabel(t) !== g.feedback_title)
    .map((t) => `<span class="diag-tag">${esc(tagLabel(t))}</span>`)
    .join("");

  const expectedDisplay = (g.expected_answers || []).join(" ... ");
  const userTypedDisplay = (g.user_answers || []).map((s) => s.trim()).filter(Boolean).join(" ... ");

  // Prominent high-contrast answer banner for miss / reveal / form_slip
  const showAnswerBanner =
    !g.free_retry &&
    expectedDisplay &&
    (userTypedDisplay || expectedDisplay !== res.reveal_info?.headword) &&
    (g.verdict === "miss" || g.verdict === "form_slip");
  const answerBannerHtml = showAnswerBanner
    ? `<div class="answer-banner">
         <span class="answer-banner-label">正确答案</span>
         <span class="answer-banner-value">${esc(expectedDisplay)}</span>
         ${
           g.verdict === "miss" && userTypedDisplay
             ? `<span class="answer-banner-yours">${esc(userTypedDisplay)}</span>`
             : ""
         }
       </div>`
    : "";

  // Keep corrected spellings hidden until the retry is over.
  const diffHtml =
    !g.free_retry && (g.verdict === "typo" || g.verdict === "form_slip" || (cue.mode === "form_drill" && g.verdict === "miss"))
      ? renderDiffHtml(g.diff_spans, g.expected_answers)
      : "";

  const synonymActionsHtml =
    g.verdict === "valid_synonym"
      ? `<div class="synonym-actions">
           <span>可按辨析重填；想看答案可按</span>
           <button id="btn-syn-reveal" type="button" class="text-btn accent">直接揭晓</button>
         </div>`
      : "";

  const expectedStr = (g.expected_answers || []).join(" ");
  const isRetypeActive = !g.free_retry && g.require_retype && !state.retypeCompleted;
  const retypeHtml = isRetypeActive
      ? `<div class="retype-strip">
           <div style="font-size:0.88rem;color:var(--muted)">当场手敲 1 遍纠错：<code>${esc(expectedStr)}</code></div>
           ${renderSpecialCharBar(cue.special_chars, "retype-char-btn")}
           <div class="retype-row">
             <input id="retype-input" class="input" style="max-width:380px;font-family:var(--font-mono)"
               autocomplete="off" spellcheck="false" placeholder="${esc(expectedStr)}">
             <button id="btn-retype-check" class="btn btn-primary btn-sm">确认 <kbd>Enter</kbd></button>
             <button id="btn-retype-skip" class="text-btn">跳过 <kbd>Esc</kbd></button>
           </div>
         </div>`
      : "";

  let revealHtml = "";
  if (!g.free_retry && res.reveal_info) {
    const r = res.reveal_info;
    const gloss = displayGloss(r), glossL2 = r.gloss_l2?.trim();
    const translation = displayTranslation(r);
    revealHtml = `
      <div class="reveal-note">
        <div class="audio-row">
          <div class="audio-head-info">
            <strong>${esc(r.headword)}</strong>
            ${r.ipa ? `<span class="ipa-text">${esc(r.ipa)}</span>` : ""}
            <span style="color:var(--muted)">${[r.pos, gloss].filter(Boolean).map(esc).join(' · ')}</span>
          </div>
          <div class="audio-btn-group">
            <button id="btn-play-word" type="button" class="audio-btn" title="朗读单词 (5)">🔊 单词 <kbd>5</kbd></button>
            ${r.sentence_filled ? `<button id="btn-play-sent" type="button" class="audio-btn" title="朗读整句 (6)">🔊 整句 <kbd>6</kbd></button>` : ""}
            <button id="btn-play-slow" type="button" class="audio-btn" title="0.8× 慢速复听 (7)">0.8× <kbd>7</kbd></button>
            ${sound.voicePicker(cue.lang)}
          </div>
        </div>
        ${r.principal_parts?.length ? `<div style="font-family:var(--font-mono);font-size:0.88rem;color:var(--main)">${r.principal_parts.map(esc).join(" · ")}</div>` : ""}
        ${r.noun_forms ? `<div style="font-family:var(--font-mono);font-size:0.88rem;color:var(--main)">${esc(r.noun_forms.singular)} / ${esc(r.noun_forms.plural)}</div>` : ""}
        ${glossL2 && glossL2 !== gloss ? `<div class="gloss-l2">${esc(glossL2)}</div>` : ''}
        ${r.sentence_filled ? `<div class="reveal-line">${renderHighlightedSentence(r)}</div>` : ""}
        ${translation ? `<div style="font-size:0.88rem;color:var(--sub)">${esc(translation)}</div>` : ""}
        ${r.etymology_note ? `<div style="font-size:0.84rem;color:var(--sub)">词源：${esc(r.etymology_note)}</div>` : ""}
        ${readingNotes(r, g.verdict === 'miss')}
      </div>
    `;
  }

  let bottomHtml = "";
  if (!g.free_retry) {
    const ratingNames = [
      [1, "1 重来"],
      [2, "2 困难"],
      [3, "3 良好"],
      [4, "4 简单"],
    ];
    const overrideHtml = res.log_id
      ? `<div class="rating-group">
           ${ratingNames
             .map(
               ([num, label]) =>
                 `<button class="rating-key ${res.rating === num ? "active" : ""}" data-override="${num}">${label}</button>`
             )
             .join("")}
         </div>`
      : `<span style="font-family:var(--font-mono);font-size:0.82rem;color:var(--warn)">本轮 4–6 题后复测</span>`;

    bottomHtml = `
      <div class="override-strip">
        ${overrideHtml}
        <div style="display:flex;align-items:center;gap:0.9rem;flex-wrap:wrap">
          <span id="next-due-badge" style="font-family:var(--font-mono);font-size:0.84rem;color:var(--sub)">下次：${esc(res.next_due_human || "")}</span>
          <button id="btn-add-extra-ctx" class="text-btn">+ 追加例句</button>
          <button id="btn-next-card" class="btn btn-primary btn-sm" ${!state.retypeCompleted ? "disabled" : ""}>下一题 <kbd>Enter</kbd></button>
        </div>
      </div>
    `;
  }

  slot.innerHTML = `
    <div class="feedback-section v-${esc(g.verdict)} ${isRetypeActive ? "retype-active" : ""}">
      <div class="verdict-head">
        <span class="verdict-dot"></span>
        <span class="verdict-label">${esc(g.feedback_title)}</span>
        ${diagHtml}
      </div>
      ${answerBannerHtml}
      ${res.recall?`<div id="recall-note" class="book-note">${esc(recallNote(res))}</div>`:''}
      ${g.feedback_detail ? `<div class="feedback-detail">${esc(g.feedback_detail)}</div>` : ""}
      ${synonymActionsHtml}
      ${!g.free_retry && g.ascii_notice ? `<div class="ascii-note">${esc(g.ascii_notice)}</div>` : ""}
      ${diffHtml}
      ${retypeHtml}
      ${revealHtml}
      ${bottomHtml}
    </div>
  `;

  document.getElementById("btn-syn-reveal")?.addEventListener("click", () => {
    submitCurrentAnswer(true);
  });

  const retypeInput = document.getElementById("retype-input");
  if (retypeInput) {
    bindAnswerInput(retypeInput,cue.lang);
    retypeInput.focus();
    state.lastFocusedInput = retypeInput;
    const checkRetype = () => {
      if (!answerReady([retypeInput],showToast)) return;
      const typed = retypeInput.value.trim().replace(/\s+/g, " ");
      const exp = expectedStr.trim().replace(/\s+/g, " ");
      const expDisplay = expectedDisplay.trim().replace(/\s+/g, " ");
      let ok = false;
      if (cue.lang === "de") {
        ok = typed === exp || typed === expDisplay;
        if (!ok && state.settings?.german_ascii_grading) {
          ok =
            expandGermanAsciiJs(typed) === expandGermanAsciiJs(exp) ||
            expandGermanAsciiJs(typed) === expandGermanAsciiJs(expDisplay);
        }
      } else {
        ok = typed.toLowerCase() === exp.toLowerCase() || typed.toLowerCase() === expDisplay.toLowerCase();
      }
      if (ok) {
        state.retypeCompleted = true;
        renderFeedback(res);
        showToast("纠错完成");
      } else {
        showToast(`请准确敲出：${exp}`);
        retypeInput.focus();
      }
    };
    const retypeDigitMap = buildSpecialCharMap(cue.special_chars);
    retypeInput.addEventListener("keydown", (e) => {
      if (inComposition(e)) return;
      // Numpad 4-0 (or Alt+4-0) inserts German special chars cleanly without colliding with main-row digits
      const actionDigit = getNumpadDigitKey(e) ?? getAltDigitKey(e);
      if (actionDigit !== null && retypeDigitMap[actionDigit]) {
        e.preventDefault();
        e.stopPropagation();
        insertAtCursor(retypeInput, retypeDigitMap[actionDigit]);
        return;
      }
      if (cue.lang === "de" && handleGermanAltShortcut(e, retypeInput)) return;
      if (isEnterKey(e)) {
        e.preventDefault();
        e.stopPropagation();
        checkRetype();
      } else if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        state.retypeCompleted = true;
        renderFeedback(res);
      }
    });
    document.getElementById("btn-retype-check").addEventListener("click", checkRetype);
    document.getElementById("btn-retype-skip").addEventListener("click", () => {
      state.retypeCompleted = true;
      renderFeedback(res);
    });
    slot.querySelectorAll(".retype-char-btn").forEach((btn) => {
      btn.addEventListener("mousedown", (e) => e.preventDefault());
      btn.addEventListener("click", () => insertAtCursor(retypeInput, btn.dataset.char));
    });
  }

  slot.querySelectorAll("[data-override]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      if (state.overriding) return;
      const newRating = Number(btn.dataset.override);
      state.overriding = true;
      try {
        const ov = await api.overrideRating(res.log_id, newRating);
        res.rating = ov.rating;
        res.card_snapshot = ov.card_snapshot;
        const note=slot.querySelector('#recall-note');
        if(note) note.textContent=recallNote(res);
        res.next_due_human = ov.next_due_human;
        slot.querySelectorAll("[data-override]").forEach((b) => {
          b.classList.toggle("active", Number(b.dataset.override) === newRating);
        });
        const badge = document.getElementById("next-due-badge");
        if (badge) badge.textContent = `下次：${ov.next_due_human}`;
        showToast(`已改判 → ${ov.next_due_human}`);
      } catch (err) {
        showToast(err.message);
      } finally {
        state.overriding = false;
      }
    });
  });

  const addCtxBtn = document.getElementById("btn-add-extra-ctx");
  if (addCtxBtn) {
    addCtxBtn.addEventListener("click", () => {
      openAddContextModal(cue.entry_source, cue.entry_id, cue.lang, cue.unlocked_tier, null, [], res.reveal_info?.usages || []);
    });
  }

  const nextBtn = document.getElementById("btn-next-card");
  if (nextBtn) {
    nextBtn.addEventListener("click", () => {
      if (state.studyLoading) return;
      nextBtn.disabled = true;
      startStudy(false);
    });
  }

  if (res.reveal_info) {
    const r = res.reveal_info;
    sound.bindRead(slot.querySelector('#btn-play-word'), cue.lang, r.headword, 'word');
    sound.bindRead(slot.querySelector('#btn-play-sent'), cue.lang, r.sentence_filled, 'sentence');
    sound.bufferReadings();
    document.getElementById("btn-play-slow")?.addEventListener("click", () => {
      const target = r.sentence_filled || r.headword;
      const kind = r.sentence_filled ? "sentence" : "word";
      sound.speak(cue.lang, target, kind, { speedOverride: 0.8, force: true });
    });
  }
}

function renderStudyDone(queueSummary) {
  const vp = document.getElementById("viewport");
  vp.innerHTML = `
    <div class="study-wrap" style="text-align:center;align-items:center">
      ${studyFilterBar()}
      <div class="page-head">
        <h2>${queueSummary.deferred_reviews ? '已达今日复习上限' : '当前计划内暂无待练卡片'}</h2>
        ${dailyProgress(queueSummary)}
        <p>今日已完成 ${queueSummary.reviews_today} 次主动输出练习。</p>
      </div>
      <div style="display:flex;gap:12px;flex-wrap:wrap">
        ${state.lastRecognition?.lang===state.currentLang ? '<button id="recognition-override" class="text-btn">改上一張自评</button>' : ''}
        <button id="btn-done-practice" class="btn">自由训练</button>
        <button id="btn-done-cover" class="btn btn-primary">返回封面</button>
        <button id="btn-done-capture" class="btn">录新词</button>
        <button id="btn-done-lib" class="btn">管理词书与分级</button>
      </div>
    </div>
  `;
  bindStudyFilter(vp);
  if (state.lastRecognition?.lang===state.currentLang) bindRecognitionOverride(vp,state.lastRecognition);
  vp.querySelector('#btn-daily-plan').onclick = () => editDailyPlan(queueSummary);
  document.getElementById('btn-done-practice').onclick = () => renderPractice();
  document.getElementById("btn-done-cover").addEventListener("click", () => renderCover());
  document.getElementById("btn-done-capture").addEventListener("click", () => renderCapture());
  document.getElementById("btn-done-lib").addEventListener("click", () => renderLibrary());
}

// ---------------------------------------------------------------------------
// View 3: Quick Capture
// ---------------------------------------------------------------------------

function makeEmptyContext(tier = 0) {
  return {
    sentence: "",
    target_form: "",
    blank_answers: [""],
    inflection_tier: tier,
    tense_hint: "",
    translation_zh: "",
    collocation_hint: "",
    valid_synonyms: [],
    difficulty: 1,
  };
}

async function renderCapture() {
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

  vp.innerHTML = `
    <div class="page-wrap" style="gap:.85rem">
      <div class="page-head toolbar">
        <h2>${esc(meta.display_name)} · 录卡与批量导入</h2>
        <button class="text-btn" id="btn-dictionaries">离线词典</button>
      </div>

      <div class="tab-strip" role="tablist">
        <button class="tab-btn ${tab === "batch" ? "active" : ""}" data-cap-tab="batch">批量导入</button>
        <button class="tab-btn ${tab === "single" ? "active" : ""}" data-cap-tab="single">单条手填</button>
      </div>

      <div class="book-target"><label for="capture-book">保存到词书</label>
        <select class="select" id="capture-book">${state.books.filter(editableBook).map(b => `<option value="${esc(b.id)}" ${state.captureBook === b.id ? 'selected' : ''}>${esc(b.title)}${b.enabled ? (b.level ? ' · 仅练 '+esc(b.level) : '') : ' · 已暂停'}</option>`).join('')}</select>
        <button class="text-btn accent" id="capture-new-book">＋ 新建词书</button>
      </div>
      <div id="capture-tab-body"></div>
    </div>
  `;

  const target = vp.querySelector('#capture-book');
  state.captureBook = target.value;
  target.onchange = () => { state.captureBook = target.value; };
  vp.querySelector('#capture-new-book').onclick = () => editBook(null, (id, title) => {
    if (seq !== state.viewSeq) return;
    target.add(new Option(title, id, false, true));
    target.dispatchEvent(new Event('change'));
  });
  vp.querySelector('#btn-dictionaries').onclick = () => openDictionaries(state.currentLang, openModal, showToast,
    () => target.dispatchEvent(new Event('change')));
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

function renderBatchImportPanel() {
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
          <label class="step-title" for="imp-raw-text"><span class="step-num">01</span>粘贴词表或导入文件</label>
          <input id="imp-file-input" type="file" accept=".vbook,.txt,.json,.jsonl,.md,.csv" hidden>
          <button id="btn-pick-file" type="button" class="btn btn-sm">选择文件</button>
          <span id="imp-file-name" class="book-note" style="overflow-wrap:anywhere">.vbook、TXT、CSV、JSON / JSONL</span>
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
    switchLanguageWorkspace(langSel.value);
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

  bindBatch({ lang, showToast, renderNotes: readingNotes, study: () => startStudy(false), browse: id => {
    state.libBook = id;
    state.libLevel = state.libQuery = '';
    state.libOffset = 0;
    renderLibrary();
  }});
}

function renderSingleCapturePanel() {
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
      switchLanguageWorkspace(langSel.value);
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

// ---------------------------------------------------------------------------
// View 4: Library & Sovereignty Index (decoupled shell + list for zero IME loss)
// ---------------------------------------------------------------------------

const editableBook = b => ['personal','custom'].includes(b.kind);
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
// Shared Modals
// ---------------------------------------------------------------------------

function promptCustomFamiliarity(cardId, onDone) {
  openModal(
    "手动设置下次复习天数",
    `
      <form id="mod-fam-form" style="display:flex;flex-direction:column;gap:0.9rem">
        <div class="form-group">
          <label>输入几天后再考（如 3、14、60）：</label>
          <input id="mod-days" class="input" type="number" step="0.5" min="0.5" max="3650" value="14" required>
        </div>
        <div style="font-size:12.5px;color:var(--sub)">调至 ≥ 21 天时解锁高阶变形例句，开启自动晋级后也会进入阶段 2。</div>
        <div style="display:flex;justify-content:flex-end;gap:10px">
          <button id="mod-cancel" type="button" class="btn btn-sm">取消</button>
          <button id="mod-ok" type="submit" class="btn btn-primary btn-sm">确认</button>
        </div>
      </form>
    `,
    (body, close) => {
      body.querySelector("#mod-cancel").addEventListener("click", close);
      body.querySelector("#mod-fam-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const days = Number(body.querySelector("#mod-days").value);
        if (!days || days < 0.5) {
          showToast("请输入 ≥ 0.5 的天数");
          return;
        }
        try {
          const r = await api.setFamiliarity(cardId, { customDays: days });
          close();
          showToast(`已调整 → ${r.next_due_human}`);
          if (onDone) onDone();
        } catch (err) {
          showToast(err.message);
        }
      });
    }
  );
}

function openAddContextModal(entrySource, entryId, lang, defaultTier = 0, onSaved = null, bookIds = [], usages = [], preferredBook = '') {
  const isDe = lang === "de";
  const targets = state.books.filter(b=>bookIds.includes(b.id));
  const share = !targets.length || targets.some(b=>b.study_mode !== 'recognition');
  openModal(
    "追加新例句",
    `
      <form id="mod-ctx-form" style="display:flex;flex-direction:column;gap:0.9rem">
        ${targets.length ? `<label>语境范围<select id="mod-scope" class="select">${share ? '<option value="">默写词书共享</option>' : ''}
          ${targets.map(b=>`<option value="${esc(b.id)}" ${b.id===preferredBook?'selected':''}>${esc(b.title)}${b.study_mode==='recognition'?' · 认读':' · 默写'}</option>`).join('')}</select></label>` : ''}
        <div class="form-group">
          <label id="mod-sentence-label" for="mod-sentence">挖空例句（含 ___）*</label>
          <input id="mod-sentence" class="input" required placeholder="${isDe ? "Gestern ___ er den Zug." : "The report ___ the previous findings."}">
        </div>
        <div class="form-group" data-cloze-field>
          <label>空位答案（双空用 | 分隔）*</label>
          <input id="mod-answers" class="input" required placeholder="${isDe ? "nahm 或 nahm|mit" : "accounts for 或 take|for granted"}">
        </div>
        <div class="form-grid" data-cloze-field>
          <div class="form-group">
            <label>难度层级</label>
            <select id="mod-tier" class="select">
              <option value="0" ${defaultTier === 0 ? "selected" : ""}>基础原型</option>
              <option value="1" ${defaultTier === 1 ? "selected" : ""}>常用变形</option>
              <option value="2" ${defaultTier === 2 ? "selected" : ""}>高阶变形</option>
            </select>
          </div>
          <div class="form-group">
            <label>时态提示</label>
            <input id="mod-tense" class="input" placeholder="选填">
          </div>
        </div>
        ${usages.length ? `<label data-cloze-field>例句考查的用法<select id="mod-usage" class="select" required>
          ${usages.length>1?'<option value="">请选择用法</option>':''}${usages.map(u=>`<option value="${esc(u.id)}">${esc(u.pos)} · ${esc(displayGloss(u) || u.id)}</option>`).join('')}</select></label>` : ''}
        <div class="form-group">
          <label id="mod-trans-label" for="mod-trans">例句译文</label>
          <input id="mod-trans" class="input" placeholder="选填">
        </div>
        <div style="display:flex;justify-content:flex-end;gap:10px">
          <button id="mod-cancel" type="button" class="btn btn-sm">取消</button>
          <button id="mod-save" type="submit" class="btn btn-primary btn-sm">存入例句池</button>
        </div>
      </form>
    `,
    (body, close) => {
      body.querySelector("#mod-cancel").addEventListener("click", close);
      const scope = body.querySelector('#mod-scope');
      const trans = body.querySelector('#mod-trans');
      const sentenceInput = body.querySelector('#mod-sentence');
      const reading = () => targets.find(b=>b.id===scope?.value)?.study_mode === 'recognition';
      function updateMode() {
        const recognition = reading();
        for (const group of body.querySelectorAll('[data-cloze-field]')) {
          group.hidden = recognition;
          group.querySelectorAll('input,select').forEach(input=>{input.disabled=recognition;});
        }
        body.querySelector('#mod-sentence-label').textContent = recognition ? '目标语完整例句 *' : '挖空例句（含 ___）*';
        body.querySelector('#mod-trans-label').textContent = recognition ? '中文译文 *' : '例句译文';
        sentenceInput.placeholder = recognition ? (isDe ? 'Wir warten hier.' : 'This is a full sentence.') : (isDe ? 'Gestern ___ er den Zug.' : 'The report ___ the previous findings.');
        trans.required = recognition;
      }
      scope?.addEventListener('change', updateMode);
      updateMode();

      body.querySelector("#mod-ctx-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const sentence = body.querySelector("#mod-sentence").value.trim().replace(/_{3,}/g, "___");
        const recognition = reading();
        const blankAnswers = recognition ? [] : body
          .querySelector("#mod-answers")
          .value.trim()
          .split("|")
          .map((s) => s.trim())
          .filter(Boolean);
        if (!sentence || (!recognition && !blankAnswers.length)) {
          showToast("例句和答案不能为空");
          return;
        }
        const slotCount = (sentence.match(/___/g) || []).length;
        if (!recognition && slotCount === 0) {
          showToast("例句必须包含 ___ 挖空占位符");
          return;
        }
        if (slotCount !== blankAnswers.length) {
          showToast(`空位数（${slotCount}）与答案数量（${blankAnswers.length}）不一致`);
          return;
        }
        try {
          await api.addContext(entrySource, entryId, {book_id: scope?.value || null, sentence,
            translation_zh: trans.value.trim(),
            ...(recognition ? {} : {
            target_form: blankAnswers.join(" ... "),
            blank_answers: blankAnswers,
            inflection_tier: Number(body.querySelector("#mod-tier").value || 0),
            tense_hint: body.querySelector("#mod-tense").value.trim() || null,
            usage_id: body.querySelector('#mod-usage')?.value || '',
            }),
          });
          close();
          showToast(recognition ? '完整例句已保存到认读册' : '新例句已加入轮换池');
          if (onSaved) onSaved();
        } catch (err) {
          showToast(err.message);
        }
      });
    }
  );
}

// ---------------------------------------------------------------------------
// View 5: Settings
// ---------------------------------------------------------------------------

function setupRelearning() {
  const panel = document.getElementById('relearning');
  if (panel) bindRelearning(panel, state.currentLang);
}

async function renderSettings() {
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
            <div class="book-note">目标越高，通常复习越频繁。保存不会提前已排好的日期，下一次评分才按新目标安排。</div>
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
    bindProfiles(profiles, openModal).catch(err => { profiles.textContent = err.message; });
    setupRelearning();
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

  } catch (err) {
    vp.innerHTML = `<div class="page-wrap">加载设置失败：${esc(err.message)}</div>`;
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
