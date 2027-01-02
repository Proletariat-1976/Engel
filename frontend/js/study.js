import { api } from "./api.js";
import { feedbackReading, sound } from "./audio.js";
import { displayGloss, displayTranslation, esc } from "./catalog.js";
import { formHint, readingNotes } from "./lexicon.js";
import { practiceView } from "./practice.js";
import { placementView } from "./placement.js";
import { planBreakdown } from "./cover.js";
import { answerReady, bindAnswerInput, inComposition } from "./answer-input.js";
import { state, timer, nav, showToast, setActiveNav, openModal, autoSizeInput, insertAtCursor, currentPluginMeta, buildSpecialCharMap, getNumpadDigitKey, getAltDigitKey, expandGermanAsciiJs, isEnterKey, renderSpecialCharBar, handleGermanAltShortcut, tagLabel, editDailyPlan, dailyProgress, promptCustomFamiliarity, openAddContextModal } from "./shared.js";

// ---------------------------------------------------------------------------
// View 2: Focus Study Stage
// ---------------------------------------------------------------------------

export function renderPractice(bookId = '', rootId = '') {
  const seq = setActiveNav('practice');
  practiceView({ lang:state.currentLang, bookId, rootId, exit:nav.renderCover, isCurrent:()=>state.viewSeq===seq,
    autoSizeInput, insertAtCursor, showToast });
}

export function renderPlacement() {
  const seq = setActiveNav('placement'), lang = state.currentLang;
  sound.lastSpoken = null;
  placementView({lang, exit:nav.renderCover, isCurrent:()=>state.viewSeq===seq && state.currentLang===lang,
    specialChars:currentPluginMeta().special_chars || [], autoSizeInput, insertAtCursor,
    expandGermanAscii:state.settings?.german_ascii_grading ? expandGermanAsciiJs : null,
    handleGermanAltShortcut, renderSpecialCharBar, showToast});
}

export async function startStudy(forceBypass = false) {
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

export async function navigateStage0(delta) {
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

export function studyFilterBar() {
  if (!state.studySummary?.recognition?.enabled) return '';
  return `<div class="recognition-controls" aria-label="训练筛选">${Object.entries({all:'全部',recall:'仅默写',recognition:'仅认读'}).map(([key,label]) =>
    `<button class="btn btn-sm" data-study-filter="${key}" aria-pressed="${(state.studyFilter || 'all') === key}">${label}</button>`).join('')}</div>`;
}

export function bindStudyFilter(root) {
  root.querySelectorAll('[data-study-filter]').forEach(btn => btn.onclick = () => {
    if (state.submitting) return;
    state.studyFilter = btn.dataset.studyFilter;
    startStudy();
  });
}

export const recognitionRatings = ['忘了','模糊','记得','很熟'];

export function studyProgressStripHtml(s) {
  if (!s) return '';
  const { notes, available: reviewLeft, followups } = planBreakdown(s);
  const retests = s.in_session_retests || 0;
  const stage0Ready = s.ready_stage0 || 0;
  const newLeft = s.new_available || 0;
  const recallLeft = newLeft + stage0Ready + reviewLeft + followups + retests;
  const rec = s.recognition;
  const recLeft = rec?.enabled ? (rec.new_available || 0) + (rec.due_reviews || 0) : 0;
  const filter = state.studyFilter || 'all';
  const focusRec = rec && (filter === 'recognition' || (filter === 'all' && state.cue?.mode === 'recognition'));

  if (focusRec) {
    const recNewDone = rec.introduced_today || 0;
    const recNewLimit = rec.daily_new_limit || 0;
    const recNewLeft = rec.new_available || 0;
    const recDueLeft = rec.due_reviews || 0;
    const recShort = rec.short_steps || 0;
    const parts = [
      `认读新词 <b>${recNewDone}</b>/${recNewLimit}${recNewLeft > 0 ? `（余 ${recNewLeft}）` : ''}`,
      `到期余 <b>${recDueLeft}</b>`,
    ];
    if (recShort > 0) parts.push(`短步长 ${recShort}`);
    if (filter === 'all' && recallLeft > 0) parts.push(`默写余 ${recallLeft}${followups ? `（含待纠错 ${followups}）` : ''}`);
    const totalLeft = filter === 'recognition' ? recLeft : recLeft + recallLeft;
    const done = recNewDone + (filter === 'all' ? (s.introduced_today || 0) + (s.reviewed_today || 0) : 0);
    const total = done + totalLeft;
    const pct = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 100;
    const right = totalLeft > 0 ? `余 <b>${totalLeft}</b> 项` : '今日已完成';
    const title = notes.join(' · ') || '当前范围暂无额外说明';
    return `<div class="study-progress" title="${esc(title)}" aria-label="今日任务进度">
      <div class="study-progress-row">
        <div class="study-progress-items">
          <span class="study-progress-label">今日进度</span>
          ${parts.map((p) => `<span class="study-progress-item">${p}</span>`).join('<span class="study-progress-sep">·</span>')}
        </div>
        <div class="study-progress-total">${right}</div>
      </div>
      <div class="study-progress-track" aria-hidden="true"><div class="study-progress-fill" style="width:${pct}%"></div></div>
    </div>`;
  }

  const newDone = s.introduced_today || 0;
  const newLimit = s.daily_new_limit || 0;
  const revDone = s.reviewed_today || 0;
  const revLimit = s.daily_review_mode === 'due' ? '' : `/${s.daily_review_limit || 0}`;
  const parts = [
    `新词 <b>${newDone}</b>/${newLimit}${newLeft > 0 ? `（余 ${newLeft}）` : ''}${stage0Ready > 0 ? ` · 待首测 ${stage0Ready}` : ''}`,
    `复习 <b>${revDone}</b>${revLimit}${reviewLeft > 0 ? `（余 ${reviewLeft}）` : ''}`,
  ];
  if (retests > 0) parts.push(`复测 ${retests}`);
  if (followups > 0) parts.push(`待纠错 <b>${followups}</b>`);
  if (filter === 'all' && rec?.enabled) parts.push(`认读余 ${recLeft}`);

  const totalLeft = filter === 'recall' ? recallLeft : recallLeft + recLeft;
  const done = newDone + revDone;
  const total = done + totalLeft;
  const pct = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 100;
  const right = totalLeft > 0 ? `余 <b>${totalLeft}</b> 项` : '今日已完成';
  const title = notes.join(' · ') || '当前范围暂无额外说明';
  return `<div class="study-progress" title="${esc(title)}" aria-label="今日任务进度">
    <div class="study-progress-row">
      <div class="study-progress-items">
        <span class="study-progress-label">今日进度</span>
        ${parts.map((p) => `<span class="study-progress-item">${p}</span>`).join('<span class="study-progress-sep">·</span>')}
      </div>
      <div class="study-progress-total">${right}</div>
    </div>
    <div class="study-progress-track" aria-hidden="true"><div class="study-progress-fill" style="width:${pct}%"></div></div>
  </div>`;
}

export function updateStudyProgressStrip() {
  const slot = document.getElementById('study-progress-slot');
  if (slot) slot.innerHTML = studyProgressStripHtml(state.studySummary);
}

let progressRequest = 0;
async function refreshStudyProgress(cue) {
  if (state.cue !== cue || state.view !== 'study') return;
  const request = ++progressRequest;
  try {
    const summary = await api.getQueueSummary(cue.lang, state.studyFilter || 'all');
    if (request !== progressRequest || state.cue !== cue || state.view !== 'study') return;
    state.studySummary = summary;
    updateStudyProgressStrip();
  } catch { /* The next question also supplies a fresh summary. */ }
}

export function renderRecognition() {
  const cue = state.cue;
  const r = cue.recognition;
  const vp = document.getElementById('viewport');
  const examples = r.examples || [];
  const last = state.lastRecognition?.lang === cue.lang ? state.lastRecognition : null;
  vp.innerHTML = `<div class="study-wrap recognition-study">
    ${studyFilterBar()}
    <div class="stage-crumb"><span>${esc(cue.lang.toUpperCase())} / 认读</span></div>
    <div id="study-progress-slot">${studyProgressStripHtml(state.studySummary)}</div>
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

export function bindRecognitionOverride(root,last) {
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

export async function recognitionAction(action) {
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

export async function scoreRecognition(rating) {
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

export function renderStudyItem() {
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
      <div id="study-progress-slot">${studyProgressStripHtml(state.studySummary)}</div>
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

export function renderSovereigntyInlineControls() {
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

export function bindSovereigntyInlineControls() {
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

export function renderStage0Body() {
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
          : `[${esc(p.verb_class_label || '动词主干')}]`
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

export function collectCurrentAnswers(cue) {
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

export function bridgeAidHtml(cue) {
  if (cue.card_type !== 'concept_recall' || ![2, 3].includes(cue.stage) || !cue.gloss_l2 ||
      !['cloze', 'bare_cue'].includes(cue.mode) || cue.bridge_only || cue.zh_only) return '';
  const english = cue.bridge_lang === 'en';
  if (english && (cue.lang !== 'de' || !['B1','B2','C1','C2'].includes(cue.cefr_level))) return '';
  const shown = english ? cue.assisted_bridge : cue.assisted_zh;
  if (shown) return `<div class="zh-aid">桥接辅助 · ${esc(shown)}</div>`;
  return `<div class="zh-aid" aria-live="polite"><button id="btn-zh-aid" class="text-btn" type="button" title="提供桥接释义，本题按辅助回忆记录">看桥接释义</button></div>`;
}

export function renderActiveBody() {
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
          <button id="btn-audio-clue" class="text-btn" title="${cue.mode === 'form_drill' ? '听当前空的词形，计入辅助' : '听目标词读音'}（F2 / 小键盘 2 / Alt+2 / Alt+L）"><kbd>F2</kbd> ${cue.mode === 'form_drill' ? '听当前词形' : '听发音'}</button>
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

export async function playZeroSpoilerCueAudio() {
  if (!state.cue || state.submitting || state.lastSubmit?.committed || state.lastSubmit?.queued_retest) return;
  const {cue, aids, viewSeq} = state;
  if (state.hintLoading) return;
  state.hintLoading = true;
  try {
    const formIndex = cue.mode === 'form_drill' ? Number(state.lastFocusedInput?.dataset.blankGroup ?? 0) : undefined;
    const played = await sound.speakCardCue(cue.card_id, cue.context_id, 'word', {force:true, formIndex});
    if (played) {
      aids.used_audio = true;
      await api.recordAid(cue,'audio');
    }
  } catch (err) { if (state.viewSeq === viewSeq) showToast(err.message); }
  finally { if (state.viewSeq === viewSeq) state.hintLoading = false; }
}

export function renderHintsHtml(cue) {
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

export async function triggerHint() {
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

export async function submitCurrentAnswer(reveal = false) {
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
    if (res.committed || res.queued_retest) refreshStudyProgress(cue);

    // Manual replay can cancel the pending automatic reading.
    if (sound.autoplay && res.reveal_info) {
      sound.scheduleAutoplay(170, () => {
        if (state.view === "study" && state.lastSubmit === res) {
          sound.speak(cue.lang, ...feedbackReading(res.reveal_info));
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

export function renderDiffHtml(diffSpansList, expectedAnswers) {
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

export function renderHighlightedSentence(revealInfo) {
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

export function recallNote(res) {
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

export function renderFeedback(res) {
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
    const wordLabel = r.form_speech ? '全部词形' : '单词';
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
            <button id="btn-play-word" type="button" class="audio-btn" title="朗读${wordLabel} (5)">🔊 ${wordLabel} <kbd>5</kbd></button>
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
        refreshStudyProgress(cue);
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
    sound.bindRead(slot.querySelector('#btn-play-word'), cue.lang, ...feedbackReading(r, true));
    sound.bindRead(slot.querySelector('#btn-play-sent'), cue.lang, r.sentence_filled, 'sentence');
    sound.bufferReadings();
    document.getElementById("btn-play-slow")?.addEventListener("click", () => {
      sound.speak(cue.lang, ...feedbackReading(r), { speedOverride: 0.8, force: true });
    });
  }
}

export function renderStudyDone(queueSummary) {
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
  document.getElementById("btn-done-cover").addEventListener("click", () => nav.renderCover());
  document.getElementById("btn-done-capture").addEventListener("click", () => nav.renderCapture());
  document.getElementById("btn-done-lib").addEventListener("click", () => nav.renderLibrary());
}
