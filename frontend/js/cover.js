import { esc } from './catalog.js';
import { openBiography } from './biography.js';

const prints = new Map([
  ['马克思', 'marx'], ['恩格斯', 'engels'], ['列宁', 'lenin'],
  ['斯大林', 'stalin'], ['毛泽东', 'mao'], ['马克思、恩格斯', 'marx-engels'],
]);
const quoteGroups = new Map([['all', '全部语录'], ['revolutionary', '革命语录'], ['sla', '科学学法与教育批判']]);
const number = n => n.toLocaleString('zh-CN');

function bookTitles(books) {
  if (!books.length) return '<h1 class="named">未选词书</h1>';
  const shown = books.slice(0, 2);
  const length = shown.reduce((n, book) => n + book.title.length, 0);
  const style = length > 10 ? 'named lengthy' : length > 4 || shown.some(b => /\p{Script=Han}/u.test(b.title)) ? 'named' : '';
  const titles = shown.map(({title, level}) => {
    const filter = level === '?' ? '未分级' : level;
    const suffix = filter && filter !== title ? `<small>${esc(filter)}</small>` : '';
    return `<span title="${esc(title)}">${esc(title)}${suffix}</span>`;
  });
  return `<h1 class="${style}">${titles.join('<i>/</i>')}
    ${books.length > 2 ? `<button class="text-btn" data-choose-books aria-haspopup="dialog">另 ${books.length - 2} 本</button>` : ''}</h1>`;
}

// These are remaining slots, not the configured targets or all due cards.
export function planBreakdown(s) {
  const due = s.due_words + s.due_forms;
  const pending = due - s.deferred_reviews;
  const followups = s.pending_corrections || 0;
  const available = pending + s.early_reviews;
  const short = s.daily_review_mode === 'target' ? s.review_remaining - available : 0;
  const notes = [s.ready_stage0 && `待首测 ${s.ready_stage0}`,
    pending && `到期可练 ${pending}`, s.early_reviews && `提前补足 ${s.early_reviews}`,
    s.deferred_reviews && `限额外到期 ${s.deferred_reviews}`, s.in_session_retests && `待复测 ${s.in_session_retests}`,
    s.due_forms && `到期共 ${due} 张，含形态 ${s.due_forms} 张`,
    followups && `待纠错 ${followups}`,
    short > 0 && `可复习的卡片不足，还差 ${short} 张`,
    s.new_available + s.introduced_today < s.daily_new_limit && '当前范围新词不足'];
  const r = s.recognition;
  const recognition = r?.enabled ? `认读 · 待学 ${r.new_available} · 到期 ${r.due_reviews} · 短步长 ${r.short_steps}` : '';
  return {available, followups, notes: notes.filter(Boolean), recognition};
}

function plan(s, mode) {
  const {available, followups, notes, recognition} = planBreakdown(s);
  const limit = s.daily_review_mode === 'due' ? '' : `<i>/</i>${s.daily_review_limit}`;
  return `<section class="daily">
    <div class="cover-row"><h2>今日计划</h2><button id="btn-daily-plan" class="text-btn" aria-haspopup="dialog">调整计划</button></div>
    <div class="plan-stats">
      <div>新学 <span><b>${s.introduced_today}</b><i>/</i>${s.daily_new_limit}</span></div>
      <div>复习 <span><b>${s.reviewed_today}</b>${limit}</span><small>${mode}</small></div>
    </div>
    <details>
      <summary>今日可学新词 ${s.new_available} 个，可复习 ${available} 张卡${followups ? `，待纠错 ${followups} 张` : ''}</summary>
      <div class="plan-detail">${[mode, ...notes].join(' · ')}</div>
    </details>
    ${recognition ? `<div class="plan-note">${recognition}</div>` : ''}
  </section>`;
}

export function coverMarkup(data, language, modes, onboarding = null) {
  const {books, studied} = data.reading;
  const s = data.queue_summary;
  const start = !data.scope_count ? '选择词书' : studied || s.ready_stage0 || s.introduced_today ? '继续学习' : '开始学习';
  const emptyNote = data.total_entries === 0
    ? (onboarding?.state === 'cleared_books'
      ? '<div class="book-note" style="margin-top:6px">当前词书已清空（历史记录保留）。可到「管理词书」重新上架或导入词书。</div>'
      : '<div class="book-note" style="margin-top:6px">当前词库为空。可到「管理词书」上架官方词书或导入 .vbook，也可以从备份恢复进度。</div>')
    : '';
  return `<div id="cover-upgrade-banner" class="cover-banner-slot"></div>
  <div class="frontispiece">
    <section class="volume">
      <div class="cover-row">
        <div class="kicker">${esc(language)} <i>/</i> 训练范围</div>
        <button class="text-btn" data-choose-books aria-haspopup="dialog">${books.length ? `已选 ${books.length} 本` : '选择词书'}</button>
      </div>
      ${bookTitles(books)}
      ${plan(s, modes[s.daily_review_mode])}
      <div class="volume-actions">
        <button id="btn-start-study" class="btn btn-primary">${start}<kbd>Enter ↵</kbd></button>
        <button id="btn-practice" class="text-btn">自由训练</button>
      </div>
      <div class="cover-extras">
        <button id="cover-books" class="text-btn">管理词书</button>
        <button id="btn-go-capture" class="text-btn">录入新词</button>
        <button id="btn-placement" class="text-btn">水平测试与过筛</button>
        ${data.total_entries === 0 ? '<button id="cover-restore" class="text-btn">从旧版恢复进度</button>' : ''}
      </div>
      ${emptyNote}
      <div class="reading-progress">
        <div class="cover-row">已练义项 · 当前范围<span><b>${number(studied)}</b> / ${number(data.scope_count)}</span></div>
        <progress aria-label="当前范围内已练义项" max="${data.scope_count || 1}" value="${studied}"></progress>
        <small>词库共 ${number(data.total_entries)} 项　·　跨书同义项只计一次</small>
      </div>
    </section>
    <section class="leaf" id="epigraph-slot" aria-label="语录"></section>
  </div>
  <footer class="cover-foot"><button class="text-btn" id="cover-profile" title="切换学习档案">${esc(data.profile.name)}</button><span>/　扉页</span>
    <span class="app-version">Engel v${esc(data.version)}</span></footer>`;
}

function quotation(q) {
  const print = q.category === 'revolutionary' && prints.get(q.author);
  const names = q.author.split('、');
  const link = (name, picture) => `<button class="text-btn" data-bio="${esc(name)}" aria-label="阅读${esc(name)}传记" title="阅读${esc(name)}传记" aria-haspopup="dialog">${picture ? '' : esc(name)}</button>`;
  const art = print ? `<div class="engraving">
    <img src="/css/prints/${print}.webp" alt="${esc(q.author)}版画" width="1344" height="672">
    ${names.map(name => link(name, true)).join('')}
  </div>` : '<div class="quote-mark" aria-hidden="true">“</div>';
  const size = q.text.length < 26 ? 'brief' : q.text.length > 65 ? 'dense' : '';
  const text = print && size !== 'dense' ? q.text.split(/(?<=[，、；。？！])/u)
    .map(part => part.length <= 10 ? `<span>${esc(part)}</span>` : esc(part)).join('') : esc(q.text);
  const lang = q.translation ? 'en' : 'zh-CN';
  const source = esc(q.source).replace(/(\S+\s+\(\d{4}\)|（\d{4}(?:–\d{4})?）)$/u, '<span>$1</span>');
  return `<blockquote class="${print ? 'illustrated' : 'typeset'} ${size}">
    ${art}
    <p class="quote-text ${q.text.length > 120 ? 'long' : ''}" lang="${lang}">${text}</p>
    ${q.translation ? `<p class="quote-translation">${esc(q.translation)}</p>` : ''}
    <div class="quote-source" lang="${lang}">
      <div class="byline">${print ? names.map(name => link(name, false)).join('、') : esc(q.author)}</div>
      ${source ? `<cite>${source}</cite>` : ''}
    </div>
  </blockquote>`;
}

const quoteAuthors = q => q.author.split(/、| & /u);

function openQuoteDirectory(openModal, quotes, {category, author, current, pinned, onSelect}) {
  openModal('语录目录', `<div class="quote-directory">
    <p>选一条在扉页预览，不改变随机范围或已固定的语录。</p>
    <div class="quote-filters">
      <label>类别 <select class="inline-select" data-quote-group autofocus></select></label>
      <label>作者 <select class="inline-select" data-quote-author></select></label>
    </div>
    <p role="status" data-quote-count></p>
    <ul class="quote-list" aria-label="语录列表"></ul>
  </div>`, (body, close) => {
    const group = body.querySelector('[data-quote-group]');
    const authors = body.querySelector('[data-quote-author]');
    const list = body.querySelector('.quote-list');
    const count = body.querySelector('[data-quote-count]');
    const inGroup = () => group.value === 'all' ? quotes : quotes.filter(q => q.category === group.value);
    for (const [value, label] of quoteGroups) {
      if (value === 'all' || quotes.some(q => q.category === value)) group.add(new Option(label, value));
    }
    group.value = category;

    function renderList() {
      const items = inGroup().filter(q => !authors.value || quoteAuthors(q).includes(authors.value));
      count.textContent = items.length ? `${items.length} 条` : '没有符合条件的语录';
      list.replaceChildren(...items.map(q => {
        const row = document.createElement('li');
        row.innerHTML = `<button type="button" ${q.id === current ? 'aria-current="true"' : ''}>
          <span class="quote-list-byline">${esc(q.author)}${q.id === current ? ' · 当前展示' : ''}${q.id === pinned ? ' · 已固定' : ''}</span>
          <span class="quote-list-text" lang="${q.translation ? 'en' : 'zh-CN'}">${esc(q.text)}</span>
          ${q.translation ? `<span class="quote-list-detail">${esc(q.translation)}</span>` : ''}
          ${q.source ? `<cite class="quote-list-detail">${esc(q.source)}</cite>` : ''}
        </button>`;
        row.firstElementChild.onclick = () => { close(); onSelect(q); };
        return row;
      }));
      list.scrollTop = 0;
    }

    function updateAuthors(preferred) {
      const names = [...new Set(inGroup().flatMap(quoteAuthors))].sort((a, b) => a.localeCompare(b, 'zh-CN'));
      authors.replaceChildren(new Option('全部作者', ''), ...names.map(name => new Option(name, name)));
      authors.value = names.includes(preferred) ? preferred : '';
      renderList();
    }
    group.onchange = () => updateAuthors(authors.value);
    authors.onchange = renderList;
    updateAuthors(author);
  });
}

function drawQuote(items, excludeId) {
  const others = items.filter(q => q.id !== excludeId);
  const pool = others.length ? others : items;
  return pool[Math.floor(Math.random() * pool.length)];
}

export function bindEpigraph(slot, data, {openModal, savePreferences, onError, isCurrent}) {
  const quotes = data.quotes;
  const lists = new Map([['all', quotes]]);
  for (const category of data.quote_categories) lists.set(category, quotes.filter(q => q.category === category));
  // Browsing one author is temporary; the three general settings remain persistent.
  for (const name of prints.keys()) {
    const works = quotes.filter(q => q.category === 'revolutionary' && (q.author === name || quoteAuthors(q).includes(name)));
    if (works.length) lists.set(name, works);
  }
  let category = data.settings_summary.quote_category;
  let selection = lists.has(category) ? category : 'all';
  let pinned = quotes.find(q => q.id === data.settings_summary.pinned_quote_id);
  let current = data.quote;
  let saving = false;
  slot.innerHTML = `<div data-quote-display aria-live="polite"></div>
    <div class="quote-footer">
      <select id="quote-category" aria-label="随机语录范围" class="inline-select"></select>
      <div class="quote-actions">
        <button type="button" id="btn-quote-directory" class="text-btn" aria-haspopup="dialog">语录目录</button>
        <button type="button" id="btn-return-quote" class="text-btn" hidden>返回固定语录</button>
        <button type="button" id="btn-pin-quote" class="text-btn"></button>
        <button type="button" id="btn-next-quote" class="text-btn">换一条　→</button>
      </div>
    </div>`;
  const display = slot.querySelector('[data-quote-display]');
  const select = slot.querySelector('#quote-category');
  const next = slot.querySelector('#btn-next-quote');
  const directory = slot.querySelector('#btn-quote-directory');
  const pin = slot.querySelector('#btn-pin-quote');
  const back = slot.querySelector('#btn-return-quote');
  for (const value of lists.keys()) {
    const label = quoteGroups.get(value) || (value === '马克思、恩格斯' ? '马恩合署' : value);
    select.add(new Option(label, value));
  }

  function syncControls() {
    const fixed = current.id === pinned?.id;
    pin.textContent = fixed ? '取消固定' : pinned ? '改为固定这条' : '固定在扉页';
    back.hidden = !pinned || fixed;
    select.value = selection;
    select.disabled = pin.disabled = directory.disabled = back.disabled = saving;
    next.disabled = saving || !!pinned || !lists.get(selection).some(q => q.id !== current.id);
    next.title = pinned ? '取消固定后可随机换条' : '';
  }

  function showQuote(q) {
    current = q;
    display.innerHTML = quotation(current);
    display.querySelectorAll('[data-bio]').forEach(b => { b.onclick = () => openBiography(b.dataset.bio); });
    const image = display.querySelector('img');
    if (image) image.onerror = () => image.parentElement.hidden = true;
    syncControls();
  }

  const active = () => slot.isConnected && isCurrent();
  const draw = () => showQuote(drawQuote(lists.get(selection), current.id));
  async function save(patch, update, focus) {
    const hadFocus = document.activeElement === focus;
    saving = true;
    syncControls();
    try {
      const saved = await savePreferences(patch);
      if (active()) update(saved);
    } catch (error) {
      if (active()) onError(error.message);
    } finally {
      saving = false;
      if (active()) {
        syncControls();
        if (hadFocus && document.activeElement === document.body) focus.focus({preventScroll:true});
      }
    }
  }

  const choose = value => {
    selection = value;
    if (pinned) syncControls();
    else draw();
  };
  select.onchange = () => {
    const chosen = select.value;
    if (!quoteGroups.has(chosen) || chosen === category) choose(chosen);
    else save({quote_category:chosen}, saved => { category = saved.quote_category; choose(chosen); }, select);
  };
  directory.onclick = () => openQuoteDirectory(openModal, quotes, {
    category: quoteGroups.has(selection) ? selection : 'revolutionary',
    author: quoteGroups.has(selection) ? '' : selection,
    current: current.id,
    pinned: pinned?.id,
    onSelect: q => { if (active()) showQuote(q); },
  });
  pin.onclick = () => {
    const id = current.id === pinned?.id ? null : current.id;
    save({pinned_quote_id:id}, saved => {
      pinned = quotes.find(q => q.id === saved.pinned_quote_id);
      if (!pinned) draw();
    }, pin);
  };
  back.onclick = () => { showQuote(pinned); pin.focus({preventScroll:true}); };
  next.onclick = draw;
  showQuote(current);
}
