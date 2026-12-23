const languages = [['中文', 'zh-CN'], ['English', 'en'], ['Deutsch', 'de']];
let zoom = 0;

// Only the fixed shell is HTML. All titles, paragraphs and inline runs are text.
const shell = `
  <figure>
    <div class="bio-portrait"><img alt=""></div>
    <figcaption><small></small><span></span></figcaption>
  </figure>
  <section class="bio-reader">
    <div class="bio-tools">
      <div class="bio-langs" role="group" aria-label="传记语言"></div>
      <div class="bio-size">
        <button aria-label="缩小字号" disabled>A−</button>
        <button aria-label="增大字号" disabled>A+</button>
      </div>
      <button class="bio-close" aria-label="关闭传记" title="返回扉页 (Esc)" autofocus>×</button>
    </div>
    <div class="bio-scroll" tabindex="0" role="region" aria-label="传记正文">
      <article>
        <h1 id="bio-title"></h1>
        <div class="bio-dates"></div>
        <div class="bio-prose"></div>
        <div class="bio-end" aria-hidden="true">❦</div>
      </article>
    </div>
    <div class="bio-foot">
      <i class="bio-progress" aria-hidden="true"></i>
      <button aria-label="上一篇传记" disabled>←</button>
      <nav class="bio-switch" aria-label="选择人物"></nav>
      <button aria-label="下一篇传记" disabled>→</button>
    </div>
  </section>`;

function block([tag, ...runs]) {
  const el = document.createElement(tag === 'h2' ? 'h2' : 'p');
  for (const run of runs) {
    if (typeof run === 'string') {
      el.append(run);
    } else if ('i' in run) {
      const italic = document.createElement('i');
      italic.textContent = run.i;
      el.append(italic);
    } else {
      const mask = document.createElement('span');
      mask.className = 'bio-mask';
      mask.setAttribute('aria-label', '隐去的文字');
      mask.textContent = run.mask;
      el.append(mask);
    }
  }
  return el;
}

function button(label, onClick) {
  const el = document.createElement('button');
  el.textContent = label;
  el.onclick = onClick;
  return el;
}

export function openBiography(name) {
  if (document.querySelector('dialog.biography[open]')) return;
  const dialog = document.createElement('dialog');
  dialog.className = 'biography';
  dialog.setAttribute('aria-labelledby', 'bio-title');
  dialog.innerHTML = shell;
  const title = dialog.querySelector('h1');
  title.textContent = name;
  dialog.setAttribute('aria-busy', 'true');
  dialog.querySelector('.bio-close').onclick = () => dialog.close();
  dialog.onclick = event => {
    if (event.target !== dialog) return;
    const r = dialog.getBoundingClientRect();
    if (event.clientX < r.left || event.clientX > r.right || event.clientY < r.top || event.clientY > r.bottom) dialog.close();
  };
  dialog.addEventListener('close', () => dialog.remove(), { once: true });
  document.body.append(dialog);
  dialog.showModal();
  import('./biographies/people.js').then(({ default: people }) => {
    if (!dialog.open) return;
    const index = people.findIndex(p => p.who === name);
    if (index === -1) return dialog.close();
    setupReader(dialog, people, index);
  }).catch(error => {
    console.error(error);
    if (dialog.open) title.textContent = '传记加载失败';
  }).finally(() => {
    dialog.removeAttribute('aria-busy');
  });
}

function setupReader(dialog, people, index) {
  const find = selector => dialog.querySelector(selector);
  const pane = find('.bio-scroll');
  const article = find('article');
  const prose = find('.bio-prose');
  const title = find('h1');
  const figure = find('figure');
  const image = find('img');
  const caption = find('figcaption');
  const bar = find('.bio-progress');
  const [less, more] = dialog.querySelectorAll('.bio-size button');
  const [prev, next] = dialog.querySelectorAll('.bio-foot > button');
  const compact = matchMedia('(max-width: 720px)');
  let language = 0;

  function progress() {
    const height = Math.max(1, pane.scrollHeight - pane.clientHeight);
    bar.style.width = `${100 * pane.scrollTop / height}%`;
  }

  function layout() {
    (compact.matches ? pane : dialog).prepend(figure);
    progress();
  }

  function show(position) {
    index = (position + people.length) % people.length;
    const person = people[index];
    const version = person.langs[language];
    if (image.alt !== person.who + '画像') {
      image.alt = person.who + '画像';
      image.src = new URL(`./biographies/${person.photo}`, import.meta.url).href;
    }
    caption.lang = ['de', 'de', 'ru', 'ru', 'zh'][index];
    caption.querySelector('small').textContent = 'PLATE　' + ['I', 'II', 'III', 'IV', 'V'][index];
    caption.querySelector('span').textContent = person.caption;
    languageButtons.forEach((b, i) => b.setAttribute('aria-pressed', i === language));
    personButtons.forEach((b, i) => b.setAttribute('aria-current', i === index));
    article.lang = languages[language][1];
    title.textContent = version.name;
    title.classList.toggle('bio-long', version.name.length > (language ? 26 : 11));
    find('.bio-dates').textContent = person.years;
    prose.replaceChildren(...version.blocks.map(block));
    pane.scrollTop = 0;
    progress();
  }

  function visibleBlock() {
    const top = pane.getBoundingClientRect().top;
    return [...prose.children].findIndex(el => el.getBoundingClientRect().bottom > top);
  }

  function changeLanguage(i) {
    // The approved parallel edition of Mao's biography aligns all 44 paragraphs.
    const anchor = people[index].who === '毛泽东' && pane.scrollTop > 0 ? visibleBlock() : -1;
    language = i;
    show(index);
    if (anchor >= 0) {
      pane.scrollTop += prose.children[anchor].getBoundingClientRect().top - pane.getBoundingClientRect().top;
      progress();
    }
  }

  function resize(step) {
    const anchor = pane.scrollTop > 0 ? prose.children[visibleBlock()] : null;
    const top = anchor?.getBoundingClientRect().top;
    zoom = Math.max(-2, Math.min(5, zoom + step));
    article.style.setProperty('--bio-zoom', `${zoom * 1.5}px`);
    less.disabled = zoom === -2;
    more.disabled = zoom === 5;
    if (anchor) pane.scrollTop += anchor.getBoundingClientRect().top - top;
    progress();
  }

  const languageButtons = languages.map(([label], i) => button(label, () => changeLanguage(i)));
  const personButtons = people.map((p, i) => button(p.who, () => show(i)));
  find('.bio-langs').append(...languageButtons);
  find('.bio-switch').append(...personButtons);
  less.onclick = () => resize(-1);
  more.onclick = () => resize(1);
  prev.disabled = next.disabled = false;
  prev.onclick = () => show(index - 1);
  next.onclick = () => show(index + 1);
  dialog.onkeydown = event => {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    const page = pane.clientHeight * 0.88;
    const offsets = { PageDown: page, PageUp: -page, ArrowDown: 50, ArrowUp: -50, Home: -pane.scrollHeight, End: pane.scrollHeight };
    if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
      event.preventDefault();
      show(index + (event.key === 'ArrowLeft' ? -1 : 1));
    } else if (Object.hasOwn(offsets, event.key)) {
      event.preventDefault();
      pane.scrollBy(0, offsets[event.key]);
    }
  };
  pane.onscroll = progress;
  compact.addEventListener('change', layout);
  const observer = new ResizeObserver(progress);
  observer.observe(pane);
  observer.observe(article);
  dialog.addEventListener('close', () => {
    compact.removeEventListener('change', layout);
    observer.disconnect();
  }, { once: true });
  layout();
  resize(0);
  show(index);
}
