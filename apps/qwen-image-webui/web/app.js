/* Qwen Image 2.1 · 图像工坊 —— 前端逻辑（无框架）。
   状态很少：refs（参考图数组）、表单、任务轮询、画廊。模式不用选，refs 为空就是文生图。
   提示词是 contenteditable：参考图以胶囊嵌在文字里（输入 @ 选），提交时序列化成 <imageN>。
   布局：画廊铺满，底部撰写坞；参数细节在坞上方的弹层里；进行中的任务是画廊里的第一张卡。 */
'use strict';

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];

const ASPECTS = ['1:1', '2:3', '3:2', '3:4', '4:3', '9:16', '16:9', '21:9'];
// 清晰度统一用 K：像素总量相当于 side×side（1K = 1024²，2K = 2048² = 4 MP），比例另选。
// 参考图预算和输出尺寸用同一把尺子，节点里 resolution 的定义也正是 resolution² 的像素预算。
const TIERS = [
  { k: '0.75K', side: 768 },
  { k: '1K', side: 1024, note: '默认' },
  { k: '1.5K', side: 1536 },
  { k: '2K', side: 2048, note: '原生上限' },
];
// 参考图：0 = 原图只取 32 倍数（官方模板的默认值）
const RES_TIERS = [
  { v: 0, k: '原图', note: '默认 · 不缩放' }, { v: 768, k: '0.75K' }, { v: 1024, k: '1K' },
  { v: 1536, k: '1.5K' }, { v: 2048, k: '2K' },
];

const PRESETS = [
  { t: '去背景', need: 1, p: 'Remove the background, and output a PNG image' },
  { t: '透明底文生图', need: 0,
    p: 'This is an RGBA format image with transparency. [在这里写主体描述]. The image has an alpha channel and a transparent background.' },
  { t: '换装', need: 2,
    p: 'Keep the character and pose in <image1> unchanged, put the clothing from <image2> on the character, preserve the original facial features, hair, body shape and pose, the garment fits naturally on the body with realistic fabric texture and natural folds, keep the original background and lighting.' },
  { t: '换背景', need: 1,
    p: 'Keep the subject in <image1> exactly unchanged, replace the background with [新背景描述], match the lighting and perspective so the subject sits naturally in the new scene.' },
  { t: '风格化', need: 1,
    p: 'Turn <image1> into a [风格，如 watercolor illustration / anime / 3D clay render] style, keep the composition, identity and pose unchanged.' },
  { t: '海报文字', need: 0,
    p: 'A clean poster design. Large title text "[标题]" at the top, subtitle "[副标题]" below, [画面主体描述], balanced layout, high contrast typography, legible text.' },
];

const state = {
  refs: [],                // {name(ComfyUI 里的文件名), url(本地预览), width, height, orig}
  meta: null,
  gallery: [],            // 只是「已经拉下来的那一段」，不是全部；翻到底再要下一页
  total: 0,               // 当前筛选 / 搜索下服务端有多少条
  totalAll: 0,            // 不筛不搜时的总数，用来显示「38 / 1456」
  loading: false,
  end: false,             // 已经拉到底
  seq: 0,                 // 拉的过程中用户又换了筛选：旧请求回来直接丢掉
  jobs: [],                // 进行中 / 排队 / 最近失败的任务，画廊前面的卡
  dismissed: new Set(),    // 用户点过「知道了」的失败任务
  seenDone: new Set(),
  polling: null,
  lb: null,                // 详情弹窗：{kind:'gallery'|'ref', item, view:'result'|refIndex, compare:bool}
  aspect: '3:4',           // 选中的比例：'orig' | '1:1' | ... | '21:9' | 'custom'
  tier: 1,                 // 标准比例下的 TIERS 下标（1K）
  origScale: '2k',         // 原图比例下的档位：'1x' | '1.5x' | '2x' | '2k'
  customW: 1024,           // 自定义宽度
  customH: 1024,           // 自定义高度
  customLock: true,        // 自定义长宽比是否锁定
  resolution: 0,           // 参考图预算，0 = 原图
  filter: 'all',           // 画廊筛选：all | fav | private | t2i | edit | alpha
  q: '',                   // 画廊搜索词
  peek: false,             // 「隐私」分组里临时揭开隐私图；只活在这一页，切分组 / 离开页面就关
  pop: null,               // 当前打开的参数弹层 id
  llm: null,               // 「AI 润色」的模型桥状态（/api/llm）；没连就不出按钮
};
const EMBED = document.documentElement.dataset.embed === 'dsh';   // 嵌在 DeepSeek Harness 插件面板里

// ---------- 工具 ----------
function toast(msg, opts = {}) {
  const box = $('#toasts');
  const el = document.createElement('div');
  el.className = 'toast' + (opts.bad ? ' bad' : '');
  el.textContent = msg;
  if (opts.action) {
    const a = document.createElement('a');
    a.textContent = opts.action;
    a.onclick = () => { opts.onAction(); el.remove(); };
    el.appendChild(a);
  }
  box.appendChild(el);
  setTimeout(() => el.remove(), opts.ms || 4500);
}
async function api(path, opts = {}) {
  const r = await fetch(path, opts);
  let data = null;
  try { data = await r.json(); } catch (e) { /* 非 JSON */ }
  if (!r.ok) throw new Error((data && data.error) || `HTTP ${r.status}`);
  return data;
}
const fmtSec = s => s >= 60 ? `${Math.floor(s / 60)}分${Math.round(s % 60)}秒` : `${Math.round(s)}秒`;
const fmtGB = b => (b / 1073741824).toFixed(1) + 'G';
const pad2 = n => String(n).padStart(2, '0');
/** 卡片角标用：今天只给时分，更早的带月日 */
function fmtWhen(ts) {
  if (!ts) return '';
  const d = new Date(ts * 1000), hm = `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
  return d.toDateString() === new Date().toDateString() ? hm : `${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${hm}`;
}
function fmtDate(ts) {
  const d = new Date(ts * 1000);
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
}
function esc(s) { return String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c])); }
const svg = (name, cls = '') => `<svg${cls ? ` class="${cls}"` : ''}><use href="#i-${name}"/></svg>`;
/** 「透明底」以服务端解 PNG alpha 的结果为准（模型出的图一律 RGBA，看提示词或通道都不准） */
const isAlpha = it => it.alpha === true;

function sizeFor(aspect, side, multiple = 32) {
  const [a, b] = aspect.split(':').map(Number);
  const ratio = a / b, total = side * side;          // K 档：像素总量 = side²
  let w = Math.sqrt(total * ratio), h = w / ratio;
  w = Math.max(multiple, Math.round(w / multiple) * multiple);
  h = Math.max(multiple, Math.round(h / multiple) * multiple);
  return [w, h];
}
// 参考图按预算缩放后的尺寸（复刻 TextEncodeQwenImage21 的算法）
function refSize(r, budget) {
  if (!r || !r.width || !r.height) return null;
  let w = r.width, h = r.height;
  if (budget > 0) {
    const ratio = w / h;
    w = Math.round(Math.sqrt(budget * budget * ratio) / 32) * 32;
    h = Math.round(Math.sqrt(budget * budget / ratio) / 32) * 32;
  } else { w = Math.round(w / 32) * 32; h = Math.round(h / 32) * 32; }
  return [Math.max(32, w), Math.max(32, h)];
}

function round32(n) {
  return Math.max(32, Math.round(n / 32) * 32);
}

// 原图比例下的等比缩放档位（1.0x 原图、1.5x、2.0x、2K 原生上限）
function getOrigTiers(r0) {
  if (!r0 || !r0.width || !r0.height) return [];
  const rw = r0.width, rh = r0.height;
  const s2k = refSize(r0, 2048);
  const mult2k = +(s2k[0] / rw).toFixed(2);
  const tiers = [
    { key: '1x', k: '1.0x', note: '原图尺寸', w: round32(rw), h: round32(rh) }
  ];
  if (mult2k > 1.25) {
    tiers.push({
      key: '1.5x', k: '1.5x', note: '等比放大',
      w: round32(rw * 1.5), h: round32(rh * 1.5)
    });
  }
  if (mult2k > 1.75) {
    tiers.push({
      key: '2x', k: '2.0x', note: '等比放大',
      w: round32(rw * 2.0), h: round32(rh * 2.0)
    });
  }
  tiers.push({
    key: '2k', k: '2K', note: mult2k !== 1 ? `原生上限 · ${mult2k}x` : '原生上限',
    w: s2k[0], h: s2k[1]
  });
  return tiers.filter((t, i, arr) => {
    if (t.w * t.h > 5_000_000 && t.key !== '1x') return false;
    return arr.findIndex(x => x.w === t.w && x.h === t.h) === i;
  });
}

function curSize() {
  const r0 = state.refs[0];
  if (state.aspect === 'orig' && r0 && r0.width && r0.height) {
    const tiers = getOrigTiers(r0);
    const hit = tiers.find(t => t.key === state.origScale) || tiers[tiers.length - 1];
    return hit ? [hit.w, hit.h] : [round32(r0.width), round32(r0.height)];
  }
  if (state.aspect === 'custom') {
    const w = round32(state.customW || 1024);
    const h = round32(state.customH || 1024);
    return [Math.min(4096, Math.max(256, w)), Math.min(4096, Math.max(256, h))];
  }
  const aspect = ASPECTS.includes(state.aspect) ? state.aspect : '3:4';
  const tier = TIERS[state.tier] ? state.tier : 1;
  return sizeFor(aspect, TIERS[tier].side);
}

// ---------- 提示词编辑器（@ 参考图胶囊）----------
const ed = { el: null, pick: null, open: false, items: [], idx: 0, atRange: null, insertNext: false };

function refLabel(i) { return `图${i + 1}`; }
function refByName(name) { return state.refs.find(r => r.name === name); }

/** 参考图的小图：上传中用本地 blob 预览；传完了用服务端缩略图，别拿十几 MB 的原图当图标（老记录没 thumb 字段就按 url 拼） */
function refThumb(r) {
  if (!r || !r.url) return '';
  if (r.uploading || !r.url.startsWith('/uploads/')) return r.url;
  return r.thumb || ('/api/thumb?up=' + encodeURIComponent(r.url.slice(9)));
}

function chipHTML(r) {
  const i = state.refs.indexOf(r);
  return `<span class="chip" contenteditable="false" data-ref="${esc(r.name)}"><img src="${esc(refThumb(r))}" draggable="false" alt=""><i>${refLabel(i)}</i></span>`;
}

/** 编辑器内容 → 纯文本（胶囊 → <imageN>，块级 → 换行）。返回 {text, dropped} */
function promptText() {
  let dropped = 0;
  const walk = node => {
    let out = '';
    for (const n of node.childNodes) {
      if (n.nodeType === 3) { out += n.textContent.replace(/ /g, ' '); continue; }
      if (n.nodeType !== 1) continue;
      if (n.classList.contains('chip')) {
        const r = refByName(n.dataset.ref);
        if (r) out += `<image${state.refs.indexOf(r) + 1}>`; else dropped++;
        continue;
      }
      if (n.tagName === 'BR') { out += '\n'; continue; }
      const block = /^(DIV|P)$/.test(n.tagName);
      if (block && out && !out.endsWith('\n')) out += '\n';
      out += walk(n);
      if (block && !out.endsWith('\n')) out += '\n';
    }
    return out;
  };
  return { text: walk(ed.el).replace(/\n+$/, '').trim(), dropped };
}

/** 纯文本 → 编辑器内容；<imageN> 有对应参考图就变胶囊，没有就保留字面 */
function setPromptText(text) {
  const parts = String(text || '').split(/(<image\d+>)/);
  let html = '';
  for (const part of parts) {
    const m = /^<image(\d+)>$/.exec(part);
    const r = m && state.refs[parseInt(m[1], 10) - 1];
    if (r && r.name) html += chipHTML(r);            // 还在上传（没有文件名）的先留字面，传完 relink 再转
    else html += esc(part).replace(/\n/g, '<br>');
  }
  ed.el.innerHTML = html;
}

/** 参考图变了之后：胶囊重编号、没了的标红、字面 <imageN> 能变胶囊的变胶囊 */
function relinkChips() {
  $$('.chip', ed.el).forEach(c => {
    const r = refByName(c.dataset.ref);
    c.classList.toggle('gone', !r);
    $('i', c).textContent = r ? refLabel(state.refs.indexOf(r)) : '已移除';
  });
  if (!state.refs.some(r => r.name)) return;
  const tw = document.createTreeWalker(ed.el, NodeFilter.SHOW_TEXT);
  const nodes = [];
  while (tw.nextNode()) if (/<image\d+>/.test(tw.currentNode.textContent)) nodes.push(tw.currentNode);
  for (const n of nodes) {
    const frag = document.createDocumentFragment();
    for (const part of n.textContent.split(/(<image\d+>)/)) {
      const m = /^<image(\d+)>$/.exec(part);
      const r = m && state.refs[parseInt(m[1], 10) - 1];
      if (r && r.name) { const t = document.createElement('template'); t.innerHTML = chipHTML(r); frag.appendChild(t.content); }
      else if (part) frag.appendChild(document.createTextNode(part));
    }
    n.replaceWith(frag);
  }
}

function focusEnd() {
  ed.el.focus();
  const sel = getSelection(), rg = document.createRange();
  rg.selectNodeContents(ed.el); rg.collapse(false);
  sel.removeAllRanges(); sel.addRange(rg);
}

/** 光标处（或末尾）插入一个参考图胶囊；用 execCommand 是为了保留原生撤销 */
function insertChip(r, replaceRange = null) {
  const sel = getSelection();
  if (replaceRange) { ed.el.focus(); sel.removeAllRanges(); sel.addRange(replaceRange); }
  else if (!sel.rangeCount || !ed.el.contains(sel.anchorNode)) focusEnd();
  document.execCommand('insertHTML', false, chipHTML(r) + ' ');
  closePicker();
  syncUI();
}

/** 光标前是不是 "@xxx"：是就返回覆盖这段的 Range 和过滤词 */
function atContext() {
  const sel = getSelection();
  if (!sel.rangeCount || !sel.isCollapsed) return null;
  const n = sel.anchorNode;
  if (!n || n.nodeType !== 3 || !ed.el.contains(n)) return null;
  const before = n.textContent.slice(0, sel.anchorOffset);
  const m = /@([^\s@<>]{0,12})$/.exec(before);
  if (!m) return null;
  const rg = document.createRange();
  rg.setStart(n, sel.anchorOffset - m[0].length);
  rg.setEnd(n, sel.anchorOffset);
  return { range: rg, filter: m[1] };
}

function openPicker(ctx) {
  ed.atRange = ctx.range;
  const f = ctx.filter.toLowerCase();
  ed.items = state.refs
    .map((r, i) => ({ r, i }))
    // 纯数字只按编号匹配（"@1" 不能因为图2 的文件名里有个 1 就把它也列出来）；带字母才去碰文件名
    .filter(({ r, i }) => !r.uploading && (!f || String(i + 1).startsWith(f) || refLabel(i).includes(f)
      || (!/^\d+$/.test(f) && (r.orig || '').toLowerCase().includes(f))));
  ed.idx = 0;
  ed.open = true;
  renderPicker();
  // 贴着光标上方（坞在底部，往下多半没空间）；放不下就往下
  const rect = ctx.range.getBoundingClientRect();
  const p = ed.pick;
  p.hidden = false;
  const pw = p.offsetWidth, ph = p.offsetHeight;
  let left = Math.min(rect.left, innerWidth - pw - 8), top = rect.top - ph - 6;
  if (top < 8) top = Math.min(innerHeight - ph - 8, rect.bottom + 6);
  p.style.left = `${Math.max(8, left)}px`;
  p.style.top = `${top}px`;
}
function closePicker() { ed.open = false; ed.pick.hidden = true; ed.atRange = null; }
function renderPicker() {
  const p = ed.pick;
  const rows = ed.items.map(({ r, i }, k) => `
    <div class="atitem ${k === ed.idx ? 'on' : ''}" data-k="${k}">
      <img src="${esc(refThumb(r))}" alt=""><b>${refLabel(i)}</b>
      <small>${i === 0 ? '编辑目标' : (r.width ? `${r.width}×${r.height}` : '')}</small>
    </div>`);
  const head = state.refs.length ? '<div class="ath">↑↓ 选择 · Enter 插入 · Esc 关闭</div>' : '<div class="ath">还没有参考图</div>';
  const addOn = ed.idx === ed.items.length ? 'on' : '';
  p.innerHTML = head + rows.join('') + `<div class="atitem add ${addOn}" data-k="add"><span class="plus">＋</span><b>添加参考图…</b></div>`;
  $$('.atitem', p).forEach(el => {
    el.onmousedown = e => e.preventDefault();          // 别让编辑器失焦
    el.onclick = () => pickItem(el.dataset.k);
  });
}
function pickItem(k) {
  if (k === 'add') {
    // 先把 "@xx" 删掉，再去选文件；选完的图会自动插到光标处
    if (ed.atRange) { getSelection().removeAllRanges(); getSelection().addRange(ed.atRange); document.execCommand('delete'); }
    closePicker();
    ed.insertNext = true;
    $('#fileIn').click();
    return;
  }
  const it = ed.items[parseInt(k, 10)];
  if (it) insertChip(it.r, ed.atRange);
}

function bindEditor() {
  ed.el = $('#prompt');
  ed.pick = $('#atPick');
  ed.el.addEventListener('input', () => {
    const ctx = atContext();
    if (ctx) openPicker(ctx); else if (ed.open) closePicker();
    syncUI();
  });
  ed.el.addEventListener('keydown', e => {
    if (ed.open) {
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault();
        const n = ed.items.length + 1;                 // 末尾多一项「添加」
        ed.idx = (ed.idx + (e.key === 'ArrowDown' ? 1 : n - 1)) % n;
        renderPicker();
        return;
      }
      if (e.key === 'Enter' || e.key === 'Tab') {
        e.preventDefault();
        pickItem(ed.idx < ed.items.length ? String(ed.idx) : 'add');
        return;
      }
      if (e.key === 'Escape') { e.preventDefault(); closePicker(); return; }
    }
    if (e.key === 'Escape' && dockEmpty()) { ed.el.blur(); setCollapsed(true); return; }
    if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') { e.preventDefault(); generate(); }
  });
  // 粘贴只收纯文本，别把网页样式带进来；里面的 <imageN> 会被 relink 成胶囊
  ed.el.addEventListener('paste', e => {
    const files = [...(e.clipboardData.items || [])].filter(i => i.kind === 'file');
    if (files.length) return;                          // 图片粘贴交给全局处理
    e.preventDefault();
    document.execCommand('insertText', false, e.clipboardData.getData('text/plain'));
    relinkChips();
    syncUI();
  });
  document.addEventListener('mousedown', e => { if (ed.open && !ed.pick.contains(e.target) && !ed.el.contains(e.target)) closePicker(); });
}

// ---------- 表单 ----------
function readForm() {
  const seedRaw = $('#seed').value.trim();
  const [w, h] = curSize();
  let aspectStr = state.aspect;
  if (state.aspect === 'orig' || state.aspect === 'custom') {
    aspectStr = ratioLabel(w, h);
  }
  return {
    prompt: promptText().text,
    negative: $('#negative').value,
    refs: state.refs.map(r => r.name),
    aspect: aspectStr,
    megapixels: +(w * h / (1024 * 1024)).toFixed(3),
    width: w, height: h,
    resolution: state.resolution,
    custom_size: true,
    steps: parseInt($('#steps').value, 10),
    cfg: parseFloat($('#cfg').value),
    seed: seedRaw === '' ? -1 : (parseInt(seedRaw, 10) || -1),
    sampler: $('#sampler').value,
    scheduler: $('#scheduler').value,
    count: parseInt($('#count').value, 10),
  };
}

/** 按给定宽高反推比例与档位：先找完全相等的，找不到按面积最接近的 */
function pickSizeFor(width, height, aspect) {
  const cands = aspect && ASPECTS.includes(aspect) ? [aspect] : ASPECTS;
  let best = null;
  for (const a of cands) for (let t = 0; t < TIERS.length; t++) {
    const [w, h] = sizeFor(a, TIERS[t].side);
    if (w === width && h === height) return { aspect: a, tier: t };
    const d = Math.abs(w * h - width * height) + Math.abs(w / h - width / height) * 1e5;
    if (!best || d < best.d) best = { aspect: a, tier: t, d };
  }
  return best;
}

function fillForm(p, { keepRefs = false } = {}) {
  if (!p) return;
  if (p.negative != null) $('#negative').value = p.negative;
  if (p.aspect) {
    if (ASPECTS.includes(p.aspect) || p.aspect === 'orig' || p.aspect === 'custom') {
      state.aspect = p.aspect;
    }
  }
  if (p.width && p.height) {
    state.customW = p.width;
    state.customH = p.height;
    if (state.aspect !== 'orig') {
      const s = pickSizeFor(p.width, p.height, ASPECTS.includes(p.aspect) ? p.aspect : null);
      if (s) { state.aspect = s.aspect; state.tier = s.tier; }
      else { state.aspect = 'custom'; }
    }
  } else if (p.megapixels) {
    const t = TIERS.findIndex(x => Math.abs((x.side / 1024) ** 2 - p.megapixels) < 0.02);
    if (t >= 0) state.tier = t;
  }
  if (p.resolution != null && RES_TIERS.some(x => x.v === p.resolution)) state.resolution = p.resolution;
  if (p.steps) $('#steps').value = p.steps;
  if (p.cfg != null) $('#cfg').value = p.cfg;
  if (p.seed != null) $('#seed').value = p.seed < 0 ? '' : String(p.seed);
  if (p.sampler) $('#sampler').value = p.sampler;
  if (p.scheduler) $('#scheduler').value = p.scheduler;
  if (p.count) $('#count').value = String(p.count);
  const done = () => { if (p.prompt != null) setPromptText(p.prompt); renderSizePick(); syncUI(); };
  if (!keepRefs && Array.isArray(p.refs) && p.refs.length && typeof p.refs[0] === 'object') {
    // 从画廊复用：参考图重新推一遍（ComfyUI 的 input 目录可能已经清过），推完再填提示词，胶囊才接得上
    setRefsFromUrls(p.refs.map(r => r.url)).then(done);
  } else done();
}

/** 比例小图标：一个按比例画的小框，正方形 / 竖 / 横一眼能分。接 "3:4" 或 [w, h] */
function arIcon(aspect) {
  const [a, b] = Array.isArray(aspect) ? aspect : String(aspect || '1:1').split(':').map(Number);
  const r = (isFinite(a) && isFinite(b) && b > 0) ? (a / b) : 1, box = 16;
  if (!isFinite(r) || r <= 0) return '';
  const w = r >= 1 ? box : Math.max(5, Math.round(box * r));
  const h = r >= 1 ? Math.max(5, Math.round(box / r)) : box;
  return `<i class="ar" style="width:${w}px;height:${h}px"></i>`;
}

function renderCustMeta() {
  const w = round32(state.customW || 1024), h = round32(state.customH || 1024);
  const mp = +(w * h / (1024 * 1024)).toFixed(2);
  const ratio = ratioLabel(w, h);
  let warn = '';
  if (w * h > 5_000_000) warn = '<span class="bad">超过 5 MP（易爆显存）</span>';
  else if (w * h > 4_200_000) warn = '<span class="warn">超过 2K 原生建议</span>';
  const metaEl = $('#custMeta');
  if (metaEl) metaEl.innerHTML = `<span><b>${w}×${h}</b><i> · </i><b>${mp} MP</b><i> · </i>${ratio}</span>${warn}`;
}

function renderSizePick() {
  const r0 = state.refs[0];
  const origBtn = (r0 && r0.width && r0.height)
    ? `<button type="button" data-aspect="orig" class="${state.aspect === 'orig' ? 'on' : ''}" aria-pressed="${state.aspect === 'orig'}" title="原图比例 (${ratioLabel(r0.width, r0.height)})">${arIcon([r0.width, r0.height])}原图</button>`
    : '';
  const presetBtns = ASPECTS.map(a => {
    const [x, y] = a.split(':').map(Number);
    const kind = x === y ? '正方形' : (x > y ? '横向' : '竖向');
    return `<button type="button" data-aspect="${a}" class="${a === state.aspect ? 'on' : ''}" aria-pressed="${a === state.aspect}" title="${kind}">${arIcon(a)}${a}</button>`;
  }).join('');
  const custBtn = `<button type="button" data-aspect="custom" class="${state.aspect === 'custom' ? 'on' : ''}" aria-pressed="${state.aspect === 'custom'}" title="自定义任意宽高与比例">${svg('sliders')}自定义</button>`;

  $('#aspects').innerHTML = origBtn + presetBtns + custBtn;
  $$('#aspects button').forEach(b => b.onclick = () => {
    const prevAspect = state.aspect;
    state.aspect = b.dataset.aspect;
    if (state.aspect === 'custom' && prevAspect !== 'custom') {
      const [cw, ch] = curSize();
      state.customW = cw;
      state.customH = ch;
    }
    renderSizePick();
    syncUI();
  });

  if (state.aspect === 'orig' && r0 && r0.width && r0.height) {
    $('#tierSec').hidden = false;
    $('#customSec').hidden = true;
    const origRatio = ratioLabel(r0.width, r0.height);
    $('#tierSub').innerHTML = `等比清晰度 <small>严格保持原图比例（${origRatio}），不拉伸变形</small>`;
    const origTiers = getOrigTiers(r0);
    $('#kList').innerHTML = origTiers.map(t => {
      const on = t.key === state.origScale;
      return `<div class="opt ${on ? 'on' : ''}" data-orig="${t.key}"><span class="dot"></span><b>${t.k}</b><span class="note">${t.note || ''}</span><span class="px">${t.w} × ${t.h}</span></div>`;
    }).join('');
    $$('#kList .opt').forEach(b => b.onclick = () => { state.origScale = b.dataset.orig; renderSizePick(); syncUI(); });
  } else if (state.aspect === 'custom') {
    $('#tierSec').hidden = true;
    $('#customSec').hidden = false;
    $('#custW').value = state.customW;
    $('#custH').value = state.customH;
    $('#btnCustLock').classList.toggle('on', state.customLock);
    renderCustMeta();
    // 快捷选项
    const quicks = [];
    if (r0 && r0.width && r0.height) {
      const rw = r0.width, rh = r0.height;
      quicks.push({ label: '1.0x 原图', w: round32(rw), h: round32(rh) });
      const s2k = refSize(r0, 2048);
      if (rw * 1.5 * rh * 1.5 <= 4_500_000) quicks.push({ label: '1.5x 放大', w: round32(rw * 1.5), h: round32(rh * 1.5) });
      if (rw * 2.0 * rh * 2.0 <= 4_500_000) quicks.push({ label: '2.0x 放大', w: round32(rw * 2.0), h: round32(rh * 2.0) });
      quicks.push({ label: '2K 满血', w: s2k[0], h: s2k[1] });
    } else {
      quicks.push({ label: '1K 方图', w: 1024, h: 1024 });
      quicks.push({ label: '2K 方图', w: 2048, h: 2048 });
      quicks.push({ label: '16:9 2K', w: 2720, h: 1536 });
      quicks.push({ label: '21:9 2K', w: 3136, h: 1344 });
      quicks.push({ label: '18:9 (2:1)', w: 2048, h: 1024 });
      quicks.push({ label: '4:5 人像', w: 1376, h: 1728 });
    }
    $('#custQuick').innerHTML = quicks.map((q, idx) => `<button type="button" data-idx="${idx}">${q.label}</button>`).join('');
    $$('#custQuick button').forEach(b => b.onclick = () => {
      const q = quicks[parseInt(b.dataset.idx, 10)];
      if (q) {
        state.customW = q.w;
        state.customH = q.h;
        $('#custW').value = q.w;
        $('#custH').value = q.h;
        renderCustMeta();
        syncUI();
      }
    });
  } else {
    $('#tierSec').hidden = false;
    $('#customSec').hidden = true;
    $('#tierSub').innerHTML = `清晰度 <small>K = 像素总量相当于 K×1024 见方：1K ≈ 1 MP，2K = 4 MP</small>`;
    $('#kList').innerHTML = TIERS.map((t, i) => {
      const [w, h] = sizeFor(state.aspect, t.side);
      return `<div class="opt ${i === state.tier ? 'on' : ''}" data-tier="${i}"><span class="dot"></span><b>${t.k}</b><span class="note">${t.note || ''}</span><span class="px">${w} × ${h}</span></div>`;
    }).join('');
    $$('#kList .opt').forEach(b => b.onclick = () => { state.tier = parseInt(b.dataset.tier, 10); renderSizePick(); syncUI(); });
  }

  // 参考图视觉预算列表
  $('#resList').innerHTML = RES_TIERS.map(t => {
    const s = refSize(r0, t.v);
    const px = s ? `${s[0]} × ${s[1]}` : (t.v ? `≈ ${t.v}²` : '—');
    return `<div class="opt ${t.v === state.resolution ? 'on' : ''}" data-res="${t.v}"><span class="dot"></span><b>${t.k}</b><span class="note">${t.note || ''}</span><span class="px">${px}</span></div>`;
  }).join('');
  $$('#resList .opt').forEach(b => b.onclick = () => { state.resolution = parseInt(b.dataset.res, 10); renderSizePick(); syncUI(); });
}

function syncUI() {
  const edit = state.refs.length > 0;
  document.body.classList.toggle('edit', edit);
  // 模式不用选：坞左上角那行小字跟着参考图槽自动变
  $('#modeStrip').classList.toggle('edit', edit);
  $('#modeText').textContent = edit ? '图像编辑' : '文生图';
  $('#modeHint').innerHTML = edit
    ? `${state.refs.length} 张参考图 · 图1 是被编辑的目标，其余是参考 · 输入 <code>@</code> 引用`
    : '放入参考图即进入编辑，无需切换';
  $('#stepsV').textContent = $('#steps').value;
  $('#cfgV').textContent = parseFloat($('#cfg').value).toFixed(1);

  // 尺寸胶囊 + 弹层标题
  const chev = svg('chev', 'chev');
  const [w, h] = curSize();
  const r0 = state.refs[0];
  if (state.aspect === 'orig' && r0 && r0.width && r0.height) {
    const ratioStr = ratioLabel(w, h);
    const scaleLbl = state.origScale === '1x' ? '1.0x'
      : state.origScale === '1.5x' ? '1.5x'
      : state.origScale === '2x' ? '2.0x'
      : state.origScale === '2k' ? '2K' : '等比';
    $('#chipSize').innerHTML = `${arIcon([w, h])}原图比例<i>·</i>${scaleLbl}<span class="px">${w}×${h}</span>${chev}`;
    $('#sizeText').textContent = `${w} × ${h} · 原图等比 (${ratioStr})`;
  } else if (state.aspect === 'custom') {
    const ratioStr = ratioLabel(w, h);
    $('#chipSize').innerHTML = `${arIcon([w, h])}自定义<i>·</i>${ratioStr}<span class="px">${w}×${h}</span>${chev}`;
    $('#sizeText').textContent = `${w} × ${h} · 自定义 (${ratioStr})`;
  } else {
    $('#chipSize').innerHTML = `${arIcon(state.aspect)}${state.aspect}<i>·</i>${TIERS[state.tier].k}<span class="px">${w}×${h}</span>${chev}`;
    $('#sizeText').textContent = `${w} × ${h} · ${state.aspect}`;
  }
  $('#chipResV').textContent = (RES_TIERS.find(t => t.v === state.resolution) || RES_TIERS[0]).k;
  $('#chipSteps').textContent = $('#steps').value;
  $('#chipCfg').textContent = String(parseFloat($('#cfg').value));
  $('#chipSampler').textContent = $('#sampler').value || 'euler';

  $$('#presets button').forEach(b => {
    const need = parseInt(b.dataset.need, 10);
    b.disabled = state.refs.length < need;
    b.title = need > state.refs.length ? `需要至少 ${need} 张参考图` : '';
  });
  const n = parseInt($('#count').value, 10) || 1;
  $('#chipCountV').textContent = `×${n}`;
  $('#btnGenText').textContent = n > 1 ? `生成 ${n} 张` : '生成';
  $$('#countSeg button').forEach(b => b.classList.toggle('on', parseInt(b.dataset.n, 10) === n));
  // 固定种子容易被忘掉（复用参数会带进来），胶囊换个颜色提醒
  const seed = $('#seed').value.trim();
  $('#chipSeed').classList.toggle('fixed', seed !== '');
  $('#chipSeedV').textContent = seed || '随机';
  $('#chipSeed').title = seed ? '当前固定种子，每次出图都一样；点开可恢复随机' : '随机种子';
  $('#btnClear').hidden = !(state.refs.length || promptText().text || $('#negative').value.trim() || seed);
  $('#btnEnhance').hidden = !(state.llm && state.llm.linked);
  if (state.llm && state.llm.model) $('#btnEnhance').title = `用 ${state.llm.model} 按 Qwen 2.1 的写法改写提示词（保留参考图引用和引号里的文字，可撤销）；在右上角环境里换模型`;
  // 提示词超过默认高度才给「展开」；已经展开着就一直留着好收回去
  const tall = $('#dock').classList.contains('tall');
  $('#btnTall').hidden = !(tall || ed.el.scrollHeight > ed.el.clientHeight + 2);
  $('#btnTallText').textContent = tall ? '收起' : '展开';
  $('#btnTall').setAttribute('aria-expanded', String(tall));
  const sizeDesc = state.aspect === 'orig' ? '原图比例' : (state.aspect === 'custom' ? '自定义' : `${state.aspect} · ${TIERS[state.tier].k}`);
  $('#barSum').textContent = `${edit ? '图像编辑' : '文生图'} · ${sizeDesc}`;
  if (!dockEmpty()) setCollapsed(false);            // 粘贴 / 用作参考图进来的内容，坞得跟着打开
  saveLocal();
}

/** 清掉参考图 + 提示词 + 负向提示词 + 固定种子，从头来；toast 里可撤销。
    步数 / CFG / 采样器 / 尺寸是偏好，不动。 */
function clearDock(msg) {
  const snap = { refs: state.refs.slice(), prompt: promptText().text, negative: $('#negative').value, seed: $('#seed').value };
  state.refs = [];
  setPromptText('');
  $('#negative').value = '';
  $('#seed').value = '';
  renderRefs();
  closePicker();
  toast(msg, { action: '撤销', ms: 8000, onAction: () => {
    state.refs = snap.refs; renderRefs();
    setPromptText(snap.prompt); $('#negative').value = snap.negative; $('#seed').value = snap.seed;
    syncUI();                                           // 有内容了，坞会自己展开
    focusEnd();
  } });
}
function clearAll() { clearDock('已清空参考图、提示词和种子'); }

function saveLocal() {
  try { localStorage.setItem('qiw-form-v2', JSON.stringify({ ...readForm(), refs: undefined })); } catch (e) { }
}
function loadLocal() {
  try { const s = localStorage.getItem('qiw-form-v2'); return s ? JSON.parse(s) : null; } catch (e) { return null; }
}

// ---------- 坞的折叠：什么都没填时缩成一行，点一下展开 ----------
function dockEmpty() {
  return !(state.refs.length || promptText().text || $('#negative').value.trim() || $('#seed').value.trim());
}
function setCollapsed(on) {
  const d = $('#dock');
  if (d.classList.contains('collapsed') === on) return;
  d.classList.toggle('collapsed', on);
  $('#dockBar').hidden = !on;
  if (on) { closePops(); closePicker(); d.classList.remove('tall'); }
}
function expandDock(focus = true) {
  setCollapsed(false);
  if (focus) focusEnd();
}

// ---------- 参数弹层 ----------
function openPop(id, chip) {
  closePops();
  const p = $('#' + id), dock = $('#dock');
  p.hidden = false;
  // 贴着胶囊：左对齐它的左边缘（右边放不下就往左挪），底边压在它上方 8px；高度不超过它到视口顶部的距离
  const left = Math.max(12, Math.min(chip.offsetLeft, dock.clientWidth - p.offsetWidth - 12));
  p.style.left = `${left}px`;
  p.style.bottom = `${dock.offsetHeight - chip.offsetTop + 8}px`;
  p.style.maxHeight = `${Math.max(160, chip.getBoundingClientRect().top - 24)}px`;
  $$(`.pchip[data-pop="${id}"]`).forEach(c => c.setAttribute('aria-expanded', 'true'));
  state.pop = id;
  if (id === 'popSeed') $('#seed').focus();
}
function closePops() {
  if (!state.pop) return;
  $$('.popover').forEach(p => p.hidden = true);
  $$('.pchip').forEach(c => c.setAttribute('aria-expanded', 'false'));
  state.pop = null;
}

// ---------- 参考图 ----------
async function uploadFile(file) {
  const name = file.name || 'pasted.png';
  const r = await fetch(`/api/upload?name=${encodeURIComponent(name)}`, { method: 'POST', body: file });
  const data = await r.json();
  if (!r.ok) throw new Error(data.error || `HTTP ${r.status}`);
  return data;
}

async function addFiles(files) {
  const list = [...files].filter(f => /^image\/(png|jpeg|webp)$/.test(f.type));
  if (!list.length) { toast('只收 PNG / JPG / WebP', { bad: true }); return []; }
  const room = 10 - state.refs.length;
  if (list.length > room) toast(`最多 10 张参考图，多出的 ${list.length - room} 张没加`, { bad: true });
  const added = [];
  for (const f of list.slice(0, Math.max(0, room))) {
    const ph = { name: '', url: URL.createObjectURL(f), uploading: true, orig: f.name };
    state.refs.push(ph);
    renderRefs();
    try {
      const d = await uploadFile(f);
      Object.assign(ph, { name: d.name, width: d.width, height: d.height, uploading: false, url: d.url, thumb: d.thumb });
      added.push(ph);
      if (state.refs.length === 1 && state.aspect !== 'custom') {
        state.aspect = 'orig';
        state.origScale = '2k';
      }
      renderSizePick();
      syncUI();
    } catch (e) {
      state.refs = state.refs.filter(x => x !== ph);
      toast('上传失败：' + e.message, { bad: true });
    }
    renderRefs();
  }
  return added;
}

async function setRefsFromUrls(urls) {
  state.refs = [];
  renderRefs();
  for (const u of urls) {
    try {
      const blob = await (await fetch(u)).blob();
      const file = new File([blob], u.split('/').pop() || 'ref.png', { type: blob.type || 'image/png' });
      await addFiles([file]);
    } catch (e) { toast('参考图找不到了：' + u, { bad: true }); }
  }
}

function renderRefs() {
  const box = $('#refs');
  box.innerHTML = state.refs.map((r, i) => `
    <div class="ref ${r.uploading ? 'uploading' : ''}" draggable="true" data-i="${i}"
         title="${refLabel(i)}${i === 0 ? '（编辑目标）' : ''}${r.width ? ` · ${r.width}×${r.height}` : ''} · 点开看大图，拖动可调顺序">
      <img src="${esc(refThumb(r))}" alt="">
      <span class="idx ${i === 0 ? 'first' : ''}">${i + 1}</span>
      <button type="button" class="at" data-i="${i}" title="引用到提示词光标处" aria-label="引用${refLabel(i)}">${svg('at')}</button>
      <button type="button" class="rm" data-i="${i}" title="移除" aria-label="移除${refLabel(i)}">${svg('x')}</button>
    </div>`).join('');
  $$('.ref .at', box).forEach(b => b.onclick = e => {
    e.stopPropagation();
    const r = state.refs[parseInt(b.dataset.i, 10)];
    if (r && !r.uploading) insertChip(r);
  });
  $$('.ref .rm', box).forEach(b => b.onclick = e => {
    e.stopPropagation();
    state.refs.splice(parseInt(b.dataset.i, 10), 1);
    if (!state.refs.length && state.aspect === 'orig') state.aspect = '3:4';
    renderRefs();
    renderSizePick();
    syncUI();
  });
  let from = null;
  $$('.ref', box).forEach(el => {
    el.onclick = () => { const r = state.refs[parseInt(el.dataset.i, 10)]; if (r && !r.uploading) openRefDetail(r); };
    el.ondragstart = e => { from = parseInt(el.dataset.i, 10); e.dataTransfer.effectAllowed = 'move'; };
    el.ondragover = e => e.preventDefault();
    el.ondrop = e => {
      e.preventDefault();
      const to = parseInt(el.dataset.i, 10);
      if (from === null || from === to) return;
      const [m] = state.refs.splice(from, 1);
      state.refs.splice(to, 0, m);
      from = null;
      renderRefs();
      renderSizePick();
      syncUI();
    };
  });
  relinkChips();
  renderSizePick();
  syncUI();
}

// ---------- 生成 ----------
async function generate() {
  const p = readForm();
  const { dropped } = promptText();
  if (!p.prompt.trim()) { focusEnd(); return toast('先写提示词', { bad: true }); }
  if (dropped) toast(`提示词里有 ${dropped} 个已移除的参考图引用，已忽略`, { bad: true });
  if (state.refs.some(r => r.uploading)) return toast('参考图还在上传', { bad: true });
  if (state.meta && !state.meta.ok) return toast('ComfyUI 没连上：' + state.meta.error, { bad: true });
  const missing = state.meta && Object.entries(state.meta.models || {}).filter(([, m]) => !m.present);
  if (missing && missing.length) return toast(`模型还没到位：${missing.map(([k]) => k).join('、')}（点右上角状态看）`, { bad: true, ms: 7000 });
  const btn = $('#btnGen');
  btn.disabled = true;
  closePops();
  try {
    const d = await api('/api/generate', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(p) });
    startPolling();
    // 提交成功就清空并收起坞：内容已经随任务提交了。想接着改，点提示里的「撤销」，
    // 或者等出图后在成品上点「复用参数」。提交失败走 catch，内容保留，方便直接重试
    clearDock(d.ids.length > 1 ? `已排队 ${d.ids.length} 张，底部已清空` : '已提交，底部已清空');
    ed.el.blur();
    setCollapsed(dockEmpty());
  } catch (e) {
    toast(e.message, { bad: true, ms: 8000 });
  } finally { btn.disabled = false; }
}

/** AI 润色：把当前提示词（参考图胶囊已序列化成 <imageN>）交给 Harness 的 DeepSeek 按 Qwen 2.1 的写法改写。
    改完直接替换输入框，toast 里能撤销回草稿。 */
async function enhance() {
  const { text } = promptText();
  if (!text) { focusEnd(); return toast('先写一句草稿再润色', { bad: true }); }
  if (state.refs.some(r => r.uploading)) return toast('参考图还在上传', { bad: true });
  const btn = $('#btnEnhance'), lab = $('span', btn);
  btn.disabled = true; btn.classList.add('busy'); lab.textContent = '润色中…';
  try {
    const r = await api('/api/enhance', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ prompt: text, refs: state.refs.length }) });
    if (promptText().text !== text) return toast('润色期间提示词改过了，这次结果没覆盖', { bad: true });
    setPromptText(r.prompt);
    syncUI(); focusEnd();
    toast(`已润色${r.model ? '（' + r.model + '）' : ''}`, { action: '撤销', ms: 10000,
      onAction: () => { setPromptText(text); syncUI(); focusEnd(); } });
  } catch (e) {
    toast(e.message, { bad: true, ms: 8000 });
  } finally {
    btn.disabled = false; btn.classList.remove('busy'); lab.textContent = 'AI 润色';
  }
}

async function loadLlm() {
  try { state.llm = await api('/api/llm'); } catch (e) { state.llm = null; }
  syncUI();
  if (!$('#envPop').hidden) renderEnv();
}

/** 空闲时也低频看一眼队列：任务可能不是这个页面提交的（Harness 里的 AI、脚本、另一个浏览器），
    有新任务就切回每秒轮询，好让任务卡和成品自己冒出来。 */
async function idlePoll() {
  if (state.polling || document.hidden) return;
  await pollStatus();
  if (state.jobs.some(j => j.status === 'running' || j.status === 'queued')) startPolling();
}

function startPolling() {
  if (state.polling) return;
  state.polling = setInterval(pollStatus, 1000);
  pollStatus();
}

async function pollStatus() {
  let s;
  try { s = await api('/api/status'); } catch (e) { return; }
  const jobs = [];
  if (s.current) jobs.push(s.current);
  jobs.push(...s.queue);
  const now = Date.now() / 1000;
  // 失败的留一小时给人看原因（点「知道了」就走）；完成的不用留，成品卡马上会出现在同一个位置
  for (const j of s.recent) {
    if (j.status === 'failed' && now - (j.created || 0) < 3600 && !state.dismissed.has(j.id)) jobs.push(j);
  }
  renderJobs(jobs);
  let fresh = false;
  for (const j of s.recent) {
    if (j.status === 'done' && !state.seenDone.has(j.id)) {
      state.seenDone.add(j.id);
      fresh = true;
    }
  }
  if (fresh) refreshNew();
  if (!s.current && !s.queue.length) {
    clearInterval(state.polling);
    state.polling = null;
  }
}

/** 任务进画廊前排；顶栏的小药丸只汇总进度 */
function renderJobs(jobs) {
  state.jobs = jobs;
  const cur = jobs.find(j => j.status === 'running'), queued = jobs.filter(j => j.status === 'queued').length;
  const pill = $('#queuePill');
  pill.hidden = !(cur || queued);
  if (!pill.hidden) {
    const sampling = cur && cur.step > 0;
    $('#queueText').textContent = cur ? (sampling ? `生成中 ${cur.step}/${cur.max_step}` : (cur.stage || '生成中')) : '排队中';
    const bar = $('.qbar', pill);
    bar.classList.toggle('busy', !sampling);
    $('#queueBar').style.width = sampling ? `${Math.round(100 * cur.step / cur.max_step)}%` : '';
    $('#queueMore').textContent = queued ? `· ${queued} 排队` : '';
  }
  renderJobCards();
}

function jobCard(j, idx) {
  const p = j.params || {};
  const running = j.status === 'running', queued = j.status === 'queued', failed = j.status === 'failed';
  const pct = j.max_step ? Math.round(100 * j.step / j.max_step) : 0;
  const sampling = running && j.step > 0;
  const size = p.mode === 'edit' && !p.custom_size ? '跟随图1' : `${p.width}×${p.height}`;
  let inner = '';
  if (running) inner = `
      <div class="ring ${sampling ? '' : 'busy'}" style="--p:${pct}%"><b>${sampling ? `${j.step}/${j.max_step}` : '…'}</b></div>
      <div class="jtxt">${esc(j.stage || '处理中')}${sampling && j.eta ? `<br>预计还需 ${fmtSec(j.eta)}` : ''}</div>
      <button type="button" class="cancel" data-id="${j.id}">${svg('stop')}中断</button>`;
  else if (queued) inner = `
      <div class="ring q"><b>${idx + 1}</b></div>
      <div class="jtxt">排队中<br>前面还有 ${idx} 个</div>
      <button type="button" class="cancel" data-id="${j.id}">移出队列</button>`;
  else if (failed) inner = `
      <div class="jtxt">失败${j.elapsed ? ` · ${fmtSec(j.elapsed)}` : ''}</div>
      <div class="err">${esc(j.error || '')}</div>
      <button type="button" class="cancel dismiss" data-id="${j.id}">知道了</button>`;
  return `<article class="card job ${j.status}" title="${esc(p.prompt || '')}">
    <div class="jimg">${p.mode === 'edit' ? '<span class="tag edit">编辑</span>' : ''}${failed ? '<span class="tag bad">失败</span>' : ''}${inner}</div>
    <div class="cap"><span>${size} · ${p.steps} 步</span><span>${failed ? fmtWhen(j.created) : '现在'}</span></div>
  </article>`;
}

// ---------- 画廊 ----------
/* 分页拉、瀑布流排。一千多张一次性建卡会把页面拖死，所以：
   - 筛选 / 搜索 / 分页都在服务端做，前端只留已加载的那一段（state.gallery）
   - 滚到底部的哨兵进视野就要下一页
   - 卡片按各自的原始宽高比铺（1:1 占四成、9:16 占三成，统一裁 3:4 会切掉脸）：
     网格行高定死 ROW，每张卡按比例算自己占几行，顺序还是从左到右、从新到旧
   - 事件用一个委托处理器，不给每张卡挂 handler */
const PAGE = 60;
const ROW = 8, GUTTER = 16;      // 网格的行高单位 / 卡片之间留的竖向空隙

const galGrid = () => $('#gallery');
/** 一列有多宽：grid-template-columns 算出来就是一串具体像素，取第一个 */
function colWidth() {
  return parseFloat(getComputedStyle(galGrid()).gridTemplateColumns) || 200;
}
/** 按原始宽高比算这张卡占几行；宽高不明就按 3:4 */
function spanFor(w, h, colW) {
  const ratio = (w > 0 && h > 0) ? h / w : 4 / 3;
  return Math.max(4, Math.ceil((colW * ratio + GUTTER) / ROW));
}
/** 给新插进来的卡算 span；任务卡下面还带一行字，量实际高度 */
function layoutCards(nodes, colW = colWidth()) {
  for (const el of nodes) {
    if (!el.classList || !el.classList.contains('card')) continue;
    if (el.classList.contains('job')) {
      const h = [...el.children].reduce((a, c) => a + c.getBoundingClientRect().height, 0);
      el.style.setProperty('--span', Math.ceil((h + GUTTER) / ROW));
    } else {
      el.style.setProperty('--span', spanFor(+el.dataset.w, +el.dataset.h, colW));
    }
  }
}
/** 窗口宽度变了，列宽跟着变，所有卡重算（rAF 合并，别在拖窗口时算上百次） */
let relayoutPending = false;
function relayoutAll() {
  if (relayoutPending) return;
  relayoutPending = true;
  requestAnimationFrame(() => { relayoutPending = false; layoutCards([...galGrid().children]); });
}

/** 任务卡的 HTML；筛选 / 搜索时不插任务卡，免得混在结果里 */
function jobCardsHTML() {
  const filtering = state.filter !== 'all' || state.q.trim();
  return (filtering ? [] : state.jobs).map(jobCard).join('');
}
/** 轮询每秒来一次，只换画廊最前面的几张任务卡；成品卡一张不动——
 *  整块重建一千多张卡会把页面拖死，还会把正在加载的缩略图打断重来 */
function renderJobCards() {
  const g = galGrid();
  $$('.card.job', g).forEach(el => el.remove());
  g.insertAdjacentHTML('afterbegin', jobCardsHTML());
  layoutCards($$('.card.job', g));
  $('#galEmpty').hidden = g.children.length > 0;
}

function cardHTML(it) {
  const alpha = isAlpha(it);
  return `<article class="card${it.fav ? ' fav' : ''}${it.private ? ' priv' : ''}" data-id="${it.id}" data-w="${it.width}" data-h="${it.height}">
      <button type="button" class="cimg${alpha ? ' alpha' : ''}" aria-label="查看成品" draggable="true"
              style="aspect-ratio:${it.width || 3}/${it.height || 4}"
              title="点开看详情；拖到下面的坞里就是用作参考图"><img src="/api/thumb?id=${it.id}" loading="lazy" alt="" draggable="false"></button>
      <span class="privveil" aria-hidden="true">${svg('eyeoff')}<b>隐私</b></span>
      ${it.mode === 'edit' ? `<span class="tag edit">编辑 · ${(it.refs || []).length}</span>` : (alpha ? '<span class="tag dark">透明</span>' : '')}
      <span class="meta">${it.width}×${it.height}<i>·</i>${fmtWhen(it.created)}</span>
      <span class="favbadge" aria-hidden="true">${svg('heart')}</span>
      <div class="acts">
        <button type="button" data-act="fav" class="fav${it.fav ? ' on' : ''}" aria-pressed="${!!it.fav}" title="${it.fav ? '取消收藏' : '收藏'}" aria-label="收藏">${svg('heart')}</button>
        <button type="button" data-act="priv" class="priv${it.private ? ' on' : ''}" aria-pressed="${!!it.private}" title="${it.private ? '取消隐私打码' : '隐私打码（毛玻璃）'}" aria-label="隐私">${svg('eyeoff')}</button>
        <button type="button" data-act="ref" title="用作参考图" aria-label="用作参考图">${svg('image')}</button>
        <button type="button" data-act="reuse" title="复用参数" aria-label="复用参数">${svg('reuse')}</button>
        <a href="${it.url}" download="${esc(it.file)}" data-act="dl" title="下载" aria-label="下载">${svg('download')}</a>
        <button type="button" data-act="del" class="danger" title="删除" aria-label="删除">${svg('trash')}</button>
      </div>
    </article>`;
}

function insertCards(items, front = false) {
  if (!items.length) return;
  const g = galGrid();
  const tpl = document.createElement('template');
  tpl.innerHTML = items.map(cardHTML).join('');
  const nodes = [...tpl.content.children];
  // 往前插也要插在任务卡后面：任务卡永远在最前
  g.insertBefore(tpl.content, front ? ([...g.children].find(el => el.dataset.id) || null) : null);
  layoutCards(nodes);
}

/** 顶部「成品 38 / 1456」、空状态、底部哨兵 */
function updateGalMeta() {
  const filtering = state.filter !== 'all' || state.q.trim();
  $('#galCount').textContent = filtering ? `${state.total} / ${state.totalAll}` : (state.total ? String(state.total) : '');
  $('#galEmpty').textContent = state.filter === 'fav' && !state.q.trim() ? '还没有收藏。鼠标移到图片上，点操作条里的 ♡。'
    : state.filter === 'private' && !state.q.trim() ? '还没有隐私图。鼠标移到图片上，点操作条里划线的眼睛，就会打上毛玻璃码。'
    : filtering ? '没有符合条件的成品。' : '还没有成品。在下面写一句提示词，点「生成」。';
  $('#galEmpty').hidden = galGrid().children.length > 0;
  const more = $('#galMore');
  more.textContent = state.loading ? '加载中…' : '';
  more.hidden = state.end && !state.loading;
}

/** 拉一页。reset = 换了筛选 / 搜索词，从头来 */
async function loadGallery({ reset = false } = {}) {
  if (state.loading && !reset) return;
  const seq = ++state.seq;
  if (reset) { state.gallery = []; state.end = false; state.total = 0; galGrid().innerHTML = ''; renderJobCards(); }
  else if (state.end) return;
  state.loading = true;
  updateGalMeta();
  let d;
  try {
    d = await api('/api/gallery?' + new URLSearchParams({
      offset: state.gallery.length, limit: PAGE, filter: state.filter, q: state.q.trim(),
    }));
  } catch (e) {
    if (seq === state.seq) { state.loading = false; updateGalMeta(); }
    return;
  }
  if (seq !== state.seq) return;                 // 这期间又换了筛选，这页作废
  state.loading = false;
  state.total = d.total;
  if (state.filter === 'all' && !state.q.trim()) state.totalAll = d.total;
  state.gallery.push(...(d.items || []));
  state.end = state.gallery.length >= d.total || !(d.items || []).length;
  insertCards(d.items || []);
  updateGalMeta();
  fillViewport();
}

/** 一页填不满屏就接着要下一页（哨兵一直在视野里，IntersectionObserver 不会再触发） */
function fillViewport() {
  if (state.end || state.loading) return;
  const r = $('#galMore').getBoundingClientRect();
  if (r.top < innerHeight + 600) loadGallery();
}

/** 生成完一张：只拉第一页，把没见过的插到最前面，已加载的部分和滚动位置都不动 */
async function refreshNew() {
  let d;
  try {
    d = await api('/api/gallery?' + new URLSearchParams({
      offset: 0, limit: 20, filter: state.filter, q: state.q.trim(),
    }));
  } catch (e) { return; }
  state.total = d.total;
  if (state.filter === 'all' && !state.q.trim()) state.totalAll = d.total;
  const known = new Set(state.gallery.map(x => x.id));
  const fresh = (d.items || []).filter(x => !known.has(x.id));
  if (fresh.length) {
    state.gallery = [...fresh, ...state.gallery];
    insertCards(fresh, true);
  }
  updateGalMeta();
}

/** 收藏 / 取消收藏：先改界面再告诉服务端，没存上就改回来。
    在「收藏」分组里取消收藏不把卡摘掉，手滑点了还能原地点回来；换分组或刷新后才消失 */
async function toggleFav(it) {
  const on = !it.fav;
  setFav(it, on);
  try {
    await api('/api/fav', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ id: it.id, fav: on }) });
  } catch (e) {
    setFav(it, !on);
    toast('收藏没保存上：' + e.message, { bad: true });
  }
}
function setFav(it, on) {
  it.fav = on;
  const card = $(`.card[data-id="${it.id}"]`);
  if (card) {
    card.classList.toggle('fav', on);
    const b = $('[data-act="fav"]', card);
    b.classList.toggle('on', on);
    b.setAttribute('aria-pressed', String(on));
    b.title = on ? '取消收藏' : '收藏';
  }
  if (state.lb && state.lb.kind === 'gallery' && state.lb.item === it) syncDetailFav();
  if (state.filter === 'fav') { state.total = Math.max(0, state.total + (on ? 1 : -1)); updateGalMeta(); }
}
function syncDetailFav() {
  const on = !!(state.lb && state.lb.item.fav), b = $('#dFav');
  b.classList.toggle('faved', on);
  b.setAttribute('aria-pressed', String(on));
  b.title = on ? '取消收藏（F）' : '收藏（F）';
}

/** 隐私打码：和收藏一样先改界面再存。打了码的图在画廊里一直是毛玻璃，悬停也不揭开，
    适合投屏 / 截图给别人看；只有点开详情再点「点击查看」才露出来，且只在这一次打开里有效 */
async function togglePriv(it) {
  const on = !it.private;
  setPriv(it, on);
  try {
    await api('/api/private', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ id: it.id, private: on }) });
  } catch (e) {
    setPriv(it, !on);
    toast('隐私设置没保存上：' + e.message, { bad: true });
  }
}
function setPriv(it, on) {
  it.private = on;
  const card = $(`.card[data-id="${it.id}"]`);
  if (card) {
    card.classList.toggle('priv', on);
    const b = $('[data-act="priv"]', card);
    b.classList.toggle('on', on);
    b.setAttribute('aria-pressed', String(on));
    b.title = on ? '取消隐私打码' : '隐私打码（毛玻璃）';
  }
  if (state.lb && state.lb.kind === 'gallery' && state.lb.item === it) { state.lb.reveal = state.peek; syncDetailPriv(); }
  if (state.filter === 'private') { state.total = Math.max(0, state.total + (on ? 1 : -1)); updateGalMeta(); }
}
/** 临时查看：只在「隐私」分组里能开，开了这一页的隐私图全部揭开（详情里也不再盖），
    切到别的分组、或浏览器切走这个页面，就自动关掉、重新打码 */
function setPeek(on) {
  on = !!on && state.filter === 'private';
  state.peek = on;
  const b = $('#galPeek');
  b.hidden = state.filter !== 'private';
  b.classList.toggle('on', on);
  b.setAttribute('aria-pressed', String(on));
  $('span', b).textContent = on ? '重新打码' : '临时查看';
  b.querySelector('use').setAttribute('href', on ? '#i-eyeoff' : '#i-eye');
  galGrid().classList.toggle('peek', on);
  if (state.lb && state.lb.kind === 'gallery') { state.lb.reveal = on; syncDetailPriv(); }
}
function syncDetailPriv() {
  const lb = state.lb, on = !!(lb && lb.kind === 'gallery' && lb.item.private), b = $('#dPriv');
  b.classList.toggle('faved', on);
  b.setAttribute('aria-pressed', String(on));
  b.title = on ? '取消隐私打码（P）' : '隐私打码（P）';
  const veiled = on && !lb.reveal;
  $('#lbImg').classList.toggle('priv', veiled);
  $('#dThumbs').classList.toggle('priv', veiled);
  const v = $('#lbVeil');
  if (v) v.hidden = !veiled;
}

async function useAsRef(it) {
  if (state.refs.length >= 10) return toast('参考图已满 10 张', { bad: true });
  try {
    const blob = await (await fetch(it.url)).blob();
    await addFiles([new File([blob], it.file, { type: blob.type || 'image/png' })]);
    toast(`已加为参考图 ${state.refs.length}，输入 @ 就能引用它`);
    focusEnd();
  } catch (e) { toast('拿不到这张图：' + e.message, { bad: true }); }
}

function reuse(it) {
  const explicit = it.mode === 't2i' || it.custom_size;   // 跟随参考图的尺寸不是用户选的，别反推成档位
  fillForm({ prompt: it.prompt, negative: it.negative, aspect: it.aspect, megapixels: it.megapixels,
    width: explicit ? it.width : null, height: explicit ? it.height : null,
    resolution: it.resolution, custom_size: it.custom_size, steps: it.steps, cfg: it.cfg, seed: it.seed,
    sampler: it.sampler, scheduler: it.scheduler, refs: it.refs });
  closeDetail();
  toast('参数已回填（含参考图）；种子沿用，想换就点「种子」恢复随机');
}

/** 页面内的二次确认框（不用浏览器原生 confirm）；resolve true = 确认 */
function confirmBox(title, msg, okText = '删除') {
  return new Promise(resolve => {
    const box = $('#confirm');
    $('#cfTitle').textContent = title;
    $('#cfMsg').textContent = msg;
    $('#cfOk').textContent = okText;
    box.hidden = false;
    $('#cfCancel').focus();
    const done = v => { box.hidden = true; cleanup(); resolve(v); };
    const onKey = e => { if (e.key === 'Escape') { e.stopPropagation(); done(false); } };
    const onBg = e => { if (e.target === box) done(false); };
    const cleanup = () => { $('#cfOk').onclick = $('#cfCancel').onclick = null; box.removeEventListener('click', onBg); document.removeEventListener('keydown', onKey, true); };
    $('#cfOk').onclick = () => done(true);
    $('#cfCancel').onclick = () => done(false);
    box.addEventListener('click', onBg);
    document.addEventListener('keydown', onKey, true);
  });
}

async function del(it) {
  const ok = await confirmBox('删除这张成品？', `${it.width}×${it.height} · ${(it.prompt || '').slice(0, 40)}${(it.prompt || '').length > 40 ? '…' : ''}\n文件会一起删掉，不可恢复。`);
  if (!ok) return;
  try {
    await api('/api/delete', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ id: it.id }) });
    state.gallery = state.gallery.filter(x => x.id !== it.id);
    state.total = Math.max(0, state.total - 1);
    if (state.filter === 'all' && !state.q.trim()) state.totalAll = state.total;
    const el = $(`.card[data-id="${it.id}"]`);
    if (el) el.remove();
    updateGalMeta();
    fillViewport();
    if (state.lb && state.lb.kind === 'gallery' && state.lb.item.id === it.id) closeDetail();
  } catch (e) { toast(e.message, { bad: true }); }
}

// ---------- 详情弹窗（作品 / 参考图共用）----------
/** 宽高 → 比例文案：先匹配标准比例（1.5% 容差），再试约分，都不像就给小数 */
function ratioLabel(w, h) {
  if (!w || !h) return '—';
  for (const a of ASPECTS) {
    const [x, y] = a.split(':').map(Number);
    if (Math.abs(w / h - x / y) / (x / y) < 0.015) return a;
  }
  const g = (a, b) => b ? g(b, a % b) : a, d = g(w, h);
  if (w / d <= 32 && h / d <= 32) return `${w / d}:${h / d}`;
  return `${(w / h).toFixed(2)}:1`;
}
function modelLabel(models) {
  const u = (models || {}).unet || ((state.meta || {}).models || {}).unet?.name || '';
  const q = /int8/i.test(u) ? 'int8' : /bf16/i.test(u) ? 'bf16' : /fp8/i.test(u) ? 'fp8' : '';
  return 'Qwen Image 2.1' + (q ? ` · ${q}` : '');
}
/** 复制到剪贴板：http://192.168.x.x 不是安全上下文，navigator.clipboard 不存在，退回 execCommand */
async function copyText(text) {
  try { if (navigator.clipboard && isSecureContext) { await navigator.clipboard.writeText(text); return true; } } catch (e) { }
  const ta = document.createElement('textarea');
  ta.value = text; ta.style.cssText = 'position:fixed;left:-9999px;top:0';
  document.body.appendChild(ta); ta.select();
  let ok = false;
  try { ok = document.execCommand('copy'); } catch (e) { }
  ta.remove();
  return ok;
}
const card = (k, v, wide = false, txt = false) => `<div class="dcard ${wide ? 'wide' : ''}"><div class="k">${k}</div><div class="v ${txt ? 'txt' : ''}" title="${esc(v)}">${esc(v)}</div></div>`;

function openDetail(it) {
  state.lb = { kind: 'gallery', item: it, view: 'result', compare: false, reveal: state.peek };
  $('#dTitle').innerHTML = `成品${it.mode === 'edit' ? '<span class="tag">编辑</span>' : ''}`;
  $('#dSub').textContent = `${fmtDate(it.created)} · ${fmtSec(it.elapsed || 0)}`;
  $('#dPromptSec').hidden = false;
  // 提示词里的 <imageN> 显示成带缩略图的胶囊，和编辑器里一致
  $('#dPrompt').innerHTML = String(it.prompt || '').split(/(<image\d+>)/).map(part => {
    const m = /^<image(\d+)>$/.exec(part);
    const r = m && (it.refs || [])[parseInt(m[1], 10) - 1];
    return r ? `<span class="chip"><img src="${esc(refThumb(r))}" alt=""><i>图${m[1]}</i></span>` : esc(part);
  }).join('');
  const refs = it.refs || [];
  $('#dRefsSec').hidden = !refs.length;
  $('#dCards').innerHTML = [
    card('模型', modelLabel(it.models), true, true),
    card('长宽比', ratioLabel(it.width, it.height)),
    card('分辨率', `${it.width} × ${it.height}`),
    card('模式', it.mode === 'edit' ? `图像编辑 · ${refs.length} 张参考` : '文生图', true, true),
    card('步数 / CFG', `${it.steps} / ${it.cfg}`),
    card('采样器', `${it.sampler} · ${it.scheduler}`),
    card('种子', String(it.seed), true),
    it.mode === 'edit' ? card('参考图清晰度', it.resolution ? `${it.resolution / 1024}K` : '原图（不缩放）', false, true) : '',
    it.mode === 'edit' ? card('输出尺寸', it.custom_size ? '自定义' : '跟随图1', false, true) : '',
    it.negative ? card('负向提示词', it.negative, true, true) : '',
  ].join('');
  $('#dCompare').hidden = !(it.mode === 'edit' && refs.length);
  $('#dCompare').classList.remove('on');
  $('#dRef').hidden = false; $('#dReuse').hidden = false; $('#dDel').hidden = false; $('#dDel').title = '删除';
  $('#dFav').hidden = false; $('#dPriv').hidden = false;
  syncDetailFav();
  $('#dCopy').hidden = false;
  $('#dDl').href = it.url; $('#dDl').download = it.file; $('#dDlText').textContent = '下载 PNG';
  renderDetail();
  $('#lb').hidden = false;
  // 预取左右相邻两张的原图，按 ← → 翻页时不用等
  const i = state.gallery.indexOf(it);
  [i - 1, i + 1].forEach(k => { const n = state.gallery[k]; if (n) new Image().src = n.url; });
}

function openRefDetail(r) {
  const i = state.refs.indexOf(r);
  state.lb = { kind: 'ref', item: r, view: 'result', compare: false };
  $('#dTitle').textContent = `参考图 · ${refLabel(i)}${i === 0 ? '（编辑目标）' : ''}`;
  $('#dSub').textContent = r.orig || r.name;
  $('#dPromptSec').hidden = true;
  $('#dRefsSec').hidden = true;
  const fed = refSize(r, state.resolution);
  $('#dCards').innerHTML = [
    card('原始尺寸', `${r.width} × ${r.height}`),
    card('长宽比', ratioLabel(r.width, r.height)),
    card('喂给模型', fed ? `${fed[0]} × ${fed[1]}` : '—'),
    card('参考图清晰度', state.resolution ? `${state.resolution / 1024}K` : '原图', false, true),
  ].join('');
  $('#dCompare').hidden = true; $('#dRef').hidden = true; $('#dReuse').hidden = true; $('#dFav').hidden = true; $('#dPriv').hidden = true;
  $('#dCopy').hidden = false;
  $('#dDel').hidden = false; $('#dDel').title = '从参考图移除';
  $('#dDl').href = r.url; $('#dDl').download = r.orig || r.name; $('#dDlText').textContent = '下载原图';
  renderDetail();
  $('#lb').hidden = false;
}

/** 详情里第一颗按钮只留图标：成品是「复制提示词」，参考图是「@ 引用到提示词」，文字放进悬停提示 */
function setCopyBtn(icon, label) {
  const b = $('#dCopy');
  b.title = label; b.setAttribute('aria-label', label);
  $('use', b).setAttribute('href', '#i-' + icon);
}
function renderDetail() {
  const lb = state.lb, box = $('#lbImg');
  if (!lb) return;
  const it = lb.item;
  // 只有真透明的成品才铺棋盘格；参考图和不透明的图铺了只是噪音
  box.classList.toggle('alpha', lb.kind === 'gallery' && lb.view === 'result' && isAlpha(it));
  if (lb.kind === 'ref') {
    box.classList.remove('priv'); $('#dThumbs').classList.remove('priv');
    unbindCompare(box);
    box.innerHTML = `<img src="${esc(it.url)}" alt="">`;
    setCopyBtn('at', '@ 引用到提示词');
    return;
  }
  setCopyBtn('copy', '复制提示词');
  const refs = it.refs || [];
  // 缩略图条：结果 + 各参考图，点谁左边显示谁
  $('#dThumbs').innerHTML = [
    `<div class="th ${lb.view === 'result' ? 'on' : ''}" data-v="result"><img src="/api/thumb?id=${it.id}" alt=""><i>结果</i></div>`,
    ...refs.map((r, i) => `<div class="th ${lb.view === i ? 'on' : ''}" data-v="${i}"><img src="${esc(refThumb(r))}" alt=""><i>图${i + 1}</i></div>`),
  ].join('');
  $$('#dThumbs .th').forEach(t => t.onclick = () => { lb.view = t.dataset.v === 'result' ? 'result' : parseInt(t.dataset.v, 10); lb.compare = false; $('#dCompare').classList.remove('on'); renderDetail(); });
  const n = state.total || state.gallery.length, pos = state.gallery.indexOf(it);
  const nav = n > 1 ? `<button type="button" class="dnav prev" aria-label="上一张（←）">${svg('left')}</button><button type="button" class="dnav next" aria-label="下一张（→）">${svg('right')}</button><span class="dpos">${pos + 1} / ${n}</span>` : '';
  if (lb.compare && refs.length) {
    box.innerHTML = `<div class="cmp">
        <img src="${it.url}" alt="" draggable="false">
        <div class="over"><img src="${esc(refs[0].url)}" alt="" draggable="false"></div>
        <div class="split" aria-hidden="true">
          <div class="line"></div>
          <div class="handle">
            <svg viewBox="0 0 24 24"><path d="M8 7l-5 5 5 5M16 7l5 5-5 5" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"/></svg>
          </div>
        </div>
        <span class="lab l">原图</span><span class="lab r">结果</span>
      </div>${nav}`;
    bindCompare(box, $('.cmp', box));
  } else {
    const src = lb.view === 'result' ? it.url : refs[lb.view].url;
    const ph = lb.view === 'result' ? `/api/thumb?id=${it.id}` : refThumb(refs[lb.view]);
    box.innerHTML = `<img src="${esc(ph)}" alt="">${nav}`;
    swapWhenLoaded($('img', box), src, lb);
    unbindCompare(box);
  }
  // 隐私图的遮罩：盖在大图上，点一下这次打开里揭开（翻到别张、关掉再开都会重新盖上）
  box.insertAdjacentHTML('beforeend', `<button type="button" class="veil" id="lbVeil" hidden>${svg('eyeoff')}<b>隐私图片</b><span>点击查看</span></button>`);
  $('#lbVeil').onclick = () => { lb.reveal = true; syncDetailPriv(); };
  syncDetailPriv();
  $$('.dnav', box).forEach(b => b.onclick = () => stepDetail(b.classList.contains('next') ? 1 : -1));
}
/** 对比滑块。快速划动时线要跟得上手，所以：
 *  - 鼠标在整个左侧大图区（不只是图片本身）都跟随，划出图片也会钉在边上，不会停在半路；
 *    离开大图区那一下（pointerleave 带坐标）再补一次
 *  - 只动 transform：分割线整体平移；上层原图用「外框左移、里面的图右移同样距离」露出左边一截，
 *    全走合成层，不重排不重绘（以前改 CSS 变量 + clip-path，每帧要把整张原图重新裁一遍）
 *  - 位置先记下来，每帧最多画一次；图片尺寸缓存，尺寸变了（图载完 / 拖窗口）才重新量 */
let cmpRO = null;
function unbindCompare(box) {
  box.onpointermove = box.onpointerleave = null;
  if (cmpRO) { cmpRO.disconnect(); cmpRO = null; }
}
function bindCompare(box, cmp) {
  unbindCompare(box);
  const over = $('.over', cmp), overImg = $('.over img', cmp), bar = $('.split', cmp);
  let w = 0, left = 0, x = 0.5, raf = 0, dragging = false;
  const measure = () => { const r = cmp.getBoundingClientRect(); w = r.width; left = r.left; };
  const paint = () => {
    raf = 0;
    const px = x * w;
    over.style.transform = `translate3d(${px - w}px,0,0)`;
    overImg.style.transform = `translate3d(${w - px}px,0,0)`;
    bar.style.transform = `translate3d(${px}px,0,0)`;
  };
  const setPos = clientX => {
    if (!w) measure();
    if (!w) return;
    x = Math.max(0, Math.min(1, (clientX - left) / w));
    if (!raf) raf = requestAnimationFrame(paint);
  };
  cmpRO = new ResizeObserver(() => { measure(); paint(); });
  cmpRO.observe(cmp);
  box.onpointermove = e => { if (dragging || e.pointerType === 'mouse') setPos(e.clientX); };
  box.onpointerleave = e => { if (e.pointerType === 'mouse') setPos(e.clientX); };
  cmp.onpointerdown = e => {
    dragging = true;
    measure();
    cmp.classList.add('dragging');
    try { cmp.setPointerCapture(e.pointerId); } catch (_) {}
    setPos(e.clientX);
  };
  const stopDrag = e => {
    if (!dragging) return;
    dragging = false;
    cmp.classList.remove('dragging');
    try { cmp.releasePointerCapture(e.pointerId); } catch (_) {}
  };
  cmp.onpointerup = stopDrag;
  cmp.onpointercancel = stopDrag;
  // 拖动时指针被 cmp 捕获，事件不再经过 box，这里也要接
  cmp.onpointermove = e => { if (dragging) { e.stopPropagation(); setPos(e.clientX); } };
}
/** 大图先用画廊里已经缓存的缩略图占位（同尺寸的 webp，肉眼几乎一样），原图在后台载完再换上，
 *  点开立刻有画面，而不是对着空白等原图；期间用户翻到别张就作废 */
function swapWhenLoaded(img, src, lb) {
  if (!img || !src) return;
  const full = new Image();
  full.onload = () => { if (state.lb === lb && img.isConnected) img.src = src; };
  full.src = src;
}
async function stepDetail(d) {
  const lb = state.lb;
  if (!lb || lb.kind !== 'gallery' || state.gallery.length < 2) return;
  const i = state.gallery.indexOf(lb.item);
  if (d > 0 && i === state.gallery.length - 1 && !state.end) await loadGallery();   // 翻到已加载的尽头，先拉下一页
  const n = (i + d + state.gallery.length) % state.gallery.length;
  if (state.gallery[n] && state.gallery[n] !== lb.item) openDetail(state.gallery[n]);
}
function closeDetail() { $('#lb').hidden = true; state.lb = null; unbindCompare($('#lbImg')); }

// ---------- 环境 ----------
async function loadMeta() {
  try {
    state.meta = await api('/api/meta');
  } catch (e) {
    state.meta = { ok: false, error: e.message, models: {} };
  }
  const m = state.meta;
  const led = $('#envLed'), txt = $('#envText');
  if (!m.ok) { led.className = 'led bad'; txt.textContent = 'ComfyUI 未连接'; }
  else {
    const missing = Object.values(m.models).filter(x => !x.present).length;
    led.className = 'led ' + (missing ? 'warn' : 'ok');
    txt.textContent = missing ? `缺 ${missing} 个模型` : `ComfyUI 就绪${m.vram.free ? ' · 空闲 ' + fmtGB(m.vram.free) : ''}`;
  }
  if (m.defaults && !$('#sampler').options.length) {
    $('#sampler').innerHTML = m.defaults.samplers.map(s => `<option>${s}</option>`).join('');
    $('#scheduler').innerHTML = m.defaults.schedulers.map(s => `<option>${s}</option>`).join('');
    const local = loadLocal();
    // 本机记着上次的全部参数；只有服务端那份时不回填比例/尺寸，让默认的 3:4 · 1K 生效
    const lp = { ...(m.last_params || {}) }; delete lp.aspect; delete lp.width; delete lp.height; delete lp.megapixels;
    fillForm(local || lp, { keepRefs: true });
  }
  if (!!m.llm_linked !== !!(state.llm && state.llm.linked)) loadLlm();
  if (!$('#envPop').hidden) renderEnv();
}

function renderEnv() {
  const m = state.meta || {};
  const rows = [];
  rows.push(`<div class="envrow"><span class="k">ComfyUI</span><span class="v ${m.ok ? 'ok' : 'bad'}">${m.ok ? `v${esc(m.version)}` : esc(m.error || '未连接')}</span></div>`);
  rows.push(`<div class="envrow"><span class="k">ComfyUI 地址</span><span class="v"><span class="urlbox">
      <input type="text" id="comfyUrl" value="${esc(m.comfyui_url || '')}" placeholder="http://显卡机器的IP:8188" spellcheck="false" aria-label="ComfyUI 地址">
      <button type="button" class="envbtn" id="btnComfyUrl">保存</button></span>
      <span class="hint" style="font-family:var(--font)">ComfyUI 在别的机器上时填它的地址；对方启动时要带 <code>--listen</code></span></span></div>`);
  const L = state.llm;
  if (L && L.linked) {
    // 模型列表来自 Harness 的模型桥；空值 = 跟桥的默认（和 Harness 输入框默认一样是 Flash）
    const models = L.models || [];
    const dflt = models.find(x => x.id === L.default_model);
    const opts = [`<option value="" ${L.chosen ? '' : 'selected'}>默认 · ${esc(dflt ? dflt.name : (L.default_model || 'Flash'))}</option>`]
      .concat(models.map(x => `<option value="${esc(x.id)}" ${x.id === L.chosen ? 'selected' : ''}>${esc(x.name)}${x.name !== x.id ? ` (${esc(x.id)})` : ''}</option>`));
    if (L.chosen && !models.some(x => x.id === L.chosen)) opts.push(`<option value="${esc(L.chosen)}" selected>${esc(L.chosen)}（已不可用）</option>`);
    rows.push(`<div class="envrow"><span class="k">AI 润色模型</span><span class="v ${L.ok ? '' : 'bad'}" style="font-family:var(--font)">
      ${L.ok ? `<select id="llmModel" aria-label="AI 润色用的模型">${opts.join('')}</select>` : esc(L.reason || '模型桥连不上')}
      <span class="hint">走 DeepSeek Harness 登录的账号，不另外花 API Key；重连在 Harness 的 Qwen 面板里点</span></span></div>`);
  }
  if (m.vram && m.vram.name) rows.push(`<div class="envrow"><span class="k">显卡</span><span class="v">${esc(m.vram.name)} · 空闲 ${fmtGB(m.vram.free)} / ${fmtGB(m.vram.total)}</span></div>`);
  if (m.ram && m.ram.total) rows.push(`<div class="envrow"><span class="k">内存</span><span class="v">空闲 ${fmtGB(m.ram.free)} / ${fmtGB(m.ram.total)}</span></div>`);
  const names = { unet: '主模型 diffusion_models', clip: '文本编码器 text_encoders', vae: 'VAE vae' };
  for (const k of ['unet', 'clip', 'vae']) {
    const mm = (m.models || {})[k] || {};
    const avail = (m.available || {})[k] || [];
    const opts = [...new Set([mm.name, ...avail].filter(Boolean))].map(f =>
      `<option ${f === mm.name ? 'selected' : ''} ${avail.includes(f) ? '' : 'disabled'}>${esc(f)}${avail.includes(f) ? '' : '（缺）'}</option>`).join('');
    rows.push(`<div class="envrow"><span class="k">${names[k]}</span>
      <span class="v ${mm.present ? 'ok' : 'bad'}"><select data-k="${k}">${opts}</select> ${mm.present ? '✓' : '✗ 未下载'}</span></div>`);
  }
  rows.push(`<div class="envrow"><span class="k">说明</span><span class="v hint" style="font-family:var(--font)">三个模型是文生图和编辑共用的；int8 版更省显存，bf16 版更准。切换后下一次生成生效。</span></div>`);
  if (m.ok) rows.push(`<div class="envrow"><span class="k">腾出显存</span><span class="v" style="font-family:var(--font)">
      <button type="button" class="envbtn" id="btnFree" title="让 ComfyUI 卸掉常驻的三个模型、连同放在系统内存里的权重一起释放。不杀进程，下次生成自动重新加载（多花十几秒）。">卸掉模型，释放显存和内存</button>
      <span class="hint">不用这个项目、想把卡腾给别的模型时点</span></span></div>`);
  $('#envBody').innerHTML = rows.join('');
  if ($('#btnFree')) $('#btnFree').onclick = freeVram;
  const saveUrl = async () => {
    const url = $('#comfyUrl').value.trim();
    if (!url || url === m.comfyui_url) return;
    const b = $('#btnComfyUrl'); b.disabled = true;
    try {
      await api('/api/config', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ comfyui_url: url }) });
      toast('已改 ComfyUI 地址，正在重新连接…');
      await loadMeta();
    } catch (e) { toast(e.message, { bad: true }); }
    finally { if ($('#btnComfyUrl')) $('#btnComfyUrl').disabled = false; }
  };
  $('#btnComfyUrl').onclick = saveUrl;
  if ($('#llmModel')) $('#llmModel').onchange = async e => {
    try {
      state.llm = await api('/api/llm', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ model: e.target.value }) });
      toast(`AI 润色改用 ${state.llm.model || '默认模型'}`);
      syncUI(); renderEnv();
    } catch (err) { toast(err.message, { bad: true }); }
  };
  $('#comfyUrl').onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); saveUrl(); } };
  $$('#envBody select').forEach(sel => sel.onchange = async () => {
    const models = {}; models[sel.dataset.k] = sel.value;
    try {
      await api('/api/config', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ models }) });
      toast('已切换模型');
      loadMeta();
    } catch (e) { toast(e.message, { bad: true }); }
  });
}

/** 腾出显存：ComfyUI 会一直把三件套留在显存里（15 GB 上下）、offload 的权重压在系统内存里；
 *  不用这个项目又想拿卡跑别的时，以前只能去重启 ComfyUI。这里让它卸掉模型就行，下次生成自动重载。 */
async function freeVram() {
  const b = $('#btnFree'); if (!b) return;
  const old = b.textContent;
  b.disabled = true; b.textContent = '正在卸载…';
  try {
    const r = await api('/api/free', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
    const f = r.before || {}, a = r.after || {};
    const d = (x, y) => (x != null && y != null) ? `+${Math.max(0, y - x).toFixed(1)} GB` : '？';
    toast(`已腾出：显存 ${d(f.vram_free, a.vram_free)}（空闲 ${a.vram_free ?? '?'} / ${a.vram_total ?? '?'} GB），内存 ${d(f.ram_free, a.ram_free)}（空闲 ${a.ram_free ?? '?'} / ${a.ram_total ?? '?'} GB）`, { ms: 8000 });
    loadMeta();
  } catch (e) { toast(e.message, { bad: true, ms: 6000 }); }
  finally { b.disabled = false; b.textContent = old; }
}

// ---------- 事件绑定 ----------
function bind() {
  bindEditor();
  // 嵌在 DeepSeek Harness 里：颜色 token 和深浅色都由插件面板从 Harness 页面传进来（见 web/dsh.css）
  if (EMBED) {
    window.addEventListener('message', e => {
      const m = e.data;
      if (e.source !== window.parent || !m || m.type !== 'dsh-theme') return;
      const root = document.documentElement;
      for (const [k, v] of Object.entries(m.vars || {})) {
        if (/^--(dsw|dsh|ds)-[a-z0-9-]+$/.test(k) && typeof v === 'string' && v.length < 600) root.style.setProperty(k, v);
      }
      root.dataset.theme = m.dark ? 'dark' : 'light';
    });
    window.parent.postMessage({ type: 'dsh-theme-request' }, '*');
  }
  $('#btnEnhance').onclick = enhance;
  $('#btnTheme').onclick = () => {
    const t = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
    document.documentElement.dataset.theme = t;
    try { localStorage.setItem('qiw-theme', t); } catch (e) { }
  };
  // 参考图
  const dock = $('#dock'), fileIn = $('#fileIn');
  $('#drop').onclick = () => fileIn.click();
  fileIn.onchange = async () => {
    const wantInsert = ed.insertNext;
    ed.insertNext = false;
    const added = await addFiles(fileIn.files);
    fileIn.value = '';
    // 从 @ 菜单的「添加参考图」进来的：选完直接插到光标处
    if (wantInsert) added.forEach(r => insertChip(r));
  };
  // 拖进来：文件（Finder / 别的网页）或者画廊里的成品卡；进出用计数，子元素之间的 enter/leave 不算
  const veil = $('#dropVeil');
  const dragKind = e => {
    const t = [...((e.dataTransfer && e.dataTransfer.types) || [])];
    return t.includes('application/x-qiw') ? 'card' : (t.includes('Files') ? 'file' : '');
  };
  let dragDepth = 0;
  const dragEnd = () => { dragDepth = 0; veil.hidden = true; dock.classList.remove('over'); };
  document.addEventListener('dragenter', e => {
    const k = dragKind(e);
    if (!k) return;
    e.preventDefault();
    if (e.target.closest && e.target.closest('.ref')) return;   // 参考图内部换序不算
    dragDepth++;
    $('#dropText').textContent = k === 'card' ? '松开，用作参考图' : `松开，加为参考图（第 ${state.refs.length + 1} 张）`;
    veil.hidden = false;
    dock.classList.add('over');
  });
  document.addEventListener('dragover', e => { if (dragKind(e)) e.preventDefault(); });
  document.addEventListener('dragleave', e => {
    if (!dragKind(e) || (e.target.closest && e.target.closest('.ref'))) return;
    dragDepth = Math.max(0, dragDepth - 1);
    if (!dragDepth) dragEnd();
  });
  document.addEventListener('drop', e => {
    if (e.target.closest && e.target.closest('.ref')) { dragEnd(); return; }   // 内部换序
    e.preventDefault();
    dragEnd();
    const id = e.dataTransfer.getData('application/x-qiw');
    if (id) { const it = state.gallery.find(x => x.id === id); if (it) useAsRef(it); return; }
    if (e.dataTransfer.files.length) addFiles(e.dataTransfer.files);
  });
  window.addEventListener('blur', dragEnd);
  // 折叠条：点一下展开；坞空着又点了外面就缩回去（详情弹窗和卡片操作会往坞里送东西，不算「外面」）
  $('#dockBar').onclick = () => expandDock(true);
  $('#btnTall').onclick = () => { $('#dock').classList.toggle('tall'); syncUI(); ed.el.focus(); };
  document.addEventListener('mousedown', e => {
    if (e.target.closest('.dock') || e.target.closest('.lb') || e.target.closest('.card') || e.target.closest('.overlay')) return;
    if (dockEmpty()) setCollapsed(true);
  });
  document.addEventListener('paste', e => {
    const files = [...(e.clipboardData.items || [])].filter(i => i.kind === 'file').map(i => i.getAsFile()).filter(Boolean);
    if (files.length) { e.preventDefault(); addFiles(files); }
  });
  // 预设
  $('#presets').innerHTML = PRESETS.map((p, i) => `<button type="button" data-i="${i}" data-need="${p.need}">${p.t}</button>`).join('');
  $$('#presets button').forEach(b => b.onclick = () => {
    const p = PRESETS[parseInt(b.dataset.i, 10)];
    const old = promptText().text;
    setPromptText(p.p);
    focusEnd();
    if (old.trim() && old !== p.p) toast('已替换提示词', { action: '撤销', onAction: () => { setPromptText(old); syncUI(); } });
    syncUI();
  });
  // 表单联动
  ['#negative', '#steps', '#cfg', '#seed', '#sampler', '#scheduler', '#count']
    .forEach(s => { const el = $(s); if (el) el.addEventListener('input', syncUI); });

  // 自定义尺寸面板事件
  const custW = $('#custW'), custH = $('#custH');
  if (custW && custH) {
    custW.addEventListener('input', () => {
      let val = parseInt(custW.value, 10);
      if (!val || val < 100) return;
      val = Math.min(4096, Math.max(256, val));
      if (state.customLock && state.customW && state.customH) {
        const ratio = state.customW / state.customH;
        state.customH = Math.min(4096, Math.max(256, round32(val / ratio)));
        custH.value = state.customH;
      }
      state.customW = round32(val);
      renderCustMeta();
      syncUI();
    });
    custH.addEventListener('input', () => {
      let val = parseInt(custH.value, 10);
      if (!val || val < 100) return;
      val = Math.min(4096, Math.max(256, val));
      if (state.customLock && state.customW && state.customH) {
        const ratio = state.customW / state.customH;
        state.customW = Math.min(4096, Math.max(256, round32(val * ratio)));
        custW.value = state.customW;
      }
      state.customH = round32(val);
      renderCustMeta();
      syncUI();
    });
  }
  const btnLock = $('#btnCustLock');
  if (btnLock) {
    btnLock.onclick = () => {
      state.customLock = !state.customLock;
      btnLock.classList.toggle('on', state.customLock);
      btnLock.setAttribute('aria-pressed', String(state.customLock));
      btnLock.title = state.customLock ? '锁定宽高比（修改宽或高时自动联动）' : '未锁定宽高比（自由调整宽与高）';
    };
  }
  const btnSwap = $('#btnCustSwap');
  if (btnSwap) {
    btnSwap.onclick = () => {
      const tmp = state.customW;
      state.customW = state.customH;
      state.customH = tmp;
      if (custW) custW.value = state.customW;
      if (custH) custH.value = state.customH;
      renderCustMeta();
      syncUI();
    };
  }
  $('#btnSeedRand').onclick = () => { $('#seed').value = ''; syncUI(); $('#seed').focus(); };
  $$('#countSeg button').forEach(b => b.onclick = () => { $('#count').value = b.dataset.n; syncUI(); });
  $('#btnGen').onclick = generate;
  $('#btnClear').onclick = clearAll;
  // 参数弹层：点胶囊开合；点外面 / Esc 关
  $$('.pchip').forEach(c => c.onclick = () => { state.pop === c.dataset.pop ? closePops() : openPop(c.dataset.pop, c); });
  document.addEventListener('mousedown', e => {
    if (state.pop && !e.target.closest('.popover') && !e.target.closest('.pchip')) closePops();
  });
  // 坞的实际高度写进 CSS 变量，画廊底部和 toast 位置跟着让
  new ResizeObserver(() => document.documentElement.style.setProperty('--dock-h', `${dock.offsetHeight}px`)).observe(dock);
  // 画廊筛选 / 搜索
  $$('#galTabs button').forEach(b => b.onclick = () => {
    state.filter = b.dataset.f;
    $$('#galTabs button').forEach(x => { x.classList.toggle('on', x === b); x.setAttribute('aria-pressed', String(x === b)); });
    setPeek(false);   // 换分组一律重新打码，回到「隐私」也得再点一次
    loadGallery({ reset: true });
  });
  $('#galPeek').onclick = () => setPeek(!state.peek);
  // 浏览器切到别的标签页 / 最小化：收回临时查看
  document.addEventListener('visibilitychange', () => { if (document.hidden && state.peek) setPeek(false); });
  let searchTimer = null;
  $('#galSearch').addEventListener('input', e => {
    state.q = e.target.value;
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => loadGallery({ reset: true }), 250);   // 别每敲一个字就往服务端跑一趟
  });
  // 一个委托处理器管全部卡片：一千多张卡不给每张挂 handler
  const g = galGrid();
  g.addEventListener('click', e => {
    const cancel = e.target.closest('.cancel');
    if (cancel) {
      if (cancel.classList.contains('dismiss')) { state.dismissed.add(cancel.dataset.id); renderJobs(state.jobs.filter(j => j.id !== cancel.dataset.id)); return; }
      api('/api/cancel', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ id: cancel.dataset.id }) });
      return;
    }
    const card = e.target.closest('.card[data-id]');
    if (!card) return;
    const it = state.gallery.find(x => x.id === card.dataset.id);
    if (!it) return;
    const a = e.target.closest('[data-act]');
    if (!a) { if (e.target.closest('.cimg')) openDetail(it); return; }
    if (a.dataset.act === 'dl') return;                 // 原生下载
    e.stopPropagation();
    if (a.dataset.act === 'ref') useAsRef(it);
    else if (a.dataset.act === 'reuse') reuse(it);
    else if (a.dataset.act === 'del') del(it);
    else if (a.dataset.act === 'fav') toggleFav(it);
    else if (a.dataset.act === 'priv') togglePriv(it);
  });
  g.addEventListener('dragstart', e => {
    const card = e.target.closest('.card[data-id]');
    if (!card || !e.target.closest('.cimg')) return;
    e.dataTransfer.setData('application/x-qiw', card.dataset.id);
    e.dataTransfer.effectAllowed = 'copy';
  });
  // 滚到底的哨兵进视野就要下一页。光靠 IntersectionObserver 不够：它只在「相交状态变化」时回调，
  // 哨兵一直留在视野里（内容在它下面长出来）就不再触发，所以再挂一个 rAF 节流的滚动兜底。
  new IntersectionObserver(es => { if (es.some(x => x.isIntersecting)) loadGallery(); },
    { rootMargin: '600px' }).observe($('#galMore'));
  let scrollPending = false;
  addEventListener('scroll', () => {
    if (scrollPending) return;
    scrollPending = true;
    requestAnimationFrame(() => { scrollPending = false; fillViewport(); });
  }, { passive: true });
  new ResizeObserver(relayoutAll).observe(g);
  // 详情弹窗
  $('#lbClose').onclick = closeDetail;
  $('#lb').addEventListener('click', e => { if (e.target === $('#lb')) closeDetail(); });
  $('#dCompare').onclick = () => { const lb = state.lb; if (!lb) return; lb.compare = !lb.compare; $('#dCompare').classList.toggle('on', lb.compare); renderDetail(); };
  $('#dRef').onclick = () => { const lb = state.lb; if (lb && lb.kind === 'gallery') { useAsRef(lb.item); closeDetail(); } };
  $('#dFav').onclick = () => { const lb = state.lb; if (lb && lb.kind === 'gallery') toggleFav(lb.item); };
  $('#dPriv').onclick = () => { const lb = state.lb; if (lb && lb.kind === 'gallery') togglePriv(lb.item); };
  $('#dReuse').onclick = () => { const lb = state.lb; if (lb && lb.kind === 'gallery') reuse(lb.item); };
  // 「用作提示词」：不经剪贴板，直接把这条提示词换进输入框（原有内容清掉，可撤销）；参考图、参数都不动
  $('#dUsePrompt').onclick = () => {
    const lb = state.lb; if (!lb || lb.kind !== 'gallery') return;
    const next = lb.item.prompt || '', old = promptText().text;
    setPromptText(next);
    closeDetail();
    expandDock(true);
    syncUI();
    toast(old.trim() && old !== next ? '已替换提示词' : '已填入提示词',
      old.trim() && old !== next ? { action: '撤销', onAction: () => { setPromptText(old); syncUI(); focusEnd(); } } : {});
  };
  $('#dCopy').onclick = async () => {
    const lb = state.lb; if (!lb) return;
    if (lb.kind === 'ref') { closeDetail(); insertChip(lb.item); return; }
    toast((await copyText(lb.item.prompt || '')) ? '提示词已复制' : '复制失败，请手动选中复制', { bad: false });
  };
  $('#dDel').onclick = () => {
    const lb = state.lb; if (!lb) return;
    if (lb.kind === 'ref') { state.refs = state.refs.filter(x => x !== lb.item); renderRefs(); closeDetail(); return; }
    del(lb.item);
  };
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape') {
      if (state.pop) { closePops(); return; }
      if (e.target === $('#galSearch')) { e.target.value = ''; state.q = ''; loadGallery({ reset: true }); e.target.blur(); return; }
      closeDetail(); $('#envPop').hidden = true;
    }
    if (e.target === ed.el || /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName)) return;
    if (e.key === '/') { e.preventDefault(); $('#galSearch').focus(); }
    if (state.lb && !$('#lb').hidden) {
      if ((e.key === 'f' || e.key === 'F') && !e.metaKey && !e.ctrlKey && state.lb.kind === 'gallery') toggleFav(state.lb.item);
      if ((e.key === 'p' || e.key === 'P') && !e.metaKey && !e.ctrlKey && state.lb.kind === 'gallery') togglePriv(state.lb.item);
      if (e.key === 'ArrowRight') stepDetail(1);
      if (e.key === 'ArrowLeft') stepDetail(-1);
    }
  });
  // 环境
  $('#btnEnv').onclick = () => { $('#envPop').hidden = false; renderEnv(); loadMeta(); };
  $('#envClose').onclick = () => $('#envPop').hidden = true;
  $('#envPop').addEventListener('click', e => { if (e.target === $('#envPop')) $('#envPop').hidden = true; });
}

// ---------- 启动 ----------
// 嵌在 Harness 里时顶栏整条隐藏（dsh.css），队列进度和环境状态挪到画廊标题行最右边，那一行吸顶
if (EMBED) $('.galh').append($('#queuePill'), $('#btnEnv'));
bind();
renderSizePick();
setCollapsed(!String((loadLocal() || {}).prompt || '').trim());   // 上次没写东西就先缩着，别等接口回来再跳一下
loadMeta().then(() => { syncUI(); setCollapsed(dockEmpty()); });
loadGallery({ reset: true });
pollStatus().then(() => { if (state.jobs.some(j => j.status === 'running' || j.status === 'queued')) startPolling(); });
setInterval(loadMeta, 30000);
setInterval(idlePoll, 4000);
document.addEventListener('visibilitychange', () => { if (!document.hidden) { idlePoll(); loadMeta(); } });
