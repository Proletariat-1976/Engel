import { api } from './api.js';
import { displayGloss, displayTranslation, esc } from './catalog.js';
import { formHint, readingNotes } from './lexicon.js';
import { feedbackReading, sound } from './audio.js';
import { answerReady, bindAnswerInput, inComposition } from './answer-input.js';

const ERROR_TAG_LABELS = {
  article_error: '冠词错误',
  gender_error: '词性/阴阳中性错误',
  plural_error: '复数形式错误',
  case_error: '格位错误',
  strong_verb_stem_error: '强变化词干错误',
  verb_conjugation_error: '动词变位错误',
  separable_prefix_error: '可分前缀错误',
  irregular_verb_error: '不规则变化错误',
  tense_error: '时态错误',
  aux_verb_error: '助动词错误',
  preposition_error: '介词错误',
  spelling_error: '拼写错误',
  capitalization_error: '大小写错误',
  word_order_error: '词序错误',
};
const MISTAKE_SCOPES = new Set(['recent_miss', 'high_lapse', 'error_tag']);
const tagLabel = tag => ERROR_TAG_LABELS[tag] || tag;

// Own the practice DOM and keyboard handlers. Never reuse the scheduled study state.
export async function practiceView({lang, bookId, rootId, exit, isCurrent, autoSizeInput, insertAtCursor, showToast}) {
  const viewport = document.getElementById('viewport');
  const root = document.createElement('section');
  root.className = 'study-wrap practice';
  viewport.replaceChildren(root);
  const q = s => root.querySelector(s);
  const language = lang === 'de' ? '德语' : '英文';
  const modes = {
    l2:['语境回忆', `看${language}释义，有例句时填空。`],
    bare:['撤例句回忆', '只看释义，写出指定词或短语。'],
    zh:['桥接释义', '看词书提供的译义想表达，有例句时填空。'],
    forms:lang==='de' ? ['形态专项','练习动词主干。'] : ['不规则变化','看动词原形，写出过去式和过去分词。'],
  };
  let config = {lang, book_id:bookId, scope:'studied', error_tag:'', count:10, mode:'l2'};
  let batch, index, correct, revealed, books, previewFirst=true;
  let filters = {recent_miss_count:0, high_lapse_count:0, error_tags:[]};
  let familyId=rootId || '';
  const header = name => `<div class="stage-crumb"><span class="crumb-accent">${lang.toUpperCase()}　/　自由训练　/　${name}</span>
    <button type="button" class="text-btn" data-exit>返回扉页 →</button></div>`;
  function stopAudio() {
    sound.stopSpeech();
    sound.lastSpoken = null;
  }
  root.addEventListener('click', e => { if (e.target.closest('[data-exit]')) exit(); });
  root.addEventListener('keydown', e => {
    if (!isCurrent() || inComposition(e) || e.ctrlKey || e.metaKey || e.repeat) return;
    const selector = e.altKey ? ({l:'[data-listen]', '2':'[data-listen]'})[e.key.toLowerCase()] :
      ({'5':'[data-say-word]', '6':'[data-say-line]', '7':'[data-say-slow]'})[e.key];
    const button = selector && q(selector);
    if (button) { e.preventDefault(); button.click(); }
  });
  root.innerHTML = header('准备') + '<p>正在读取词书…</p>';
  try {
    [{books}, filters] = await Promise.all([
      api.books(lang),
      api.practiceFilters(lang).catch(() => ({recent_miss_count:0, high_lapse_count:0, error_tags:[]})),
    ]);
  } catch (err) {
    if (isCurrent()) q('p').textContent = err.message;
    return;
  }
  if (!isCurrent()) return;
  if (!books.some(b=>b.id===bookId)) config.book_id='';
  if (!config.error_tag && filters.error_tags?.length) config.error_tag = filters.error_tags[0].tag;

  async function loadFamilies(select) {
    try {
      let offset=0;
      while (select.isConnected) {
        const {items,total}=await api.roots({lang,offset,limit:2000,installed_only:true});
        if (!select.isConnected) return;
        for (const r of items) if (r.size) {
          select.add(new Option(`${r.display_lemma} · ${r.core_meaning || '仅建档'}（${r.size} 词）`,r.root_id,false,r.root_id===familyId));
        }
        offset+=items.length;
        if (!items.length || offset>=total) break;
      }
      if (!select.isConnected) return;
      if (select.options.length===1) {
        select.options[0].text='暂无可选词族';
        q('#practice-status').textContent='已装词书中暂无词族成员。';
        return;
      }
      select.options[0].remove();
      select.disabled=q('[type=submit]').disabled=false;
    } catch(err) { if(select.isConnected) q('#practice-status').textContent=err.message; }
  }

  function setup(family=config.scope==='family') {
    stopAudio();
    if (family && config.mode==='forms') config.mode='zh';
    root.innerHTML = `${header('练习设置')}
      <form id="practice-form">
        <div class="toolbar"><h2>${family?'练习族词':'想怎么练？'}</h2>
          ${lang==='en'?`<button type="button" class="text-btn accent" data-family-mode>${family?'← 按词书练习':'练习族词 →'}</button>`:''}</div>
        <p class="book-note">不必等到复习日。只在本轮判分，不改变正式阶段、复习计划或每日新词额度。</p>
        <fieldset><legend>练习方式</legend><div class="practice-modes">
          ${Object.entries(modes).filter(([key])=>!family || key!=='forms').map(([key,[title,desc]])=>`<label><input type="radio" name="mode" value="${key}" ${config.mode===key?'checked':''}>
            <span>${title}<small>${desc}</small></span></label>`).join('')}
        </div></fieldset>
        ${lang==='en' ? '<div class="book-note">语境回忆和撤例句回忆使用英文释义，标为中文教学的 A1 词条使用中文释义。</div>' :
          lang==='de' ? '<div class="book-note">仅桥接教学的词条在语境回忆和撤例句回忆中也使用词书提供的译义。</div>' : ''}
        <div class="practice-choices">
          ${family?`<label>词族<select class="select" name="root_id" disabled required><option value="">读取词族…</option></select></label>
            <label><span>做题前</span><span><input type="checkbox" data-preview-first ${previewFirst?'checked':''}> 先预览本轮词卡</span></label>`:
          `<label>词书<select name="book_id" class="select"><option value="">当前勾选的词书</option>
            ${books.map(b=>`<option value="${esc(b.id)}" ${config.book_id===b.id?'selected':''}>${esc(b.title)}${b.level?' · '+esc(b.level):''}${b.enabled?'':'（未勾选）'}</option>`).join('')}
          </select></label>
          <label>范围<select name="scope" class="select">
            <option value="studied" ${config.scope==='studied'?'selected':''}>已练义项</option>
            <option value="all" ${config.scope==='all'?'selected':''}>全部（含新词）</option>
            <option value="recent_miss" ${config.scope==='recent_miss'?'selected':''}>近期答错（30天 · ${filters.recent_miss_count || 0} 词）</option>
            <option value="high_lapse" ${config.scope==='high_lapse'?'selected':''}>高频失误（${filters.high_lapse_count || 0} 词）</option>
            <option value="error_tag" ${config.scope==='error_tag'?'selected':''}>按错因标签</option>
          </select></label>`}
          <label>题数（1–50）<input name="count" class="input" type="number" min="1" max="50" required value="${config.count}"></label>
        </div>
        ${family ? '' : `<div class="practice-tag-row" data-error-tag-wrap ${config.scope==='error_tag'?'':'hidden'}>
          <label>错因标签<select name="error_tag" class="select">
            ${filters.error_tags?.length ? filters.error_tags.map(item=>
              `<option value="${esc(item.tag)}" ${config.error_tag===item.tag?'selected':''}>${esc(tagLabel(item.tag))}（${item.count} 词）</option>`).join('')
              : '<option value="" disabled selected>暂无错因标签记录</option>'}
          </select></label>
        </div>`}
        <div class="book-note">${family?'从所有已装词书选题，含未学词和暂停训练的词书。跳过封存项，按义项出题。':'沿用词书的等级筛选，跳过封存和待补全项。单选一本书不会改变勾选状态。'}</div>
        <div class="stage-footer"><span role="status" id="practice-status"></span>
          <button type="submit" class="btn btn-primary">开始自由训练 <kbd>Enter</kbd></button></div>
      </form>`;
    const form=q('form'), button=q('[type=submit]');
    const tagWrap=q('[data-error-tag-wrap]');
    const syncTagRow=()=>{
      if (family || !tagWrap) return;
      const isTag=form.elements.scope.value==='error_tag';
      tagWrap.hidden=!isTag;
      if (isTag && !filters.error_tags?.length) {
        button.disabled=true;
        q('#practice-status').textContent='暂无错因标签记录。';
      } else {
        button.disabled=false;
      }
    };
    if (family) {
      button.disabled=true;
      loadFamilies(form.elements.root_id);
    } else {
      form.elements.scope.onchange=()=>{q('#practice-status').textContent='';syncTagRow();};
      syncTagRow();
    }
    const toggle=q('[data-family-mode]');
    if (toggle) toggle.onclick=()=>{
      config.count=form.elements.count.validity.valid ? form.elements.count.valueAsNumber : config.count;
      config.mode=form.elements.mode.value;
      if (!family) {
        config.book_id=form.elements.book_id.value;
        config.scope=form.elements.scope.value;
        if (form.elements.error_tag) config.error_tag=form.elements.error_tag.value;
      } else {
        familyId=form.elements.root_id.value;
        previewFirst=q('[data-preview-first]').checked;
      }
      setup(!family);
    };
    form.oninput=()=>{q('#practice-status').textContent='';};
    form.onsubmit=async e=>{
      e.preventDefault();
      if (button.disabled) return;
      const data=Object.fromEntries(new FormData(form));
      if (family) {
        familyId=data.root_id;
        previewFirst=q('[data-preview-first]').checked;
      }
      const nextScope = family ? 'family' : data.scope;
      config={
        ...data,
        lang,
        count:Number(data.count),
        scope:nextScope,
        error_tag:nextScope==='error_tag' ? (data.error_tag || '') : '',
      };
      const controls = form.querySelectorAll('input, select, button');
      controls.forEach(c=>c.disabled=true);
      const status=q('#practice-status');
      status.textContent='正在选题…';
      try {
        await start();
      } catch(err) {status.textContent=err.message;}
      finally {controls.forEach(c=>c.disabled=false);syncTagRow();}
    };
    button.focus();
  }

  async function start() {
    batch=await api.startPractice(config);
    if (!isCurrent()) return;
    if (!batch.questions.length) {
      throw Error((batch.skipped ? skipNote() : '当前范围无可练义项。')+
        (config.scope==='family'?' 请换一个词族或尝试桥接释义。'
          : MISTAKE_SCOPES.has(config.scope)?' 当前词书范围内暂无符合条件的错题，可切换为「当前勾选的词书」或尝试其他范围。'
          : config.scope==='studied'?' 试试「全部（含新词）」或更换词书。'
          : ' 请更换词书或练习方式。'));
    }
    index=correct=revealed=0;
    if (config.scope==='family' && previewFirst) await preview(0);
    else question();
  }

  async function preview(i) {
    const r=await api.practiceAction({round_id:batch.round_id,index:i,action:'preview'});
    if (!isCurrent() || !root.isConnected) return;
    stopAudio();
    const last=i+1===batch.questions.length;
    root.innerHTML=header(`词卡预览　·　${i+1} / ${batch.questions.length}`)+`
      <article class="lex-sheet practice-preview">
        <div class="lex-head"><h2>${esc(r.headword)}</h2><span class="ipa-text">${esc(r.ipa)}</span>
          <button type="button" class="audio-btn" data-say-word>朗读</button></div>
        <div class="gloss-zh">${esc(r.pos)}　${esc(displayGloss(r))}</div>
        ${r.gloss_l2?`<div class="gloss-l2">${esc(r.gloss_l2)}</div>`:''}
        ${r.sentence?`<div class="folio-example"><div lang="${esc(lang)}">${esc(r.sentence)}</div><div class="folio-translation">${esc(displayTranslation(r))}</div></div>`:''}
        ${readingNotes(r)}
      </article>
      <div class="stage-footer"><button class="text-btn practice-reset">重新选题</button>
        ${last?'':'<button class="text-btn" data-skip-preview>直接开始默写</button>'}
        <button class="btn btn-primary" data-next-preview>${last?'开始默写':'下一张'} <kbd>Enter</kbd></button></div>`;
    q('[data-say-word]').onclick=()=>sound.speak(lang,r.headword,'word',{force:true});
    q('.practice-reset').onclick=()=>setup();
    const skip=q('[data-skip-preview]'), next=q('[data-next-preview]');
    if (skip) skip.onclick=question;
    next.onclick=async()=>{
      if (last) return question();
      root.querySelectorAll('.stage-footer button').forEach(b=>b.disabled=true);
      try { await preview(i+1); }
      catch(err) {
        if (next.isConnected) {
          showToast(err.message);
          root.querySelectorAll('.stage-footer button').forEach(b=>b.disabled=false);
        }
      }
    };
    next.focus({preventScroll:true});
    window.scrollTo(0,0);
  }

  function skipNote() {
    if (!batch.skipped) return '';
    const reason = config.scope==='family' ? '缺少匹配的用法例句或释义' : config.mode==='forms' ? '无适用词形' : `缺${language}释义`;
    return `已跳过 ${batch.skipped} 项（${reason}）。`;
  }

  function verbPanel(item, result, answers) {
    const base=result?.headword || item.form_prompt;
    return `<div class="verb-panel">
      <div class="verb-base">${esc(base)}</div>
      <div class="verb-meaning">${result?.ipa?`<span class="ipa-text">${esc(result.ipa)}</span>　`:''}${esc(item.gloss)}</div>
      <div class="verb-pair">${item.labels.map((label,i)=>{
        const caption=`<span>${esc(label)}</span>`;
        if(!result) return `<label class="form-field-box">${caption}
          <input class="blank-input" type="text" autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false"></label>`;
        return `<div class="form-field-box">${caption}<strong>${esc(result.expected[i])}</strong>
          ${result.verdict!=='exact' && answers[i]?`<small>你的输入　${esc(answers[i])}</small>`:''}</div>`;
      }).join('')}</div>
    </div>`;
  }

  function question() {
    stopAudio();
    const item=batch.questions[index], n=batch.questions.length;
    const hasSentence=item.parts.some(part=>part.trim());
    const blank=i=>`<input type="text" class="blank-input wide" aria-label="答案 ${i+1} / ${item.blanks}" autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false">`;
    const bare=config.mode==='bare';
    const content=config.mode==='forms' && lang==='en' ? verbPanel(item) : item.form_prompt ? `<div class="form-drill-prompt">${esc(item.form_prompt)}</div>
      <div class="form-drill-grid">${item.labels.map((label,i)=>`<label class="form-field-box">${esc(label)}${blank(i)}</label>`).join('')}</div>` :
      `<div class="cue-header${hasSentence?' cue-context':''}">
        <div class="cue-meaning">${item.pos?`<span class="cue-pos">${esc(item.pos)}</span>`:''}${esc(item.gloss)}</div>
        ${formHint(item.tense_hint)}
        ${item.counts.some(c=>c>1)?`<div class="cue-subhint">${bare?`共 ${item.counts[0]} 词，保留空格`:'每空可输入完整短语，保留空格'}</div>`:''}
       </div>
       <div class="cloze-sentence">${item.parts.length ? item.parts.map((s,i)=>esc(s)+(i<item.blanks?blank(i):'')).join('') : blank(0)}</div>`;
    root.innerHTML=`${header(`${modes[config.mode][0]}　·　${index+1} / ${n}`)}
      <div class="book-note">不计入正式复习　·　可练 ${batch.available} 项，本轮 ${n} 题。${skipNote()}</div>
      <form id="practice-answer" data-round="${esc(batch.round_id)}" data-index="${index}" class="${bare?'practice-bare':''}">${content}
        <div class="practice-char">${item.chars.map(ch=>`<button type="button" class="text-btn">${esc(ch)}</button>`).join('')}</div>
        <div role="status" class="practice-hint"></div>
        <div class="stage-footer">
          <div class="stage-footer-left">
            ${bare && item.lengths?.length?'<button type="button" class="text-btn" data-length>看词长</button>':''}
            <button type="button" class="text-btn" data-hint>字母提示 <kbd>F1</kbd></button>
            <button type="button" class="text-btn" data-listen title="${config.mode==='forms'?'听当前空的词形':'播放目标词读音'}（F2 / Alt+L / Alt+2）">${config.mode==='forms'?'听当前词形':'听发音'} <kbd>F2</kbd></button>
            <button type="button" class="text-btn" data-reveal hidden>直接揭晓</button></div>
          <button type="submit" class="btn btn-primary" title="空着按 Enter 揭晓，填完按 Enter 提交"><span>揭晓</span> <kbd>Enter</kbd></button>
        </div>
      </form><button class="text-btn practice-reset">重新选题</button>`;
    q('.practice-reset').onclick=()=>setup();
    const form=q('form'), inputs=[...form.querySelectorAll('input')], hint=q('.practice-hint');
    const reveal=q('[data-reveal]'), label=q('[type=submit] span');
    let active=inputs[0], busy=false, pendingHint=null;
    for (const input of inputs) {
      bindAnswerInput(input,lang);
      input.oninput=()=>{
        autoSizeInput(input);
        const filled=inputs.filter(el=>el.value.trim()).length;
        reveal.hidden=!filled;
        label.textContent=!filled?'揭晓':filled===inputs.length?'提交':'下一空';
      };
      input.onfocus=()=>{
        active.removeAttribute('data-active-blank');
        active=input;
        active.setAttribute('data-active-blank','');
      };
      input.onkeydown=e=>{
        if(inComposition(e)) return;
        if(e.key==='F1'){e.preventDefault();q('[data-hint]').click();}
        if(e.key==='Enter' || e.code==='NumpadEnter'){
          e.preventDefault();
          if(!e.repeat) form.requestSubmit();
        }
      };
    }
    form.querySelectorAll('.practice-char button').forEach(b=>{
      b.onmousedown=e=>e.preventDefault();
      b.onclick=()=>{if(!busy) insertAtCursor(active,b.textContent);};
    });
    async function getHint() {
      if(busy || pendingHint) return;
      active.focus();
      const request=pendingHint=api.practiceAction({round_id:batch.round_id,index,action:'hint',answers:[]});
      try {
        const result=await request;
        if(isCurrent() && form.isConnected && pendingHint===request) hint.textContent=result.skeletons.join('　/　') || '暂无可用提示';
      } catch(err) {if(isCurrent() && form.isConnected && pendingHint===request) showToast(err.message);}
      finally {if(pendingHint===request) pendingHint=null;}
    }
    async function act(action) {
      if(busy || !answerReady(inputs,showToast,action==='reveal')) return;
      const answers=inputs.map(input=>input.value.trim());
      if(!answers.some(Boolean)) action='reveal';
      if(action==='answer' && answers.includes('')){
        const next=answers.indexOf('',inputs.indexOf(active)+1);
        inputs[next<0?answers.indexOf(''):next].focus();
        return;
      }
      busy=true;
      pendingHint=null;
      inputs.forEach(input=>input.readOnly=true);
      try {
        const result=await api.practiceAction({round_id:batch.round_id,index,action,answers});
        if(!isCurrent() || !form.isConnected) return;
        if(result.retry) {
          hint.textContent=`${result.title}　${result.detail}`;
          active.focus(); active.select();
        } else {
          if(result.verdict==='exact') correct++;
          if(result.verdict==='revealed') revealed++;
          feedback(result,answers);
        }
      } catch(err) {if(isCurrent() && form.isConnected) showToast(err.message);}
      finally {busy=false;inputs.forEach(input=>input.readOnly=false);}
    }
    form.onsubmit=e=>{e.preventDefault();act('answer');};
    const lengthButton=q('[data-length]');
    if(lengthButton) lengthButton.onclick=()=>{
      hint.textContent=`词长　${item.lengths.join(' + ')} 个字符（不计空格和标点）`;
      active.focus();
    };
    q('[data-hint]').onclick=getHint;
    q('[data-listen]').onclick=()=>{
      if (!isCurrent()) return;
      active.focus();
      sound.speakPracticeCue(batch.round_id, index, config.mode==='forms' ? inputs.indexOf(active) : undefined);
    };
    reveal.onclick=()=>act('reveal');
    active.focus();
  }

  function feedback(r,answers) {
    stopAudio();
    const exact=r.verdict==='exact', last=index+1===batch.questions.length;
    const verb=config.mode==='forms' && lang==='en';
    const gloss=displayGloss(r), glossL2=r.gloss_l2?.trim(), translation=displayTranslation(r);
    q('form').outerHTML=`<section class="reveal-note" aria-live="polite">
      <div class="crumb-accent">${verb && r.verdict==='miss'?'词形有误':esc(r.title)}</div>
      ${verb?verbPanel(batch.questions[index],r,answers):`<div class="lex-head"><h2>${esc(r.headword)}</h2><span>${esc(r.ipa)}　${[r.pos,gloss].filter(Boolean).map(esc).join(' · ')}</span></div>`}
      <div class="stage-footer-left">
        <button class="audio-btn" data-say-word>${r.form_speech?'全部词形':'单词'} <kbd>5</kbd></button>
        ${r.sentence?'<button class="audio-btn" data-say-line>整句 <kbd>6</kbd></button>':''}
        <button class="audio-btn" data-say-slow>0.8× 慢放 <kbd>7</kbd></button>
      </div>
      ${glossL2 && (verb || glossL2 !== gloss)?`<div class="gloss-l2">${esc(glossL2)}</div>`:''}
      ${!verb && r.expected.join(' ')!==r.headword ? `<div>目标答案　${esc(r.expected.join('　/　'))}</div>`:''}
      ${!verb && !exact && answers.some(Boolean) ? `<div class="book-note">你的输入　${esc(answers.join('　/　'))}</div>`:''}
      ${!verb && r.detail?`<div>${esc(r.detail)}</div>`:''}
      ${r.sentence?`<div class="reveal-line">${esc(r.sentence)}</div>`:''}
      ${r.sentence && translation?`<div class="book-note">${esc(translation)}</div>`:''}
      ${readingNotes(r, r.verdict==='miss' || r.verdict==='revealed')}
      <div class="stage-footer"><span class="book-note">本题未写入学习记录</span>
        <button class="btn btn-primary" data-continue>${last?'结束本轮':'下一题'} <kbd>Enter</kbd></button></div></section>`;
    const next=q('[data-continue]');
    const read=(options={})=>sound.speak(lang,...feedbackReading(r),options);
    q('[data-say-word]').onclick=()=>sound.speak(lang,...feedbackReading(r,true),{force:true});
    if(r.sentence) q('[data-say-line]').onclick=()=>sound.speak(lang,r.sentence,'sentence',{force:true});
    q('[data-say-slow]').onclick=()=>read({force:true,speedOverride:.8});
    if(sound.autoplay && !sound.muted) sound.scheduleAutoplay(170,()=>{
      if(isCurrent() && next.isConnected) read();
    });
    next.onclick=()=>{if(last) finish();else {index++;question();}};
    next.onkeydown=e=>{if(e.repeat && e.key==='Enter') e.preventDefault();};
    // Keep Enter on Next without scrolling past the verdict on long comparisons.
    next.focus({preventScroll:true});
    q('.reveal-note').scrollIntoView({block:'start',behavior:'instant'});
  }

  function finish() {
    stopAudio();
    root.innerHTML=`${header('本轮结束')}<h2>完成 ${batch.questions.length} 题</h2>
      <p>答对 ${correct}　·　未命中或词形有误 ${batch.questions.length-correct-revealed}　·　直接揭晓 ${revealed}</p>
      <div class="book-note">仅统计本轮作答，正式复习时间和学习阶段未变。</div>
      <div><button class="btn btn-primary practice-reset">再练一轮</button></div>`;
    q('.practice-reset').onclick=()=>setup();
    q('.practice-reset').focus();
  }
  if (rootId) {
    config={lang,scope:'family',root_id:rootId,mode:'zh',count:10};
    try { await start(); }
    catch(err) { if (isCurrent()) {setup();q('#practice-status').textContent=err.message;} }
  } else setup();
}
