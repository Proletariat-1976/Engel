import { api } from './api.js';
import { sound } from './audio.js';
import { esc } from './catalog.js';
import { formHint } from './lexicon.js';
import { answerReady, bindAnswerInput, inComposition } from './answer-input.js';

const modes = {
  placement: '水平测试', screening: '专场过筛', recheck: '旧记忆重检', verify: '跨日复验',
};
const verdicts = {
  exact:'独立答对', assisted:'提示后答对', synonym:'近义重填后答对', typo:'手误后纠正',
  form_slip:'词形需巩固', miss:'未命中', give_up:'已放弃',
};
const languages = {zh:'中文', en:'英语', de:'德语'};
const pct = ratio => `${Number((ratio * 100).toFixed(1))}%`;
const levelOptions = levels => levels.map(l=>`<option value="${esc(l)}">${esc(l)}</option>`).join('');
const bookOptions = books => books.map(b=>`<option value="${esc(b.id)}">${esc(b.title)}</option>`).join('');

function stopAudio() {
  sound.stopSpeech();
  sound.lastSpoken = null;
}

// Each original cloze is still one grading unit, even when it spans several words.
function cloze(item) {
  const total = item.counts.reduce((a,b)=>a+b,0);
  let n = 0;
  const html = item.sentence.split('___').map((part,group)=>{
    if (group >= item.blanks) return esc(part);
    if (item.feedback) return `${esc(part)}<u>${esc(item.feedback.expected.split(' … ')[group] || '___')}</u>`;
    const cls = total === 1 ? 'wide' : 'word-slot';
    const fields = Array.from({length:item.counts[group]},()=>
      `<input class="blank-input ${cls}" data-blank-group="${group}" aria-label="第 ${++n} 空，共 ${total} 空" autocomplete="off" spellcheck="false">`);
    return `${esc(part)}<span class="word-slot-group">${fields.join('')}</span>`;
  }).join('');
  return {total,html};
}

function moveSlot(e, inputs, i) {
  if (e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return false;
  const el=inputs[i], pos=el.selectionStart;
  if (pos!==el.selectionEnd) return false;
  const forward=e.key==='ArrowRight' || (e.key===' ' && el.value.trim());
  const back=e.key==='ArrowLeft' || (e.key==='Backspace' && !el.value);
  const dest = forward && pos===el.value.length ? inputs[i+1] : back && pos===0 ? inputs[i-1] : null;
  if (!dest) return false;
  e.preventDefault();
  dest.focus();
  const at=back ? dest.value.length : 0;
  if (e.key===' ') dest.select();
  else dest.setSelectionRange(at,at);
  return true;
}

// This view owns neither a formal study turn nor a cached profile. Re-entering
// always loads the server's authoritative run, including unconfirmed answers.
export function placementView({lang, exit, isCurrent, specialChars, autoSizeInput, insertAtCursor, expandGermanAscii,
  handleGermanAltShortcut, renderSpecialCharBar, showToast}) {
  const root = document.createElement('section');
  root.className = 'study-wrap practice placement';
  document.getElementById('viewport').replaceChildren(root);
  const q = selector => root.querySelector(selector);
  let busy = false;
  const header = (title, actions = '<button class="text-btn" data-home>返回测试首页 →</button>') =>
    `<div class="stage-crumb"><span class="crumb-accent">${esc(languages[lang] || lang)}　/　${esc(title)}</span>
      <div class="stage-crumb-right">${actions}</div></div>`;
  const coverLink = '<button class="text-btn" data-exit>返回扉页 →</button>';
  const errorBox = document.createElement('div');
  errorBox.className = 'placement-error';
  errorBox.setAttribute('role','alert');
  root.onclick = e => {
    if (!isCurrent() || busy) return;
    if (e.target.closest('[data-exit]')) exit();
    if (e.target.closest('[data-home]')) home();
  };
  root.onkeydown = e => {
    if (inComposition(e)) return;
    if (e.repeat && e.key === 'Enter') e.preventDefault();
    if (e.key === 'Escape' && q('[data-pause]')) { e.preventDefault(); q('[data-pause]').click(); }
  };

  async function request(fetchData, render) {
    if (busy || !isCurrent()) return;
    busy = true;
    errorBox.remove();
    const controls = [...root.querySelectorAll('button:enabled,input:enabled,select:enabled')];
    const focus = document.activeElement;
    controls.forEach(el=>el.disabled=true);
    root.setAttribute('aria-busy','true');
    try {
      const data = await fetchData();
      if (isCurrent()) render(data);
    } catch (err) {
      if (!isCurrent()) return;
      errorBox.textContent = err.message;
      const reload = document.createElement('button');
      reload.className = 'text-btn';
      reload.dataset.home = '';
      reload.textContent = '重新读取进度';
      errorBox.append('　', reload);
      root.prepend(errorBox);
      controls.forEach(el=>el.disabled=false);
      if (root.contains(focus)) focus.focus();
    } finally {
      busy = false;
      root.removeAttribute('aria-busy');
    }
  }

  function confirmDelete(row) {
    if (row.changes && !row.undone && row.can_undo !== false) {
      return confirm('删除这条测试记录？已调整的学习进度会保留，但删除后将无法再撤销该场排期。');
    }
    if (row.status !== 'done') {
      return confirm('删除这条未完成的测试记录？已确认的过筛排期不受影响。');
    }
    return confirm('删除这条历史测试记录？不会影响学习进度。');
  }

  function action(name, options = {}) {
    if (!busy && isCurrent()) stopAudio();
    return request(async () => {
      const result = await api.placementAction({lang, action:name, ...options});
      if ((name === 'pause' || name === 'delete') && isCurrent()) return api.placementOverview(lang);
      return result;
    }, data => {
      if (name === 'pause') { setup(data); showToast('已暂停，可从历史记录续测'); return; }
      if (name === 'delete') { setup(data); showToast('已删除测试记录'); return; }
      if (data.status === 'done') report(data);
      else question(data);
      const notice = {apply:'已应用所选方案', collect:'已归入并启用过筛补漏词本，取消该册分级筛选', undo:'已处理排期撤销'}[name];
      if (notice) showToast(notice);
    });
  }

  function home() {
    if (busy || !isCurrent()) return;
    stopAudio();
    root.innerHTML = header('水平测试与过筛',coverLink) + '<p role="status">读取词书与复验进度…</p>';
    request(()=>api.placementOverview(lang),setup);
  }

  function setup(data) {
    const {levels, books, active, history, verify_count, due_count, long_count, new_count} = data;
    const locked = active?.status === 'active';
    const choices = [
      ['placement','推荐学习起点。只出报告，是否调整进度由你决定。'],
      ['screening','跳过会的词，换句复验；把薄弱词集中补学。'],
      ['recheck','抽查尚未到期的长期记忆，不重置整本词书。'],
    ];
    const records = history.filter(row=>!locked || row.id!==active.id);
    root.innerHTML = `${header('水平测试与过筛',coverLink)}
      <h2>从哪里开始？</h2>
      <div class="book-note">新词 ${new_count}　·　已到期 ${due_count}　·　未到期长期记忆 ${long_count}　·　到期复验 ${verify_count}</div>
      ${locked ? `<div class="placement-row"><strong>进行中 · ${esc(modes[active.mode])}　${active.count} / ${active.limit}</strong>
        <div class="stage-footer-left"><button class="text-btn" data-pause>暂停本场，另开一场</button>
        <button class="btn btn-primary" data-resume="${esc(active.id)}">继续作答</button></div></div>` : ''}
      ${verify_count ? `<div class="placement-row"><span>有 ${verify_count} 个过筛词到期，换个语境再试一次。</span>
        <button class="btn btn-sm" data-verify ${locked?'disabled':''}>开始复验 · 最多 30 词</button></div>` : ''}
      ${!locked ? `<form id="placement-form">
        <fieldset><legend>选择方式</legend><div class="practice-modes">
          ${choices.map(([key,desc],i)=>`<label><input type="radio" name="mode" value="${key}" ${i===0?'checked':''}>
            <span>${modes[key]}<small>${desc}</small></span></label>`).join('')}
        </div></fieldset>
        <div class="practice-choices" data-options></div>
        <div class="placement-book-scope" data-book-scope hidden></div>
        <div class="stage-footer"><div class="book-note" role="status" data-note></div>
          <button type="submit" class="btn btn-primary">开始</button></div>
      </form>` : '<div class="book-note">暂停当前进度后，可开始其他测试或恢复更早的场次。</div>'}
      <section class="placement-history"><h3>续测与历史报告</h3>
        ${records.map(row=>`<div class="placement-row"><span>${esc(modes[row.mode])}　${row.count} 题　<small>${esc(new Date(row.created_at).toLocaleString('zh-CN'))}</small></span>
          <div class="placement-row-actions">
            <button class="text-btn accent" data-resume="${esc(row.id)}" ${locked && row.status!=='done'?'disabled':''}>${row.status==='done'?'查看报告':'继续作答'} →</button>
            <button class="text-btn placement-delete" data-delete="${esc(row.id)}">删除</button>
          </div></div>`).join('') || '<div class="book-note">还没有其他测试记录。</div>'}
      </section>`;
    root.querySelectorAll('[data-resume]').forEach(b=>b.onclick=()=>action('resume',{run_id:b.dataset.resume}));
    root.querySelectorAll('[data-delete]').forEach(b=>b.onclick=()=>{
      const row = records.find(item=>item.id===b.dataset.delete);
      if (row && confirmDelete(row)) action('delete',{run_id:row.id});
    });
    if (locked) {
      q('[data-pause]').onclick=()=>action('pause',{run_id:active.id});
      q('[data-resume]').focus();
      return;
    }
    if (verify_count) q('[data-verify]').onclick=()=>action('start',{mode:'verify',limit:30,cue:'bridge'});
    const form = q('#placement-form');
    const button = q('[type=submit]');
    const bookScope = q('[data-book-scope]');
    const defaultNote = test => (test?'每 6 题调整难度，可提前结算。':'确认每题后更新实测卡排期，首次更新前自动备份。') + ' 不占每日新词额度。缺少所选释义时用桥接语。';
    let selectedBookIds = new Set(books.map(b => b.id));
    function syncBookScope(test, unavailable) {
      if (!test || !books.length) {
        bookScope.hidden = true;
        button.disabled = unavailable;
        return;
      }
      bookScope.hidden = false;
      const countEl = bookScope.querySelector('[data-book-count]');
      if (countEl) countEl.textContent = `测试词书范围（已选 ${selectedBookIds.size} / ${books.length} 本）`;
      if (!selectedBookIds.size) {
        button.disabled = true;
        q('[data-note]').textContent = '请至少选择一本词书';
      } else {
        button.disabled = unavailable;
        q('[data-note]').textContent = unavailable ? '没有可测级别，请先导入带普通例句的主动默写词书。' : defaultNote(true);
      }
    }
    function renderBookScope() {
      if (!books.length) { bookScope.innerHTML = ''; return; }
      bookScope.innerHTML = `<div class="placement-book-head">
          <span class="book-note" data-book-count>测试词书范围（已选 ${selectedBookIds.size} / ${books.length} 本）</span>
          <div class="placement-row-actions">
            <button type="button" class="text-btn" data-books-all>全选</button>
            <button type="button" class="text-btn" data-books-clear>清空</button>
          </div>
        </div>
        <div class="placement-book-grid">
          ${books.map(b => `<label class="placement-book-chip">
            <input type="checkbox" name="book_ids" value="${esc(b.id)}" ${selectedBookIds.has(b.id)?'checked':''}>
            <span>${esc(b.title)}</span></label>`).join('')}
        </div>`;
      const update = () => syncBookScope(form.elements.mode.value==='placement', !levels.length);
      bookScope.querySelectorAll('[name=book_ids]').forEach(cb => {
        cb.onchange = () => {
          if (cb.checked) selectedBookIds.add(cb.value);
          else selectedBookIds.delete(cb.value);
          update();
        };
      });
      bookScope.querySelector('[data-books-all]').onclick = () => {
        selectedBookIds = new Set(books.map(b => b.id));
        bookScope.querySelectorAll('[name=book_ids]').forEach(cb => { cb.checked = true; });
        update();
      };
      bookScope.querySelector('[data-books-clear]').onclick = () => {
        selectedBookIds.clear();
        bookScope.querySelectorAll('[name=book_ids]').forEach(cb => { cb.checked = false; });
        update();
      };
    }
    renderBookScope();
    function configure() {
      const mode = form.elements.mode.value;
      const test = mode==='placement', screen = mode==='screening';
      const unavailable = test ? !levels.length : screen ? !new_count : !long_count;
      const levelList = levelOptions(levels);
      const scopes = test ? `<label>起始级别<select class="select" name="level"><option value="">自动 · 中间级别</option>${levelList}</select></label>` :
        screen ? `<label>过筛范围<select class="select" name="scope"><option value="">全部可用新词</option>
          <optgroup label="按级别">${levelList}</optgroup><optgroup label="按词书">${bookOptions(books)}</optgroup></select></label>` : '';
      q('[data-options]').innerHTML = `${scopes}
        <label>题面释义<select class="select" name="cue">
          <option value="bridge">桥接语（${lang==='de'?'英语':'中文'}）</option>
          <option value="target">${esc(languages[lang] || lang)}优先</option>
          ${lang==='de'?'<option value="zh">中文优先</option>':''}
        </select></label>
        <label>题数（${test?30:1}–120）<input class="input" name="limit" type="number" required min="${test?30:1}" max="120" value="${test?36:30}"></label>`;
      button.textContent = `开始${modes[mode]}`;
      q('[data-note]').textContent = unavailable ? (test?'没有可测级别，请先导入带普通例句的主动默写词书。':screen?'暂无可过筛的新词。':'暂无符合条件的长期记忆；已到期卡请到训练页复习。') :
        defaultNote(test);
      syncBookScope(test, unavailable);
    }
    form.querySelectorAll('[name=mode]').forEach(radio=>radio.onchange=configure);
    configure();
    form.onsubmit = e => {
      e.preventDefault();
      if (button.disabled) return;
      const fields = form.elements;
      const options = {mode:fields.mode.value, cue:fields.cue.value, limit:fields.limit.valueAsNumber};
      if (fields.level?.value) options.level=fields.level.value;
      if (options.mode==='placement' && books.length && selectedBookIds.size && selectedBookIds.size < books.length) {
        options.book_ids = [...selectedBookIds];
      }
      if (fields.scope?.value) {
        const selected = fields.scope.selectedOptions[0];
        options[selected.parentElement.label==='按词书'?'book_id':'level']=selected.value;
      }
      action('start',options);
    };
  }

  function question(run) {
    const item = run.question;
    const run_id = run.id;
    const feedback = item?.feedback, mustRetype = feedback?.verdict === 'form_slip';
    const controls = `<button class="text-btn" data-pause>暂停 <kbd>Esc</kbd></button>
      <button class="text-btn" data-finish ${feedback?'disabled':''}>提前结算</button>`;
    root.innerHTML = header(`${modes[run.mode]}　·　已完成 ${run.count} / ${run.limit}`,controls) +
      `<progress max="${run.limit}" value="${run.count}" aria-label="本场进度"></progress>`;
    q('[data-pause]').onclick=()=>action('pause',{run_id});
    if (!feedback) q('[data-finish]').onclick=()=>{
      if (confirm(`按已确认的 ${run.count} 题结束本场？当前未完成的题目不计分。`)) action('finish',{run_id});
    };
    if (!item) {
      root.insertAdjacentHTML('beforeend','<p>已无可用题目，请结算本场。</p>');
      return;
    }
    const current = {run_id,question_id:item.id};
    const {total,html:sentence} = cloze(item);
    root.insertAdjacentHTML('beforeend',`<div class="book-note">${esc(item.level)}　·　${esc(languages[item.cue_lang] || item.cue_lang)}释义　·　${total} 空${total>1?'，每空一词 · 空格跳到下一空':''}</div>
      <form id="placement-answer"><div class="cue-header cue-context"><div class="cue-meaning">${item.pos?`<span class="cue-pos">${esc(item.pos)}</span>`:''}${esc(item.gloss)}</div>
        ${formHint(item.tense_hint)}</div>
      <div class="cloze-sentence" lang="${esc(lang)}">${sentence}</div>
      ${feedback ? `<div class="placement-feedback" role="status"><strong>${esc(verdicts[feedback.verdict] || feedback.verdict)} · ${esc(feedback.score)} 分</strong>
        <div>目标答案　${esc(feedback.expected)}</div>
        ${feedback.answers?.length && ['miss','form_slip'].includes(feedback.verdict)?`<div class="book-note">你的输入　${esc(feedback.answers.join(' … '))}</div>`:''}</div>
        <div class="audio-btn-group placement-audio">
          <button type="button" class="audio-btn" data-say-word>词目 <kbd>5</kbd></button>
          <button type="button" class="audio-btn" data-say-line>整句 <kbd>6</kbd></button>
          <button type="button" class="audio-btn" data-say-slow>0.8× 慢放 <kbd>7</kbd></button>
        </div>
        ${mustRetype ? `<div class="placement-retype"><label>照目标答案重敲一次，多空用空格分隔
          <input class="input" data-retype autocomplete="off" spellcheck="false"></label>${renderSpecialCharBar(specialChars)}
          <button type="submit" class="btn btn-sm">检查纠错 <kbd>Enter</kbd></button>
          <button type="button" class="text-btn" data-skip>跳过纠错</button></div>`:''}
        <div class="stage-footer"><button type="button" class="text-btn" data-dispute>我的答案也成立 · 换题</button>
          <button type="button" class="btn btn-primary" id="placement-confirm" ${mustRetype?'disabled':''}>${run.count+1>=run.limit?'确认并结算':'确认并继续'} <kbd>Enter</kbd></button></div>
        <div class="book-note">${run.mode==='placement'?'确认后计入报告，不改动学习进度。':'确认后按作答结果更新实测卡。'}争议题不计分、不改进度。</div>` : `
        ${renderSpecialCharBar(specialChars)}<div class="practice-hint" role="status">${esc(item.message)}</div>
        <div class="stage-footer"><div class="stage-footer-left">
          <button type="button" class="text-btn" data-listen title="听音后答对计辅助命中（0.5 分）">听发音 <kbd>F2</kbd></button>
          <small class="book-note" data-aid>${item.used_audio?'已听音 · 辅助作答':'听音后答对计 0.5 分'}</small>
          <button type="button" class="text-btn" data-give-up hidden>放弃本题</button></div>
          <button type="submit" class="btn btn-primary" title="空着按 Enter 放弃，填写后按 Enter 提交"><span>放弃本题</span> <kbd>Enter</kbd></button></div>`}</form>`);
    const form = q('#placement-answer');
    form.onsubmit = e=>e.preventDefault();
    if (feedback) {
      const parts = feedback.expected.split(' … ');
      const filled = feedback.sentence || item.sentence.replace(/___/g,()=>parts.shift() || '');
      const read = options=>sound.speak(lang,filled,'sentence',options);
      q('[data-say-word]').onclick=()=>sound.speak(lang,feedback.headword || feedback.expected,'word',{force:true});
      q('[data-say-line]').onclick=()=>read({force:true});
      q('[data-say-slow]').onclick=()=>read({force:true,speedOverride:.8});
      form.querySelectorAll('.placement-audio button').forEach(b=>b.onmousedown=e=>e.preventDefault());
      if (sound.autoplay && !sound.muted) sound.scheduleAutoplay(170,()=>{
        if (isCurrent() && form.isConnected) read();
      });
      q('[data-dispute]').onclick=()=>action('dispute',current);
      const next = q('#placement-confirm');
      next.onclick=()=>action('confirm',current);
      if (!mustRetype) { next.focus({preventScroll:true}); return; }
      const finishRetype = () => {
        q('.placement-retype').remove();
        next.disabled=false;
        next.focus();
      };
      q('[data-skip]').onclick=finishRetype;
      const normalize = text => {
        const value = text.replace(/…|\.\.\./g,' ').trim().replace(/\s+/g,' ');
        if (lang==='en') return value.toLowerCase();
        return expandGermanAscii ? expandGermanAscii(value) : value;
      };
      form.onsubmit=e=>{
        e.preventDefault();
        const input=q('[data-retype]');
        if (!input || !answerReady([input],showToast)) return;
        if (normalize(input.value)===normalize(feedback.expected)) finishRetype();
        else { input.focus(); showToast(`请准确敲出：${feedback.expected}`); }
      };
    }
    const inputs = [...form.querySelectorAll('.blank-input,[data-retype]')];
    let active = inputs[0];
    let pendingShort = false;
    const syncLabel = ()=>{
      if (feedback) return;
      pendingShort = false;
      const filled = inputs.some(el=>el.value.trim());
      q('[data-give-up]').hidden = !filled;
      form.querySelector('[type=submit] span').textContent = filled ? '提交' : '放弃本题';
    };
    inputs.forEach((input,i)=>{
      bindAnswerInput(input,lang);
      input.oninput=()=>{autoSizeInput(input); syncLabel();};
      if (!feedback && inputs.length>1) input.onpaste=e=>{
        const words = e.clipboardData?.getData('text').trim().split(/\s+/);
        if (!words || words.length<2 || i===inputs.length-1) return;
        e.preventDefault();
        const fields = inputs.slice(i,i+words.length);
        fields.forEach((el,j)=>{
          el.value = j===fields.length-1 ? words.slice(j).join(' ') : words[j];
          autoSizeInput(el);
        });
        fields.at(-1).focus();
        syncLabel();
      };
      input.onfocus=()=>{
        active.removeAttribute('data-active-blank');
        active=input;
        active.dataset.activeBlank='';
      };
      input.onkeydown=e=>{
        if (inComposition(e)) return;
        if (lang==='de' && handleGermanAltShortcut(e,input)) return;
        if (!feedback && moveSlot(e,inputs,i)) return;
        if (e.key==='Enter' || e.code==='NumpadEnter') {
          e.preventDefault();
          if (!e.repeat) form.requestSubmit();
        } else if (!e.altKey && !e.metaKey && !e.ctrlKey && !e.shiftKey && /^[4-90]$/.test(e.key)) {
          const ch=specialChars['4567890'.indexOf(e.key)];
          if (ch) { e.preventDefault(); insertAtCursor(input,ch); }
        }
      };
    });
    form.querySelectorAll('[data-char]').forEach(b=>{
      b.onmousedown=e=>e.preventDefault();
      b.onclick=()=>insertAtCursor(active,b.dataset.char);
    });
    active.focus({preventScroll:!!feedback});
    if (feedback) return;
    const listen = q('[data-listen]');
    listen.onmousedown=e=>e.preventDefault();
    listen.onclick=async ()=>{
      if (busy || !isCurrent()) return;
      active.focus();
      const played = await sound.speakPlacementCue({lang,...current});
      if (!played || !isCurrent() || !form.isConnected || item.used_audio) return;
      item.used_audio = true;
      q('[data-aid]').textContent='已听音 · 辅助作答';
      try { await api.placementAction({lang,action:'listened',...current}); }
      catch { if (isCurrent() && form.isConnected) showToast('听音记录将在提交时保存'); }
    };
    q('[data-give-up]').onclick=()=>{
      if (answerReady(inputs,showToast,true)) action('answer',{...current,answers:[],give_up:true,used_audio:item.used_audio});
    };
    form.onsubmit=e=>{
      e.preventDefault();
      if (!answerReady(inputs,showToast)) return;
      const words = inputs.map(input=>input.value.trim());
      if (!words.some(Boolean)) return action('answer',{...current,answers:[],give_up:true,used_audio:item.used_audio});
      const groups = Array.from({length:item.blanks},()=>[]);
      inputs.forEach((input,i)=>{if (words[i]) groups[input.dataset.blankGroup].push(words[i]);});
      const answers = groups.map(parts=>parts.join(' '));
      const empty = inputs[words.indexOf('')];
      if (empty && (answers.includes('') || !pendingShort)) {
        empty.focus();
        pendingShort = !answers.includes('');
        if (pendingShort) showToast('还有空未填；若用词更少，再按 Enter 提交');
        return;
      }
      action('answer',{...current,answers,used_audio:item.used_audio});
    };
  }

  function report(run) {
    const run_id = run.id;
    const isPlacement = run.mode==='placement';
    const rows = (run.report || []).filter(r=>isPlacement || r.n), books = run.disable_books || [];
    const table = rows.length ? `<div class="placement-table"><table>
      <thead><tr><th>级别</th><th>有效题</th><th>综合得分率</th><th>词法失分率</th>${isPlacement?'<th>证据</th><th>建议</th>':''}</tr></thead>
      <tbody>${rows.map(r=>`<tr><th>${esc(r.level)}</th><td>${r.n}</td><td>${r.n?pct(r.score):'—'}</td><td>${r.n?pct(r.form_rate):'—'}</td>
        ${isPlacement?`<td>${esc(r.evidence)}</td><td>${esc(r.band)}</td>`:''}</tr>`).join('')}</tbody></table></div>` : '';
    const breakdown = run.count ? `<div class="placement-table"><table aria-label="分级作答明细">
      <thead><tr><th>级别</th><th>独立首答正确</th><th>辅助命中</th><th>近义重填</th><th>手误纠正</th><th>词形失误</th><th>错误 / 放弃</th></tr></thead>
      <tbody>${rows.filter(r=>r.n).map(r=>`<tr><th>${esc(r.level)}</th><td>${r.independent ?? 0}</td><td>${r.assisted ?? 0}</td>
        <td>${r.synonym ?? 0}</td><td>${r.typo ?? 0}</td><td>${r.forms ?? 0}</td><td>${r.miss ?? 0} / ${r.give_up ?? 0}</td></tr>`).join('')}</tbody>
      </table></div>` : '';
    root.innerHTML = `${header(modes[run.mode]+' · 本场报告')}
      <h2>${run.count?'已完成 '+run.count+' 题':'本场暂无有效作答'}</h2>
      <div class="book-note">薄弱词 ${run.weak_count}　·　争议换题 ${run.disputed}　·　跳过 ${run.skipped}　·　排期变更 ${run.changes}</div>
      ${table}${run.count?'':'<p class="book-note">没有足够的可用普通例句或本场已提前结束，请尝试其他范围。</p>'}
      ${breakdown}
      ${run.mode==='placement' && !run.applied && run.count ? `<form id="placement-apply"><strong>按需应用结果</strong>
        <div class="book-note">默认仅保存报告。只修改勾选的项目，应用前自动备份。</div>
        <label><input type="checkbox" name="cards"> 按本场实测结果调整卡片排期（最多 ${run.count} 张）</label>
        ${books.map(b=>`<label><input type="checkbox" name="book" value="${esc(b.id)}"> 停用「${esc(b.title)}」，保留学习进度</label>`).join('')}
        <button class="btn" type="submit" disabled>应用所选方案</button></form>` : ''}
      ${run.weak_count && !run.collected && run.mode!=='placement'?'<div class="book-note">加入后将启用「过筛补漏」词本并取消该册分级筛选；与原词书共享学习进度。</div>':''}
      <div class="stage-footer"><div class="stage-footer-left">
        ${run.applied && run.mode==='placement'?'<span class="book-note">方案已应用</span>':''}
        ${run.collected?'<span class="book-note">已加入过筛补漏</span>':run.weak_count && run.mode!=='placement'?`<button class="btn" data-collect>将 ${run.weak_count} 个薄弱词加入过筛补漏</button>`:''}
        ${run.can_undo?'<button class="text-btn accent" data-undo>撤销本场排期</button>':''}
        <button class="text-btn placement-delete" data-delete="${esc(run_id)}">删除记录</button>
      </div><button class="btn btn-primary" data-home>返回测试首页</button></div>`;
    const form = q('#placement-apply');
    if (form) {
      const button = form.querySelector('button');
      form.onchange=()=>{button.disabled=!form.querySelector(':checked');};
      form.onsubmit=e=>{
        e.preventDefault();
        const book_ids = [...form.querySelectorAll('[name=book]:checked')].map(box=>box.value);
        const apply_cards = form.elements.cards.checked;
        if ((apply_cards || book_ids.length) && confirm(`确认${apply_cards?'调整最多 '+run.count+' 张实测卡的排期':''}${apply_cards && book_ids.length?'，并':''}${book_ids.length?'停用 '+book_ids.length+' 本词书':''}？`)) {
          action('apply',{run_id,book_ids,apply_cards});
        }
      };
    }
    if (q('[data-collect]')) q('[data-collect]').onclick=()=>action('collect',{run_id});
    if (q('[data-undo]')) q('[data-undo]').onclick=()=>{
      if (confirm('仅撤销本场尚未被后续学习或校准更新的卡片排期，不撤销补漏收藏或词书启停。继续？')) action('undo',{run_id});
    };
    if (q('[data-delete]')) q('[data-delete]').onclick=()=>{
      if (confirmDelete(run)) action('delete',{run_id});
    };
    window.scrollTo(0,0);
  }
  home();
}

// Keep destructive operations separate from test results and from saving settings.
export function bindRelearning(panel, lang) {
  panel.open=false;
  panel.innerHTML=`<summary>高级学习数据管理 · ${esc(languages[lang] || lang)}</summary><div></div>`;
  const content=panel.querySelector('div');
  panel.ontoggle=async ()=>{
    if (!panel.open) { content.replaceChildren(); return; }
    const area=document.createElement('div');
    content.replaceChildren(area);
    area.textContent='正在读取可重新学习的词书与级别…';
    try {
      const {books,levels}=await api.placementOverview(lang);
      if (!area.isConnected) return;
      area.innerHTML=`<p class="book-note">重新学习会将所选范围的学习进度重置为新词。共享卡也会重置；保留学习历史和今天已用的新词额度，跳过封存卡。</p>
        <div class="profile-line"><select class="select" aria-label="重新学习范围"><option value="">请选择一本词书或一个级别</option>
        <optgroup label="整册">${bookOptions(books)}</optgroup><optgroup label="整级">${levelOptions(levels)}</optgroup></select>
        <button class="btn btn-sm" disabled>查看影响范围</button></div><div role="status"></div>`;
      const scope=area.querySelector('select'), preview=area.querySelector('button'), status=area.querySelector('[role=status]');
      scope.onchange=()=>{ preview.disabled=!scope.value; status.replaceChildren(); };
      preview.onclick=async ()=>{
        if (!scope.value || preview.disabled) return;
        const selected=scope.selectedOptions[0];
        const params={lang,[selected.parentElement.label==='整册'?'book_id':'level']:selected.value};
        preview.disabled=scope.disabled=true;
        status.textContent='正在核对范围…';
        try {
          const {count,token}=await api.placementReset({...params,token:''});
          if (!area.isConnected) return;
          if (!count || !token) { status.textContent='所选范围暂无需要重置的词卡。'; return; }
          status.innerHTML=`<p>「${esc(selected.textContent)}」将重置 ${count} 张卡（含共享卡）。确认后先备份，再重置排期。</p>
            <button class="btn" type="button">重新学习这 ${count} 张卡</button>`;
          const reset=status.querySelector('button');
          reset.onclick=async ()=>{
            if (!confirm(`最后确认：将「${selected.textContent}」的 ${count} 张卡重置为新词？其他词书中的同一张卡也会受到影响。`)) return;
            reset.disabled=preview.disabled=scope.disabled=true;
            status.textContent='正在备份和重置…';
            try {
              const result=await api.placementReset({...params,token});
              status.textContent=`已将 ${result.count} 张卡重置为新词。`;
              scope.value='';
            } catch (err) { status.textContent=err.message; }
            finally { scope.disabled=false; preview.disabled=!scope.value; }
          };
        } catch (err) {status.textContent=err.message;}
        finally {preview.disabled=scope.disabled=false;}
      };
    } catch (err) {area.textContent=err.message;}
  };
}
