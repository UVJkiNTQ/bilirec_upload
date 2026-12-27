const $ = (id) => document.getElementById(id);
let active,
  timer,
  imageURL,
  generation = 0;
const el = (tag, text, cls) => {
  const n = document.createElement(tag);
  n.textContent = text;
  if (cls) n.className = cls;
  return n;
};
async function api(path, body, image = false) {
  const res = await fetch(
    '/api/' + path,
    body === undefined
      ? {}
      : {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-Biiliupload': '1' },
          body: JSON.stringify(body),
          keepalive: path === 'login/cancel',
        },
  );
  if (!res.ok) throw Error((await res.json().catch(() => ({}))).error || '请求失败，请刷新重试');
  return image ? res.blob() : res.json();
}
async function load() {
  try {
    const { rows } = await api('accounts');
    $('rows').replaceChildren();
    if (!rows.length) $('rows').append(el('article', '暂无账号。点击「扫码添加账号」开始。'));
    for (const a of rows) {
      const box = el('article', ''),
        line = el('div', '', 'row'),
        info = el('div', '');
      info.append(el('h2', a.name || 'B 站用户'), el('small', 'UID ' + a.uid));
      const btn = el('button', '检测状态');
      const badge = el('span', a.message, a.ok ? 'good' : 'bad');
      btn.onclick = async () => {
        btn.disabled = true;
        btn.textContent = '检测中…';
        try {
          await api('accounts/' + a.uid + '/check', {});
          await load();
        } catch (e) {
          badge.textContent = e.message;
          btn.disabled = false;
          btn.textContent = '重试';
        }
      };
      line.append(info, badge, btn);
      box.append(
        line,
        el('p', a.rooms.length ? '绑定房间 ' + a.rooms.join('、') : '尚未绑定房间'),
        el(
          'small',
          a.checked
            ? '上次检测 ' + new Date(a.checked * 1000).toLocaleString('zh-CN')
            : '等待首次检测',
        ),
      );
      $('rows').append(box);
    }
  } catch (e) {
    $('rows').textContent = e.message;
  }
}
function clearImage() {
  const img = $('qr').querySelector('img');
  img.hidden = true;
  img.removeAttribute('src');
  if (imageURL) URL.revokeObjectURL(imageURL);
  imageURL = null;
}
function cancel() {
  generation++;
  clearTimeout(timer);
  clearImage();
  if (active) api('login/cancel', { id: active }).catch(() => {});
  active = null;
}
async function start() {
  cancel();
  const current = generation;
  $('again').hidden = true;
  $('message').textContent = '正在启动 biliup…';
  $('qr').hidden = false;
  if (!$('scan').open) $('scan').showModal();
  try {
    const { id } = await api('login', {});
    if (current !== generation) {
      await api('login/cancel', { id });
      return;
    }
    active = id;
    async function poll() {
      const result = await api('login/status', { id });
      if (current !== generation) return;
      $('message').textContent = result.message;
      if (result.status === 'waiting' && !imageURL) {
        const image = await api('login/image', { id }, true);
        if (current !== generation) return;
        imageURL = URL.createObjectURL(image);
        const img = $('qr').querySelector('img');
        img.src = imageURL;
        img.hidden = false;
      }
      if (result.status === 'checking') clearImage();
      if (['waiting', 'starting', 'checking'].includes(result.status)) {
        timer = setTimeout(() => poll().catch(fail), 1200);
      } else {
        active = null;
        clearImage();
        $('qr').hidden = true;
        $('again').hidden = result.status === 'done';
        await load();
      }
    }
    await poll();
  } catch (e) {
    fail(e);
  }
  function fail(e) {
    if (current !== generation) return;
    cancel();
    $('qr').hidden = true;
    $('message').textContent = e.message;
    $('again').hidden = false;
  }
}
$('add').onclick = $('again').onclick = start;
$('close').onclick = () => $('scan').close();
$('scan').onclose = cancel;
window.addEventListener('pagehide', cancel);
load();
setInterval(() => {
  if (!$('scan').open && !document.querySelector('#rows button:disabled')) load();
}, 15000);
