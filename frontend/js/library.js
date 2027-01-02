import { api } from './api.js';
import { esc } from './catalog.js';
import { mountEntry, showEntry } from './lexicon.js';

export function bindPager(node, result, change) {
  const {total,offset,limit,items} = result;
  const pages = Math.max(1, Math.ceil(total/limit)), page = 1 + Math.floor(offset/limit);
  node.innerHTML = `<label>每页 <select aria-label="每页词条数" class="inline-select">
    ${[5,10,20,50,100,200].map(n=>`<option ${limit===n?'selected':''}>${n}</option>`).join('')}</select></label>
    <button class="text-btn" data-page="-1" ${offset?'':'disabled'}>上一页</button>
    <form><input aria-label="跳到第几页，按回车确认" type="number" min="1" max="${pages}" required value="${page}"> / ${pages}</form>
    <button class="text-btn" data-page="1" ${offset+limit>=total?'disabled':''}>下一页</button>`;
  node.querySelector('select').onchange = event=>{
    const n = Number(event.target.value);
    change(Math.floor(offset/n)*n,n);
  };
  node.querySelectorAll('[data-page]').forEach(btn=>btn.onclick=()=>change(offset+limit*Number(btn.dataset.page),limit));
  node.querySelector('form').onsubmit = event=>{
    event.preventDefault();
    change((node.querySelector('input').valueAsNumber-1)*limit,limit);
  };
  document.getElementById('lib-range').textContent = total ? `${offset+1}–${offset+items.length} / ${total} 个义项` : '无匹配词条';
}

export function bindRemoval(shelf, books, lang, openModal, removed, notify) {
  const remove = shelf.querySelector('[data-bulk-remove]');
  const all = shelf.querySelector('[data-select-all]');
  const boxes = [...shelf.querySelectorAll('[data-pick]')];
  function update() {
    const count = boxes.filter(x=>x.checked).length;
    all.checked = count > 0 && count === boxes.length;
    all.indeterminate = count > 0 && count < boxes.length;
    all.disabled = !boxes.length;
    remove.disabled = count === 0;
    remove.textContent = `移除所选（${count}）`;
  }
  all.onchange = ()=>{boxes.forEach(x=>x.checked=all.checked);update();};
  boxes.forEach(x=>x.onchange=update);update();
  remove.onclick = ()=>{
    const ids = boxes.filter(x=>x.checked).map(x=>x.value);
    const names = books.filter(b=>ids.includes(b.id)).map(b=>esc(b.title));
    openModal(`从书架移除 ${ids.length} 本词书？`, `<div class="book-form"><strong>${names.join('、')}</strong>
      <p>保留词条和学习进度。原书专属例句退出训练，不属于其他词书的词条可在「未归类」找到。</p>
      <div class="toolbar-group"><button class="btn" data-cancel>取消</button><button class="btn btn-danger" data-ok>确认移除</button></div></div>`, (body,close)=>{
      body.querySelector('[data-cancel]').onclick = close;
      const ok = body.querySelector('[data-ok]');
      ok.onclick = async ()=>{
        ok.disabled = true;
        try {
          await api.removeBooks(lang,ids);
          if (ok.isConnected) close();
          removed(ids);
        } catch (err) {notify(err.message);ok.disabled=false;}
      };
    });
  };
}

function personalEditor(item, openModal, reload, notify) {
  const e = item.entry;
  const contexts = e.contexts.filter(c=>c.sentence.trim()!=='___' && (!item.scopes[c.id] || item.scopes[c.id]===item.book_ids[0]));
  openModal(`编辑个人词条 · ${e.headword}`, `<form class="book-form">
    <label>中文释义<input class="input" name="gloss_zh" required value="${esc(e.gloss_zh)}"></label>
    <label>目标语释义<input class="input" name="gloss_l2" value="${esc(e.gloss_l2)}"></label>
    <label>音标<input class="input" name="ipa" value="${esc(e.ipa)}"></label>
    ${contexts.map((c,i)=>{let k=0;const example=c.sentence.replace(/___/g,()=>c.blank_answers[k++]||c.target_form);
      return `<label>${esc(example)}<input class="input" name="translation_${i}" aria-label="第 ${i+1} 句中文译文" placeholder="中文译文" value="${esc(c.translation_zh)}"></label>`;}).join('')}
    <button type="submit" class="btn btn-primary">保存词条</button></form>`, (body,close)=>{
    const form = body.querySelector('form'), submit = form.querySelector('button');
    form.onsubmit = async event=>{
      event.preventDefault();if(submit.disabled) return;
      const fields = {}, translations = Object.create(null);
      for (const key of ['gloss_zh','gloss_l2','ipa']) {
        const text = form.elements[key].value.trim();
        if (text!==(e[key]||'')) fields[key]=text;
      }
      contexts.forEach((c,i)=>{
        const text = form.elements[`translation_${i}`].value.trim();
        if (text!==(c.translation_zh||'')) translations[c.id]=text;
      });
      submit.disabled=true;
      try {
        await api.editPersonal(e.id,fields,translations);
        if (submit.isConnected) close();
        reload();
      } catch(err) {submit.disabled=false;notify(err.message);}
    };
  });
}

function editBookEntry(item, books, openModal, refresh, notify) {
  const e = item.entry, extra = e.extra_fields || {};
  const english = extra.bridge_lang === 'en';
  const readings = extra.usages || [{id:'', pos:e.pos, gloss_en:extra.gloss_en, gloss_zh:e.gloss_zh}];
  const gloss = u => (english ? u.gloss_en : u.gloss_zh) || '';
  const titles = books.filter(b => item.book_ids.includes(b.id)).map(b => esc(b.title));
  openModal(`修订词条 · ${e.headword}`, `<form class="book-form">
    <p class="book-note">修改会同步到 ${titles.join('、')}。保留学习进度，词书升级时优先保留手改内容。</p>
    ${readings.map((u,i)=>`<label>${i+1}. ${esc(u.pos)} · ${english?'英语':'中文'}释义<input class="input" data-reading required value="${esc(gloss(u))}"></label>`).join('')}
    <label>音标<input class="input" name="ipa" value="${esc(e.ipa)}"></label>
    <button class="btn btn-primary btn-sm">保存修订</button></form>`, (body,close)=>{
    const form = body.querySelector('form');
    form.onsubmit = async event => {
      event.preventDefault();
      const patch = {}, edits = Object.create(null);
      form.querySelectorAll('[data-reading]').forEach((input,i)=>{
        if (input.value.trim() !== gloss(readings[i])) edits[readings[i].id] = input.value.trim();
      });
      if (Object.keys(edits).length) patch.bridge_edits = edits;
      if (form.elements.ipa.value.trim() !== (e.ipa || '')) patch.ipa = form.elements.ipa.value.trim();
      if (!Object.keys(patch).length) return close();
      form.inert = true;
      try {
        await api.reviseEntry(e.id, patch);
        if (form.isConnected) { close(); refresh(); }
      } catch (err) { form.inert = false; notify(err.message); }
    };
  });
}

function recognitionEditor(item, book, openModal, refresh, notify) {
  const contexts = item.entry.contexts.filter(c=>item.scopes[c.id]===book.id);
  openModal(`编辑认读例句 · ${book.title}`, `<div class="book-form">${contexts.map((c,i)=>`<form class="book-form" data-example="${i}">
    <label>完整例句 <input class="input" name="sentence" required value="${esc(c.sentence)}"></label>
    <label>中文译文 <input class="input" name="translation_zh" required value="${esc(c.translation_zh)}"></label>
    <button type="submit" class="btn btn-primary">保存第 ${i+1} 句</button></form>`).join('')}</div>`, (body,close)=>{
    for (const form of body.querySelectorAll('form[data-example]')) form.onsubmit = async event=>{
      event.preventDefault();
      const btn = form.querySelector('button');
      btn.disabled = true;
      try {
        const c = contexts[Number(form.dataset.example)];
        await api.reviseContext(c.id, {sentence:form.elements.sentence.value.trim(), translation_zh:form.elements.translation_zh.value.trim()});
        close();
        refresh();
      } catch (err) {btn.disabled=false;notify(err.message);}
    };
  });
}

export function bindIndex(items, books, sound, openModal, refresh, notify, active, select) {
  const index = document.getElementById('lib-list-slot');
  const reader = document.getElementById('lib-reader');
  const grid = reader.parentElement;
  const buttons = [...index.querySelectorAll('[data-select-entry]')];
  const personal = books.find(b=>b.kind==='personal');
  function actions(item, slot) {
    const e = item.entry;
    slot.innerHTML = `<button class="text-btn accent" data-expand>放大阅读</button>`;
    slot.querySelector('[data-expand]').onclick = ()=>showEntry(item,books,openModal,sound,true);
    if (personal && e.entry_source==='custom' && item.book_ids.length===1 && item.book_ids[0]===personal.id &&
        !e.provenance?.book_uid && !e.extra_fields?.usages?.length) {
      slot.insertAdjacentHTML('beforeend','<button class="text-btn accent" data-personal-edit>编辑词条</button>');
      slot.querySelector('[data-personal-edit]').onclick = ()=>personalEditor(item,openModal,refresh,notify);
    } else if (e.entry_source === 'custom' && books.some(b => item.book_ids.includes(b.id) && ['official','external'].includes(b.origin))) {
      slot.insertAdjacentHTML('beforeend','<button class="text-btn accent" data-book-edit>修订词条</button>');
      slot.querySelector('[data-book-edit]').onclick = ()=>editBookEntry(item,books,openModal,refresh,notify);
    }
    for (const book of books.filter(b=>b.study_mode==='recognition' && e.contexts.some(c=>item.scopes[c.id]===b.id))) {
      const btn = document.createElement('button');
      btn.className = 'text-btn accent';
      btn.textContent = `编辑认读例句 · ${book.title}`;
      btn.onclick = ()=>recognitionEditor(item,book,openModal,refresh,notify);
      slot.append(btn);
    }
  }
  function display(i, explicit) {
    buttons.forEach((btn,k)=>btn.setAttribute('aria-current', String(i===k)));
    select(items[i].entry.sense_uid);
    reader.innerHTML = '<button class="text-btn accent index-return" type="button">‹ 返回索引</button><article class="lex-sheet"></article>';
    reader.querySelector('.index-return').onclick = ()=>{
      grid.classList.remove('reading');
      buttons[i].focus();
      sound.stopSpeech();
      sound.bufferReadings();
    };
    grid.classList.toggle('reading',explicit);
    mountEntry(reader.querySelector('article'),items[i],books,sound,{actions});
    if (explicit && matchMedia('(max-width:900px)').matches) reader.querySelector('.index-return').focus({preventScroll:true});
  }
  buttons.forEach((btn,i)=>btn.onclick=()=>display(i,true));
  if (!items.length) {grid.classList.remove('reading');reader.textContent='请换个关键词或调整词书筛选。';return;}
  const i = items.findIndex(item=>item.entry.sense_uid===active);
  display(Math.max(i,0),i>=0 && grid.classList.contains('reading'));
}
