import { esc } from './catalog.js';

const fields = [['head','英德文词头'], ['definition','英德文释义'], ['body','英德文例句'], ['chinese','中文释义和译文'], ['ui','菜单和按钮']];
const faces = ['Gentium Plus', 'Cambria', 'Georgia', 'Times New Roman', 'Microsoft YaHei UI', 'SimSun', 'KaiTi', 'Segoe UI'];
const defaults = {mark:'pen',bold_mark:true,weight:400,size:17};
const validFamily = name => name && name.length <= 96 && !/[\x00-\x1f\x7f]/.test(name);

export function applyTypography(p = defaults, root = document.documentElement) {
  const mark = p.mark === 'arc' ? 'arc' : 'pen';
  root.style.setProperty('--signature', `url("/css/engel-${mark}${p.bold_mark ? '-bold' : ''}.svg")`);
  root.style.setProperty('--word-weight', String(p.weight));
  root.style.setProperty('--reader-size', `${p.size}px`);
  for (const [key] of fields) {
    const value = p[key]?.trim();
    // Only accept a single local family, never a CSS expression or a URL.
    if (validFamily(value)) root.style.setProperty('--face-'+key, JSON.stringify(value));
    else if (root === document.documentElement) root.style.removeProperty('--face-'+key);
    else root.style.setProperty('--face-'+key, 'initial');
  }
}

export function typographyFields() {
  return `<section class="sub-block type-setting" id="type-settings">
    <div class="toolbar"><strong>字标与排版</strong><button type="button" class="text-btn" data-reset-type>恢复默认排版</button></div>
    <div class="type-marks">
      <label><input type="radio" name="signature" value="pen">短锋<span class="signature" aria-hidden="true"></span></label>
      <label><input type="radio" name="signature" value="arc">长弧<span class="signature" aria-hidden="true"></span></label>
      <label><input type="checkbox" name="bold_mark">加粗笔迹</label>
    </div>
    <div class="type-proof"><span class="signature" aria-hidden="true"></span><div><b lang="en">aim</b>　<span class="ipa-text">/eɪm/</span>
      <div class="gloss-l2" lang="en">to try to achieve something</div>
      <div lang="en">We <strong>aim</strong> to help.</div><div lang="zh-CN">我们的目标是提供帮助。</div></div>
      <div><b lang="de">Straße</b>　<span class="ipa-text">/ˈʃtʁaːsə/</span>
      <div class="gloss-l2" lang="de">ein Weg für den Verkehr</div>
      <div lang="de">Wir überqueren die Straße.</div><div lang="zh-CN">我们穿过马路。</div></div></div>
    <div class="form-grid">
      ${fields.map(([id,label])=>`<div class="form-group"><label for="font-${id}">${esc(label)}</label>
        <div class="font-picker"><input class="input" id="font-${id}" name="font_${id}" role="combobox" aria-expanded="false" aria-autocomplete="list" aria-controls="font-families" autocomplete="off" spellcheck="false" maxlength="96" placeholder="${['head','body'].includes(id) ? 'Gentium Plus' : '系统默认'}"></div></div>`).join('')}
      <label class="form-group">词头字重<select class="select" name="head_weight"><option value="400">常规</option><option value="600">半粗（字体支持时）</option><option value="700">粗体</option></select></label>
      <label class="form-group">词典字号（像素）<select class="select" name="reader_size">${Array.from({length:9},(_,i)=>`<option>${15+i}</option>`).join('')}</select></label>
    </div>
    <div id="font-families" role="listbox" aria-label="字体预览" hidden></div>
    <p class="book-note">留空使用默认字体。只保存字体名称，不复制字体文件。缺字时使用后备字体；音标使用内置字体。</p>
    <div class="toolbar-group"><button type="button" class="text-btn accent" data-local-fonts>列出本机字体…</button>
      <a class="text-btn" href="/css/GentiumPlus-OFL.txt" download>Gentium Plus · SIL OFL 1.1 许可</a>
      <button class="btn btn-sm" type="submit">保存设置</button></div>
    <div class="book-note" role="status" data-font-status></div>
  </section>`;
}

// Native datalist popups ignore per-option fonts. Share one preview list across fields.
function bindFontPicker(area) {
  const list = area.querySelector('#font-families');
  let families = faces, current = null, active = null;
  function close() {
    if (!current) return;
    current.setAttribute('aria-expanded', 'false');
    current.removeAttribute('aria-activedescendant');
    list.hidden = true;
    current = active = null;
  }
  function highlight(row) {
    active?.setAttribute('aria-selected', 'false');
    active = row;
    if (!row) return;
    row.setAttribute('aria-selected', 'true');
    current.setAttribute('aria-activedescendant', row.id);
    const top = row.offsetTop, bottom = top + row.offsetHeight;
    if (top < list.scrollTop) list.scrollTop = top;
    else if (bottom > list.scrollTop + list.clientHeight) list.scrollTop = bottom - list.clientHeight;
  }
  function open(input, filter = '') {
    close();
    const query = filter.trim().toLowerCase();
    const matches = families.filter(f => f.toLowerCase().includes(query));
    if (!matches.length) return; // Keep manual entry available for unlisted families.
    current = input;
    input.parentElement.append(list);
    const {top, bottom, left} = input.getBoundingClientRect();
    const below = window.innerHeight - bottom;
    const above = below < 300 && top > below;
    list.classList.toggle('above', above);
    list.style.maxHeight = `min(18rem, ${(above ? top : below) - 12}px)`;
    list.replaceChildren(...matches.map((name, i) => {
      const row = document.createElement('div');
      row.id = `font-option-${i}`;
      row.setAttribute('role', 'option');
      row.setAttribute('aria-selected', 'false');
      row.dataset.family = row.title = name;
      row.style.fontFamily = JSON.stringify(name);
      const label = document.createElement('span'), sample = document.createElement('span');
      label.textContent = name;
      sample.setAttribute('aria-hidden', 'true');
      sample.textContent = 'Aa ß 山水';
      row.append(label, sample);
      return row;
    }));
    list.hidden = false;
    const width = document.documentElement.clientWidth;
    list.style.maxWidth = `${width - 16}px`;
    list.style.left = `${Math.min(0, width - left - list.offsetWidth - 8)}px`;
    list.scrollTop = 0;
    input.setAttribute('aria-expanded', 'true');
    highlight([...list.children].find(row => row.dataset.family === input.value) || (query ? list.firstElementChild : null));
  }
  function choose(row) {
    const input = current;
    input.value = row.dataset.family;
    close();
    input.dispatchEvent(new Event('change', {bubbles:true}));
  }
  list.onmousedown = e => e.preventDefault(); // Keep focus on the editable input.
  list.onclick = e => {
    const row = e.target.closest('[role=option]');
    if (row && current) choose(row);
  };
  for (const input of area.querySelectorAll('.font-picker input')) {
    input.onclick = () => current === input ? close() : open(input);
    input.onblur = close;
    input.oninput = () => open(input, input.value);
    input.onkeydown = e => {
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault();
        if (!current) open(input);
        if (!current) return;
        highlight(e.key === 'ArrowDown' ? active?.nextElementSibling || list.firstElementChild
                                        : active?.previousElementSibling || list.lastElementChild);
      } else if (current && (e.key === 'Escape' || e.key === 'Enter')) {
        e.preventDefault();
        e.stopPropagation();
        if (e.key === 'Enter' && active) choose(active);
        else close();
      }
    };
  }
  return names => { families = [...new Set(['Gentium Plus', ...names.filter(validFamily)])]; };
}

export function bindTypography(form, saved = defaults) {
  const el = form.elements, area = form.querySelector('#type-settings');
  const proof = area.querySelector('.type-proof'), status = area.querySelector('[data-font-status]');
  const setFamilies = bindFontPicker(area);
  function read() {
    return {mark:el.signature.value, bold_mark:el.bold_mark.checked, weight:Number(el.head_weight.value),
      size:Number(el.reader_size.value), ...Object.fromEntries(fields.map(([k])=>[k, el['font_'+k].value.trim()]))};
  }
  function preview() {
    const p = read();
    area.classList.toggle('fine', !p.bold_mark);
    applyTypography(p, proof);
  }
  function set(p) {
    el.signature.value = p.mark; el.bold_mark.checked = p.bold_mark;
    el.head_weight.value = p.weight; el.reader_size.value = p.size;
    for (const [key] of fields) el['font_'+key].value = p[key] || '';
    preview();
  }
  area.addEventListener('input', preview);
  area.addEventListener('change', preview);
  area.querySelector('[data-reset-type]').onclick = () => set(defaults);
  area.querySelector('[data-local-fonts]').onclick = async () => {
    if (!window.queryLocalFonts) {status.textContent = '当前窗口不支持列出字体，请直接填写本机字体家族名。';return;}
    try {
      const fonts = [...new Set((await window.queryLocalFonts()).map(f=>f.family))].sort();
      setFamilies(fonts);
      status.textContent = `已列出 ${fonts.length} 个本机字体家族，可在输入框中筛选。`;
    } catch {status.textContent = '未能读取字体列表，仍可手动填写名称。';}
  };
  set(saved);
  return read;
}
