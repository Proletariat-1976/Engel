import { api } from './api.js';

function bookRow(book) {
  const row = document.createElement('label');
  row.innerHTML = `<input type="checkbox"><span><b></b><small></small></span><em></em>`;
  const input = row.querySelector('input');
  input.value = book.id;
  input.disabled = !book.playable;
  input.defaultChecked = !!book.enabled && !input.disabled;
  const mode = book.study_mode === 'recognition' ? '认读' : '回忆';
  const level = book.level === '?' ? '未分级' : book.level || '全部等级';
  const notes = [mode, level];
  if (book.kind === 'personal' && book.title !== '个人词本') notes.unshift('个人词本');
  if (!book.total) notes.push('空书');
  else if (!book.selected) notes.push('该等级无词条');
  else if (!book.playable) notes.push('暂无可练义项');
  else if (!book.enabled) notes.push('已暂停');
  row.querySelector('b').textContent = book.title;
  row.querySelector('small').textContent = notes.join(' · ');
  row.querySelector('em').textContent = `${book.playable.toLocaleString('zh-CN')} 项`;
  return row;
}

export function openCoverScope({lang, openModal, refresh, manage, isCurrent, showToast}) {
  openModal('训练范围', `
    <form class="cover-scope">
      <p role="status">正在读取词书…</p>
      <div class="scope-books"></div>
      <footer>
        <output></output>
        <button type="button" class="text-btn" data-manage-books>管理词书</button>
        <button type="submit" data-apply-scope disabled>应用范围</button>
      </footer>
    </form>`, async (body, close) => {
    const form = body.querySelector('.cover-scope');
    const dialog = form.closest('dialog');
    const active = () => isCurrent() && form.isConnected && dialog.open;
    const status = form.querySelector('p');
    const list = form.querySelector('.scope-books');
    const apply = form.querySelector('[data-apply-scope]');
    form.querySelector('[data-manage-books]').onclick = () => {
      if (!active()) return;
      close();
      manage();
    };
    let books;
    try {
      ({books} = await api.books(lang));
    } catch (err) {
      if (active()) status.textContent = `读取词书失败：${err.message}`;
      return;
    }
    if (!active()) return;
    list.replaceChildren(...books.map(bookRow));
    const inputs = [...list.querySelectorAll('input:enabled')];
    status.textContent = inputs.length
      ? '可多选。各书按现有等级列出可练义项，取消勾选会暂停该书，保留进度。'
      : '暂无可练义项。请到「管理词书」添加词书或调整训练等级。';
    const changed = () => inputs.filter(input => input.checked !== input.defaultChecked);
    const update = () => {
      form.querySelector('output').textContent = `已选 ${inputs.filter(i => i.checked).length} 本`;
      apply.disabled = !changed().length;
    };
    form.onchange = update;
    update();
    form.onsubmit = async event => {
      event.preventDefault();
      if (!active() || apply.disabled) return;
      const changes = Object.fromEntries(changed().map(i => [i.value, i.checked]));
      apply.disabled = true;
      form.inert = true;
      apply.textContent = '保存中…';
      try {
        await api.updateBookScope(lang, changes);
      } catch (err) {
        form.inert = false;
        apply.textContent = '应用范围';
        update();
        if (isCurrent()) showToast(err.message);
        return;
      }
      if (active()) close();
      if (isCurrent()) await refresh();
    };
  });
}
