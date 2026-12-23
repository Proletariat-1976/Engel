import { api } from './api.js';
import { esc } from './catalog.js';

export async function bindProfiles(root) {
  const data = await api.profiles();
  if (!root.isConnected) return;
  const current = data.items.find(p => p.id === data.current);
  const label = p => `${p.name} · ${p.kind==='longterm'?'长期':'实验'}`;
  root.innerHTML = `
    <div class="toolbar"><strong>学习档案 · ${esc(current.name)}</strong>
      <button id="profile-backup" class="btn btn-sm">备份当前档案</button></div>
    <div class="profile-line"><select aria-label="本地学习档案" id="profile-list" class="select"></select>
      <button id="profile-switch" class="btn btn-sm">切换档案</button></div>
    <div class="book-note">各档案的进度、词书、训练现场和设置相互独立。切换将重新载入页面，请先保存设置。此功能不设密码。</div>
    <details><summary>新建档案或从备份恢复</summary>
      <div class="profile-line"><input id="profile-name" aria-label="新档案名" class="input" maxlength="32" placeholder="新档案名">
        <select id="profile-kind" class="select" aria-label="档案类型"><option value="longterm">长期学习</option><option value="experiment">实验</option></select>
        <button id="profile-create" class="btn btn-sm">新建空白档案</button></div>
      <div class="profile-line"><input type="file" id="profile-file" aria-label="选择档案备份" accept=".vprofile">
        <button id="profile-restore" class="btn btn-sm">恢复为新档案</button></div>
      <div class="book-note">选择自己保存的 .vprofile 文件并填写新名字。恢复不会覆盖现有档案。备份未加密，含个人作答和词典，不含代理地址、语音模型和音频缓存。请妥善保管，不要当作词书分享。</div>
    </details><div role="status" class="book-note" id="profile-result"></div>`;
  const q = s => root.querySelector(s);
  const list = q('#profile-list'), status = q('#profile-result');
  for (const p of data.items) list.add(new Option(label(p),p.id));
  list.value = data.current;
  const sync = () => { q('#profile-switch').disabled = list.value===data.current; };
  list.onchange = sync;
  sync();
  function bind(id, action) {
    q(id).onclick = async () => {
      const controls = root.querySelectorAll('button,select,input');
      controls.forEach(el=>el.disabled=true);
      status.textContent = '正在处理…';
      try { await action(); }
      catch (err) { status.textContent = err.message; }
      finally { controls.forEach(el=>el.disabled=false); sync(); }
    };
  }
  bind('#profile-switch',async () => {
    await api.switchProfile(list.value);
    location.replace('/');
  });
  async function create(restore) {
    const profile = {name:q('#profile-name').value.trim(),kind:q('#profile-kind').value};
    const file = q('#profile-file').files[0];
    if (!profile.name) throw Error('请填写新档案名');
    if (restore && !file) throw Error('请先选择 .vprofile 备份');
    if (restore && file.size>512*1024*1024) throw Error('档案不能超过 512 MiB');
    const result = restore ? await api.restoreProfile(profile,file) : await api.createProfile(profile);
    list.add(new Option(label(result),result.id));
    list.value = result.id;
    status.textContent = `已${restore?'恢复':'创建'}「${result.name}」。点击上方“切换档案”进入，当前仍是「${current.name}」。`;
    q('#profile-name').value = q('#profile-file').value = '';
  }
  bind('#profile-create',()=>create(false));
  bind('#profile-restore',()=>create(true));
  bind('#profile-backup',async () => {
    const blob = await api.profileBackup();
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `study-${current.id.slice(0,8)}-${new Date().toISOString().replace(/\D/g,'').slice(0,14)}.vprofile`;
    a.click();
    setTimeout(()=>URL.revokeObjectURL(a.href),60000);
    status.textContent = '已请求保存，请确认文件已下载。备份含个人记录，未加密。';
  });
}
