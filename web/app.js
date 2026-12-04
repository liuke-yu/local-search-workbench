'use strict';

const $ = (id) => document.getElementById(id);

const state = {
  roots: [],
  currentRoot: null,
  results: [],
  selectedIndex: -1,
  query: '',
  view: null,          // 当前预览上下文
  lastStatus: '',
  pollTimer: null,
};

/* ------------------------------------------------------------ 工具 */
async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { 'Content-Type': 'application/json' },
    ...opts,
  });
  if (!res.ok) {
    let msg = res.statusText;
    try { msg = (await res.json()).detail || msg; } catch (e) { /* ignore */ }
    throw new Error(msg);
  }
  return res.json();
}

function toast(msg, ms = 2200) {
  let el = document.querySelector('.toast');
  if (!el) {
    el = document.createElement('div');
    el.className = 'toast';
    document.body.appendChild(el);
  }
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.remove('show'), ms);
}

function extClass(ext) {
  if (ext === '.pdf') return 'pdf';
  if (['.docx', '.doc'].includes(ext)) return 'word';
  if (['.xlsx', '.xls', '.csv'].includes(ext)) return 'excel';
  if (['.pptx', '.ppt'].includes(ext)) return 'ppt';
  return 'other';
}

function terms(q) {
  if (!q) return [];
  const out = [];
  const cjk = q.match(/[\u3400-\u4dbf\u4e00-\u9fff]+/g) || [];
  const asc = q.match(/[A-Za-z0-9_][A-Za-z0-9_.\-]*/g) || [];
  cjk.forEach((t) => { if (t.length >= 1) out.push(t); });
  asc.forEach((t) => { if (t.length >= 2) out.push(t); });
  return out.length ? out : [q];
}

/** 把 text 按关键词切分，命中处加 <mark>，其余用 textContent 写入（防注入） */
function markInto(parent, text, q) {
  const ts = terms(q);
  if (!ts.length) { parent.textContent = text; return; }
  const lower = text.toLowerCase();
  const ranges = [];
  ts.forEach((t) => {
    const lt = t.toLowerCase();
    let p = 0;
    while (true) {
      const i = lower.indexOf(lt, p);
      if (i < 0) break;
      ranges.push([i, i + lt.length]);
      p = i + lt.length;
    }
  });
  if (!ranges.length) { parent.textContent = text; return; }
  ranges.sort((a, b) => a[0] - b[0]);
  const merged = [];
  for (const r of ranges) {
    const last = merged[merged.length - 1];
    if (last && r[0] <= last[1]) last[1] = Math.max(last[1], r[1]);
    else merged.push([...r]);
  }
  let cursor = 0;
  for (const [s, e] of merged) {
    if (s > cursor) parent.appendChild(document.createTextNode(text.slice(cursor, s)));
    const m = document.createElement('mark');
    m.textContent = text.slice(s, e);
    parent.appendChild(m);
    cursor = e;
  }
  if (cursor < text.length) parent.appendChild(document.createTextNode(text.slice(cursor)));
}

/* ------------------------------------------------------------ 根目录 */
async function loadRoots() {
  const data = await api('/api/roots');
  state.roots = data.roots || [];
  state.currentRoot = data.current_root ? Number(data.current_root) : null;
  if (!state.currentRoot && state.roots.length) {
    state.currentRoot = state.roots[0].id;
  }
  renderRootBtn();
  renderRootMenu();
}

function currentRootObj() {
  return state.roots.find((r) => r.id === state.currentRoot) || null;
}

function renderRootBtn() {
  const r = currentRootObj();
  $('rootBtn').textContent = r ? `📁 ${r.label} ▾` : '📁 未设置根目录 ▾';
}

function rootStatusText(r) {
  if (!r.exists) return ['离线', 'warn'];
  const st = state.lastStatus;
  if (st && st.root_id === r.id && ['scanning', 'indexing'].includes(st.phase)) {
    return [`索引中 ${st.total ? Math.round((st.done + st.skipped) / st.total * 100) : 0}%`, 'warn'];
  }
  if (r.file_count === 0) return ['未索引', 'warn'];
  return [`${r.file_count} 个文件`, 'ok'];
}

function renderRootMenu() {
  const menu = $('rootMenu');
  menu.innerHTML = '';
  state.roots.forEach((r) => {
    const [txt, cls] = rootStatusText(r);
    const item = document.createElement('div');
    item.className = 'rootitem' + (r.id === state.currentRoot ? ' active' : '');
    item.innerHTML = `
      <div class="rmain">
        <div class="rname"></div>
        <div class="rpath"></div>
      </div>
      <div class="rmeta ${cls}"></div>`;
    item.querySelector('.rname').textContent = r.label;
    item.querySelector('.rpath').textContent = r.path;
    item.querySelector('.rmeta').textContent = txt;
    item.onclick = async () => {
      await api(`/api/roots/${r.id}/activate`, { method: 'POST' });
      state.currentRoot = r.id;
      renderRootBtn();
      renderRootMenu();
      menu.classList.add('hidden');
      if (state.query) doSearch();
    };
    menu.appendChild(item);
  });

  const sep = document.createElement('div');
  sep.className = 'sep';
  menu.appendChild(sep);

  [
    ['＋ 添加文件夹…', addRoot, ''],
    ['＋ 添加整个磁盘…', showDrives, ''],
    ['⟳ 重建当前根索引', () => reindexRoot(false), ''],
    ['🔍 识别全部扫描件文字', ocrAll, ''],
    ['⌫ 移除当前根（不删文件）', removeRoot, 'danger'],
  ].forEach(([label, fn, cls]) => {
    const a = document.createElement('div');
    a.className = 'action ' + cls;
    a.textContent = label;
    a.onclick = fn;
    menu.appendChild(a);
  });
}

async function showDrives() {
  const menu = $('rootMenu');
  menu.innerHTML = '<div class="action" style="color:#6b7280;cursor:default">读取磁盘…</div>';
  let drives = [];
  try {
    drives = (await api('/api/drives')).drives || [];
  } catch (e) { /* ignore */ }
  menu.innerHTML = '';
  if (!drives.length) {
    const a = document.createElement('div');
    a.className = 'action';
    a.textContent = '未能读取磁盘，请改用"添加文件夹"';
    a.onclick = () => menu.classList.add('hidden');
    menu.appendChild(a);
    return;
  }
  drives.forEach((d) => {
    const item = document.createElement('div');
    item.className = 'rootitem';
    item.innerHTML = '<div class="rmain"><div class="rname"></div><div class="rpath"></div></div>';
    item.querySelector('.rname').textContent = `${d.label}${d.removable ? '（可移动）' : ''} · ${d.path}`;
    item.querySelector('.rpath').textContent =
      `可用 ${d.free_gb} GB / 共 ${d.total_gb} GB`;
    item.onclick = () => addPathRoot(d.path, true);
    menu.appendChild(item);
  });
  const back = document.createElement('div');
  back.className = 'action';
  back.textContent = '← 返回';
  back.onclick = () => { renderRootMenu(); };
  menu.appendChild(back);
}

async function addPathRoot(path, isDrive) {
  $('rootMenu').classList.add('hidden');
  if (isDrive && !confirm(`将索引整个 ${path}\n\n磁盘很大时首次建立索引会比较久（可随时关闭窗口中断，下次自动续跑）。继续？`)) return;
  try {
    await api('/api/roots', { method: 'POST', body: JSON.stringify({ path, index_now: true }) });
    toast('已添加，正在后台建立索引…');
    await loadRoots();
    pollStatus();
  } catch (e) {
    toast('添加失败：' + e.message, 3500);
  }
}

let pickingFolder = false;

async function addRoot() {
  if (pickingFolder) return;
  $('rootMenu').classList.add('hidden');
  pickingFolder = true;
  toast('请在弹出的窗口中选择文件夹…', 4000);
  let r = null;
  try {
    r = await api('/api/pick-folder', { method: 'POST' });
  } catch (e) {
    r = { error: e.message };
  } finally {
    pickingFolder = false;
  }
  if (!r) return;
  if (r.error) {
    toast('打不开文件夹选择框：' + r.error, 4000);
    return;
  }
  const path = (r.path || '').trim();
  if (!path) return;            // 用户取消，不打扰
  await addPathRoot(path, false);
}

async function ocrAll() {
  $('rootMenu').classList.add('hidden');
  const r = currentRootObj();
  if (!r) return toast('先选择一个根目录');
  if (!confirm(`将对「${r.label}」里所有未识别的扫描件做文字识别（后台运行，可继续用）。\n\n识别过的文件不会重复处理。继续？`)) return;
  try {
    const res = await api(`/api/roots/${r.id}/ocr-all`, { method: 'POST' });
    if (!res.queued) {
      toast(res.candidates ? '这些扫描件都已识别过' : '该目录下没有待识别的扫描件');
      return;
    }
    toast(`已排入 ${res.queued} 个文件（约 ${res.pages} 页），后台识别中…`, 4000);
    startPolling();
  } catch (e) {
    toast('提交失败：' + e.message);
  }
}

async function reindexRoot(full) {
  $('rootMenu').classList.add('hidden');
  const r = currentRootObj();
  if (!r) return toast('先选择一个根目录');
  if (full && !confirm('重建索引会清空该根的现有索引（不动原始文件），继续？')) return;
  try {
    await api(`/api/roots/${r.id}/index?full=${full ? 1 : 0}`, { method: 'POST' });
    toast('索引任务已启动');
    pollStatus();
  } catch (e) {
    toast('启动失败：' + e.message);
  }
}

async function removeRoot() {
  $('rootMenu').classList.add('hidden');
  const r = currentRootObj();
  if (!r) return;
  if (!confirm(`确定移除「${r.label}」的索引？\n\n只删除索引数据，不会删除任何原始文件。`)) return;
  await api(`/api/roots/${r.id}`, { method: 'DELETE' });
  toast('已移除索引');
  state.currentRoot = null;
  await loadRoots();
}

/* ------------------------------------------------------------ 检索 */
async function doSearch() {
  const q = $('q').value.trim();
  state.query = q;
  if (!q) {
    state.results = [];
    renderResults();
    return;
  }
  $('resHead').textContent = '检索中…';
  const ext = $('extFilter').value;
  const params = new URLSearchParams({ q, limit: '40' });
  if (state.currentRoot) params.set('root', state.currentRoot);
  if (ext) params.set('ext', ext);
  try {
    const data = await api('/api/search?' + params.toString());
    state.results = data.items || [];
    state.selectedIndex = -1;
    renderResults(data);
  } catch (e) {
    $('resHead').textContent = '检索失败：' + e.message;
  }
}

function renderResults(data) {
  const box = $('results');
  box.innerHTML = '';
  if (!state.results.length) {
    $('resHead').textContent = state.query ? '没有找到匹配文件' : '尚未检索';
    box.innerHTML = '<div class="empty">换个关键词试试，或检查根目录索引状态</div>';
    return;
  }
  const head = data
    ? `${data.total} 个文件 · ${data.took_ms} ms${data.mode === 'like' ? ' · 短词模式' : ''}`
    : `${state.results.length} 个文件`;
  $('resHead').textContent = head;

  state.results.forEach((item, idx) => {
    const card = document.createElement('div');
    card.className = 'rescard';
    card.dataset.idx = idx;

    const name = document.createElement('div');
    name.className = 'resname';
    name.textContent = item.name;
    card.appendChild(name);

    const path = document.createElement('div');
    path.className = 'respath';
    path.textContent = item.rel_path;
    card.appendChild(path);

    if (item.match_kind === 'filename') {
      const t = document.createElement('div');
      t.className = 'reshit';
      t.textContent = '文件名命中（未索引正文或正文无此词）';
      card.appendChild(t);
    } else {
      item.hits.forEach((h, hi) => {
        const row = document.createElement('div');
        row.className = 'reshit';
        const tag = document.createElement('span');
        tag.className = 'restag ' + extClass(item.ext);
        const approx = item.match_kind === 'ocr_fuzzy' || h.approx;
        tag.textContent = (approx ? '近似 · ' : '')
          + h.label + (h.count > 1 ? ` · ${h.count}处` : '');
        row.appendChild(tag);
        markInto(row, h.snippet.before + h.snippet.match + h.snippet.after, state.query);
        row.onclick = (ev) => {
          ev.stopPropagation();
          selectResult(idx, h.no);
        };
        card.appendChild(row);
      });
    }

    card.onclick = () => selectResult(idx, item.hits.length ? item.hits[0].no : null);
    box.appendChild(card);
  });
}

/* ------------------------------------------------------------ 预览 */
async function selectResult(idx, unitNo) {
  state.selectedIndex = idx;
  document.querySelectorAll('.rescard').forEach((el) => {
    el.classList.toggle('selected', Number(el.dataset.idx) === idx);
  });
  const item = state.results[idx];
  if (!item) return;
  renderInfo(item);
  await openView(item, unitNo || 1);
}

async function openView(item, unitNo) {
  const q = state.query;
  const scale = 1.5;
  try {
    const v = await api(`/api/view/${item.file_id}/${unitNo}?scale=${scale}&q=${encodeURIComponent(q)}`);
    state.view = { item, unitNo, scale, data: v };
    renderPreview(item, v, unitNo, q);
  } catch (e) {
    $('preview').innerHTML = `<div class="empty">预览失败：${e.message}</div>`;
  }
}

function renderPreview(item, v, unitNo, q) {
  const bar = $('pvToolbar');
  const body = $('preview');
  bar.innerHTML = '';
  body.innerHTML = '';

  const title = document.createElement('div');
  title.className = 'resname';
  title.textContent = item.name;
  bar.appendChild(title);
  const sp = document.createElement('div');
  sp.className = 'spacer';
  bar.appendChild(sp);

  if (v.ocr && !v.ocr.done) {
    const badge = document.createElement('span');
    badge.className = 'ocrbar';
    badge.textContent = v.ocr.submitted ? '已排入识别队列…' : '正在识别…';
    bar.appendChild(badge);
    pollOcr(item, unitNo, badge, 0);
  } else if (v.ocr && v.ocr.done) {
    const badge = document.createElement('span');
    badge.className = 'ocrbar ok';
    badge.textContent = '文字已识别';
    bar.appendChild(badge);
  }

  if (v.type === 'pdf') {
    const row = document.createElement('div');
    row.className = 'pagerow';
    row.innerHTML = `
      <button id="pvPrev">‹</button>
      <input id="pvPage" value="${unitNo}">
      <span style="color:#6b7280;font-size:12px">/ ${v.page_count}</span>
      <button id="pvNext">›</button>`;
    bar.appendChild(row);

    const wrap = document.createElement('div');
    wrap.className = 'pdfwrap';
    // 按预览区宽度等比缩放，避免出现横向滚动条
    const avail = Math.max(240, body.clientWidth - 56);
    const k = Math.min(1, avail / v.width);
    wrap.style.width = Math.round(v.width * k) + 'px';
    wrap.style.height = Math.round(v.height * k) + 'px';
    const img = document.createElement('img');
    img.src = v.image_url + '&t=' + Date.now();
    wrap.appendChild(img);
    v.quads.forEach((qd, i) => {
      const d = document.createElement('div');
      d.className = 'quad' + (i === 0 ? ' first' : '');
      d.style.left = (qd[0] * k) + 'px';
      d.style.top = (qd[1] * k) + 'px';
      d.style.width = Math.max(2, qd[2] * k) + 'px';
      d.style.height = Math.max(2, qd[3] * k) + 'px';
      wrap.appendChild(d);
    });
    body.appendChild(wrap);
    // 滚动到第一处命中
    if (v.quads.length) {
      const f = v.quads[0];
      setTimeout(() => {
        body.scrollTop = Math.max(0, f[1] * k - body.clientHeight / 3);
      }, 20);
    }

    if (!v.quads.length && q) {
      const n = document.createElement('div');
      n.className = 'empty';
      n.textContent = '该页已定位，但未能标出精确位置（文本层异常），请在页内查找关键词。';
      body.appendChild(n);
    }

    const go = (n) => {
      const target = Math.min(Math.max(1, n), v.page_count);
      openView(item, target);
    };
    $('pvPrev').onclick = () => go(unitNo - 1);
    $('pvNext').onclick = () => go(unitNo + 1);
    $('pvPage').onchange = (e) => go(parseInt(e.target.value || '1', 10));
    setTimeout(() => body.scrollTop = 0, 0);
    return;
  }

  if (v.type === 'xlsx') {
    const info = document.createElement('span');
    info.style.fontSize = '12px';
    info.style.color = '#6b7280';
    info.textContent = `工作表 ${v.sheet}（共 ${v.sheet_count} 个）`;
    bar.appendChild(info);

    const table = document.createElement('table');
    table.className = 'sheet';
    const firstRow = v.rows[0];
    if (firstRow) {
      const thead = document.createElement('thead');
      const tr = document.createElement('tr');
      const th0 = document.createElement('th');
      th0.textContent = '#';
      tr.appendChild(th0);
      firstRow.cells.forEach((c) => {
        const th = document.createElement('th');
        th.textContent = c.ref.replace(/[0-9]/g, '');
        tr.appendChild(th);
      });
      thead.appendChild(tr);
      table.appendChild(thead);
    }
    const tbody = document.createElement('tbody');
    let firstHit = null;
    v.rows.forEach((r) => {
      const tr = document.createElement('tr');
      const th = document.createElement('th');
      th.textContent = r.no;
      tr.appendChild(th);
      r.cells.forEach((c) => {
        const td = document.createElement('td');
        markInto(td, c.text, q);
        if (/<mark/i.test(td.innerHTML)) {
          td.classList.add('hit');
          if (!firstHit) firstHit = td;
        }
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    body.appendChild(table);
    if (firstHit) setTimeout(() => firstHit.scrollIntoView({ block: 'center' }), 30);
    return;
  }

  if (v.type === 'pptx') {
    const s = v.slide || { text: '' };
    const p = document.createElement('div');
    p.className = 'para hit';
    markInto(p, s.text || '（本页无文字）', q);
    body.appendChild(p);
    return;
  }

  // docx / 纯文本
  const units = v.units || [];
  units.forEach((u) => {
    const p = document.createElement('div');
    p.className = 'para' + (u.no === unitNo ? ' hit' : '');
    const label = document.createElement('span');
    label.className = 'plabel';
    label.textContent = u.label;
    p.appendChild(label);
    markInto(p, u.text, q);
    body.appendChild(p);
  });
  const target = body.querySelector('.para.hit');
  if (target) setTimeout(() => target.scrollIntoView({ block: 'center' }), 30);
}

/* ------------------------------------------------------------ OCR 进度 */
async function pollOcr(item, unitNo, el, n) {
  if (n > 600) { el.textContent = '识别超时，请稍后重试'; return; }
  let st;
  try { st = await api('/api/ocr/status'); } catch (e) { return; }
  if (!st.available) {
    el.textContent = '本机未安装中文 OCR 组件';
    el.classList.add('warn');
    return;
  }
  if (st.active_ids && st.active_ids.includes(item.file_id)) {
    el.textContent = `识别中 ${st.page}/${st.total} 页`;
  } else if (st.pending > 0) {
    el.textContent = `排队中（前面还有 ${st.pending} 个）`;
  } else {
    el.textContent = '识别完成';
    el.classList.add('ok');
    await openView(item, unitNo);       // 重新加载，带上 OCR 高亮
    doSearch();                          // 让该文件能按正文被搜到
    return;
  }
  setTimeout(() => pollOcr(item, unitNo, el, n + 1), 900);
}

/* ------------------------------------------------------------ 右栏信息 */
function renderInfo(item) {
  const box = $('info');
  const kindMap = {
    text: ['可检索正文', 'ok'], mixed: ['部分页含图', 'warn'],
    scanned: ['扫描件（未 OCR）', 'warn'],
    scanned_ocr: ['扫描件（已 OCR）', 'ok'],
    drawing: ['图纸（仅索引文件名）', 'warn'],
    oversize: ['超大文件（仅索引文件名）', 'warn'],
    binary: ['仅文件名', 'warn'],
  };
  const [kt, kc] = kindMap[item.doc_kind] || ['未知', 'warn'];
  const ocrNote = item.doc_kind === 'scanned_ocr'
    ? '<span class="badge warn">OCR 识别，个别字可能不准</span>' : '';
  box.innerHTML = `
    <div class="kv"><div class="k">文件名</div><div class="v" id="iName"></div></div>
    <div class="kv"><div class="k">相对路径</div><div class="v" id="iPath"></div></div>
    <div class="kv"><div class="k">状态</div><div class="v"><span class="badge ${kc}">${kt}</span> ${ocrNote}</div></div>
    <div class="kv"><div class="k">规模</div><div class="v">${item.pages || 0} 单位 · ${(item.chars || 0).toLocaleString()} 字</div></div>
    <div class="btnrow">
      <button class="btn primary" id="iOpen">用默认程序打开</button>
      <button class="btn" id="iReveal">在资源管理器中定位</button>
      <button class="btn" id="iReindex">重建此文件索引</button>
      ${item.doc_kind === 'scanned' || item.doc_kind === 'scanned_ocr'
        ? '<button class="btn" id="iOcr">重新识别文字（OCR）</button>' : ''}
    </div>`;
  box.querySelector('#iName').textContent = item.name;
  box.querySelector('#iPath').textContent = item.rel_path;

  box.querySelector('#iOpen').onclick = async () => {
    try { await api(`/api/file/${item.file_id}/open`, { method: 'POST' }); }
    catch (e) { toast('打开失败：' + e.message); }
  };
  box.querySelector('#iReveal').onclick = async () => {
    try { await api(`/api/file/${item.file_id}/reveal`, { method: 'POST' }); }
    catch (e) { toast('定位失败：' + e.message); }
  };
  box.querySelector('#iReindex').onclick = async () => {
    try {
      const r = await api(`/api/file/${item.file_id}/reindex`, { method: 'POST' });
      toast(r.ok ? `已重建：${r.pages} 单位 / ${r.chars} 字` : '重建失败：' + r.error);
    } catch (e) { toast('重建失败：' + e.message); }
  };
  const ocrBtn = box.querySelector('#iOcr');
  if (ocrBtn) {
    ocrBtn.onclick = async () => {
      try {
        await api(`/api/file/${item.file_id}/ocr`, { method: 'POST' });
        toast('已排入识别队列');
      } catch (e) { toast('提交失败：' + e.message); }
    };
  }
}

/* ------------------------------------------------------------ 状态轮询 */
async function pollStatus() {
  try {
    const st = await api('/api/status');
    const ocr = await api('/api/ocr/status').catch(() => null);
    const changed = st.phase !== state.lastStatus;
    state.lastStatus = st.phase;
    const el = $('status');
    const ocrBusy = !!(ocr && (ocr.active || ocr.pending));
    if (['scanning', 'indexing'].includes(st.phase)) {
      el.className = 'status busy';
      el.textContent = st.phase === 'scanning'
        ? '扫描目录中…'
        : `索引中 ${st.done + st.skipped}/${st.total} · ${st.current || ''}`;
    } else if (st.phase === 'done') {
      el.className = ocrBusy ? 'status busy' : 'status';
      el.textContent = ocrBusy
        ? (ocr.active ? `识别文字：${ocr.active} 个文件 · ${ocr.page}/${ocr.total} 页 · 排队 ${ocr.pending}`
                      : `文字识别排队 ${ocr.pending} 个`)
        : (st.message || '索引完成');
      if (changed) { await loadRoots(); }
    } else if (st.phase === 'error') {
      el.className = 'status';
      el.textContent = '索引出错：' + (st.message || '');
    } else if (ocrBusy) {
      el.className = 'status busy';
      el.textContent = ocr.active
        ? `识别文字：${ocr.active} 个文件 · ${ocr.page}/${ocr.total} 页 · 排队 ${ocr.pending}`
        : `文字识别排队 ${ocr.pending} 个`;
    } else {
      el.className = 'status';
      const r = currentRootObj();
      el.textContent = r ? `${r.label} · ${r.file_count} 个文件` : '未设置根目录';
    }
    // 索引与 OCR 都空闲时才停止轮询
    if (!ocrBusy && (st.phase === 'done' || st.phase === 'error')) {
      if (state.pollTimer) {
        clearInterval(state.pollTimer);
        state.pollTimer = null;
      }
    }
  } catch (e) { /* ignore */ }
}

function startPolling() {
  if (state.pollTimer) return;
  state.pollTimer = setInterval(pollStatus, 1500);
}

/* ------------------------------------------------------------ 事件绑定 */
function bind() {
  $('btnSearch').onclick = () => { doSearch(); };
  $('q').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') doSearch();
  });
  $('extFilter').onchange = () => { if (state.query) doSearch(); };
  $('rootBtn').onclick = (e) => {
    e.stopPropagation();
    renderRootMenu();
    $('rootMenu').classList.toggle('hidden');
  };
  document.addEventListener('click', (e) => {
    if (!$('rootMenu').contains(e.target) && e.target !== $('rootBtn')) {
      $('rootMenu').classList.add('hidden');
    }
  });
  document.addEventListener('keydown', (e) => {
    if (e.ctrlKey && e.key.toLowerCase() === 'k') {
      e.preventDefault();
      $('q').focus();
      $('q').select();
    }
    if (e.key === 'ArrowDown' && document.activeElement !== $('q')) {
      e.preventDefault();
      const n = Math.min(state.selectedIndex + 1, state.results.length - 1);
      if (n >= 0) selectResult(n, state.results[n].hits[0]?.no || 1);
    }
    if (e.key === 'ArrowUp' && document.activeElement !== $('q')) {
      e.preventDefault();
      const n = Math.max(state.selectedIndex - 1, 0);
      selectResult(n, state.results[n].hits[0]?.no || 1);
    }
  });
}

/* ------------------------------------------------------------ 启动 */
(async function boot() {
  bind();
  try {
    await loadRoots();
  } catch (e) {
    toast('加载根目录失败：' + e.message, 4000);
  }
  await pollStatus();
  startPolling();
  const st = await api('/api/status').catch(() => null);
  if (st && ['scanning', 'indexing'].includes(st.phase)) startPolling();

  // 支持 ?q=关键词&root=根ID 直接打开结果
  const params = new URLSearchParams(location.search);
  const qp = params.get('q');
  const rp = params.get('root');
  if (rp && state.roots.some((r) => r.id === Number(rp))) {
    state.currentRoot = Number(rp);
    renderRootBtn();
  }
  if (qp) {
    $('q').value = qp;
    doSearch();
  } else {
    $('q').focus();
  }
})();
