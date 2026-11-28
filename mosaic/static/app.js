'use strict';

const CFG = window.MOSAIC_CONFIG || { maxWall: 4000, maxColour: 1000000 };

const state = {
  walls: [],
  wall: null,
  selection: null,
  view: 'errors',
  errors: [],
  designRegions: [],
  builtRegions: [],
  orders: [],
  pendingRect: null,
  loading: 0
};

const $ = (id) => document.getElementById(id);

function toast(message, isError) {
  const el = $('toast');
  el.textContent = message;
  el.classList.remove('hidden');
  el.classList.toggle('error', !!isError);
  clearTimeout(toast._timer);
  toast._timer = setTimeout(() => el.classList.add('hidden'), 4200);
}

async function api(method, path, body) {
  const opts = { method, headers: { 'Accept': 'application/json' } };
  if (body !== undefined) {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(path, opts);
  let data = null;
  try { data = await res.json(); } catch (e) { /* non-JSON */ }
  if (!res.ok || !data || data.ok === false) {
    const msg = (data && data.error) || `请求失败（${res.status}）`;
    throw new Error(msg);
  }
  return data;
}

function colourFor(colour) {
  if (colour === null || colour === undefined) return '#c9bfb4';
  const hue = (colour * 137.508) % 360;
  const sat = 46 + (colour % 5) * 4;
  const light = 44 + (colour % 3) * 5;
  return `hsl(${hue.toFixed(1)} ${sat}% ${light}%)`;
}

function inkFor(colour) {
  if (colour === null || colour === undefined) return '#8a7f74';
  const hue = (colour * 137.508) % 360;
  // Lightness ~44-54%: dark text is readable on all generated swatches.
  return '#1b1713';
}

function swatch(colour) {
  const span = document.createElement('span');
  span.className = 'swatch';
  span.style.background = colourFor(colour);
  return span;
}

function fmt(n) {
  return (n || 0).toLocaleString('zh-CN');
}

function descriptiveLabel(rect, prefix) {
  const x0 = Array.isArray(rect) ? rect[0] : rect.x0;
  const y0 = Array.isArray(rect) ? rect[1] : rect.y0;
  const x1 = Array.isArray(rect) ? rect[2] : rect.x1;
  const y1 = Array.isArray(rect) ? rect[3] : rect.y1;
  return `${prefix} x ${x0}–${x1}, y ${y0}–${y1}`;
}

function windowLabel(w) {
  if (!w) return '';
  const [x0, y0, x1, y1] = Array.isArray(w)
    ? w
    : [w.x0, w.y0, w.x1, w.y1];
  return `x ${x0}–${x1}, y ${y0}–${y1}`;
}

// ------------------------------------------------------------------ wall list

async function loadWalls() {
  const data = await api('GET', '/api/walls');
  state.walls = data.walls;
  const sel = $('wall-select');
  const previous = state.wall ? state.wall.id : Number(sel.value);
  sel.innerHTML = '';
  if (state.walls.length === 0) {
    const opt = document.createElement('option');
    opt.value = '';
    opt.textContent = '尚无墙面';
    sel.appendChild(opt);
  }
  for (const w of state.walls) {
    const opt = document.createElement('option');
    opt.value = String(w.id);
    opt.textContent = `${w.name || '未命名'} · ${w.width}×${w.height}`;
    sel.appendChild(opt);
  }
  if (previous && state.walls.some((w) => w.id === previous)) {
    sel.value = String(previous);
    await selectWall(previous, { keepSelection: true });
  } else if (state.walls.length) {
    sel.value = String(state.walls[state.walls.length - 1].id);
    await selectWall(state.walls[state.walls.length - 1].id);
  } else {
    state.wall = null;
    renderAll();
  }
}

async function selectWall(wallId, opts = {}) {
  const detail = await api('GET', `/api/walls/${wallId}`);
  state.wall = detail.wall;
  state.orders = [];
  state.errors = [];
  state.designRegions = [];
  state.builtRegions = [];
  if (!opts.keepSelection) state.selection = null;
  $('wall-select').value = String(wallId);
  $('wall-width').value = state.wall.width;
  $('wall-height').value = state.wall.height;
  $('wall-name').value = state.wall.name || '';
  syncRectInputs();
  renderAll();
  await Promise.all([refreshErrors(), loadOrders()]);
}

async function refreshErrors() {
  if (!state.wall) return;
  const data = await api('GET', `/api/walls/${state.wall.id}/mismatches`);
  state.errors = data.cells;
  if (state.view === 'errors') renderCanvas();
  renderLegend();
}

async function refreshLayer(layer) {
  if (!state.wall) return;
  const data = await api('GET', `/api/walls/${state.wall.id}/regions?layer=${layer}`);
  if (layer === 'design') state.designRegions = data.regions;
  else state.builtRegions = data.regions;
  if (state.view === layer) renderCanvas();
}

async function loadOrders() {
  if (!state.wall) return;
  const data = await api('GET', `/api/walls/${state.wall.id}/orders`);
  state.orders = data.orders;
  renderOrders();
}

// -------------------------------------------------------------------- canvas

function canvasGeometry() {
  const wrap = document.querySelector('.canvas-wrap');
  const wall = state.wall;
  const maxW = Math.max(320, wrap.clientWidth - 2 || 900);
  // Reserve room for the toolbar and legend so the whole panel fits a
  // typical laptop viewport without the canvas hiding under the fold.
  const maxH = Math.max(280, window.innerHeight - 250);
  let cssW;
  let cssH;
  if (!wall) {
    cssW = maxW;
    cssH = 480;
  } else {
    const aspect = wall.width / wall.height;
    cssW = maxW;
    cssH = cssW / aspect;
    if (cssH > maxH) {
      cssH = maxH;
      cssW = cssH * aspect;
    }
    if (wall.width <= 60 && wall.height <= 60) {
      const unit = Math.max(6, Math.min(
        26,
        Math.floor(maxW / wall.width),
        Math.floor(maxH / wall.height)
      ));
      cssW = wall.width * unit;
      cssH = wall.height * unit;
    }
  }
  cssW = Math.round(cssW);
  cssH = Math.round(cssH);
  return { cssW, cssH };
}

function renderCanvas() {
  const canvas = $('wall-canvas');
  const wrap = document.querySelector('.canvas-wrap');
  const geo = canvasGeometry();
  const dpr = window.devicePixelRatio || 1;
  canvas.style.width = geo.cssW + 'px';
  canvas.style.height = geo.cssH + 'px';
  canvas.width = Math.round(geo.cssW * dpr);
  canvas.height = Math.round(geo.cssH * dpr);
  const ctx = canvas.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, geo.cssW, geo.cssH);

  if (!state.wall) {
    $('canvas-empty').classList.remove('hidden');
    $('wall-size').textContent = '—';
    return;
  }
  $('canvas-empty').classList.add('hidden');
  $('wall-size').textContent = `${state.wall.width}×${state.wall.height} 砖`;

  const scale = Math.min(geo.cssW / state.wall.width, geo.cssH / state.wall.height);
  const offX = (geo.cssW - state.wall.width * scale) / 2;
  const offY = (geo.cssH - state.wall.height * scale) / 2;
  state._geo = { scale, offX, offY, cssW: geo.cssW, cssH: geo.cssH };

  ctx.fillStyle = '#fffdf8';
  ctx.fillRect(offX, offY, state.wall.width * scale, state.wall.height * scale);

  let rects = [];
  if (state.view === 'errors') rects = state.errors;
  else if (state.view === 'design') rects = state.designRegions;
  else rects = state.builtRegions;

  for (const r of rects) {
    if (r.colour === null || r.colour === undefined) continue;
    ctx.fillStyle = colourFor(r.colour);
    const x = offX + r.x0 * scale;
    const y = offY + r.y0 * scale;
    const w = Math.max((r.x1 - r.x0 + 1) * scale, 0.7);
    const h = Math.max((r.y1 - r.y0 + 1) * scale, 0.7);
    ctx.fillRect(x, y, w, h);
  }

  if (scale >= 10) {
    ctx.strokeStyle = 'rgba(43,39,35,.13)';
    ctx.lineWidth = 1;
    for (let x = 0; x <= state.wall.width; x++) {
      const px = offX + x * scale;
      ctx.beginPath(); ctx.moveTo(px, offY);
      ctx.lineTo(px, offY + state.wall.height * scale); ctx.stroke();
    }
    for (let y = 0; y <= state.wall.height; y++) {
      const py = offY + y * scale;
      ctx.beginPath(); ctx.moveTo(offX, py);
      ctx.lineTo(offX + state.wall.width * scale, py); ctx.stroke();
    }
  }

  ctx.strokeStyle = 'rgba(43,39,35,.35)';
  ctx.lineWidth = 1;
  ctx.strokeRect(offX + .5, offY + .5, state.wall.width * scale, state.wall.height * scale);

  const sel = state.selection || state.pendingRect;
  if (sel) {
    const x = offX + sel.x0 * scale;
    const y = offY + sel.y0 * scale;
    const w = (sel.x1 - sel.x0 + 1) * scale;
    const h = (sel.y1 - sel.y0 + 1) * scale;
    ctx.save();
    ctx.strokeStyle = '#b5451f';
    ctx.lineWidth = 2;
    ctx.setLineDash([5, 4]);
    ctx.strokeRect(x, y, w, h);
    ctx.fillStyle = 'rgba(181,69,31,.16)';
    ctx.fillRect(x, y, w, h);
    ctx.restore();
  }
}

function brickAt(clientX, clientY) {
  if (!state._geo || !state.wall) return null;
  const canvas = $('wall-canvas');
  const rect = canvas.getBoundingClientRect();
  const px = clientX - rect.left;
  const py = clientY - rect.top;
  const { scale, offX, offY } = state._geo;
  if (px < offX || py < offY) return null;
  if (px > offX + state.wall.width * scale || py > offY + state.wall.height * scale) return null;
  const x = Math.min(state.wall.width - 1, Math.max(0, Math.floor((px - offX) / scale)));
  const y = Math.min(state.wall.height - 1, Math.max(0, Math.floor((py - offY) / scale)));
  return { x, y };
}

let dragStart = null;
let dragging = false;

function updateCursorReadout(ev) {
  const b = brickAt(ev.clientX, ev.clientY);
  $('cursor-readout').textContent = b ? `砖 (${b.x}, ${b.y})` : '';
}

function normaliseRect(a, b) {
  return {
    x0: Math.min(a.x, b.x), y0: Math.min(a.y, b.y),
    x1: Math.max(a.x, b.x), y1: Math.max(a.y, b.y)
  };
}

function syncRectInputs(rect) {
  const r = rect || state.selection;
  if (!r) return;
  $('rect-x0').value = r.x0;
  $('rect-y0').value = r.y0;
  $('rect-x1').value = r.x1;
  $('rect-y1').value = r.y1;
}

function selectionFromInputs() {
  const vals = ['rect-x0', 'rect-y0', 'rect-x1', 'rect-y1'].map((id) => $(id).value);
  if (vals.some((v) => v === '')) return null;
  const [x0, y0, x1, y1] = vals.map(Number);
  if (![x0, y0, x1, y1].every(Number.isInteger)) return null;
  if (x0 > x1 || y0 > y1) return null;
  return { x0, y0, x1, y1 };
}

function initCanvas() {
  const canvas = $('wall-canvas');
  const wrap = document.querySelector('.canvas-wrap');

  canvas.addEventListener('pointerdown', (ev) => {
    if (!state.wall) return;
    const b = brickAt(ev.clientX, ev.clientY);
    if (!b) return;
    dragStart = b;
    dragging = true;
    state.pendingRect = { x0: b.x, y0: b.y, x1: b.x, y1: b.y };
    canvas.setPointerCapture(ev.pointerId);
    renderCanvas();
  });

  canvas.addEventListener('pointermove', (ev) => {
    updateCursorReadout(ev);
    if (!dragging || !state.wall) return;
    const b = brickAt(ev.clientX, ev.clientY);
    if (!b) return;
    state.pendingRect = normaliseRect(dragStart, b);
    renderCanvas();
  });

  const finish = () => {
    if (!dragging) return;
    dragging = false;
    const rect = state.pendingRect;
    state.pendingRect = null;
    const mode = $('draw-mode').value;
    if (!rect) { renderCanvas(); return; }
    if (mode === 'select') {
      state.selection = rect;
      syncRectInputs(rect);
      renderCanvas();
      toast(`已圈选 ${windowLabel(rect)}`);
    } else {
      // A drag always records the rectangle, even a single-brick tap.
      state.selection = rect;
      syncRectInputs(rect);
      renderCanvas();
      try {
        const colour = parseColourInput();
        submitRect(rect, currentLayer(), colour).catch(handleError);
      } catch (err) { handleError(err); }
    }
    dragStart = null;
  };
  canvas.addEventListener('pointerup', finish);
  canvas.addEventListener('pointercancel', () => { dragging = false; state.pendingRect = null; renderCanvas(); });
  canvas.addEventListener('pointerleave', () => { $('cursor-readout').textContent = ''; });

  const relayout = () => {
    clearTimeout(renderCanvas._t);
    renderCanvas._t = setTimeout(renderCanvas, 120);
  };
  window.addEventListener('resize', relayout);
  if (typeof ResizeObserver !== 'undefined') {
    new ResizeObserver(relayout).observe(wrap);
  }
}

function currentLayer() {
  const checked = document.querySelector('input[name="layer"]:checked');
  return checked ? checked.value : 'design';
}

function parseColourInput() {
  const raw = $('colour-input').value.trim();
  if (raw === '') return null;
  const n = Number(raw);
  if (!Number.isInteger(n) || n < 0 || n > CFG.maxColour) {
    throw new Error(`色号必须是 0–${CFG.maxColour} 的整数`);
  }
  return n;
}

async function submitRect(rect, layer, colour) {
  if (!state.wall) throw new Error('请先选择墙面');
  await api('POST', `/api/walls/${state.wall.id}/regions`, {
    layer,
    regions: [{ colour, ...rect }]
  });
  toast(`已登记${layer === 'design' ? '图样' : '实铺'}矩形 ${windowLabel(rect)}`);
  await afterChange();
}

async function afterChange() {
  await Promise.all([refreshErrors(), loadOrders()]);
  if (state.view === 'design') await refreshLayer('design');
  if (state.view === 'built') await refreshLayer('built');
}

function handleError(err) {
  toast(err.message || String(err), true);
}

// -------------------------------------------------------------------- stats

function renderStats(data, scope) {
  const box = $('stats-box');
  box.classList.remove('empty');
  box.innerHTML = '';
  const num = document.createElement('div');
  num.className = 'big-number';
  num.textContent = fmt(data.wrong_bricks);
  box.appendChild(num);
  const line = document.createElement('div');
  line.className = 'stat-line';
  line.textContent = `${scope}错色砖 · 设计定色 ${fmt(data.design_bricks)} 砖 · 未铺 ${fmt(data.unpainted_bricks)} 砖`;
  box.appendChild(line);
  if (data.by_colour && data.by_colour.length) {
    const chips = document.createElement('div');
    chips.className = 'chips';
    for (const item of data.by_colour) {
      const chip = document.createElement('span');
      chip.className = 'chip';
      chip.appendChild(swatch(item.colour));
      chip.appendChild(document.createTextNode(`${item.colour} 号 · ${fmt(item.bricks)} 砖`));
      chips.appendChild(chip);
    }
    box.appendChild(chips);
  }
}

async function statsFull() {
  if (!state.wall) return toast('请先选择墙面', true);
  $('stats-full').disabled = true;
  try {
    const data = await api('GET', `/api/walls/${state.wall.id}/stats`);
    renderStats(data, '整墙');
  } catch (err) { handleError(err); }
  finally { $('stats-full').disabled = false; }
}

async function statsSelection() {
  if (!state.wall) return toast('请先选择墙面', true);
  const sel = state.selection || selectionFromInputs();
  if (!sel) return toast('请先圈选区域', true);
  $('stats-selection').disabled = true;
  try {
    const q = `x0=${sel.x0}&y0=${sel.y0}&x1=${sel.x1}&y1=${sel.y1}`;
    const data = await api('GET', `/api/walls/${state.wall.id}/stats?${q}`);
    renderStats(data, descriptiveLabel(sel, '圈选区'));
  } catch (err) { handleError(err); }
  finally { $('stats-selection').disabled = false; }
}

// -------------------------------------------------------------------- orders

function renderOrders() {
  const box = $('orders-list');
  box.innerHTML = '';
  if (!state.orders.length) {
    box.className = 'orders empty';
    box.textContent = '暂无工单';
    return;
  }
  box.className = 'orders';
  for (const order of state.orders.slice().reverse()) {
    const card = document.createElement('div');
    card.className = `order-card ${order.status}`;
    const head = document.createElement('div');
    head.className = 'order-head';
    const strong = document.createElement('strong');
    strong.textContent = `返工单 #${order.id}`;
    head.appendChild(strong);
    const badge = document.createElement('span');
    badge.className = `badge ${order.status}`;
    badge.textContent = order.status === 'open' ? '待完工' : '已完工';
    head.appendChild(badge);
    card.appendChild(head);
    const meta = document.createElement('div');
    meta.className = 'order-meta';
    meta.textContent = `${windowLabel(order)} · ${fmt(order.tiles)} 砖 · 共 ${order.items.length} 个格区`;
    card.appendChild(meta);

    const items = document.createElement('div');
    items.className = 'order-items';
    const shown = order.items.slice(0, 12);
    for (const it of shown) {
      const line = document.createElement('div');
      line.className = 'order-item';
      line.appendChild(swatch(it.colour));
      const text = document.createElement('span');
      text.textContent = `换 ${it.colour} 号色 · ${fmt(it.bricks)} 砖 · 格区 (${it.x0},${it.y0})–(${it.x1},${it.y1})`;
      line.appendChild(text);
      items.appendChild(line);
    }
    if (order.items.length > shown.length) {
      const more = document.createElement('div');
      more.className = 'order-item';
      more.textContent = `…另有 ${order.items.length - shown.length} 个格区`;
      items.appendChild(more);
    }
    card.appendChild(items);

    const actions = document.createElement('div');
    actions.className = 'order-actions';
    if (order.status === 'open') {
      const confirm = document.createElement('button');
      confirm.textContent = '确认完工';
      confirm.className = 'small';
      confirm.addEventListener('click', () => confirmOrder(order.id, confirm));
      actions.appendChild(confirm);
      const locate = document.createElement('button');
      locate.className = 'ghost small';
      locate.textContent = '圈选原单格区';
      locate.addEventListener('click', () => {
        state.selection = { x0: order.x0, y0: order.y0, x1: order.x1, y1: order.y1 };
        syncRectInputs(state.selection);
        renderCanvas();
        toast(`已圈选原单格区 ${windowLabel(state.selection)}`);
      });
      actions.appendChild(locate);
    } else if (order.confirmed_at) {
      const note = document.createElement('span');
      note.className = 'order-meta';
      note.textContent = `确认于 ${order.confirmed_at.replace('T', ' ').slice(0, 19)}`;
      actions.appendChild(note);
    }
    card.appendChild(actions);
    box.appendChild(card);
  }
}

async function confirmOrder(orderId, button) {
  button.disabled = true;
  try {
    const data = await api('POST', `/api/orders/${orderId}/confirm`);
    toast(data.already_confirmed
      ? `返工单 #${orderId} 已完工，实铺未重复改动`
      : `返工单 #${orderId} 已确认完工，实铺已按单更新`);
    await afterChange();
  } catch (err) { handleError(err); }
  finally { button.disabled = false; }
}

function renderPreview(data) {
  const box = $('order-preview-box');
  box.classList.remove('empty');
  box.innerHTML = '';
  const num = document.createElement('div');
  num.className = 'big-number';
  num.textContent = fmt(data.tiles);
  box.appendChild(num);
  const line = document.createElement('div');
  line.className = 'stat-line';
  line.textContent = `${windowLabel(data.window)} · ${data.items.length} 个格区`;
  box.appendChild(line);
  const list = document.createElement('div');
  list.className = 'order-items';
  for (const it of data.items.slice(0, 14)) {
    const row = document.createElement('div');
    row.className = 'order-item';
    row.appendChild(swatch(it.colour));
    row.appendChild(document.createTextNode(
      `换 ${it.colour} 号色 · ${fmt(it.bricks)} 砖 · (${it.x0},${it.y0})–(${it.x1},${it.y1})`
    ));
    list.appendChild(row);
  }
  if (data.items.length > 14) {
    const more = document.createElement('div');
    more.className = 'order-item';
    more.textContent = `…另有 ${data.items.length - 14} 个格区`;
    list.appendChild(more);
  }
  box.appendChild(list);
}

async function previewOrder() {
  if (!state.wall) return toast('请先选择墙面', true);
  const sel = state.selection || selectionFromInputs();
  if (!sel) return toast('请先圈选区域', true);
  $('order-preview').disabled = true;
  try {
    const data = await api('POST', `/api/walls/${state.wall.id}/orders/preview`, sel);
    renderPreview(data);
    if (!data.items.length) toast('该区域内没有已铺错且图样定色的砖', true);
  } catch (err) { handleError(err); }
  finally { $('order-preview').disabled = false; }
}

async function createOrder() {
  if (!state.wall) return toast('请先选择墙面', true);
  const sel = state.selection || selectionFromInputs();
  if (!sel) return toast('请先圈选区域', true);
  $('order-create').disabled = true;
  try {
    const data = await api('POST', `/api/walls/${state.wall.id}/orders`, sel);
    toast(`已开返工单 #${data.order.id}，共 ${fmt(data.order.tiles)} 砖`);
    renderPreview({ window: sel, items: data.order.items, tiles: data.order.tiles });
    await afterChange();
  } catch (err) { handleError(err); }
  finally { $('order-create').disabled = false; }
}

// -------------------------------------------------------------------- legend

function renderLegend() {
  const box = $('legend-items');
  box.innerHTML = '';
  const colours = new Map();
  for (const cell of state.errors) {
    if (cell.colour === null || cell.colour === undefined) continue;
    colours.set(cell.colour, (colours.get(cell.colour) || 0)
      + (cell.x1 - cell.x0 + 1) * (cell.y1 - cell.y0 + 1));
  }
  if (!colours.size) {
    box.textContent = '无错色';
    return;
  }
  for (const [colour, bricks] of [...colours.entries()].sort((a, b) => b[1] - a[1])) {
    const chip = document.createElement('span');
    chip.className = 'chip';
    chip.appendChild(swatch(colour));
    chip.appendChild(document.createTextNode(`${colour} 号 · ${fmt(bricks)} 砖`));
    box.appendChild(chip);
  }
}

// -------------------------------------------------------------------- wiring

function renderAll() {
  const hasWall = !!state.wall;
  $('conn-status').textContent = hasWall
    ? `${state.wall.name || '未命名'} · ${state.wall.width}×${state.wall.height}`
    : '未选墙面';
  $('stats-full').disabled = !hasWall;
  $('stats-selection').disabled = !hasWall;
  $('order-preview').disabled = !hasWall;
  $('order-create').disabled = !hasWall;
  $('rect-submit').disabled = !hasWall;
  $('rect-clear-colour').disabled = !hasWall;
  renderCanvas();
}

function initEvents() {
  $('wall-form').addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const width = Number($('wall-width').value);
    const height = Number($('wall-height').value);
    if (!Number.isInteger(width) || width < 1 || width > CFG.maxWall
        || !Number.isInteger(height) || height < 1 || height > CFG.maxWall) {
      return toast(`墙面尺寸需为 1–${CFG.maxWall} 的整数`, true);
    }
    try {
      const data = await api('POST', '/api/walls', {
        name: $('wall-name').value.trim(), width, height
      });
      await loadWalls();
      await selectWall(data.wall.id);
      toast(`已新建墙面 #${data.wall.id}`);
    } catch (err) { handleError(err); }
  });

  $('wall-select').addEventListener('change', async (ev) => {
    if (!ev.target.value) return;
    try { await selectWall(Number(ev.target.value)); } catch (err) { handleError(err); }
  });

  $('wall-reload').addEventListener('click', () => loadWalls().catch(handleError));

  $('rect-submit').addEventListener('click', async () => {
    const rect = selectionFromInputs();
    if (!rect) return toast('矩形坐标不完整或不合法', true);
    try {
      await submitRect(rect, currentLayer(), parseColourInput());
    } catch (err) { handleError(err); }
  });

  $('rect-clear-colour').addEventListener('click', async () => {
    const rect = selectionFromInputs();
    if (!rect) return toast('矩形坐标不完整或不合法', true);
    if (currentLayer() !== 'built') {
      return toast('只有实铺记录可以登记“无颜色”矩形', true);
    }
    try { await submitRect(rect, 'built', null); } catch (err) { handleError(err); }
  });

  $('stats-full').addEventListener('click', statsFull);
  $('stats-selection').addEventListener('click', statsSelection);
  $('order-preview').addEventListener('click', previewOrder);
  $('order-create').addEventListener('click', createOrder);

  document.querySelectorAll('input[name="view"]').forEach((el) => {
    el.addEventListener('change', async (ev) => {
      state.view = ev.target.value;
      renderCanvas();
      if (!state.wall) return;
      try {
        if (state.view === 'design') await refreshLayer('design');
        if (state.view === 'built') await refreshLayer('built');
        renderCanvas();
      } catch (err) { handleError(err); }
    });
  });

  document.querySelectorAll('input[name="layer"]').forEach((el) => {
    el.addEventListener('change', () => {
      $('rect-clear-colour').disabled = !state.wall || currentLayer() !== 'built';
    });
  });

  ['rect-x0', 'rect-y0', 'rect-x1', 'rect-y1'].forEach((id) => {
    $(id).addEventListener('change', () => {
      const rect = selectionFromInputs();
      if (rect) {
        state.selection = rect;
        renderCanvas();
      }
    });
  });
}

async function main() {
  initCanvas();
  initEvents();
  try {
    await loadWalls();
    $('rect-clear-colour').disabled = !state.wall || currentLayer() !== 'built';
  } catch (err) { handleError(err); }
}

main();
