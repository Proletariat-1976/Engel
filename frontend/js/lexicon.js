import { displayGloss, displayTranslation, esc } from './catalog.js';
import { api } from './api.js';
import { rootLinks, cognateLinks } from './roots.js';

// Keep the requested form next to the definition, separate from typing instructions.
export function formHint(hint) {
  if (!hint) return '';
  const noun = /^(单数|复数)(第[一二三四]格)?冠词\s*\+\s*名词$/u.exec(hint);
  const label = noun ? [noun[1], noun[2], '冠词 + 名词'].filter(Boolean).join(' · ') : hint;
  return `<strong class="cue-form" id="cue-form">${esc(label)}</strong>`;
}

const row = (label, value) => value ? `<div class="note-row"><dt>${label}</dt><dd>${value}</dd></div>` : '';
const words = values => (Array.isArray(values) ? values : [values])
  .filter(v => typeof v === 'string' && v.trim()).map(esc).join('　·　');
const relations = notes => Object.entries(notes || {}).map(([word, note]) =>
  `<span><b>${esc(word)}</b>${note ? '　' + esc(note) : ''}</span>`).join('');

const bridgeOnly = e => !e.gloss_l2 && ['a1_zh', 'bridge_only'].includes(e.extra_fields?.gloss_policy);

const relationTypes = {family:'同族',near:'近义',equiv:'等义',confusable:'易混',narrower_of:'范围辨析',mixed:'用法辨析'};

export function comparison(groups = []) {
  const sections = groups.filter(g=>g.members?.length>1).map(group=>{
    const label = relationTypes[group.relation] || '辨析';
    const members = [...group.members].sort((a,b)=>Number(!!b.current)-Number(!!a.current));
    const lines = members.map(m=>{
      const term = esc(m.headword), id = esc(m.member_ref.sense_uid);
      const title = m.current ? `<strong>${term}</strong>` :
        `<button type="button" class="relation-link" data-related="${id}" data-target-usage="${esc(m.member_ref.usage_id)}" aria-label="查看词卡：${term}">${term} <span aria-hidden="true">↗</span></button>`;
      const meta = [m.pos,m.cefr_level==='?'?'':m.cefr_level].filter(Boolean).map(esc).join(' · ');
      return `<div class="relation-member" ${m.current?'aria-current="true"':''}>
        <div>${title}<span class="relation-meta">${meta}</span></div>
        <div>${esc(m.profile || m.cue_tag || displayGloss(m))}</div></div>`;
    }).join('');
    return `<section class="relation-group"><div class="relation-caption"><b>${label}</b>
      ${esc([group.title,group.condition].filter(Boolean).join(' · '))}</div>${lines}</section>`;
  }).join('');
  return sections ? `<aside class="relation-display" aria-label="同组辨析"><div class="relation-heading">同组辨析</div>${sections}</aside>` : '';
}

// The same delegated link opens a modal from study/practice or navigates
// within the existing sheet. Never replace the question behind the modal.
export function bindComparisons(openModal,sound,lang,notify) {
  let request = 0;
  document.addEventListener('click',async event=>{
    const button = event.target.closest('button[data-related]');
    if (!button) return;
    const seq = ++request, sense = button.dataset.related;
    const sheet = button.closest('.lex-sheet');
    const live = ()=>seq===request && button.isConnected && (!sheet?.closest('dialog') || sheet.closest('dialog').open);
    button.setAttribute('aria-busy','true');
    try {
      const targetLang = button.dataset.lang || sheet?.dataset.lang || button.closest('[data-family-lang]')?.dataset.familyLang || lang();
      const installedOnly = button.matches('.root-sense,.root-learned,.root-link');
      const [{items},catalog] = await Promise.all([api.listEntries({lang:targetLang,sense,installedOnly}),api.books(targetLang)]);
      if (!live()) return;
      const item = items.find(i=>i.entry.sense_uid===sense);
      if (!item) return notify(installedOnly ? '已安装的词书中找不到这个义项' : '该词已不在当前学习范围内');
      if (sheet && sheet.dataset.lang===targetLang) sheet.dispatchEvent(new CustomEvent('related-entry',{detail:{item,usage:button.dataset.targetUsage}}));
      else showEntry(item,catalog.books,openModal,sound);
    } catch { if(live()) notify('暂时无法打开这张词卡'); }
    finally {button.removeAttribute('aria-busy');}
  });
}

export function readingNotes(info, expand=false) {
  const family = info.family_notes || info.extra_fields?.family_notes;
  const related = Array.isArray(family) ? family.filter(n => n?.word).map(n =>
    `<span><b>${esc(n.word)}</b>　${words([n.ipa, n.pos, n.meaning])}<br>${esc(n.example)}<br>${esc(displayTranslation(n))}</span>`
  ).join('') : '';
  const ipa = info.usage_ipa || info.extra_fields?.usage_ipa || {};
  const usages = info.usages || info.extra_fields?.usages;
  const readings = Array.isArray(usages) ? usages.map(u => {
    const gloss = displayGloss(u);
    return `<span><b>${esc(u.pos)}</b>　${ipa[u.id] ? esc(ipa[u.id]) + ' ' : ''}${esc(gloss)}${u.gloss_l2 && u.gloss_l2.trim() !== gloss ? ' · ' + esc(u.gloss_l2) : ''}</span>`;
  }).join('') : '';
  const variants = info.spelling_variants || info.extra_fields?.spelling_variants?.[info.headword];
  const root = info.root_family;
  const rootWord = root?.headword || info.extra_fields?.root_headword;
  const rootGloss = root ? displayGloss(root) : '';
  const rootParts = words(root?.principal_parts);
  const rootNote = rootWord ? `<b>${esc(rootWord)}</b>${rootGloss ? `（${esc(rootGloss)}）` : ''}${rootParts ? `　·　${rootParts}` : ''}` : '';
  const separable = info.separable ?? info.morphology?.separable;
  const prefix = info.prefix || info.morphology?.prefix;
  const friends = relations(info.false_friends || info.extra_fields?.false_friends);
  const cognates = [words(info.cognates), cognateLinks(info.root_data)].filter(Boolean).join('　·　');
  const content = row('词根', rootLinks(info.root_data, expand, info.extra_fields?.usages || usages)) + row('母词根', rootNote) + row('可分动词', separable ? (prefix ? `${esc(prefix)}-` : '可分') : '') +
    row('<strong style="color:var(--warn)">假朋友</strong>', friends) + row('同源词', cognates) +
    row('等价拼写', words(variants)) + row('用法', readings) + row('同词族随学', related) + row('复数', words(info.plural)) + row('常用搭配', words(info.collocations)) +
    row('近义表达', relations(info.sense_synonyms)) + row('易混辨析', relations(info.confusables));
  return (content ? `<dl class="reading-notes">${content}</dl>` : '') + comparison(info.relation_groups);
}

export function forms(m) {
  const keys = {base:'原形', past:'过去式', past_participle:'过去分词', present_participle:'现在分词',
    third_person:'第三人称单数', gender:'冠词', lemma:'原形', plural:'复数', comparative:'比较级', superlative:'最高级', pres_3sg:'现在时',
    praeteritum:'过去时', perfekt_aux:'完成时助动词', partizip_ii:'第二分词', prefix:'前缀', case_gov:'支配格'};
  return Object.entries(keys).filter(([k]) => words(m[k])).map(([k,label]) => `${label} ${words(m[k])}`).join('　');
}

function examplesFor(item, books) {
  const unique = new Map();
  for (const c of item.entry.contexts) {
    if (c.sentence.trim() === '___') continue;
    let i = 0;
    const text = c.sentence.replace(/___/g, () => c.blank_answers[i++] || c.target_form);
    const key = JSON.stringify([c.usage_id, text, c.translation_zh, c.translation_en]);
    if (!unique.has(key)) unique.set(key, {text, c, sources:new Set()});
    const owner = item.scopes[c.id];
    unique.get(key).sources.add(owner ? books.find(b=>b.id===owner)?.title || '原书专属' : '共享语境');
  }
  return Array.from(unique.values());
}

function stageNote(item) {
  const card = item.cards.find(c=>c.card_type === 'concept_recall');
  if (!card) return '';
  const stability = Number(card.fsrs_state?.stability || 0);
  const hasL2 = !!item.entry.gloss_l2?.trim();
  const only = bridgeOnly(item.entry);
  const bridge = item.entry.extra_fields?.bridge_lang === 'en' ? '英语' : '中文';
  const mixed = item.entry.extra_fields?.usages?.some(u => u.gloss_exempt_reason) && hasL2;
  const stage = card.auto_stage2 ? card.stage : 1;
  const level = card.lifecycle_state==='new' ? '阶段 0 · 新词预览' :
    card.lifecycle_state==='encoded_pending_first_test' ? '已预览 · 等待首次回忆' :
    card.lifecycle_state==='suspended' ? '已封存' : `阶段 ${stage}`;
  const rule = !card.auto_stage2 ? '自动晋级已关闭，使用桥接释义。' :
    !hasL2 && !only ? '缺目标语释义，暂用桥接释义。' :
    stage === 1 && only ? `跨日独立答对后进入阶段 2，继续使用${bridge}释义。` :
    stage === 1 && mixed ? '跨日独立答对后按用法切换提示，免写英释的用法保留中文。' :
    stage === 1 ? '跨日首次作答独立正确后，下次改用目标语提示。' :
    stage === 2 ? '在不同日期、不同例句下独立答对两次，解锁撤例句。' :
    card.bare_enabled ? '已解锁无例句回忆，与填空交替练习。' : '已解锁无例句回忆，设置中未开启。';
  const steps = ['桥接释义',only ? `${bridge}＋语境` : mixed ? '按用法提示' : '目标语提示','撤例句'].map((label,i)=>
    i+1===stage?`<b aria-current="step">${label}</b>`:`<span>${label}</span>`).join(' → ');
  const meter = card.auto_stage2 && (hasL2 || only) && card.lifecycle_state==='active' ? `<div class="stage-progress">${steps}</div>` : '';
  return row('回忆阶段', `${level}　·　${stability>0?`稳定度 ${stability.toFixed(2)} 天`:'尚无稳定度估计'}${meter}
    <div class="book-note">${rule}<span data-example-progress></span></div>`);
}

function drawForecast(panel, data) {
  const {points, curve, target, now_day:now, due_day:due} = data;
  const end = points.at(-1)[0];
  const low = Math.max(0,Math.min(80,Math.floor((Math.min(target,points.at(-1)[1])*100-3)/10)*10));
  const x = d=>54+484*d/end, y = r=>24+142*(100-r*100)/(100-low);
  const pct = r=>`${Number((r*100).toFixed(1))}%`;
  const date = iso=>new Date(iso).toLocaleString('zh-CN',{year:'numeric',month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false});
  const path=curve.map(([d,r],i)=>`${i?'L':'M'}${x(d).toFixed(3)} ${y(r).toFixed(3)}`).join(' ');
  const marker=(day,color,label,radius)=>{
    const dot=curve.find(([d])=>d===day);
    if(!dot) return '';
    const cx=x(day), cy=y(dot[1]);
    return `<g><title>${label} · 连续估计 ${pct(dot[1])}</title>
      <path d="M${cx} ${cy} V166" stroke="${color}" stroke-dasharray="3 4"/>
      <circle cx="${cx}" cy="${cy}" r="${radius}" fill="${color}" stroke="var(--bg)" stroke-width="1.5"/></g>`;
  };
  const ticks=[...new Set([0,Math.round(end/4),Math.round(end/2),Math.round(end*.75),end])];
  const days=[1,7,30].filter(d=>d<=end);
  panel.innerHTML=`<div class="forecast-title"><strong>回忆概率预测</strong><span>FSRS · 假设不再复习</span></div>
    <svg viewBox="0 0 570 202" role="img" aria-label="从上次记忆更新起，按天预测回忆概率，目标留存率 ${pct(target)}">
      ${[100,(100+low)/2,low].map(v=>`<path d="M54 ${y(v/100)} H538" stroke="var(--rule)"/><text x="46" y="${y(v/100)+5}" text-anchor="end">${v}%</text>`).join('')}
      ${ticks.map(d=>`<text x="${x(d)}" y="190" text-anchor="middle">${d}天</text>`).join('')}
      <defs><linearGradient id="recall-wash" x2="0" y2="1"><stop stop-color="var(--pine)" stop-opacity=".14"/><stop offset="1" stop-color="var(--pine)" stop-opacity=".01"/></linearGradient></defs>
      <path d="${path} L538 166 H54 Z" fill="url(#recall-wash)"/>
      <path d="M54 ${y(target)} H538" stroke="var(--sub)" stroke-dasharray="7 5"/>
      <path class="recall-line" d="${path}" fill="none" stroke="var(--pine)" stroke-width="2.6" stroke-linejoin="round" stroke-linecap="round"/>
      ${marker(due,'var(--main)','到期',6)}${marker(now,'var(--pine)','现在',4)}
    </svg>
    <div class="forecast-key"><span>● 现在 ${pct(data.current)}</span>
      ${data.at_due!=null?`<span>● 到期时 ${pct(data.at_due)}</span>`:''}<span>┄ 目标 ${pct(target)}</span></div>
    <div class="book-note">${days.map(d=>`第 ${d} 天 ${pct(points.find(p=>p[0]===d)[1])}`).join('　·　')}</div>
    <div class="book-note">记忆更新 ${date(data.origin)}${data.due_at?`　·　${due<now?'已到期':'计划复习'} ${date(data.due_at)}`:''}</div>
    <div class="book-note">曲线按连续时间估算，标记表示时点；上方数字按调度器整天口径显示。</div>`;
}

async function loadForecast(sheet, item) {
  const panel=sheet.querySelector('.memory-forecast');
  const card=item.cards.find(c=>c.card_type==='concept_recall');
  if (!card) return;
  panel.textContent=card.lifecycle_state==='suspended'?'已封存，暂停显示记忆预测。':'尚无记忆曲线，完成首次正式答题后可查看。';
  if(card.lifecycle_state!=='active' || !card.fsrs_state?.last_review) return;
  panel.textContent='正在计算回忆概率…';
  try {
    const {forecast,has_example}=await api.forecast(card.card_id);
    if(!panel.isConnected) return;
    if(card.stage===2 && card.auto_stage2 && (item.entry.gloss_l2?.trim() || bridgeOnly(item.entry))) {
      sheet.querySelector('[data-example-progress]').textContent=` 已完成 ${has_example?1:0}/2。`;
    }
    if(forecast) drawForecast(panel,forecast);
    else panel.textContent='暂无可用的记忆估计。';
  } catch {panel.textContent='记忆预测暂不可用。';}
}

function entryNotes(entry, rootFamily = entry.root_family, rootData = entry.root_data) {
  return readingNotes({...entry, root_family:rootFamily, root_data:rootData, usages:[], collocations:entry.morphology?.collocations,
    ...(entry.sense_uid ? {sense_synonyms:{}, confusables:{}} : {})});
}

function entrySheet(item, books, examples) {
  const e = item.entry, m = e.morphology || {};
  const labels = [e.pos, e.cefr_level === '?' ? '' : e.cefr_level, e.domain, e.frequency_rank ? `词频 #${e.frequency_rank}` : ''];
  const membership = books.filter(b=>item.book_ids.includes(b.id)).map(b=>b.title);
  const notes = row('词形', forms(m)) + row('词源',esc(e.etymology_note));
  const progress = item.cards.map(c => row(c.card_type === 'form_drill' ? '形态专项' : c.card_type === 'recognition' ? '阅读认读' : '概念回忆',
    `复习 ${Number(c.reps)} 次　·　遗忘 ${Number(c.lapses)} 次　·　${c.lifecycle_state==='active'?'下次 ':''}${esc(c.next_due_human)}`)).join('');
  const extra = e.extra_fields || {};
  const usageList = e.usages || extra.usages;
  const usages = usageList?.length ? usageList : [{...e, id:''}];
  const usageIpa = e.usage_ipa || extra.usage_ipa || {};
  const readings = usages.map((u,i)=>{
    const examplesHtml = examples.map(({c,sources},idx)=>{
      const owner = usages.findIndex(v=>v.id===c.usage_id);
      if (i !== Math.max(owner,0)) return '';
      const parts = c.sentence.split('___');
      const sentence = parts.map((part,k) => esc(part)+(k<parts.length-1 ? `<mark class="answer-hl">${esc(c.blank_answers[k] || c.target_form)}</mark>` : '')).join('');
      return `<div class="folio-example"><div lang="${esc(e.lang)}">${sentence} <button type="button" class="audio-btn" data-read="${idx}">听例句</button></div>
        <div class="folio-translation">${esc(displayTranslation(c))} <small>${words([...sources])}</small></div></div>`;
    }).join('');
    const ipa = usageIpa[u.id];
    const gloss = displayGloss(u) || displayGloss(e);
    return `<section class="folio-sense" data-usage="${esc(u.id)}"><span class="folio-no">${i+1}.</span><div>
      <h3>${esc(gloss || '待补全')} <em>${esc(u.pos || '')}</em> ${ipa ? `<span class="ipa-text">${esc(ipa)}</span>` : ''}</h3>
      ${u.gloss_l2 && u.gloss_l2.trim() !== gloss ? `<p class="gloss-l2" lang="${esc(e.lang)}">${esc(u.gloss_l2)}</p>` : ''}
      ${examplesHtml}<div data-usage-notes></div></div></section>`;
  }).join('');
  return `<div class="folio-run"><div data-trail></div><span>${words(membership) || '未归类'}</span></div>
    <div class="lex-head"><h2 lang="${esc(e.lang)}">${esc(e.headword)}</h2><span class="ipa-text">${esc(e.ipa)}</span>
      <button type="button" class="audio-btn" data-read-word>朗读</button><span data-voice-slot></span><span data-sheet-actions></span></div>
    <div class="book-note">${words(labels)}</div>${readings}
    <div data-comparison aria-live="polite"></div>
    ${notes ? `<dl class="reading-notes">${notes}</dl>` : ''}
    <div data-entry-notes>${entryNotes(e)}</div>
    <div class="other-senses" aria-live="polite"></div>
    <details class="folio-progress"><summary>学习记录与记忆预测</summary><dl class="reading-notes">${stageNote(item)}${progress}</dl>
    ${item.archived_example_count ? `<p class="book-note">另有 ${Number(item.archived_example_count)} 条旧例句，仅为保留历史引用，不在当前例句中展示。</p>` : ''}
    <section class="memory-forecast" aria-live="polite"></section></details>`;
}

function placeComparisons(sheet, groups, legacy) {
  const panels = [...sheet.querySelectorAll('[data-usage]')];
  const slots = new Map();
  for (const group of groups) {
    const id = group.members.find(m=>m.current)?.member_ref.usage_id;
    const panel = panels.find(p=>p.dataset.usage===id) || (panels.length===1 ? panels[0] : null);
    const slot = panel?.querySelector('[data-usage-notes]') || sheet.querySelector('[data-comparison]');
    if (!slots.has(slot)) slots.set(slot, []);
    slots.get(slot).push(group);
  }
  for (const [slot, items] of slots) slot.innerHTML = comparison(items);
  sheet.querySelector('[data-comparison]').insertAdjacentHTML('beforeend', readingNotes(legacy));
}

export function showEntry(initial, books, openModal, sound, dictionary = false) {
  openModal('词卡详情', '<article class="lex-sheet"></article>', body => {
    mountEntry(body.querySelector('.lex-sheet'), initial, books, sound, {dictionary});
  });
}

export function mountEntry(sheet, initial, books, sound, {dictionary=true, actions} = {}) {
  const history = [];
  const dialog = sheet.closest('dialog');
  let selected, generation = 0;
  function visit(item, usage) {
    const prev = history.findIndex(x=>x.entry.sense_uid===item.entry.sense_uid);
    if (prev>=0) history.splice(prev);
    else if (selected.entry.sense_uid!==item.entry.sense_uid) history.push(selected);
    render(item, usage);
  }
  sheet.addEventListener('related-entry', event=>visit(event.detail.item,event.detail.usage));
  function links(entries) {
    const other = sheet.querySelector('.other-senses');
    if (entries.length < 2) return;
    other.innerHTML = `其他义项　${entries.map(({entry:e},idx)=> entries[idx] === selected ? '' :
      `<button class="text-btn accent" data-sense="${idx}">${esc(e.pos)} ${esc(displayGloss(e) || '待补全')} →</button>`).join('')}`;
    other.querySelectorAll('[data-sense]').forEach(btn=>btn.onclick=()=>visit(entries[+btn.dataset.sense]));
  }
  function render(item, usage='') {
    selected = item;
    const seq = ++generation;
    const e = item.entry, examples = examplesFor(item,books);
    sheet.dataset.lang = e.lang;
    sheet.innerHTML = entrySheet(item,books,examples);
    sound.stopSpeech();
    sheet.querySelector('[data-voice-slot]').innerHTML = sound.voicePicker(e.lang);
    actions?.(item, sheet.querySelector('[data-sheet-actions]'));
    const trail = sheet.querySelector('[data-trail]');
    if (history.length) {
      trail.innerHTML = `<button class="text-btn accent" data-back>← 返回 ${esc(history.at(-1).entry.headword)}</button>
        ${history.length>1 ? `<button class="text-btn" data-first>回到 ${esc(initial.entry.headword)}</button>` : ''}`;
      trail.querySelector('[data-back]').onclick = ()=>render(history.pop());
      trail.querySelector('[data-first]')?.addEventListener('click',()=>{history.length=0;render(initial);});
    } else trail.textContent = `${sheet.querySelectorAll('[data-usage]').length} 个用法`;
    const panel = sheet.querySelector('[data-comparison]');
    if (e.sense_uid) api.entryRelations(e.entry_source,e.id,dictionary).then(({groups,root_family,root_data,sense_synonyms,confusables})=>{
      if (!panel.isConnected) return;
      placeComparisons(sheet, groups, {sense_synonyms,confusables});
      if (root_family || root_data) sheet.querySelector('[data-entry-notes]').innerHTML = entryNotes(e, root_family, root_data);
    }).catch(()=>{if(panel.isConnected) panel.textContent='同组辨析暂时无法读取';});
    loadForecast(sheet,item);
    const scroller = dialog || sheet.parentElement;
    scroller.scrollTop = 0;
    if (usage) {
      const to = [...sheet.querySelectorAll('[data-usage]')].find(p=>p.dataset.usage===usage);
      if (to && to !== sheet.querySelector('[data-usage]')) scroller.scrollTop += to.getBoundingClientRect().top-scroller.getBoundingClientRect().top-75;
    }
    sound.bindRead(sheet.querySelector('[data-read-word]'), e.lang, e.headword, 'word');
    sheet.querySelectorAll('[data-read]').forEach(btn=>sound.bindRead(btn,e.lang,examples[+btn.dataset.read].text,'sentence'));
    sound.bufferReadings();
    queueMicrotask(()=>siblings(item,seq).catch(()=>{
      if(seq===generation) sheet.querySelector('.other-senses').textContent='其他义项暂时无法读取';
    }));
  }
  render(initial);
  // Resolve sibling meanings on demand, independently of search, book and page.
  async function siblings(item,seq) {
    const {lemma_uid:lemma,lang,sense_uid} = item.entry;
    if (!lemma) return;
    const entries = [item];
    let offset = 0;
    while (seq===generation && sheet.isConnected && (!dialog || dialog.open)) {
      const {items,total} = await api.listEntries({lang,lemma,offset});
      if (seq!==generation || !sheet.isConnected || !items.length) break;
      entries.push(...items.filter(i=>i.entry.sense_uid!==sense_uid));
      links(entries);
      offset += items.length;
      if (offset >= total) break;
    }
  }
}
