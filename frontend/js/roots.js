import { api } from './api.js';
import { esc } from './catalog.js';

const prefixes = {ad:'向、到',ac:'向、到（ad- 的变体）',af:'向、到（ad- 的变体）',
  con:'共同、合在一起',com:'共同、合在一起',dis:'分开、相反',ex:'向外',re:'回、再',
  inter:'在……之间',pre:'在前',mis:'错误地',un:'否定',sub:'在下、代替',bi:'二、双',micro:'微小',
  de:'向下、离开、去除',pro:'向前、代替、支持',per:'穿过、彻底',trans:'跨越、转变',
  ob:'朝向、相对、阻挡',ab:'离开、远离',in:'进入、在内；也可表示否定',im:'进入或否定（in- 的变体）',
  il:'进入或否定（in- 的变体）',ir:'进入或否定（in- 的变体）',super:'在上、超过',anti:'反对、抵抗',
  auto:'自身、自动',tele:'远、远距离',post:'在后',contra:'相反、对抗',circum:'环绕',
  intra:'在内部',extra:'在外、超出',co:'共同',syn:'共同、一起',hyper:'超过、过度',hypo:'在下、不足'};
const suffixes = {tion:'动作或结果',ion:'动作或结果',ation:'过程或结果',ity:'性质、状态',
  able:'能……的',ible:'能……的',er:'人或工具',al:'与……有关的',ic:'与……有关的',ly:'常构成副词',ness:'性质、状态',
  ive:'有……倾向或作用的',ous:'具有……性质的',ate:'使……、成为；也可构成名词或形容词',ment:'动作、结果或状态',
  ent:'做……的人；具有……性质的',ant:'做……的人或物；具有……性质的',ence:'性质或状态',ance:'动作或状态',
  or:'人或工具',ist:'从事者、信奉者',ism:'学说、制度或行为',ize:'使成为、使……化',ify:'使成为',
  sion:'动作或结果',ure:'动作或结果',ary:'与……有关的；人或场所',logy:'学科、研究'};
function splitWord(text) {
  if (!text.includes(' + ')) return esc(text);
  return text.split(' + ').map((part,i,all)=>{
    const hint = i===0 ? prefixes[part] : i===all.length-1 ? suffixes[part] : '';
    return typeof hint==='string' && hint ? `<abbr title="${esc(hint)}">${esc(part)}</abbr>` : esc(part);
  }).join(' + ');
}

const branch = r => r.branch==='greek' ? '古希腊' : '拉丁';
const link = (id,label) => `<button type="button" class="root-link" data-root-id="${esc(id)}">${esc(label)}</button>`;
const word = m => `<button type="button" class="root-learned" data-related="${esc(m.sense_uid)}">${esc(m.headword)}</button>`;
const label = r => r.core_meaning ? `${r.display_lemma}（${r.core_meaning}）` : r.display_lemma;
const shortPos = {noun:'n.',verb:'v.',adjective:'adj.',adverb:'adv.',preposition:'prep.',conjunction:'conj.',pronoun:'pron.'};
function senseLabel(c) {
  const pos = (c.pos || '').split('/').map(p=>Object.hasOwn(shortPos,p) ? shortPos[p] : p).join('/');
  return [c.cefr_level==='?' ? '' : c.cefr_level, pos].filter(Boolean).join(' ');
}

export function cognateLinks(data) {
  const groups = new Map();
  for (const c of data?.cognates || []) {
    const key = JSON.stringify([c.lang,c.word]);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(c);
  }
  return [...groups.values()].map(rows=>{
    const {lang,word} = rows[0];
    const name = `${lang==='en' ? '英' : lang==='de' ? '德' : lang} ${word}`;
    const targets = [...new Map(rows.filter(c=>c.sense_uid).map(c=>[c.sense_uid,c])).values()]
      .sort((a,b)=>senseLabel(a).localeCompare(senseLabel(b),'en') || a.sense_uid.localeCompare(b.sense_uid));
    const labels = targets.map(senseLabel);
    const buttons = targets.map((c,i)=>{
      let text = labels[i];
      if (!text || labels.indexOf(text)!==labels.lastIndexOf(text)) text = `${text || '义项'} ${i+1}`;
      const label = rows.length===1 ? name : `${name} ${text}`;
      return `<button type="button" class="root-link" data-related="${esc(c.sense_uid)}" data-lang="${esc(lang)}" aria-label="查看词卡：${esc(label)}">${esc(rows.length===1 ? name : text)}</button>`;
    });
    const heading = rows.length===1 && buttons.length ? buttons[0] : `<b>${esc(name)}</b>${buttons.length ? `　${buttons.join('　')}` : ''}`;
    // Old book slices can contain editorial diagnostics or incompatible per-sense notes.
    const notes = new Set(rows.map(c=>c.note_zh).filter(n=>n && !/根键|路径标|词根抽取|词典互列|互列为对应同源词|互列同源词|词典均互注/.test(n)));
    const note = notes.size===1 ? [...notes][0] : '';
    return `<span class="cognate-group">${heading}${note ? `　${esc(note)}` : ''}</span>`;
  }).join('');
}

export function rootLinks(data, expand, usages=[]) {
  if (!data) return '';
  const roots = data.roots || [];
  const group = items => {
    const tags = items.map(r=>{
      const scope = usages.flatMap((u,i)=>r.usage_ids?.includes(u.id) ? [i+1] : []);
      const which = scope.length && scope.length<usages.length ? ` · 用法 ${scope.join('、')}` : '';
      return link(r.root_id, `${branch(r)} ${label(r)}${which}`);
    });
    const parts = [...new Set(items.map(r=>r.breakdown).filter(Boolean))].map(splitWord);
    const notes = [...new Set(items.flatMap(r=>[r.bridge,r.relation_note]).filter(Boolean))].map(esc);
    return [...tags, ...parts].join('　') + (notes.length ? `<details ${expand?'open':''}><summary>语义桥</summary>${notes.join(' ')}</details>` : '');
  };
  const main = group(roots.filter(r=>r.display_tier==='primary'));
  const distant = group(roots.filter(r=>r.display_tier==='distant'));
  const friends = (data.false_friends || []).map(f=>link(f.root_id,`易混假亲戚：${label(f)}`));
  const known = (data.learned_members || []).map(word);
  const rows = [main, known.length ? `已学同根词　${known.join('　')}` : '',
    distant ? `<details ${expand?'open':''}><summary>远亲 / 冷知识</summary>${distant}</details>` : '', ...friends].filter(Boolean);
  return rows.length ? `<div class="root-notes">${rows.map(s=>`<div>${s}</div>`).join('')}</div>` : '';
}

const progress = {mastered:'已掌握',learning:'学习中',unseen:'未学'};
function memberRow(senses) {
  const first = senses[0], multiple = senses.length>1;
  const sameStatus = senses.every(m=>m.status===first.status);
  const samePos = senses.every(m=>m.pos===first.pos);
  const state = sameStatus ? first.status : 'learning';
  const meta = m=>[m.pos,progress[m.status]].filter(Boolean).map(esc).join(' · ');
  const parts = m=>[m.breakdown && splitWord(m.breakdown),esc(m.relation_note)].filter(Boolean).join('　');
  const shared = senses.every(m=>m.breakdown===first.breakdown && m.relation_note===first.relation_note) ? parts(first) : '';
  const caption = samePos && sameStatus ? meta(first) : '';
  const term = `<div class="root-term"><button class="root-learned" type="button" data-related="${esc(first.sense_uid)}">${esc(first.headword)}</button>
    ${caption?`<div class="root-meta">${caption}</div>`:''}</div>`;
  const readings = senses.map((m,i)=>`<button type="button" class="root-sense" data-related="${esc(m.sense_uid)}"
      aria-label="查看词卡：${esc(m.headword)} · ${esc(m.gloss_zh)}">
      ${multiple?`<span class="root-meta">${i+1}.${caption?'':' '+meta(m)}</span>`:''}${esc(m.gloss_zh)}
      ${!shared && parts(m)?`<span class="root-parts">${parts(m)}</span>`:''}</button>`).join('');
  return `<div class="root-member ${state}">${term}<div>${readings}${shared?`<div class="root-parts">${shared}</div>`:''}</div></div>`;
}

function family(root,lang,canPractice) {
  // Group spelling only for layout. Each definition retains its own card and progress.
  const words = new Map(), groups = new Map(), other = [];
  for (const m of root.members) {
    const key = m.headword.toLowerCase();
    if (!words.has(key)) words.set(key,[]);
    words.get(key).push(m);
  }
  for (const senses of words.values()) {
    const primary = senses.find(m=>m.display_tier==='primary');
    if (!primary) { other.push(senses); continue; }
    const key = root.size>=12 ? primary.branch_group : '';
    if (!groups.has(key)) groups.set(key,[]);
    groups.get(key).push(senses);
  }
  const relatives = root.related.map(r=>link(r.root_id,`${r.parent?'上级词干':'分支'} · ${label(r)}`));
  const friends = root.false_friends.map(f=>`<div class="root-member"><div class="root-term">${f.target ? word(f.target) : ''} ${f.target_root_id ? link(f.target_root_id, f.display_lemma) : ''}</div><div>${esc(f.note_zh)}</div></div>`);
  return `<article class="root-family-detail lex-sheet" data-family-lang="${esc(lang)}">
    <div class="folio-run"><span>${branch(root)} · ${root.pending_activation?'待激活':root.status==='registry'?'仅建档':'已激活'}</span>
      <div>已学 ${root.learned} / ${root.size} 词${canPractice && root.size?`<button type="button" class="text-btn" data-practice-root="${esc(root.root_id)}">练习本族词 →</button>`:''}</div></div>
    <div class="lex-head"><h2>${esc(root.display_lemma)}</h2><span>${esc(root.core_meaning)}</span></div>
    <div class="root-stems">${root.allomorphs.map(esc).join('　')}</div>${relatives.join('　')}
    ${root.size?'':'<p class="book-note">已安装的词书中暂无该族成员。</p>'}
    <div class="root-branches">${[...groups].map(([name,items])=>
      `<section>${name?`<h3>${esc(name)}</h3>`:''}${items.map(memberRow).join('')}</section>`).join('')}</div>
    ${other.length?`<details><summary>远亲 / 冷知识 · ${other.length}</summary>${other.map(memberRow).join('')}</details>`:''}
    ${friends.length?`<section class="root-false-friends"><h3>假亲戚</h3>${friends.join('')}</section>`:''}
  </article>`;
}

// Keep study and practice mounted behind the same full family reader.
export function bindRootLinks(openModal, currentLang, notify, practice) {
  let request = 0;
  document.addEventListener('click', async event=>{
    const start = event.target.closest('[data-practice-root]');
    if (start) {
      start.closest('dialog')?.close();
      practice(start.dataset.practiceRoot);
      return;
    }
    const button = event.target.closest('[data-root-id]');
    if (!button) return;
    const lang = button.closest('[data-family-lang]')?.dataset.familyLang || button.closest('.lex-sheet')?.dataset.lang || currentLang();
    const mine = ++request;
    try {
      const root = await api.rootFamily(button.dataset.rootId, lang);
      if (mine!==request || !button.isConnected) return;
      const canPractice = lang===currentLang() && ['roots','library'].includes(document.body.dataset.view);
      openModal('词根族谱',family(root,lang,canPractice),body=>{body.closest('dialog').scrollTop=0;});
    } catch(err) { if (button.isConnected) notify(err.message); }
  });
}

export async function rootBrowser(vp, lang, back) {
  vp.innerHTML = `<div class="page-wrap folio-library root-page"><section class="dictionary">
    <div class="root-toolbar">
      <button class="text-btn" id="root-back">← 词库</button><h2>词根族谱</h2>
      <input class="input" id="root-search" type="search" aria-label="搜索词根" placeholder="词根、变体、本义或成员">
      <button class="text-btn" id="root-toggle" aria-controls="root-filters" aria-expanded="false">筛选 ▾</button>
      <div id="root-filters">
      <select class="inline-select" id="root-branch" aria-label="语系"><option value="">全部语系</option><option value="latin">拉丁</option><option value="greek">古希腊</option></select>
      <select class="inline-select" id="root-progress" aria-label="学习进度"><option value="">全部进度</option><option value="unseen">未学</option><option value="learning">学习中</option><option value="complete">全部已学</option></select>
      <select class="inline-select" id="root-size" aria-label="词族规模"><option value="">全部规模</option><option value="large">12 词及以上</option><option value="small">不足 12 词</option></select>
      <select class="inline-select" id="root-status" aria-label="建档状态"><option value="">全部状态</option><option value="active">已激活</option><option value="registry">仅建档</option><option value="pending">待激活</option></select>
    </div></div>
    <div class="folio-grid"><section class="folio-index"><div class="folio-range" aria-live="polite"></div>
      <div id="root-list"></div><button id="root-more" class="text-btn" hidden>继续加载</button></section>
      <nav class="root-branch-index" aria-label="词干目录" hidden>
        <div class="folio-range">词干目录<button class="text-btn" type="button" data-root-top>回页首 ↑</button></div>
        <div class="root-branch-list"></div>
      </nav>
      <div id="root-reader" aria-label="词根族谱正文"></div></div>
    <small class="book-note">进度按已安装词书中的不同词头统计。词源与许可见相应词书的来源说明。</small>
  </section></div>`;
  const page = vp.querySelector('.root-page'), list = page.querySelector('#root-list');
  const reader = page.querySelector('#root-reader'), more = page.querySelector('#root-more');
  const branchPanel = page.querySelector('.root-branch-index'), branchNav = branchPanel.querySelector('.root-branch-list');
  branchPanel.querySelector('[data-root-top]').onclick=()=>{reader.scrollTop=0;};
  page.querySelector('#root-back').onclick = back;
  let request=0, selection=0;
  async function select(btn) {
    const mine = ++selection;
    list.querySelector('[aria-current]')?.removeAttribute('aria-current');
    btn.setAttribute('aria-current','true');
    try {
      const root = await api.rootFamily(btn.dataset.family,lang);
      if (mine!==selection || !btn.isConnected) return;
      reader.innerHTML = family(root,lang,true);
      reader.scrollTop=0;
      bindBranchNavigation();
    } catch(err) {
      if (mine===selection) {reader.textContent=err.message;bindBranchNavigation();}
    }
  }
  function bindBranchNavigation() {
    // Count displayed rows once, including a separate destination for folded relatives.
    const headings=[...reader.querySelectorAll('.root-branches h3')];
    branchPanel.hidden=headings.length<2;
    branchNav.replaceChildren();
    branchNav.scrollTop=0;
    reader.onscroll=null;
    if (branchPanel.hidden) return;
    const distant=reader.querySelector('.root-family-detail > details');
    if (distant) headings.push(distant.querySelector('summary'));
    const buttons=headings.map((heading,i)=>{
      const button=document.createElement('button');
      button.type='button';
      button.className='root-branch-row';
      const count=heading.parentElement.querySelectorAll('.root-member').length;
      const isDistant=heading.parentElement===distant;
      button.innerHTML=`<span>${isDistant?'远亲':esc(heading.textContent)}</span><small>${count} 词</small>`;
      button.onclick=()=>{
        if (isDistant) distant.open=true;
        reader.scrollTop=heading.offsetTop-10;
        highlight(i);
      };
      branchNav.append(button);
      return button;
    });
    let active=-1;
    function highlight(i) {
      if (active===i) return;
      buttons[active]?.removeAttribute('aria-current');
      buttons[i].setAttribute('aria-current','true');
      active=i;
    }
    function syncBranch() {
      const bottom=reader.scrollHeight-reader.clientHeight-reader.scrollTop<2;
      const last=headings.length-1-Number(!!distant && !distant.open);
      let index=last;
      if (!bottom || !reader.scrollTop) {
        while (index>0 && headings[index].offsetTop>reader.scrollTop+20) index--;
      }
      highlight(index);
    }
    reader.onscroll=syncBranch;
    if (distant) distant.ontoggle=syncBranch;
    highlight(0);
  }
  async function load(offset=0) {
    const mine=++request;
    more.hidden=true;
    if (!offset) { selection++; reader.replaceChildren(); bindBranchNavigation(); list.replaceChildren(); }
    const params = {lang,offset,q:page.querySelector('input').value,installed_only:true};
    page.querySelectorAll('select').forEach(s=>params[s.id.slice(5)]=s.value);
    try {
      const data=await api.roots(params);
      if (mine!==request || !page.isConnected) return;
      page.querySelector('.folio-range').innerHTML=`${Number(data.total)} 个词根<span>已学 / 总数</span>`;
      list.insertAdjacentHTML('beforeend',data.items.map(r=>`<button type="button" class="index-select root-index-row" data-family="${esc(r.root_id)}">
        <strong class="entry-hw">${esc(r.display_lemma)}</strong><span>${r.learned} / ${r.size}</span>
        <span class="entry-gloss">${esc(r.core_meaning || branch(r))} · ${r.pending_activation?'待激活':r.status==='registry'?'仅建档':branch(r)}</span></button>`).join(''));
      if (!data.total) {
        list.textContent='暂无匹配的词根。';
        if (!params.q && !params.branch && !params.progress && !params.status && !params.size) {
          reader.innerHTML='<p class="book-note">导入含词根资料的英语词书后，即可查看词根族谱。</p>';
        }
      }
      more.hidden=list.children.length>=data.total;
      if (!offset && list.firstElementChild) await select(list.firstElementChild);
    } catch(err) { if (mine===request) list.textContent=err.message; }
  }
  list.onclick=e=>{const btn=e.target.closest('[data-family]'); if (btn) select(btn);};
  more.onclick=()=>load(list.children.length);
  page.querySelector('input').oninput=()=>load();
  const toolbar = page.querySelector('.root-toolbar'), toggle = page.querySelector('#root-toggle');
  const close = ()=>toggle.setAttribute('aria-expanded','false');
  toggle.onclick=()=>toggle.setAttribute('aria-expanded',String(toggle.getAttribute('aria-expanded')!=='true'));
  toolbar.onfocusout=e=>{if (!toolbar.contains(e.relatedTarget)) close();};
  toolbar.onkeydown=e=>{if (e.key==='Escape') {close();toggle.focus();}};
  page.querySelector('#root-search').onfocus=close;
  page.querySelectorAll('select').forEach(s=>s.onchange=()=>{
    const n=[...page.querySelectorAll('select')].filter(s=>s.value).length;
    toggle.textContent=`筛选${n?' · '+n:''} ▾`;
    load();
  });
  await load();
}
