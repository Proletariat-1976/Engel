import { api } from "./api.js";
import { sound } from "./audio.js";
import { AntiIdleTimer } from "./timer.js";
import { displayGloss, esc } from "./catalog.js";
import { planBreakdown } from "./cover.js";
import { closeLookup } from "./lookup.js";

// ---------------------------------------------------------------------------
// View dispatch registry (populated by app.js before init)
// ---------------------------------------------------------------------------

export const nav = {};

// ---------------------------------------------------------------------------
// State
// ---------------------------------------------------------------------------

export const state = {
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

export const timer = new AntiIdleTimer(15, (tState) => {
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

export function copyTextToClipboard(text) {
  if (navigator.clipboard && navigator.clipboard.writeText) {
    return navigator.clipboard.writeText(text).catch(() => fallbackCopy(text));
  }
  return Promise.resolve(fallbackCopy(text));
}

export function fallbackCopy(text) {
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
export function showToast(msg, duration = 2400) {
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

export function normalizeTheme(theme) {
  if (theme === 'night') return 'night';
  if (theme === "light" || theme === "paper") return "paper";
  if (theme === "gruvbox") return "gruvbox";
  return "serika";
}

export function applyTheme(theme) {
  const t = normalizeTheme(theme);
  document.documentElement.setAttribute("data-theme", t);
  document.getElementById('reading-toggle').textContent = t === 'paper' ? '◐ 夜读' : '◑ 暖纸';
  const setThemeSel = document.getElementById("set-theme");
  if (setThemeSel) setThemeSel.value = t;
}

export function setActiveNav(view) {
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

export function openModal(title, htmlContent, bindFn) {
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

export function autoSizeInput(inp) {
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

export function insertAtCursor(input, ch) {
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

export function currentPluginMeta() {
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

export function hasUnsavedCaptureDraft() {
  if (state.view !== "capture") return false;
  if (document.getElementById('imp-raw-text')?.dataset.package) return true;
  const fields = ["imp-raw-text", "imp-words", "cap-headword", "cap-gloss-zh"];
  return fields.some((id) => {
    const el = document.getElementById(id);
    return el && el.value.trim().length > 0;
  });
}

export const ALT_GERMAN_MAP = { a: "ä", o: "ö", u: "ü", s: "ß", A: "Ä", O: "Ö", U: "Ü" };
export const SPECIAL_CHAR_DIGIT_SLOTS = ["4", "5", "6", "7", "8", "9", "0"];

export function buildSpecialCharMap(specialChars = []) {
  const map = {};
  for (let i = 0; i < Math.min(specialChars.length, SPECIAL_CHAR_DIGIT_SLOTS.length); i++) {
    map[SPECIAL_CHAR_DIGIT_SLOTS[i]] = specialChars[i];
  }
  return map;
}

export function getDigitKey(e) {
  if (e.isComposing || e.keyCode === 229) return null;
  if (e.ctrlKey || e.metaKey || e.altKey || e.shiftKey) return null;
  if (/^[0-9]$/.test(e.key)) return e.key;
  return null;
}

export function getNumpadDigitKey(e) {
  if (e.isComposing || e.keyCode === 229) return null;
  if (e.ctrlKey || e.metaKey || e.altKey || e.shiftKey) return null;
  if (e.code && e.code.startsWith("Numpad") && /^[0-9]$/.test(e.key)) return e.key;
  return null;
}

export function getAltDigitKey(e) {
  if (e.isComposing || e.keyCode === 229) return null;
  if (!e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return null;
  if (/^[0-9]$/.test(e.key)) return e.key;
  if (e.code && /^Digit[0-9]$/.test(e.code)) return e.code.slice(5);
  return null;
}

export function expandGermanAsciiJs(text) {
  return String(text || "")
    .replaceAll("ä", "ae")
    .replaceAll("ö", "oe")
    .replaceAll("ü", "ue")
    .replaceAll("Ä", "Ae")
    .replaceAll("Ö", "Oe")
    .replaceAll("Ü", "Ue")
    .replaceAll("ß", "ss");
}

export function isEnterKey(e) {
  if (e.isComposing || e.keyCode === 229) return false;
  return e.key === "Enter" || e.code === "NumpadEnter";
}

export function renderSpecialCharBar(specialChars = [], extraBtnClass = "") {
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

export function handleGermanAltShortcut(e, input) {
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

export const ERROR_TAG_LABELS = {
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

export const LIFECYCLE_LABELS = {
  new: "新卡",
  encoded_pending_first_test: "待首测",
  active: "复习中",
  suspended: "已封存",
};

export function tagLabel(tag) {
  return ERROR_TAG_LABELS[tag] || tag;
}

export const reviewModes = {due: '全部到期', cap: '限量复习', target: '定量补足'};

export function dailyPlanFields(s) {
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
    <label>每日复习（0–5,000 张）
      <input id="set-daily-review" class="input" type="number" required min="0" max="5000" value="${s.daily_review_limit}">
    </label>
  </div>
  <div class="book-note" id="plan-description" aria-live="polite"></div>
  <div class="book-note">各语种共用计划，进度分开统计，每天零点重算。新词看完预览就计入，设为 0 可暂停引入。概念回忆和形态专项共用复习名额，每张卡每天只计一次。跳过预览的盲测计入复习；预览后的首测、当日纠错和复测不另占名额。</div>`;
}

export function bindDailyPlan(root) {
  const mode = root.querySelector('#set-review-mode');
  const limit = root.querySelector('#set-daily-review');
  const update = () => {
    limit.disabled = mode.value === 'due';
    limit.closest('label').hidden = limit.disabled;
    root.querySelector('#plan-description').textContent = {
      due: '按记忆曲线复习全部到期卡，不设数量上限。',
      cap: '按到期顺序复习，达到上限就停。剩余卡片保留原到期日，调高上限即可继续。',
      target: '优先复习到期卡，数量不足时按到期顺序提前练习已学的概念卡。提前作答也会更新下次复习日期。',
    }[mode.value];
  };
  mode.onchange = update;
  update();
  return () => ({daily_new_limit: root.querySelector('#set-daily-new').valueAsNumber,
    daily_recognition_new_limit: root.querySelector('#set-recognition-new').valueAsNumber,
    daily_review_mode: mode.value, daily_review_limit: limit.disabled ? state.settings.daily_review_limit : limit.valueAsNumber});
}

export function editDailyPlan(s) {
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
        await (state.view === 'study' ? nav.startStudy() : nav.renderCover());
      } catch (err) {
        form.querySelector('[role=alert]').textContent = err.message;
        delete form.dataset.busy;
        form.querySelector('button').disabled = false;
      }
    };
  });
}

export function dailyProgress(s) {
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

// ---------------------------------------------------------------------------
// Shared Helpers & Modals
// ---------------------------------------------------------------------------

export function makeEmptyContext(tier = 0) {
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

export const editableBook = b => ['personal','custom'].includes(b.kind);

// ---------------------------------------------------------------------------
// Shared Modals
// ---------------------------------------------------------------------------

export function promptCustomFamiliarity(cardId, onDone) {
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

export function openAddContextModal(entrySource, entryId, lang, defaultTier = 0, onSaved = null, bookIds = [], usages = [], preferredBook = '') {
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
