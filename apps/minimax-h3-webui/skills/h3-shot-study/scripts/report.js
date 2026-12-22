/* 拉片报告的交互。render 时整段内联进 HTML；数据在 #shots-data，配置在 #shots-cfg。
   零依赖，离线双击能开。报告本身不嵌视频数据，播放器指向原片路径或现场选的本地文件。 */
(() => {
  const DOC = JSON.parse(document.getElementById('shots-data').textContent);
  const CFG = JSON.parse(document.getElementById('shots-cfg').textContent);
  const W = CFG.words;
  const SHOTS = DOC.shots || [];
  const TOTAL = CFG.stats.totalSeconds || 0;
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const fmt = (sec) => { const s = Math.max(0, +sec || 0); const m = Math.floor(s / 60); return `${String(m).padStart(2, '0')}:${(s - m * 60).toFixed(2).padStart(5, '0')}`; };
  const lab = (table, k) => (CFG.labels[table] || {})[k] || k || '—';
  const has = (id, x) => (CFG.frames[id] || '').includes(x);
  const src = (id, x) => `${CFG.frameDir}/${id}${x}.jpg`;
  const castName = (id) => ((DOC.cast || []).find((c) => c.id === id) || {}).name || id;

  const state = { q: '', cat: '', cast: '', sort: 'time', view: 'list', cur: null };

  /* ---------- 骨架 ---------- */
  const app = document.getElementById('app');
  const meta = DOC.meta || {};
  const st = CFG.stats;
  const failed = CFG.gates.filter((g) => !g.ok).length;
  const skipped = CFG.gates.filter((g) => g.skipped).length;
  const verdict = [`${CFG.gates.length - failed - skipped} ${W.gatePassed}`, failed ? `${failed} ${W.gateFailed}` : '',
    skipped ? `${skipped} ${W.gateSkipped}` : '', CFG.hints.length ? `${CFG.hints.length} ${W.hintCount}` : ''].filter(Boolean).join(' · ');
  const catList = st.categories.filter((c) => c.key !== '—');

  app.innerHTML = `
<div class="wrap">
  <header class="head">
    <h1>${esc(DOC.title || DOC.source || W.title)}<small>${esc(W.title)} · ${esc(DOC.source || '')}${meta.width ? ` · ${meta.width}×${meta.height} · ${meta.fps} fps · ${meta.hasAudio ? W.sound : W.mute}` : ''}</small></h1>
    <span class="verdict ${failed ? 'bad' : ''}">${esc(verdict)}</span>
  </header>
  <div class="tiles">
    <div class="tile"><b>${st.count}</b><span>${esc(W.shots)}</span></div>
    <div class="tile"><b>${st.totalSeconds}</b><span>${esc(W.total)} (${esc(W.sec)})</span></div>
    <div class="tile"><b>${st.avgSeconds}</b><span>${esc(W.avg)} (${esc(W.sec)})</span></div>
    <div class="tile"><b>${st.medianSeconds}</b><span>${esc(W.median)} (${esc(W.sec)})</span></div>
    <div class="tile"><b>${st.minSeconds} / ${st.maxSeconds}</b><span>${esc(W.range)}</span></div>
    <div class="tile"><b>${st.cutsPerMinute}</b><span>${esc(W.rate)}</span></div>
  </div>

  <section>
    <div class="sec-head"><h2>${esc(W.player)}</h2><span class="muted">${esc(W.help)}</span></div>
    <div class="player">
      <div><video id="v" controls preload="metadata" playsinline ${CFG.video ? `src="${esc(CFG.video)}"` : ''} ${has(SHOTS[0]?.id, 'a') ? `poster="${esc(src(SHOTS[0].id, 'a'))}"` : ''}></video></div>
      <div class="side">
        <div class="cur" id="p-no">—</div>
        <div class="muted mono" id="p-time"></div>
        <div class="tags" id="p-tags"></div>
        <div class="frame" id="p-frame">${esc(W.noShot)}</div>
        <div class="bar"><i id="p-bar"></i></div>
        <div class="status" id="p-status">${CFG.video ? '' : esc(W.videoMissing)}</div>
        <label class="pick">${esc(W.choose)}<input type="file" id="p-file" accept="video/*"></label>
      </div>
    </div>
  </section>

  <section>
    <div class="sec-head"><h2>${esc(W.pace)}</h2><span class="muted">${esc(W.paceHint)}</span></div>
    <div class="pace" id="pace"></div>
    <div class="pace-legend">${Object.keys(CFG.colors).map((k) => `<span><i style="background:${CFG.colors[k]}"></i>${esc(lab('sizes', k))}</span>`).join('')}</div>
  </section>

  <section>
    <div class="sec-head"><h2>${esc(W.table)}</h2></div>
    <div class="tools">
      <input type="search" id="q" placeholder="${esc(W.search)}">
      <div class="chips" id="chips"><button class="chip on" data-cat="">${esc(W.all)}</button>${catList.map((c) => `<button class="chip" data-cat="${esc(c.key)}">${esc(lab('cats', c.key))} ${c.count}</button>`).join('')}</div>
      <select id="sort"><option value="time">${esc(W.sortTime)}</option><option value="long">${esc(W.sortLong)}</option><option value="short">${esc(W.sortShort)}</option></select>
      <div class="seg"><button data-view="list" class="on">${esc(W.viewList)}</button><button data-view="cards">${esc(W.viewCards)}</button></div>
      <button class="btn" id="export">${esc(W.export)}</button>
      <span class="count" id="count"></span>
    </div>
    <div id="table"></div>
  </section>

  <details class="sec"><summary>${esc(W.dist)}<span class="muted">${esc(W.distHint)}</span></summary><div class="body dist" id="dist"></div></details>
  ${(DOC.cast || []).length ? `<details class="sec" open><summary>${esc(W.cast)}<span class="muted">${esc(W.castHint)}</span></summary><div class="body cast" id="cast"></div></details>` : ''}
  <details class="sec" ${failed || CFG.hints.length ? 'open' : ''}><summary>${esc(W.quality)}<span class="muted">${esc(W.qualityHint)}</span></summary><div class="body" id="quality"></div></details>
</div>
<div class="lb" id="lb"><img alt=""><div class="cap"><b id="lb-no"></b><span id="lb-hint">${esc(W.lightbox)}</span></div></div>`;

  /* ---------- 标签渲染 ---------- */
  const tags = (s) => [
    s.size ? `<span class="tag size" style="background:${CFG.colors[s.size] || '#888'};${(CFG.depth[s.size] || 0) < 0.4 ? 'color:#201e1d' : ''}">${esc(lab('sizes', s.size))}</span>` : '',
    s.camera ? `<span class="tag cam">${esc(lab('cams', s.camera))}</span>` : '',
    s.category ? `<span class="tag cat">${esc(lab('cats', s.category))}</span>` : '',
    s.transitionIn && s.transitionIn !== 'cut' ? `<span class="tag tr">${esc(lab('trans', s.transitionIn))}</span>` : '',
  ].join('');
  const kf = (s) => ['a', 'b'].map((x) => has(s.id, x)
    ? `<img src="${esc(src(s.id, x))}" alt="${esc(s.id)}${x}" loading="lazy" data-lb="${esc(s.id)}" data-x="${x}">`
    : `<div class="none">${esc(x === 'a' ? W.frameA : W.frameB)}</div>`).join('');
  const sub = (s) => [
    (s.subjects || []).length ? `<b>${esc(W.subjects)}</b> ${esc(s.subjects.map(castName).join('、'))}` : '',
    s.onscreenText ? `<b>${esc(W.text)}</b> ${esc(s.onscreenText)}` : '',
    s.audio ? `<b>${esc(W.audio)}</b> ${esc(s.audio)}` : '',
  ].filter(Boolean).join('<br>');
  const meas = (s) => `${esc(W.motion)} <b>${s.motion ?? '—'}</b>${s.loudness != null ? `<br>${esc(W.loud)} <b>${s.loudness} dB</b>` : ''}`;

  /* ---------- 镜头表 ---------- */
  function filtered() {
    const q = state.q.trim().toLowerCase();
    let rows = SHOTS.filter((s) => {
      if (state.cat && s.category !== state.cat) return false;
      if (state.cast && !(s.subjects || []).includes(state.cast)) return false;
      if (!q) return true;
      const hay = [s.id, s.frame, s.onscreenText, s.audio, s.note, (s.subjects || []).map(castName).join(' '),
        lab('sizes', s.size), lab('cams', s.camera), lab('cats', s.category)].join(' ').toLowerCase();
      return hay.includes(q);
    });
    if (state.sort === 'long') rows = [...rows].sort((a, b) => b.seconds - a.seconds);
    if (state.sort === 'short') rows = [...rows].sort((a, b) => a.seconds - b.seconds);
    return rows;
  }

  function renderTable() {
    const rows = filtered();
    document.getElementById('count').textContent = `${W.showing} ${rows.length} / ${SHOTS.length}`;
    const box = document.getElementById('table');
    if (!rows.length) { box.innerHTML = `<div class="empty">${esc(W.noMatch)}</div>`; return; }
    if (state.view === 'cards') {
      box.innerHTML = `<div class="cards">${rows.map((s) => `
<div class="card ${state.cur === s.id ? 'cur' : ''}" data-row="${esc(s.id)}">
  <div class="kf">${kf(s)}</div>
  <div class="body">
    <div class="no"><button class="jump" data-jump="${esc(s.id)}" style="border:0;background:none;padding:0;font:inherit;color:var(--accent);cursor:pointer">${esc(s.id)} ↗</button><small>${fmt(s.start)} · ${s.seconds}${esc(W.sec)}</small></div>
    <div class="tags">${tags(s)}</div>
    <div>${esc(s.frame || '')}</div>
    ${sub(s) ? `<div class="sub">${sub(s)}</div>` : ''}
    ${s.note ? `<div class="sub" style="color:var(--bad)">${esc(s.note)}</div>` : ''}
    <div class="meas">${meas(s)}</div>
  </div>
</div>`).join('')}</div>`;
      return;
    }
    box.innerHTML = `<table class="list"><thead><tr><th>#</th><th>${esc(W.frameA)} / ${esc(W.frameB)}</th><th>${esc(W.size)} / ${esc(W.camera)} / ${esc(W.category)}</th><th>${esc(W.frame)}</th><th>${esc(W.motion)}</th></tr></thead><tbody>
${rows.map((s) => `<tr class="${state.cur === s.id ? 'cur' : ''}" data-row="${esc(s.id)}">
  <td class="no no-l"><button class="jump" data-jump="${esc(s.id)}">${esc(s.id)} ↗</button><small class="mono">${fmt(s.start)}—${fmt(s.end)}</small><small>${s.seconds} ${esc(W.sec)}</small></td>
  <td class="no-l"><div class="kf">${kf(s)}</div></td>
  <td data-l="${esc(W.size)} / ${esc(W.camera)}">${tags(s)}</td>
  <td class="frame" data-l="${esc(W.frame)}">${esc(s.frame || '')}${sub(s) ? `<div class="sub">${sub(s)}</div>` : ''}${s.note ? `<div class="note">${esc(s.note)}</div>` : ''}</td>
  <td class="meas" data-l="${esc(W.motion)}">${meas(s)}</td>
</tr>`).join('')}</tbody></table>`;
  }

  /* ---------- 节奏带 ---------- */
  const pace = document.getElementById('pace');
  pace.innerHTML = SHOTS.map((s) => `<button data-jump="${esc(s.id)}" title="${esc(s.id)} · ${fmt(s.start)} · ${s.seconds}s · ${esc(lab('sizes', s.size))} / ${esc(lab('cams', s.camera))}" style="flex:${Math.max(0.01, s.seconds)} 1 0;background:${CFG.colors[s.size] || 'var(--surface)'}"></button>`).join('');

  /* ---------- 分布 / 人物 / 质量 ---------- */
  const bars = (title, hint, rows, table, colored) => `<div><h3>${esc(title)}<small>${esc(hint)}</small></h3>${rows.map((r) => {
    const pct = TOTAL ? Math.round(r.seconds / TOTAL * 100) : 0;
    return `<div class="row"><span>${esc(lab(table, r.key))}</span><div class="track"><i class="${colored ? 'size' : ''}" style="width:${pct}%;${colored ? `--c:${CFG.colors[r.key] || 'var(--accent)'}` : ''}"></i></div><span class="n">${r.count} · ${pct}%</span></div>`;
  }).join('')}</div>`;
  document.getElementById('dist').innerHTML = bars(W.size, '', st.sizes, 'sizes', true) + bars(W.category, '', st.categories, 'cats', false) + bars(W.camera, '', st.cameras, 'cams', false);

  const castBox = document.getElementById('cast');
  function renderCast() {
    if (!castBox) return;
    castBox.innerHTML = (DOC.cast || []).map((c) => {
      const n = SHOTS.filter((s) => (s.subjects || []).includes(c.id)).length;
      const p = CFG.portraits[c.id];
      return `<button class="person ${state.cast === c.id ? 'on' : ''}" data-cast="${esc(c.id)}">${p ? `<img src="${esc(src(p, 'a'))}" alt="">` : `<div class="ph">${esc(c.id)}</div>`}<div><b>${esc(c.name || c.id)}</b><small>${esc(c.note || '')}</small><small>${n} ${esc(W.shots)}</small></div></button>`;
    }).join('');
  }
  renderCast();

  document.getElementById('quality').innerHTML = `<ul class="gates">${CFG.gates.map((g) => `<li class="${g.skipped ? 'skip' : g.ok ? 'ok' : 'bad'}"><span class="st">${esc(g.skipped ? W.skip : g.ok ? W.pass : W.fail)}</span><b>${esc(g.label)}</b>${g.skipped ? `<div class="why">${esc(g.skipped)}</div>` : ''}${g.issues.length ? `<ul>${g.issues.map((i) => `<li>${esc(i)}</li>`).join('')}</ul>` : ''}</li>`).join('')}</ul>`
    + (CFG.hints.length ? `<div class="hints"><h3>${esc(W.hints)}</h3>${CFG.hints.map((h) => `<p>${esc(h).replace(/\bS\d{2,}\b/g, (id) => SHOTS.some((s) => s.id === id) ? `<button data-jump="${id}">${id}</button>` : id)}</p>`).join('')}</div>` : '');

  /* ---------- 播放器同步 ---------- */
  const v = document.getElementById('v');
  const pNo = document.getElementById('p-no'), pTime = document.getElementById('p-time'), pTags = document.getElementById('p-tags'),
    pFrame = document.getElementById('p-frame'), pBar = document.getElementById('p-bar'), pStatus = document.getElementById('p-status');
  const shotAt = (t) => SHOTS.find((s) => t >= s.start && t < s.end) || (t >= (SHOTS[SHOTS.length - 1] || {}).end ? SHOTS[SHOTS.length - 1] : null);
  function setCur(id, scroll) {
    if (state.cur === id) return;
    state.cur = id;
    document.querySelectorAll('[data-row]').forEach((el) => el.classList.toggle('cur', el.dataset.row === id));
    pace.querySelectorAll('button').forEach((b) => b.classList.toggle('cur', b.dataset.jump === id));
    const s = SHOTS.find((x) => x.id === id);
    pNo.textContent = s ? s.id : '—';
    pTime.textContent = s ? `${fmt(s.start)} — ${fmt(s.end)} · ${s.seconds} ${W.sec}` : '';
    pTags.innerHTML = s ? tags(s) : '';
    pFrame.textContent = s ? (s.frame || '') : W.noShot;
    if (scroll) { const el = document.querySelector(`[data-row="${id}"]`); if (el) el.scrollIntoView({ block: 'nearest', behavior: 'smooth' }); }
  }
  v.addEventListener('timeupdate', () => {
    const s = shotAt(v.currentTime);
    if (s) { setCur(s.id, false); pBar.style.width = `${Math.min(100, (v.currentTime - s.start) / Math.max(0.01, s.seconds) * 100)}%`; }
  });
  v.addEventListener('loadedmetadata', () => {
    const d = meta.durationSeconds || TOTAL;
    pStatus.textContent = d && Math.abs(v.duration - d) > 1 ? W.mismatch : '';
    pStatus.classList.toggle('warn', !!pStatus.textContent);
  });
  v.addEventListener('error', () => { pStatus.textContent = W.videoMissing; pStatus.classList.add('warn'); });
  document.getElementById('p-file').addEventListener('change', (e) => {
    const f = e.target.files && e.target.files[0];
    if (!f) return;
    v.src = URL.createObjectURL(f);
    pStatus.textContent = '';
    pStatus.classList.remove('warn');
  });
  function jump(id) {
    const s = SHOTS.find((x) => x.id === id);
    if (!s) return;
    setCur(id, true);
    if (v.readyState >= 1 || v.src) { v.currentTime = s.start + 0.05; v.play().catch(() => {}); }
  }

  /* ---------- 事件 ---------- */
  document.addEventListener('click', (e) => {
    const j = e.target.closest('[data-jump]');
    if (j) { jump(j.dataset.jump); return; }
    const chip = e.target.closest('[data-cat]');
    if (chip) { state.cat = chip.dataset.cat; document.querySelectorAll('[data-cat]').forEach((c) => c.classList.toggle('on', c === chip)); renderTable(); return; }
    const seg = e.target.closest('[data-view]');
    if (seg) { state.view = seg.dataset.view; document.querySelectorAll('[data-view]').forEach((c) => c.classList.toggle('on', c === seg)); renderTable(); return; }
    const person = e.target.closest('[data-cast]');
    if (person) { state.cast = state.cast === person.dataset.cast ? '' : person.dataset.cast; renderCast(); renderTable(); return; }
    const im = e.target.closest('[data-lb]');
    if (im) { openLb(im.dataset.lb, im.dataset.x); return; }
    if (e.target.id === 'export') {
      const blob = new Blob([JSON.stringify(DOC, null, 2)], { type: 'application/json' });
      const a = Object.assign(document.createElement('a'), { href: URL.createObjectURL(blob), download: CFG.exportName });
      document.body.appendChild(a); a.click(); a.remove();
    }
  });
  document.getElementById('q').addEventListener('input', (e) => { state.q = e.target.value; renderTable(); });
  document.getElementById('sort').addEventListener('change', (e) => { state.sort = e.target.value; renderTable(); });

  /* ---------- 灯箱 ---------- */
  const lb = document.getElementById('lb'), lbImg = lb.querySelector('img'), lbNo = document.getElementById('lb-no');
  let lbState = null;
  function openLb(id, x) {
    if (!has(id, x)) return;
    lbState = { id, x };
    lbImg.src = src(id, x);
    lbNo.textContent = `${id}${x} · ${x === 'a' ? W.frameA : W.frameB}`;
    lb.classList.add('on');
  }
  lb.addEventListener('click', () => lb.classList.remove('on'));
  document.addEventListener('keydown', (e) => {
    if (!lb.classList.contains('on')) return;
    if (e.key === 'Escape') lb.classList.remove('on');
    if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
      const x = lbState.x === 'a' ? 'b' : 'a';
      if (has(lbState.id, x)) openLb(lbState.id, x);
    }
  });

  renderTable();
  if (SHOTS[0]) setCur(SHOTS[0].id, false);
})();
