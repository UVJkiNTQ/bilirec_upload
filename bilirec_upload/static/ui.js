const $ = (id) => document.getElementById(id);
const form = $('settings'),
  field = (name) => form.elements.namedItem(name);
let state,
  rid,
  onlyEnabled = false,
  dirty = false,
  seasons = [],
  timer,
  focus = field('title');
const room = () => state.rooms.find((r) => r.roomId === rid);
const node = (type, text, cls) => {
  const el = document.createElement(type);
  if (text !== undefined) el.textContent = text;
  if (cls) el.className = cls;
  return el;
};
function toast(msg) {
  $('toast').textContent = msg;
  $('toast').hidden = false;
  clearTimeout(timer);
  timer = setTimeout(() => ($('toast').hidden = true), 4000);
}
async function api(path, body) {
  const res = await fetch(
    '/api/' + path,
    body === undefined
      ? {}
      : {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-Biiliupload': '1' },
          body: JSON.stringify(body),
        },
  );
  if (!res.headers.get('Content-Type')?.includes('json')) throw Error('服务请求失败');
  const data = await res.json();
  if (!res.ok) throw Error(data.error);
  return data;
}
function values() {
  const cfg = { ...room().config };
  for (const key of Object.keys(cfg)) {
    const f = field(key);
    if (!f) continue;
    cfg[key] =
      f.type === 'checkbox' ? f.checked : typeof cfg[key] === 'number' ? Number(f.value) : f.value;
  }
  cfg.label =
    options().find((s) => cfg.section === s.section && cfg.season === s.season)?.label || '';
  return cfg;
}
function accountOptions(uid) {
  const f = field('account');
  f.replaceChildren(new Option('请选择账号', ''));
  for (const a of state.accounts)
    f.add(new Option((a.name || 'B 站用户') + ' · UID ' + a.uid + ' · ' + a.message, a.uid));
  if (uid && !state.accounts.some((a) => a.uid === uid))
    f.add(new Option('UID ' + uid + ' · 登录缺失', uid));
  f.value = uid;
}
function options() {
  const c = room().config;
  return [
    ...(c.account === field('account').value &&
    c.section &&
    !seasons.some((s) => s.section === c.section)
      ? [c]
      : []),
    ...seasons,
  ];
}
function populate() {
  const list = $('seasons');
  list.replaceChildren(new Option('不加入合集', '0'));
  for (const opt of options())
    list.add(new Option(opt.label || String(opt.season) + ' / ' + opt.section, opt.section));
  list.value = field('section').value;
}
$('load').onclick = async () => {
  $('load').disabled = true;
  try {
    const uid = field('account').value;
    if (!uid) return toast('请先选择投稿账号');
    const list = (await api('seasons?account=' + encodeURIComponent(uid))).rows;
    if (uid !== field('account').value) return;
    seasons = list;
    populate();
    toast('已读取 ' + seasons.length + ' 个小节');
  } catch (e) {
    toast(e.message);
  } finally {
    $('load').disabled = false;
  }
};
$('seasons').onchange = () => {
  const s = options().find((x) => x.section === Number($('seasons').value));
  field('season').value = s?.season || 0;
  field('section').value = s?.section || 0;
  update();
};
for (const f of [field('title'), field('desc'), field('source')]) f.onfocus = () => (focus = f);
for (const token of ['alias', 'date', 'hour', 'time', 'title', 'name', 'uid', 'room']) {
  const b = node('button', '{' + token + '}');
  b.type = 'button';
  b.onclick = () => {
    focus.setRangeText(b.textContent, focus.selectionStart, focus.selectionEnd, 'end');
    focus.focus();
    dirty = true;
    update();
  };
  $('tokens').append(b);
}
function update() {
  const cfg = values(),
    r = room(),
    dt = new Date().toLocaleString('sv-SE', { timeZone: 'Asia/Shanghai' });
  const vars = {
    name: r.name,
    alias: cfg.alias || r.name,
    room: rid,
    uid: r.uid,
    title: r.title || '直播标题',
    date: dt.slice(0, 10),
    hour: dt.slice(11, 13),
    time: dt.slice(11, 16),
  };
  const render = (text) =>
    text.replace(/\{(\w+)\}/g, (m, k) => (Object.hasOwn(vars, k) ? vars[k] : m));
  const title = render(cfg.title);
  $('previewTitle').textContent = title;
  $('length').textContent = [...title].length + ' / 80 字';
  $('description').textContent = render(cfg.desc);
  $('tags').replaceChildren(
    ...cfg.tags
      .split(/[,，]/)
      .filter(Boolean)
      .map((t) => node('span', t)),
  );
  $('destination').textContent =
    '分区 ' +
    cfg.tid +
    '  ·  ' +
    (cfg.label || (cfg.section ? cfg.season + ' / ' + cfg.section : '不加入合集'));
  $('source').hidden = cfg.copyright !== 2;
  $('thumb').hidden = !cfg.cover;
  $('placeholder').textContent = cfg.cover ? '暂无房间封面' : '平台默认封面';
  const account = state.accounts.find((a) => a.uid === cfg.account);
  const live = state.publish && cfg.enabled && cfg.upload;
  field('upload').disabled = !cfg.enabled;
  $('route').textContent = !cfg.enabled
    ? '未监控本房间'
    : !cfg.upload
      ? '只生成预览'
      : !state.publish
        ? '服务当前仅预览'
        : !account
          ? '请选择投稿账号'
          : !account.ok
            ? '账号待核验，暂不上传'
            : '使用 ' + account.name + ' 自动投稿';
  $('safety').textContent =
    (dirty ? '尚未保存 · ' : '') +
    (!live
      ? '此设置不会上传视频。'
      : '真实投稿 · ' +
        (account?.name || '未选择账号') +
        ' · UID ' +
        cfg.account +
        ' · 下播等待 ' +
        cfg.wait +
        ' 分钟');
  $('save').textContent = dirty ? '保存更改' : '保存设置';
}
form.oninput = (e) => {
  dirty = true;
  if (e.target.name === 'account') {
    seasons = [];
    field('section').value = field('season').value = 0;
    populate();
    toast('账号已切换，请重新选择合集');
  }
  if (e.target.name === 'enabled' && !field('enabled').checked) field('upload').checked = false;
  if (['section', 'season'].includes(e.target.name)) populate();
  update();
};
form.onsubmit = async (e) => {
  e.preventDefault();
  const target = rid;
  const cfg = values();
  if (cfg.upload && !cfg.account) return toast('请选择投稿账号');
  if (
    state.publish &&
    cfg.enabled &&
    cfg.upload &&
    !confirm(
      '确认将 ' +
        room().name +
        ' 的新录像自动上传到 B 站？' +
        '\n账号 ' +
        field('account').selectedOptions[0].text +
        '\n' +
        $('destination').textContent,
    )
  )
    return;
  $('save').disabled = true;
  try {
    await api('rooms/' + target, cfg);
    dirty = false;
    await sync();
    select(target);
    toast('设置已保存');
  } catch (e) {
    toast(e.message);
  } finally {
    $('save').disabled = false;
  }
};
function select(id) {
  if (dirty && !confirm('还有更改未保存，放弃这些更改吗？')) return;
  rid = id;
  const r = room();
  seasons = [];
  accountOptions(r.config.account);
  for (const [k, v] of Object.entries(r.config)) {
    const f = field(k);
    if (f) f.type === 'checkbox' ? (f.checked = v) : (f.value = v);
  }
  dirty = false;
  $('workspace').hidden = false;
  $('name').textContent = r.name;
  $('avatar').src = '/api/rooms/' + id + '/avatar';
  $('thumb').src = '/api/rooms/' + id + '/thumbnail';
  populate();
  sidebar();
  update();
  jobs();
}
function sidebar() {
  const term = $('search').value.toLowerCase().trim(),
    nav = document.querySelector('nav');
  const list = state.rooms.filter(
    (r) =>
      (!onlyEnabled || r.config.enabled) &&
      (r.name + ' ' + r.config.alias + ' ' + r.roomId).toLowerCase().includes(term),
  );
  $('count').textContent = state.rooms.length;
  $('enabled').textContent = '已启用 ' + state.rooms.filter((r) => r.config.enabled).length;
  nav.replaceChildren();
  if (!list.length) nav.append(node('p', '没有匹配的房间'));
  for (const r of list) {
    const b = node('button', undefined, r.roomId === rid ? 'selected' : '');
    const label = node('div');
    label.append(
      node('strong', r.config.alias || r.name),
      node(
        'small',
        (r.isRecording
          ? '录制中 · '
          : r.isStreaming
            ? '直播中 · '
            : r.config.enabled
              ? r.config.upload && state.publish
                ? '上传 · '
                : '预览 · '
              : '') + r.roomId,
      ),
    );
    b.append(node('span', (r.config.alias || r.name || '?').slice(0, 1), 'initial'), label);
    if (r.config.enabled) b.append(node('span', '', 'dot'));
    b.onclick = () => {
      if (rid !== r.roomId) select(r.roomId);
    };
    nav.append(b);
  }
}
const statuses = {
  preview: '仅预览',
  blocked: '待检查',
  queued: '排队中',
  sending: '投稿中',
  uncertain: '待核对',
  submitted: '已投稿',
  review: '审核中',
  done: '已公开',
  rejected: '审核异常',
};
function jobCard(j) {
  const a = node('article'),
    sec = Math.round(j.duration);
  a.append(
    node(
      'small',
      (statuses[j.status] || '试算') +
        ' · ' +
        j.parts.filter((p) => !p.skip).length +
        ' 个有效分段 · ' +
        [Math.floor(sec / 3600), Math.floor((sec % 3600) / 60), sec % 60]
          .map((n) => String(n).padStart(2, '0'))
          .join(':'),
    ),
    node('h3', j.title),
    node('p', j.desc),
    node('p', j.tags),
    node(
      'small',
      '分区 ' +
        j.tid +
        ' · ' +
        (j.label || (j.section ? j.season + ' / ' + j.section : '不加入合集')),
    ),
  );
  if (j.account) a.append(node('p', '投稿账号 UID ' + j.account));
  if (j.cover) {
    const img = node('img');
    img.src = j.cover;
    img.alt = '开播封面';
    a.append(img);
  }
  if (j.detail || j.bvid) a.append(node('p', [j.bvid, j.detail].filter(Boolean).join(' · ')));
  for (const w of j.warnings) a.append(node('p', w, 'warning'));
  const d = node('details');
  d.append(node('summary', '查看 ' + j.parts.length + ' 个源文件'));
  for (const p of j.parts) d.append(node('p', (p.skip ? '跳过 · ' : '') + p.path));
  a.append(d);
  return a;
}
function jobs() {
  const list = state.jobs.filter((j) => j.room === rid);
  $('queue').textContent = '任务记录 ' + list.length;
  $('jobs').replaceChildren(
    ...(list.length
      ? list.map(jobCard)
      : [node('article', '暂无任务。可通过历史试算检查已有录像。')]),
  );
}
$('trial').onclick = async () => {
  document.querySelector('dialog').showModal();
  $('results').textContent = '正在检查分段及音视频轨道…';
  try {
    const list = (await api('rooms/' + rid + '/trial', values())).jobs;
    $('results').replaceChildren(
      ...(list.length ? list.map(jobCard) : [node('p', '没有找到已结束的 MP4 录像及配套 XML。')]),
    );
  } catch (e) {
    $('results').textContent = e.message;
  }
};
$('close').onclick = () => document.querySelector('dialog').close();
for (const id of ['configure', 'queue'])
  $(id).onclick = () => {
    $('config').hidden = id === 'queue';
    $('jobs').hidden = id !== 'queue';
    for (const k of ['configure', 'queue']) $(k).classList.toggle('active', id === k);
  };
for (const id of ['all', 'enabled'])
  $(id).onclick = () => {
    onlyEnabled = id === 'enabled';
    for (const k of ['all', 'enabled']) $(k).classList.toggle('active', id === k);
    sidebar();
  };
$('search').oninput = sidebar;
$('refresh').onclick = async () => {
  await api('refresh', {});
  setTimeout(sync, 800);
};
window.onbeforeunload = (e) => {
  if (dirty) {
    e.preventDefault();
    e.returnValue = '';
  }
};
async function sync() {
  try {
    state = await api('state');
    state.rooms.sort((a, b) => Number(b.config.enabled) - Number(a.config.enabled));
    $('connection').textContent = state.error
      ? 'Brec 同步异常'
      : state.synced
        ? 'Brec 已连接'
        : '连接中';
    $('mode').textContent = state.publish ? '真实投稿' : '试运行 · 仅预览';
    $('mode').classList.toggle('live', state.publish);

    $('notice').hidden = !state.error && !!state.rooms.length;
    $('notice').textContent = state.error || '正在等待 Brec 房间列表…';
    if (!room()) {
      if (!state.rooms.length || dirty) return;
      select(state.rooms[0].roomId);
    }
    const r = room();
    accountOptions(field('account').value);
    $('meta').textContent =
      '房间 ' +
      rid +
      '   /   UID ' +
      r.uid +
      '   /   ' +
      (r.isRecording ? '录制中' : r.isStreaming ? '直播中' : '未开播');
    sidebar();
    if (!document.querySelector('#jobs details[open]')) jobs();
    update();
  } catch (e) {
    $('connection').textContent = '连接失败';
    toast(e.message);
  }
}
sync();
setInterval(sync, 30000);
async function hookStatus() {
  try {
    const data = await api('webhook');
    $('hookUrl').value = data.url;
    $('hookStatus').textContent = data.lastEvent
      ? '最近收到 ' + data.lastEvent + ' · ' + new Date(data.lastAt * 1000).toLocaleString('zh-CN')
      : '本次启动后尚未收到事件';
    $('hookCount').textContent =
      '已接收 ' + data.received + ' 次 · 已忽略重复事件 ' + data.duplicates + ' 次';
  } catch (e) {
    $('hookStatus').textContent = e.message;
  }
}
$('hookInfo').onclick = () => {
  $('copyHook').textContent = '复制地址';
  $('hookUrl').type = 'password';
  $('hookDialog').showModal();
  hookStatus();
};
$('hookRefresh').onclick = hookStatus;
$('hookClose').onclick = () => $('hookDialog').close();
$('copyHook').onclick = async () => {
  if (!$('hookUrl').value) return;
  try {
    await navigator.clipboard.writeText($('hookUrl').value);
    $('copyHook').textContent = '已复制';
  } catch {
    $('hookUrl').type = 'text';
    $('hookUrl').select();
    $('copyHook').textContent = '请手动复制';
  }
};
