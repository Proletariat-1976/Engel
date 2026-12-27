import { api } from './api.js';
import { esc } from './catalog.js';
import { forms, readingNotes, showEntry } from './lexicon.js';

const scope = '.encode-stage,.cloze-sentence,#feedback-slot,.recognition-card,.lex-sheet,.reveal-note,.folio-library,.root-page';
const ignored = 'input,textarea,select,[contenteditable],button:not(.root-learned,.root-sense,.index-select),kbd,.selection-note';
const word = /^(?:\p{Script=Latin}+(?:['’-]\p{Script=Latin}+)*)(?: \p{Script=Latin}+(?:['’-]\p{Script=Latin}+)*){0,2}$/u;
let pending, panel, observer;

export function closeLookup() {
  pending?.abort();
  pending = null;
  observer?.disconnect();
  panel?.remove();
  panel = null;
}

function position(box, anchor) {
  const pad = 10, {width,height} = box.getBoundingClientRect();
  const x = anchor.left + (anchor.width-width)/2;
  const y = anchor.bottom+pad+height <= innerHeight-pad ? anchor.bottom+pad : anchor.top-height-pad;
  box.style.left = `${Math.max(pad,Math.min(x,innerWidth-width-pad))}px`;
  box.style.top = `${Math.max(pad,Math.min(y,innerHeight-height-pad))}px`;
}

function markup(hit) {
  if (hit.source==='none') return '本地未查到';
  const source = hit.source==='translation' ? `离线机器翻译${hit.via==='en'?'（经英语）':''}` : '离线词典';
  const roots = (hit.roots || []).map((r,i)=>`<button type="button" ${r.root_id ? `data-root-id="${esc(r.root_id)}"` : `data-branch-preview="${i}"`}>${esc(r.display_lemma)}${r.core_meaning ? ` · ${esc(r.core_meaning)}` : ''}</button>`);
  return `<strong>${esc(hit.headword)}</strong> <span class="ipa-text">${esc(hit.ipa)}</span> <em>${esc(hit.pos)}</em>
    <div class="selection-gloss">${esc(hit.gloss_zh)}</div>
    ${hit.family_word ? `<div>随学 · ${esc(hit.family_word)}　${esc(hit.family_meaning)}</div>` : ''}
    ${roots.join(' ')}
    ${hit.source==='card' ? '<footer><button type="button" data-full>查看完整词卡</button></footer>' : ''}
    ${hit.source!=='card' ? `<footer>${source}　<button type="button" data-add>加入个人词本</button></footer>` : ''}`;
}

// Protected turns use only the server-filtered reading, without follow-up relation or audio requests.
function protectedSheet(openModal,hit,index) {
  const r = hit.reading;
  if (!r) return;
  const root = hit.roots[index];
  const content = root ? `<div class="lex-head"><h2>${esc(root.display_lemma)}</h2>${esc(root.core_meaning)}</div>
    ${root.members.map(m=>`<div class="root-member"><b>${esc(m.headword)}</b> ${esc(m.gloss_zh)} ${esc(m.breakdown)}</div>`).join('')}` :
    `<div class="lex-head"><h2>${esc(hit.headword)}</h2>${esc(hit.ipa)} ${esc(hit.pos)}</div>
    <h3>${esc(hit.gloss_zh)}</h3><p>${esc(r.gloss_l2)}</p>${forms(r.morphology)}${readingNotes(r)}
    ${r.examples.map(c=>`<div class="folio-example">${esc(c.sentence)}<div class="folio-translation">${esc(c.translation)}</div></div>`).join('')}
    <p>${esc(r.etymology)}</p>`;
  openModal(root?'词根族谱':'词卡详情',`<article class="lex-sheet"><div class="book-note">答题中 · 已隐藏可能提示答案的内容</div>${content}</article>`);
}

export function bindLookup(state,openModal,sound,notify) {
  document.addEventListener('pointerdown',e=>{ if (!panel?.contains(e.target)) closeLookup(); },true);
  document.addEventListener('click',e=>{
    // Dragging across a linked headword should not also navigate the reader.
    if (pending && e.detail && e.target.closest('.index-select,.root-learned,.root-sense') && !getSelection().isCollapsed) {
      e.preventDefault();
      e.stopPropagation();
    }
  },true);
  document.addEventListener('keydown',e=>{
    if (!pending || e.isComposing) return;
    if (e.key==='Escape') {
      e.preventDefault();
      e.stopPropagation();
      closeLookup();
    } else if (!['Shift','Control','Alt','Meta','Tab'].includes(e.key)) closeLookup();
  },true);
  document.addEventListener('scroll',e=>{ if (!panel?.contains(e.target)) closeLookup(); },true);
  document.addEventListener('close',e=>{ if (e.target.contains(panel)) closeLookup(); },true);
  window.addEventListener('resize',closeLookup);
  document.addEventListener('mouseup',async e=>{
    if (state.view==='placement' || e.button!==0 || e.target.closest(ignored) || !e.target.closest(scope)) return;
    const sel = getSelection();
    if (!sel?.rangeCount || sel.isCollapsed) return;
    const range = sel.getRangeAt(0);
    const origin = range.startContainer.parentElement;
    const area = origin?.closest(scope);
    if (!area?.contains(range.endContainer) || origin.closest(ignored)) return;
    const text = sel.toString().normalize('NFKC').trim().replace(/^[“‘"(]+|[”’"),.;:!?]+$/gu,'').replace(/\s+/gu,' ');
    if (text.length>80 || !word.test(text) || range.cloneContents().querySelector(ignored)) return;
    const cue = state.cue, form = document.querySelector('#practice-answer');
    const lang = cue?.lang || origin.closest('[data-family-lang]')?.dataset.familyLang || origin.closest('.lex-sheet')?.dataset.lang || state.currentLang;
    const params = {lang,text};
    if (state.view==='study' && !cue) return;
    if (cue && cue.mode!=='stage0_encode' && !cue.flipped && !state.lastSubmit?.committed && !state.lastSubmit?.queued_retest) {
      if (!cue.question_id) return;
      params.question_id = cue.question_id;
    }
    if (form) Object.assign(params,{round_id:form.dataset.round,index:form.dataset.index});
    const anchor = range.getBoundingClientRect();
    closeLookup();
    pending = new AbortController();
    const {signal} = pending;
    observer = new MutationObserver(()=>{ if (!origin.isConnected || (form && !form.isConnected)) closeLookup(); });
    observer.observe(document.body,{childList:true,subtree:true});
    try {
      const hit = await api.lookup(params,signal);
      if (signal.aborted || !origin.isConnected) return;
      const box = panel = document.createElement('aside');
      box.popover='manual';
      box.className='selection-note';
      box.dataset.familyLang=lang;
      box.setAttribute('aria-label','本地查词');
      box.innerHTML=markup(hit);
      (origin.closest('dialog') || document.body).append(box);
      box.showPopover();
      position(box,anchor);
      box.addEventListener('mousedown',event=>event.preventDefault());
      box.addEventListener('click',async event=>{
        const button = event.target.closest('[data-full],[data-branch-preview]');
        if (!button) return;
        try {
          if (!hit.sense_uid) {
            const data = await api.lookup({...params,detail:true},signal);
            if (!signal.aborted) protectedSheet(openModal,data,button.dataset.branchPreview);
            return;
          }
          const [{items},{books}] = await Promise.all([api.listEntries({lang,sense:hit.sense_uid,installedOnly:true}),api.books(lang)]);
          if (signal.aborted) return;
          if (!items.length) throw Error('词卡已移除');
          showEntry(items[0],books,openModal,sound,true);
        } catch(err) { if (!signal.aborted) notify(err.message); }
      });
      box.querySelector('[data-add]')?.addEventListener('click',async event=>{
        const btn=event.currentTarget;
        btn.disabled=true;
        try {
          const {headword,ipa,pos,gloss_zh}=hit;
          await api.createEntry({lang,headword,ipa,pos,gloss_zh});
          btn.textContent='已加入个人词本';
        } catch(err) { btn.disabled=false; notify(err.message); }
      });
    } catch(err) {
      if (!signal.aborted) { closeLookup(); notify(err.message); }
    }
  });
}
