import { esc } from './catalog.js';

const fields = [['head','英德文词头'], ['body','英德文释义和例句'], ['chinese','中文释义和译文'], ['ui','菜单和按钮']];
const faces = ['Gentium Plus', 'Cambria', 'Georgia', 'Times New Roman', 'Microsoft YaHei UI', 'SimSun', 'KaiTi', 'Segoe UI'];
const defaults = {mark:'pen',bold_mark:true,weight:400,size:17};
const options = values => values.map(v=>`<option value="${esc(v)}"></option>`).join('');

export function applyTypography(p = defaults, root = document.documentElement) {
  const mark = p.mark === 'arc' ? 'arc' : 'pen';
  root.style.setProperty('--signature', `url("/css/engel-${mark}${p.bold_mark ? '-bold' : ''}.svg")`);
  root.style.setProperty('--word-weight', String(p.weight));
  root.style.setProperty('--reader-size', `${p.size}px`);
  for (const [key] of fields) {
    const value = p[key]?.trim();
    // Only accept a single local family, never a CSS expression or a URL.
    if (value && !/[\x00-\x1f\x7f]/.test(value)) root.style.setProperty('--face-'+key, JSON.stringify(value));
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
      <div lang="en">We <strong>aim</strong> to help.</div><div lang="zh-CN">我们的目标是提供帮助。</div></div>
      <div><b lang="de">Straße</b>　<span class="ipa-text">/ˈʃtʁaːsə/</span><div lang="de">Wir überqueren die Straße.</div><div lang="zh-CN">我们穿过马路。</div></div></div>
    <div class="form-grid">
      ${fields.map(([id,label],i)=>`<label class="form-group">${label}<input class="input" name="font_${id}" list="font-families" autocomplete="off" spellcheck="false" maxlength="96" placeholder="${i<2 ? 'Gentium Plus' : '系统默认'}"></label>`).join('')}
      <label class="form-group">词头字重<select class="select" name="head_weight"><option value="400">常规</option><option value="600">半粗（字体支持时）</option><option value="700">粗体</option></select></label>
      <label class="form-group">词典字号（像素）<select class="select" name="reader_size">${Array.from({length:9},(_,i)=>`<option>${15+i}</option>`).join('')}</select></label>
    </div>
    <datalist id="font-families">${options(faces)}</datalist>
    <p class="book-note">留空使用默认字体。只保存字体名称，不复制字体文件。缺字时使用后备字体；音标使用内置字体。</p>
    <div class="toolbar-group"><button type="button" class="text-btn accent" data-local-fonts>列出本机字体…</button>
      <a class="text-btn" href="/css/GentiumPlus-OFL.txt" download>Gentium Plus · SIL OFL 1.1 许可</a>
      <button class="btn btn-sm" type="submit">保存设置</button></div>
    <div class="book-note" role="status" data-font-status></div>
  </section>`;
}

export function bindTypography(form, saved = defaults) {
  const el = form.elements, area = form.querySelector('#type-settings');
  const proof = area.querySelector('.type-proof'), status = area.querySelector('[data-font-status]');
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
  area.querySelector('[data-reset-type]').onclick = () => set(defaults);
  area.querySelector('[data-local-fonts]').onclick = async () => {
    if (!window.queryLocalFonts) {status.textContent = '当前窗口不支持列出字体，请直接填写本机字体家族名。';return;}
    try {
      const fonts = [...new Set((await window.queryLocalFonts()).map(f=>f.family))].sort();
      area.querySelector('datalist').innerHTML = options(['Gentium Plus', ...fonts]);
      status.textContent = `已列出 ${fonts.length} 个本机字体家族，可在输入框中筛选。`;
    } catch {status.textContent = '未能读取字体列表，仍可手动填写名称。';}
  };
  set(saved);
  return read;
}
