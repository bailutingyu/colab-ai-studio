/* MiniMax H3 · ComfyUI 工作台 —— 前端（原生 JS，无框架无构建） */

const $ = id => document.getElementById(id);
let META = null, CFG = null, MODELS = {}, ENV = null;
let MODE = 't2v';
let REFS = { images: [], videos: [], audios: [] };
let GUIDE = null;      // 配音驱动的音频：{name, preview}，锚在第 0 帧
let FRAMES = { first_frame: null, last_frame: null };
let jobTimer = null, wfData = null, wfSel = null;
let GALVIEW = 'grid';
let CHAIN = null;      // 接续哪一条：{slot, ctx, file, title, seed, url}
// 本浏览器在看哪个项目。存在 localStorage 里，不写服务端 —— 见 api() 的注释
let PROJECTS = [], PROJECT = '';
try { PROJECT = localStorage.getItem('h3project') || ''; } catch (e) { }
const CTX_CHOICES = [5, 22, 39, 56];
const CTX_DEFAULT = 22;

/* ---------- 基础 ---------- */

/* 「在看哪个项目」是本浏览器自己的事，不写进服务端配置 —— 写进去就成了全局状态，
   点一下看看别的项目，正在跑的后台任务就会把产物记到别人名下（实测踩过）。
   所以这几个按项目分区的接口，每次请求都自己带上项目名；服务端只认这个。
   /api/director/run 不在此列：那是全局唯一的任务状态，和看哪个项目无关。 */
const NEEDS_PROJECT = /^\/api\/(gallery|director|generate|upscale|delete|export|canvas|canvas\/op)$/;

async function api(path, body) {
  let url = path;
  if (NEEDS_PROJECT.test(path.split('?')[0]) && PROJECT) {
    if (body === undefined) url += (path.includes('?') ? '&' : '?')
      + 'project=' + encodeURIComponent(PROJECT);
    else body = { project: PROJECT, ...body };
  }
  const opt = body === undefined ? {}
    : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
  const r = await fetch(url, opt);
  const j = await r.json().catch(() => ({ error: `HTTP ${r.status}` }));
  if (!r.ok || j.error) throw new Error(j.error || `HTTP ${r.status}`);
  return j;
}

/* undo：{label, fn} —— 一点就生效、又不值得为它弹窗的改动，用可撤销的提示条兜底 */
function toast(msg, bad, undo) {
  const t = $('toast');
  t.innerHTML = `<span></span>`;
  t.firstChild.textContent = msg;
  if (undo) {
    const b = document.createElement('button');
    b.className = 'undo';
    b.textContent = undo.label || '撤销';
    b.onclick = () => { t.className = 'toast'; undo.fn(); };
    t.appendChild(b);
  }
  t.className = 'toast show' + (bad ? ' bad' : '');
  clearTimeout(toast._t);
  toast._t = setTimeout(() => (t.className = 'toast'), bad ? 5200 : undo ? 6000 : 2600);
}

function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"]/g,
    c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
}

function copy(text, okMsg) {
  const done = () => toast(okMsg || '已复制');
  if (navigator.clipboard) navigator.clipboard.writeText(text).then(done, () => fallback());
  else fallback();
  function fallback() {
    const ta = document.createElement('textarea');
    ta.value = text; document.body.appendChild(ta); ta.select();
    document.execCommand('copy'); ta.remove(); done();
  }
}

function fmtDur(s) {
  s = Math.round(s || 0);
  return s < 60 ? `${s} 秒` : `${Math.floor(s / 60)} 分 ${String(s % 60).padStart(2, '0')} 秒`;
}

/* "768×1344" / "9:16" / "1792x1008" → CSS aspect-ratio。
   横片按横片、竖片按竖片，一律不裁 —— 裁了就看不出这条是什么。 */
function arOf(s, fallback) {
  const m = String(s == null ? '' : s).match(/(\d+(?:\.\d+)?)\s*[×xX*:／/]\s*(\d+(?:\.\d+)?)/);
  return m && +m[1] > 0 && +m[2] > 0 ? `${m[1]} / ${m[2]}` : (fallback || '16 / 9');
}
function isPortrait(s) {
  const m = String(s == null ? '' : s).match(/(\d+(?:\.\d+)?)\s*[×xX*:／/]\s*(\d+(?:\.\d+)?)/);
  return !!m && +m[2] > +m[1];
}

/* ---------- 点缩略图放大看 ---------- */

function openZoom(o) {
  $('lbTitle').textContent = o.title || '';
  $('lbMeta').textContent = o.meta || '';
  const src = esc(o.src);
  $('lbBody').innerHTML =
    o.kind === 'video' ? `<video src="${src}" controls autoplay playsinline></video>`
    : o.kind === 'audio' ? `<audio src="${src}" controls autoplay></audio>`
    : `<img src="${src}" alt="">`;
  // 再点一次图就收回去，和点背景、点关闭、Esc 等价
  const m = $('lbBody').firstElementChild;
  if (o.kind === 'image' && m) m.onclick = closeZoom;
  if ((o.kind === 'video' || o.kind === 'audio') && m) m.play().catch(() => {});
  $('lightbox').hidden = false;
}
function closeZoom() {
  $('lightbox').hidden = true;
  $('lbBody').innerHTML = '';       // 停掉还在放的视频/音频
}
$('lbClose').onclick = closeZoom;
$('lbClose2').onclick = closeZoom;
$('lightbox').onclick = e => { if (e.target.id === 'lightbox') closeZoom(); };

/* 顶栏 + 运行条会一起长高，让下面所有 sticky 的区段头跟着让位 */
function syncStick() {
  const h = document.querySelector('.stickytop').offsetHeight;
  document.documentElement.style.setProperty('--stick', h + 'px');
}
addEventListener('resize', syncStick);

/* 分段控件：一套 DOM 结构，谁被点亮谁加 .on */
function seg(box, items, cur, onPick) {
  box.innerHTML = items.map(it =>
    `<button data-v="${esc(it.v)}"${it.v === cur ? ' class="on"' : ''}${
      it.title ? ` title="${esc(it.title)}"` : ''}>${esc(it.t)}</button>`).join('');
  box.querySelectorAll('button').forEach(b => b.onclick = () => {
    box.querySelectorAll('button').forEach(x => x.classList.toggle('on', x === b));
    onPick(b.dataset.v);
  });
}
function segSet(box, v) {
  box.querySelectorAll('button').forEach(b => b.classList.toggle('on', b.dataset.v === v));
}
function segGet(box, fallback) {
  const on = box.querySelector('button.on');
  return on ? on.dataset.v : fallback;
}

/* ---------- Tab ---------- */

function switchTab(name) {
  document.body.dataset.tab = name;
  document.querySelectorAll('nav button').forEach(b =>
    b.classList.toggle('active', b.dataset.tab === name));
  document.querySelectorAll('.tab').forEach(s =>
    s.classList.toggle('active', s.id === 'tab-' + name));
  if (name === 'env') loadEnv();
  if (name === 'wf') loadWorkflow();
  if (name === 'dir') loadDirector();
  // 画布占满一屏、自己管滚动；离开时停掉轮询、把没存的改动发出去
  if (typeof CV !== 'undefined') name === 'canvas' ? CV.show() : CV.hide();
  const want = name === 'canvas' ? '#canvas' : '';
  if (location.hash !== want) history.replaceState(null, '', location.pathname + location.search + want);
}
document.querySelectorAll('nav button').forEach(b =>
  b.onclick = () => switchTab(b.dataset.tab));
// 外层改地址里的 #canvas 也切过去（DeepSeek Harness 侧栏的「画布」按钮、门户页的链接都是这么切的）
window.addEventListener('hashchange', () => {
  if (location.hash === '#canvas' && document.body.dataset.tab !== 'canvas') switchTab('canvas');
});

/* ---------- 弹窗 ---------- */

function modal(title, bodyHtml, buttons, opt) {
  $('mtitle').textContent = title;
  $('mbody').innerHTML = bodyHtml;
  $('mfoot').innerHTML = '';
  $('mbox').className = 'mbox' + ((opt || {}).wide ? ' wide' : '');
  (buttons || []).forEach(b => {
    const el = document.createElement('button');
    el.className = b.primary ? 'act' : 'mini';
    el.textContent = b.label;
    el.disabled = !!b.disabled;
    el.dataset.role = b.primary ? 'primary' : '';
    el.onclick = () => { if (b.onClick() !== false) closeModal(); };
    $('mfoot').appendChild(el);
  });
  $('modal').hidden = false;
  const inp = $('mbody').querySelector('input');
  if (inp) { inp.focus(); inp.select(); }
}
function closeModal() { $('modal').hidden = true; }
$('mclose').onclick = closeModal;
$('modal').onclick = e => { if (e.target.id === 'modal') closeModal(); };
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') {
    if (!$('lightbox').hidden) return closeZoom();   // 放大看在最上层，先收它
    closeModal(); hidePop();
  }
  if (e.key === 'Enter' && !$('modal').hidden) {
    const primary = $('mfoot').querySelector('.act');
    if (primary && !primary.disabled && document.activeElement.tagName === 'INPUT') primary.click();
  }
});

/* ---------- 启动 ---------- */

(async function boot() {
  META = await api('/api/meta');
  CFG = await api('/api/config');
  buildModes();
  buildSelects();
  restoreParams(CFG.last_params || {});
  bindInputs();
  switchTab(location.hash === '#canvas' ? 'canvas' : 'gen');
  renderConn();
  syncStick();
  await refreshModels();
  await loadGallery();
  pollJob();
  loadEnv();
})().catch(e => toast('初始化失败：' + e.message, true));

/* ---------- 顶栏：ComfyUI 地址 / 显存 / 缺件 ---------- */

function renderConn() {
  const u = (CFG.comfyui_url || '').replace(/^https?:\/\//, '').replace(/\/$/, '');
  $('connUrl').textContent = u || '未设置地址';
}

function showConnBanner(on, msg, suggest) {
  const b = $('connBanner');
  // 文案和探测结果要每次都刷新 —— 早退挡在前面的话，红条一旦挂上就再也不更新了
  if (on) {
    $('connBannerMsg').textContent = msg || '';
    const hit = (suggest || [])[0];
    const sw = $('btnConnSwitch');
    sw.hidden = !hit;
    if (hit) {
      sw.textContent = `切到 ${hit.url}`;
      sw.title = `本机探到 ComfyUI ${hit.version}` + (hit.device ? ` · ${hit.device}` : '');
      sw.onclick = () => switchComfy(hit.url);
    }
  }
  if (b.hidden === !on) return;
  b.hidden = !on;
  syncStick();
}

// 自检在本机扫到了 ComfyUI —— 一键改地址，省掉「你的端口是多少」的来回
function switchComfy(url) {
  (async () => {
    CFG = await api('/api/config', { comfyui_url: url });
    renderConn();
    toast(`已切到 ${url}，正在重新检查 …`);
    await refreshModels();
    loadEnv();
  })().catch(e => toast(e.message, true));
}
$('btnConnRetry').onclick = () => { toast('正在重新检查 …'); refreshModels(); loadEnv(); };
$('btnConnEdit').onclick = () => $('connBox').click();

$('connBox').onclick = () => modal('ComfyUI 地址',
  `<div class="field"><label class="fl">地址</label>
     <input id="urlInp" spellcheck="false" value="${esc(CFG.comfyui_url || '')}"
            placeholder="http://127.0.0.1:8188"></div>
   <p class="hint">桌面版常见 8000，源码版 8188。跨机器要给 ComfyUI 加 <b>--listen</b>，
      这里填那台机器的 IP。</p>`,
  [{ label: '取消', onClick: () => true },
   { label: '保存并重连', primary: true, onClick: () => {
      const v = $('urlInp').value.trim();
      (async () => {
        CFG = await api('/api/config', { comfyui_url: v });
        renderConn();
        toast('已保存地址，正在重新检查 …');
        await refreshModels();
        loadEnv();
      })().catch(e => toast(e.message, true));
    } }]);

/* ---------- 生成页 · 表单 ---------- */

function shortMode(v) { return v.label.replace(/（.*?）/g, '').replace(/视频$/, ''); }
function shortSize(k, v) {
  const t = (v.table || {})['16:9'] || [];
  return v.label.replace(/（.*?）/g, '') + (t[1] ? ' ' + t[1] : '');
}

function buildModes() {
  const items = Object.entries(META.modes).map(([k, v]) =>
    ({ v: k, t: shortMode(v), title: v.label }));
  seg($('modeBox'), items, MODE, setMode);
  seg($('wfModes'), items, MODE, k => { setMode(k); loadWorkflow(); });
  setMode(MODE);
}

function setMode(k) {
  MODE = k;
  segSet($('modeBox'), k); segSet($('wfModes'), k);
  $('modeNote').textContent = META.modes[k].note;
  $('boxFrames').hidden = k !== 'i2v';
  $('boxPreset').hidden = k !== 'i2v' || !!$('boxPreset').dataset.empty;
  if (k !== 'i2v') dropPreset();
  $('boxRefs').hidden = k !== 'r2v';
  renderModelPick();
  echoSize();
}

function buildSelects() {
  seg($('qualitySeg'), Object.entries(META.sizes).map(([k, v]) =>
    ({ v: k, t: shortSize(k, v), title: v.note })), 'high', echoSize);
  seg($('aspectSeg'), META.aspects.map(a => ({ v: a, t: a })), '16:9', echoSize);
  renderPresetSeg();
  $('presetCanvasSeg').querySelectorAll('button').forEach(b => b.onclick = () => {
    if (!PRESET) return;
    PRESET.canvas = b.dataset.v;
    segSet($('presetCanvasSeg'), PRESET.canvas);
    echoSize();
  });
  $('refSizeSeg').querySelectorAll('button').forEach(b => b.onclick = () => {
    segSet($('refSizeSeg'), b.dataset.refsize);
  });
  $('galViewSeg').querySelectorAll('button').forEach(b => b.onclick = () => {
    GALVIEW = b.dataset.gview;
    segSet($('galViewSeg'), GALVIEW);
    $('galViewSeg').querySelectorAll('button').forEach(x =>
      x.classList.toggle('on', x.dataset.gview === GALVIEW));
    renderGallery();
  });
  echoSize();
}

/* ---------- 效果预设（360° 环绕等） ----------
   参数在后端 workflow.PRESETS 里展开（AI 代理走 API 也是同一套），这里只负责：
   把界面填成预设的值并锁住、首帧自动当尾帧、关掉时还原用户原来的设置。 */

let PRESET = null;          // {name, tier, canvas}
let PRESET_SAVED = null;    // 开预设前用户自己的提示词 / 时长 / 步数 / 开关，关掉时还原
const PRESET_LOCK = ['seconds', 'steps', 'turbo', 'sage', 'sparse', 'sparseTau'];

function presetMeta() { return PRESET && (META.presets || {})[PRESET.name]; }

/* 预设缺什么模型：效果 LoRA 本身，试稿档还要文生/图生的 Turbo LoRA */
function presetMissing(name, tier) {
  const pre = META.presets[name];
  const miss = [];
  if (!(MODELS.lora_effect || []).some(f => f.split('/').pop() === pre.lora))
    miss.push(`效果 LoRA「${pre.lora}」`);
  if (pre.tiers[tier].turbo && !(MODELS.lora_turbo_flf || []).some(f => !turboBad(f)))
    miss.push('Turbo 加速 LoRA（文生 / 图生档）');
  return miss;
}

function renderPresetSeg() {
  const ps = META.presets || {};
  const items = [{ v: '', t: '不用' }];
  Object.entries(ps).forEach(([k, pre]) => Object.entries(pre.tiers).forEach(([tk, t]) =>
    items.push({ v: `${k}:${tk}`, t: `${pre.label} · ${t.label}`, title: t.note })));
  seg($('presetSeg'), items, PRESET ? `${PRESET.name}:${PRESET.tier}` : '', setPreset);
  $('boxPreset').dataset.empty = Object.keys(ps).length ? '' : '1';
}

function setPreset(v) {
  const [name, tier] = String(v || '').split(':');
  const was = !!PRESET;
  const pre = name && (META.presets || {})[name];
  if (pre) {
    if (!was) PRESET_SAVED = {
      prompt: $('prompt').value, seconds: $('seconds').value, steps: $('steps').value,
      turbo: $('turbo').checked, sage: $('sage').checked, sparse: $('sparse').checked };
    PRESET = { name, tier: pre.tiers[tier] ? tier : pre.default_tier,
               canvas: (PRESET && PRESET.canvas) || 'square' };
    const b = pre.base;
    $('prompt').value = b.prompt;
    $('seconds').value = b.seconds;
    $('steps').value = b.steps;
    $('turbo').checked = !!pre.tiers[PRESET.tier].turbo;
    $('sage').checked = !!b.sage;
    $('sparse').checked = !!b.sparse;
    if (CHAIN) clearChain();          // 环绕片不接力、不配音，后端也会丢掉这两样
    if (GUIDE) setGuide(null);
  } else {
    PRESET = null;
    if (was && PRESET_SAVED) {
      const o = PRESET_SAVED;
      $('prompt').value = o.prompt; $('seconds').value = o.seconds; $('steps').value = o.steps;
      $('turbo').checked = o.turbo; $('sage').checked = o.sage; $('sparse').checked = o.sparse;
    }
    PRESET_SAVED = null;
  }
  paintPreset();
}

/* 复用 / 切玩法前先丢掉预设，但不还原旧设置（马上要被新值覆盖） */
function dropPreset() { if (PRESET) { PRESET_SAVED = null; setPreset(''); } }

/* 「跟随原图」画幅：短边 768、长边封顶 1344、取 32 的倍数（和后端 workflow.fit_canvas 同一套） */
function fitCanvas(w, h) {
  let s = 768 / Math.min(w, h);
  if (Math.max(w, h) * s > 1344) s = 1344 / Math.max(w, h);
  return [Math.max(64, Math.round(w * s / 32) * 32), Math.max(64, Math.round(h * s / 32) * 32)];
}

/* 预设实际用的画布：方图固定训练尺寸；跟随原图要等首帧的原始尺寸读到 */
function presetCanvas() {
  const b = presetMeta().base, f = FRAMES.first_frame;
  if (PRESET.canvas === 'image' && f && f.w && f.h) return fitCanvas(f.w, f.h);
  return [b.width, b.height];
}

function paintPreset() {
  const on = !!PRESET;
  segSet($('presetSeg'), on ? `${PRESET.name}:${PRESET.tier}` : '');
  $('presetCanvasRow').hidden = !on;
  if (on) segSet($('presetCanvasSeg'), PRESET.canvas);
  $('prompt').readOnly = on;
  document.querySelectorAll('[data-snip]').forEach(b => { b.disabled = on; });
  $('fxPick').disabled = on || $('fxPick').options.length < 2;
  ['qualitySeg', 'aspectSeg'].forEach(id => {
    $(id).style.pointerEvents = on ? 'none' : '';
    $(id).style.opacity = on ? '.45' : '';
  });
  if (!on) PRESET_LOCK.forEach(id => { $(id).disabled = false; });   // echoSize 再按条件灰掉
  // 尾帧槽：预设自动用首帧那张
  if (on) {
    $('slotLast').classList.remove('filled');
    $('slotLast').innerHTML = '<span>＝ 首帧<br><span class="sm dim">两头用同一张</span></span>';
  } else if (FRAMES.last_frame) setFrame('last_frame', FRAMES.last_frame);
  else clearFrame('last_frame');
  renderModelPick();
  echoSize();
  countWords();
}

/* echoSize 的尾巴：预设开着时把它算的那套覆盖成预设的规格，并锁住相关控件 */
function presetEcho() {
  const pre = presetMeta();
  if (!pre) {
    $('presetHint').className = 'hint';
    $('presetHint').textContent = '一键套用社区效果 LoRA 和它训练时的那组参数。';
    return;
  }
  const b = pre.base, t = pre.tiers[PRESET.tier];
  PRESET_LOCK.forEach(id => { $(id).disabled = true; });
  const f = Math.max(5, Math.round(b.seconds * META.fps));
  const len = f + (5 - (f % 17)) % 17;
  const steps = t.turbo ? turboSteps(turboLora()) : b.steps;
  const [cw, ch] = presetCanvas();
  const waiting = PRESET.canvas === 'image' && !(FRAMES.first_frame && FRAMES.first_frame.w);
  $('sizeEcho').textContent = waiting ? '跟随首帧比例（先放图）'
    : `${cw}×${ch}（${PRESET.canvas === 'image' ? '跟随原图' : '预设固定'}）`;
  $('frameEcho').textContent = `${len} 帧 · ${META.fps} fps`;
  $('genSub').textContent = `${pre.label} · ${t.label}`;
  $('genEta').textContent = t.eta || '';
  const miss = presetMissing(PRESET.name, PRESET.tier);
  $('presetHint').className = miss.length ? 'hint bad' : 'hint';
  $('presetHint').textContent = (miss.length
      ? `⚠ ComfyUI 上缺 ${miss.join('、')}，去「环境自检」页一键下载。` : '')
    + `${pre.desc} 只要放一张首帧（人物为主、主体在画面中间），提示词、${b.seconds} 秒、${steps} 步、`
    + `主模型（全参数档）都由预设接管；出片自动去掉音轨。${t.note}`
    + (PRESET.canvas === 'image'
       ? ' 画幅跟随原图：整张图都入画，但作者只训过方图，非方画布属于扩展用法，先跑试稿档看。'
       : ' 方图是 LoRA 的训练尺寸、最稳；非方图会居中裁掉两边 / 上下，要整张入画就选「跟随原图」。');
}

/* ---------- Turbo 加速 LoRA ---------- */

/* 当前玩法对应哪个 lora 槽位：参考生一个档，文生/图生共用另一个（和后端 deps.turbo_slot 一致）*/
function turboSlot() { return MODE === 'r2v' ? 'lora_turbo_ref' : 'lora_turbo_flf'; }

/* ComfyUI 上装了哪一档；没装返回空串 —— 没装就不让勾，省得点了「快」却按慢的跑 */
function turboLora() {
  const picked = document.querySelector('[data-model="lora"]');
  if (picked && picked.value) return picked.value;
  // 没手选就挑第一个能跑的，别默认挑到当前 ComfyUI 版本跑不了的档
  return (MODELS[turboSlot()] || []).find(n => !turboBad(n)) || '';
}

/* 当前 ComfyUI 版本跑不了的档（旧版遇到 PDD 那种）：清单由后端按版本给，前后端别各写一份 */
function turboBad(name) {
  const low = (name || '').toLowerCase().replace(/_/g, '-');
  const table = (META.incompatible_loras || {});
  for (const frag in table) if (low.includes(frag)) return table[frag];
  return '';
}

/* Pika H3 Flex：6 步蒸馏档，后端自动换 lcm + 固定 sigma 表（workflow.is_pika 同款）*/
function isPika(name) { return (name || '').toLowerCase().replace(/-/g, '_').includes('pika_h3_flex'); }

/* 步数按文件名判：4step 档 4 步、8step 档 8 步（后端 workflow.turbo_steps_for 同款）*/
function turboSteps(name) {
  const low = (name || '').toLowerCase().replace(/-/g, '_');
  if (low.includes('pika_h3_flex')) return 6;   // Pika Flex：训练死的 6 步（后端 workflow.PIKA_STEPS）
  if (low.includes('_turbo_4step')) return 4;
  if (low.includes('_turbo_8step')) return 8;
  return (META.limits && META.limits.turbo_steps) || 8;
}

function curQuality() { return segGet($('qualitySeg'), 'high'); }
function curAspect() { return segGet($('aspectSeg'), '16:9'); }
function curRefSize() {
  const on = $('refSizeSeg').querySelector('button.on');
  return on ? on.dataset.refsize : 'match';
}

function echoSize() {
  const q = META.sizes[curQuality()];
  const t = q.table[curAspect()];
  $('qualityNote').textContent = q.note;
  const secs = Math.max(2, Math.min(15, parseFloat($('seconds').value) || 5));
  let len, deliver = secs;
  if (CHAIN) {
    // 接力段多采样 ctx 帧再剪掉，交付时长只能落在离散值上
    const [total, got] = chainLength(secs, CHAIN.ctx);
    len = total; deliver = got / META.fps;
    $('chainEcho').textContent =
      `实际采样 ${total} 帧，剪掉钉住的 ${CHAIN.ctx} 帧后交付 ${got} 帧 = ${deliver.toFixed(2)}s`
      + `（接力段的时长只能取离散值，要 ${secs}s 就给到最近的这一档）`;
  } else {
    const f = Math.max(5, Math.round(secs * META.fps));
    len = f + (5 - (f % 17)) % 17;
  }
  $('sizeEcho').textContent = t ? `${t[0]}×${t[1]}` : '—';
  $('frameEcho').textContent = `${len} 帧 · ${META.fps} fps`
    + (CHAIN ? ` · 交付 ${deliver.toFixed(2)}s` : '');

  // Turbo 开着时步数由 lora 档位说了算，步数框交给它接管（和后端 normalize 一致）
  const lora = turboLora();
  const on = $('turbo').checked && !!lora;
  if ($('turbo').checked && !lora) $('turbo').checked = false;
  $('turbo').disabled = !lora;
  $('steps').disabled = on;
  const pika = isPika(lora);
  $('turboNote').textContent = lora
    ? (pika ? (on ? 'Pika 6 步' : 'Pika 6 步 · 快 3–4 倍、画质接近全量')
       : (on ? `${turboSteps(lora)} 步` : `${turboSteps(lora)} 步 · 快 2–3 倍`))
    : '未装 LoRA';
  // SageAttention：实测省 36–39%，但参考生 + 参考视频 + 长段有过 CUDA 崩溃记录
  $('sageNote').textContent = $('sage').checked
    ? (MODE === 'r2v' ? '实测省 39%；高清 + 参考视频必崩，那种片改开下面的稀疏注意力' : '实测省 36%')
    : '关着会白白慢三成';
  // 稀疏注意力：ComfyUI 0.35 起核心自带，训练无关、正片也能开；只对高清长片生效
  const sparseOk = !!(META.nodes || {}).BlockSparseAttention;
  $('sparse').disabled = !sparseOk;
  $('sparseTau').disabled = !sparseOk || !$('sparse').checked;
  $('sparseNote').textContent = !sparseOk
    ? 'ComfyUI 0.35 起核心才带这个节点，升级即得。'
    : ($('sparse').checked
       ? '4090 实测高清 25 步 9 分 21 秒 → 5 分 02 秒（1.86 倍），画面无损；高清 + 参考视频也不崩。480p 小片无效。'
       : '不换模型不掉画质，正片也能开；只对高清生效。有参考视频的片子开它、别开 SageAttention。');

  const bad = turboBad(lora);
  $('turboHint').className = bad ? 'hint bad' : 'hint';
  $('turboHint').textContent = bad
    ? `⚠ ${lora} 跑不了：${bad}`
    : (lora && pika
       ? `Pika H3 Flex 6 步：${lora}。采样器自动切 lcm + 官方固定 sigma 表、强度锁 1.0。`
         + (turboSlot() === 'lora_turbo_ref'
            ? '参考生实测一条（两张角色参考图、高清 10 秒）：185 秒 vs 8 步档 246 秒，人物还原和台词都对。'
              + '参考视频 / 接力 / 配音驱动的组合还没测过，那种片先用 8 步档。'
            : '4090 实测高清 15 秒竖版整条约 5 分钟（全量 25 步要 15 分钟以上），台词逐字准、'
              + '表情足、景别偏近，配稀疏注意力可直接出短视频成片。要大运镜的电影感正片再用全量 25 步。')
       : lora
       ? `Turbo：${lora}（强度 ${(META.limits && META.limits.turbo_strength) || 1}）。`
         + `勾上就按 ${turboSteps(lora)} 步出片 —— 4090 实测高清 5 秒片，`
         + (turboSlot() === 'lora_turbo_ref' ? '参考生 8 步约 3 分半（4 步档 2 分 13 秒但运动区会糊）' : '文生 8 步约 2 分 46 秒')
         + '（全量 25 步要 7 分半）。运动幅度和音频质量会略降 —— 试稿用它，正片关掉重跑。'
       : `没装 Turbo 加速 LoRA（${turboSlot() === 'lora_turbo_ref' ? '参考生' : '文生/图生'}档）。`
         + '去「环境自检」页一键下载，约 1.8 GB，装了才能勾。');

  // 预估耗时：系数见 workflow.SIZES 的 rate（4090 · 25 步基准）
  const steps = on ? turboSteps(lora) : (parseInt($('steps').value) || 25);
  // 每档的速度系数由后端 SIZES 给（加档位时不用再回来改这里）
  const rate = (META.sizes[curQuality()] || {}).rate || 0.4;
  // rate 是 SageAttention 开着的基准；关了慢约一半，稀疏注意力在高清档实测 ×0.54
  const accel = ($('sage').checked ? 1 : 1.5)
    * ($('sparse').checked && curQuality() === 'high' ? 0.54 : 1);
  // Pika 6 步：采样只剩两三分钟，载模型 + 解码那 1.5 分钟固定开销就不能忽略了（15 秒高清实测 5 分钟）
  const mins = Math.max(1, Math.round(deliver * rate * (steps / 25) * accel + (on && pika ? 1.5 : 0)));
  $('genSub').textContent = `${deliver.toFixed(CHAIN ? 2 : 0)} 秒 · `
    + `${q.label.replace(/（.*?）/g, '')}${CHAIN ? ' · 接力' : ''}`;
  $('genEta').textContent = `≈ ${mins} 分钟`;
  presetEcho();
  $('advEcho').textContent =
    `${PRESET ? '全参数档（预设）' : /pruned/i.test((currentModels().unet) || '') ? '剪枝档' : '全参数档'} · `
    + (on ? (pika ? 'Pika 6 步 · ' : `Turbo ${steps} 步 · `) : '')
    + `SageAttention ${$('sage').checked ? '开' : '关'} · 稀疏 ${$('sparse').checked ? '开' : '关'} · Shift `
    + `${(parseFloat($('shiftV').value) || 0) || (parseFloat($('shiftA').value) || 0) ? '已改' : '默认'}`;
}

/* ---------- 片段接力 ---------- */

/* 和后端 workflow.chain_length() 同一套算法：钉住的 ctx 帧摆在头部、交付前被
   剪掉，所以要多采样 ctx 帧；而采样帧数必须落在 17k+5 网格上，交付时长因此
   只能取离散值（ctx=22 时 119/136/153…）。这里算出来是为了先告诉用户。 */
function chainLength(seconds, ctx) {
  const want = Math.max(5, Math.round(seconds * META.fps));
  let best = null;
  for (let k = 1; k < 40; k++) {
    const total = 17 * k + 5, deliver = total - ctx;
    if (deliver < 5) continue;
    const gap = Math.abs(deliver - want);
    if (!best || gap < best[0]) best = [gap, total];
    if (deliver > want) break;
  }
  const total = best ? best[1] : 0;
  return [total, total - ctx];
}

function setChain(it, i) {
  if (!it.slot) return toast('这条没有存接力槽位（早于接力功能的旧片子），接不了', true);
  const dir = encodeURIComponent(PROJECT || '默认项目');
  CHAIN = {
    slot: it.slot, ctx: CTX_DEFAULT, file: it.file, seed: it.seed,
    title: `${it.mode_label || ''}　${String(GALLERY.length - i).padStart(2, '0')}`,
    url: `/outputs/${dir}/${encodeURIComponent(it.file)}`,
  };
  renderChain();
  $('boxChain').scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  toast('已钉住这一条，下面写好提示词再点生成');
}

function clearChain() { CHAIN = null; renderChain(); }
$('chainClear').onclick = clearChain;

function renderChain() {
  $('boxChain').hidden = !CHAIN;
  if (!CHAIN) { echoSize(); renderGallery(); return; }
  $('chainThumb').src = CHAIN.url + '#t=99999';   // 拖到最后一帧，就是要接的那一刻
  $('chainTitle').textContent = CHAIN.title;
  $('chainMeta').textContent = `槽位 ${CHAIN.slot}　seed ${CHAIN.seed}`;
  if (!$('chainCtxSeg').children.length) {
    seg($('chainCtxSeg'), CTX_CHOICES.map(n => ({
      v: String(n), t: n === CTX_DEFAULT ? `${n} 帧 · 推荐` : `${n} 帧`,
      title: `钉住 ${n} 帧 ≈ ${(n / 24).toFixed(2)} 秒`,
    })), String(CTX_DEFAULT), v => { CHAIN.ctx = +v; echoSize(); });
  }
  segSet($('chainCtxSeg'), String(CHAIN.ctx));
  echoSize();
  renderGallery();
}

function countWords() {
  const s = $('prompt').value.trim();
  const n = s ? (s.match(/[一-龥]|[A-Za-z0-9'’\-]+/g) || []).length : 0;
  $('wordCount').textContent = `${n} / 250 词`;
}

const SNIPPETS = {
  line: 'She looks at the camera and says: "…"',
  sfx: 'Rain patters on the pavement, distant traffic hum.',
  cut: 'CUT 1: …\nTRANSITION: Hard cut.\nCUT 2: …',
  cam: 'medium shot, slow dolly-in, shallow depth of field',
};

function bindInputs() {
  ['seconds', 'steps'].forEach(id => $(id).addEventListener('input', echoSize));
  $('prompt').addEventListener('input', countWords);
  countWords();
  $('sage').addEventListener('change', echoSize);
  $('sparse').addEventListener('change', echoSize);
  $('turbo').addEventListener('change', () => { renderModelPick(); echoSize(); });
  ['shiftV', 'shiftA', 'sparseTau'].forEach(id => $(id).addEventListener('input', echoSize));
  $('fxPick').addEventListener('change', () => {
    const v = $('fxPick').value;
    if (!v) return;
    const ta = $('prompt');
    const add = `embedding:${v}`;
    ta.value = ta.value ? ta.value.replace(/\s*$/, '') + '\n' + add : add;
    $('fxPick').value = '';
    ta.focus(); countWords();
    toast('已插入特效词 —— 放在对应镜头的句首，别和显式运镜句叠用');
  });

  $('btnAdv').onclick = () => {
    const open = $('advBox').hidden;
    $('advBox').hidden = !open;
    $('advLabel').textContent = open ? '收起' : '展开';
  };
  $('btnTips').onclick = () => {
    const t = $('tips');
    if (t.hidden) { t.innerHTML = TIPS_HTML; bindTips(); }
    t.hidden = !t.hidden;
  };
  document.querySelectorAll('[data-snip]').forEach(b => b.onclick = () => {
    const ta = $('prompt');
    const add = SNIPPETS[b.dataset.snip];
    ta.value = ta.value ? ta.value.replace(/\s*$/, '') + '\n' + add : add;
    ta.focus(); countWords();
  });
  $('btnGen').onclick = doGenerate;
  $('btnStop').onclick = () => api('/api/cancel', {}).then(() => toast('已请求中断'));
  $('runStop').onclick = () => {
    if (document.body.dataset.tab === 'dir' || runbarOwner === 'dir')
      api('/api/director', { action: 'cancel' })
        .then(() => toast('已请求中断 —— 当前这段作废，退回待跑'));
    else api('/api/cancel', {}).then(() => toast('已请求中断'));
  };
  // 软停：当前段跑完再收。一段十几二十分钟，硬中断等于把这些算力全扔了
  $('runPause').onclick = () => api('/api/director', { action: 'cancel', soft: true })
    .then(() => toast('好，这一段跑完就停'));
  $('runLog').onclick = () => {
    if (runbarOwner === 'dir') { switchTab('dir'); $('dLogBox').open = true; }
    else { switchTab('gen'); $('logBox').open = true; $('logBox').scrollIntoView({ block: 'center' }); }
  };
  $('btnRefreshGal').onclick = () => loadGallery().then(() => toast('已刷新'));
  $('btnExportAll').onclick = exportAll;
  $('btnFree').onclick = freeVram;
  paintTheme();
  $('btnTheme').onclick = () => {
    const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
    document.documentElement.dataset.theme = next;
    try { localStorage.setItem('h3theme', next); } catch (e) { }
    paintTheme();
  };
  // 嵌在 DeepSeek Harness 里：颜色 token 和深浅色都由插件从 Harness 页面传进来（见 web/dsh.css）
  if (document.documentElement.dataset.embed === 'dsh') {
    window.addEventListener('message', e => {
      const m = e.data;
      if (e.source !== window.parent || !m) return;
      // 侧栏「画布」按钮：切页不重载（回个 ok，插件没收到就退回改地址重载）
      if (m.type === 'dsh-open') {
        if (document.querySelector(`nav button[data-tab="${CSS.escape(String(m.tab || ''))}"]`)) switchTab(m.tab);
        window.parent.postMessage({ type: 'dsh-open-ok', tab: m.tab }, '*');
        return;
      }
      if (m.type !== 'dsh-theme') return;
      const root = document.documentElement;
      for (const [k, v] of Object.entries(m.vars || {})) {
        if (/^--(dsw|dsh|ds)-[a-z0-9-]+$/.test(k) && typeof v === 'string' && v.length < 600)
          root.style.setProperty(k, v);
      }
      root.dataset.theme = m.dark ? 'dark' : 'light';
      paintTheme();
    });
    window.parent.postMessage({ type: 'dsh-theme-request' }, '*');
  }
  // 没手动选过就跟着系统走（比如系统在日落时自动切深色）
  matchMedia('(prefers-color-scheme: dark)').addEventListener('change', e => {
    if (document.documentElement.dataset.embed === 'dsh') return;
    let saved = null;
    try { saved = localStorage.getItem('h3theme'); } catch (err) { }
    if (saved === 'light' || saved === 'dark') return;
    document.documentElement.dataset.theme = e.matches ? 'dark' : 'light';
    paintTheme();
  });
  $('slotFirst').onclick = () => pickFile('image', f => setFrame('first_frame', f));
  $('slotLast').onclick = () => PRESET
    ? toast('效果预设会自动把首帧当尾帧，这里不用再放')
    : pickFile('image', f => setFrame('last_frame', f));
  $('slotGuide').onclick = () => PRESET && !GUIDE
    ? toast('效果预设出的是无声片，配音驱动用不上')
    : GUIDE ? setGuide(null) : pickFile('audio', f => setGuide(f));
  document.querySelectorAll('[data-add]').forEach(b =>
    b.onclick = () => addRef(b.dataset.add));
  $('btnCopyWf').onclick = () => wfData && copy(JSON.stringify(wfData.workflow, null, 2), '工作流 JSON 已复制');
  $('btnDownWf').onclick = downloadWf;
  $('btnEnvJump').onclick = () => switchTab('env');
  renderRefs();
}

function restoreParams(p) {
  if (p.mode && META.modes[p.mode]) MODE = p.mode;
  if (p.quality) segSet($('qualitySeg'), p.quality);
  if (p.aspect) segSet($('aspectSeg'), p.aspect);
  if (p.seconds) $('seconds').value = p.seconds;
  if (p.steps) $('steps').value = p.steps;
  if (p.prompt) $('prompt').value = p.prompt;
  if (p.ref_image_size) $('refSizeSeg').querySelectorAll('button').forEach(b =>
    b.classList.toggle('on', b.dataset.refsize === p.ref_image_size));
  $('sage').checked = !!p.sage;
  $('sparse').checked = !!p.sparse;
  if (p.sparse_tau) $('sparseTau').value = p.sparse_tau;
  $('turbo').checked = !!p.turbo;
  if (p.shift_video) $('shiftV').value = p.shift_video;
  if (p.shift_audio) $('shiftA').value = p.shift_audio;
  setMode(MODE);
  if (p.preset && MODE === 'i2v') {
    setPreset(`${p.preset}:${p.preset_tier || ''}`);
    if (p.preset_canvas === 'image') { PRESET.canvas = 'image'; paintPreset(); }
  }
  echoSize();
}

/* ---------- 模型档位 ---------- */

async function refreshModels() {
  try {
    const j = await api('/api/models');
    MODELS = j.models || {};
    if (META) META.nodes = j.nodes || {};
    renderFxPick(j.embeddings || []);
    $('connDot').className = 'dot ok';
  } catch (e) {
    MODELS = {};
    $('connDot').className = 'dot bad';
  }
  renderModelPick();
  // 清单是异步到的：Turbo 勾选框的可用状态、导演页的说明都靠它，拿到后要再刷一次
  if ($('turbo')) echoSize();
  if ($('dTurbo') && DIR && DIR.plan) echoDirTurbo();
}

function renderModelPick() {
  const slots = [
    [MODE === 'r2v' ? 'unet_ref' : 'unet_flf', 'unet'],
    ['clip', 'clip'], ['vae_video', 'vae_video'], ['vae_audio', 'vae_audio'],
  ];
  // 装了两档（8step / 4step）时得让用户挑，所以 Turbo 开着才把 lora 也列出来
  if ($('turbo') && $('turbo').checked) slots.push([turboSlot(), 'lora']);
  $('modelPick').innerHTML = slots.map(([slotKey, field]) => {
    const meta = META.slots.find(s => s.key === slotKey) || {};
    const files = MODELS[slotKey] || [];
    // 加速 LoRA 里混着当前版本跑不了的档（旧 ComfyUI 上的 PDD）：标出来，并默认选第一个能跑的，
    // 否则下拉按 ComfyUI 的返回顺序排，第一个恰好是它就会被默认选中
    const pick = field === 'lora' ? files.find(f => !turboBad(f)) : null;
    const opts = files.length
      ? files.map(f => {
          const bad = field === 'lora' ? turboBad(f) : '';
          const on = pick ? (f === pick ? ' selected' : '') : '';
          return `<option value="${esc(f)}"${on}>${esc(f)}${bad ? '  ⚠ 要升级 ComfyUI' : ''}</option>`;
        }).join('')
      : '<option value="">（ComfyUI 上没有找到，去检查页看下载指引）</option>';
    return `<div><div class="lb sm">${esc(meta.title || slotKey)}</div>
      <select data-model="${field}">${opts}</select></div>`;
  }).join('');
  $('modelPick').querySelectorAll('select').forEach(s => s.onchange = echoSize);
}

function currentModels() {
  const out = {};
  document.querySelectorAll('[data-model]').forEach(s => {
    if (s.value) out[s.dataset.model] = s.value;
  });
  return out;
}

/* ---------- 素材 ---------- */

function pickFile(kind, cb) {
  const inp = $('filePicker');
  inp.accept = { image: 'image/*', video: 'video/*', audio: 'audio/*' }[kind] || '*/*';
  inp.onchange = async () => {
    const f = inp.files[0];
    inp.value = '';
    if (!f) return;
    toast(`上传中：${f.name} …`);
    try {
      const r = await fetch(
        `/api/upload?filename=${encodeURIComponent(f.name)}&kind=${kind}`,
        { method: 'POST', body: f });
      const j = await r.json();
      if (j.error) throw new Error(j.error);
      toast(j.note || '已上传');
      cb(j);
    } catch (e) { toast('上传失败：' + e.message, true); }
  };
  inp.click();
}

function setFrame(key, f) {
  FRAMES[key] = f;
  if (key === 'first_frame' && !f.w) {
    // 「跟随原图」画幅要原图尺寸：从预览图读，读到后刷新一次规格
    const im = new Image();
    im.onload = () => { if (FRAMES.first_frame === f) { f.w = im.naturalWidth; f.h = im.naturalHeight; echoSize(); } };
    im.src = f.preview;
  }
  const el = $(key === 'first_frame' ? 'slotFirst' : 'slotLast');
  el.classList.add('filled');
  el.innerHTML = `<img src="${f.preview}" alt=""><button class="x">×</button>`;
  el.querySelector('.x').onclick = e => { e.stopPropagation(); clearFrame(key); };
}

/* 配音驱动槽位：有就显示文件名（再点一下清掉），没有就是「＋ 配音」 */
function setGuide(f) {
  GUIDE = f || null;
  const el = $('slotGuide');
  el.classList.toggle('filled', !!GUIDE);
  el.innerHTML = GUIDE
    ? `<span>🎙 ${esc(GUIDE.name.replace(/^\d+_/, ''))}<span class="sm dim">　点击移除</span></span>`
    : '<span>＋ 配音（TTS / 自录台词 / 一段歌）</span>';
  const ok = !!(META && META.nodes && META.nodes.MiniMaxH3AddGuide);
  if (META && META.nodes && !ok) $('guideHint').textContent = 'ComfyUI 0.33 起才有 AddGuide 节点，升级即得。';
}

function clearFrame(key) {
  FRAMES[key] = null;
  const el = $(key === 'first_frame' ? 'slotFirst' : 'slotLast');
  el.classList.remove('filled');
  el.innerHTML = `<span>＋ ${key === 'first_frame' ? '首帧' : '尾帧'}</span>`;
}

function addRef(kind) {
  const cap = { image: META.limits.max_ref_images, video: META.limits.max_ref_videos,
                audio: META.limits.max_ref_audios }[kind];
  const list = REFS[kind + 's'];
  if (list.length >= cap)
    return toast(`最多 ${cap} 个${kind === 'image' ? '图' : kind === 'video' ? '视频' : '音频'}`, true);
  pickFile(kind, f => { list.push({ ...f, kind, audio: kind === 'video' }); renderRefs(); });
}

/* 官方特效 embeddings（models/embeddings/ 里 minimaxh3_*.safetensors）：装了几个就列几个 */
const FX_ZH = {
  bullet_time: '子弹时间', kiss_camera: '亲吻镜头', truman_show: '楚门的世界', spiral_ascent: '螺旋上升',
  four_seasons: '四季流转', fire_breath: '喷火', storm_magic: '风暴魔法', dark_magic: '暗黑魔法',
  blooming_flowers: '百花盛开', art_is_explosion: '艺术就是爆炸',
};
function renderFxPick(list) {
  const sel = $('fxPick');
  const fx = list.filter(n => /^minimaxh3_/i.test(n)).map(n => n.replace(/\.(safetensors|pt)$/i, ''));
  sel.innerHTML = '<option value="">＋ 特效</option>'
    + fx.map(n => `<option value="${esc(n)}">${esc(FX_ZH[n.replace(/^minimaxh3_/, '')] || n.replace(/^minimaxh3_/, ''))}</option>`).join('');
  sel.disabled = !fx.length;
  sel.title = fx.length
    ? `官方特效 embeddings（装了 ${fx.length} 个）：选一个插进提示词，一个词换一套运镜 / 特效`
    : 'ComfyUI 的 models/embeddings/ 里没有 minimaxh3_*.safetensors —— 去 Comfy-Org/MiniMax-H3 仓库的 embeddings/ 下载';
}

function renderRefs() {
  const L = META ? META.limits : {};
  $('refCount').textContent =
    `${REFS.images.length} 图 / ${L.max_ref_images || 9} · `
    + `${REFS.videos.length} 视频 / ${L.max_ref_videos || 3} · `
    + `${REFS.audios.length} 音频 / ${L.max_ref_audios || 3}`;

  const label = { image: 'Picture', video: 'Video', audio: 'Audio' };
  const parts = [];
  let hasAudio = false;
  ['image', 'video', 'audio'].forEach(kind => {
    REFS[kind + 's'].forEach((f, i) => {
      if (kind === 'audio') hasAudio = true;
      const tag = `${label[kind]} ${i + 1}`;
      const z = kind === 'audio' ? '' : ' class="zoomable" title="点开放大看"';
      const media = kind === 'image' ? `<img src="${f.preview}"${z}>`
        : kind === 'video' ? `<video src="${f.preview}" muted preload="metadata"${z}></video>`
        : `<audio src="${f.preview}" controls></audio>`;
      parts.push(`<div class="refitem" data-kind="${kind}" data-i="${i}">
        ${media}<button class="x">×</button>
        <div class="rtag">${tag}</div>
        ${kind === 'video' ? `<label class="ck2"><input type="checkbox" ${f.audio ? 'checked' : ''}>带音轨</label>` : ''}
      </div>`);
    });
  });
  parts.push('<button class="addslot" id="refAdd">＋</button>');
  const box = $('refImages');
  box.className = 'reflist' + (hasAudio ? ' wide' : '');
  box.innerHTML = parts.join('');
  box.querySelectorAll('.refitem').forEach(el => {
    const kind = el.dataset.kind, i = +el.dataset.i;
    el.querySelector('.x').onclick = () => { REFS[kind + 's'].splice(i, 1); renderRefs(); };
    const ck = el.querySelector('.ck2 input');
    if (ck) ck.onchange = () => { REFS[kind + 's'][i].audio = ck.checked; };
    const z = el.querySelector('.zoomable');
    if (z) z.onclick = () => {
      const f = REFS[kind + 's'][i];
      openZoom({ src: f.preview, kind, title: `${label[kind]} ${i + 1}`, meta: f.name || '' });
    };
  });
  $('refAdd').onclick = () => addRef('image');
}

/* 把索引条目里记录的素材还原到左侧素材区（「复用」用）。
   返回还原的份数；条目根本没记过素材（本功能上线前的旧记录、超分产物）返回 null。
   预览指向 uploads/ 里的同名本地副本；副本被清理只是缩略图空白，不影响重跑——
   出片只认 ComfyUI 端文件名。 */
function restoreAssets(it) {
  if (!('ref_images' in it) && !('first_frame' in it)) return null;
  const asRef = (name, kind, audio) =>
    ({ name, preview: '/uploads/' + encodeURIComponent(name), kind, audio: !!audio });
  REFS = {
    images: (it.ref_images || []).map(n => asRef(n, 'image')),
    videos: (it.ref_videos || []).map(v => asRef(v.file, 'video', v.audio)),
    audios: (it.ref_audios || []).map(n => asRef(n, 'audio')),
  };
  renderRefs();
  ['first_frame', 'last_frame'].forEach(k =>
    it[k] ? setFrame(k, asRef(it[k], 'image')) : clearFrame(k));
  setGuide(it.guide_audio ? asRef(it.guide_audio, 'audio') : null);
  return REFS.images.length + REFS.videos.length + REFS.audios.length
    + (it.first_frame ? 1 : 0) + (it.last_frame ? 1 : 0) + (it.guide_audio ? 1 : 0);
}

/* ---------- 参数打包 ---------- */

function collectParams() {
  const p = {
    mode: MODE,
    prompt: $('prompt').value,
    quality: curQuality(),
    aspect: curAspect(),
    seconds: parseFloat($('seconds').value) || META.limits.default_seconds,
    steps: parseInt($('steps').value) || META.limits.default_steps,
    seed: parseInt($('seed').value) || 0,
    sage: $('sage').checked,
    sparse: $('sparse').checked,
    sparse_tau: parseFloat($('sparseTau').value) || 0,
    turbo: $('turbo').checked,
    turbo_steps: $('turbo').checked ? turboSteps(turboLora()) : 0,
    shift_video: parseFloat($('shiftV').value) || 0,
    shift_audio: parseFloat($('shiftA').value) || 0,
    ref_image_size: curRefSize(),
    models: currentModels(),
  };
  if (MODE === 'i2v') {
    if (FRAMES.first_frame) p.first_frame = FRAMES.first_frame.name;
    if (FRAMES.last_frame && !PRESET) p.last_frame = FRAMES.last_frame.name;
    if (PRESET) {
      p.preset = PRESET.name; p.preset_tier = PRESET.tier; p.preset_canvas = PRESET.canvas;
      if (PRESET.canvas === 'image') [p.width, p.height] = presetCanvas();
    }
  }
  if (MODE === 'r2v') {
    p.ref_images = REFS.images.map(f => f.name);
    p.ref_videos = REFS.videos.map(f => ({ file: f.name, audio: !!f.audio }));
    p.ref_audios = REFS.audios.map(f => f.name);
  }
  if (GUIDE) p.guide_audio = GUIDE.name;
  // dir 由服务端按当前项目补，页面不去拼服务端路径
  if (CHAIN) p.chain = { slot: CHAIN.slot, ctx: CHAIN.ctx };
  return p;
}

/* 提交前先自己拦一道：后端不校验空提示词，直接提交等于白占几分钟显卡 */
function genBlockers(p) {
  const bad = [];
  if (!(p.prompt || '').trim()) bad.push('提示词是空的 —— H3 靠它决定画面、台词和声音，不能不填。');
  if (p.preset && !p.first_frame)
    bad.push('效果预设要一张照片 —— 放进「首帧」槽位，尾帧会自动用同一张。');
  else if (p.mode === 'i2v' && !p.first_frame && !p.last_frame)
    bad.push('图生至少要给首帧或尾帧其中一张。');
  if (p.preset) {
    const miss = presetMissing(p.preset, p.preset_tier);
    if (miss.length) bad.push(`ComfyUI 上缺 ${miss.join('、')}，去「环境自检」页一键下载后再跑。`);
  }
  if (p.mode === 'r2v' && !(p.ref_images || []).length
      && !(p.ref_videos || []).length && !(p.ref_audios || []).length)
    bad.push('参考生至少要带 1 份参考素材（图 / 视频 / 音频）。');
  return bad;
}

function doGenerate() {
  const p = collectParams();
  const bad = genBlockers(p);
  if (bad.length) {
    return modal('还不能跑', bad.map(x => `<p>${esc(x)}</p>`).join('')
      + '<p class="hint">补齐之后再点「生成」。</p>',
      [{ label: '知道了', primary: true, onClick: () => { $('prompt').focus(); return true; } }]);
  }

  const q = META.sizes[p.quality], pre = presetMeta();
  const t = pre ? presetCanvas() : (q.table[p.aspect] || []);
  const nSteps = pre ? (pre.tiers[PRESET.tier].turbo ? turboSteps(turboLora()) : pre.base.steps)
    : p.steps;
  const nSecs = pre ? pre.base.seconds : p.seconds;
  const refs = p.mode === 'r2v'
    ? `${(p.ref_images || []).length} 图 · ${(p.ref_videos || []).length} 视频 · ${(p.ref_audios || []).length} 音频`
    : p.mode === 'i2v'
      ? (pre ? '首帧 = 尾帧（同一张）'
         : [p.first_frame ? '首帧' : '', p.last_frame ? '尾帧' : ''].filter(Boolean).join(' + '))
      : '—';
  const secTxt = CHAIN
    ? `${(chainLength(p.seconds, CHAIN.ctx)[1] / META.fps).toFixed(2)} 秒（接力段只能取离散值）`
    : `${nSecs} 秒`;
  modal('开始生成', `
    <div class="spec" style="margin-top:0">
      <span>玩法</span><span>${esc(META.modes[p.mode].label)}${
        CHAIN ? ' · 接力' : ''}${pre ? ` · ${esc(pre.label)}（${esc(pre.tiers[PRESET.tier].label)}）` : ''}</span>
      ${CHAIN ? `<span>接续自</span><span>${esc(CHAIN.title)}（槽位 ${CHAIN.slot}）· 钉 ${CHAIN.ctx} 帧</span>` : ''}
      <span>参考素材</span><span>${esc(refs)}</span>
      <span>提示词</span><span>${esc($('wordCount').textContent)} · ${p.prompt.length} 字</span>
      <span>规格</span><span>${t[0]}×${t[1]} · ${esc(secTxt)} · ${nSteps} 步${pre ? ' · 无声' : ''}</span>
      <span>种子</span><span>${p.seed || '随机'}</span>
      <span>预计</span><span>${esc($('genEta').textContent.replace('≈ ', ''))}</span>
    </div>
    ${CHAIN ? `<div class="note">接力段的提示词要把<b>光线、亮度、机位、景别照抄上一段</b>写死，
      别写「开头静默」，也别写与上一段矛盾的人物安排 —— 模型会叠加而不是替换。</div>` : ''}
    <p class="hint">跑起来后显卡被占着，导演页要等它跑完；中途可以「中断」。</p>`,
    [{ label: '取消', onClick: () => true },
     { label: '开跑', primary: true, onClick: () => {
        api('/api/generate', p)
          .then(() => { toast('已提交，开始生成'); pollJob(true); })
          .catch(e => toast(e.message, true));
        return true;
      } }]);
}

/* ---------- 运行条 ---------- */

let runbarOwner = '';

function showRun(owner, o) {
  runbarOwner = owner;
  const bar = $('runbar');
  const was = bar.hidden;
  bar.hidden = false;
  $('runFill').style.width = (o.pct || 0) + '%';
  $('runStage').textContent = o.stage || '';
  $('runStage').className = 'stage ' + (o.cls || 'run');
  $('runStep').textContent = o.step || '';
  $('runTime').textContent = o.time || '';
  $('runWhat').textContent = o.what || '';
  // 切项目不再拦弹窗，那运行条就得自己说清在跑谁 —— 只在"跑的不是你正看的
  // 那个项目"时才显示，避免平时重复一遍标题栏已有的信息
  const p = $('runProj'), other = o.project && o.project !== PROJECT;
  p.hidden = !other;
  if (other) {
    p.textContent = `📁 ${o.project}`;
    p.onclick = () => setProject(o.project);
  }
  // 软停只对导演任务有意义（生成页是单条，没有"下一段"可言）
  const pa = $('runPause');
  pa.hidden = owner !== 'dir';
  if (!pa.hidden) {
    const soft = o.stopping === 'soft';
    pa.textContent = soft ? '这段跑完就停 ✓' : '跑完这段就停';
    pa.disabled = !!o.stopping;
    pa.classList.toggle('mute', soft);
  }
  if (o.stopping === 'hard') $('runStop').textContent = '正在中断…';
  if (was) syncStick();
}
function hideRun(owner) {
  if (runbarOwner && runbarOwner !== owner) return;
  if ($('runbar').hidden) return;
  $('runbar').hidden = true;
  runbarOwner = '';
  syncStick();
}

/* 失败常驻条：给按顺序的解法，不自动消失 */
let failFrom = '', failRaw = '';

function failAdvice(msg) {
  const m = String(msg || '');
  if (/out of memory|OOM|CUDA error/i.test(m))
    return '试这三条，从上往下：画质切「标准」；时长缩短；主模型换 _pruned_ 剪枝档。';
  if (/refus|timed? ?out|connect|Connection|Max retries/i.test(m))
    return '像是连不上 ComfyUI —— 确认它还开着（跑大模型时崩过？），然后重试。';
  if (/not found|没有找到|missing|无法加载/i.test(m))
    return '缺文件或节点。去「检查」页看是哪一项没就位。';
  return '看完整日志里的最后几行，多半已经写清原因了。';
}

function showFail(from, title, raw) {
  if (!$('failBar').hidden && failRaw === raw) return;
  failFrom = from; failRaw = raw || title;
  $('failTitle').textContent = title;
  $('failTip').textContent = failAdvice(raw || title);
  $('failBar').hidden = false;
  syncStick();
}
function hideFail(from) {
  if (from && failFrom && failFrom !== from) return;
  if ($('failBar').hidden) return;
  $('failBar').hidden = true;
  failFrom = ''; failRaw = '';
  syncStick();
}
$('failClose').onclick = () => hideFail();
$('failCopy').onclick = () => copy(failRaw, '报错已复制');
$('failLog').onclick = () => {
  if (failFrom === 'dir') { switchTab('dir'); $('dLogBox').open = true; }
  else { switchTab('gen'); $('logBox').open = true; $('logBox').scrollIntoView({ block: 'center' }); }
};

/* ---------- 生成任务进度 ---------- */

async function pollJob(force) {
  clearTimeout(jobTimer);
  let j;
  try { j = await api('/api/job'); } catch (e) { jobTimer = setTimeout(pollJob, 3000); return; }

  const pct = j.max_step ? Math.min(100, j.step / j.max_step * 100) : (j.running ? 8 : 0);
  $('jobLog').textContent = (j.logs || []).join('\n') + (j.error ? '\n\n' + j.error : '');
  $('jobLog').scrollTop = 1e6;
  $('btnGen').hidden = j.running;
  $('btnStop').hidden = !j.running;

  if (j.running) {
    const q = META.sizes[curQuality()], t = q.table[curAspect()];
    showRun('gen', {
      pct, stage: j.stage, cls: 'run',
      step: j.max_step && j.step ? `${j.step} / ${j.max_step} 步` : '',
      time: j.elapsed ? `已用 ${fmtDur(j.elapsed)}` : '',
      what: t ? `${t[0]}×${t[1]}` : '',
    });
  } else if (runbarOwner === 'gen') hideRun('gen');

  if (j.error && !j.running) showFail('gen', `${j.stage || '生成'} · ${j.error.split('\n')[0]}`, j.error);
  else if (!j.error) hideFail('gen');

  if (j.error && !pollJob._toldErr) { pollJob._toldErr = j.error; $('logBox').open = true; }
  if (!j.error) pollJob._toldErr = '';
  if (!j.running && pollJob._was) loadGallery();
  pollJob._was = j.running;
  syncGenBlock();
  jobTimer = setTimeout(pollJob, j.running ? 1200 : 5000);
}

/* 生成按钮的拦截：缺件、或显卡被导演页占着 —— 禁用必须给原因和去处 */
let ENV_MISS = [];

function syncGenBlock() {
  const busy = runbarOwner === 'dir';
  const blocked = busy || ENV_MISS.length;
  $('btnGen').disabled = !!blocked;
  $('genBlock').hidden = !blocked;
  if (!blocked) return;
  if (busy) {
    $('genBlock').innerHTML =
      `<span style="color:var(--a800)">导演正在批量出片，生成页要等它跑完 —— 两边共用同一张显卡。</span>
       <span class="link" id="genGoDir">去看进度 →</span>`;
    $('genGoDir').onclick = () => switchTab('dir');
  } else {
    $('genBlock').innerHTML =
      `<span style="color:var(--a800)">缺「${esc(ENV_MISS.slice(0, 2).join('」「'))}」`
      + `${ENV_MISS.length > 2 ? ` 等 ${ENV_MISS.length} 项` : ''}。</span>
       <span class="link" id="genGoEnv">去检查页下载 →</span>`;
    $('genGoEnv').onclick = () => switchTab('env');
  }
}

/* ---------- 项目 ---------- */

function renderProjects() {
  $('projName').textContent = PROJECT || '默认项目';
  const q = ($('projSearch').value || '').trim().toLowerCase();
  const list = PROJECTS.filter(p => !q || p.name.toLowerCase().includes(q));
  $('projList').innerHTML = list.length ? list.map(p =>
    `<button class="pr${p.name === PROJECT ? ' on' : ''}" data-p="${esc(p.name)}">
       <span class="sq"></span><span class="n">${esc(p.name)}</span>
       <span class="c">${p.count} 条</span></button>`).join('')
    : '<div style="padding:14px 12px;font-size:12.5px" class="dim">没有匹配的项目</div>';
  $('projList').querySelectorAll('[data-p]').forEach(b => b.onclick = () => {
    hidePop();
    const to = b.dataset.p;
    if (to === PROJECT) return;
    // 切项目是纯前端动作：只换本浏览器在看的项目，不碰服务端，也不打断任务 ——
    // 产物落在哪个项目，在任务启动那一刻就定死了。运行条会一直挂着并写明在跑谁，
    // 所以这里不用再拦一道弹窗问「要不要中断」。
    setProject(to);
    toast(`已切到「${to}」`);
  });
}

/* 换本浏览器在看的项目。不发请求 —— 服务端已经不关心「当前项目」了。 */
function setProject(name) {
  PROJECT = name;
  try { localStorage.setItem('h3project', name); } catch (e) { }
  renderProjects();
  loadGallery();
  // 一个项目一部片子：素材库和方案都跟着项目走，切项目要整个换掉
  if (DIR) loadDirector();
  if (typeof CV !== 'undefined') CV.onProject();
}

/* 建 / 改名 / 删这类真的动文件夹的操作才发请求 */
async function projectAction(action, name, newName) {
  const j = await api('/api/project', { action, name, new_name: newName });
  PROJECTS = j.items || [];
  const names = PROJECTS.map(p => p.name);
  const want = action === 'create' ? name
    : action === 'rename' ? newName
    : names.includes(PROJECT) ? PROJECT : (names[0] || j.current);
  setProject(want);
}

function showPop() {
  const pop = $('projPop'), r = $('btnProj').getBoundingClientRect();
  pop.hidden = false;
  pop.style.left = Math.max(8, Math.min(r.left, innerWidth - 348)) + 'px';
  pop.style.top = (r.bottom + 6) + 'px';
  $('projSearch').value = '';
  renderProjects();
  $('projSearch').focus();
}
function hidePop() { $('projPop').hidden = true; }
$('btnProj').onclick = e => { e.stopPropagation(); $('projPop').hidden ? showPop() : hidePop(); };
$('projSearch').oninput = renderProjects;
document.addEventListener('click', e => {
  if (!$('projPop').hidden && !$('projPop').contains(e.target) && e.target !== $('btnProj'))
    hidePop();
});

$('btnNewProj').onclick = () => {
  hidePop();
  modal('新建项目',
    `<div class="field"><label class="fl">项目名</label>
       <input id="newProjName" placeholder="例：客户A-春季短片"></div>
     <p class="hint">会在 outputs/ 下建同名文件夹。建完自动切过去，参数沿用当前这一套。</p>`,
    [{ label: '取消', onClick: () => true },
     { label: '建好并切过去', primary: true, onClick: () => {
        const v = $('newProjName').value.trim();
        if (!v) { toast('项目名不能为空', true); return false; }
        if (PROJECTS.some(p => p.name === v)) { toast('已有同名项目', true); return false; }
        projectAction('create', v).then(() => toast(`已创建并切到「${v}」`))
          .catch(e => toast(e.message, true));
      } }]);
};

$('btnRenameProj').onclick = () => {
  hidePop();
  modal('重命名项目',
    `<div class="field"><label class="fl">项目名</label>
       <input id="renameProj" value="${esc(PROJECT)}"></div>
     <p class="hint">文件夹会一起改名，里面的视频和索引不动。</p>`,
    [{ label: '取消', onClick: () => true },
     { label: '改名', primary: true, onClick: () => {
        const v = $('renameProj').value.trim();
        if (!v) { toast('项目名不能为空', true); return false; }
        if (v === PROJECT) return true;
        if (PROJECTS.some(p => p.name === v)) { toast('已有同名项目', true); return false; }
        projectAction('rename', PROJECT, v).then(() => toast('已改名'))
          .catch(e => toast(e.message, true));
      } }]);
};

$('btnDelProj').onclick = () => {
  hidePop();
  const me = PROJECTS.find(p => p.name === PROJECT) || { count: 0 };
  const clips = ((DIR && DIR.plan && DIR.plan.clips) || []).length;
  const pool = ((DIR && DIR.plan && DIR.plan.pool) || []).length;
  modal(`删除「${PROJECT}」？`,
    `<div class="note">这个文件夹会被整个删掉，无法恢复：
       <div class="num" style="margin-top:6px;font-size:12.5px">
         ${me.count} 条视频${clips ? ` · ${clips} 段分镜方案` : ''}${pool ? ` · ${pool} 份素材说明` : ''}</div>
     </div>
     <div class="field" style="margin-top:14px"><label class="fl">确认请输入项目名</label>
       <input id="delConfirm" placeholder="${esc(PROJECT)}"></div>`,
    [{ label: '取消', onClick: () => true },
     { label: '删除', primary: true, disabled: true, onClick: () =>
        projectAction('delete', PROJECT).then(() => toast('已删除'))
          .catch(e => toast(e.message, true)) }]);
  const inp = $('delConfirm'), btn = $('mfoot').querySelector('.act');
  inp.oninput = () => { btn.disabled = inp.value.trim() !== PROJECT; };
};

/* ---------- 画廊 ---------- */

let GALLERY = [];

function openUpscale(it) {
  const u = (META && META.upscale) || { resolutions: [], default: '1440' };
  const rg = u.regen || { tiers: [], resolutions: [] };
  const dits = (MODELS.seedvr2_dit || []);
  const vaes = (MODELS.seedvr2_vae || []);
  const seedOk = dits.length && vaes.length;
  // H3 重绘（实验）：LoRA + 放大器权重 + 放大器节点 + 文生/图生主模型，四样齐了才能用
  const regenOk = !!((MODELS.regen_lora || []).length && (MODELS.regen_upscaler || []).length
    && (MODELS.unet_flf || []).length && ((META.nodes || {})[rg.node]));
  // ReCaVSR：节点 + 主模型 + FlashDecoder + prompt 四样齐了才能用；装了就当默认引擎（快约 10 倍）
  const rc = u.recavsr || { resolutions: [], default: '1440' };
  const rcvOk = !!((MODELS.recavsr_dit || []).length && (MODELS.recavsr_decoder || []).length
    && (MODELS.recavsr_prompt || []).length && ((META.nodes || {})[rc.node]));
  const defEng = rcvOk ? 'recavsr' : (seedOk ? 'seedvr2' : 'h3regen');
  if (!seedOk && !regenOk && !rcvOk) {
    return modal('还没装超分模型', `
      <p>超分要用 SeedVR2 的主模型和 VAE，去「检查」页按提示下载即可
      （<b>不用装任何插件</b>，ComfyUI 自带节点）。</p>
      <div class="note">注意认准 <b>Comfy-Org/seedvr2</b> 这个仓库 ——
      网上另有一套第三方 CLI 用的 SeedVR2 权重，ComfyUI 加载不了。</div>
      <p class="hint">另有快引擎「ReCaVSR」（要装它的节点，10 秒片到 2K 约 1 分钟）和实验引擎「H3 重绘」，
      要的模型和节点也在「检查」页。</p>`,
      [{ label: '知道了', primary: true, onClick: () => switchTab('env') }]);
  }
  // 没指定就用 7B 非 sharp：实测面部最自然，且只比 3B 慢约 15%
  const prefer = dits.find(n => /7b/i.test(n) && !/sharp/i.test(n)) || dits[0];
  const opts = (list, def) => list.map(r =>
    `<option value="${r.key}"${r.key === def ? ' selected' : ''}>${esc(r.label)}</option>`).join('');
  const ditOpts = dits.map(n =>
    `<option value="${esc(n)}"${n === prefer ? ' selected' : ''}>${esc(n)}</option>`).join('');

  modal('AI 超分', `
    <p>把 <b>${esc(it.file)}</b>（${esc(it.size || '')}）放大。源片不动，结果作为新条目进画廊。</p>
    <div class="field"><label class="fl">引擎</label>
      <select id="upEng">
        <option value="recavsr"${defEng === 'recavsr' ? ' selected' : ''}${rcvOk ? '' : ' disabled'}>ReCaVSR（快 · 约快 10 倍）${rcvOk ? '' : ' — 未安装'}</option>
        <option value="seedvr2"${defEng === 'seedvr2' ? ' selected' : ''}${seedOk ? '' : ' disabled'}>SeedVR2（最锐 · 画面有字选它）${seedOk ? '' : ' — 未安装'}</option>
        <option value="h3regen"${defEng === 'h3regen' ? ' selected' : ''}${regenOk ? '' : ' disabled'}>H3 重绘（实验 · 用 H3 重画细节）${regenOk ? '' : ' — 未安装'}</option>
      </select></div>
    <div id="upRcv" hidden>
      <div class="field"><label class="fl">目标分辨率</label>
        <select id="upRcRes">${opts(rc.resolutions, rc.default)}</select></div>
      <div class="note">单步流式超分，片子多长都不爆内存；人脸不换人，比 SeedVR2 略软一点。
        多镜头的片子会自动按切点分段超、再无缝拼回，原音轨原样装回。
        <b>画面里有字（招牌 / 界面 / 图标标签）会糊</b>，那种片子换 SeedVR2。</div>
    </div>
    <div id="upSeed">
      <div class="field"><label class="fl">目标分辨率</label>
        <select id="upRes">${opts(u.resolutions, u.default)}</select></div>
      <div class="field"><label class="fl">模型</label>
        <select id="upDit">${ditOpts}</select></div>
    </div>
    <div id="upRegen" hidden>
      <div class="field"><label class="fl">档位</label>
        <select id="upTier">${opts(rg.tiers, rg.default_tier)}</select></div>
      <div class="field"><label class="fl">目标分辨率</label>
        <select id="upRgRes">${opts(rg.resolutions, rg.default)}</select></div>
      <div class="note">先放大 latent、再用 H3 去噪两三步把细节重画出来。和 SeedVR2 比：
        <b>人脸不如 SeedVR2 锐利忠实</b>，布料 / 墙面 / 铠甲纹理多一些。
        锁了人物的正片用 SeedVR2；空镜、远景、物件可以试这个。</div>
    </div>
    <p class="hint num" id="upHint"></p>`,
    [{ label: '取消', onClick: () => true },
    { label: '开始超分', primary: true, onClick: () => {
        const eng = $('upEng').value;
        api('/api/upscale', eng === 'h3regen'
          ? { file: it.file, engine: 'h3regen', tier: $('upTier').value, resolution: $('upRgRes').value }
          : eng === 'recavsr'
            ? { file: it.file, engine: 'recavsr', resolution: $('upRcRes').value }
            : { file: it.file, resolution: $('upRes').value, model: $('upDit').value },
        ).then(() => { toast('超分已开始，进度看顶部运行条'); pollJob(); })
          .catch(e => toast('启动失败：' + e.message, true));
        return true;
      } }]);

  const hint = () => {
    const eng = $('upEng').value, regen = eng === 'h3regen';
    $('upSeed').hidden = eng !== 'seedvr2'; $('upRegen').hidden = !regen; $('upRcv').hidden = eng !== 'recavsr';
    if (eng === 'recavsr') {
      const r = rc.resolutions.find(x => x.key === $('upRcRes').value) || {};
      const frames = it.length || Math.round((it.seconds || 5) * 24);
      const secs = 15 + frames / (r.fps || 4);
      $('upHint').textContent = `${r.hint || ''}　这条预计约 ${secs < 90 ? Math.round(secs) + ' 秒' : Math.round(secs / 60) + ' 分钟'}`
        + `（按 RTX 4090 估的，你的卡更慢就按比例往上加）。`;
      return;
    }
    if (regen) {
      const t = rg.tiers.find(x => x.key === $('upTier').value) || {};
      const r = rg.resolutions.find(x => x.key === $('upRgRes').value) || {};
      $('upHint').textContent = `${t.hint || ''}　${r.eta || ''}（5 秒片）。`;
      return;
    }
    const r = u.resolutions.find(x => x.key === $('upRes').value) || {};
    const frames = it.length || Math.round((it.seconds || 5) * 24);
    const is7b = /7b/i.test($('upDit').value);
    const RATES = { 1080: is7b ? 0.55 : 0.62, 1440: is7b ? 0.34 : 0.38, 2160: is7b ? 0.150 : 0.168 };
    const mins = frames / (RATES[r.short] || 0.15) / 60;
    $('upHint').textContent =
      `${r.hint || ''}　预计 ${Math.max(1, Math.round(mins * 0.7))}–${Math.round(mins * 1.5) + 1} 分钟`
      + `（按 RTX 4090 估的，你的卡更慢就按比例往上加）。`;
  };
  ['upEng', 'upRes', 'upDit', 'upTier', 'upRgRes', 'upRcRes'].forEach(id => { if ($(id)) $(id).onchange = hint; });
  hint();
}

async function loadGallery() {
  $('gallery').className = 'skel';
  $('gallery').innerHTML = Array(3).fill(
    '<div><div class="ph"></div><div class="ln"></div><div class="ln s"></div><div class="ln s"></div></div>').join('');
  let j = { items: [] };
  try { j = await api('/api/gallery'); } catch (e) { }
  GALLERY = j.items || [];
  if (j.projects) {
    PROJECTS = j.projects;
    // 本地已经选好了就别被服务端的默认值盖掉；只有第一次进来（或选的项目
    // 已经被删了）才接受服务端给的
    const names = PROJECTS.map(p => p.name);
    if (!PROJECT || !names.includes(PROJECT)) {
      PROJECT = names.includes(j.project) ? j.project : (names[0] || j.project);
      try { localStorage.setItem('h3project', PROJECT); } catch (e) { }
      if (typeof CV !== 'undefined') CV.onProject();
    }
    renderProjects();
  }
  renderGallery();
}

function galRows(it) {
  const up = it.upscaled;
  const tier = it.models && /pruned/.test(it.models.unet || '') ? '剪枝档' : '全参数';
  // 「时间」是出片**完成**的时刻（文件名里的时间戳才是提交那一刻）。
  // 放进表格而不是标题行：标题一长就把它挤到第二行，卡片高度参差不齐。
  return up
    ? [['时长', `${it.seconds} s${it.length ? ` · ${it.length} 帧` : ''}`],
       ['规格', it.size || '—'],
       ['模型', up.model || 'seedvr2'],
       ['耗时', it.secs ? fmtDur(it.secs) : '—'],
       ['时间', it.at || '—']]
    : [['时长', `${it.seconds} s${it.length ? ` · ${it.length} 帧` : ''}`],
       ['规格', `${it.size} · ${it.steps} 步${it.turbo
         ? (isPika((it.models || {}).lora) ? ' · Pika' : ' · Turbo') : ''}${it.sparse ? ' · 稀疏' : ''}${
         it.preset && (META.presets || {})[it.preset] ? ' · ' + META.presets[it.preset].label : ''}`],
       ['模型', `${(it.mode || '').replace('r2v', 'ref2va').replace('i2v', 'fl2va').replace('t2v', 'fl2va')} ${tier}${it.sage ? ' · 加速' : ''}`],
       ['耗时', it.secs ? fmtDur(it.secs) : '—'],
       ['时间', it.at || '—'],
       ['种子', String(it.seed)]];
}

/* 只有存了 latent 槽位的原生片子能被接续；超分产物和旧片子没有槽位 */
function chainBtn(it, i) {
  if (it.upscaled || !it.slot) return '';
  const on = CHAIN && CHAIN.slot === it.slot;
  return `<button class="link${on ? ' pinned' : ''}" data-chain="${i}"
    title="钉住这条末尾，让下一条从它的真实运动里长出来">${on ? '✓ 已钉住' : '接续'}</button>`;
}

function renderGallery() {
  const gal = $('gallery');
  $('galCount').textContent = GALLERY.length
    ? `${GALLERY.length} 条 · 合计 ${fmtDur(GALLERY.reduce((s, x) => s + (x.seconds || 0), 0))}`
    : '还没有';
  if (GALLERY.length) delete $('galViewSeg').dataset.disabled;
  else $('galViewSeg').dataset.disabled = '1';
  const dir = encodeURIComponent(PROJECT || '默认项目');

  if (!GALLERY.length) {
    gal.className = '';
    gal.innerHTML = `<div class="empty">
      <div class="mk"></div>
      <h3>「${esc(PROJECT || '默认项目')}」还没出过片</h3>
      <p>左边写好提示词点「生成」就行。想一次做完整支片子，去导演页贴剧本，
         它会自己拆分镜、逐段出片、拼成片。</p>
      <div class="acts">
        <button class="act" id="emptyGen">▶ 用当前参数生成</button>
        <button class="mini" id="emptyDir">去导演页</button>
        <button class="link" id="emptyTips">看写法示例</button>
      </div></div>`;
    $('emptyGen').onclick = doGenerate;
    $('emptyDir').onclick = () => switchTab('dir');
    $('emptyTips').onclick = () => { $('btnTips').click(); $('tips').scrollIntoView({ block: 'center' }); };
    return;
  }

  if (GALVIEW === 'list') {
    gal.className = 'gallery list';
    gal.innerHTML =
      `<div class="grow head"><span></span><span>标题</span><span>时长</span><span>规格</span>
        <span>模型档</span><span>耗时</span><span>种子</span><span></span></div>`
      + GALLERY.map((it, i) => {
        const url = `/outputs/${dir}/${encodeURIComponent(it.file)}`;
        const up = it.upscaled;
        const tier = it.models && /pruned/.test(it.models.unet || '') ? '剪枝档' : '全参数';
        return `<div class="grow">
          <video class="th" src="${url}#t=0.1" preload="metadata" muted></video>
          <span class="nm">${esc(up ? up.label : it.mode_label)}
            ${up ? '<span class="tag accent">超分</span>' : ''}</span>
          <span class="num">${it.seconds} s</span>
          <span class="num">${esc(it.size)}</span>
          <span>${esc(up ? (up.model || 'seedvr2') : tier)}</span>
          <span class="num">${it.secs ? esc(fmtDur(it.secs)) : '—'}</span>
          <span class="sd">${esc(up ? '—' : String(it.seed))}</span>
          <span class="acts">
            <a class="link" href="${url}" download="${esc(it.file)}">下载</a>
            <button class="link" data-prompt="${i}">提示词</button>
            <button class="link" data-reuse="${i}">复用</button>
            ${up ? '' : `<button class="link" data-upscale="${i}">超分</button>`}
            ${chainBtn(it, i)}
            <button class="link mute" data-del="${esc(it.file)}">删除</button>
          </span></div>`;
      }).join('');
    bindGalActions();
    return;
  }

  // 一批片子的画幅通常一致；竖片就把列收窄一点，免得一行只摆得下两条
  gal.className = 'gallery' + (isPortrait(GALLERY[0] && GALLERY[0].size) ? ' portrait' : '');
  gal.innerHTML = GALLERY.map((it, i) => {
    const url = `/outputs/${dir}/${encodeURIComponent(it.file)}`;
    const up = it.upscaled;
    const ar = `aspect-ratio:${arOf(it.size)}`;
    // 超分产物多是 HEVC（hvc1）：Chrome / Safari / Harness 在 Mac 上能硬解，放不了的浏览器退回占位块
    const media = `<video src="${url}#t=0.1" style="${ar}" controls preload="metadata"`
      + (up ? ` data-fallback="超分产物 · ${esc(it.size || '')} · 浏览器播不了 HEVC，下载后看"` : '')
      + `></video>`;
    return `<div class="gitem">
      <div class="thumb">${media}
        <span class="idx">${String(GALLERY.length - i).padStart(2, '0')}</span></div>
      <div class="body">
        <div class="gtitle"><b>${esc(up ? up.label : it.mode_label)}</b>
          ${up ? '<span class="tag accent">超分</span>' : ''}</div>
        <div class="spec">${galRows(it).map(([k, v]) =>
          `<span>${esc(k)}</span><span>${esc(v)}</span>`).join('')}</div>
        <div class="acts" style="margin-top:10px">
          <a class="link" href="${url}" download="${esc(it.file)}">下载</a>
          <button class="link" data-prompt="${i}">提示词</button>
          <button class="link" data-reuse="${i}">复用</button>
          ${up ? '' : `<button class="link" data-upscale="${i}">超分</button>`}
          ${chainBtn(it, i)}
          <button class="link mute" style="margin-left:auto" data-del="${esc(it.file)}">删除</button>
        </div>
      </div></div>`;
  }).join('')
  + (runbarOwner === 'gen' ? `<div class="running-card"><div>
      <div class="mk"></div>
      <div style="font-size:13px;font-weight:600">正在生成第 ${GALLERY.length + 1} 条</div>
      <div class="sm dim num" style="margin-top:4px">${esc($('runStep').textContent)} · ${esc($('runTime').textContent)}</div>
    </div></div>` : '');
  gal.querySelectorAll('video[data-fallback]').forEach(v => v.addEventListener('error', () => {
    const d = document.createElement('div');
    d.className = 'pl';
    d.style.cssText = v.style.cssText;
    d.textContent = v.dataset.fallback;
    v.replaceWith(d);
  }, { once: true }));
  bindGalActions();
}

function bindGalActions() {
  const gal = $('gallery');
  gal.querySelectorAll('[data-del]').forEach(b => b.onclick = () =>
    modal('删除这条视频？', `<p>文件 <b>${esc(b.dataset.del)}</b> 会被删除，无法恢复。</p>`,
      [{ label: '取消', onClick: () => true },
      { label: '删除', primary: true, onClick: () =>
          api('/api/delete', { file: b.dataset.del }).then(loadGallery)
            .catch(e => toast(e.message, true)) }]));

  gal.querySelectorAll('[data-prompt]').forEach(b => b.onclick = () => {
    const it = GALLERY[+b.dataset.prompt];
    modal('这条视频的提示词',
      `<pre>${esc(it.prompt || '（空）')}</pre>
       <div class="acts num" style="margin-top:10px;color:var(--n700);font-weight:400">
         <span>${(it.prompt || '').length} 字</span>
         <span>seed ${esc(String(it.seed))}</span><span>${it.steps} 步</span></div>`,
      [{ label: '复制', onClick: () => copy(it.prompt || '') },
      { label: '填回左边', primary: true, onClick: () => {
          $('prompt').value = it.prompt || ''; countWords(); toast('已填回提示词'); } }],
      { wide: true });
  });

  gal.querySelectorAll('[data-upscale]').forEach(b => b.onclick = () =>
    openUpscale(GALLERY[+b.dataset.upscale]));

  gal.querySelectorAll('[data-chain]').forEach(b => b.onclick = () => {
    const i = +b.dataset.chain, it = GALLERY[i];
    if (CHAIN && CHAIN.slot === it.slot) return clearChain();
    setChain(it, i);
  });

  gal.querySelectorAll('[data-reuse]').forEach(b => b.onclick = () => {
    const it = GALLERY[+b.dataset.reuse];
    dropPreset();
    $('prompt').value = it.prompt || '';
    $('seconds').value = it.seconds; $('steps').value = it.steps; $('seed').value = it.seed;
    if (it.quality) segSet($('qualitySeg'), it.quality);
    if (it.aspect) segSet($('aspectSeg'), it.aspect);
    if (it.ref_image_size) $('refSizeSeg').querySelectorAll('button').forEach(x =>
      x.classList.toggle('on', x.dataset.refsize === it.ref_image_size));
    $('sage').checked = !!it.sage;
    $('sparse').checked = !!it.sparse;
    if (it.sparse_tau) $('sparseTau').value = it.sparse_tau;
    $('turbo').checked = !!it.turbo;
    const n = restoreAssets(it);
    setMode(it.mode);
    // 加速档也还原（装了好几档时，别让「复用」悄悄换成默认那一档）
    const ls = document.querySelector('[data-model="lora"]');
    const want = (it.models || {}).lora;
    if (ls && want && [...ls.options].some(o => o.value === want)) ls.value = want;
    if (it.preset && it.mode === 'i2v') {
      setPreset(`${it.preset}:${it.preset_tier || ''}`);
      PRESET.canvas = it.preset_canvas === 'image' ? 'image' : 'square';
      paintPreset();
    }
    echoSize(); countWords();
    toast(n === null
      ? '参数已填回。这条是没记素材的旧记录，参考素材要手动重新挂'
      : `参数已填回${n ? `，${n} 份参考素材也还原了` : ''}。种子也复用了，想换一版就把种子改回 0`);
    $('prompt').scrollIntoView({ block: 'center', behavior: 'smooth' });
  });
}

/* ---------- 环境自检 ---------- */

async function loadEnv() {
  let r;
  try { r = await api('/api/env'); } catch (e) {
    $('envHero').innerHTML = `<div class="envhero"><div>
      <div class="kicker">环境自检</div><h2>检查失败</h2></div>
      <div class="sys">${esc(e.message)}</div></div>`;
    $('connDot').className = 'dot bad';
    showConnBanner(true, `${CFG.comfyui_url || '（未设置地址）'} 没有响应：${e.message}`,
                   (r && r.suggest) || []);
    return;
  }
  ENV = r;
  $('connDot').className = 'dot ' + (r.connected ? (r.ok ? 'ok' : 'warn') : 'bad');
  showConnBanner(!r.connected,
    (r.suggest || []).length
      ? `${CFG.comfyui_url || '（未设置地址）'} 没有响应，但本机探到了正在跑的 ComfyUI。`
      : `${CFG.comfyui_url || '（未设置地址）'} 没有响应。核对端口；跨机器要给 ComfyUI 加 --listen。`,
    r.suggest);

  const s = r.system || {};
  $('vramTxt').textContent = s.vram_total
    ? `显存 ${((s.vram_total - (s.vram_free || 0)) / 1e9).toFixed(0)} / ${(s.vram_total / 1e9).toFixed(0)} GB` : '';
  // 只有连上、且确实还占着显存时才给这个按钮——已经腾空了就别晃眼
  const fb = $('btnFree');
  fb.hidden = !(r.connected && s.vram_total
    && (s.vram_total - (s.vram_free || 0)) > 2e9);
  // 有任务在跑就禁用：后端也会拒，但让按钮先说清楚，别等点了才弹红字
  const busy = !!runbarOwner;
  fb.disabled = busy;
  fb.title = busy
    ? '有任务在跑，腾显存会把它打断——先在运行条上停下来'
    : '让 ComfyUI 卸掉常驻的模型、连同 offload 在系统内存里的权重一起放掉。\n'
      + '不杀进程，下次出片会自动重新加载（多花一两分钟）。要把卡腾给别的模型时用。';
  const jump = $('btnEnvJump');
  jump.hidden = r.ok;
  jump.textContent = r.connected ? `缺 ${r.blocking_count} 项 →` : '连不上 ComfyUI →';

  ENV_MISS = allEnvItems(r).filter(it => it.status === 'missing').map(it => it.name);
  syncGenBlock();

  $('envHero').innerHTML = `
    <div class="envhero${r.ok ? ' ok' : ''}">
      <div>
        <div class="kicker">环境自检</div>
        <h2>${r.ok ? '全部就绪，可以出片' : `有 ${r.blocking_count} 项必须先解决`}</h2>
      </div>
      <div class="sys">${r.connected
        ? `ComfyUI ${esc(s.comfyui_version)} · ${esc(s.os)}<br>${esc(s.device)} · 显存 ${(s.vram_total / 1e9 || 0).toFixed(0)} GB（空闲 ${(s.vram_free / 1e9 || 0).toFixed(0)} GB）`
        : '未连接 —— 确认 ComfyUI 已启动，端口对得上'}</div>
      <div class="marg">
        <button id="btnRecheck">重新检查</button>
      </div>
    </div>`;
  $('btnRecheck').onclick = loadEnv;

  const items = allEnvItems(r);
  const isOpt = it => it.status === 'optional' || /（可选）/.test(it.name)
    || /可选\s·/.test(it.detail || '') || /可选/.test(it.sec || '');
  const req = items.filter(it => !isOpt(it));
  const opt = items.filter(isOpt);

  $('envBody').innerHTML =
    (r.headline ? `<p class="note" style="margin-bottom:18px">${esc(r.headline)}</p>` : '')
    + envGroup('必须', '缺了跑不动', req)
    + envGroup('可选', '不装也能出片', opt)
    + ((r.installed_packs || []).length ? `
      <div class="envgroup"><div class="gh">
        <span class="kicker">已装插件</span>
        <span class="sm dim">ComfyUI 上的第三方插件 ${r.installed_packs.length} 个</span></div>
        <div class="packs">${r.installed_packs.map(p => `<span class="pack">${esc(p)}</span>`).join('')}</div>
        <p class="hint" style="margin-bottom:40px">这个工作流只用核心节点，外加可选的 KJNodes；其它插件装不装都不影响。</p>
      </div>` : '');
  bindEnvActions();
}

function allEnvItems(r) {
  const out = [];
  (r.sections || []).forEach(sec =>
    (sec.items || []).forEach(it => out.push({ ...it, sec: sec.title })));
  return out;
}

const ST_CN = { ok: '就绪', missing: '缺失', warn: '注意', optional: '没装' };

function envGroup(title, sub, items) {
  if (!items.length) return '';
  return `<div class="envgroup">
    <div class="gh"><span class="kicker">${esc(title)}</span><span class="sm dim">${esc(sub)}</span></div>
    <table class="tbl">
      <tr><th style="width:32%">项目</th><th style="width:11%">状态</th><th>说明</th><th style="width:210px"></th></tr>
      ${items.map(envRow).join('')}
    </table></div>`;
}

function envRow(it) {
  const bad = it.status === 'missing';
  const cands = it.candidates || [];
  const act = bad && !cands.length && it.fix
    ? `<button class="mini" data-cmd="${esc(it.fix)}">复制处理办法</button>`
    : (it.status === 'optional' && it.fix && !cands.length
        ? `<button class="mini" data-cmd="${esc(it.fix)}">复制安装命令</button>` : '');
  const main = `<tr class="${bad ? 'miss' : ''}">
    <td class="iname">${esc(it.name)}</td>
    <td${bad ? ' style="font-weight:800"' : ' class="dim"'}>${esc(ST_CN[it.status] || it.status)}</td>
    <td><span class="idetail">${esc(it.detail)}</span>
        ${it.fix && !cands.length && !act ? `<div class="envfix">${esc(it.fix)}</div>` : ''}</td>
    <td style="text-align:right">${act}</td></tr>`;
  if (!cands.length) return main;
  return main + `<tr class="${bad ? 'miss' : ''}"><td colspan="4" style="padding:0">
    <div class="cand">
      ${cands.map(c => `<div class="candrow">
        <span class="f">${esc(c.file.split('/').pop())}</span>
        <span class="g">${c.gb} GB</span>
        <span>${esc(c.note)}${c.tag ? ` · ${esc(c.tag)}` : ''}</span>
        <span class="o">
          <button class="mini act" style="padding:5px 12px" data-get="${esc(it.slot || '')}" data-file="${esc(c.file)}">一键下载</button>
          <button class="mini" data-cmd="hf download ${esc(it.repo || ENV_REPO())} --include &quot;${esc(c.file)}&quot; --local-dir &quot;ComfyUI/models&quot;">复制命令</button>
          <a class="mini" href="${esc(c.url)}" target="_blank" rel="noreferrer">浏览器下载</a>
        </span></div>`).join('')}
      <div class="dlbar" hidden>
        <div class="dlhead"><b class="pc">0%</b><span class="tx"></span><span class="et" style="margin-left:auto"></span></div>
        <div class="dltrack"><div class="dlfill"></div></div>
      </div>
      <p class="hint">「一键下载」由本工具直接下到 ComfyUI 的
        <b>models/${esc(it.folder || '')}/</b> 目录，下完自动重新检查。
        只在 ComfyUI 和本工具装在<b>同一台机器</b>时可用；跨机器请用后两个按钮，
        在跑 ComfyUI 那台机器上下载。</p>
    </div></td></tr>`;
}

function ENV_REPO() { return META ? META.hf_repo : 'Comfy-Org/MiniMax-H3'; }

function bindEnvActions() {
  document.querySelectorAll('[data-cmd]').forEach(b =>
    b.onclick = () => copy(b.dataset.cmd, '已复制，粘到终端跑'));
  document.querySelectorAll('[data-get]').forEach(b =>
    b.onclick = () => startDownload(b));
}

/* ---------- 模型一键下载 ---------- */

let dlTimer = null;

async function startDownload(btn) {
  const box = btn.closest('.cand');
  const bar = box.querySelector('.dlbar');
  const fill = box.querySelector('.dlfill');
  const pc = box.querySelector('.pc');
  const tx = box.querySelector('.tx');
  const et = box.querySelector('.et');
  bar.hidden = false;
  pc.textContent = '—'; tx.textContent = '正在准备 …'; et.textContent = '';
  box.querySelectorAll('[data-get]').forEach(x => x.disabled = true);
  try {
    const r = await api('/api/download', { slot: btn.dataset.get, file: btn.dataset.file });
    tx.textContent = `下载到 ${r.dest} …`;
  } catch (e) {
    // 跨机器等情况：把原因原样说清楚，别让人干等
    bar.hidden = true;
    box.querySelectorAll('[data-get]').forEach(x => x.disabled = false);
    return modal('没法自动下载', `<p>${esc(e.message)}</p>
      <p class="hint">用这一行的「复制命令」或「浏览器下载」，
      在跑 ComfyUI 的那台机器上下载，放进它的 <b>models/</b> 对应子目录即可。</p>`,
      [{ label: '知道了', primary: true, onClick: () => true }]);
  }
  clearInterval(dlTimer);
  dlTimer = setInterval(async () => {
    let s;
    try { s = await api('/api/download'); } catch (e) { return; }
    fill.style.width = `${s.pct}%`;
    pc.textContent = `${s.pct}%`;
    if (s.error) {
      clearInterval(dlTimer);
      tx.textContent = `失败：${s.error}`; et.textContent = '';
      box.querySelectorAll('[data-get]').forEach(x => x.disabled = false);
      return;
    }
    if (s.finished) {
      clearInterval(dlTimer);
      fill.style.width = '100%'; pc.textContent = '100%';
      tx.textContent = `已下载到 ${s.dest}`; et.textContent = '';
      toast('下载完成，正在重新检查环境 …');
      refreshModels(); loadEnv();
      return;
    }
    if (s.stage) { tx.textContent = s.stage; et.textContent = ''; return; }   // 下完在转换（重绘 LoRA）
    tx.textContent = `${(s.done / 1e6 / 1000).toFixed(1)} / ${(s.total / 1e6 / 1000).toFixed(1)} GB · ${s.speed} MB/s`;
    et.textContent = s.eta
      ? `剩余约 ${s.eta > 90 ? Math.round(s.eta / 60) + ' 分钟' : s.eta + ' 秒'}` : '';
  }, 1000);
}

/* ---------- 工作流查看器 ---------- */

async function loadWorkflow() {
  const p = collectParams();
  try { wfData = await api('/api/workflow', p); } catch (e) {
    $('wfCanvas').innerHTML = `<p class="dim" style="padding:20px">生成工作流失败：${esc(e.message)}</p>`;
    return;
  }
  const q = wfData.params;
  $('wfMeta').textContent =
    `${wfData.nodes.length} 个节点 · ${q.width}×${q.height} · ${q.length} 帧 · ${q.steps} 步`
    + (wfData.warn ? ` · ⚠️ 模型名是占位` : '');
  $('wfJson').textContent = JSON.stringify(wfData.workflow, null, 2);
  drawGraph(wfData);
  const first = wfData.nodes.find(n =>
    n.class_type === 'MiniMaxH3ImageToVideo' || n.class_type === 'MiniMaxH3ReferenceToVideo');
  if (first) selectNode(first.id);
}

function drawGraph(data) {
  const NW = 172, NH = 60, GX = 40, GY = 18, PX = 12, PY = 44;
  const layers = {};
  data.nodes.forEach(n => (layers[n.layer] = layers[n.layer] || []).push(n));
  const keys = Object.keys(layers).map(Number).sort((a, b) => a - b);
  const pos = {};
  keys.forEach((L, ci) => layers[L].forEach((n, ri) => {
    pos[n.id] = { x: PX + ci * (NW + GX), y: PY + ri * (NH + GY) };
  }));
  const W = PX * 2 + keys.length * (NW + GX) - GX;
  const H = PY + Math.max(...keys.map(L => layers[L].length)) * (NH + GY) + 12;

  const edges = [];
  data.nodes.forEach(n => n.upstream.forEach(u => {
    const a = pos[u.node], b = pos[n.id];
    if (!a || !b) return;
    const x1 = a.x + NW, y1 = a.y + NH / 2, x2 = b.x, y2 = b.y + NH / 2;
    edges.push(`<path class="wfedge" d="M${x1},${y1} C${x1 + 34},${y1} ${x2 - 34},${y2} ${x2},${y2}"/>`);
  }));

  // layer 就是后端 GROUPS 的下标，直接取中文标题当列头
  const heads = keys.map((L, ci) =>
    `<text class="wflayer" x="${PX + ci * (NW + GX)}" y="26">${esc((data.groups[L] || ['', ''])[1])}</text>`);

  const nodes = data.nodes.map(n => {
    const p = pos[n.id];
    const miss = n.installed === false;
    const srcLabel = { core: 'ComfyUI 核心', h3: 'H3 内置节点', kjnodes: 'KJNodes 插件' }[n.src] || n.src;
    return `<g class="wfnode src-${n.src}${miss ? ' miss' : ''}" data-id="${n.id}"
        transform="translate(${p.x},${p.y})">
      <rect width="${NW}" height="${NH}"></rect>
      <text class="t1" x="11" y="21">${esc(cut(n.cn, 12))}</text>
      <text class="t2" x="11" y="37">${esc(cut(n.class_type, 24))}</text>
      <text class="t3" x="11" y="51">${miss ? '未安装 · ' : ''}${esc(srcLabel)}</text>
    </g>`;
  });

  $('wfCanvas').innerHTML =
    `<svg width="${W}" height="${H}" viewBox="0 0 ${W} ${H}">${edges.join('')}${heads.join('')}${nodes.join('')}</svg>`;
  $('wfCanvas').querySelectorAll('.wfnode').forEach(g =>
    g.onclick = () => selectNode(g.dataset.id));
  const box = $('wfCanvas');
  $('wfScrollTip').hidden = box.scrollWidth <= box.clientWidth + 4;
}

// 按视觉宽度截断：一个汉字算 1 格，ASCII 约 0.55 格。
function cut(s, units) {
  let w = 0, out = '';
  for (const ch of String(s)) {
    const u = ch.charCodeAt(0) < 256 ? 0.55 : 1;
    if (w + u > units) return out + '…';
    w += u; out += ch;
  }
  return out;
}

function selectNode(id, scroll) {
  wfSel = id;
  document.querySelectorAll('.wfnode').forEach(g => {
    const on = g.dataset.id === id;
    g.classList.toggle('sel', on);
    if (on && scroll) g.scrollIntoView({ block: 'nearest', inline: 'center' });
  });
  const n = wfData.nodes.find(x => x.id === id);
  if (!n) return;
  const srcLabel = { core: 'ComfyUI 核心', h3: 'ComfyUI 内置 · MiniMax H3',
                     kjnodes: '第三方插件 KJNodes' }[n.src] || n.src;
  const inst = n.installed === null ? ''
    : n.installed ? '<span class="tag neutral">已安装</span>'
                  : '<span class="tag accent">缺失，去检查页看指引</span>';
  const vals = Object.entries(n.values).map(([k, v]) =>
    `<span>${esc(k)}</span><span>${esc(typeof v === 'object' ? JSON.stringify(v) : v)}</span>`).join('');
  const ups = n.upstream.map(u => {
    const src = wfData.nodes.find(x => x.id === u.node);
    return `<span>${esc(u.key)}</span><span>${esc(String(u.node))} · ${esc(src ? src.cn : '')}</span>`;
  }).join('');
  $('wfDetail').innerHTML = `
    <h4>${esc(n.cn)}</h4>
    <div class="ct">#${n.id} · ${esc(n.class_type)}</div>
    <div class="row" style="gap:8px;margin-top:10px">
      <span class="tag outline">${esc(srcLabel)}</span>${inst}</div>
    <p class="desc">${esc(n.desc) || '（无说明）'}</p>
    ${ups ? `<div class="kicker" style="margin:16px 0 8px">上游</div><div class="kv">${ups}</div>` : ''}
    ${vals ? `<div class="kicker" style="margin:16px 0 8px">参数</div><div class="kv">${vals}</div>` : ''}`;
}

function downloadWf() {
  if (!wfData) return;
  const blob = new Blob([JSON.stringify(wfData.workflow, null, 2)], { type: 'application/json' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `minimax_h3_${wfData.params.mode}_api.json`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 3000);
}

/* ---------- 提示词写法（纯静态说明，不接任何 AI） ---------- */

const EXAMPLES = [
  ['口播 / 独白', `A woman in her thirties sits in a warm-lit home studio, medium close-up, soft key light from the left, shallow depth of field. She looks straight into the camera, smiles slightly and says: "The first thing nobody tells you about starting out is that momentum beats talent." She gestures once with her right hand on the word "momentum", then settles. Quiet room tone, no music, clean natural speech.`],
  ['多镜头短片', `CUT 1: Wide shot of a rainy neon alley at night, a man in a black raincoat walks toward camera, puddles reflecting red signage, slow dolly-in. Rain hisses on metal, distant traffic.
TRANSITION: Hard cut on a thunderclap.
CUT 2: Close-up of his face under a flickering lamp. He stops, looks off-screen and says quietly: "They were never looking for me." Low tense strings swell under the line, rain continues.`],
  ['参考生 · 锁角色', `<Picture 1> stands at a wooden kitchen counter in the morning, warm sunlight through the window, medium shot. She pours coffee, turns to the camera and says: "Give me five minutes, then we go." Keep her face, hairstyle and jacket exactly as in <Picture 1>. Ceramic clink, coffee pouring, birds outside, no music.`],
];

const TIPS_HTML = `
<h4>MiniMax H3 提示词要点</h4>
<ul>
  <li><b>画面和声音是一次生成的</b>：英文双引号里的句子会被角色<b>念出来</b>，写清楚谁在说、什么语气。</li>
  <li><b>音效和配乐直接写进提示词</b>：rain on metal、footsteps on gravel、low tense strings swell 都有效。</li>
  <li><b>多镜头</b>：用 <code>CUT 1:</code> / <code>CUT 2:</code> / <code>TRANSITION:</code> 分段写分镜与转场。</li>
  <li><b>参考素材</b>：参考生视频里用 <code>&lt;Picture 1&gt;</code> <code>&lt;Video 1&gt;</code> <code>&lt;Audio 1&gt;</code> 指第几个素材。</li>
  <li><b>没有负面提示词</b>：H3 是蒸馏模型（CFG=1），只吃正向描述，想避开什么就正面写出你要什么。</li>
  <li>用英文写，100–250 词最稳；别堆 8K、masterpiece 这类空词。</li>
</ul>
<h4>点一下直接填入</h4>
${EXAMPLES.map((e, i) => `<button class="mini ex" data-ex="${i}">${esc(e[0])}</button>`).join('')}`;

function bindTips() {
  document.querySelectorAll('[data-ex]').forEach(b => b.onclick = () => {
    $('prompt').value = EXAMPLES[+b.dataset.ex][1];
    countWords();
    toast('已填入示例，按需要改');
  });
}

/* ══════════════════════════════════════════════════════════════
   导演页：素材库 → 拆分镜 → 写提示词 → 批量出片 → 一键成片
   ══════════════════════════════════════════════════════════════ */

let DIR = null;            // 服务端返回的全量状态
let dirTimer = null, saveTimer = null;
let POOL_OPEN = true;

async function loadDirector() {
  try { DIR = await api('/api/director'); } catch (e) { toast(e.message, true); return; }
  // 主模型档下拉要用 /api/models 的清单；直接进导演页时它可能还没拉过
  if (!((MODELS && MODELS.unet_ref) || []).length) await refreshModels();
  fillDirForm();
  renderPool();
  renderClips();
  renderLlm();
  checkPlugin();
  pollDir(true);
}

/* ---------- 分镜引擎 ---------- */

function renderLlm() {
  const cur = DIR.providers[DIR.llm.provider] || {};
  $('llmDot').className = 'dot ' + (DIR.llm.ok ? 'ok' : 'bad');
  $('llmName').textContent = cur.label || DIR.llm.provider || '分镜引擎';
  $('btnLlm').title = DIR.llm.reason || '';
}

$('btnLlm').onclick = () => {
  const opts = Object.entries(DIR.providers).map(([k, v]) =>
    `<option value="${esc(k)}"${k === DIR.llm.provider ? ' selected' : ''}>${esc(v.label)}</option>`).join('');
  modal('分镜引擎', `
    <p class="hint" style="margin:0 0 12px">拆分镜、写提示词、梳理素材都用它。两条都走本机命令行、
      用你现有的订阅，不用配 API key —— 也只有它们能<b>真的打开图片看</b>，
      这一步纯文本模型写出来的素材说明没法用。</p>
    <div class="field"><label class="fl">引擎</label><select id="llmProvider">${opts}</select></div>
    <div class="field"><label class="fl">模型（留空＝用它自己的默认）</label>
      <input id="llmModel" spellcheck="false" value="${esc(DIR.llm.model || '')}"
             placeholder="一般不用填"></div>
    <p class="hint" id="llmNote">${esc(DIR.llm.reason || '')}</p>`,
    [{ label: '取消', onClick: () => true },
     { label: '保存', primary: true, onClick: () => {
        api('/api/director', { action: 'llm', llm: {
            provider: $('llmProvider').value, model: $('llmModel').value,
          } }).then(got => {
            DIR = got; renderLlm();
            toast(DIR.llm.ok ? '引擎已就绪' : DIR.llm.reason, !DIR.llm.ok);
          }).catch(e => toast(e.message, true));
      } }]);
  const pick = () => {
    $('llmNote').textContent = (DIR.providers[$('llmProvider').value] || {}).note || '';
  };
  $('llmProvider').onchange = pick; pick();
};

/* ---------- 接力插件 ---------- */

async function checkPlugin() {
  let r = { ok: false, reason: '正在检查 …' };
  try { r = await api('/api/director', { action: 'plugin' }); } catch (e) { r.reason = e.message; }
  $('chainDot').className = 'dot ' + (r.ok ? 'ok' : 'warn');
  $('dChainOn').disabled = !r.ok;
  if (!r.ok) {
    $('dChainOn').checked = false;
    $('chainNote').innerHTML = esc(r.reason) +
      ' <span class="mini-link" id="chainGoEnv">去检查页 →</span>';
    const go = $('chainGoEnv');
    if (go) go.onclick = () => switchTab('env');
  } else {
    $('chainNote').textContent =
      '同一镜头被切开的地方自动接上，看不出拼接。由 AI 逐段判断，方案里可手动改。';
  }
}

/* ---------- 素材库 ---------- */

const KIND_CN = { image: '图', video: '视频', audio: '音频' };

function setPool(open) {
  POOL_OPEN = open;
  $('dirGrid').classList.toggle('withpool', open);
  $('poolCol').hidden = !open;
  $('gutter2').hidden = !open;
  $('poolCaret').textContent = open ? '×' : '▸';
}
$('btnPool').onclick = () => setPool(!POOL_OPEN);
$('btnPoolClose').onclick = () => setPool(false);

/* ---------- 三栏拖宽 ---------- */

const COL_DEF = { c1: 560, c3: 340 };
const COL_MIN = { c1: 320, c3: 260 }, MID_MIN = 380;

function applyCols(v) {
  const root = document.documentElement;
  root.style.setProperty('--c1', (v.c1 || COL_DEF.c1) + 'px');
  root.style.setProperty('--c3', (v.c3 || COL_DEF.c3) + 'px');
}
function readCols() {
  try { return { ...COL_DEF, ...JSON.parse(localStorage.getItem('h3cols') || '{}') }; }
  catch (e) { return { ...COL_DEF }; }
}
function saveCols(v) {
  try { localStorage.setItem('h3cols', JSON.stringify(v)); } catch (e) { }
}
applyCols(readCols());

[['gutter1', 'c1'], ['gutter2', 'c3']].forEach(([id, key]) => {
  const g = $(id);
  g.onmousedown = e => {
    e.preventDefault();
    const cols = readCols();
    const grid = $('dirGrid').getBoundingClientRect();
    const start = e.clientX, from = cols[key];
    const dir = key === 'c1' ? 1 : -1;              // 右栏是反向拖
    g.classList.add('dragging');
    document.body.classList.add('resizing');
    const move = ev => {
      let w = from + (ev.clientX - start) * dir;
      // 别把中间那栏挤没了
      const other = POOL_OPEN ? (key === 'c1' ? cols.c3 : cols.c1) : 0;
      const max = grid.width - other - MID_MIN - 10;
      cols[key] = Math.round(Math.max(COL_MIN[key], Math.min(max, w)));
      applyCols(cols);
    };
    const up = () => {
      g.classList.remove('dragging');
      document.body.classList.remove('resizing');
      removeEventListener('mousemove', move); removeEventListener('mouseup', up);
      saveCols(cols);
    };
    addEventListener('mousemove', move); addEventListener('mouseup', up);
  };
  g.ondblclick = () => { const c = readCols(); c[key] = COL_DEF[key]; applyCols(c); saveCols(c); };
});

/* ---------- 文件夹选择器 ---------- */

/* 图标反映的是「点下去会变成什么」：亮色时显示月亮，暗色时显示太阳。 */
function paintTheme() {
  const dark = document.documentElement.dataset.theme === 'dark';
  $('btnTheme').innerHTML = dark
    ? `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"
            stroke-linecap="round"><circle cx="12" cy="12" r="4.2"/>
         <path d="M12 2.6v2.2M12 19.2v2.2M2.6 12h2.2M19.2 12h2.2M5.4 5.4l1.6 1.6M17 17l1.6 1.6M18.6 5.4L17 7M7 17l-1.6 1.6"/></svg>`
    : `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"
            stroke-linecap="round" stroke-linejoin="round">
         <path d="M20.5 14.6A8.6 8.6 0 0 1 9.4 3.5a8.6 8.6 0 1 0 11.1 11.1z"/></svg>`;
  $('btnTheme').title = dark ? '切到浅色' : '切到深色';
}

/* 腾显存：让 ComfyUI 卸掉常驻模型、连同 offload 在系统内存里的权重一起放掉。

   为什么值得做成按钮：H3 全参数档在显存里占十来 GB，在系统内存里还压着
   几十 GB 的 offload 权重。想拿这张卡跑点别的（另一个模型、别的项目）时，
   以前只能去重启 ComfyUI。这里不杀进程，下次出片会自动重新加载。 */
async function freeVram() {
  const b = $('btnFree'), old = b.textContent;
  b.disabled = true; b.textContent = '腾…';
  try {
    const r = await api('/api/free', {});
    const a = r.after || {}, f = r.before || {};
    const d = (x, y) => (y - x).toFixed(1);
    toast(`已腾出：显存 +${d(f.vram_free, a.vram_free)} GB（空闲 ${a.vram_free}/${a.vram_total}）`
      + `，内存 +${d(f.ram_free, a.ram_free)} GB（空闲 ${a.ram_free}/${a.ram_total}）`);
    loadEnv();
  } catch (e) { toast(e.message, true); }
  finally { b.disabled = false; b.textContent = old; }
}

/* 把这个项目的成片整批复制到本机某个文件夹。

   走服务端复制而不是浏览器逐条下载：工作台就跑在本机，几十上百 MB 的片子
   直接 cp 是瞬间的事，走 HTTP 反而要等半天，还得跟浏览器的多文件下载拦截打架。 */
async function exportAll() {
  if (!GALLERY.length) return toast('这个项目还没有出片', true);
  const stitched = (GALLERY.length > 1);
  pickFolder(async folder => {
    try {
      const r = await api('/api/export', { folder, with_stitched: stitched });
      const mb = (r.bytes / 1048576).toFixed(0);
      toast(`已导出 ${r.copied.length} 个文件（${mb} MB）到 ${r.folder}`
        + (r.missing.length ? `；${r.missing.length} 个文件已不在了` : ''));
    } catch (e) { toast(e.message, true); }
  }, { exportN: GALLERY.length });
}

/* opt.exportN 有值＝导出模式：目标文件夹空不空都能选（导入模式正相反，
   要靠"里面有多少素材"来判断值不值得扫）。 */
function pickFolder(onPick, opt = {}) {
  const out = +opt.exportN || 0;
  let cur = (DIR && DIR.plan.assets_dir) || '';
  modal(out ? '导出到哪个文件夹' : '选文件夹', `
    <div class="fb">
      <div class="fbtop">
        <button class="mini" id="fbUp" title="上一级">↑</button>
        <span class="mono" id="fbPath"></span>
      </div>
      <div class="row" id="fbShort" style="gap:6px"></div>
      <div class="fblist" id="fbList"></div>
      <div class="fbfoot"><span id="fbCount" class="sm"></span></div>
    </div>
    <p class="hint">${out
      ? `把这个项目的 <b>${out} 条成片</b>复制过去，原文件不动。重名的会自动加后缀，不覆盖。`
      : `只看选中文件夹的第一层，不递归 —— 递归容易把无关图片卷进来。
         支持 jpg/png/webp、mp4/mov/mkv、wav/mp3/m4a 等。`}</p>`,
    [{ label: '手动填路径', onClick: () => { manualFolder(onPick); return true; } },
     { label: out ? '导出到这里' : '扫描这个文件夹', primary: true, disabled: !out,
       onClick: () => { onPick(cur); return true; } }], { wide: true });

  const btn = $('mfoot').querySelector('.act');

  async function go(p) {
    let r;
    $('fbList').innerHTML = '<div class="dim sm" style="padding:14px">读取中 …</div>';
    try { r = await api('/api/director', { action: 'browse', path: p }); }
    catch (e) {
      $('fbList').innerHTML = `<div class="sm" style="padding:14px;color:var(--a800)">${esc(e.message)}</div>`;
      return;
    }
    cur = r.path;
    $('fbPath').textContent = r.path;
    $('fbUp').disabled = !r.parent;
    $('fbUp').onclick = () => r.parent && go(r.parent);
    $('fbShort').innerHTML = (r.shortcuts || []).map(s =>
      `<button class="link" data-sc="${esc(s.path)}">${esc(s.name)}</button>`).join('')
      + `<button class="link mute" data-sc="${esc(r.home)}">主目录</button>`;
    $('fbShort').querySelectorAll('[data-sc]').forEach(b => b.onclick = () => go(b.dataset.sc));

    $('fbList').innerHTML = r.dirs.length ? r.dirs.map(d =>
      `<button class="fbrow" data-d="${esc(d.path)}">
         <span class="ic">📁</span><span class="n">${esc(d.name)}</span>
         <span class="c num">${d.count == null ? '' : d.count ? d.count + ' 份素材' : ''}</span>
       </button>`).join('')
      : '<div class="dim sm" style="padding:14px">这层没有子文件夹了</div>';
    $('fbList').querySelectorAll('[data-d]').forEach(b => b.onclick = () => go(b.dataset.d));

    const c = r.counts || {};
    if (out) {
      $('fbCount').innerHTML = r.total
        ? `这个文件夹里已经有 <b>${r.total} 份</b>文件（重名会自动加后缀）`
        : '空文件夹';
      btn.disabled = false;
      btn.textContent = `导出 ${out} 条到这里`;
      return;
    }
    $('fbCount').innerHTML = r.total
      ? `这个文件夹里有 <b>${c.image || 0} 图 · ${c.video || 0} 视频 · ${c.audio || 0} 音频</b>`
      : '<span style="color:var(--a800)">这个文件夹里没有可用素材 —— 往下点进子文件夹看看</span>';
    btn.disabled = !r.total;
    btn.textContent = r.total ? `扫描这 ${r.total} 份` : '扫描这个文件夹';
  }
  go(cur);
}

function manualFolder(onPick) {
  modal('手动填路径',
    `<div class="field"><label class="fl">文件夹绝对路径</label>
       <input id="mfPath" spellcheck="false" placeholder="/path/to/assets"
              value="${esc((DIR && DIR.plan.assets_dir) || '')}"></div>
     <p class="hint">ComfyUI 跑在别的机器上、或者路径在选择器里点不到时用这个。</p>`,
    [{ label: '返回选择器', onClick: () => { pickFolder(onPick); return true; } },
     { label: '扫描', primary: true, onClick: () => {
        const v = $('mfPath').value.trim();
        if (!v) { toast('路径不能为空', true); return false; }
        onPick(v);
      } }]);
}

function scanFolder(folder) {
  $('dFolderEcho').hidden = false;
  $('dFolderEcho').textContent = folder;
  doScan(folder);
}

$('btnPickFolder').onclick = () => pickFolder(scanFolder);

function renderPool() {
  const pool = DIR.plan.pool || (DIR.plan.pool = []);
  const n = { image: 0, video: 0, audio: 0 };
  pool.forEach(a => n[a.kind]++);
  $('poolCount').textContent = `${n.image} 图 · ${n.video} 视频 · ${n.audio} 音频`;
  $('poolNum').textContent = pool.length;
  $('dFolderEcho').hidden = !DIR.plan.assets_dir;
  $('dFolderEcho').textContent = DIR.plan.assets_dir || '';

  if (!pool.length) {
    $('dPool').innerHTML = `<div style="padding:20px 16px">
      <h5>还是空的</h5>
      <p class="hint" style="margin-top:8px">锁角色长相用图，锁运镜用视频，锁音色用音频。
        单段上限 9 图 + 3 视频 + 3 音频，库本身不限。</p></div>`;
    return;
  }

  $('dPool').innerHTML = pool.map((a, i) => {
    // 缩略图按素材本身的比例走，别塞进正方形框里留黑边
    const ar = `aspect-ratio:${arOf(a.spec, '1 / 1')}`;
    const thumb = a.kind === 'image'
      ? `<img src="${esc(a.preview)}" style="${ar}" alt="">`
      : a.kind === 'video'
        ? `<video src="${esc(a.preview)}" muted preload="metadata" style="${ar}"></video>`
        : `<div class="au">🎵</div>`;
    return `<div class="pitem" data-i="${i}">
      <div class="pth">
        <button class="pthumb" title="点开放大看">${thumb}</button>
        <div class="pid">${esc(a.id)}</div>
        <button class="link mute pdel" title="从素材库移除">删除</button>
      </div>
      <div class="pbody">
        <input class="plabel" value="${esc(a.label || '')}" placeholder="短名">
        <textarea class="pnote" rows="3"
          placeholder="说明：长相 / 场景 / 音色特征 …">${esc(a.note || '')}</textarea>
        <div class="pmeta">
          <span>${esc(KIND_CN[a.kind])}${a.spec ? ' · ' + esc(a.spec) : ''}</span>
          ${a.used ? `<span>用于 ${a.used} 段</span>` : ''}
          ${a.kind === 'video' && a.meta && a.meta.has_audio
            ? `<label class="ck2"><input type="checkbox" class="pau"${a.use_audio ? ' checked' : ''}>用音轨</label>` : ''}
        </div>
        ${a.warn ? `<p class="pwarn">${esc(a.warn)}</p>` : ''}
      </div>
    </div>`;
  }).join('');

  $('dPool').querySelectorAll('.pitem').forEach(el => {
    const i = +el.dataset.i, a = DIR.plan.pool[i];
    el.querySelector('.plabel').onchange = e => { a.label = e.target.value; scheduleSave(); };
    el.querySelector('.pnote').onchange = e => { a.note = e.target.value; scheduleSave(); };
    const au = el.querySelector('.pau');
    if (au) au.onchange = () => { a.use_audio = au.checked; scheduleSave(); };
    el.querySelector('.pthumb').onclick = () => openZoom({
      src: a.preview, kind: a.kind, title: `${a.id} ${a.label || ''}`,
      meta: [KIND_CN[a.kind], a.spec].filter(Boolean).join(' · '),
    });
    el.querySelector('.pdel').onclick = () => confirmDelAsset(a);
  });
}

/* 删素材会连带把各段里对它的引用摘掉，段内编号跟着前移 ——
   已经写好的提示词里 <Picture N> 就对不上了，这事必须先说清楚。 */
function confirmDelAsset(a) {
  const clips = DIR.plan.clips || [];
  const used = clips.filter(c => (c.use || []).includes(a.id));
  const withPrompt = used.filter(c => (c.prompt || '').trim());
  modal(`删除素材「${a.label || a.id}」？`, `
    <p>把 <b>${esc(a.id)}</b> 从素材库移除${
      used.length ? `，并从 <b>${used.length} 段</b>（${
        esc(used.map(c => String(c.idx).padStart(2, '0')).join('、'))}）的选用里摘掉` : ''}。
      已出的片子不受影响。</p>
    ${withPrompt.length ? `<div class="note">
      这 ${withPrompt.length} 段已经写好提示词了。摘掉之后<b>段内编号会整体前移</b>，
      提示词里的 &lt;Picture N&gt; 会对不上人 —— 删完记得重写这几段的提示词。
    </div>` : ''}
    <p class="hint">上传进 uploads/ 的文件副本不会删，只是不再出现在这个方案里。</p>`,
    [{ label: '取消', onClick: () => true },
     { label: '删除', primary: true, onClick: () => {
        api('/api/director', { action: 'asset_del', id: a.id })
          .then(got => { DIR = got; renderPool(); renderClips(); toast(`已移除 ${a.id}`); })
          .catch(e => toast(e.message, true));
      } }]);
}

async function doScan(folder) {
  if (!folder) return toast('先选个文件夹', true);
  let r;
  try { r = await api('/api/director', { action: 'scan', folder }); }
  catch (e) { return toast(e.message, true); }

  const rows = r.items.map((it, i) => `
    <label class="scanrow">
      <input type="checkbox" data-i="${i}" checked>
      <b>${esc(it.name)}</b>
      <span class="sd">${esc(KIND_CN[it.kind])}${it.spec ? ' · ' + esc(it.spec) : ''} · ${it.size_mb}MB</span>
      ${it.warn ? `<span class="pwarn" style="margin:0 0 0 8px">${esc(it.warn)}</span>` : ''}
    </label>`).join('');
  const cnt = () => document.querySelectorAll('.scanlist input:checked').length;
  modal(`扫到 ${r.items.length} 个文件`,
    `<p class="hint" style="margin:0 0 8px">${esc(r.folder)}</p>
     <div class="scanlist">${rows}</div>`,
    [{ label: '全选', onClick: () => {
        document.querySelectorAll('.scanlist input').forEach(c => c.checked = true);
        syncBtn(); return false;
      } },
     { label: `导入选中的 ${r.items.length} 个`, primary: true, onClick: () => {
        const picks = [...document.querySelectorAll('.scanlist input:checked')]
          .map(c => r.items[+c.dataset.i].src);
        if (!picks.length) { toast('一个都没勾', true); return false; }
        importAssets(picks, r.folder);
        return true;
      } }]);
  const btn = $('mfoot').querySelector('.act');
  const syncBtn = () => { btn.textContent = `导入选中的 ${cnt()} 个`; btn.disabled = !cnt(); };
  document.querySelectorAll('.scanlist input').forEach(c => c.onchange = syncBtn);
  syncBtn();
}

async function importAssets(paths, folder) {
  toast(`正在导入 ${paths.length} 份素材 …`);
  try {
    DIR = await api('/api/director', { action: 'import', paths, folder });
    renderPool(); renderClips();
    const bad = DIR.failed || [];
    toast(`已导入 ${DIR.imported} 份` + (bad.length ? `，${bad.length} 份失败` : ''), !!bad.length);
    if (bad.length) modal('这几份没能导入', `<pre>${esc(bad.join('\n'))}</pre>`,
      [{ label: '知道了', primary: true, onClick: () => true }]);
  } catch (e) { toast(e.message, true); }
}

$('btnAddOne').onclick = () => {
  const inp = $('filePicker');
  inp.accept = 'image/*,video/*,audio/*';
  inp.onchange = async () => {
    const f = inp.files[0]; inp.value = '';
    if (!f) return;
    toast(`上传中：${f.name} …`);
    try {
      const r = await fetch(
        `/api/upload?filename=${encodeURIComponent(f.name)}&kind=${
          f.type.startsWith('video') ? 'video' : f.type.startsWith('audio') ? 'audio' : 'image'}`,
        { method: 'POST', body: f });
      const j = await r.json();
      if (j.error) throw new Error(j.error);
      // 服务端按落地的本地副本重新解析规格、编号、入库，与文件夹导入同一条路
      DIR = await api('/api/director',
        { action: 'asset_adopt', local: j.local, name: f.name });
      renderPool(); renderClips();
      toast('已加入素材库');
    } catch (e) { toast(e.message, true); }
  };
  inp.click();
};

$('btnTidy').onclick = () => {
  const pool = DIR.plan.pool || [];
  if (!pool.length) return toast('素材库是空的', true);
  const all = $('dTidyAll').checked;
  const n = all ? pool.length : pool.filter(a => !(a.note || '').trim()).length;
  if (!n) return modal('都已经写过说明了',
    `<p>${pool.length} 份素材都有说明了。要重写就先勾上「覆盖已有说明」。</p>`,
    [{ label: '知道了', primary: true, onClick: () => true }]);
  modal('AI 梳理素材说明', `
    <p>引擎会逐份打开${n === pool.length ? '' : '没写说明的'} <b>${n}</b> 份素材看过再写
      ${all ? '，<b>已有的说明会被覆盖</b>' : '（已有说明的跳过）'}。只写文字，不占显卡。</p>
    <p class="hint">引擎：${esc($('llmName').textContent)}　·　说明是后面写提示词的原料。</p>`,
    [{ label: '取消', onClick: () => true },
     { label: `梳理这 ${n} 份`, primary: true,
       onClick: () => { dirRun('tidy', { overwrite: all }); return true; } }]);
};

/* ---------- 片子设定 ---------- */

/* 导演页固定走参考生，所以只认 ref2v 那一档 lora（4 步）。
   没装就不让勾——用户点了「快」却按 25 步跑，比直接说没装更糟。 */
/* 导演页全程走参考生：sage 省 39%，但「高清 + 参考视频」这个组合实测必崩 CUDA，
   而且崩的是整个 ComfyUI 进程、不是这一条任务。导演页恰好常用参考视频锁运镜。

   触发条件是**分辨率**不是段长：同样 243 帧带参考视频，1344×768 崩、832×480 不崩；
   4 步和 25 步一样崩，所以也跟步数无关。判据别再按秒数写。 */
function echoDirSage() {
  const plan = (DIR && DIR.plan) || {};
  const hasVideoClip = (plan.clips || []).some(c => (c.use || []).some(id => {
    const a = (plan.pool || []).find(x => x.id === id);
    return a && (a.kind === 'video' || /\.(mp4|mov|webm|mkv)$/i.test(a.name || ''));
  }));
  const risky = hasVideoClip && (plan.quality || 'high') === 'high';
  const sparseOn = $('dSparse').checked;
  $('dSageNote').className = risky && $('dSage').checked ? 'hint bad' : 'hint';
  $('dSageNote').textContent = !$('dSage').checked
    ? (sparseOn
       ? '稀疏注意力已开：4090 实测高清 25 步快 1.86 倍、画面无损，高清 + 参考视频也不崩。'
       : '关着会白白慢三成 —— 没有参考视频的片子放心开 SageAttention；有参考视频的开稀疏注意力。')
    : (risky
       ? '⚠ 这部片用了参考视频，又是高清档 —— 实测这个组合开着 SageAttention 必崩 '
         + 'CUDA，而且崩的是整个 ComfyUI 进程（不是单条任务失败）。'
         + '关掉它、改开「稀疏注意力」（实测这个组合不崩，且更快）。'
       : '实测省 39%。注意：高清 + 参考视频的组合开着必崩，那种片关掉它改开稀疏注意力。');
}

function echoDirTurbo() {
  // 清单已按候选表排好序（推荐档在前），和后端 deps.pick_models 挑的是同一档
  const lora = (MODELS.lora_turbo_ref || []).find(n => !turboBad(n)) || '';
  if (!lora) $('dTurbo').checked = false;
  $('dTurbo').disabled = !lora;
  $('dTurboNote').textContent = lora
    ? `开了就用 ${lora.replace(/\.safetensors$/, '')} 按 ${turboSteps(lora)} 步出片：一段从十几分钟压到几分钟。`
      + '身份还原、运动幅度和音质都会降一档 —— 试分镜、对节奏用它，正片关掉整片重跑。'
    : '没装参考生的 Turbo LoRA（约 1.8 GB）。去「环境自检」页一键下载，装了才能勾。';
}

function fillDirForm() {
  const p = DIR.plan;
  $('dHeadTitle').textContent = p.title || PROJECT || '未命名';
  $('dTitle').value = p.title || '';
  $('dTotal').value = p.target_seconds || '';
  $('dPer').value = p.clip_seconds || 8;
  $('dSteps2').value = p.steps || META.limits.default_steps;
  $('dStyle').value = p.style || '';
  $('dScript').value = p.script || '';
  $('dSage').checked = !!p.sage;
  $('dSparse').checked = !!p.sparse;
  $('dSparse').disabled = !(META.nodes || {}).BlockSparseAttention;
  $('dTurbo').checked = !!p.turbo;
  echoDirTurbo();
  echoDirSage();
  $('dChainOn').checked = !!p.allow_chain;

  if (!fillDirForm._once) {
    fillDirForm._once = true;
    seg($('dQualitySeg'), Object.entries(META.sizes).map(([k, v]) =>
      ({ v: k, t: v.label.replace(/（.*?）/g, ''), title: v.note })), 'high',
      () => { scheduleSave(); echoDirSage(); });   // 崩溃判据看画质档，切了要重算
    seg($('dAspectSeg'), META.aspects.map(a => ({ v: a, t: a })), '16:9', scheduleSave);
    $('dRefSizeSeg').querySelectorAll('button').forEach(b => b.onclick = () => {
      $('dRefSizeSeg').querySelectorAll('button').forEach(x => x.classList.toggle('on', x === b));
      scheduleSave();
    });
    ['dTitle', 'dTotal', 'dPer', 'dSteps2', 'dStyle', 'dSage', 'dSparse', 'dTurbo',
     'dChainOn'].forEach(id => $(id).addEventListener('change', scheduleSave));
    $('dTurbo').addEventListener('change', echoDirTurbo);
    $('dSage').addEventListener('change', echoDirSage);
    $('dSparse').addEventListener('change', echoDirSage);
    $('dScript').addEventListener('input', scheduleSave);
    $('dTitle').addEventListener('input', () =>
      $('dHeadTitle').textContent = $('dTitle').value || PROJECT || '未命名');
  }
  segSet($('dQualitySeg'), p.quality || 'high');
  segSet($('dAspectSeg'), p.aspect || '16:9');
  $('dRefSizeSeg').querySelectorAll('button').forEach(b =>
    b.classList.toggle('on', b.dataset.drefsize === (p.ref_image_size || 'match')));
  renderDirUnet();
}

/* 主模型档：默认全参数档（装了就选它，没装退回剪枝档）——
   高清档下全参数实测只比剪枝慢约一成，画质和服从度好得多，跑正片就该用它。 */
function renderDirUnet() {
  const have = (MODELS && MODELS.unet_ref) || [];
  const sel = $('dUnet');
  const cur = ((DIR.plan.models || {}).unet) || '';
  if (!have.length) {
    sel.innerHTML = '<option value="">（连上 ComfyUI 后才能选）</option>';
    $('dUnetNote').textContent = 'ComfyUI 没连上，出片时会按默认档挑。';
    return;
  }
  sel.innerHTML = have.map(n =>
    `<option value="${esc(n)}"${n === cur ? ' selected' : ''}>${esc(unetTier(n))}｜${esc(n)}</option>`).join('');
  if (cur && !have.includes(cur)) {        // 换机器后原来选的档可能不在了
    sel.insertAdjacentHTML('afterbegin',
      `<option value="${esc(cur)}" selected>⚠ 已选但当前 ComfyUI 上没有：${esc(cur)}</option>`);
  }
  if (!cur) sel.value = have.find(n => !/pruned/i.test(n)) || have[0];
  $('dUnetNote').textContent = unetHint(sel.value);
  sel.onchange = () => {
    (DIR.plan.models || (DIR.plan.models = {})).unet = sel.value;
    $('dUnetNote').textContent = unetHint(sel.value);
    scheduleSave();
  };
}

function unetTier(name) {
  return /pruned/i.test(name) ? '剪枝档' : '全参数档';
}

function unetHint(name) {
  return /pruned/i.test(name)
    ? '剪枝档（约 21GB）：省显存，低清试稿快；毛发/纹理细节和提示词服从度弱于全参数。'
    : '全参数档（约 34GB）：细节与服从度明显更好；高清档下实测只比剪枝慢约一成，跑正片选它。';
}

function collectPlan() {
  const p = DIR.plan;
  p.title = $('dTitle').value;
  p.target_seconds = parseInt($('dTotal').value) || 0;
  p.clip_seconds = parseFloat($('dPer').value) || 8;
  p.steps = parseInt($('dSteps2').value) || META.limits.default_steps;
  p.style = $('dStyle').value;
  p.script = $('dScript').value;
  p.aspect = segGet($('dAspectSeg'), '16:9');
  p.quality = segGet($('dQualitySeg'), 'high');
  const rs = $('dRefSizeSeg').querySelector('button.on');
  p.ref_image_size = rs ? rs.dataset.drefsize : 'match';
  p.sage = $('dSage').checked;
  p.sparse = $('dSparse').checked;
  p.turbo = $('dTurbo').checked;
  p.allow_chain = $('dChainOn').checked;
  const unet = $('dUnet').value;
  if (unet) (p.models || (p.models = {})).unet = unet;
  return p;
}

/* 出片期间锁住编辑。

   不是怕用户手抖，是这时候改了根本存不住：渲染循环开跑时把 plan 读进内存，
   之后每段结束整份写回，中间任何外部写盘都会被它盖掉。以前是静默丢失，
   现在服务端会拒绝——但 scheduleSave 是改个字就触发的，不锁住就一路弹红字。

   用 readonly 而不是 disabled：文字仍可选中、可滚动，只是改不了。 */
function lockEditing(on) {
  if (lockEditing._on === on) return;         // 每 4 秒轮询一次，别反复刷 DOM
  lockEditing._on = on;
  const box = $('tab-dir');
  if (!box) return;
  box.querySelectorAll('input, textarea').forEach(el => {
    if (el.type === 'checkbox' || el.type === 'radio') el.disabled = on;
    else el.readOnly = on;
  });
  box.querySelectorAll('select, .chipx').forEach(el => {
    if ('disabled' in el) el.disabled = on;
    el.classList.toggle('locked', on);
  });
  $('dLockTip').hidden = !on;
}

function scheduleSave() {
  if (lockEditing._on) return;                // 锁着的时候连"有改动…"都不该冒出来
  clearTimeout(saveTimer);
  $('dSaved').textContent = '有改动 …';
  saveTimer = setTimeout(() => savePlan(true), 700);
}

async function savePlan(quiet) {
  try {
    const got = await api('/api/director', { action: 'save', plan: collectPlan() });
    DIR.review = got.review;
    renderReview();
    renderSteps();
    $('dSaved').textContent = '已保存 ' + new Date().toLocaleTimeString();
    if (!quiet) toast('已保存');
  } catch (e) { $('dSaved').textContent = ''; toast(e.message, true); }
}

function renderReview() {
  const r = DIR.review || { problems: [], notes: [] };
  const rows = [
    ...r.problems.map(x => ({ x, bad: true })),
    ...r.notes.map(x => ({ x, bad: false })),
  ];
  $('dReview').innerHTML = rows.map(({ x, bad }) =>
    `<div style="padding:10px 24px;border-bottom:2px solid var(--divider);
                 background:${bad ? 'var(--a100)' : 'var(--surface)'};
                 display:flex;gap:10px;align-items:flex-start">
      <span style="width:6px;height:6px;margin-top:7px;flex:none;
                   background:${bad ? 'var(--accent)' : 'var(--n500)'}"></span>
      <p style="margin:0;font-size:12.5px;color:${bad ? 'var(--a800)' : 'var(--n800)'}">${esc(x)}</p>
    </div>`).join('');
}

/* ---------- 四步操作条 ---------- */

function renderSteps(run) {
  const clips = (DIR && DIR.plan.clips) || [];
  const withPrompt = clips.filter(c => (c.prompt || '').trim()).length;
  const done = clips.filter(c => c.status === 'done').length;
  const failed = clips.filter(c => c.status === 'failed').length;
  const stitched = !!(DIR && DIR.plan.stitched);
  const running = !!(run && run.running);

  // 同一时刻只有一个红块＝下一步该点的
  let now = 'plan';
  if (clips.length && withPrompt < clips.length) now = 'prompt';
  else if (clips.length && withPrompt === clips.length && done < clips.length) now = 'render';
  else if (clips.length && done === clips.length) now = 'stitch';
  if (running && run.phase) now = run.phase === 'tidy' ? now : run.phase;

  const label = {
    plan: clips.length ? '① 生成方案 ✓' : '① 生成方案',
    prompt: clips.length && withPrompt === clips.length ? '② 写提示词 ✓'
      : withPrompt ? `② 写提示词 ${withPrompt} / ${clips.length}` : '② 写提示词',
    render: failed ? `③ 重跑失败的 ${failed} 段`
      : done && done === clips.length ? `③ ${done} / ${clips.length} ✓`
      : done ? `③ 出片 ${done} / ${clips.length}` : '③ 开始出片',
    stitch: stitched ? '④ 重新成片' : '④ 一键成片',
  };
  if (running && run.phase && label[run.phase] !== undefined) {
    const p = { plan: '① 拆分镜中', prompt: '② 写提示词', render: '③ 出片中',
                stitch: '④ 拼接中', tidy: '' }[run.phase];
    if (p) label[run.phase] = run.total ? `${p} ${run.cur} / ${run.total}` : p;
  }

  const order = ['plan', 'prompt', 'render', 'stitch'];
  const reached = { plan: true, prompt: !!clips.length,
                    render: withPrompt > 0, stitch: done > 0 };
  // ④ 缺段时不让拼：拼出来是残的，还不如写清缺几段
  const lack = clips.length ? clips.length - done : 0;
  order.forEach(k => {
    const b = $({ plan: 'stepPlan', prompt: 'stepPrompt',
                  render: 'stepRender', stitch: 'stepStitch' }[k]);
    b.textContent = label[k];
    b.className = k === now ? 'now' : reached[k] ? 'done' : 'off';
    b.disabled = running || (k === 'stitch' && (!clips.length || lack > 0))
      || (k === 'prompt' && !clips.length) || (k === 'render' && !clips.length);
  });
  $('stepNote').textContent = running ? ''
    : lack > 0 && withPrompt === clips.length ? `缺 ${lack} 段，成片先别拼` : '';
  $('btnDirStop').hidden = !running;
  $('dCount').textContent = clips.length
    ? `${clips.length} 段 · 合计 ${clips.reduce((s, c) => s + (c.seconds || 0), 0).toFixed(0)} 秒`
      + ` · 已出片 ${done}${failed ? ` · 失败 ${failed}` : ''}`
    : '还没有方案';
  $('dClipNum').textContent = clips.length ? `${clips.length} 段` : '';
}

/* ---------- 分镜表 ---------- */

const CLIP_STATUS = {
  pending: ['待生成', ''], running: ['生成中', 'run'],
  done: ['已出片', 'done'], failed: ['失败', 'err'],
};

/* 这一段用到的素材全列出来，并标上**段内编号**。
   编号按 use 顺序、每类各自从 1 数起（和 assets.manifest() 同源）——
   提示词里的 <Picture 2> 指的就是标着「图2」的那张，核对时一眼能对上。 */
const SEQ_CN = { image: '图', video: '视', audio: '音' };
const SEQ_EN = { image: 'Picture', video: 'Video', audio: 'Audio' };
const LEAD_CAP = 8;

/* use 变了就要重算：图1/图2… 是按 use 顺序数的，删掉中间一张后面全要前移 */
function seqMap(c, pool) {
  const n = { image: 0, video: 0, audio: 0 }, out = {};
  (c.use || []).forEach(id => {
    const a = pool.find(x => x.id === id);
    if (a) out[id] = { kind: a.kind, cn: `${SEQ_CN[a.kind]}${++n[a.kind]}`, i: n[a.kind] };
  });
  return out;
}

function leadThumbs(c, pool) {
  const used = (c.use || []).map(id => pool.find(a => a.id === id)).filter(Boolean);
  if (!used.length) return '';
  const seq = { image: 0, video: 0, audio: 0 };
  const cells = used.map(a => {
    const n = ++seq[a.kind];
    const ar = `aspect-ratio:${arOf(a.spec, '1 / 1')}`;
    const media = a.kind === 'image'
      ? `<img src="${esc(a.preview)}" style="${ar}" alt="">`
      : a.kind === 'video'
        ? `<video src="${esc(a.preview)}" muted preload="metadata" style="${ar}"></video>`
        : `<span class="au">🎵</span>`;
    return { n, a, html:
      `<button class="ucell" data-zoom="${esc(a.id)}"
         title="${esc(a.label || a.id)}｜提示词里写 &lt;${SEQ_EN[a.kind]} ${n}&gt;">
         ${media}<span class="ul">${esc(a.id)}·${SEQ_CN[a.kind]}${n}</span></button>` };
  });
  const shown = cells.slice(0, LEAD_CAP).map(x => x.html).join('');
  const rest = cells.length - LEAD_CAP;
  return `<div class="leadgrid">${shown}${
    rest > 0 ? `<span class="leadmore">还有 ${rest} 份</span>` : ''}</div>`;
}

/* 勾选素材后就地重排这一行：缩略图重画、chip 角标重编，不整页重绘 */
function syncClipUse(el, c, pool) {
  const map = seqMap(c, pool);
  el.querySelectorAll('.chipx').forEach(ch => {
    const s = map[ch.dataset.aid];
    let b = ch.querySelector('.cs');
    if (s) {
      if (!b) { b = document.createElement('b'); b.className = 'cs'; ch.appendChild(b); }
      b.textContent = s.cn;
      ch.title = `${ch.title.split('｜这段里是')[0]}｜这段里是 <${SEQ_EN[s.kind]} ${s.i}>`;
    } else if (b) {
      b.remove();
      ch.title = ch.title.split('｜这段里是')[0];
    }
  });
  const lead = el.querySelector('.lead');
  const old = lead.querySelector('.leadgrid');
  if (old) old.remove();
  lead.insertAdjacentHTML('beforeend', leadThumbs(c, pool));
  bindZoom(el, c);
}

function bindZoom(el, c) {
  el.querySelectorAll('[data-zoom]').forEach(th => th.onclick = () => {
    const a = (DIR.plan.pool || []).find(x => x.id === th.dataset.zoom);
    if (!a) return;
    openZoom({
      src: a.preview, kind: a.kind,
      title: `${a.id} ${a.label || ''}　·　第 ${String(c.idx).padStart(2, '0')} 段的 ${
        (th.querySelector('.ul').textContent.split('·')[1] || '').trim()}`,
      meta: [a.spec, a.note].filter(Boolean).join('　'),
    });
  });
}

function renderClips() {
  const clips = DIR.plan.clips || [];
  const pool = DIR.plan.pool || [];
  const dir = encodeURIComponent(DIR.project || '默认项目');
  const fin = $('dFinal');
  fin.hidden = !DIR.plan.stitched;
  if (DIR.plan.stitched) fin.href = `/outputs/${dir}/${encodeURIComponent(DIR.plan.stitched)}`;
  renderReview();
  renderSteps();

  if (!clips.length) {
    const hasPool = pool.length, hasScript = ($('dScript').value || '').trim().length;
    $('dClips').innerHTML = `<div class="empty">
      <div class="mk"></div>
      <h3>先给它两样东西</h3>
      <p>一个素材库（锁角色长相和音色的图 / 视频 / 音频），一段剧本（分场也行，一段梗概也行）。齐了就能拆分镜。</p>
      <div class="grid2" style="max-width:560px;margin-top:20px">
        <div style="border:1px solid var(--divider);padding:14px">
          <div class="row"><b style="font-size:14px">素材库</b>
            <span style="margin-left:auto;font-size:11px;font-weight:600;color:${hasPool ? 'var(--n700)' : 'var(--a800)'}">
              ${hasPool ? `${pool.length} 份` : '空'}</span></div>
          <p class="hint">挑个本地文件夹，里面的图 / 视频 / 音频一次扫进来</p>
          <button class="mini" style="margin-top:10px" id="emptyPool">📁 选文件夹</button>
        </div>
        <div style="border:1px solid var(--divider);padding:14px">
          <div class="row"><b style="font-size:14px">剧本</b>
            <span style="margin-left:auto;font-size:11px;font-weight:600;color:${hasScript ? 'var(--n700)' : 'var(--a800)'}">
              ${hasScript ? `${hasScript} 字` : '空'}</span></div>
          <p class="hint">整段贴进左栏，多长都行</p>
          <button class="mini" style="margin-top:10px" id="emptyScript">贴剧本</button>
        </div>
      </div>
      <div class="row" style="gap:14px;margin-top:20px">
        <button class="act" id="emptyPlan" ${hasPool && hasScript ? '' : 'disabled'}>① 生成方案</button>
        ${hasPool && hasScript ? '' :
          `<span class="sm" style="color:var(--a800)">${
            !hasPool && !hasScript ? '素材库和剧本都还是空的'
              : !hasPool ? '素材库还是空的' : '剧本还是空的'}</span>`}
      </div></div>`;
    $('emptyPool').onclick = () => { setPool(true); pickFolder(scanFolder); };
    $('emptyScript').onclick = () => { $('dScript').focus(); $('dScript').scrollIntoView({ block: 'center' }); };
    $('emptyPlan').onclick = () => $('stepPlan').click();   // 走同一个确认弹窗
    return;
  }

  const audios = pool.filter(a => a.kind === 'audio');
  $('dClips').innerHTML = clips.map((c, i) => {
    const [txt, cls] = CLIP_STATUS[c.status] || CLIP_STATUS.pending;
    const use = new Set(c.use || []);
    // chip 上带出段内编号，和左边缩略图、提示词里的 <Picture N> 三处对得上
    const map = seqMap(c, pool);
    const chips = pool.map(a => {
      const s = map[a.id];
      return `<span class="chipx${use.has(a.id) ? ' on' : ''}" data-aid="${esc(a.id)}"
             title="${esc(a.label || '')}${a.note ? ' — ' + esc(a.note.slice(0, 60)) : ''}${
               s ? `｜这段里是 <${SEQ_EN[s.kind]} ${s.i}>` : ''}"
       >${esc(a.id)} ${esc(a.label || '')}${
         s ? `<b class="cs">${esc(s.cn)}</b>` : ''}</span>`;
    }).join('');
    const prog = c.status === 'running'
      ? `<div class="bar" style="margin-top:8px"><i style="width:${runPct()}%"></i></div>
         <div class="sm dim num" style="margin-top:6px">${esc($('runStep').textContent || '')}</div>`
      : '';
    const lead = prog + leadThumbs(c, pool);
    // 成片按方案画幅显示：9:16 的片子就竖着放，别裁成一条
    const vid = c.status === 'done' && c.file
      ? `<video class="cvid" src="/outputs/${dir}/${encodeURIComponent(c.file)}#t=0.1"
                style="aspect-ratio:${arOf(DIR.plan.aspect, '16 / 9')}"
                controls preload="metadata"></video>` : '';
    const err = c.error ? `<div class="note" style="margin-top:10px">
        <div style="font-weight:600">ComfyUI 报错</div>
        <div style="margin-top:2px;font-size:11.5px">${esc(c.error)}</div></div>` : '';
    const tail = c.status === 'done'
      ? `<span class="link mute num" style="margin-left:auto;font-weight:400">seed ${esc(String(c.seed || 0))}${
          c.secs ? ` · ${fmtDur(c.secs)}` : ''}</span>` : '';
    // 重跑不覆盖旧版，这里给个下拉在历史版本之间切（只改指针，不重渲染）
    const tks = c.takes || [];
    const vsel = tks.length > 1
      ? `<select class="ctake" title="这一段出过 ${tks.length} 版，切换只改选用哪一版，不会重新生成">
           ${tks.map((t, k) => `<option value="${k}"${k === (c.take || 0) ? ' selected' : ''}
             >v${k + 1}/${tks.length}${t.at ? ' · ' + esc(t.at.slice(5, 16)) : ''}</option>`).join('')}
         </select>` : '';
    return `<div class="cliprow${c.status === 'running' ? ' now' : ''}" data-i="${i}">
      <div class="lead">
        <div class="cnum">${String(c.idx).padStart(2, '0')}</div>
        ${lead}
      </div>
      <div class="body">
        <div class="chead">
          <input class="ctitle" value="${esc(c.title || '')}">
          <input class="csec" type="number" min="2" max="15" step="0.5" value="${c.seconds}">
          <span class="sm dim">秒 · ${c.shots} 镜</span>
          <label class="ck2" title="接住上一段的最后一刻，接缝看不出来。只适合同一镜头内的连续动作。">
            <input type="checkbox" class="cchain"${c.chain ? ' checked' : ''}
                   ${i === 0 ? 'disabled' : ''}> 接力</label>
          ${vsel}
          <span class="stage ${cls}" style="margin-left:auto">${txt}</span>
        </div>
        <div class="cuse"><span class="sm dim" style="margin-right:2px">素材</span>
          ${chips || '<span class="sm dim">素材库是空的</span>'}</div>
        ${audios.length ? `<div class="cuse" style="margin-top:6px"><span class="sm dim" style="margin-right:2px">配音</span>
          <select class="cguide" title="配音驱动：这一段照这条音频对口型、配画面（走 AddGuide 节点，不占参考槽位；音频比段长的部分自动裁掉）">
            <option value="">无 · 按提示词自己出声</option>
            ${audios.map(a => `<option value="${esc(a.id)}"${c.guide === a.id ? ' selected' : ''}>${esc(a.id)} ${esc(a.label || a.name || '')}</option>`).join('')}
          </select></div>` : ''}
        <textarea class="cbeat" rows="2" placeholder="这一段拍什么">${esc(c.beat || '')}</textarea>
        <details class="cpbox"${c.prompt ? '' : ' hidden'}>
          <summary>提示词 ${(c.prompt || '').length} 字</summary>
          <textarea class="cprompt" rows="10">${esc(c.prompt || '')}</textarea>
        </details>
        ${vid}${err}
        <div class="acts">
          ${c.prompt ? '' : '<span class="sm dim">还没提示词</span>'}
          <button class="link" data-act="prompt">${c.prompt ? '重写' : '只写这一段'}</button>
          <span class="vr"></span>
          <button class="link" data-act="render">${c.status === 'done' ? '重跑' : '单独跑'}</button>
          ${c.status === 'done' && c.file
            ? `<a class="link" href="/outputs/${dir}/${encodeURIComponent(c.file)}" download>下载</a>` : ''}
          <button class="link mute" data-act="del">删除</button>
          ${tail}
        </div>
      </div>
    </div>`;
  }).join('');

  $('dClips').querySelectorAll('.cliprow').forEach(el => {
    const i = +el.dataset.i, c = DIR.plan.clips[i];
    el.querySelector('.ctitle').onchange = e => { c.title = e.target.value; scheduleSave(); };
    el.querySelector('.csec').onchange = e => {
      c.seconds = Math.max(2, Math.min(15, parseFloat(e.target.value) || 5));
      e.target.value = c.seconds; scheduleSave();
    };
    el.querySelector('.cchain').onchange = e => { c.chain = e.target.checked; scheduleSave(); };
    const gd = el.querySelector('.cguide');
    if (gd) gd.onchange = e => { c.guide = e.target.value || ''; scheduleSave(); };
    const tk = el.querySelector('.ctake');
    if (tk) tk.onchange = async e => {
      // 走服务端而不是本地改 plan：切完要重算体检（下游接力段可能因此断链）
      try {
        DIR = await api('/api/director', { action: 'take', idx: c.idx, take: +e.target.value });
        renderClips();
      } catch (err) { toast(err.message, true); e.target.value = c.take || 0; }
    };
    el.querySelector('.cbeat').onchange = e => { c.beat = e.target.value; scheduleSave(); };
    const pr = el.querySelector('.cprompt');
    if (pr) pr.onchange = e => { c.prompt = e.target.value; scheduleSave(); };
    bindZoom(el, c);
    el.querySelectorAll('.chipx').forEach(ch => ch.onclick = () => {
      const aid = ch.dataset.aid;
      const set = new Set(c.use || []);
      set.has(aid) ? set.delete(aid) : set.add(aid);
      // 保持素材库顺序，编号才可预期
      c.use = (DIR.plan.pool || []).filter(a => set.has(a.id)).map(a => a.id);
      ch.classList.toggle('on');
      syncClipUse(el, c, DIR.plan.pool || []);   // 段内编号会整体前移，就地重排
      scheduleSave();
    });
    el.querySelectorAll('[data-act]').forEach(b => b.onclick = async () => {
      const act = b.dataset.act;
      if (act === 'del') {
        DIR.plan.clips.splice(i, 1);
        DIR.plan.clips.forEach((x, k) => (x.idx = k + 1));
        if (DIR.plan.clips[0]) DIR.plan.clips[0].chain = false;
        renderClips(); savePlan(true);
        return;
      }
      await savePlan(true);
      const no = String(c.idx).padStart(2, '0');
      if (act === 'prompt') {
        if (!c.prompt) return dirRun('prompt', { only: c.idx, overwrite: true });
        return modal(`重写第 ${no} 段的提示词`,
          `<p>现有的 ${(c.prompt || '').length} 字提示词会被<b>整段覆盖</b>。只写文字，不占显卡。</p>
           <p class="hint">引擎：${esc($('llmName').textContent)}</p>`,
          [{ label: '取消', onClick: () => true },
           { label: '重写', primary: true,
             onClick: () => { dirRun('prompt', { only: c.idx, overwrite: true }); return true; } }]);
      }
      const [lo, hi] = estRange([c]);
      modal(c.status === 'done' ? `重跑第 ${no} 段` : `单独跑第 ${no} 段`, `
        <p>${c.status === 'done'
            ? '会重新出一遍，旧文件被新的替换。'
            : '只跑这一段，其它段不动。'}这一步要占显卡。</p>
        <div class="spec" style="margin-top:0">
          <span>片段</span><span>${no} ${esc(c.title || '')} · ${c.seconds} 秒</span>
          <span>预计</span><span>${fmtMins(lo)} – ${fmtMins(hi)}</span>
        </div>`,
        [{ label: '取消', onClick: () => true },
         { label: c.status === 'done' ? '重跑这一段' : '跑这一段', primary: true,
           onClick: () => { dirRun('render', { only: c.idx, overwrite: true }); return true; } }]);
    });
  });
}

function runPct() {
  return parseFloat(($('runFill').style.width || '0').replace('%', '')) || 0;
}

$('btnAddClip').onclick = () => {
  const clips = DIR.plan.clips || (DIR.plan.clips = []);
  const n = clips.length + 1;
  clips.push({
    idx: n, title: `第 ${n} 段`, seconds: DIR.plan.clip_seconds || 8,
    shots: 1, chain: false, use: [], beat: '', prompt: '', status: 'pending',
    file: '', error: '', seed: 0, secs: 0, slot: 0,
  });
  renderClips(); savePlan(true);
  // 加一段会立刻写进方案，给个后悔药，免得点错了还要自己找回去删
  toast(`已加第 ${n} 段（空的，还要写梗概和提示词）`, false, {
    fn: () => {
      const i = DIR.plan.clips.findIndex(c => c.idx === n);
      if (i < 0) return;
      DIR.plan.clips.splice(i, 1);
      DIR.plan.clips.forEach((x, k) => (x.idx = k + 1));
      renderClips(); savePlan(true);
      toast('已撤销');
    },
  });
};

/* ---------- 跑起来 ---------- */

async function dirRun(phase, opts) {
  try {
    await savePlan(true);
    await api('/api/director', { action: 'run', phase, ...(opts || {}) });
    toast({ tidy: 'AI 正在看素材 …', plan: '开始拆分镜 …', prompt: '开始写提示词 …',
            render: '开始出片 …', stitch: '开始拼接 …' }[phase]);
    pollDir(true);
  } catch (e) { toast(e.message, true); }
}

/* 长任务一律先说清「要跑什么、跑多久」再提交 —— 显卡一占就是几十分钟，
   点错的代价太大，尤其 ③ 长得像进度条、很容易顺手点到。 */
function estRange(clips) {
  const q = segGet($('dQualitySeg'), 'high');
  const steps = parseInt($('dSteps2').value) || 25;
  const rate = q === 'high' ? 1.2 : 0.4;       // 分钟 / 秒成片，按 RTX 4090、25 步
  const mid = clips.reduce((s, c) => s + (c.seconds || 0), 0) * rate * (steps / 25);
  return [Math.max(1, Math.round(mid * 0.8)), Math.round(mid * 1.4) + 1];
}
function fmtMins(m) {
  return m < 60 ? `${m} 分钟` : `${Math.floor(m / 60)} 小时 ${String(m % 60).padStart(2, '0')} 分`;
}
function renderScope(clips) {
  const [lo, hi] = estRange(clips);
  const secs = clips.reduce((s, c) => s + (c.seconds || 0), 0);
  const q = segGet($('dQualitySeg'), 'high') === 'high' ? '高清' : '标准';
  const unet = $('dUnet').value;
  return `<div class="spec" style="margin-top:0">
      <span>要跑</span><span>${clips.length} 段 · 合计 ${secs.toFixed(0)} 秒成片</span>
      <span>规格</span><span>${esc(q)} · ${esc(segGet($('dAspectSeg'), '16:9'))} · ${parseInt($('dSteps2').value) || 25} 步</span>
      <span>模型档</span><span>${esc(unet ? unetTier(unet) : '默认')}</span>
      <span>预计</span><span>${fmtMins(lo)} – ${fmtMins(hi)}</span>
    </div>
    <p class="hint">按 RTX 4090 估的，你的卡更慢就按比例往上加。跑起来后显卡被占着，
      生成页要等它跑完；中途可以随时「停下」，已出成的段不会白跑。</p>`;
}

$('dSteps').querySelectorAll('[data-phase]').forEach(b => b.onclick = () => {
  const phase = b.dataset.phase;
  const clips = DIR.plan.clips || [];
  const withPrompt = clips.filter(c => (c.prompt || '').trim()).length;
  const todo = clips.filter(c => c.status !== 'done' && (c.prompt || '').trim());
  const failed = clips.filter(c => c.status === 'failed');

  if (phase === 'plan') {
    if (clips.length) {
      return modal('重新生成方案',
        `<p>已经有方案了，重拆会<b>覆盖现有的全部片段</b>（包括写好的
          ${withPrompt} 段提示词和素材选择）。已出的片子不会被删。</p>`,
        [{ label: '取消', onClick: () => true },
         { label: '确认重拆', primary: true, onClick: () => { dirRun('plan'); return true; } }]);
    }
    return modal('生成方案', `
      <p>让分镜引擎读一遍素材和剧本，拆成一段段的分镜表。这一步只写文字，不占显卡。</p>
      <div class="spec" style="margin-top:0">
        <span>素材</span><span>${(DIR.plan.pool || []).length} 份</span>
        <span>剧本</span><span>${($('dScript').value || '').length} 字</span>
        <span>目标</span><span>${parseInt($('dTotal').value) || '由 AI 决定'} 秒 · 每段约 ${$('dPer').value} 秒</span>
        <span>引擎</span><span>${esc($('llmName').textContent)}</span>
      </div>`,
      [{ label: '取消', onClick: () => true },
       { label: '开始拆分镜', primary: true, onClick: () => { dirRun('plan'); return true; } }]);
  }

  if (phase === 'prompt') {
    const lack = clips.length - withPrompt;
    if (!lack) {
      return modal('都已经写过了',
        `<p>${clips.length} 段全部有提示词。默认只补没写的 —— 现在没有要补的了。</p>
         <p class="hint">要重写就选「全部重写」，已写好的 ${clips.length} 段会被覆盖。</p>`,
        [{ label: '取消', onClick: () => true },
         { label: `全部重写 ${clips.length} 段`, primary: true,
           onClick: () => { dirRun('prompt', { overwrite: true }); return true; } }]);
    }
    return modal('写提示词', `
      <p>给还没写的 <b>${lack}</b> 段逐段写成官方六段式（已写好的 ${withPrompt} 段不动）。
         每段一次引擎调用，只写文字，不占显卡。</p>
      <p class="hint">引擎：${esc($('llmName').textContent)}</p>`,
      [{ label: '取消', onClick: () => true },
       { label: `写这 ${lack} 段`, primary: true,
         onClick: () => { dirRun('prompt', { overwrite: false }); return true; } }]);
  }

  if (phase === 'render') {
    if (!todo.length) {
      if (withPrompt < clips.length)
        return modal('还有段没提示词',
          `<p>${clips.length - withPrompt} 段还没写提示词，跑不了。先点「② 写提示词」。</p>`,
          [{ label: '知道了', primary: true, onClick: () => true }]);
      return modal(`${clips.length} 段都已出片`, `
        <p>没有要补的段了。要重跑就选下面这个 —— <b>${clips.length} 段会全部重跑一遍</b>，
           旧文件被新的替换。</p>
        ${renderScope(clips)}`,
        [{ label: '取消', onClick: () => true },
         { label: `重跑全部 ${clips.length} 段`, primary: true,
           onClick: () => { dirRun('render', { redo_all: true }); return true; } }]);
    }
    return modal(failed.length ? `重跑失败的 ${failed.length} 段` : '开始出片', `
      <p>${failed.length
          ? `${failed.length} 段失败、${todo.length - failed.length} 段还没跑，一起补上。`
          : `跳过已出成的 ${clips.length - todo.length} 段，只跑剩下的。`}</p>
      ${renderScope(todo)}`,
      [{ label: '取消', onClick: () => true },
       { label: `开跑 ${todo.length} 段`, primary: true,
         onClick: () => { dirRun('render', {}); return true; } }]);
  }

  if (phase === 'stitch') {
    const secs = clips.reduce((s, c) => s + (c.seconds || 0), 0);
    return modal(DIR.plan.stitched ? '重新拼成片' : '一键成片', `
      <p>把 ${clips.length} 段按顺序拼成一支片子（约 ${secs.toFixed(0)} 秒）。
         用 ffmpeg 在本机拼，不占显卡，通常十几秒就好。</p>
      ${DIR.plan.stitched ? `<p class="hint">会生成新文件，上一版成片 ${esc(DIR.plan.stitched)} 保留。</p>` : ''}`,
      [{ label: '取消', onClick: () => true },
       { label: '开始拼接', primary: true, onClick: () => { dirRun('stitch', {}); return true; } }]);
  }
});
$('btnDirStop').onclick = () => api('/api/director', { action: 'cancel' })
  .then(() => toast('已请求停止')).catch(e => toast(e.message, true));

async function pollDir(force) {
  clearTimeout(dirTimer);
  if (document.body.dataset.tab !== 'dir' && !force) return;
  let r;
  try { r = await api('/api/director/run'); }
  catch (e) { dirTimer = setTimeout(pollDir, 4000); return; }

  $('dLog').textContent = (r.logs || []).join('\n') + (r.error ? '\n\n' + r.error : '');
  $('dLog').scrollTop = 1e6;

  // 进度条：整体跑到第几段为主，段内采样进度做细分
  const seg2 = r.total ? (r.cur - 1 + (r.max_step ? r.step / r.max_step : 0)) / r.total : 0;
  if (r.running) {
    showRun('dir', {
      pct: Math.max(2, seg2 * 100), stage: r.stage, cls: 'run',
      step: r.total ? `第 ${r.cur} / ${r.total} 段${
        r.max_step && r.step ? ` · 本段 ${r.step} / ${r.max_step} 步` : ''}` : '',
      time: r.elapsed ? `已用 ${fmtDur(r.elapsed)}` : '',
      what: r.clip || '', project: r.project || '', stopping: r.stopping || '',
    });
  } else if (runbarOwner === 'dir') hideRun('dir');
  syncGenBlock();

  if (r.error && !r.running)
    showFail('dir', `${r.stage || '导演'}${r.clip ? ' · ' + r.clip : ''} · ${r.error.split('\n')[0]}`, r.error);
  else if (!r.error) hideFail('dir');

  if (DIR) renderSteps(r);
  ['btnTidy', 'btnAddClip'].forEach(id => $(id).disabled = r.running);
  lockEditing(r.running && r.project === PROJECT);
  if (r.error && !pollDir._told) { pollDir._told = r.error; $('dLogBox').open = true; }
  if (!r.error) pollDir._told = '';

  // 跑完一轮就把方案和画廊都刷新，产物立刻能看
  if (!r.running && pollDir._was) { await loadDirector(); loadGallery(); }
  pollDir._was = r.running;
  if (r.running || document.body.dataset.tab === 'dir')
    dirTimer = setTimeout(pollDir, r.running ? 1500 : 6000);
}
