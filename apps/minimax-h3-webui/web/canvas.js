/* 画布 —— 节点 + 连线的自由创作面板（版式对标即梦画布）。
   数据在服务端 outputs/<项目>/canvas.json；这里只做编辑与展示，增量保存（改了哪个节点就只发哪个）。
   出片、拼片由服务端队列跑，网页轮询拿状态；AI 用 h3.py 命令行改画布时，这边会实时亮出它动过的节点。

   依赖 app.js 里的全局：$ api toast esc modal closeModal openZoom PROJECT META switchTab。 */
const CV = (() => {
  'use strict';

  // ───────── 常量 ─────────
  const SERVER_FIELDS = ['outputs', 'run', 'result'];
  const TYPE_CN = { text: '文本', image: '图片', video: '视频', audio: '音频', group: '编组', timeline: '时间线' };
  const MODE_CN = { auto: '自动', t2v: '文生', i2v: '图生', r2v: '参考生' };
  const ROLE_CN = { ref: '参考', first: '首帧', last: '尾帧', guide: '配音驱动', lastframe: '尾帧续接',
                    chain: '接力', text: '提示词片段', clip: '片段' };
  const ROLE_TIP = {
    ref: '参考生的参考素材，提示词里用 @[标题] 引用，出片时换成 <Picture/Video/Audio N>',
    first: '图生的首帧', last: '图生的尾帧',
    guide: '配音驱动：这条音频从第 0 帧钉住，模型照它对口型、配画面',
    lastframe: '取上游那条片子（选中那一版）的最后一帧，图生时当首帧、参考生时当参考图',
    chain: '片段接力：从上游的 latent 接着往下长，看不出拼接（只用于同一镜头切成两段）',
    text: '这段文字拼在提示词开头——全片底噪锚句、人物定义用它复用，一处改处处改',
    clip: '时间线上的一段',
  };
  const SRC_ROLES = { text: ['text'], image: ['ref', 'first', 'last'], audio: ['ref', 'guide'],
                      video_asset: ['ref'], video_gen: ['lastframe', 'ref', 'chain'] };
  const GROUP_COLORS = { teal: '#2bb3a3', indigo: '#5a6fe0', violet: '#9a5ee0', orange: '#ec7a2a', yellow: '#d9b120', gray: '#8d8885' };
  const DEF_W = { text: 280, image: 240, video: 300, audio: 260, group: 640, timeline: 340 };   // 和 canvas.py 的 NODE_W / NODE_H 一致
  const DEF_H = { text: 160, image: 240, video: 200, audio: 96, group: 420, timeline: 220 };
  const DEF_GEN = { mode: 'auto', prompt: '', seconds: 5, aspect: '16:9', quality: 'high', fast: true, sparse: true, seed: 0, steps: 25 };
  const ASPECTS = ['16:9', '9:16', '1:1', '4:3', '3:4'];
  const QUALITY = { high: '高清 768', standard: '标准 480', light: '轻量 416' };
  const Z_MIN = 0.08, Z_MAX = 3;
  const HEAD = 26;

  const P = (d, extra = '') => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" ${extra}>${d}</svg>`;
  const I = {
    text: P('<path d="M5 6h14M12 6v13M9 19h6"/>'),
    image: P('<rect x="3.5" y="4.5" width="17" height="15"/><circle cx="9" cy="10" r="1.8"/><path d="m4 18 5.5-5.5 4 4 2.5-2.5 4.5 4.5"/>'),
    video: P('<rect x="3.5" y="5.5" width="17" height="13"/><path d="m10 9.5 5 2.5-5 2.5z"/>'),
    audio: P('<path d="M5 10v4M9 7v10M13 4v16M17 8v8M21 11v2"/>'),
    timeline: P('<rect x="3.5" y="5.5" width="17" height="13"/><path d="M3.5 10h17M8 5.5v4.5M13 5.5v4.5M18 5.5v4.5"/>'),
    group: P('<path d="M4 8V4h4M16 4h4v4M20 16v4h-4M8 20H4v-4"/><rect x="8" y="8" width="8" height="8"/>'),
    upload: P('<path d="M12 16V4M7 9l5-5 5 5M4 15v5h16v-5"/>'),
    import: P('<path d="M5 3.5h9l5 5v12H5z"/><path d="M14 3.5v5h5M8.5 13h7M8.5 16.5h5"/>'),
    layout: P('<rect x="3.5" y="4.5" width="6" height="6"/><rect x="14.5" y="4.5" width="6" height="6"/><rect x="3.5" y="13.5" width="6" height="6"/><path d="M9.5 7.5h5M6.5 10.5v3"/>'),
    ai: P('<path d="M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8z"/><path d="M18.5 15.5l.6 1.9 1.9.6-1.9.6-.6 1.9-.6-1.9-1.9-.6 1.9-.6z"/>'),
    play: P('<path d="M7 4.5v15l12-7.5z" fill="currentColor" stroke="none"/>'),
    stop: P('<rect x="6.5" y="6.5" width="11" height="11" fill="currentColor" stroke="none"/>'),
    up: P('<path d="M12 19V5M6 11l6-6 6 6"/>', 'stroke-width="2.2"'),
    download: P('<path d="M12 4v11M7 10.5l5 5 5-5M4.5 20h15"/>'),
    trash: P('<path d="M4 7h16M9.5 7V4h5v3M6.5 7l1 13h9l1-13"/>'),
    copy: P('<rect x="8.5" y="8.5" width="11" height="11"/><path d="M15.5 8.5v-4h-11v11h4"/>'),
    frame: P('<rect x="3.5" y="5.5" width="17" height="13"/><path d="M14.5 5.5v13"/><path d="M16.5 10l2 2-2 2"/>'),
    select: P('<path d="M5.5 3.5l13 7.5-5.6 1.4-2.9 5.9z"/>'),
    hand: P('<path d="M8 12.5V6.5a1.5 1.5 0 0 1 3 0V11M11 10.5V5a1.5 1.5 0 0 1 3 0v5.5M14 10.5V6.5a1.5 1.5 0 0 1 3 0v7a6.5 6.5 0 0 1-6.5 6.5h-.4a6 6 0 0 1-5-2.7L3.3 13.6a1.5 1.5 0 0 1 2.5-1.6L8 15"/>'),
    map: P('<path d="M3.5 6.5l5.5-2 6 2 5.5-2v13l-5.5 2-6-2-5.5 2z"/><path d="M9 4.5v13M15 6.5v13"/>'),
    fit: P('<path d="M4 9V4h5M15 4h5v5M20 15v5h-5M9 20H4v-5"/>'),
    plus: P('<path d="M12 5v14M5 12h14"/>'),
    minus: P('<path d="M5 12h14"/>'),
    help: P('<circle cx="12" cy="12" r="8.5"/><path d="M9.6 9.4a2.5 2.5 0 1 1 3.4 2.4c-.7.3-1 .9-1 1.7M12 16.6v.4"/>'),
    bolt: P('<path d="M13 3 5.5 13.5h5.5L10 21l7.5-10.5H12z"/>'),
    expand: P('<path d="M14 4h6v6M10 20H4v-6M20 4l-7 7M4 20l7-7"/>'),
    at: P('<circle cx="12" cy="12" r="3.4"/><path d="M15.4 12v1.6a2.4 2.4 0 0 0 4.8 0V12a8.2 8.2 0 1 0-3.2 6.5"/>'),
    edit: P('<path d="M4.5 19.5h4l10-10-4-4-10 10z"/><path d="M13 7l4 4"/>'),
    swap: P('<path d="M4 8h13l-3-3M20 16H7l3 3"/>'),
    arrow: P('<path d="M5 12h14M13 6l6 6-6 6"/>'),
    more: P('<circle cx="6" cy="12" r="1.1" fill="currentColor"/><circle cx="12" cy="12" r="1.1" fill="currentColor"/><circle cx="18" cy="12" r="1.1" fill="currentColor"/>'),
    ungroup: P('<rect x="3.5" y="3.5" width="9" height="9"/><rect x="11.5" y="11.5" width="9" height="9" stroke-dasharray="2 2"/>'),
    feed: P('<path d="M5 6h14M5 12h14M5 18h9"/>'),
    chevron: P('<path d="m7 10 5 5 5-5"/>'),
    close: P('<path d="M6 6l12 12M18 6 6 18"/>'),
    full: P('<path d="M9 4H4v5M4 4l5.5 5.5M15 4h5v5M20 4l-5.5 5.5M9 20H4v-5M4 20l5.5-5.5M15 20h5v-5M20 20l-5.5-5.5"/>'),
    unfull: P('<path d="M4 9h5V4M9 9 3.5 3.5M20 9h-5V4M15 9l5.5-5.5M4 15h5v5M9 15l-5.5 5.5M20 15h-5v5M15 15l5.5 5.5"/>'),
    grid: P('<rect x="4" y="4" width="6.5" height="6.5"/><rect x="13.5" y="4" width="6.5" height="6.5"/><rect x="4" y="13.5" width="6.5" height="6.5"/><rect x="13.5" y="13.5" width="6.5" height="6.5"/>'),
    row: P('<rect x="2.5" y="7.5" width="5" height="9"/><rect x="9.5" y="7.5" width="5" height="9"/><rect x="16.5" y="7.5" width="5" height="9"/>'),
    col: P('<rect x="7.5" y="2.5" width="9" height="5"/><rect x="7.5" y="9.5" width="9" height="5"/><rect x="7.5" y="16.5" width="9" height="5"/>'),
    alL: P('<path d="M4 3.5v17"/><rect x="7.5" y="6" width="12" height="4"/><rect x="7.5" y="14" width="7" height="4"/>'),
    alC: P('<path d="M12 3.5v17"/><rect x="5.5" y="6" width="13" height="4"/><rect x="8" y="14" width="8" height="4"/>'),
    alR: P('<path d="M20 3.5v17"/><rect x="4.5" y="6" width="12" height="4"/><rect x="9.5" y="14" width="7" height="4"/>'),
    alT: P('<path d="M3.5 4h17"/><rect x="6" y="7.5" width="4" height="12"/><rect x="14" y="7.5" width="4" height="7"/>'),
    alM: P('<path d="M3.5 12h17"/><rect x="6" y="5.5" width="4" height="13"/><rect x="14" y="8" width="4" height="8"/>'),
    alB: P('<path d="M3.5 20h17"/><rect x="6" y="4.5" width="4" height="12"/><rect x="14" y="9.5" width="4" height="7"/>'),
    disH: P('<path d="M4 3.5v17M20 3.5v17"/><rect x="9.5" y="7" width="5" height="10"/>'),
    disV: P('<path d="M3.5 4h17M3.5 20h17"/><rect x="7" y="9.5" width="10" height="5"/>'),
  };

  // ───────── 状态 ─────────
  let doc = { nodes: [], edges: [], rev: -1, log: [] };
  let review = {}, queue = { queue: [], current: null, live: null, waiting: '', busy: false };
  let workdir = '';
  let view = { x: 0, y: 0, z: 1 };
  let sel = new Set(), selEdge = null;
  const dirtyN = new Set(), delN = new Set(), dirtyE = new Set(), delE = new Set();
  let orderDirty = false, saving = false, saveAgain = false, saveTimer = 0, saveState = 'saved';
  let pollTimer = 0, shown = false, loadedFor = null, booted = false;
  // 默认「选择」：拖空白处框选（同即梦）；平移靠触控板双指 / 空格 + 拖 / 中键，或切到抓手。记住上次选的
  let tool = (() => { try { return localStorage.getItem('h3cv-tool') === 'pan' ? 'pan' : 'select'; } catch (e) { return 'select'; } })();
  let spaceDown = false, showMap = true, aiOpen = false, aiTab = 'handoff';
  let fullMode = '';          // '' | 'native'（浏览器全屏）| 'css'（浏览器不让全屏时，铺满窗口）
  const undoStack = [], redoStack = [];
  const seenUpd = new Map();
  let flashUntil = new Map();
  let editingText = '', panelFor = '', menuEl = null, tipEl = null;
  const els = new Map();      // 节点 id → DOM
  let root, vp, world, gLayer, nLayer, svg, overlay;

  // ───────── 小工具 ─────────
  const N = id => doc.nodes.find(n => n.id === id);
  const isGen = n => !!n && n.type === 'video' && !!n.gen;
  const kindOf = n => n.type === 'video' ? (n.gen ? 'video_gen' : 'video_asset') : n.type;
  const inputs = id => doc.edges.filter(e => e.to === id).map(e => ({ e, src: N(e.from) })).filter(x => x.src);
  const picked = n => { const o = n.outputs || []; if (!o.length) return null; const i = n.pick || 0; return o[i] || o[o.length - 1]; };
  const outURL = f => `/outputs/${encodeURIComponent(PROJECT)}/${encodeURIComponent(f)}`;
  const rid = (p = 'n') => p + '_' + Math.random().toString(36).slice(2, 8);
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
  const now = () => new Date().toISOString().replace('T', ' ').slice(0, 19);
  const fmtS = s => { s = Math.round(s || 0); return s >= 60 ? `${Math.floor(s / 60)} 分 ${s % 60 ? (s % 60) + ' 秒' : ''}`.trim() : `${s} 秒`; };
  const fmtEta = s => { const m = Math.max(1, Math.round((s || 0) / 60)); return `≈ ${m} 分钟`; };
  const inField = () => { const a = document.activeElement; return a && (a.tagName === 'INPUT' || a.tagName === 'TEXTAREA' || a.isContentEditable); };

  function genSize(aspect) {          // 面积大致相同，按画幅换宽高
    const [a, b] = (aspect || '16:9').split(':').map(Number);
    const w = Math.round(Math.sqrt(56000 * a / b));
    return { w, h: Math.round(w * b / a) };
  }
  function uniqueTitle(want, skip) {
    const taken = new Set(doc.nodes.filter(n => n.id !== skip).map(n => n.title));
    if (!taken.has(want)) return want;
    const base = want.replace(/\s*\d+$/, '') || want;
    let i = 2; while (taken.has(`${base} ${i}`)) i++;
    return `${base} ${i}`;
  }
  function nextTitle(t) {
    return uniqueTitle(`${TYPE_CN[t]} ${doc.nodes.filter(n => n.type === t).length + 1}`);
  }
  function effMode(n) {
    const rv = review[n.id];
    if (rv && rv.mode) return rv.mode;
    if (n.gen.mode !== 'auto') return n.gen.mode;
    const roles = inputs(n.id).map(x => x.e.role);
    if (roles.includes('ref')) return 'r2v';
    if (roles.some(r => ['first', 'last', 'lastframe'].includes(r))) return 'i2v';
    return 't2v';
  }
  function reaches(a, b) {
    const seen = new Set(), st = [a];
    while (st.length) { const c = st.pop(); if (c === b) return true; if (seen.has(c)) continue; seen.add(c); doc.edges.forEach(e => { if (e.from === c) st.push(e.to); }); }
    return false;
  }
  function canConnect(src, dst) {
    if (!src || !dst || src.id === dst.id) return '不能自己连自己';
    if (src.type === 'group' || src.type === 'timeline') return `${TYPE_CN[src.type]}不能当上游`;
    if (dst.type === 'timeline') return src.type === 'video' ? '' : '时间线只收视频节点';
    if (!isGen(dst)) return '只能连进视频生成节点或时间线';
    if (reaches(dst.id, src.id)) return '这样连会成环';
    return '';
  }
  function defaultRole(src, dst) {
    if (dst.type === 'timeline') return 'clip';
    if (src.type === 'image' && isGen(dst) && dst.gen.mode === 'i2v')
      return inputs(dst.id).some(x => x.e.role === 'first') ? 'last' : 'first';
    return SRC_ROLES[kindOf(src)][0];
  }
  function groupOf(n) {              // 节点中心落在哪个编组里
    const cx = n.x + n.w / 2, cy = n.y + n.h / 2;
    return doc.nodes.filter(g => g.type === 'group' && g.id !== n.id)
      .find(g => cx > g.x && cx < g.x + g.w && cy > g.y && cy < g.y + g.h);
  }
  function inGroup(g) {
    return doc.nodes.filter(n => n.type !== 'group' && n.x + n.w / 2 > g.x && n.x + n.w / 2 < g.x + g.w
      && n.y + n.h / 2 > g.y && n.y + n.h / 2 < g.y + g.h);
  }

  // ───────── 坐标 ─────────
  const toWorld = (sx, sy) => ({ x: (sx - view.x) / view.z, y: (sy - view.y) / view.z });
  const toScreen = (wx, wy) => ({ x: wx * view.z + view.x, y: wy * view.z + view.y });
  function vpPoint(e) { const r = vp.getBoundingClientRect(); return { x: e.clientX - r.left, y: e.clientY - r.top }; }
  function centerWorld() { const r = vp.getBoundingClientRect(); return toWorld(r.width / 2, r.height / 2); }
  function applyView() {
    world.style.transform = `translate(${view.x}px, ${view.y}px) scale(${view.z})`;
    world.style.setProperty('--hz', view.z < 1 ? (1 / Math.max(view.z, 0.45)).toFixed(3) : 1);
    const g = 22 * view.z;
    vp.style.backgroundSize = `${g}px ${g}px`;
    vp.style.backgroundPosition = `${view.x}px ${view.y}px`;
    root.querySelector('.cv-zoom .pct').textContent = Math.round(view.z * 100) + '%';
    // 编组标签反缩放：缩得很小也看得清
    root.querySelectorAll('.cvg-tag').forEach(t => { t.style.transform = `scale(${clamp(1 / view.z, 1, 6)})`; });
    placeOverlay();
    drawMap();
    saveViewSoon();
  }
  let viewTimer = 0;
  function saveViewSoon() {
    clearTimeout(viewTimer);
    viewTimer = setTimeout(() => { try { localStorage.setItem('h3cv:' + PROJECT, JSON.stringify(view)); } catch (e) { } }, 400);
  }
  function zoomAt(sx, sy, z) {
    z = clamp(z, Z_MIN, Z_MAX);
    const w = toWorld(sx, sy);
    view.z = z; view.x = sx - w.x * z; view.y = sy - w.y * z;
    applyView();
  }
  function bbox(list) {
    list = list.length ? list : doc.nodes;
    if (!list.length) return null;
    let x1 = Infinity, y1 = Infinity, x2 = -Infinity, y2 = -Infinity;
    list.forEach(n => { x1 = Math.min(x1, n.x); y1 = Math.min(y1, n.y - HEAD); x2 = Math.max(x2, n.x + n.w); y2 = Math.max(y2, n.y + n.h); });
    return { x1, y1, x2, y2 };
  }
  function fit(list, maxZ = 1) {
    const b = bbox(list || []);
    const r = vp.getBoundingClientRect();
    if (!b) { view = { x: r.width / 2, y: r.height / 2, z: 1 }; return applyView(); }
    const pad = 120;
    const z = clamp(Math.min((r.width - pad * 2) / (b.x2 - b.x1 || 1), (r.height - pad * 2) / (b.y2 - b.y1 || 1)), Z_MIN, maxZ);
    view.z = z;
    view.x = r.width / 2 - (b.x1 + b.x2) / 2 * z;
    view.y = r.height / 2 - (b.y1 + b.y2) / 2 * z;
    applyView();
  }

  // ───────── 撤销 ─────────
  function snap() {
    undoStack.push(JSON.stringify({ nodes: doc.nodes, edges: doc.edges }));
    if (undoStack.length > 80) undoStack.shift();
    redoStack.length = 0;
  }
  function restore(json, toStack) {
    toStack.push(JSON.stringify({ nodes: doc.nodes, edges: doc.edges }));
    const s = JSON.parse(json);
    const curN = new Map(doc.nodes.map(n => [n.id, n]));
    const nextN = s.nodes.map(n => {
      const c = curN.get(n.id);
      if (c) SERVER_FIELDS.forEach(k => { if (k in c) n[k] = c[k]; else delete n[k]; });
      return n;
    });
    const ids = new Set(nextN.map(n => n.id));
    doc.nodes.forEach(n => { if (!ids.has(n.id)) { delN.add(n.id); dirtyN.delete(n.id); } });
    nextN.forEach(n => { const c = curN.get(n.id); if (!c || JSON.stringify(c) !== JSON.stringify(n)) { dirtyN.add(n.id); delN.delete(n.id); } });
    const eids = new Set(s.edges.map(e => e.id));
    doc.edges.forEach(e => { if (!eids.has(e.id)) { delE.add(e.id); dirtyE.delete(e.id); } });
    s.edges.forEach(e => { dirtyE.add(e.id); delE.delete(e.id); });
    doc.nodes = nextN; doc.edges = s.edges; orderDirty = true;
    sel = new Set([...sel].filter(id => ids.has(id)));
    schedSave(); render();
  }
  const undo = () => undoStack.length ? restore(undoStack.pop(), redoStack) : toast('没有可以撤销的了');
  const redo = () => redoStack.length ? restore(redoStack.pop(), undoStack) : toast('没有可以重做的了');

  // ───────── 保存 / 拉取 ─────────
  function markN(...ids) { ids.flat().forEach(id => { dirtyN.add(id); delN.delete(id); }); schedSave(); }
  function markE(...ids) { ids.flat().forEach(id => { dirtyE.add(id); delE.delete(id); }); schedSave(); }
  function schedSave(delay = 450) {
    setSave('dirty');
    clearTimeout(saveTimer);
    saveTimer = setTimeout(flushSave, delay);
  }
  function stripNode(n) { const o = { ...n }; SERVER_FIELDS.forEach(k => delete o[k]); return o; }
  async function flushSave() {
    clearTimeout(saveTimer);
    if (saving) { saveAgain = true; return; }
    if (!dirtyN.size && !delN.size && !dirtyE.size && !delE.size && !orderDirty) { setSave('saved'); return; }
    const dn = [...dirtyN], xn = [...delN], de = [...dirtyE], xe = [...delE], od = orderDirty;
    dirtyN.clear(); delN.clear(); dirtyE.clear(); delE.clear(); orderDirty = false;
    const body = { action: 'patch', base_rev: doc.rev,
      upsert_nodes: dn.map(N).filter(Boolean).map(stripNode), delete_nodes: xn,
      upsert_edges: de.map(id => doc.edges.find(e => e.id === id)).filter(Boolean), delete_edges: xe };
    if (od) body.edge_order = doc.edges.map(e => e.id);
    saving = true; setSave('saving');
    try {
      const r = await api('/api/canvas', body);
      if (r.canvas) merge(r.canvas);
      doc.rev = r.rev;
      review = r.review || review;
      setSave(dirtyN.size || delN.size || dirtyE.size || delE.size ? 'dirty' : 'saved');
      render();
    } catch (e) {
      dn.forEach(i => dirtyN.add(i)); xn.forEach(i => delN.add(i)); de.forEach(i => dirtyE.add(i)); xe.forEach(i => delE.add(i));
      orderDirty = orderDirty || od;
      setSave('error');
      toast('画布保存失败：' + e.message, true);
    } finally {
      saving = false;
      if (saveAgain) { saveAgain = false; schedSave(200); }
    }
  }
  function merge(s) {
    const local = new Map(doc.nodes.map(n => [n.id, n]));
    const out = [];
    for (const sn of s.nodes) {
      const ln = local.get(sn.id);
      local.delete(sn.id);
      if (delN.has(sn.id)) continue;
      if (ln && dirtyN.has(sn.id)) { SERVER_FIELDS.forEach(k => { if (k in sn) ln[k] = sn[k]; else delete ln[k]; }); out.push(ln); continue; }
      if (editingText === sn.id && ln) { SERVER_FIELDS.forEach(k => { if (k in sn) ln[k] = sn[k]; }); out.push(ln); continue; }
      const prev = seenUpd.get(sn.id);
      if (booted && sn.by && sn.by !== 'user' && sn.updated && prev !== sn.updated) flashUntil.set(sn.id, Date.now() + 3600);
      seenUpd.set(sn.id, sn.updated);
      out.push(sn);
    }
    for (const [id, ln] of local) if (dirtyN.has(id)) out.push(ln);
    const lE = new Map(doc.edges.map(e => [e.id, e]));
    const outE = s.edges.filter(e => !delE.has(e.id)).map(e => (dirtyE.has(e.id) && lE.get(e.id)) || e);
    for (const [id, le] of lE) if (dirtyE.has(id) && !s.edges.some(e => e.id === id)) outE.push(le);
    doc.nodes = out; doc.edges = outE; doc.rev = s.rev; doc.log = s.log || [];
    const ids = new Set(out.map(n => n.id));
    sel = new Set([...sel].filter(id => ids.has(id)));
  }
  async function load(force) {
    const since = force ? -1 : doc.rev;
    let r;
    try { r = await api(`/api/canvas?since=${since}`); }
    catch (e) { setSave('error'); throw e; }
    queue = r.queue || queue;
    workdir = r.workdir || workdir;
    if (r.changed !== false && r.canvas) {
      merge(r.canvas);
      review = r.review || {};
      render();
    } else {
      renderTop(); paintLive();
    }
    booted = true;
    return r;
  }
  function poll() {
    clearTimeout(pollTimer);
    if (!shown) return;
    load().catch(() => { }).finally(() => {
      pollTimer = setTimeout(poll, queue.busy ? 1500 : 4000);
    });
  }
  function setSave(s) {
    saveState = s;
    const m = root && root.querySelector('.cv-top .meta');
    if (!m) return;
    m.classList.toggle('dirty', s !== 'saved');
    m.textContent = `节点 ${doc.nodes.length} · ` + ({ saved: '已保存', dirty: '未保存', saving: '保存中…', error: '保存失败' }[s]);
  }

  // ───────── 节点增删改 ─────────
  function newNode(spec) {
    const t = spec.type;
    const n = { id: rid(), type: t, x: 0, y: 0, w: DEF_W[t], h: DEF_H[t], title: '', note: '', by: 'user', ...spec };
    n.title = uniqueTitle((spec.title || '').trim() || nextTitle(t));
    if (t === 'video' && !spec.file) {
      n.gen = { ...DEF_GEN, ...(spec.gen || {}) };
      const s = genSize(n.gen.aspect); n.w = s.w; n.h = s.h;
      n.pick = 0; n.outputs = [];
    }
    if (t === 'group') n.color = spec.color || Object.keys(GROUP_COLORS)[doc.nodes.filter(x => x.type === 'group').length % 6];
    if (t === 'text') n.text = spec.text || '';
    if (t === 'timeline') n.outputs = [];
    n.x = Math.round(n.x); n.y = Math.round(n.y);
    doc.nodes.push(n);
    seenUpd.set(n.id, '');
    markN(n.id);
    return n;
  }
  function freeSpot(x, y, w, h) {
    for (let i = 0; i < 60; i++) {
      const hit = doc.nodes.some(n => n.type !== 'group' && x < n.x + n.w + 30 && x + w + 30 > n.x && y < n.y + n.h + 50 && y + h + 50 > n.y);
      if (!hit) return { x, y };
      y += h + 70;
    }
    return { x, y };
  }
  function addAt(type, wx, wy, extra = {}) {
    snap();
    const w = extra.w || (type === 'video' ? genSize((extra.gen || {}).aspect || DEF_GEN.aspect).w : DEF_W[type]);
    const h = extra.h || (type === 'video' ? genSize((extra.gen || {}).aspect || DEF_GEN.aspect).h : DEF_H[type]);
    const p = type === 'group' ? { x: wx - w / 2, y: wy - h / 2 } : freeSpot(wx - w / 2, wy - h / 2, w, h);
    const n = newNode({ type, ...extra, x: p.x, y: p.y, w, h });
    selectOnly(n.id);
    render();
    return n;
  }
  function connect(srcId, dstId, role, silent) {
    const src = N(srcId), dst = N(dstId);
    const bad = canConnect(src, dst);
    if (bad) { if (!silent) toast(bad, true); return null; }
    const ex = doc.edges.find(e => e.from === srcId && e.to === dstId);
    if (ex) return ex;
    const e = { id: rid('e'), from: srcId, to: dstId, role: role || defaultRole(src, dst), audio: false };
    doc.edges.push(e);
    markE(e.id);
    if (isGen(dst)) markN(dst.id);
    return e;
  }
  function removeNodes(ids, ask = true) {
    ids = ids.filter(N);
    if (!ids.length) return;
    const risky = ids.map(N).filter(n => (n.outputs || []).length);
    const go = () => {
      snap();
      const set = new Set(ids);
      ids.forEach(id => { delN.add(id); dirtyN.delete(id); });
      doc.edges.filter(e => set.has(e.from) || set.has(e.to)).forEach(e => { delE.add(e.id); dirtyE.delete(e.id); });
      doc.edges = doc.edges.filter(e => !set.has(e.from) && !set.has(e.to));
      doc.nodes = doc.nodes.filter(n => !set.has(n.id));
      sel.clear();
      schedSave(100); render();
      toast(`删了 ${ids.length} 个节点`, false, { label: '撤销', fn: undo });
    };
    if (ask && risky.length) {
      modal('删除带成片的节点？', `<p>要删的节点里有 ${risky.length} 个已经出过片：${risky.map(n => '「' + esc(n.title) + '」').join('、')}。</p>
        <p class="hint">成片文件和画廊记录<b>不会</b>删，只是画布上不再显示这个节点。可以撤销（⌘Z）。</p>`,
        [{ label: '取消', onClick: () => true }, { label: '删除', primary: true, onClick: () => { go(); return true; } }]);
      return;
    }
    go();
  }
  function duplicate(ids) {
    ids = ids.filter(N).filter(id => N(id).type !== 'group');
    if (!ids.length) return;
    snap();
    const map = {};
    ids.forEach(id => {
      const o = JSON.parse(JSON.stringify(stripNode(N(id))));
      const n = newNode({ ...o, id: undefined, title: o.title, x: o.x + 40, y: o.y + 40 });
      if (n.gen) { n.outputs = []; n.pick = 0; }
      map[id] = n.id;
    });
    doc.edges.filter(e => map[e.to]).forEach(e => connect(map[e.from] || e.from, map[e.to], e.role, true));
    sel = new Set(Object.values(map));
    render();
  }
  function groupSel() {
    const list = [...sel].map(N).filter(n => n && n.type !== 'group');
    if (!list.length) { const c = centerWorld(); addAt('group', c.x, c.y); return; }
    snap();
    const b = bbox(list);
    const g = newNode({ type: 'group', x: b.x1 - 30, y: b.y1 - 34, w: b.x2 - b.x1 + 60, h: b.y2 - b.y1 + 64 });
    selectOnly(g.id); render();
  }
  function autoLayout() {
    const list = (sel.size ? [...sel].map(N) : doc.nodes).filter(n => n && n.type !== 'group' && (sel.size || !groupOf(n)));
    if (list.length < 2) return toast(sel.size ? '至少选两个节点再整理' : '画布上不在编组里的节点太少，不用整理');
    snap();
    const ids = new Set(list.map(n => n.id));
    const depth = {};
    const dep = id => {
      if (depth[id] !== undefined) return depth[id];
      depth[id] = 0;
      const ups = doc.edges.filter(e => e.to === id && ids.has(e.from)).map(e => dep(e.from) + 1);
      return (depth[id] = ups.length ? Math.max(...ups) : 0);
    };
    list.forEach(n => dep(n.id));
    const b = bbox(list);
    const cols = {};
    list.forEach(n => (cols[depth[n.id]] = cols[depth[n.id]] || []).push(n));
    let x = b.x1;
    Object.keys(cols).sort((a, c) => a - c).forEach(k => {
      const col = cols[k].sort((a, c) => a.y - c.y);
      let y = b.y1 + HEAD;
      col.forEach(n => { n.x = Math.round(x); n.y = Math.round(y); y += n.h + HEAD + 44; });
      x += Math.max(...col.map(n => n.w)) + 140;
    });
    markN(list.map(n => n.id));
    render();
    toast('按连线从左到右排好了', false, { label: '撤销', fn: undo });
  }

  // 多选后的「布局」：宫格 / 一行 / 一列、六种对齐、等间距。
  // 选中的编组连同框里的节点一起挪；框里的节点要是也被选上了，算在编组里、不单独挪。
  // 每个单元按「卡片 + 上方标题」的外框算，排完标题不会压到上一行。
  const ARRANGE_CN = { grid: '排成宫格', row: '排成一行', col: '排成一列', left: '左对齐', hcenter: '水平居中', right: '右对齐',
                       top: '顶对齐', vcenter: '垂直居中', bottom: '底对齐', disth: '水平等间距', distv: '垂直等间距' };
  function arrangeUnits() {
    const list = [...sel].map(N).filter(Boolean);
    const groups = list.filter(n => n.type === 'group');
    const owned = new Map(groups.map(g => [g.id, inGroup(g)]));   // 先记下框里有谁，挪完再算就不准了
    const kidIds = new Set([...owned.values()].flat().map(c => c.id));
    return list.filter(n => !kidIds.has(n.id)).map(n => {
      const t = n.type === 'group' ? 30 : HEAD;
      return { n, kids: owned.get(n.id) || [], x: n.x, y: n.y - t, w: n.w, h: n.h + t };
    });
  }
  function readingOrder(us) {          // 先上后下、同一行从左到右
    const s = us.slice().sort((a, b) => (a.y + a.h / 2) - (b.y + b.h / 2));
    const rows = [];
    s.forEach(u => {
      const r = rows[rows.length - 1];
      if (r && (u.y + u.h / 2) - (r[0].y + r[0].h / 2) < r[0].h / 2) r.push(u); else rows.push([u]);
    });
    return rows.flatMap(r => r.sort((a, b) => a.x - b.x));
  }
  function arrange(kind) {
    const us = arrangeUnits();
    if (us.length < 2) return toast('至少选两个再排');
    if ((kind === 'disth' || kind === 'distv') && us.length < 3) return toast('等间距至少要选 3 个');
    const X1 = Math.min(...us.map(u => u.x)), Y1 = Math.min(...us.map(u => u.y));
    const X2 = Math.max(...us.map(u => u.x + u.w)), Y2 = Math.max(...us.map(u => u.y + u.h));
    const GX = 60, GY = 44;
    const to = new Map();
    const put = (u, x, y) => to.set(u, [x, y]);
    const byX = () => us.slice().sort((a, b) => a.x - b.x || a.y - b.y);
    const byY = () => us.slice().sort((a, b) => a.y - b.y || a.x - b.x);
    if (kind === 'left') us.forEach(u => put(u, X1, u.y));
    if (kind === 'hcenter') us.forEach(u => put(u, (X1 + X2) / 2 - u.w / 2, u.y));
    if (kind === 'right') us.forEach(u => put(u, X2 - u.w, u.y));
    if (kind === 'top') us.forEach(u => put(u, u.x, Y1));
    if (kind === 'vcenter') us.forEach(u => put(u, u.x, (Y1 + Y2) / 2 - u.h / 2));
    if (kind === 'bottom') us.forEach(u => put(u, u.x, Y2 - u.h));
    if (kind === 'row') { let p = X1; byX().forEach(u => { put(u, p, Y1); p += u.w + GX; }); }
    if (kind === 'col') { let p = Y1; byY().forEach(u => { put(u, X1, p); p += u.h + GY; }); }
    if (kind === 'disth' || kind === 'distv') {
      const H = kind === 'disth', s = H ? byX() : byY();
      const sum = s.reduce((t, u) => t + (H ? u.w : u.h), 0);
      const gap = Math.max(24, ((H ? X2 - X1 : Y2 - Y1) - sum) / (s.length - 1));   // 挤在一起的先撑开到 24
      let p = H ? X1 : Y1;
      s.forEach(u => { put(u, H ? p : u.x, H ? u.y : p); p += (H ? u.w : u.h) + gap; });
    }
    if (kind === 'grid') {
      const s = readingOrder(us), cols = Math.ceil(Math.sqrt(s.length));
      const cw = [], rh = [];
      s.forEach((u, i) => { const c = i % cols, r = Math.floor(i / cols); cw[c] = Math.max(cw[c] || 0, u.w); rh[r] = Math.max(rh[r] || 0, u.h); });
      const sumTo = (a, k) => a.slice(0, k).reduce((t, v) => t + v, 0);
      s.forEach((u, i) => { const c = i % cols, r = Math.floor(i / cols); put(u, X1 + sumTo(cw, c) + c * GX, Y1 + sumTo(rh, r) + r * GY); });
    }
    const moves = [...to].map(([u, [x, y]]) => [u, Math.round(x - u.x), Math.round(y - u.y)]).filter(([, dx, dy]) => dx || dy);
    if (!moves.length) return toast('已经是这样排的了');
    snap();
    const ids = [];
    moves.forEach(([u, dx, dy]) => [u.n, ...u.kids].forEach(m => { m.x += dx; m.y += dy; ids.push(m.id); }));
    markN(ids);
    render();
    toast(`${ARRANGE_CN[kind]}了`, false, { label: '撤销', fn: undo });
  }
  function arrangeItems() {
    const R = kind => () => arrange(kind);
    return [
      { hd: '排列' },
      { label: '智能布局', icon: 'layout', desc: '按连线从左到右', run: autoLayout },
      { label: '宫格排列', icon: 'grid', desc: '几行几列', run: R('grid') },
      { label: '水平排成一行', icon: 'row', run: R('row') },
      { label: '垂直排成一列', icon: 'col', run: R('col') },
      { hd: '对齐' },
      { row: [['alL', '左对齐', 'left'], ['alC', '水平居中', 'hcenter'], ['alR', '右对齐', 'right'],
              ['alT', '顶对齐', 'top'], ['alM', '垂直居中', 'vcenter'], ['alB', '底对齐', 'bottom']]
          .map(([icon, label, k]) => ({ icon, label, run: R(k) })) },
      { hd: '等间距（选 3 个以上）' },
      { row: [{ icon: 'disH', label: '水平等间距', run: R('disth') }, { icon: 'disV', label: '垂直等间距', run: R('distv') }] },
    ];
  }

  // ───────── 全屏 ─────────
  // 请求的是整页全屏（不是画布那个 div），弹窗、提示、放大看都还在；配合 body.cv-full 把画布铺满、盖住顶栏。
  // 嵌在别的页面里（iframe 带 allow="fullscreen"）也能全屏；浏览器不让全屏时退一步，只铺满当前窗口。
  const fsEl = () => document.fullscreenElement || document.webkitFullscreenElement || null;
  function setFull(on) {
    if (!on) {
      const was = fullMode;
      fullMode = '';
      document.body.classList.remove('cv-full');
      if (was === 'native' && fsEl()) { try { const p = (document.exitFullscreen || document.webkitExitFullscreen).call(document); if (p && p.catch) p.catch(() => {}); } catch (e) { } }
      return afterFull();
    }
    fullMode = 'css';
    document.body.classList.add('cv-full');
    afterFull();
    const de = document.documentElement;
    const req = de.requestFullscreen || de.webkitRequestFullscreen;
    if (!req || fsEl()) return;
    try {
      const p = req.call(de);
      if (p && p.then) p.then(() => { if (fullMode) { fullMode = 'native'; afterFull(); } }, () => {});
      else fullMode = 'native';
    } catch (e) { }
  }
  function afterFull() {
    const b = root && root.querySelector('[data-act="full"]');
    if (b) {
      b.classList.toggle('on', !!fullMode);
      b.innerHTML = fullMode ? `${I.unfull}<span>退出全屏</span>` : `${I.full}<span>全屏</span>`;
      b.title = fullMode ? '退出全屏（Shift + F / Esc）' : '全屏（Shift + F）';
    }
    requestAnimationFrame(() => { if (shown) { placeOverlay(); drawMap(); } });
  }
  const onFsChange = () => { if (!fsEl() && fullMode === 'native') setFull(false); };
  document.addEventListener('fullscreenchange', onFsChange);
  document.addEventListener('webkitfullscreenchange', onFsChange);

  // ───────── 上传 ─────────
  function pickFiles(accept, multiple = true) {
    return new Promise(res => {
      const inp = document.createElement('input');
      inp.type = 'file'; inp.accept = accept; inp.multiple = multiple;
      inp.onchange = () => res([...inp.files]);
      inp.click();
    });
  }
  const kindOfFile = f => /^image\//.test(f.type) ? 'image' : /^audio\//.test(f.type) ? 'audio' : /^video\//.test(f.type) ? 'video'
    : (/\.(png|jpe?g|webp|bmp|gif)$/i.test(f.name) ? 'image' : /\.(wav|mp3|m4a|flac|aac|ogg|opus)$/i.test(f.name) ? 'audio'
      : /\.(mp4|mov|mkv|webm|avi|m4v)$/i.test(f.name) ? 'video' : '');
  function mediaMeta(kind, url) {
    return new Promise(res => {
      if (kind === 'image') { const im = new Image(); im.onload = () => res({ w: im.naturalWidth, h: im.naturalHeight }); im.onerror = () => res({}); im.src = url; return; }
      const m = document.createElement(kind === 'audio' ? 'audio' : 'video');
      m.preload = 'metadata';
      m.onloadedmetadata = () => res({ w: m.videoWidth || 0, h: m.videoHeight || 0, dur: Math.round((m.duration || 0) * 10) / 10 });
      m.onerror = () => res({});
      m.src = url;
      setTimeout(() => res({}), 6000);
    });
  }
  async function uploadOne(f) {
    const kind = kindOfFile(f);
    if (!kind) throw new Error(`不认识的格式：${f.name}`);
    const r = await fetch(`/api/upload?filename=${encodeURIComponent(f.name)}&kind=${kind}`, { method: 'POST', body: f });
    const j = await r.json().catch(() => ({ error: 'HTTP ' + r.status }));
    if (!r.ok || j.error) throw new Error(j.error || 'HTTP ' + r.status);
    const meta = await mediaMeta(kind, j.preview);
    return { kind, note: j.note, file: { name: j.name, preview: j.preview, local: j.local, ...meta } };
  }
  function sizeFor(kind, meta) {
    if (kind === 'image' && meta.w && meta.h) { const w = 240; return { w, h: clamp(Math.round(w * meta.h / meta.w), 110, 430) }; }
    if (kind === 'video' && meta.w && meta.h) { const s = Math.sqrt(52000 / (meta.w * meta.h)); return { w: Math.round(meta.w * s), h: Math.round(meta.h * s) }; }
    return { w: DEF_W[kind], h: DEF_H[kind] };
  }
  async function uploadFiles(files, at, connectTo) {
    files = [...files].filter(f => kindOfFile(f));
    if (!files.length) return [];
    toast(`上传中：${files.length} 个文件 …`);
    snap();
    const made = [];
    let { x, y } = at || centerWorld();
    for (const f of files) {
      try {
        const u = await uploadOne(f);
        const sz = sizeFor(u.kind, u.file);
        const p = freeSpot(x - sz.w / 2, y - sz.h / 2, sz.w, sz.h);
        const n = newNode({ type: u.kind, title: f.name.replace(/\.[^.]+$/, ''), file: u.file, x: p.x, y: p.y, ...sz });
        made.push(n);
        if (connectTo) connect(n.id, connectTo, null, true);
        if (u.note) toast(u.note);
      } catch (e) { toast(`${f.name} 上传失败：${e.message}`, true); }
    }
    if (made.length) { sel = new Set(made.map(n => n.id)); render(); toast(`已加入 ${made.length} 个素材`); }
    return made;
  }
  async function replaceFile(n) {
    const acc = { image: 'image/*', audio: 'audio/*', video: 'video/*' }[n.type];
    const [f] = await pickFiles(acc, false);
    if (!f) return;
    try {
      const u = await uploadOne(f);
      if (u.kind !== n.type) return toast(`要换成${TYPE_CN[n.type]}文件`, true);
      snap();
      n.file = u.file;
      Object.assign(n, sizeFor(u.kind, u.file));
      markN(n.id); render(); toast('已替换');
    } catch (e) { toast('替换失败：' + e.message, true); }
  }

  // ───────── 出片 ─────────
  async function runNodes(ids) {
    ids = ids.filter(id => { const n = N(id); return n && (isGen(n) || n.type === 'timeline'); });
    if (!ids.length) return toast('选中的节点里没有视频生成节点或时间线', true);
    await flushSave();
    const bad = ids.map(N).filter(n => isGen(n) && (review[n.id] || {}).problems && review[n.id].problems.length);
    if (bad.length) {
      return modal('还不能出片', bad.map(n => `<p><b>${esc(n.title)}</b></p><ul style="margin:0 0 10px 18px;padding:0">${
        review[n.id].problems.map(p => `<li>${esc(p)}</li>`).join('')}</ul>`).join(''),
        [{ label: '知道了', primary: true, onClick: () => { selectOnly(bad[0].id); render(); return true; } }]);
    }
    try {
      const r = await api('/api/canvas', { action: 'run', node_ids: ids });
      const ops = (r.data || {}).ops || [];
      const fresh = ops.filter(o => !o.duplicate);
      toast(fresh.length ? `已排队 ${fresh.length} 条` + (queue.busy || fresh.length > 1 ? '，一次跑一条' : '，开始生成') : '这几条已经在队列里了');
      queue = r.queue || queue;
      await load(true);
      poll();
    } catch (e) { toast(e.message, true); }
  }
  async function cancelNodes(ids) {
    try { await api('/api/canvas', { action: 'cancel', node_ids: ids }); toast('已取消'); load(true); }
    catch (e) { toast(e.message, true); }
  }
  async function aiWrite(n, btn) {
    await flushSave();
    if (btn) { btn.disabled = true; btn.dataset.l = btn.innerHTML; btn.innerHTML = I.ai + '写提示词中…'; }
    try {
      const r = await api('/api/canvas', { action: 'ai_prompt', node_id: n.id, idea: n.note || '' });
      snap();
      n.gen.prompt = r.data.prompt;
      markN(n.id);
      panelFor = ''; render();
      toast('写好了，看一眼再生成');
    } catch (e) {
      toast('AI 写提示词失败：' + e.message, true);
    } finally { if (btn) { btn.disabled = false; btn.innerHTML = btn.dataset.l; } }
  }
  async function lastFrame(n) {
    await flushSave();
    try {
      const r = await api('/api/canvas', { action: 'lastframe', node_id: n.id });
      await load(true);
      selectOnly(r.data.node.id); render();
      toast(r.data.warn || '已抽出尾帧，连到下一条视频节点就能续接');
    } catch (e) { toast(e.message, true); }
  }
  function downloadNode(n) {
    const o = n.type === 'timeline' ? (n.result || {}) : picked(n);
    if (n.file && !n.gen) { const a = document.createElement('a'); a.href = n.file.preview; a.download = n.title; a.click(); return; }
    if (!o || !o.file) return toast('还没有可下载的成片', true);
    const a = document.createElement('a'); a.href = outURL(o.file); a.download = o.file; a.click();
  }

  // ───────── 渲染：节点 ─────────
  function statusOf(n) {
    const st = (n.run || {}).state;
    if (st === 'queued') return { t: '排队中', c: 'run' };
    if (st === 'running') return { t: n.type === 'timeline' ? '拼接中' : '生成中', c: 'run' };
    if (st === 'failed' || st === 'interrupted') return { t: st === 'failed' ? '失败' : '中断', c: 'bad' };
    if (isGen(n)) {
      const k = (n.outputs || []).length;
      if (k) return { t: k > 1 ? `${(n.pick || 0) + 1}/${k} 版` : '已出片', c: '' };
      const rv = review[n.id];
      return rv && rv.problems && rv.problems.length ? { t: '待补全', c: '' } : { t: '待生成', c: '' };
    }
    if (n.type === 'timeline' && n.result) return { t: '已拼好', c: '' };
    return null;
  }
  function headHTML(n) {
    const s = statusOf(n);
    const flash = flashUntil.get(n.id) > Date.now();
    return `<div class="cvn-head">${I[n.type === 'video' && !n.gen ? 'video' : n.type]}<span class="t">${esc(n.title)}</span><span class="sp"></span>`
      + (s ? `<span class="st ${s.c}">${esc(s.t)}</span>` : '') + (flash || (n.by && n.by !== 'user' && n.by !== 'system') ? `<span class="ai" title="AI 改过">AI</span>` : '') + `</div>`;
  }
  function waveHTML(id) {
    let h = 0; for (const c of id) h = (h * 31 + c.charCodeAt(0)) >>> 0;
    let s = '';
    for (let i = 0; i < 34; i++) { h = (h * 1103515245 + 12345) >>> 0; s += `<i style="height:${18 + (h % 82)}%"></i>`; }
    return s;
  }
  function bodyHTML(n) {
    const f = n.file || {};
    if (n.type === 'image')
      return f.preview ? `<img src="${esc(f.preview)}" alt="" draggable="false">` : `<div class="cvv-empty">${I.image}<span>还没有图片</span></div>`;
    if (n.type === 'audio')
      return `<div class="cva"><button class="ap" title="试听">${I.play}</button><div class="wave">${waveHTML(n.id)}</div><span class="dur">${f.dur ? fmtS(f.dur) : ''}</span></div>`;
    if (n.type === 'text')
      return `<div class="cvt ${(n.text || '').trim() ? '' : 'ph'}">${esc((n.text || '').trim() || '双击写字：剧本、便签，或连到视频节点当提示词片段（全片底噪锚句、人物定义）')}</div>`;
    if (n.type === 'timeline') return timelineHTML(n);
    if (n.type === 'video' && !n.gen)
      return f.preview ? `<video src="${esc(f.preview)}#t=0.1" muted loop playsinline preload="metadata"></video><div class="cvv-play">${I.play}</div>`
        : `<div class="cvv-empty">${I.video}<span>还没有视频</span></div>`;
    // 生成节点
    const pk = picked(n), st = (n.run || {}).state, rv = review[n.id] || {};
    const mode = effMode(n);
    let h = '';
    if (pk) {
      h += `<video src="${esc(outURL(pk.file))}#t=0.1" muted loop playsinline preload="metadata"></video><div class="cvv-play">${I.play}</div>`;
      h += `<div class="cvv-badge">${(n.outputs || []).length > 1 ? `<button class="takes" title="换一版">${(n.pick || 0) + 1}/${n.outputs.length} ▾</button>` : ''}</div>`;
      h += `<div class="cvv-foot"><span>${esc(MODE_CN[mode])}</span><span>${pk.seconds ? (+pk.seconds).toFixed(pk.seconds % 1 ? 1 : 0) + 's' : ''}</span></div>`;
    } else {
      const probs = (rv.problems || []).length;
      h += `<div class="cvv-empty">${I.video}<b>${esc(MODE_CN[mode])} · ${n.gen.seconds}s · ${esc(n.gen.aspect)}</b>`
        + (st === 'failed' || st === 'interrupted' ? `<span class="bad">${esc(((n.run || {}).error || '').slice(0, 70))}</span>`
          : probs && !st ? `<span>还差 ${probs} 项（选中看提示词面板）</span>` : !st ? `<span>${fmtEta(rv.eta)} · ${n.gen.prompt.trim() ? '选中后点「生成」' : '选中后写提示词'}</span>` : '')
        + `</div>`;
    }
    if (st === 'queued' || st === 'running') h += `<div class="cvv-prog ${st === 'queued' ? 'wait' : ''}"><span class="tx"></span><div class="bar"><i></i></div></div>`;
    return h;
  }
  function timelineHTML(n) {
    const ins = inputs(n.id);
    if (!ins.length) return `<div class="cvl"><div class="cvl-empty">把视频节点的右侧连线口拖到这里，按顺序排成一条片子，再点「拼成片」。</div></div>`;
    let total = 0, ready = 0;
    const rows = ins.map(({ e, src }, i) => {
      const pk = isGen(src) ? picked(src) : (src.file ? { seconds: src.file.dur } : null);
      const s = pk ? +(pk.seconds || (isGen(src) ? src.gen.seconds : 0)) : (isGen(src) ? +src.gen.seconds : 0);
      total += s; if (pk) ready++;
      return `<div class="cvl-row" data-e="${e.id}"><span class="i">${i + 1}</span><span class="t">${esc(src.title)}</span>
        <span class="s ${pk ? '' : 'miss'}">${pk ? (s ? s.toFixed(1) + 's' : '✓') : '未出片 · ' + s + 's'}</span>
        <span class="mv"><button data-mv="-1" title="往前">▲</button><button data-mv="1" title="往后">▼</button></span></div>`;
    }).join('');
    const res = n.result;
    return `<div class="cvl"><div class="cvl-list">${rows}</div><div class="cvl-foot"><span>共 <b>${ins.length}</b> 段 · ${ready < ins.length ? '约 ' : ''}<b>${total.toFixed(1)}</b> 秒${ready < ins.length ? ` · 出好 ${ready} 段` : ''}</span><span class="spacer"></span>`
      + (res ? `<a class="link" href="${esc(outURL(res.file))}" target="_blank">看成片</a>` : '') + `</div></div>`;
  }
  function renderKey(n) {
    const rv = review[n.id] || {};
    const pk = picked(n);
    const extra = n.type === 'timeline' ? inputs(n.id).map(x => x.e.id + (picked(x.src) || {}).file).join() : '';
    return JSON.stringify([n.title, n.type, n.file, n.text, n.gen && [n.gen.mode, n.gen.seconds, n.gen.aspect], pk && pk.file,
      (n.outputs || []).length, n.pick, (n.run || {}).state, (n.run || {}).error, n.result && n.result.file, rv.mode, rv.eta,
      (rv.problems || []).length, n.by, flashUntil.get(n.id) > Date.now(), extra, n.color]);
  }
  function ensureEl(n) {
    let el = els.get(n.id);
    if (!el) {
      el = document.createElement('div');
      el.dataset.id = n.id;
      els.set(n.id, el);
      (n.type === 'group' ? gLayer : nLayer).appendChild(el);
    }
    return el;
  }
  function renderNode(n) {
    const el = ensureEl(n);
    if (n.type === 'group') {
      el.className = 'cvg' + (sel.has(n.id) ? ' sel' : '');
      el.dataset.c = n.color || 'teal';
      const key = JSON.stringify([n.title, n.color]);
      if (el._key !== key) {
        el.innerHTML = `<div class="cvg-bg"></div><div class="cvg-tag">${I.group}<span class="t">${esc(n.title)}</span></div><div class="cvg-rs"></div>`;
        el._key = key;
      }
      el.querySelector('.cvg-tag').style.transform = `scale(${clamp(1 / view.z, 1, 6)})`;
    } else {
      const flash = flashUntil.get(n.id) > Date.now();
      el.className = `cvn cvn-${n.type}` + (sel.has(n.id) ? ' sel' : '') + (flash ? ' flash' : '');
      const key = renderKey(n);
      if (el._key !== key && editingText !== n.id) {
        const inPort = isGen(n) || n.type === 'timeline';
        const outPort = n.type !== 'timeline';
        el.innerHTML = headHTML(n) + `<div class="cvn-body ${n.type === 'image' ? 'contain' : ''}">${bodyHTML(n)}</div>`
          + (inPort ? `<div class="cvn-port in ${inputs(n.id).length ? 'has' : ''}" title="输入"></div>` : '')
          + (outPort ? `<div class="cvn-port out" title="拖出去连到视频节点 / 时间线；点一下新建下游节点"></div>` : '')
          + (['text', 'timeline', 'image', 'video'].includes(n.type) ? '<div class="cvn-rs"></div>' : '');
        el._key = key;
        bindNodeMedia(el, n);
      }
    }
    place(n);
  }
  function place(n) {
    const el = els.get(n.id);
    if (!el) return;
    el.style.left = n.x + 'px'; el.style.top = n.y + 'px'; el.style.width = n.w + 'px';
    if (n.type === 'group') el.style.height = n.h + 'px';
    else { const b = el.querySelector('.cvn-body'); if (b) b.style.height = n.h + 'px'; }
  }
  function bindNodeMedia(el, n) {
    const v = el.querySelector('.cvn-body > video');
    if (v) {
      el.onmouseenter = () => { v.play().catch(() => { }); };
      el.onmouseleave = () => { v.pause(); try { v.currentTime = 0.1; } catch (e) { } };
    }
    const ap = el.querySelector('.ap');
    if (ap) ap.onclick = ev => { ev.stopPropagation(); toggleAudio(n, el); };
    const tk = el.querySelector('.takes');
    if (tk) tk.onclick = ev => { ev.stopPropagation(); takesMenu(n, tk); };
    el.querySelectorAll('.cvl-row [data-mv]').forEach(b => b.onclick = ev => {
      ev.stopPropagation();
      moveClip(n, b.closest('.cvl-row').dataset.e, +b.dataset.mv);
    });
  }
  let audioEl = null, audioFor = '';
  function toggleAudio(n, el) {
    if (audioEl && audioFor === n.id) { audioEl.pause(); audioEl = null; audioFor = ''; el.querySelector('.ap').innerHTML = I.play; return; }
    if (audioEl) {
      audioEl.pause();
      const prev = els.get(audioFor);
      if (prev) {
        prev.querySelectorAll('.wave i').forEach(b => b.classList.remove('on'));
        const pb = prev.querySelector('.ap'); if (pb) pb.innerHTML = I.play;
      }
      audioEl = null; audioFor = '';
    }
    const src = (n.file || {}).preview;
    if (!src) return toast('还没有音频');
    audioEl = document.createElement('audio');
    audioEl.src = src;
    audioFor = n.id;
    const bars = [...el.querySelectorAll('.wave i')];
    audioEl.ontimeupdate = () => { const k = Math.round(bars.length * audioEl.currentTime / (audioEl.duration || 1)); bars.forEach((b, i) => b.classList.toggle('on', i < k)); };
    audioEl.onended = () => { bars.forEach(b => b.classList.remove('on')); el.querySelector('.ap').innerHTML = I.play; audioEl = null; audioFor = ''; };
    audioEl.play().catch(() => { el.querySelector('.ap').innerHTML = I.play; audioEl = null; audioFor = ''; toast('音频播放失败'); });
    el.querySelector('.ap').innerHTML = I.stop;
  }
  function moveClip(tl, eid, dir) {
    const mine = doc.edges.filter(e => e.to === tl.id);
    const i = mine.findIndex(e => e.id === eid), j = i + dir;
    if (i < 0 || j < 0 || j >= mine.length) return;
    snap();
    const a = doc.edges.indexOf(mine[i]), b = doc.edges.indexOf(mine[j]);
    [doc.edges[a], doc.edges[b]] = [doc.edges[b], doc.edges[a]];
    orderDirty = true; markN(tl.id);
    render();
  }
  function takesMenu(n, anchor) {
    menu(anchor, (n.outputs || []).map((o, i) => ({
      label: `第 ${i + 1} 版`, desc: `${o.seed ? 'seed ' + String(o.seed).slice(-6) : ''} ${(o.at || '').slice(5, 16)}`,
      on: i === (n.pick || 0), run: () => { snap(); n.pick = i; markN(n.id); render(); },
    })));
  }
  function paintLive() {
    const L = queue.live;
    doc.nodes.forEach(n => {
      const el = els.get(n.id);
      const pr = el && el.querySelector('.cvv-prog');
      if (!pr) return;
      const st = (n.run || {}).state;
      const tx = pr.querySelector('.tx'), bar = pr.querySelector('.bar i');
      if (L && L.node === n.id && st === 'running') {
        pr.classList.remove('wait');
        const pct = L.max_step ? Math.min(100, L.step / L.max_step * 100) : 6;
        tx.textContent = `${L.stage || '生成中'}${L.max_step ? ` · ${L.step}/${L.max_step} 步` : ''} · ${fmtS(L.elapsed)}${L.eta ? ' / 约 ' + fmtS(L.eta) : ''}`;
        bar.style.width = pct + '%';
      } else if (st === 'queued') {
        pr.classList.add('wait');
        const k = (queue.queue || []).findIndex(r => r.node === n.id);
        tx.textContent = (k > 0 ? `排队第 ${k + 1}` : '排队中') + (queue.waiting ? ` · ${queue.waiting}` : '');
      } else if (st === 'running') {
        pr.classList.add('wait'); tx.textContent = '准备中…';
      }
    });
    renderTop();
  }

  // ───────── 渲染：连线 ─────────
  function portPos(n, side) { return side === 'out' ? { x: n.x + n.w, y: n.y + n.h / 2 } : { x: n.x, y: n.y + n.h / 2 }; }
  function curve(a, b) {
    const dx = Math.max(60, Math.abs(b.x - a.x) * 0.5);
    return `M${a.x},${a.y} C${a.x + dx},${a.y} ${b.x - dx},${b.y} ${b.x},${b.y}`;
  }
  function renderEdges() {
    const hot = new Set(sel);
    let h = '';
    doc.edges.forEach(e => {
      const a = N(e.from), b = N(e.to);
      if (!a || !b) return;
      const d = curve(portPos(a, 'out'), portPos(b, 'in'));
      const cls = `ln r-${e.role}` + (selEdge === e.id ? ' sel' : (hot.has(e.from) || hot.has(e.to)) ? ' hot' : '');
      h += `<path class="hit" data-e="${e.id}" d="${d}"/><path class="${cls}" d="${d}"/>`;
    });
    if (link) h += `<path class="ln tmp" d="${curve(portPos(N(link.from), 'out'), link.to)}"/>`;
    svg.innerHTML = h;
  }

  // ───────── 渲染：总入口 ─────────
  function render() {
    if (!root) return;
    const ids = new Set(doc.nodes.map(n => n.id));
    for (const [id, el] of els) if (!ids.has(id)) { el.remove(); els.delete(id); }
    doc.nodes.forEach(renderNode);
    // 编组按面积从大到小叠，小的在上面才点得到
    [...gLayer.children].sort((a, b) => { const A = N(a.dataset.id), B = N(b.dataset.id); return (B.w * B.h) - (A.w * A.h); }).forEach(el => gLayer.appendChild(el));
    renderEdges();
    paintLive();
    renderEmpty();
    renderTop();
    placeOverlay(true);
    drawMap();
    if (aiOpen && aiTab === 'feed') renderAI();
  }
  function renderTop() {
    if (!root) return;
    setSave(saveState);
    const q = root.querySelector('.cv-topr .cv-q');
    const cur = queue.current, L = queue.live, n = (queue.queue || []).length;
    q.className = 'cv-q' + (cur ? ' run' : '');
    q.innerHTML = cur
      ? `<i class="dot"></i>${esc(cur.title)} · ${L && L.max_step ? `${L.step}/${L.max_step} 步` : (L ? esc(L.stage) : '')}${n ? ` · 后面还有 ${n} 条` : ''}`
      : n ? `<i class="dot"></i>排队 ${n} 条${queue.waiting ? ' · ' + esc(queue.waiting) : ''}` : `<i class="dot"></i>队列空闲`;
    const todo = doc.nodes.filter(x => isGen(x) && !(x.outputs || []).length && !((review[x.id] || {}).problems || []).length
      && !['queued', 'running'].includes((x.run || {}).state));
    const b = root.querySelector('[data-act="runall"]');
    b.disabled = !todo.length;
    b.querySelector('span').textContent = todo.length ? `全部出片 ${todo.length}` : '全部出片';
    root.querySelector('[data-act="stopall"]').hidden = !(cur || n);
    root.querySelector('.cv-top .nm').textContent = PROJECT || '画布';
  }
  function renderEmpty() {
    const e = root.querySelector('.cv-empty');
    e.hidden = !!doc.nodes.length;
  }

  // ───────── 浮层：工具条 / 提示词面板 / 连线标签 ─────────
  function selectOnly(id) { sel = new Set(id ? [id] : []); selEdge = null; }
  function single() { return sel.size === 1 ? N([...sel][0]) : null; }

  function barItems(n) {
    const B = (act, icon, label, cls = '', short) => `<button class="cv-ib ${cls}" data-b="${act}" title="${esc(label)}">${I[icon]}${(short || label).length <= 6 ? `<span>${esc(short || label)}</span>` : ''}</button>`;
    if (!n) {   // 多选
      const list = [...sel].map(N).filter(Boolean);
      const gens = list.filter(x => isGen(x) || x.type === 'timeline');
      const assets = list.filter(x => ['image', 'audio', 'text'].includes(x.type) || (x.type === 'video'));
      return `<span class="cv-q cv-cnt">已选 ${list.length}</span>`
        + (assets.length ? B('newvid', 'video', '用所选生成视频') : '')
        + (gens.length ? B('runsel', 'play', `出片 ${gens.length}`) : '')
        + B('group', 'group', '编组')
        + `<button class="cv-ib" data-b="arrange" title="布局：宫格 / 一行 / 一列、对齐、等间距">${I.layout}<span>布局</span>${I.chevron.replace('<svg', '<svg class="chev"')}</button>`
        + B('dup', 'copy', '复制') + B('del', 'trash', '删除', 'danger');
    }
    const st = (n.run || {}).state;
    const busy = st === 'queued' || st === 'running';
    if (isGen(n)) return (busy ? B('cancel', 'stop', '停止') : B('run', 'play', (n.outputs || []).length ? '再抽一版' : '生成', 'pri'))
      + B('ai', 'ai', 'AI 写提示词', '', 'AI 写') + '<i class="cv-sep"></i>'
      + B('zoom', 'expand', '放大看') + B('frame', 'frame', '抽尾帧') + B('dl', 'download', '下载')
      + '<i class="cv-sep"></i>' + B('dup', 'copy', '复制') + B('del', 'trash', '删除', 'danger');
    if (n.type === 'timeline') return (busy ? B('cancel', 'stop', '停止') : B('run', 'play', '拼成片', 'pri'))
      + (n.result && n.result.file ? B('zoom', 'expand', '看成片') : '')
      + B('dl', 'download', '下载成片') + B('del', 'trash', '删除', 'danger');
    if (n.type === 'group') return Object.entries(GROUP_COLORS).map(([k, c]) =>
      `<button class="sw" data-b="color" data-c="${k}" style="background:${c};${n.color === k ? 'outline:2px solid var(--text);outline-offset:1px' : ''}" title="换颜色"></button>`).join('')
      + '<i class="cv-sep"></i>' + B('rename', 'edit', '改名') + B('ungroup', 'ungroup', '解散') + B('del', 'trash', '连同节点删', 'danger');
    if (n.type === 'text') return B('edit', 'edit', '编辑') + B('newvid', 'video', '连到新视频') + B('dup', 'copy', '复制') + B('del', 'trash', '删除', 'danger');
    return B('newvid', 'video', '用它生成视频') + B('zoom', 'expand', '放大看') + B('replace', 'swap', '替换')
      + B('dl', 'download', '下载') + B('dup', 'copy', '复制') + B('del', 'trash', '删除', 'danger');
  }
  function onBar(act, n, btn) {
    const ids = [...sel];
    if (act === 'run') return runNodes([n.id]);
    if (act === 'runsel') return runNodes(ids);
    if (act === 'cancel') return cancelNodes([n.id]);
    if (act === 'ai') return aiWrite(n, btn);
    if (act === 'zoom') return zoomNode(n);
    if (act === 'frame') return lastFrame(n);
    if (act === 'dl') return downloadNode(n);
    if (act === 'dup') return duplicate(ids);
    if (act === 'del') {
      if (n && n.type === 'group') return removeNodes([n.id, ...inGroup(n).map(x => x.id)]);
      return removeNodes(ids);
    }
    if (act === 'group') return groupSel();
    if (act === 'layout') return autoLayout();
    if (act === 'arrange') return menu(btn, arrangeItems());
    if (act === 'replace') return replaceFile(n);
    if (act === 'edit') return editText(n);
    if (act === 'rename') return renameNode(n);
    if (act === 'color') { snap(); n.color = btn.dataset.c; markN(n.id); return render(); }
    if (act === 'ungroup') { snap(); delN.add(n.id); doc.nodes = doc.nodes.filter(x => x.id !== n.id); sel.clear(); schedSave(100); return render(); }
    if (act === 'newvid') return newVideoFrom(n ? [n.id] : ids);
  }
  function newVideoFrom(ids) {
    const srcs = ids.map(N).filter(x => x && x.type !== 'group' && x.type !== 'timeline');
    if (!srcs.length) return;
    snap();
    const b = bbox(srcs);
    const aspect = (srcs.find(s => s.file && s.file.w) || {}).file;
    const asp = aspect && aspect.w && aspect.h ? (aspect.h > aspect.w * 1.2 ? '9:16' : aspect.w > aspect.h * 1.2 ? '16:9' : '1:1') : '16:9';
    const sz = genSize(asp);
    const p = freeSpot(b.x2 + 140, (b.y1 + b.y2) / 2 - sz.h / 2, sz.w, sz.h);
    const n = newNode({ type: 'video', x: p.x, y: p.y, gen: { aspect: asp } });
    srcs.forEach(s => connect(s.id, n.id, null, true));
    const refs = srcs.filter(s => ['image', 'video', 'audio'].includes(s.type));
    if (refs.length) n.gen.prompt = refs.map(s => `@[${s.title}]`).join(' ') + ' ';
    selectOnly(n.id); render();
    setTimeout(() => { const t = overlay.querySelector('.cv-panel textarea'); if (t) { t.focus(); t.setSelectionRange(t.value.length, t.value.length); } }, 60);
  }
  function zoomNode(n) {
    if (n.type === 'timeline') {
      const res = n.result;
      if (!res || !res.file) return toast('还没拼成片');
      return openZoom({ kind: 'video', src: outURL(res.file), title: n.title,
        meta: `${res.file}${res.seconds ? ' · ' + fmtS(res.seconds) : ''}` });
    }
    const pk = isGen(n) ? picked(n) : null;
    if (isGen(n) && !pk) return toast('还没出片');
    if (n.type === 'text') return editText(n);
    const src = pk ? outURL(pk.file) : (n.file || {}).preview;
    if (!src) return toast('还没有素材');
    openZoom({ kind: isGen(n) || n.type === 'video' ? 'video' : n.type, src, title: n.title,
      meta: pk ? `${pk.file} · seed ${pk.seed || '—'} · ${pk.secs ? fmtS(pk.secs) + '出片' : ''}` : (n.note || '') });
  }
  function renameNode(n) {
    modal('改名', `<input id="cvRename" value="${esc(n.title)}" maxlength="60">`, [
      { label: '取消', onClick: () => true },
      { label: '好', primary: true, onClick: () => {
        const v = $('cvRename').value.trim();
        if (v && v !== n.title) { snap(); const old = n.title; n.title = uniqueTitle(v, n.id); renameRefs(old, n.title); markN(n.id); render(); }
        return true;
      } }]);
  }
  function renameRefs(oldT, newT) {   // 改名后把下游提示词里的 @[旧名] 一起改掉
    doc.edges.filter(e => N(e.from) && N(e.from).title === newT).forEach(e => {
      const d = N(e.to);
      if (isGen(d) && d.gen.prompt.includes(`@[${oldT}]`)) { d.gen.prompt = d.gen.prompt.split(`@[${oldT}]`).join(`@[${newT}]`); markN(d.id); }
    });
  }
  function editText(n) {
    const el = els.get(n.id);
    const body = el && el.querySelector('.cvn-body');
    if (!body) return;
    editingText = n.id;
    body.innerHTML = `<textarea class="cvt-edit" spellcheck="false" placeholder="写点什么…">${esc(n.text || '')}</textarea>`;
    const ta = body.querySelector('textarea');
    ta.focus(); ta.setSelectionRange(ta.value.length, ta.value.length);
    let snapped = false;
    ta.oninput = () => { if (!snapped) { snap(); snapped = true; } n.text = ta.value; markN(n.id); };
    ta.onkeydown = ev => { ev.stopPropagation(); if (ev.key === 'Escape') ta.blur(); };
    ta.onpointerdown = ev => ev.stopPropagation();
    ta.onwheel = ev => ev.stopPropagation();
    ta.onblur = () => { editingText = ''; els.get(n.id)._key = ''; render(); };
  }

  function placeOverlay(rebuild) {
    if (!overlay) return;
    const n = single();
    const r = vp.getBoundingClientRect();
    // 浮动工具条
    let bar = overlay.querySelector('.cv-bar');
    if (!sel.size || dragging) { if (bar) bar.remove(); bar = null; }
    else {
      if (!bar) { bar = document.createElement('div'); bar.className = 'cv-float cv-bar'; overlay.appendChild(bar); rebuild = true; }
      const key = [...sel].join() + '|' + (n ? JSON.stringify([(n.run || {}).state, (n.outputs || []).length, n.color]) : '');
      if (rebuild || bar._key !== key) {
        bar.innerHTML = barItems(n);
        bar._key = key;
        bar.querySelectorAll('[data-b]').forEach(b => b.onclick = ev => { ev.stopPropagation(); onBar(b.dataset.b, n, b); });
      }
      const b = bbox([...sel].map(N).filter(Boolean));
      const top = toScreen((b.x1 + b.x2) / 2, b.y1);
      bar.style.left = clamp(top.x, bar.offsetWidth / 2 + 8, r.width - bar.offsetWidth / 2 - 8) + 'px';
      bar.style.top = Math.max(bar.offsetHeight + 8, top.y - 8 - (n && n.type === 'group' ? 30 : 0)) + 'px';
    }
    // 提示词面板
    let pn = overlay.querySelector('.cv-panel');
    if (!n || !isGen(n) || dragging) { if (pn) pn.remove(); panelFor = ''; }
    else {
      if (!pn || panelFor !== n.id) { if (pn) pn.remove(); pn = buildPanel(n); overlay.appendChild(pn); panelFor = n.id; }
      else if (rebuild) refreshPanel(pn, n);
      const s = toScreen(n.x + n.w / 2, n.y + n.h);
      const ph = pn.offsetHeight, pw = pn.offsetWidth;
      if (s.y + 14 + ph < r.height - 8 || s.y < r.height * 0.55) {
        pn.style.transform = 'translateX(-50%)';
        pn.style.left = clamp(s.x, pw / 2 + 8, r.width - pw / 2 - 8) + 'px';
        pn.style.top = Math.min(s.y + 14, r.height - ph - 8) + 'px';
      } else {                          // 底下放不下：放到节点右边
        const rt = toScreen(n.x + n.w, n.y);
        pn.style.transform = 'none';
        pn.style.left = clamp(rt.x + 16, 8, r.width - pw - 8) + 'px';
        pn.style.top = clamp(rt.y, 60, r.height - ph - 8) + 'px';
      }
    }
    // 连线角色标签：只给选中节点的连线
    overlay.querySelectorAll('.cv-chip').forEach(c => c.remove());
    if (n && view.z > 0.22 && !dragging) {
      doc.edges.filter(e => e.to === n.id || e.from === n.id).forEach(e => {
        const a = N(e.from), b = N(e.to);
        if (!a || !b || b.type === 'timeline') return;
        const p1 = portPos(a, 'out'), p2 = portPos(b, 'in');
        const m = toScreen((p1.x + p2.x) / 2, (p1.y + p2.y) / 2);
        const c = document.createElement('div');
        c.className = 'cv-chip';
        c.style.left = m.x + 'px'; c.style.top = m.y + 'px';
        c.innerHTML = `<span title="${esc(ROLE_TIP[e.role] || '')}（点一下换角色）">${esc(ROLE_CN[e.role] || e.role)}</span><button title="断开">×</button>`;
        c.querySelector('span').onclick = ev => { ev.stopPropagation(); roleMenu(e, c); };
        c.querySelector('button').onclick = ev => { ev.stopPropagation(); dropEdge(e.id); };
        overlay.appendChild(c);
      });
    }
  }
  function dropEdge(eid) {
    const e = doc.edges.find(x => x.id === eid);
    if (!e) return;
    snap();
    doc.edges = doc.edges.filter(x => x.id !== eid);
    delE.add(eid); dirtyE.delete(eid);
    if (N(e.to)) markN(e.to);
    selEdge = null; schedSave(150); render();
  }
  function roleMenu(e, anchor) {
    const src = N(e.from), dst = N(e.to);
    if (!src || !dst || dst.type === 'timeline') return;
    const items = SRC_ROLES[kindOf(src)].map(r => ({ label: ROLE_CN[r], desc: ROLE_TIP[r].slice(0, 18) + '…', on: e.role === r,
      run: () => { snap(); e.role = r; markE(e.id); markN(dst.id); render(); } }));
    if (src.type === 'video' && e.role === 'ref') items.push({ sep: true }, { label: e.audio ? '✓ 带音轨当参考' : '带音轨当参考', run: () => { snap(); e.audio = !e.audio; markE(e.id); render(); } });
    items.push({ sep: true }, { label: '断开这条连线', danger: true, run: () => dropEdge(e.id) });
    menu(anchor, items);
  }

  // 提示词面板（即梦式：参考缩略图 + 提示词 + 参数条 + 生成）
  function buildPanel(n) {
    const pn = document.createElement('div');
    pn.className = 'cv-float cv-panel';
    pn.innerHTML = `<div class="ins"></div>
      <div class="pw"><div class="hl" aria-hidden="true"></div><textarea spellcheck="false" placeholder="描述这条片子：画面、动作、台词、声音、运镜…&#10;输入 @ 引用左边连进来的素材；⌘/Ctrl + Enter 生成"></textarea></div>
      <div class="msgs"></div>
      <details><summary>实际发给模型的提示词</summary><pre></pre></details>
      <div class="pbar"></div>`;
    const ta = pn.querySelector('textarea');
    ta.value = n.gen.prompt;
    autoH(ta);
    let snapped = false;
    ta.onscroll = () => { pn.querySelector('.hl').scrollTop = ta.scrollTop; };
    ta.oninput = () => {
      if (!snapped) { snap(); snapped = true; }
      n.gen.prompt = ta.value; markN(n.id); autoH(ta); paintAt(pn, n);
      const c = ta.selectionStart;
      if (ta.value[c - 1] === '@') atMenu(n, ta);
    };
    ta.onblur = () => { snapped = false; };
    ta.onkeydown = ev => {
      ev.stopPropagation();
      if ((ev.metaKey || ev.ctrlKey) && ev.key === 'Enter') { ev.preventDefault(); runNodes([n.id]); }
      if (ev.key === 'Escape') ta.blur();
    };
    pn.onpointerdown = ev => ev.stopPropagation();
    pn.onwheel = ev => ev.stopPropagation();
    pn.ondblclick = ev => ev.stopPropagation();
    refreshPanel(pn, n);
    return pn;
  }
  function autoH(ta) { ta.style.height = 'auto'; ta.style.height = Math.min(280, Math.max(96, ta.scrollHeight)) + 'px'; }
  // 提示词里的 @[标题] 垫一层底色：连进来的素材标朱红底，找不到的标波浪线
  function paintAt(pn, n) {
    const ta = pn.querySelector('textarea'), hl = pn.querySelector('.hl');
    if (!ta || !hl) return;
    const names = new Set(inputs(n.id).map(x => x.src.title));
    hl.innerHTML = esc(ta.value).replace(/@\[([^\]\n]{1,60})\]/g, (m, t) => {
      const raw = t.replace(/&amp;/g, '&').replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"');
      return `<mark class="${names.has(raw) ? '' : 'miss'}">${m}</mark>`;
    }) + '\n ';
    hl.scrollTop = ta.scrollTop;
  }
  function insertAt(ta, text, n) {
    const s = ta.selectionStart, e = ta.selectionEnd;
    ta.value = ta.value.slice(0, s) + text + ta.value.slice(e);
    ta.setSelectionRange(s + text.length, s + text.length);
    n.gen.prompt = ta.value; markN(n.id); autoH(ta); paintAt(ta.closest('.cv-panel'), n); ta.focus();
  }
  function atMenu(n, ta, viaButton) {
    const ins = inputs(n.id).filter(x => x.e.role !== 'text');
    if (!ins.length) { if (viaButton) toast('还没有连进来的素材：把图片 / 音频的右侧连线口拖到这个节点上'); return; }
    const tags = (review[n.id] || {}).tags || {};
    menu(ta, ins.map(({ e, src }) => ({
      label: src.title, img: src.type === 'image' ? (src.file || {}).preview : '', icon: src.type,
      desc: tags[src.id] ? `<${tags[src.id]}>` : ROLE_CN[e.role],
      run: () => insertAt(ta, (viaButton ? '@' : '') + `[${src.title}]`, n),
    })), { atCaret: true });
  }
  function refreshPanel(pn, n) {
    const rv = review[n.id] || {};
    const tags = rv.tags || {};
    const ta = pn.querySelector('textarea');
    if (document.activeElement !== ta && ta.value !== n.gen.prompt) { ta.value = n.gen.prompt; autoH(ta); }
    paintAt(pn, n);
    // 参考缩略图
    const ins = inputs(n.id);
    const box = pn.querySelector('.ins');
    box.innerHTML = ins.map(({ e, src }) => {
      const f = src.file || {}, pk = isGen(src) ? picked(src) : null;
      const th = src.type === 'image' && f.preview ? `<img src="${esc(f.preview)}" alt="">`
        : pk ? `<video src="${esc(outURL(pk.file))}#t=9999" muted preload="metadata"></video>`
        : src.type === 'video' && f.preview ? `<video src="${esc(f.preview)}#t=0.1" muted preload="metadata"></video>`
        : src.type === 'text' ? `<div class="txt">${esc((src.text || '').slice(0, 60))}</div>` : I[src.type] || I.video;
      const tag = tags[src.id] ? tags[src.id].replace('Picture ', '图').replace('Video ', '视').replace('Audio ', '音') : '';
      const off = rv.mode && !tags[src.id] && e.role === 'ref';
      return `<div class="cv-in ${off ? 'off' : ''}" data-e="${e.id}" title="${esc(src.title)}${tag ? ' → <' + esc(tags[src.id]) + '>' : ''}">
        <div class="th">${th}</div>${tag ? `<span class="tag">${tag}</span>` : ''}
        <button class="rl" title="${esc(ROLE_TIP[e.role] || '')}">${esc(ROLE_CN[e.role] || e.role)}</button><button class="x" title="断开">×</button></div>`;
    }).join('') + `<button class="cv-add" title="添加参考素材">＋</button>`;
    box.querySelectorAll('.cv-in').forEach(el => {
      const e = doc.edges.find(x => x.id === el.dataset.e);
      el.querySelector('.rl').onclick = ev => { ev.stopPropagation(); roleMenu(e, el); };
      el.querySelector('.x').onclick = ev => { ev.stopPropagation(); dropEdge(e.id); };
      el.querySelector('.th').onclick = () => { selectOnly(e.from); render(); };
    });
    box.querySelector('.cv-add').onclick = ev => addInputMenu(n, ev.currentTarget);
    // 拦截 / 提醒
    pn.querySelector('.msgs').innerHTML = (rv.problems || []).map(p => `<div class="p">${esc(p)}</div>`).join('')
      + (rv.warnings || []).map(w => `<div class="w">${esc(w)}</div>`).join('');
    pn.querySelector('details pre').textContent = rv.prompt || '（还没有）';
    // 参数条
    const g = n.gen, mode = effMode(n);
    const st = (n.run || {}).state, busy = st === 'queued' || st === 'running';
    const bar = pn.querySelector('.pbar');
    bar.innerHTML = `
      <button class="cv-ib" data-p="mode" title="玩法：自动＝按连线推断">${esc(g.mode === 'auto' ? `自动·${MODE_CN[mode]}` : MODE_CN[g.mode])}<span class="car">▾</span></button>
      <button class="cv-ib" data-p="aspect" title="画幅">${esc(g.aspect)}<span class="car">▾</span></button>
      <button class="cv-ib" data-p="quality" title="画质">${esc(QUALITY[g.quality].split(' ')[0])}<span class="car">▾</span></button>
      <label class="cv-sec" title="时长 2–15 秒"><input type="number" min="2" max="15" step="1" value="${g.seconds}">秒</label>
      <button class="cv-ib ${g.fast ? 'on' : ''}" data-p="fast" title="${g.fast ? '极速档：文生 / 图生用 Pika 6 步、参考生用 8 步 Turbo，短视频可直接交付' : '全量 25 步：要大运镜的电影感正片用'}">${I.bolt}${g.fast ? '极速' : '精细'}</button>
      <button class="cv-ib" data-p="at" title="引用素材（也可以直接输入 @）">${I.at}</button>
      <button class="cv-ib" data-p="more" title="更多参数">${I.more}</button>
      <span class="eta" title="按 4090 实测换算">${busy ? (st === 'queued' ? '排队中' : '生成中') : fmtEta(rv.eta)}</span>
      ${busy ? `<button class="cv-ib pri go" data-p="stop" title="停止">${I.stop}</button>`
        : `<button class="cv-ib pri go" data-p="run" title="生成（⌘/Ctrl + Enter）">${I.up}</button>`}`;
    const sec = bar.querySelector('.cv-sec input');
    sec.onkeydown = ev => ev.stopPropagation();
    sec.onchange = () => { snap(); g.seconds = clamp(parseFloat(sec.value) || 5, 2, 15); sec.value = g.seconds; markN(n.id); render(); };
    bar.querySelectorAll('[data-p]').forEach(b => b.onclick = ev => { ev.stopPropagation(); onParam(b.dataset.p, n, b); });
  }
  function onParam(p, n, b) {
    const g = n.gen;
    const set = (k, v) => { snap(); g[k] = v; if (k === 'aspect') { const s = genSize(v); n.w = s.w; n.h = s.h; } markN(n.id); render(); };
    if (p === 'mode') return menu(b, Object.entries(MODE_CN).map(([k, v]) => ({ label: v, on: g.mode === k,
      desc: { auto: '按连线推断', t2v: '只靠文字', i2v: '首帧 / 尾帧', r2v: '参考图 / 视频 / 音色' }[k], run: () => set('mode', k) })));
    if (p === 'aspect') return menu(b, ASPECTS.map(a => ({ label: a, on: g.aspect === a, desc: { '16:9': '横屏', '9:16': '竖屏', '1:1': '方形', '4:3': '', '3:4': '' }[a], run: () => set('aspect', a) })));
    if (p === 'quality') return menu(b, Object.entries(QUALITY).map(([k, v]) => ({ label: v, on: g.quality === k,
      desc: { high: '正片', standard: '试稿快一半', light: '显卡吃力时' }[k], run: () => set('quality', k) })));
    if (p === 'fast') return set('fast', !g.fast);
    if (p === 'at') return atMenu(n, overlay.querySelector('.cv-panel textarea'), true);
    if (p === 'run') return runNodes([n.id]);
    if (p === 'stop') return cancelNodes([n.id]);
    if (p === 'more') return menu(b, [
      { label: `${g.sparse ? '✓ ' : ''}稀疏注意力`, desc: '高清提速、画面无损', run: () => set('sparse', !g.sparse) },
      { label: `种子：${g.seed || '随机'}`, desc: '固定种子方便对比', run: () => askNum('种子（0＝随机）', g.seed, v => set('seed', Math.max(0, Math.round(v)))) },
      { label: `步数：${g.fast ? '由极速档决定' : g.steps}`, desc: '只在精细档生效', run: () => g.fast ? toast('极速档的步数由 LoRA 档位决定，先切到「精细」') : askNum('步数（4–60）', g.steps, v => set('steps', clamp(Math.round(v), 4, 60))) },
      { sep: true },
      { label: 'AI 写提示词', icon: 'ai', desc: '按连进来的素材写六段式', run: () => aiWrite(n) },
      { label: '说明（给 AI 的原料）…', icon: 'edit', run: () => editNote(n) },
    ]);
  }
  function askNum(title, v, cb) {
    modal(title, `<input id="cvNum" class="num" type="number" value="${v}">`, [
      { label: '取消', onClick: () => true },
      { label: '好', primary: true, onClick: () => { const x = parseFloat($('cvNum').value); if (!isNaN(x)) cb(x); return true; } }]);
  }
  function editNote(n) {
    modal(`「${n.title}」的说明`, `<p class="hint" style="margin-top:0">素材写外貌 / 音色特征，视频节点写这段要拍什么——AI 写提示词时会读它。</p>
      <textarea id="cvNote" rows="6">${esc(n.note || '')}</textarea>`, [
      { label: '取消', onClick: () => true },
      { label: '保存', primary: true, onClick: () => { snap(); n.note = $('cvNote').value; markN(n.id); render(); return true; } }]);
  }
  function addInputMenu(n, anchor) {
    const up = (acc, role) => async () => {
      const fs = await pickFiles(acc);
      const made = await uploadFiles(fs, { x: n.x - 220, y: n.y + n.h / 2 }, null);
      made.forEach(m => connect(m.id, n.id, role, true));
      selectOnly(n.id); render();
    };
    const others = doc.nodes.filter(x => x.id !== n.id && !canConnect(x, n) && !doc.edges.some(e => e.from === x.id && e.to === n.id));
    menu(anchor, [
      { hd: '上传并连进来' },
      { label: '图片（参考 / 首帧）', icon: 'image', run: up('image/*') },
      { label: '音频（音色 / 配音驱动）', icon: 'audio', run: up('audio/*') },
      { label: '参考视频', icon: 'video', run: up('video/*') },
      { label: '新建文本片段', icon: 'text', run: () => { snap(); const t = newNode({ type: 'text', x: n.x - 340, y: n.y, text: '' }); connect(t.id, n.id, 'text', true); render(); editText(t); } },
      ...(others.length ? [{ hd: '画布上已有的' }, ...others.slice(0, 12).map(x => ({ label: x.title, icon: x.type === 'video' && !x.gen ? 'video' : x.type,
        img: x.type === 'image' ? (x.file || {}).preview : '', run: () => { snap(); connect(x.id, n.id); render(); } }))] : []),
    ]);
  }

  // ───────── 菜单 ─────────
  function closeMenu() { if (menuEl) { menuEl.remove(); menuEl = null; } }
  function menu(anchor, items, opt = {}) {
    closeMenu();
    const m = document.createElement('div');
    m.className = 'cv-float cv-menu';
    m.innerHTML = items.map((it, i) => it.sep ? '<div class="cv-hsep"></div>' : it.hd ? `<div class="hd">${esc(it.hd)}</div>`
      : it.row ? `<div class="irow">${it.row.map((r, j) => `<button class="ri" data-i="${i}" data-j="${j}" title="${esc(r.label)}" aria-label="${esc(r.label)}">${I[r.icon]}</button>`).join('')}</div>`
      : `<button class="it ${it.on ? 'on' : ''} ${it.danger ? 'danger' : ''}" data-i="${i}">${it.img ? `<img class="mi" src="${esc(it.img)}" alt="">` : it.icon ? I[it.icon] : ''}<span>${esc(it.label)}</span>${it.desc ? `<span class="d">${esc(it.desc)}</span>` : ''}</button>`).join('');
    root.appendChild(m);
    m.querySelectorAll('[data-i]').forEach(b => b.onclick = ev => {
      ev.stopPropagation(); closeMenu();
      const it = items[+b.dataset.i];
      (b.dataset.j !== undefined ? it.row[+b.dataset.j] : it).run();
    });
    m.onpointerdown = ev => ev.stopPropagation();
    const rr = root.getBoundingClientRect();
    let x, y;
    if (anchor && anchor.x !== undefined) { x = anchor.x; y = anchor.y; }
    else { const r = anchor.getBoundingClientRect(); x = r.left - rr.left; y = r.bottom - rr.top + 4; if (opt.atCaret) { y = r.top - rr.top + 30; x += 12; } }
    m.style.left = clamp(x, 6, rr.width - m.offsetWidth - 6) + 'px';
    m.style.top = (y + m.offsetHeight > rr.height - 6 ? Math.max(6, y - m.offsetHeight - (anchor.x === undefined ? 40 : 0)) : y) + 'px';
    menuEl = m;
    const first = m.querySelector('.it');
    if (opt.atCaret && first) {
      first.classList.add('hl');
      const keyer = ev => {
        if (!menuEl) return document.removeEventListener('keydown', keyer, true);
        const its = [...menuEl.querySelectorAll('.it')], k = its.findIndex(x => x.classList.contains('hl'));
        if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') { ev.preventDefault(); ev.stopPropagation(); its[k].classList.remove('hl'); its[(k + (ev.key === 'ArrowDown' ? 1 : its.length - 1)) % its.length].classList.add('hl'); }
        else if (ev.key === 'Enter' || ev.key === 'Tab') { ev.preventDefault(); ev.stopPropagation(); its[k].click(); document.removeEventListener('keydown', keyer, true); }
        else if (ev.key === 'Escape') { ev.stopPropagation(); closeMenu(); document.removeEventListener('keydown', keyer, true); }
        else if (ev.key.length === 1 || ev.key === 'Backspace') { closeMenu(); document.removeEventListener('keydown', keyer, true); }
      };
      document.addEventListener('keydown', keyer, true);
    }
  }
  function addMenu(at) {
    const w = toWorld(at.x, at.y);
    menu(at, [
      { hd: '在这里添加' },
      { label: '视频生成', icon: 'video', desc: '一条片子', run: () => addAt('video', w.x, w.y) },
      { label: '文本', icon: 'text', desc: '剧本 / 锚句', run: () => { const n = addAt('text', w.x, w.y); setTimeout(() => editText(n), 30); } },
      { label: '上传素材…', icon: 'upload', desc: '图 / 音 / 视频', run: async () => uploadFiles(await pickFiles('image/*,audio/*,video/*'), w) },
      { label: '时间线', icon: 'timeline', desc: '拼成片', run: () => addAt('timeline', w.x, w.y) },
      { label: '编组', icon: 'group', desc: '分场次', run: () => addAt('group', w.x, w.y) },
    ]);
  }

  // ───────── 交互：指针 ─────────
  let drag = null, dragging = false, link = null, pan = null, marquee = null, resize = null;
  let raf = 0;
  const frame = fn => { if (raf) return; raf = requestAnimationFrame(() => { raf = 0; fn(); }); };

  function onDown(ev) {
    if (ev.button === 2) return;
    closeMenu();
    hideTip();
    vp.focus({ preventScroll: true });
    const p = vpPoint(ev);
    const t = ev.target;
    const nodeEl = t.closest('.cvn, .cvg');
    const nid = nodeEl && nodeEl.dataset.id;
    const n = nid && N(nid);
    // 中键 / 空格 / 抓手：平移
    if (ev.button === 1 || spaceDown || (tool === 'pan' && !n && !t.closest('path.hit') && !ev.shiftKey && !ev.metaKey && !ev.ctrlKey)
        || (n && n.type === 'group' && !t.closest('.cvg-tag, .cvg-rs') && tool === 'pan' && !ev.shiftKey)) {
      pan = { x: p.x, y: p.y, vx: view.x, vy: view.y, moved: false };
      vp.classList.add('panning');
      vp.setPointerCapture(ev.pointerId);
      return;
    }
    if (t.closest('.cvn-port.out') && n) {
      link = { from: n.id, to: toWorld(p.x, p.y), start: p, moved: false };
      root.classList.add('linking');
      vp.setPointerCapture(ev.pointerId);
      return;
    }
    if (t.closest('.cvn-rs, .cvg-rs') && n) {
      snap();
      resize = { id: n.id, x: p.x, y: p.y, w: n.w, h: n.h, ar: n.type === 'image' || n.type === 'video' ? n.h / n.w : 0 };
      vp.setPointerCapture(ev.pointerId);
      return;
    }
    const pathHit = t.closest('path.hit');
    if (pathHit) { selEdge = pathHit.dataset.e; sel.clear(); render(); return; }
    if (n && !(n.type === 'group' && !t.closest('.cvg-tag'))) {
      if (ev.shiftKey || ev.metaKey || ev.ctrlKey) { sel.has(n.id) ? sel.delete(n.id) : sel.add(n.id); }
      else if (!sel.has(n.id)) selectOnly(n.id);
      selEdge = null;
      // 拖编组时，框里的节点跟着走
      const moving = new Set(sel);
      [...sel].map(N).filter(x => x && x.type === 'group').forEach(g => inGroup(g).forEach(c => moving.add(c.id)));
      drag = { x: p.x, y: p.y, ids: [...moving], orig: [...moving].map(id => { const m = N(id); return [id, m.x, m.y]; }), moved: false };
      vp.setPointerCapture(ev.pointerId);
      render();
      return;
    }
    // 空白处：框选（选择工具、或按住 Shift）
    if (!(ev.shiftKey || ev.metaKey || ev.ctrlKey)) sel.clear();
    selEdge = null;
    marquee = { x: p.x, y: p.y, base: new Set(sel), el: null };
    vp.setPointerCapture(ev.pointerId);
    render();
  }
  function onMove(ev) {
    const p = vpPoint(ev);
    if (pan) {
      view.x = pan.vx + (p.x - pan.x); view.y = pan.vy + (p.y - pan.y);
      pan.moved = pan.moved || Math.abs(p.x - pan.x) + Math.abs(p.y - pan.y) > 3;
      frame(applyView);
      return;
    }
    if (drag) {
      const dx = (p.x - drag.x) / view.z, dy = (p.y - drag.y) / view.z;
      if (!drag.moved && Math.abs(p.x - drag.x) + Math.abs(p.y - drag.y) < 3) return;
      if (!drag.moved) { snap(); drag.moved = true; dragging = true; placeOverlay(); }
      drag.orig.forEach(([id, x, y]) => { const n = N(id); if (n) { n.x = Math.round(x + dx); n.y = Math.round(y + dy); } });
      frame(() => { drag && drag.ids.forEach(id => { const n = N(id); if (n) place(n); }); renderEdges(); drawMap(); });
      return;
    }
    if (resize) {
      const n = N(resize.id);
      const w = Math.max(140, resize.w + (p.x - resize.x) / view.z);
      n.w = Math.round(w);
      n.h = Math.round(resize.ar ? w * resize.ar : Math.max(70, resize.h + (p.y - resize.y) / view.z));
      frame(() => { place(n); renderEdges(); placeOverlay(); });
      return;
    }
    if (link) {
      link.to = toWorld(p.x, p.y);
      link.moved = link.moved || Math.abs(p.x - link.start.x) + Math.abs(p.y - link.start.y) > 4;
      const under = document.elementFromPoint(ev.clientX, ev.clientY);
      const tEl = under && under.closest('.cvn, .cvg');
      root.querySelectorAll('.cvn.drop').forEach(x => x.classList.remove('drop'));
      if (tEl && tEl.classList.contains('cvn') && !canConnect(N(link.from), N(tEl.dataset.id))) tEl.classList.add('drop');
      frame(renderEdges);
      return;
    }
    if (marquee) {
      const x1 = Math.min(marquee.x, p.x), y1 = Math.min(marquee.y, p.y), x2 = Math.max(marquee.x, p.x), y2 = Math.max(marquee.y, p.y);
      if (!marquee.el) { if (x2 - x1 + y2 - y1 < 6) return; marquee.el = document.createElement('div'); marquee.el.className = 'cv-marquee'; root.appendChild(marquee.el); }
      Object.assign(marquee.el.style, { left: x1 + 'px', top: y1 + 'px', width: x2 - x1 + 'px', height: y2 - y1 + 'px' });
      const a = toWorld(x1, y1), b = toWorld(x2, y2);
      sel = new Set(marquee.base);
      doc.nodes.forEach(n => {
        if (n.type === 'group') { if (n.x >= a.x && n.y >= a.y && n.x + n.w <= b.x && n.y + n.h <= b.y) sel.add(n.id); return; }
        if (n.x + n.w > a.x && n.x < b.x && n.y + n.h > a.y && n.y - HEAD < b.y) sel.add(n.id);
      });
      frame(() => { doc.nodes.forEach(n => { const el = els.get(n.id); if (el) el.classList.toggle('sel', sel.has(n.id)); }); });
    }
  }
  function onUp(ev) {
    const p = vpPoint(ev);
    if (pan) {
      vp.classList.remove('panning');
      if (!pan.moved && tool === 'pan' && !ev.target.closest('.cvn, .cvg-tag')) { sel.clear(); selEdge = null; render(); }
      pan = null; return;
    }
    if (drag) {
      if (drag.moved) markN(drag.ids);
      drag = null; dragging = false; render(); return;
    }
    if (resize) { markN(resize.id); resize = null; render(); return; }
    if (link) {
      root.classList.remove('linking');
      root.querySelectorAll('.cvn.drop').forEach(x => x.classList.remove('drop'));
      const under = document.elementFromPoint(ev.clientX, ev.clientY);
      const tEl = under && under.closest('.cvn');
      const from = link.from;
      link = null;
      if (tEl && tEl.dataset.id !== from) {
        snap();
        const e = connect(from, tEl.dataset.id);
        if (e) { selectOnly(tEl.dataset.id); toast(`已连上：${ROLE_CN[e.role]}（点连线上的标签可以换）`); }
      } else if (!tEl) {
        linkMenu(from, p);
      } else if (!under.closest('.cvn-port')) {
        // 点了一下自己（没拖）：打开「接一个」菜单
        linkMenu(from, p);
      } else linkMenu(from, p);
      render(); return;
    }
    if (marquee) {
      if (marquee.el) marquee.el.remove();
      marquee = null; render();
    }
  }
  function linkMenu(from, at) {
    const src = N(from);
    if (!src) return;
    const w = toWorld(at.x, at.y);
    const items = [{ hd: `从「${src.title}」接一个` }];
    items.push({ label: '视频生成节点', icon: 'video', desc: src.type === 'video' ? '续接这条' : ROLE_CN[SRC_ROLES[kindOf(src)][0]], run: () => {
      snap();
      const asp = isGen(src) ? src.gen.aspect : '16:9';
      const sz = genSize(asp);
      const p = freeSpot(Math.max(w.x, src.x + src.w + 100), w.y - sz.h / 2, sz.w, sz.h);
      const n = newNode({ type: 'video', x: p.x, y: p.y, gen: { aspect: asp, quality: isGen(src) ? src.gen.quality : 'high', fast: isGen(src) ? src.gen.fast : true } });
      connect(src.id, n.id, null, true);
      if (['image', 'audio', 'video'].includes(src.type) && !isGen(src)) n.gen.prompt = `@[${src.title}] `;
      selectOnly(n.id); render();
    } });
    if (src.type === 'video') {
      const tls = doc.nodes.filter(t => t.type === 'timeline');
      items.push({ label: tls.length ? `加到「${tls[0].title}」` : '新建时间线', icon: 'timeline', desc: '排进成片', run: () => {
        snap();
        const tl = tls[0] || newNode({ type: 'timeline', ...freeSpot(Math.max(w.x, src.x + src.w + 100), w.y - 110, DEF_W.timeline, DEF_H.timeline) });
        connect(src.id, tl.id, 'clip', true);
        selectOnly(tl.id); render();
      } });
    }
    menu(at, items);
  }
  function onWheel(ev) {
    if (ev.target.closest('.cv-panel, .cv-menu, .cv-ai, textarea')) return;
    ev.preventDefault();
    const p = vpPoint(ev);
    if (ev.ctrlKey || ev.metaKey) {
      zoomAt(p.x, p.y, view.z * Math.exp(-ev.deltaY * (ev.deltaMode ? 0.05 : 0.0022) * (ev.ctrlKey && !ev.metaKey && Math.abs(ev.deltaY) < 40 ? 4 : 1)));
    } else {
      const dx = ev.shiftKey && !ev.deltaX ? ev.deltaY : ev.deltaX, dy = ev.shiftKey && !ev.deltaX ? 0 : ev.deltaY;
      view.x -= dx * (ev.deltaMode ? 20 : 1); view.y -= dy * (ev.deltaMode ? 20 : 1);
      frame(applyView);
    }
  }
  function onDbl(ev) {
    const t = ev.target;
    const nodeEl = t.closest('.cvn, .cvg');
    const n = nodeEl && N(nodeEl.dataset.id);
    if (n && t.closest('.cvn-head .t, .cvg-tag')) return renameNode(n);
    if (n && n.type === 'text') return editText(n);
    if (n && n.type !== 'group') return zoomNode(n);
    addMenu(vpPoint(ev));
  }
  function onContext(ev) {
    ev.preventDefault();
    const p = vpPoint(ev);
    const nodeEl = ev.target.closest('.cvn, .cvg-tag');
    const n = nodeEl && N((nodeEl.closest('[data-id]') || nodeEl).dataset.id);
    if (!n) return addMenu(p);
    if (!sel.has(n.id)) { selectOnly(n.id); render(); }
    const tmp = document.createElement('div');
    tmp.innerHTML = barItems(single());
    const items = [...tmp.querySelectorAll('[data-b]')].filter(b => b.dataset.b !== 'color' && b.dataset.b !== 'arrange').map(b => ({
      label: b.getAttribute('title'), danger: b.classList.contains('danger'),
      run: () => onBar(b.dataset.b, single(), b) }));
    if (!single() && sel.size > 1) items.push({ sep: true }, ...arrangeItems());
    if (single()) items.push({ sep: true }, { label: '改名', icon: 'edit', run: () => renameNode(n) }, { label: '说明（给 AI 的原料）…', icon: 'edit', run: () => editNote(n) });
    menu(p, items);
  }

  // ───────── 键盘 ─────────
  function onKey(ev) {
    if (!shown || !$('modal').hidden || !$('lightbox').hidden) return;
    if (ev.key === ' ' && !inField()) { if (!spaceDown) { spaceDown = true; vp.classList.add('hand'); } ev.preventDefault(); return; }
    if (inField()) return;
    const mod = ev.metaKey || ev.ctrlKey;
    const k = ev.key.toLowerCase();
    if (k === 'escape') {
      if (fullMode === 'css' && !menuEl && !sel.size && !selEdge) return setFull(false);   // 浏览器全屏的 Esc 浏览器自己管
      closeMenu(); sel.clear(); selEdge = null; render(); return;
    }
    if (k === 'delete' || k === 'backspace') { ev.preventDefault(); if (selEdge) dropEdge(selEdge); else removeNodes([...sel]); return; }
    if (mod && k === 'z') { ev.preventDefault(); ev.shiftKey ? redo() : undo(); return; }
    if (mod && k === 'y') { ev.preventDefault(); redo(); return; }
    if (mod && k === 'd') { ev.preventDefault(); duplicate([...sel]); return; }
    if (mod && k === 'a') { ev.preventDefault(); sel = new Set(doc.nodes.map(n => n.id)); render(); return; }
    if (mod && k === 'g') { ev.preventDefault(); groupSel(); return; }
    if (mod && k === 'enter') { ev.preventDefault(); runNodes([...sel]); return; }
    if (mod && (k === '=' || k === '+')) { ev.preventDefault(); const r = vp.getBoundingClientRect(); zoomAt(r.width / 2, r.height / 2, view.z * 1.25); return; }
    if (mod && k === '-') { ev.preventDefault(); const r = vp.getBoundingClientRect(); zoomAt(r.width / 2, r.height / 2, view.z / 1.25); return; }
    if (mod && k === '0') { ev.preventDefault(); const r = vp.getBoundingClientRect(); zoomAt(r.width / 2, r.height / 2, 1); return; }
    if (mod || ev.altKey) return;
    if (k === 'f' && ev.shiftKey) { ev.preventDefault(); return setFull(!fullMode); }
    if (k === 'f' || (ev.shiftKey && k === '!')) { fit(sel.size ? [...sel].map(N) : []); return; }
    if (k === 'v') return setTool('select');
    if (k === 'h') return setTool('pan');
    if (k === 't') { const c = centerWorld(); const n = addAt('text', c.x, c.y); setTimeout(() => editText(n), 30); return; }
    if (k === 'n') { const c = centerWorld(); addAt('video', c.x, c.y); return; }
    if (k === '?') return help();
  }
  function onKeyUp(ev) { if (ev.key === ' ') { spaceDown = false; vp.classList.toggle('hand', tool === 'pan'); } }
  function setTool(t) {
    tool = t;
    try { localStorage.setItem('h3cv-tool', t); } catch (e) { }
    root.querySelectorAll('[data-tool]').forEach(b => b.classList.toggle('on', b.dataset.tool === t));
    vp.classList.toggle('hand', t === 'pan');
    root.querySelector('.cv-hint').textContent = t === 'pan'
      ? '抓手：拖空白处平移 · Shift + 拖 框选 · ⌘/Ctrl + 滚轮 缩放 · 按 V 换回选择'
      : '拖空白处框选 · Shift / ⌘ + 点 加选 · 双指滑动或空格 + 拖 平移 · ⌘/Ctrl + 滚轮 缩放 · 双击空白处添加节点';
  }

  // ───────── 小地图 ─────────
  function drawMap() {
    const box = root && root.querySelector('.cv-map');
    if (!box) return;
    box.hidden = !showMap || !doc.nodes.length;
    if (box.hidden) return;
    const cv = box.querySelector('canvas');
    const dpr = devicePixelRatio || 1, W = box.clientWidth, H = box.clientHeight;
    if (cv.width !== W * dpr) { cv.width = W * dpr; cv.height = H * dpr; }
    const ctx = cv.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, W, H);
    const r = vp.getBoundingClientRect();
    const a = toWorld(0, 0), b = toWorld(r.width, r.height);
    const bb = bbox([]) || { x1: a.x, y1: a.y, x2: b.x, y2: b.y };
    const x1 = Math.min(bb.x1, a.x), y1 = Math.min(bb.y1, a.y), x2 = Math.max(bb.x2, b.x), y2 = Math.max(bb.y2, b.y);
    const s = Math.min((W - 16) / (x2 - x1 || 1), (H - 16) / (y2 - y1 || 1));
    const ox = 8 + ((W - 16) - (x2 - x1) * s) / 2 - x1 * s, oy = 8 + ((H - 16) - (y2 - y1) * s) / 2 - y1 * s;
    box._map = { s, ox, oy };
    const css = getComputedStyle(root);
    const acc = css.getPropertyValue('--accent').trim() || '#ec3013';
    const txt = css.getPropertyValue('--text').trim() || '#222';
    doc.nodes.forEach(n => {
      ctx.globalAlpha = n.type === 'group' ? 0.18 : sel.has(n.id) ? 1 : 0.42;
      ctx.fillStyle = n.type === 'group' ? (GROUP_COLORS[n.color] || '#888') : isGen(n) ? acc : txt;
      ctx.fillRect(n.x * s + ox, n.y * s + oy, Math.max(2, n.w * s), Math.max(2, n.h * s));
    });
    ctx.globalAlpha = 1;
    ctx.strokeStyle = acc; ctx.lineWidth = 1.5;
    ctx.strokeRect(a.x * s + ox, a.y * s + oy, (b.x - a.x) * s, (b.y - a.y) * s);
  }
  function mapJump(ev) {
    const box = root.querySelector('.cv-map');
    const m = box._map; if (!m) return;
    const rr = box.getBoundingClientRect();
    const wx = (ev.clientX - rr.left - m.ox) / m.s, wy = (ev.clientY - rr.top - m.oy) / m.s;
    const r = vp.getBoundingClientRect();
    view.x = r.width / 2 - wx * view.z; view.y = r.height / 2 - wy * view.z;
    applyView();
  }

  // ───────── AI 协作抽屉 ─────────
  function handoffText() {
    const dir = workdir || '<工作台目录>';
    return `请用 MiniMax H3 工作台的「画布」帮我做视频。我开着网页在看，你的每一步我都能实时看到。
工作台目录：${dir}

1. 先读画布操作手册：${dir}/skills/h3-canvas/SKILL.md（写提示词前再读 skills/h3-prompt-writing/SKILL.md）
2. 再跑：cd "${dir}" && python3 h3.py --project "${PROJECT}" briefing
   （一次拿到 ComfyUI、显卡占用、能力、画布现状和建议的下一步）
3. 不确定命令写法就查：python3 h3.py schema（或 schema 'node create'）
4. 规矩：
   - 一条片子＝一个视频节点 + 连进来的素材；提示词里用 @[素材标题] 引用，编号工作台自动换
   - 短视频默认极速档；跑之前先 h3.py quote，告诉我几条、各几秒、预计多久
   - 提交后用 python3 h3.py op wait <submit_id> 等，超时就接着等，不要重复提交
   - 删有成片的节点前先问我；图乱了用 python3 h3.py canvas layout 排一下

我想做：`;
  }
  function renderAI() {
    const box = root.querySelector('.cv-ai');
    box.hidden = !aiOpen;
    root.querySelector('[data-act="ai"]').classList.toggle('on', aiOpen);
    if (!aiOpen) return;
    box.querySelectorAll('.tabs button').forEach(b => b.classList.toggle('on', b.dataset.t === aiTab));
    const bd = box.querySelector('.bd');
    if (aiTab === 'handoff') {
      if (bd._tab === 'handoff') return;
      bd._tab = 'handoff';
      bd.innerHTML = `<p>画布对 AI 是开放的：本机的 <b>Claude Code / Codex</b> 用命令行 <code>h3.py</code> 就能看画布、建节点、连线、写提示词、排队出片——
        你在这里实时看到它的每一步（切到「动态」，AI 动过的节点会亮一下、标上 AI）。</p>
        <h5>复制给 AI 的开场白</h5><pre class="ho"></pre><div class="cp"><button class="mini" data-c="ho">复制</button></div>
        <h5>常用命令</h5><pre class="cmds">python3 h3.py briefing                 # 开工第一条
python3 h3.py canvas show              # 画布上有什么、哪些能跑
python3 h3.py upload 主角.png --note "…"
python3 h3.py node create video --ref node:&lt;id&gt; \\
    --prompt "@[主角] …" --seconds 8 --aspect 9:16 --run
python3 h3.py op wait &lt;submit_id&gt;      # 等出片
python3 h3.py fetch --node-id &lt;id&gt; --output ./片子.mp4
python3 h3.py canvas layout            # 图乱了：按连线从左到右排</pre>
        <div class="cp"><button class="mini" data-c="cmds">复制</button></div>
        <p class="hint">返回值一律是 JSON 信封、退出码分类（10＝要你确认，13＝被拦下，20＝还在跑），AI 不用猜。完整说明见 skills/h3-canvas/SKILL.md 和 AGENTS.md「操作方式」。在 DeepSeek Harness 里装了插件 external-harness-plugin 的话，直接在对话里说就行（它用工具 minimax_h3_canvas，不用命令行）。</p>`;
      bd.querySelector('.ho').textContent = handoffText();
      bd.querySelectorAll('[data-c]').forEach(b => b.onclick = () => copy(bd.querySelector('.' + b.dataset.c).textContent, '已复制'));
    } else {
      bd._tab = 'feed';
      const log = (doc.log || []).slice().reverse().slice(0, 120);
      const who = { user: ['你', 'user'], agent: ['AI', 'agent'], system: ['系统', 'system'] };
      bd.innerHTML = log.length ? `<ul class="cv-feed">${log.map((x, i) => {
        const w = who[x.actor] || [x.actor.slice(0, 4).toUpperCase(), x.actor === 'user' ? 'user' : 'agent'];
        return `<li class="${(x.ids || []).length ? 'go' : ''}" data-i="${i}"><span class="who ${w[1]}">${esc(w[0])}</span><span class="tx">${esc(x.text)}<span class="at">${esc((x.at || '').slice(5))}</span></span></li>`;
      }).join('')}</ul>` : '<p class="hint">还没有动态。AI 或你在画布上建节点、出片，都会记在这里。</p>';
      bd.querySelectorAll('li.go').forEach(li => li.onclick = () => {
        const ids = (log[+li.dataset.i].ids || []).filter(N);
        if (!ids.length) return;
        sel = new Set(ids); fit(ids.map(N), 1); render();
      });
    }
  }
  function help() {
    modal('画布快捷键', `<div class="cv-help"><table>
      <tr><td>框选 / 多选</td><td>拖空白处框选 · <kbd>Shift</kbd> 或 <kbd>⌘/Ctrl</kbd> + 点节点 加选 / 减选 · <kbd>⌘/Ctrl</kbd> <kbd>A</kbd> 全选</td></tr>
      <tr><td>平移</td><td>触控板双指滑动 · 滚轮（<kbd>Shift</kbd> + 滚轮 横着走）· 空格 + 拖 · 鼠标中键拖 · 左下角切到抓手 <kbd>H</kbd>（<kbd>V</kbd> 换回选择）</td></tr>
      <tr><td>缩放</td><td><kbd>⌘/Ctrl</kbd> + 滚轮 · 触控板捏合 · <kbd>⌘/Ctrl</kbd> <kbd>+</kbd> <kbd>-</kbd> <kbd>0</kbd></td></tr>
      <tr><td>排列 / 对齐</td><td>选两个以上，工具条「布局」：智能布局 · 宫格 · 一行 · 一列 · 六种对齐 · 等间距（右键菜单里也有）</td></tr>
      <tr><td>全屏</td><td>右上角「全屏」· <kbd>Shift</kbd> <kbd>F</kbd>（<kbd>Esc</kbd> 退出）</td></tr>
      <tr><td>连线</td><td>从节点右侧的 ＋ 拖到视频节点 / 时间线；松在空白处＝新建下游节点</td></tr>
      <tr><td>添加节点</td><td>双击空白处 · 左侧工具条 · <kbd>N</kbd> 视频 · <kbd>T</kbd> 文本 · 拖文件进来 · 粘贴图片</td></tr>
      <tr><td>生成</td><td>选中视频节点 <kbd>⌘/Ctrl</kbd> + <kbd>Enter</kbd></td></tr>
      <tr><td>复制 / 删除</td><td><kbd>⌘/Ctrl</kbd> <kbd>D</kbd> · <kbd>Delete</kbd></td></tr>
      <tr><td>编组</td><td><kbd>⌘/Ctrl</kbd> <kbd>G</kbd>（拖编组标签整组移动）</td></tr>
      <tr><td>撤销 / 重做</td><td><kbd>⌘/Ctrl</kbd> <kbd>Z</kbd> · <kbd>⌘/Ctrl</kbd> <kbd>Shift</kbd> <kbd>Z</kbd></td></tr>
      <tr><td>看全部 / 看所选</td><td><kbd>F</kbd></td></tr>
      <tr><td>提示词里引用素材</td><td>输入 <kbd>@</kbd> 选素材 → 写成 @[标题]，出片时自动换成 &lt;Picture N&gt;</td></tr>
    </table></div>`, [{ label: '知道了', primary: true, onClick: () => true }]);
  }

  // ───────── 工具提示 ─────────
  function showTip(el) {
    hideTip();
    const tip = el.dataset.tip;
    if (!tip) return;
    tipEl = document.createElement('div');
    tipEl.className = 'cv-tip';
    tipEl.innerHTML = esc(tip) + (el.dataset.kbd ? `<kbd>${esc(el.dataset.kbd)}</kbd>` : '');
    document.body.appendChild(tipEl);
    const r = el.getBoundingClientRect();
    tipEl.style.left = r.right + 10 + 'px';
    tipEl.style.top = r.top + r.height / 2 - tipEl.offsetHeight / 2 + 'px';
  }
  function hideTip() { if (tipEl) { tipEl.remove(); tipEl = null; } }

  // ───────── 搭骨架 ─────────
  function build() {
    root = $('cvRoot');
    root.innerHTML = `
      <div class="cv-view hand" tabindex="0"><div class="cv-world"><div class="cv-groups"></div><svg class="cv-edges" width="1" height="1"></svg><div class="cv-nodes"></div></div></div>
      <div class="cv-overlay"></div>
      <div class="cv-float cv-top"><span class="nm"></span><span class="meta">节点 0 · 已保存</span>
        <button class="cv-ib" data-act="help" title="快捷键">${I.help}</button></div>
      <div class="cv-float cv-topr"><span class="cv-q"><i class="dot"></i>队列空闲</span>
        <button class="cv-ib" data-act="stopall" hidden title="取消排队并中断正在跑的">${I.stop}<span>全部停止</span></button>
        <button class="cv-ib" data-act="runall" title="把所有没出片、提示词齐了的视频节点排队">${I.play}<span>全部出片</span></button>
        <i class="cv-sep"></i>
        <button class="cv-ib" data-act="ai" title="让 Claude Code / Codex 来操作画布">${I.ai}<span>AI 协作</span></button>
        <button class="cv-ib" data-act="full" title="全屏（Shift + F）">${I.full}<span>全屏</span></button></div>
      <div class="cv-float cv-tools">
        <button class="cv-ib" data-act="add-video" data-tip="视频生成" data-kbd="N">${I.video}</button>
        <button class="cv-ib" data-act="add-image" data-tip="图片（参考 / 首帧）">${I.image}</button>
        <button class="cv-ib" data-act="add-audio" data-tip="音频（音色 / 配音）">${I.audio}</button>
        <button class="cv-ib" data-act="add-text" data-tip="文本（剧本 / 锚句）" data-kbd="T">${I.text}</button>
        <button class="cv-ib" data-act="add-timeline" data-tip="时间线（拼成片）">${I.timeline}</button>
        <button class="cv-ib" data-act="add-group" data-tip="编组" data-kbd="⌘G">${I.group}</button>
        <div class="cv-hsep"></div>
        <button class="cv-ib" data-act="upload" data-tip="上传素材（也可以直接拖进来）">${I.upload}</button>
        <button class="cv-ib" data-act="import" data-tip="把导演页的方案铺到画布上">${I.import}</button>
        <button class="cv-ib" data-act="layout" data-tip="智能布局：按连线从左到右整理（选中了就只整理选中的）">${I.layout}</button>
      </div>
      <div class="cv-hint"></div>
      <div class="cv-float cv-zoom">
        <button class="cv-ib" data-tool="select" title="选择：拖空白处框选（V）">${I.select}</button>
        <button class="cv-ib" data-tool="pan" title="抓手：拖空白处平移（H）">${I.hand}</button>
        <i class="cv-sep"></i>
        <button class="cv-ib" data-act="zout" title="缩小">${I.minus}</button>
        <button class="cv-ib pct" data-act="z100" title="回到 100%">100%</button>
        <button class="cv-ib" data-act="zin" title="放大">${I.plus}</button>
        <button class="cv-ib" data-act="fit" title="看全部（F）">${I.fit}</button>
        <button class="cv-ib on" data-act="map" title="小地图">${I.map}</button>
      </div>
      <div class="cv-float cv-map" hidden><canvas></canvas></div>
      <div class="cv-float cv-ai" hidden>
        <div class="hd">${I.ai}<b>AI 协作</b><span class="spacer"></span><button class="cv-ib" data-act="ai" title="收起">${I.close}</button></div>
        <div class="tabs"><button data-t="handoff">交给 AI</button><button data-t="feed">动态</button></div>
        <div class="bd"></div>
      </div>
      <div class="cv-empty" hidden><i class="bar"></i><h3>在画布上拍一部片子</h3>
        <p>素材、提示词、出片、拼成片都摆在一张图上：把图片 / 音频连到视频节点，就是一条片子的全部配方。改一处，下游跟着变。</p>
        <div class="opts">
          <button class="opt" data-act="upload">${I.upload}<b>上传素材</b><span>人物图、场景图、音色参考——也可以直接拖进来</span></button>
          <button class="opt" data-act="add-video">${I.video}<b>新建视频节点</b><span>只写文字就能出片（文生），连上图就是图生 / 参考生</span></button>
          <button class="opt" data-act="import">${I.import}<b>从导演页导入</b><span>已经拆好分镜的，一键铺成节点图</span></button>
        </div>
        <div class="keys">双击空白处添加节点 · 拖节点右侧的 ＋ 连线 · 输入 @ 引用素材 · <kbd>?</kbd> 看全部快捷键 · 右上角「AI 协作」让 Claude Code / Codex 来开车</div>
      </div>`;
    vp = root.querySelector('.cv-view');
    world = root.querySelector('.cv-world');
    gLayer = root.querySelector('.cv-groups');
    nLayer = root.querySelector('.cv-nodes');
    svg = root.querySelector('.cv-edges');
    overlay = root.querySelector('.cv-overlay');

    vp.addEventListener('pointerdown', onDown);
    vp.addEventListener('pointermove', onMove);
    vp.addEventListener('pointerup', onUp);
    vp.addEventListener('pointercancel', onUp);
    vp.addEventListener('wheel', onWheel, { passive: false });
    vp.addEventListener('dblclick', onDbl);
    vp.addEventListener('contextmenu', onContext);
    root.addEventListener('pointerdown', ev => { if (!ev.target.closest('.cv-menu')) closeMenu(); }, true);
    // 拖文件进来
    let dragDepth = 0, dropEl = null;
    root.addEventListener('dragenter', ev => { if (![...(ev.dataTransfer.types || [])].includes('Files')) return; ev.preventDefault(); dragDepth++; if (!dropEl) { dropEl = document.createElement('div'); dropEl.className = 'cv-drop'; dropEl.textContent = '松手：放到画布上'; root.appendChild(dropEl); } });
    root.addEventListener('dragover', ev => { if ([...(ev.dataTransfer.types || [])].includes('Files')) ev.preventDefault(); });
    root.addEventListener('dragleave', () => { if (--dragDepth <= 0 && dropEl) { dropEl.remove(); dropEl = null; dragDepth = 0; } });
    root.addEventListener('drop', ev => {
      ev.preventDefault(); dragDepth = 0; if (dropEl) { dropEl.remove(); dropEl = null; }
      const p = vpPoint(ev);
      const tEl = document.elementFromPoint(ev.clientX, ev.clientY);
      const target = tEl && tEl.closest('.cvn');
      const tn = target && N(target.dataset.id);
      uploadFiles(ev.dataTransfer.files, toWorld(p.x, p.y), tn && isGen(tn) ? tn.id : null);
    });
    document.addEventListener('paste', ev => {
      if (!shown || inField()) return;
      const fs = [...(ev.clipboardData || {}).files || []];
      if (fs.length) { ev.preventDefault(); uploadFiles(fs, centerWorld(), single() && isGen(single()) ? single().id : null); }
    });
    document.addEventListener('keydown', onKey);
    document.addEventListener('keyup', onKeyUp);
    addEventListener('resize', () => { if (shown) { placeOverlay(); drawMap(); } });

    root.querySelectorAll('[data-tip]').forEach(b => { b.onmouseenter = () => showTip(b); b.onmouseleave = hideTip; });
    root.querySelectorAll('[data-tool]').forEach(b => b.onclick = () => setTool(b.dataset.tool));
    root.querySelectorAll('[data-act]').forEach(b => b.onclick = ev => { ev.stopPropagation(); act(b.dataset.act); });
    root.querySelectorAll('.cv-ai .tabs button').forEach(b => b.onclick = () => { aiTab = b.dataset.t; root.querySelector('.cv-ai .bd')._tab = ''; renderAI(); });
    const mp = root.querySelector('.cv-map');
    mp.onpointerdown = ev => { ev.stopPropagation(); mapJump(ev); mp.setPointerCapture(ev.pointerId); mp._drag = true; };
    mp.onpointermove = ev => { if (mp._drag) mapJump(ev); };
    mp.onpointerup = () => { mp._drag = false; };
    [root.querySelector('.cv-ai'), root.querySelector('.cv-empty')].forEach(x => { x.onpointerdown = ev => ev.stopPropagation(); x.onwheel = ev => ev.stopPropagation(); });
    setTool(tool);
  }
  async function act(a) {
    const c = centerWorld();
    if (a === 'add-video') {
      const assets = [...sel].map(N).filter(n => n && ['image', 'audio', 'text'].includes(n.type));
      return assets.length ? newVideoFrom(assets.map(n => n.id)) : addAt('video', c.x, c.y);
    }
    if (a === 'add-text') { const n = addAt('text', c.x, c.y); return setTimeout(() => editText(n), 30); }
    if (a === 'add-timeline') {
      const vids = [...sel].map(N).filter(n => n && n.type === 'video');
      const n = addAt('timeline', c.x, c.y);
      vids.sort((x, y) => x.x - y.x || x.y - y.y).forEach(v => connect(v.id, n.id, 'clip', true));
      return render();
    }
    if (a === 'add-group') return groupSel();
    if (a === 'add-image') return uploadFiles(await pickFiles('image/*'), c);
    if (a === 'add-audio') return uploadFiles(await pickFiles('audio/*'), c);
    if (a === 'upload') return uploadFiles(await pickFiles('image/*,audio/*,video/*'), c);
    if (a === 'layout') return autoLayout();
    if (a === 'import') {
      try {
        await flushSave();
        const r = await api('/api/canvas', { action: 'import_director' });
        await load(true);
        fit(r.data.created.map(N).filter(Boolean));
        toast(`铺好了：${r.data.assets} 个素材、${r.data.clips} 段分镜`);
      } catch (e) { toast(e.message, true); }
      return;
    }
    if (a === 'runall') {
      const todo = doc.nodes.filter(x => isGen(x) && !(x.outputs || []).length && !((review[x.id] || {}).problems || []).length
        && !['queued', 'running'].includes((x.run || {}).state));
      const total = todo.reduce((s, n) => s + ((review[n.id] || {}).eta || 0), 0);
      return modal('全部出片', `<p>把 <b>${todo.length}</b> 个还没出片的视频节点排队，一次跑一条，有依赖的（尾帧续接 / 接力）会按顺序等上游。</p>
        <p class="hint">预计共 ${fmtEta(total).replace('≈ ', '约 ')}（按 4090 换算）。显卡被生成页 / 导演页占着时会自动等。</p>`,
        [{ label: '取消', onClick: () => true }, { label: '开跑', primary: true, onClick: () => { runNodes(todo.map(n => n.id)); return true; } }]);
    }
    if (a === 'stopall') return modal('全部停止？', '<p>取消所有排队的，并中断正在跑的那一条（已经跑了的那部分会丢掉）。</p>',
      [{ label: '算了', onClick: () => true }, { label: '全部停止', primary: true, onClick: () => { cancelNodes([]); return true; } }]);
    if (a === 'ai') { aiOpen = !aiOpen; if (aiOpen && !doc.log.length) aiTab = 'handoff'; root.querySelector('.cv-ai .bd')._tab = ''; return renderAI(); }
    if (a === 'help') return help();
    if (a === 'full') return setFull(!fullMode);
    const r = vp.getBoundingClientRect();
    if (a === 'zin') return zoomAt(r.width / 2, r.height / 2, view.z * 1.25);
    if (a === 'zout') return zoomAt(r.width / 2, r.height / 2, view.z / 1.25);
    if (a === 'z100') return zoomAt(r.width / 2, r.height / 2, 1);
    if (a === 'fit') return fit(sel.size ? [...sel].map(N) : []);
    if (a === 'map') { showMap = !showMap; root.querySelector('[data-act="map"]').classList.toggle('on', showMap); return drawMap(); }
  }

  // ───────── 对外 ─────────
  async function show() {
    if (!root) build();
    shown = true;
    if (loadedFor !== PROJECT) {
      loadedFor = PROJECT;
      doc = { nodes: [], edges: [], rev: -1, log: [] }; review = {}; sel.clear(); selEdge = null;
      els.forEach(el => el.remove()); els.clear(); seenUpd.clear(); flashUntil.clear(); booted = false;
      undoStack.length = 0; redoStack.length = 0; panelFor = '';
      overlay.innerHTML = '';
      try {
        await load(true);
        doc.nodes.forEach(n => seenUpd.set(n.id, n.updated));
      } catch (e) { toast('读取画布失败：' + e.message, true); }
      let v = null;
      try { v = JSON.parse(localStorage.getItem('h3cv:' + PROJECT) || 'null'); } catch (e) { }
      if (v && typeof v.z === 'number') { view = v; applyView(); } else fit([], 1);
      render();
    } else applyView();
    poll();
  }
  function hide() { if (fullMode) setFull(false); shown = false; clearTimeout(pollTimer); closeMenu(); hideTip(); flushSave(); }
  function onProject() { if (shown) { flushSave().finally(() => { loadedFor = null; show(); }); } else loadedFor = null; }
  addEventListener('beforeunload', () => { if (dirtyN.size || delN.size || dirtyE.size || delE.size) flushSave(); });
  setInterval(() => {   // AI 改过的节点，亮完就把高亮收掉
    if (!shown) return;
    const t = Date.now();
    let any = false;
    for (const [id, until] of flashUntil) if (until < t) { flashUntil.delete(id); any = true; }
    if (any) render();
  }, 1200);
  return { show, hide, onProject, get doc() { return doc; } };
})();
