/* TTS 克隆工作台 —— 无框架无构建，原生 JS。
   浏览器和 AI 走同一套 API：轮询 GET /api/state，动作全是 POST。
   轮询节奏：有任务在跑 2s，闲时 6s，页面不可见不轮询；
   进行中的秒表/进度条另有 1s tick，只改文本与宽度，不重建 DOM。 */
'use strict';

const $ = s => document.querySelector(s);
const $$ = s => [...document.querySelectorAll(s)];
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

let S = null;              // 最新 /api/state
let sel = {                // 本浏览器的选择（不进服务端）
  voice: localStorage.getItem('sel.voice') || '',
  engine: localStorage.getItem('sel.engine') || 'f5',
  mode: 'auto',
  kind: localStorage.getItem('sel.kind') || 'single',     // single | dialog
};
/* 多人对话：角色名（小写）→ 声音 id，记在本浏览器里，下次同名角色自动沿用 */
let cast = {};
try { cast = JSON.parse(localStorage.getItem('sel.cast') || '{}') || {}; } catch (e) { cast = {}; }
const saveCast = () => localStorage.setItem('sel.cast', JSON.stringify(cast));
const peakCache = {};      // voiceId -> 波形峰值
const dismissed = new Set();   // 手动忽略掉的失败任务 id

async function api(path, opts) {
  const r = await fetch(path, opts);
  let d = null;
  try { d = await r.json(); } catch (e) { /* empty */ }
  if (!r.ok) throw new Error((d && d.error) || ('HTTP ' + r.status));
  return d;
}
const post = (path, body) => api(path, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body || {})});
window.post = post;

function toast(msg, isErr) {
  const t = $('#toast');
  t.textContent = msg;
  t.classList.toggle('err', !!isErr);
  t.hidden = false;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => { t.hidden = true; }, isErr ? 6000 : 3000);
}

/* 声音的头像色相：同一个 id 永远同一个颜色 */
const hueOf = id => { let h = 0; for (const c of String(id)) h = (h * 31 + c.charCodeAt(0)) % 360; return h; };
const initial = name => (String(name || '?').trim()[0] || '?').toUpperCase();
const clock = s => (s || '').slice(11, 16);
const stamp = s => (s || '').slice(5, 16);
const day = s => (s || '').slice(0, 10);
const n1 = v => (v == null ? '?' : (+v).toFixed(1));
const n2 = v => (v == null ? '?' : (+v).toFixed(2));
/* 徽章里用短名：F5-TTS→F5、IndexTTS-2→Index、VoxCPM2→VoxCPM、Qwen3-TTS→Qwen */
const shortEng = label => {
  const s = String(label).replace(/-?TTS.*$/i, '') || label;
  return s.length > 3 ? s.replace(/\d+$/, '') : s;
};
const secs = s => { const d = new Date(String(s || '').replace(' ', 'T')); return isNaN(d) ? 0 : d.getTime() / 1000; };
const modeLabel = t => t.mode === 'dialog' ? `${(t.cast || []).length || ''} 人对话`
  : t.mode === 'split' ? '逐句' : '整段';

/* 剧本解析——和服务端 parse_dialog 同一套规则：每行「角色: 台词」，# 开头是注释，
   不带角色前缀的行接到上一句；冒号前带句读的不算角色名 */
function parseScript(text) {
  const turns = [];
  const lines = String(text || '').split('\n');
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i].trim();
    if (!line || line.startsWith('#')) continue;
    const m = /^([^:：]{1,24}?)\s*[:：]\s*(.*)$/.exec(line);
    if (m && m[2].trim() && !/[。！？，、.!?,]/.test(m[1])) turns.push([m[1].trim(), m[2].trim()]);
    else if (turns.length) turns[turns.length - 1][1] += (/^[\x00-\x7f]/.test(line) ? ' ' : '') + line;
    else return {turns: [], roles: [], chars: 0, error: `第 ${i + 1} 行没有「角色: 台词」`};
  }
  const roles = [];
  turns.forEach(([r]) => { if (!roles.some(x => x.toLowerCase() === r.toLowerCase())) roles.push(r); });
  return {turns, roles, chars: turns.reduce((n, t) => n + t[1].length, 0), error: ''};
}

/* ───── 主题 / Tab ───── */

$('#themeBtn').onclick = () => {
  const t = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
  document.documentElement.dataset.theme = t;
  localStorage.setItem('theme', t);
  repaintWaves();
};

$$('.tabbtn').forEach(b => b.onclick = () => switchTab(b.dataset.tab));
function switchTab(name) {
  $$('.tabbtn').forEach(b => b.classList.toggle('on', b.dataset.tab === name));
  $$('.tab').forEach(s => s.classList.toggle('on', s.id === 'tab-' + name));
  window.scrollTo({top: 0});
  if (name === 'voices') repaintWaves();
}
window.switchTab = switchTab;

/* ───── 播放器（全局单例，卡片里只有一个圆按钮） ───── */

const player = new Audio();
let playingSrc = '';

document.addEventListener('click', e => {
  const btn = e.target.closest('[data-play]');
  if (!btn) return;
  const src = btn.dataset.play;
  if (playingSrc === src && !player.paused) { player.pause(); return; }
  if (playingSrc !== src) { playingSrc = src; player.src = src; }
  player.play().catch(err => toast('播放失败：' + err.message, true));
});
['play', 'pause', 'ended'].forEach(ev => player.addEventListener(ev, () => {
  if (ev === 'ended') playingSrc = '';
  syncPlayers();
}));
player.addEventListener('timeupdate', paintPlayhead);
player.addEventListener('error', () => { playingSrc = ''; syncPlayers(); });

function syncPlayers() {
  const live = !player.paused && !player.ended;
  $$('[data-play]').forEach(b => {
    const on = b.dataset.play === playingSrc && live;
    b.classList.toggle('playing', on);
    b.textContent = on ? '❚❚' : '▶';
  });
  $$('.playbar').forEach(p => { p.hidden = p.dataset.src !== playingSrc; });
  paintPlayhead();
}

function paintPlayhead() {
  const d = player.duration || 0;
  const ratio = d ? player.currentTime / d : 0;
  const bar = document.querySelector(`.playbar[data-src="${playingSrc}"] i`);
  if (bar) bar.style.width = (ratio * 100).toFixed(1) + '%';
  const m = /\/audio\/voice\/(.+)\.wav$/.exec(playingSrc);
  if (m) { const c = document.querySelector(`canvas[data-wave="${m[1]}"]`); if (c) drawWave(c, m[1], ratio); }
}

/* 进度条 / 波形上点一下 = 跳播 */
document.addEventListener('click', e => {
  const seekable = e.target.closest('.playbar, canvas[data-wave]');
  if (!seekable) return;
  const src = seekable.dataset.src || ('/audio/voice/' + seekable.dataset.wave + '.wav');
  if (src !== playingSrc || !player.duration) return;
  const r = seekable.getBoundingClientRect();
  player.currentTime = Math.max(0, Math.min(1, (e.clientX - r.left) / r.width)) * player.duration;
});

/* ───── 连接面板 / 掉线条 ───── */

$('#connBtn').onclick = () => { $('#connPanel').hidden = !$('#connPanel').hidden; };
document.addEventListener('click', e => {
  if (!$('#connPanel').hidden && !e.target.closest('#connPanel') && !e.target.closest('#connBtn'))
    $('#connPanel').hidden = true;
});
const doReconnect = async () => { await post('/api/connect'); toast('正在重连…'); };
const doDeploy = async () => {
  if (!confirm('把 windows/ 目录部署到 4090 并重启网关？\n（已加载的模型会被保留）')) return;
  await post('/api/deploy');
  $('#connPanel').hidden = false;
  $('#connLog').hidden = false;
};
$('#reconnBtn').onclick = doReconnect;
$('#failReconn').onclick = doReconnect;
$('#deployBtn').onclick = doDeploy;
$('#failDeploy').onclick = doDeploy;
$('#failClose').onclick = () => { $('#failBar').hidden = true; renderConn._dismissed = true; };

function online() { return !!(S && (S.bridge || {}).gateway); }

function renderConn() {
  const b = S.bridge || {};
  const gw = b.gateway;
  $('#connDot').className = 'dot ' + (gw ? 'ready' : (b.tunnel ? 'loading' : 'error'));
  $('#connText').textContent = gw ? ('4090 在线 · ' + (b.alias || '')) : (b.tunnel ? '隧道通，网关无响应' : '未连接');
  $('#connDetail').textContent =
    `SSH 隧道　${b.tunnel ? '✓ ' + (b.alias || '') : '✗ 未建立'}\n` +
    `网关 (127.0.0.1:8321)　${gw ? '✓ 在线' : '✗ 无响应'}\n` +
    (S.gateway_time ? `网关时间　${S.gateway_time}` : `本地时间　${S.time || ''}`);

  const gpu = S.gpu || {};
  if (gpu.vram_total_mb) {
    $('#gpuBox').hidden = false;
    $('#vramFill').style.width = Math.round(gpu.vram_used_mb / gpu.vram_total_mb * 100) + '%';
    $('#vramText').textContent =
      `${(gpu.vram_used_mb / 1024).toFixed(1)}/${(gpu.vram_total_mb / 1024).toFixed(0)}G · ${gpu.util_pct}%`;
  } else {
    $('#gpuBox').hidden = true;
  }

  // 诊断/部署日志共用一块 mono 区
  const dep = S.deploy || {};
  const log = $('#connLog');
  if (dep.running || dep.log) {
    log.textContent = dep.log || '';
    log.hidden = false;
    if (dep.running) log.scrollTop = log.scrollHeight;
  } else if (!gw && b.error) {
    log.textContent = b.error;
    log.hidden = false;
  } else {
    log.hidden = true;
  }

  const fb = $('#failBar');
  if (!gw && b.error && !renderConn._dismissed) {
    $('#failText').textContent = 'Windows 网关不可用：' + b.error + '　已生成的成果与声音库不受影响。';
    fb.hidden = false;
  } else if (gw) {
    fb.hidden = true; renderConn._dismissed = false;
  }
}

/* ───── 引擎 ───── */

const ST = {
  ready: t => `就绪${t}`, busy: t => `生成中${t}`,
  loading: () => '加载中', error: () => '出错',
  stopped: () => '未加载', unknown: () => '未知',
};

function engState(e) {
  const rt = e.runtime || {};
  let st = rt.state || 'unknown';
  if (st === 'ready' && rt.busy_task) st = 'busy';
  return st;
}

let manageMode = false;
$('#mgBtn').onclick = () => {
  manageMode = !manageMode;
  $('#mgBtn').textContent = manageMode ? '完成' : '管理';
  renderRail();
};

function renderRail() {
  $('#engineList').innerHTML = Object.entries(S.engines).map(([id, e]) => {
    const st = engState(e);
    const rt = e.runtime || {};
    const off = st === 'stopped' || st === 'unknown';
    const vram = rt.vram_mb ? ` · ${(rt.vram_mb / 1024).toFixed(1)}G` : '';
    const label = st === 'loading' ? `加载中 · 约${e.load_est_s}s` : ST[st] ? ST[st](vram) : st;
    const act = off || st === 'error' ? 'load' : st === 'ready' ? 'unload' : '';
    const tip = `${e.model}｜RTF ${e.rtf} · ${e.sr / 1000}kHz · 显存约 ${(e.vram_est_mb / 1024).toFixed(1)}G · 加载约 ${e.load_est_s}s`;
    return `<div class="engrow ${off ? 'off' : ''} ${st === 'error' ? 'error' : ''}">
      <div>
        <i class="dot ${st}"></i>
        <span class="egname" title="${esc(tip)}">${esc(e.label)}</span>
        <span class="egst">${esc(label)}</span>
        ${manageMode && act ? `<button class="linkact xs" onclick="engineAct('${id}','${act}')">${act === 'load' ? '加载' : '卸载'}</button>` : ''}
      </div>
      ${st === 'error' && rt.error ? `<div class="egerr">${esc(rt.error)}</div>` : ''}
    </div>`;
  }).join('');
  $('#railNote').textContent = online()
    ? '生成时按需自动加载；卸载即杀进程、彻底释放显存。'
    : '连接恢复后自动刷新状态。';
}

window.engineAct = async (id, act) => {
  try {
    await post(`/api/engines/${id}/${act}`);
    toast(act === 'load' ? `${S.engines[id].label} 开始加载` : `${S.engines[id].label} 已卸载`);
    poll(true);
  } catch (e) { toast(e.message, true); }
};

function renderEnginePick() {
  $('#enginePick').innerHTML = Object.entries(S.engines).map(([id, e]) => {
    const st = engState(e);
    const tail = st === 'ready' ? ' · 已就绪' : st === 'loading' ? ' · 加载中' :
                 st === 'busy' ? ' · 生成中' : st === 'error' ? ' · 出错' : '';
    // 对话模式下最要紧的是：这个引擎是整段对话一起出，还是逐句各出再拼
    const sub = sel.kind === 'dialog' ? (e.dialog ? '整段对话' : '逐句拼接') : (e.tags[0] || '');
    return `<button class="pill ${sel.engine === id ? 'on' : ''}" data-eng="${id}"
      title="${esc(e.pick + '｜' + e.warn)}">${esc(e.label)}
      <span class="pillsub">${esc(sub + tail)}</span></button>`;
  }).join('');
  $$('#enginePick .pill').forEach(b => b.onclick = () => {
    sel.engine = b.dataset.eng;
    localStorage.setItem('sel.engine', sel.engine);
    renderEnginePick(); renderAdv(); renderVoicePick(); renderCast(); updateGenAids();
  });
}

/* ───── 单人 / 多人对话 ───── */

const PH = {
  single: '要合成的文本贴在这里…写完会实时估算字数与耗时。',
  dialog: '每行一句，写成「角色: 台词」，例如：\nJohn: Hey, Anna! How was your weekend?\nAnna: It was pretty good! I went hiking with some friends.\n\n角色会自动列在下面，给每个角色选一个声音。',
};
$$('#kindPick .pill').forEach(b => b.onclick = () => {
  sel.kind = b.dataset.kind;
  localStorage.setItem('sel.kind', sel.kind);
  applyKind();
  if (S) { renderEnginePick(); renderCast(); updateGenAids(); }
});
function applyKind() {
  const dlg = sel.kind === 'dialog';
  $$('#kindPick .pill').forEach(x => x.classList.toggle('on', x.dataset.kind === sel.kind));
  $('#voiceGroup').hidden = dlg;
  $('#castGroup').hidden = !dlg;
  $('#planToggle').hidden = dlg;            // 对话不走长稿切段，切开就没了上下文
  if (dlg) { planOpen = false; $('#planBox').hidden = true; $('#planToggle').textContent = '长稿切段 ▾'; }
  $('#modePick').closest('.advrow').hidden = dlg;
  $('#studioTitle').textContent = dlg ? '新的一段对话' : '新的一条配音';
  $('#studioSub').textContent = dlg ? '每行「角色: 台词」→ 给每个角色选声音 → 生成'
                                    : '写好文字 → 选声音与引擎 → 生成';
  $('#genText').placeholder = PH[sel.kind] || PH.single;
}

function castFlag(v, e) {
  if (e.needs_ref_text && !v.transcript) return '<span class="castflag bad">缺转写</span>';
  const c = voiceCompat(v, e);
  return c === 'bad' ? '<span class="castflag bad">超上限</span>'
       : c === 'warn' ? '<span class="castflag">⚠ 不在安全区</span>' : '';
}

let castSig = '';
function renderCast(force) {
  if (sel.kind !== 'dialog' || !S) return;
  const box = $('#castPick');
  const p = parseScript($('#genText').value);
  const e = S.engines[sel.engine];
  // 没记住的角色：先按名字猜（声音名里含角色名），再挨个分配还没用上的声音
  const used = new Set(p.roles.map(r => cast[r.toLowerCase()]).filter(id => S.voices.some(v => v.id === id)));
  let changed = false;
  p.roles.forEach(r => {
    const k = r.toLowerCase();
    if (S.voices.some(v => v.id === cast[k])) return;
    const g = S.voices.find(v => v.name.toLowerCase().includes(k) || v.id.includes(k))
           || S.voices.find(v => !used.has(v.id)) || S.voices[0];
    if (g) { cast[k] = g.id; used.add(g.id); changed = true; }
  });
  if (changed) saveCast();
  // 边打字边重画会抢走下拉框的焦点：角色、声音、引擎都没变就不动
  const sig = sel.engine + '|' + p.roles.join('\u0001') + '|' + p.error + '|' +
    p.roles.map(r => cast[r.toLowerCase()]).join(',') + '|' +
    S.voices.map(v => v.id + v.name + (v.transcript ? 1 : 0) + v.duration_s).join(',');
  if (sig === castSig && !force) return;
  castSig = sig;
  if (!S.voices.length) {
    box.innerHTML = `<span class="castempty">声音库是空的——先去导入参考音频</span>
      <button class="pill sm on" onclick="switchTab('voices')">去导入</button>`;
    return;
  }
  if (!p.roles.length) {
    box.innerHTML = `<span class="castempty">${esc(p.error ? p.error + '——每行写成「角色: 台词」'
      : '在上面按「角色: 台词」写剧本，这里会自动列出每个角色')}</span>`;
    return;
  }
  box.innerHTML = p.roles.map(r => {
    const vid = cast[r.toLowerCase()];
    const v = S.voices.find(x => x.id === vid);
    return `<label class="castitem">
      <span class="avatar sm" style="--h:${hueOf(vid)}">${esc(initial(v ? v.name : '?'))}</span>
      <span class="castrole" title="${esc(r)}">${esc(r)}</span>
      <select data-role="${esc(r.toLowerCase())}">${S.voices.map(x =>
        `<option value="${esc(x.id)}" ${x.id === vid ? 'selected' : ''}>${esc(x.name)} · ${x.duration_s}s</option>`).join('')}</select>
      ${v && e ? castFlag(v, e) : ''}</label>`;
  }).join('');
  $$('#castPick select').forEach(s => s.onchange = () => {
    cast[s.dataset.role] = s.value;
    saveCast(); renderCast(true); updateGenAids();
  });
}

/* 高级参数（按引擎） */
let advOpen = false;
$('#advToggle').onclick = () => {
  advOpen = !advOpen;
  $('#advBox').hidden = !advOpen;
  $('#advToggle').textContent = '高级参数 ' + (advOpen ? '▴' : '▾');
};
$$('#modePick .pill').forEach(b => b.onclick = () => {
  sel.mode = b.dataset.mode;
  $$('#modePick .pill').forEach(x => x.classList.toggle('on', x === b));
  updateGenAids();
});
function renderAdv() {
  const e = S.engines[sel.engine];
  const box = $('#advFields');
  if (!e) return;
  const opts = Object.entries(e.options || {});
  box.innerHTML = (opts.length
    ? opts.map(([k, o]) => `<label class="advfield">${esc(o.label)}
        <input type="text" data-opt="${k}" value="${esc(o.default)}"
          class="${(o.default === '' || isNaN(+o.default)) ? 'wide' : ''}"></label>`).join('')
    : '<span class="advempty">该引擎无可调参数</span>') +
    `<label class="advfield">逐句间隔 ms <input type="text" id="optSilence" value="200"></label>`;
}
function collectOptions() {
  const out = {};
  const e = S.engines[sel.engine];
  $$('#advFields [data-opt]').forEach(i => {
    const v = i.value.trim();
    const def = String(e.options[i.dataset.opt].default);
    if (v !== '' && v !== def) out[i.dataset.opt] = isNaN(+v) ? v : +v;
  });
  return out;
}

/* ───── 声音 ───── */

function voiceCompat(v, e) {
  const d = v.duration_s || 0;
  if (d > e.ref_max_s) return 'bad';
  if (d > e.ref_safe_s || d < e.ref_min_s) return 'warn';
  return 'ok';
}

function renderVoicePick() {
  const box = $('#voicePick');
  const note = $('#voiceNote');
  if (!S.voices.length) {
    box.innerHTML = `<div class="emptypick">
      <span>声音库是空的——先导入一段 5~10 秒参考音频</span>
      <button class="pill sm on" onclick="switchTab('voices')">去导入</button></div>`;
    note.textContent = '';
    return;
  }
  if (!S.voices.find(v => v.id === sel.voice)) sel.voice = S.voices[0].id;
  box.innerHTML = S.voices.map(v => {
    const e = S.engines[sel.engine];
    const c = e ? voiceCompat(v, e) : 'ok';
    const flag = c === 'bad' ? ' ✗ 超出当前引擎上限' : c === 'warn' ? ' ⚠ 不在当前引擎安全区' : '';
    return `<span class="avatar ${sel.voice === v.id ? 'on' : ''}" data-vid="${v.id}"
      style="--h:${hueOf(v.id)}" title="${esc(v.name)} ${v.duration_s}s${flag}">${esc(initial(v.name))}</span>`;
  }).join('') +
  `<span class="avatar add" onclick="switchTab('voices')" title="导入新声音">+</span>`;
  $$('#voicePick .avatar[data-vid]').forEach(a => a.onclick = () => {
    sel.voice = a.dataset.vid;
    localStorage.setItem('sel.voice', sel.voice);
    renderVoicePick(); updateGenAids();
  });
  const v = S.voices.find(x => x.id === sel.voice);
  note.innerHTML = v ? `${esc(v.name)} <em>${v.duration_s}s · ${v.transcript ? '已转写' : '无转写'}</em>` : '';
}

/* ───── 生成 ───── */

function updateDialogAids() {
  const e = S && S.engines[sel.engine];
  const p = parseScript($('#genText').value);
  let line = `${p.chars} 字 · ${p.turns.length} 句 · ${p.roles.length} 个角色`;
  if (p.chars && e && online()) {
    const est = Math.ceil(p.chars / e.chars_per_s);
    const load = engState(e) === 'ready' ? 0 : e.load_est_s;
    line += ` · ${e.label} 预计 ~${est} 秒${load ? `（模型还要先加载约 ${load} 秒）` : ''}`;
  }
  $('#charLine').textContent = line;

  let hint = '', tone = '', block = true;
  const vs = S ? p.roles.map(r => S.voices.find(v => v.id === cast[r.toLowerCase()])) : [];
  const mx = e && (e.dialog || {}).max_speakers;
  const noTr = e && vs.find(v => v && e.needs_ref_text && !v.transcript);
  const over = e && vs.find(v => v && voiceCompat(v, e) === 'bad');
  if (!S || !e) { /* 还没拿到状态 */ }
  else if (!online()) { hint = '未连接 Windows——点右上角「未连接」查看诊断并重连'; tone = 'bad'; }
  else if (!S.voices.length) { hint = '先导入声音才能生成'; }
  else if (p.error) { hint = `⚠ ${p.error}——每行写成「角色: 台词」`; tone = 'bad'; }
  else if (!p.turns.length) { /* 还没写剧本 */ }
  else if (vs.some(v => !v)) { hint = '⚠ 有角色还没选声音'; tone = 'bad'; }
  else if (mx && p.roles.length > mx) {
    hint = `⚠ ${e.label} 最多 ${mx} 个说话人，这份剧本有 ${p.roles.length} 个`; tone = 'bad';
  } else if (noTr) {
    hint = `⚠ ${e.label} 需要参考文本，「${noTr.name}」还没转写——去声音库点 ASR 转写，或换免转写的 VibeVoice`; tone = 'bad';
  } else if (over) {
    hint = `⚠ 参考「${over.name}」${over.duration_s}s 超过 ${e.label} 上限 ${e.ref_max_s}s，会在生成前被拦下`; tone = 'bad';
  } else if (e.dialog && e.text_max_chars && p.chars > e.text_max_chars) {
    hint = `⚠ ${p.chars} 字超过 ${e.label} 一次生成的上限 ${e.text_max_chars} 字——拆成几场分别生成`; tone = 'bad';
  } else {
    block = false;
    if (!e.dialog) {
      hint = `${e.label} 不是对话模型：每句单独生成再拼接，语气会偏平——要自然的来回对话选 MOSS-TTSD 或 VibeVoice`;
      tone = 'warn';
    } else if (p.roles.length < 2) {
      hint = '只有一个角色——对话模型单人也能用，不过「单人配音」模式更合适';
    } else {
      hint = e.pick;
    }
  }
  $('#genHint').textContent = hint;
  $('#genHint').className = 'genhint ' + tone;
  $('#genBtn').disabled = block;
}

function updateGenAids() {
  if (sel.kind === 'dialog') return updateDialogAids();
  const text = $('#genText').value.trim();
  const e = S && S.engines[sel.engine];
  const v = S && S.voices.find(x => x.id === sel.voice);

  // 字数 · 预估
  let line = `${text.length} 字`;
  if (text.length && e) {
    if (!online()) line += ' · 未连接，无法预估';
    else {
      const est = Math.ceil(text.length / e.chars_per_s);
      const load = engState(e) === 'ready' ? 0 : e.load_est_s;
      line += ` · ${e.label} 预计 ~${est} 秒${load ? `（模型还要先加载约 ${load} 秒）` : ''}`;
    }
  }
  $('#charLine').textContent = line;

  // 切分说明
  if (e) {
    const resolved = sel.mode === 'auto' ? e.default_mode : sel.mode;
    $('#modeNote').textContent =
      `自动 → ${e.default_mode === 'split' ? '逐句' : '整段'}（${e.label} 推荐）；本次按「${resolved === 'split' ? '逐句' : '整段'}」执行`;
  }

  // 一行提示：先说阻断问题，没问题时说这个引擎适合干嘛
  let hint = '', tone = '';
  if (!S) { /* 还没拿到状态 */ }
  else if (!online()) { hint = '未连接 Windows——点右上角「未连接」查看诊断并重连'; tone = 'bad'; }
  else if (!S.voices.length) { hint = '先导入一个声音才能生成'; tone = ''; }
  else if (v && e) {
    const c = voiceCompat(v, e);
    if (e.needs_ref_text && !v.transcript) {
      hint = `⚠ ${e.label} 需要参考文本，「${v.name}」还没转写——去声音库点 ASR 转写`; tone = 'warn';
    } else if (c === 'bad') {
      hint = `⚠ 参考「${v.name}」${v.duration_s}s 超过 ${e.label} 上限 ${e.ref_max_s}s，会在生成前被拦下`; tone = 'bad';
    } else if (c === 'warn') {
      hint = `⚠ 参考 ${v.duration_s}s 不在 ${e.label} 安全区（${e.ref_min_s}~${e.ref_safe_s}s 最稳）`; tone = 'warn';
    } else if (overLimit(text, e)) {
      hint = `⚠ ${text.length} 字超过 ${e.label} 整段上限 ${e.text_max_chars} 字（${esc(e.text_note || '')}）——` +
             `用下面的「长稿切段」拆开跑，或换 F5 / IndexTTS-2`; tone = 'bad';
    } else if (e.text_warn_chars && text.length > e.text_warn_chars) {
      hint = `${text.length} 字偏长（${e.label} 建议 ${e.text_warn_chars} 字以内）——` +
             `长稿建议切段跑：中途出错只丢一段，还能挑段重做`; tone = 'warn';
    } else if (engState(e) === 'error') {
      hint = `${e.label} 上次加载失败——点生成会自动重试加载`; tone = 'warn';
    } else {
      hint = e.pick;
    }
  }
  $('#genHint').textContent = hint;
  $('#genHint').className = 'genhint ' + tone;
  $('#genBtn').disabled = !text || !S || !S.voices.length || !online() || overLimit(text, e);
}
$('#genText').addEventListener('input', () => { renderCast(); updateGenAids(); });
$('#genText').addEventListener('keydown', e => {
  if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') { e.preventDefault(); doGenerate(); }
});

/* 本次实际执行的切分模式（auto 由引擎默认决定） */
const resolvedMode = e => (sel.mode === 'auto' ? e.default_mode : sel.mode);
/* 整段模式下的硬上限：超了服务端会直接拒，这里先拦住 */
const overLimit = (text, e) =>
  !!(e && e.text_max_chars && resolvedMode(e) === 'whole' && text.length > e.text_max_chars);
const fmtDur = s => s >= 90 ? `${(s / 60).toFixed(1)} 分钟` : `${Math.ceil(s)} 秒`;

/* ── 文本预处理：改写什么先摆出来给人看，认了才落到编辑器 ── */
$('#normPreview').onclick = async () => {
  const text = $('#genText').value;
  if (!text.trim()) { toast('先把文字写进来', true); return; }
  try {
    const r = await post('/api/normalize', {text});
    const diffs = (r.changes || []).filter(c => c.before);
    if (!diffs.length && r.text === text) { toast('没有需要改写的地方'); return; }
    const lines = diffs.slice(0, 14).map(c => `  ${c.before}  →  ${c.after}`).join('\n');
    const more = diffs.length > 14 ? `\n  …还有 ${diffs.length - 14} 处` : '';
    if (confirm(`预处理会做这些改写（共 ${diffs.length} 处）：\n\n${lines}${more}\n\n应用到编辑器？`)) {
      $('#genText').value = r.text;
      $('#normChk').checked = false;      // 已经改过了，别在生成时再来一遍
      updateGenAids();
      toast('已应用预处理');
    }
  } catch (e) { toast(e.message, true); }
};

/* ── 长稿切段：先看切成几段、要多久，再决定发不发 ── */
let planOpen = false, planData = null, pendingMerge = null;
$('#planToggle').onclick = () => {
  planOpen = !planOpen;
  $('#planBox').hidden = !planOpen;
  $('#planToggle').textContent = '长稿切段 ' + (planOpen ? '▴' : '▾');
};
$('#planBtn').onclick = async () => {
  const text = $('#genText').value.trim();
  if (!text) { toast('先把稿子贴进来', true); return; }
  try {
    const r = await post('/api/plan', {
      engine: sel.engine, text,
      seg_chars: parseInt($('#planSeg').value, 10) || 300,
      normalize: $('#normChk').checked,
    });
    planData = r;
    $('#planNote').textContent =
      `${r.engine_label} · 切成 ${r.count} 段 · 共 ${r.chars} 字 · 预计 ${fmtDur(r.estimate_s)}` +
      (r.norm_changes ? `（含 ${r.norm_changes.filter(c => c.before).length} 处文本预处理改写）` : '');
    $('#planList').innerHTML = r.segments.map(x =>
      `<div class="planitem"><span class="pnum">${x.seq}</span>
        <span class="pchars">${x.chars}字</span>
        <span class="ptext">${esc(x.text)}</span></div>`).join('');
    $('#planActs').hidden = false;
    $('#planGo').textContent = `批量生成 ${r.count} 条`;
  } catch (e) { toast(e.message, true); }
};
$('#planGo').onclick = async () => {
  if (!planData) { toast('先点「预览分段」', true); return; }
  if (!sel.voice) { toast('先选一个声音', true); return; }
  const silence = parseInt(($('#optSilence') || {}).value || '200', 10);
  try {
    $('#planGo').disabled = true;
    const r = await post('/api/generate_batch', {
      engine: sel.engine, voice: sel.voice,
      segments: planData.segments.map(x => x.text),
      project: $('#planProject').value.trim(),
      mode: sel.mode, options: collectOptions(),
      silence_ms: isNaN(silence) ? 200 : silence,
    });
    if ($('#planMerge').checked) pendingMerge = {ids: r.task_ids, project: r.project};
    toast(`已入队 ${r.count} 条（项目「${r.project}」，预计 ${fmtDur(r.estimate_s)}）`);
    $('#planActs').hidden = true;
    $('#planList').innerHTML = '';
    planData = null;
    poll(true);
  } catch (e) { toast(e.message, true); }
  finally { $('#planGo').disabled = false; }
};

/* 批量跑完自动拼接：等这一批全部收摊再动手 */
function checkPendingMerge() {
  if (!pendingMerge || !S) return;
  const map = {};
  S.tasks.forEach(t => { map[t.id] = t; });
  const sts = pendingMerge.ids.map(id => (map[id] || {}).status);
  if (sts.some(x => !x)) return;                                   // 还没露面
  if (sts.some(x => RUNNING.includes(x) || x === 'queued' || x === 'recovering')) return;
  const ok = pendingMerge.ids.filter(id => (map[id] || {}).status === 'done');
  const job = pendingMerge;
  pendingMerge = null;
  if (ok.length < 2) { toast('这一批没有足够的成功段落，跳过自动拼接', true); return; }
  post('/api/merge', {task_ids: ok, project: job.project, title: job.project + ' · 整条'})
    .then(r => {
      toast(`已拼成一条 · ${n1(r.task.result.audio_s)} 秒`);
      poll(true);
    })
    .catch(e => toast('自动拼接失败：' + e.message, true));
}

async function doDialog(text) {
  const p = parseScript(text);
  const c = {};
  p.roles.forEach(r => { c[r] = cast[r.toLowerCase()]; });
  try {
    $('#genBtn').disabled = true;
    const ahead = S.tasks.filter(t => RUNNING.includes(t.status) || t.status === 'queued').length;
    const r = await post('/api/generate_dialog', {
      engine: sel.engine, text, cast: c, options: collectOptions(),
      normalize: $('#normChk').checked,
    });
    toast(r.mode === 'dialog'
      ? (ahead ? `已入队——前面还有 ${ahead} 条` : `开始生成：${p.roles.length} 人 ${p.turns.length} 句整段一次出`)
      : `已拆成 ${r.count} 句排队（项目「${r.project}」），全部跑完自动拼成一条`);
    poll(true);
  } catch (e) {
    toast(e.message, true);
  } finally {
    updateGenAids();
  }
}

async function doGenerate() {
  const text = $('#genText').value.trim();
  if (!text) { toast('文本为空', true); return; }
  if (sel.kind === 'dialog') return doDialog(text);
  if (!sel.voice) { toast('先选一个声音', true); return; }
  const silence = parseInt(($('#optSilence') || {}).value || '200', 10);
  try {
    $('#genBtn').disabled = true;
    const busy = S.tasks.filter(t => RUNNING.includes(t.status)).length;
    const waiting = S.tasks.filter(t => t.status === 'queued').length;
    await post('/api/generate', {
      engine: sel.engine, voice: sel.voice, text, mode: sel.mode,
      options: collectOptions(), silence_ms: isNaN(silence) ? 200 : silence,
      normalize: $('#normChk').checked,
    });
    const ahead = busy + waiting;
    toast(ahead ? `已入队——前面还有 ${ahead} 条，轮到它会自动开始` : '开始生成');
    poll(true);
  } catch (e) {
    toast(e.message, true);
  } finally {
    updateGenAids();
  }
}
$('#genBtn').onclick = doGenerate;

/* ───── 工作台下半：进行中 / 刚失败 / 刚完成 ───── */

function etaOf(t) {
  const e = S.engines[t.engine];
  if (!e) return 30;
  const load = (t.status === 'preparing' || (e.runtime || {}).state !== 'ready') ? e.load_est_s : 0;
  return Math.max(3, t.chars / e.chars_per_s + load);
}

const RUNNING = ['preparing', 'generating', 'downloading', 'cancelling', 'recovering'];

/* 队列里排在前面的先做：order 是新的在前，所以排队段要倒过来看 */
function queuedTasks() {
  return S.tasks.filter(t => t.status === 'queued').slice().reverse();
}

let runSig = '';
function renderRunCol(force) {
  const act = S.tasks.filter(t => RUNNING.includes(t.status));
  const wait = queuedTasks();
  const bad = S.tasks.find(t => t.status === 'error' && !dismissed.has(t.id));
  const gone = S.tasks.filter(t => t.status === 'cancelled' && !dismissed.has(t.id)).slice(0, 2);
  const done = S.tasks.filter(t => t.status === 'done').slice(0, 3);
  const sig = act.map(t => t.id + t.status + t.stage_note).join('|') + '#' +
              wait.map(t => t.id).join(',') + '#' + (bad ? bad.id : '') + '#' +
              gone.map(t => t.id).join(',') + '#' + done.map(t => t.id).join(',');
  if (sig === runSig && !force) return;
  runSig = sig;

  let html = '';
  if (act.length) {
    const t = act[0];
    const dying = t.status === 'cancelling';
    html += `<div class="seclabel" style="margin-bottom:12px">正在生成</div>
      <div class="runcard ${dying ? 'dying' : ''}" data-run="${t.id}"
           data-eta="${etaOf(t).toFixed(1)}" data-start="${esc(t.started || t.created)}"
           data-prog="${(t.progress && t.progress.segments > 1)
             ? ((t.progress.seg_done || 0) / t.progress.segments).toFixed(3) : ''}">
        <div class="runtop">
          <div class="eq"><i></i><i></i><i></i></div>
          <span class="runtitle">${esc(t.title)}</span>
          <span class="runclock">—</span>
        </div>
        <div class="runbar"><i></i></div>
        <div class="runfoot">
          <span class="runmeta">${esc(t.engine_label)} · ${esc(t.voice_name)} · ${t.chars} 字 ·
            ${modeLabel(t)}</span>
          <span class="runstage">${esc(t.stage_note || t.status)}</span>
          ${dying ? '' : `<button class="linkact mut cancelact" onclick="cancelTask('${t.id}')">取消</button>`}
        </div>
      </div>`;
  }
  if (wait.length) {
    html += `<div class="${act.length ? 'donehead' : ''}" ${act.length ? '' : 'style="margin-bottom:12px"'}>
        <span class="seclabel">排队中 · ${wait.length} 条${act.length ? '' : '（等前一条空出显卡）'}</span>
        ${wait.length > 1 ? `<button class="linkact sm danger" onclick="cancelAllQueued()">全部取消</button>` : ''}
      </div>
      <div class="donelist">` +
      wait.map((t, i) => `<div class="queueitem">
        <span class="qnum">${i + 1}</span>
        <div class="dtext">
          <div class="dtitle">${esc(t.title)}</div>
          <div class="dmeta">${esc(t.engine_label)} · ${esc(t.voice_name)} · ${t.chars} 字 ·
            ${modeLabel(t)} · 约 ${Math.ceil(etaOf(t))}s</div>
        </div>
        <button class="linkact mut" onclick="cancelTask('${t.id}')">取消</button>
      </div>`).join('') + '</div>';
  }
  if (bad) {
    html += `${act.length || wait.length ? '<div class="donehead"><span class="seclabel">刚失败</span></div>'
              : '<div class="seclabel" style="margin-bottom:12px">刚失败</div>'}
      <div class="failcard">
        <div class="failtop">
          <span class="failtag">✗ 没出成品</span>
          <span class="failtitle">${esc(bad.title)}</span>
          <span class="failwhen">${esc(clock(bad.finished || bad.created))}</span>
        </div>
        <div class="failmsg">${esc(bad.error || '未知原因')}</div>
        <div class="failacts">
          <button class="linkact" onclick="refill('${bad.id}')">把这条填回编辑器</button>
          <button class="linkact mut" onclick="ignoreFail('${bad.id}')">忽略</button>
        </div>
      </div>`;
  }
  if (!act.length && !wait.length && !bad) {
    html += `<div class="seclabel" style="margin-bottom:12px">任务队列</div>
      <div class="dashbox">队列是空的——连着点几次「开始生成」就会在这里排队，一条接一条跑</div>`;
  }
  if (gone.length) {
    html += `<div class="donehead"><span class="seclabel">已取消</span></div><div class="donelist">` +
      gone.map(t => `<div class="queueitem gone">
        <span class="qnum">✗</span>
        <div class="dtext">
          <div class="dtitle">${esc(t.title)}</div>
          <div class="dmeta">${esc(t.engine_label)} · ${esc(t.voice_name)} · ${esc(t.stage_note || '已取消')} · ${esc(clock(t.finished))}</div>
        </div>
        <button class="linkact mut" onclick="ignoreFail('${t.id}')">收起</button>
        <button class="linkact danger" onclick="taskDel('${t.id}')">删除</button>
      </div>`).join('') + '</div>';
  }
  if (done.length) {
    html += `<div class="donehead">
        <span class="seclabel">刚完成</span>
        <button class="linkact sm" onclick="switchTab('gallery')">全部成果 →</button>
      </div><div class="donelist">` +
      done.map(t => `<div class="doneitem">
        <button class="playbtn" data-play="/audio/out/${t.id}.wav">▶</button>
        <div class="dtext">
          <div class="dtitle">${esc(t.title)}</div>
          <div class="dmeta">${esc(t.engine_label)} · ${esc(t.voice_name)} · ${n1((t.result || {}).audio_s)} 秒 · ${esc(clock(t.finished))}</div>
        </div>
        <a class="linkact" href="/audio/out/${t.id}.wav?dl=1">下载</a>
      </div>`).join('') + '</div>';
  }
  $('#runCol').innerHTML = html;
  tickRun();
  syncPlayers();
}

/* 取消：先不带 force 试一次，服务端说「这条已经上卡了」再弹确认——
   页面上的状态可能是几秒前的，能不能无痛取消由服务端当场判断 */
window.cancelTask = async (id, force) => {
  try {
    const r = await post(`/api/tasks/${id}/cancel`, {force: !!force});
    if (r.mode === 'needs_confirm') {
      if (confirm(r.note + '\n\n确定取消？')) return cancelTask(id, true);
      return;
    }
    toast(r.note || '已取消');
    poll(true);
  } catch (e) { toast(e.message, true); }
};

window.cancelAllQueued = async () => {
  const wait = queuedTasks();
  if (!wait.length) return;
  if (!confirm(`把排队中的 ${wait.length} 条全部取消？（正在生成的那条不动）`)) return;
  let n = 0;
  for (const t of wait) {
    try {
      const r = await post(`/api/tasks/${t.id}/cancel`, {});   // 不 force：已经开跑的自动跳过
      if (r.mode === 'dropped' || r.mode === 'aborting') n++;
    } catch (e) { /* 这条已经结束了，跳过 */ }
  }
  toast(`已取消 ${n} 条排队任务`);
  poll(true);
};

window.ignoreFail = id => { dismissed.add(id); renderRunCol(true); };
window.refill = id => {
  const t = S.tasks.find(x => x.id === id);
  if (!t) return;
  api(`/api/tasks/${id}`).then(full => {
    $('#genText').value = full.text || t.text_excerpt || '';
    if (S.engines[t.engine]) { sel.engine = t.engine; localStorage.setItem('sel.engine', t.engine); }
    if (full.speakers) {             // 对话：连角色分配一起填回去
      full.speakers.forEach(s => { cast[s.role.toLowerCase()] = s.voice_id; });
      saveCast();
      sel.kind = 'dialog';
    } else {
      sel.kind = 'single';
      if (S.voices.find(v => v.id === t.voice_id)) { sel.voice = t.voice_id; localStorage.setItem('sel.voice', t.voice_id); }
    }
    localStorage.setItem('sel.kind', sel.kind);
    applyKind();
    switchTab('studio');
    renderEnginePick(); renderVoicePick(); renderCast(true); renderAdv(); updateGenAids();
    toast('已填回编辑器——换个引擎或改完再生成');
  }).catch(e => toast(e.message, true));
};

/* 秒表与进度条每秒走一格，不重建 DOM */
function tickRun() {
  const card = $('.runcard');
  if (!card) return;
  const eta = parseFloat(card.dataset.eta) || 30;
  const el = Math.max(0, Date.now() / 1000 - secs(card.dataset.start));
  // 预估只是预估：跑超了就照实说，别让秒表读出「10s / 5s」这种自相矛盾的数
  card.querySelector('.runclock').textContent = el <= eta
    ? `${Math.round(el)}s / ${Math.round(eta)}s`
    : `${Math.round(el)}s（预估 ${Math.round(eta)}s）`;
  // 有 worker 报回来的真实分段进度就用它，没有才拿时间估算凑合
  const real = parseFloat(card.dataset.prog);
  const pct = real > 0 ? real * 100 : Math.min(97, el / eta * 100);
  card.querySelector('.runbar i').style.width = Math.min(99, pct).toFixed(1) + '%';
  card.querySelector('.runbar').classList.toggle('real', real > 0);
}
setInterval(tickRun, 1000);

/* ───── 成果库 ───── */

function asrBox(asr, sim) {
  const good = sim >= 0.95;
  const mid = sim >= 0.9;
  return `<div class="asrbox ${good ? 'good' : ''}">
    <b>ASR 回检 ${(sim * 100).toFixed(1)}%</b>${good ? '' :
      `<span class="asrnote">（低于 ${mid ? '95' : '90'}%——建议重听，必要时换引擎或截短参考重生成）</span>`}
    <span class="asrtext">${esc(asr.text)}</span></div>`;
}

/* 成果库：分页、筛选、搜索都在服务端做。
   以前是把最近 200 条一股脑塞进 /api/state 再在前端过滤——成果一多，
   更早的就在网页上凭空消失，搜索也只搜得到摘要的前 100 字。 */
const GAL_PAGE = 30;
let gal = {items: [], total: 0, key: '', loading: false, sel: new Set()};
let galSig = '', galDoneSig = '';

function galFilters() {
  return {engine: $('#fEngine').value, voice: $('#fVoice').value,
          project: $('#fProject').value, q: $('#fSearch').value.trim()};
}

async function loadGallery(more) {
  if (gal.loading) return;
  gal.loading = true;
  const f = galFilters();
  const qs = new URLSearchParams({status: 'done', limit: GAL_PAGE,
                                  offset: more ? gal.items.length : 0});
  ['engine', 'voice', 'project', 'q'].forEach(k => { if (f[k]) qs.set(k, f[k]); });
  try {
    const d = await api('/api/tasks?' + qs.toString());
    gal.items = more ? gal.items.concat(d.items) : d.items;
    gal.total = d.total;
    gal.key = JSON.stringify(f);
  } catch (e) { toast(e.message, true); }
  gal.loading = false;
  renderGallery(true);
}

/* 每轮轮询：筛选器选项跟着状态走；成果有变动就悄悄重取第一页 */
function syncGallery() {
  renderGalFilters();
  const done = S.tasks.filter(t => t.status === 'done');
  const sig = S.tasks_total + '|' + done.map(t => t.id + (t.asr ? 'a' : '')).join(',');
  if (sig !== galDoneSig) {
    galDoneSig = sig;
    const f = galFilters();
    if (JSON.stringify(f) !== gal.key || gal.items.length <= GAL_PAGE) loadGallery(false);
    else renderGallery();
  } else {
    renderGallery();
  }
}

function renderGalFilters() {
  const fe = $('#fEngine').value, fv = $('#fVoice').value, fp = $('#fProject').value;
  const eOpts = '<option value="">全部引擎</option>' + Object.entries(S.engines).map(([id, e]) =>
    `<option value="${id}" ${fe === id ? 'selected' : ''}>${esc(e.label)}</option>`).join('');
  const vOpts = '<option value="">全部声音</option>' + S.voices.map(v =>
    `<option value="${v.id}" ${fv === v.id ? 'selected' : ''}>${esc(v.name)}</option>`).join('');
  const pOpts = '<option value="">全部项目</option>' + (S.projects || []).map(p =>
    `<option value="${esc(p.name)}" ${fp === p.name ? 'selected' : ''}>${esc(p.name)} (${p.done}/${p.count})</option>`).join('');
  if ($('#fEngine').innerHTML !== eOpts) $('#fEngine').innerHTML = eOpts;
  if ($('#fVoice').innerHTML !== vOpts) $('#fVoice').innerHTML = vOpts;
  if ($('#fProject').innerHTML !== pOpts) $('#fProject').innerHTML = pOpts;
}

function renderGallery(force) {
  const list = gal.items;
  $('#galCount').textContent = gal.total
    ? `${gal.total} 条 · 每条都带完整档案${list.length < gal.total ? `（已载入 ${list.length}）` : ''}`
    : '0 条';
  const sig = list.map(t => t.id + ((t.asr || {}).similarity || '') + (gal.sel.has(t.id) ? '*' : '')).join(',')
              + '|' + gal.total;
  if (sig === galSig && !force) return;
  galSig = sig;

  $('#galleryList').innerHTML = list.length ? `<div class="cardlist">` + list.map(t => {
    const r = t.result || {};
    const src = `/audio/out/${t.id}.wav`;
    const merged = t.kind === 'merged';
    const on = gal.sel.has(t.id);
    return `<div class="taskcard ${merged ? 'merged' : ''} ${on ? 'picked' : ''}" data-id="${t.id}">
      <div class="tchead">
        <button class="selbox ${on ? 'on' : ''}" title="选中以便拼接"
                onclick="galSel('${t.id}')">${on ? '✓' : ''}</button>
        <button class="playbtn lg" data-play="${src}">▶</button>
        <div class="tcmain">
          <div class="tctitle">${merged ? '<span class="mergedtag">合并稿</span>' : ''}${t.kind === 'dialog' ? '<span class="casttag">对话</span>' : ''}${esc(t.title)}</div>
          <div class="tcmeta">${esc(t.engine_label)} · ${esc(t.voice_name)} ·
            ${merged ? `${r.segments} 段拼接` : modeLabel(t)} ·
            ${(r.sr / 1000) || '?'}kHz · ${t.chars} 字${merged ? '' :
              ` · 生成 ${n1(r.gen_s)}s（RTF ${n2(r.rtf)}）`}
            ${t.project ? `<span class="projtag" onclick="galPickProject('${esc(t.project)}')">${esc(t.project)}${t.seq ? ' · ' + String(t.seq).padStart(2, '0') : ''}</span>` : ''}
            ${t.normalized ? '<span class="normtag" title="生成前做过文本预处理">预处理</span>' : ''}</div>
        </div>
        <span class="tcwhen">${n1(r.audio_s)}s · ${esc(stamp(t.finished || t.created))}</span>
      </div>
      <div class="playbar" data-src="${src}" hidden><i></i></div>
      <div class="tctext">${esc(t.text_excerpt)}${t.chars > 100 ? '…' : ''}</div>
      ${t.asr ? asrBox(t.asr, t.asr.similarity) : ''}
      <div class="tcacts">
        <a class="linkact" href="${src}?dl=1">下载</a>
        <button class="linkact" onclick="taskReveal('${t.id}')">在 Finder 显示</button>
        <button class="linkact" onclick="taskAsr('${t.id}', this)">${t.asr_done ? '重新回检' : 'ASR 回检'}</button>
        <button class="linkact" onclick="taskDetail('${t.id}', this)">详情</button>
        <button class="linkact danger" onclick="taskDel('${t.id}')">删除</button>
      </div>
      <div class="detailslot"></div>
    </div>`;
  }).join('') + `</div>` : `<div class="emptybox">
      <div class="ico">▶</div>
      <div class="etitle">${gal.key && gal.key !== '{"engine":"","voice":"","project":"","q":""}' ? '这些条件下没有成果' : '还没有成果'}</div>
      <div class="esub">去工作台生成第一条——引擎、声音、耗时、回检都会自动归档在这里</div>
      <button class="ecta" onclick="switchTab('studio')">去工作台</button>
    </div>`;

  $('#galMore').hidden = list.length >= gal.total;
  $('#galMore').textContent = `加载更多（还有 ${gal.total - list.length} 条）`;
  renderGalBulk();
  syncPlayers();
}

function renderGalBulk() {
  const n = gal.sel.size;
  $('#galBulk').hidden = !n;
  const proj = $('#fProject').value;
  $('#galSelProject').hidden = !proj || gal.items.every(t => gal.sel.has(t.id));
  if (n) {
    $('#galBulkText').textContent = n < 2
      ? `选中 1 条——再选一条才能拼接`
      : `选中 ${n} 条，将按段号/时间顺序拼接`;
  }
}

window.galSel = id => { gal.sel.has(id) ? gal.sel.delete(id) : gal.sel.add(id); renderGallery(true); };
window.galPickProject = name => {
  $('#fProject').value = name;
  gal.sel.clear();
  loadGallery(false);
};
$('#galClearSel').onclick = () => { gal.sel.clear(); renderGallery(true); };
$('#galMore').onclick = () => loadGallery(true);
$('#galSelProject').onclick = async () => {
  let guard = 0;
  while (gal.items.length < gal.total && guard++ < 40) {
    const before = gal.items.length;
    await loadGallery(true);
    if (gal.items.length === before) break;     // 没进展就别死磕
  }
  gal.items.forEach(t => gal.sel.add(t.id));
  renderGallery(true);
};
$('#galMerge').onclick = async () => {
  const chosen = gal.items.filter(t => gal.sel.has(t.id));
  if (chosen.length < 2) { toast('至少选两条成果', true); return; }
  chosen.sort((a, b) => (a.seq || 0) - (b.seq || 0) ||
                        String(a.created).localeCompare(String(b.created)));
  const order = chosen.map((t, i) => `${i + 1}. ${t.title}`).join('\n');
  if (!confirm(`按这个顺序拼成一条？\n\n${order}\n\n段间会插 0.35 秒静音。`)) return;
  try {
    const r = await post('/api/merge', {
      task_ids: chosen.map(t => t.id),
      project: chosen[0].project || '',
      title: (chosen[0].project || chosen[0].title) + ' · 整条',
    });
    gal.sel.clear();
    toast(`已拼成一条 · ${n1(r.task.result.audio_s)} 秒`);
    poll(true);
  } catch (e) { toast(e.message, true); }
};
['fEngine', 'fVoice', 'fProject'].forEach(id =>
  $('#' + id).addEventListener('change', () => { gal.sel.clear(); loadGallery(false); }));
let searchTimer = null;
$('#fSearch').addEventListener('input', () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => loadGallery(false), 250);
});

async function revealPath(kind, id) {
  try {
    const r = await post('/api/reveal', {kind, id});
    if (r && r.ok === false) toast(r.note || '服务不在本机，请点「下载」');
  } catch (e) { toast(e.message, true); }
}
window.taskReveal = id => revealPath('task', id);
window.voiceReveal = id => revealPath('voice', id);
window.taskDel = async id => {
  if (!confirm('删除这条记录？（音频文件一并删掉，不可恢复）')) return;
  await post(`/api/tasks/${id}/delete`);
  toast('已删除'); poll(true);
};
window.taskAsr = async (id, btn) => {
  btn.disabled = true; btn.textContent = '回检中…';
  try {
    await post(`/api/tasks/${id}/asr`);
    await poll(true);
    renderGallery(true);
  } catch (e) {
    toast(e.message, true);
    btn.disabled = false; btn.textContent = '重新回检';
  }
};
window.taskDetail = async (id, btn) => {
  const slot = document.querySelector(`.taskcard[data-id="${id}"] .detailslot`);
  if (slot.innerHTML) { slot.innerHTML = ''; btn.textContent = '详情'; return; }
  const t = await api(`/api/tasks/${id}`);
  const r = t.result || {};
  btn.textContent = '收起详情';
  slot.innerHTML = `<div class="detailbox">
    <b>完整文本</b>　${t.speakers ? esc(t.text).replace(/\n/g, '<br>') : esc(t.text)}<br>
    ${t.speakers ? `<b>角色</b>　${t.speakers.map(s => `${esc(s.role)} → ${esc(s.voice_name)}（参考 ${s.voice_duration_s}s）`).join('　')}<br>` : ''}
    <b>参考文本</b>　${t.speakers ? t.speakers.map(s => `${esc(s.role)}：${esc(s.ref_text || '（免参考文本）')}`).join('<br>')
                                   : esc(t.ref_text || '（该引擎免参考文本）')}<br>
    <b>耗时拆解</b>　<span class="num">模型等待 ${r.load_wait_s ?? 0}s · 生成 ${r.gen_s}s · 取回 ${r.download_s}s · 总计 ${r.total_s}s</span><br>
    <b>模型</b>　${esc(r.model || t.model)}（加载 ${r.model_load_s ?? '?'}s${r.vram_mb ? ` · 显存 +${(r.vram_mb / 1024).toFixed(1)}G` : ''}）<br>
    ${r.segments > 1 && r.per_segment_s ? `<b>分段</b>　${r.segments} 句，每句 <span class="num">${(r.per_segment_s || []).join(' / ')}s</span><br>` : ''}
    ${Object.keys(t.options || {}).length ? `<b>参数</b>　${esc(JSON.stringify(t.options))}<br>` : ''}
    <b>文件</b>　<span class="num">outputs/${esc(t.id)}/out.wav</span>
  </div>`;
};

/* ───── 声音库 ───── */

let vSig = '';
function renderVoices(force) {
  const sig = S.voices.map(v => v.id + v.name + (v.transcript || '').length + v.duration_s + (v.pinned_at || '')).join(',');
  if (sig === vSig && !force) return;
  vSig = sig;

  $('#voiceList').innerHTML = S.voices.length ? `<div class="cardlist">` + S.voices.map(v => `
    <div class="voicecard${v.pinned_at ? ' pinned' : ''}" data-id="${v.id}">
      <div>
        <div class="vctop">
          <span class="avatar sm" style="--h:${hueOf(v.id)}">${esc(initial(v.name))}</span>
          <input class="vcname" value="${esc(v.name)}" onchange="voiceRename('${v.id}', this.value)">
          ${v.pinned_at ? '<span class="pinbadge" title="置顶于 ' + esc(v.pinned_at) + '">置顶</span>' : ''}
        </div>
        <div class="vcplay">
          <button class="playbtn" data-play="/audio/voice/${v.id}.wav">▶</button>
          <canvas width="480" height="80" data-wave="${v.id}"></canvas>
        </div>
        <div class="vcmeta">${v.duration_s}s · ${esc(day(v.created))} 导入</div>
        <div class="vccompat">${Object.entries(S.engines).map(([id, e]) => {
          const c = voiceCompat(v, e);
          const mark = c === 'ok' ? '✓' : c === 'warn' ? '⚠ 略超' : '✗ 超限';
          const tip = `${e.label} 参考安全区 ${e.ref_min_s}~${e.ref_safe_s}s，上限 ${e.ref_max_s}s`;
          return `<span class="compat ${c}" title="${esc(tip)}">${esc(shortEng(e.label))} ${mark}</span>`;
        }).join('')}</div>
        <div class="vcacts">
          <a class="linkact" href="/audio/voice/${encodeURIComponent(v.id)}.wav?dl=1">下载</a>
          <button class="linkact" onclick="voicePin('${v.id}', ${v.pinned_at ? 'false' : 'true'})">${v.pinned_at ? '取消置顶' : '置顶'}</button>
          <button class="linkact" onclick="voiceReveal('${v.id}')">Finder</button>
          <button class="linkact danger" onclick="voiceDel('${v.id}')">删除</button>
        </div>
      </div>
      <div>
        <div class="trlabel">参考文本（转写）
          <button class="linkact" onclick="voiceAsr('${v.id}', this)">ASR 转写</button>
          <button class="linkact" onclick="voiceSaveTr('${v.id}')">保存</button>
          <span class="trstate ${v.transcript ? '' : 'warn'}">${v.transcript ? '✓ 已填转写（请核对逐字对应）' : '⚠ 还没有转写'}</span>
        </div>
        <textarea rows="4" data-tr="${v.id}" placeholder="F5 / VoxCPM / Spark / Qwen / MOSS-TTSD 生成前必须有这段文字，且要与音频逐字对应。IndexTTS-2 和 VibeVoice 不需要。">${esc(v.transcript || '')}</textarea>
      </div>
    </div>`).join('') + `</div><div class="emptybox" id="voiceNoMatch" hidden>
      <div class="etitle">没有匹配的声音</div>
      <div class="esub">换个关键词试试——名字、id、转写文本都能搜</div>
    </div>` : `<div class="emptybox">
      <div class="ico">🎙</div>
      <div class="etitle">还没有声音</div>
      <div class="esub">用上面的入口导入一段 5~10 秒、干净清晰的录音<br>导入后记得填参考文本或点 ASR 转写（IndexTTS-2 不需要）</div>
    </div>`;
  filterVoices();
  repaintWaves();
  syncPlayers();
}

// 搜索只切卡片的 hidden，不重绘——没保存的转写编辑不会被冲掉
function filterVoices() {
  const q = $('#vSearch').value.trim().toLowerCase();
  let shown = 0;
  $$('#voiceList .voicecard').forEach(card => {
    const v = S.voices.find(x => x.id === card.dataset.id);
    const hit = !q || !v || [v.name, v.id, v.transcript].some(f => (f || '').toLowerCase().includes(q));
    card.hidden = !hit;
    if (hit) shown++;
  });
  const none = $('#voiceNoMatch');
  if (none) none.hidden = shown > 0;
}
$('#vSearch').oninput = filterVoices;

window.voicePin = async (id, pinned) => {
  await post(`/api/voices/${id}/update`, {pinned});
  toast(pinned ? '已置顶' : '已取消置顶'); poll(true);
};

window.voiceRename = async (id, name) => { await post(`/api/voices/${id}/update`, {name}); toast('已改名'); poll(true); };
window.voiceDel = async id => {
  if (!confirm('删除这个声音？（成果记录不受影响）')) return;
  await post(`/api/voices/${id}/delete`); toast('已删除'); poll(true);
};
window.voiceSaveTr = async id => {
  const tr = document.querySelector(`textarea[data-tr="${id}"]`).value.trim();
  await post(`/api/voices/${id}/update`, {transcript: tr});
  toast('转写已保存'); poll(true);
};
window.voiceAsr = async (id, btn) => {
  btn.disabled = true; btn.textContent = '转写中…';
  try {
    const r = await post(`/api/voices/${id}/asr`);
    document.querySelector(`textarea[data-tr="${id}"]`).value = r.voice.transcript;
    toast('转写完成——请逐字核对，错的转写等于错的克隆');
  } catch (e) { toast(e.message, true); }
  btn.disabled = false; btn.textContent = 'ASR 转写';
};

$('#voiceFile').onchange = async e => {
  const f = e.target.files[0];
  if (!f) return;
  const name = $('#voiceName').value.trim() || f.name.replace(/\.[^.]+$/, '');
  try {
    toast('导入中…');
    const r = await fetch(`/api/voices/upload?name=${encodeURIComponent(name)}&filename=${encodeURIComponent(f.name)}`,
                          {method: 'POST', body: f});
    const d = await r.json();
    if (!r.ok) throw new Error(d.error);
    toast(`已导入「${d.voice.name}」（${d.voice.duration_s}s）——记得填参考文本或点 ASR`);
    $('#voiceName').value = ''; e.target.value = '';
    poll(true);
  } catch (err) { toast(err.message, true); }
};
$('#voiceAddBtn').onclick = async () => {
  const p = $('#voicePath').value.trim();
  if (!p) { toast('先粘贴文件路径', true); return; }
  const name = $('#voiceName').value.trim() || p.split('/').pop().replace(/\.[^.]+$/, '');
  try {
    const r = await post('/api/voices/from_path', {path: p, name});
    toast(`已导入「${r.voice.name}」（${r.voice.duration_s}s）`);
    $('#voicePath').value = ''; $('#voiceName').value = '';
    poll(true);
  } catch (e) { toast(e.message, true); }
};

/* ───── 波形 ───── */

function repaintWaves() {
  const m = /\/audio\/voice\/(.+)\.wav$/.exec(playingSrc);
  const cur = m ? m[1] : '';
  $$('#voiceList canvas[data-wave]').forEach(c => {
    const p = (c.dataset.wave === cur && player.duration) ? player.currentTime / player.duration : 0;
    drawWave(c, c.dataset.wave, p);
  });
}

async function drawWave(canvas, vid, progress) {
  try {
    if (!peakCache[vid]) {
      const buf = await (await fetch(`/audio/voice/${vid}.wav`)).arrayBuffer();
      const actx = new (window.AudioContext || window.webkitAudioContext)();
      const audio = await actx.decodeAudioData(buf);
      const data = audio.getChannelData(0);
      const n = 150, step = Math.floor(data.length / n), peaks = [];
      for (let i = 0; i < n; i++) {
        let max = 0;
        for (let j = i * step; j < (i + 1) * step; j += 16) max = Math.max(max, Math.abs(data[j] || 0));
        peaks.push(max);
      }
      // 归一化：录音音量小的参考也要画得看得清，比例关系不变
      const top = Math.max(0.02, ...peaks);
      peakCache[vid] = peaks.map(p => p / top);
      actx.close();
    }
    const ctx = canvas.getContext('2d');
    const acc = getComputedStyle(document.documentElement).getPropertyValue('--acc').trim() || '#98c493';
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.fillStyle = acc;
    const peaks = peakCache[vid], w = canvas.width / peaks.length, mid = canvas.height / 2;
    const playing = progress > 0;
    peaks.forEach((p, i) => {
      const h = Math.max(2, p * canvas.height * 0.92);
      ctx.globalAlpha = playing ? (((i + 0.5) / peaks.length <= progress) ? 1 : 0.28) : 0.6;
      ctx.fillRect(i * w + 0.5, mid - h / 2, Math.max(1.2, w - 1.6), h);
    });
    ctx.globalAlpha = 1;
  } catch (e) { /* 波形画不出不影响功能 */ }
}

/* ───── 轮询 ───── */

let stateEtag = '';

async function poll(force) {
  if (document.hidden && !force) return schedule();
  try {
    /* 带上次的 ETag：闲着的时候服务端直接回 304，几十 KB 不搬、整页不重画 */
    const r = await fetch('/api/state', {
      cache: 'no-store',
      headers: (stateEtag && !force) ? {'If-None-Match': stateEtag} : {},
    });
    if (r.status === 304) return schedule();
    if (!r.ok) throw new Error('HTTP ' + r.status);
    stateEtag = r.headers.get('ETag') || '';
    S = await r.json();
    renderConn();
    renderRail();
    renderEnginePick();
    if (poll._advEngine !== sel.engine) { renderAdv(); poll._advEngine = sel.engine; }
    renderVoicePick();
    renderCast();
    updateGenAids();
    renderRunCol();
    syncGallery();
    renderVoices();
    checkPendingMerge();
  } catch (e) {
    $('#connDot').className = 'dot error';
    $('#connText').textContent = '本地服务无响应';
  }
  schedule();
}
function schedule() {
  clearTimeout(poll._t);
  const busy = S && (S.tasks.some(t => RUNNING.includes(t.status) || t.status === 'queued')
    || Object.values(S.engines).some(e => (e.runtime || {}).state === 'loading')
    || (S.deploy || {}).running);
  poll._t = setTimeout(poll, busy ? 2000 : 6000);
}
document.addEventListener('visibilitychange', () => { if (!document.hidden) poll(true); });

applyKind();
poll(true);
