// Heliostat trial: the browser draws the host's mouse cursor (local cursor), so the pointer moves with no network
// delay. The video comes without a cursor; the host sends the cursor's picture and hotspot when it changes
// (cursor.py has the messages).
//
// Pointer not locked: the picture becomes the video element's CSS cursor, so the operating system itself draws it
// at the real mouse position, scaled like the video.
// Pointer locked ("Lock mouse (raw)"): the browser hides its own cursor, so the picture is drawn in an element
// over the video. Its position is the host's last reported position plus the motion sent since, so it moves at
// once and is corrected when the host's own position differs (screen edges, pointer acceleration).

const MAX_CSS_CURSOR = 128;   // Chrome ignores larger cursor pictures
const SHAPES_KEPT = 300;      // pictures kept, then all forgotten; cursor.py's SHAPES_KEPT must match

export function setupCursor({ video, send, sendInput }) {
  const shapes = new Map();   // id -> { w, h, hx, hy, image }
  const scaled = new Map();   // "id@scale@dpr" -> { url, w, h, hx, hy }
  let current = null;         // id of the shape to show; 0 hidden; null nothing heard from the host yet
  const stats = { state: 'waiting for the host', id: null, shapes: 0, changes: 0, exact: null, hostLookMs: null,
    cssCursor: '', tooLarge: 0, locked: false, positions: 0, hostPosition: null, overlay: null, lastChangeAt: 0 };
  const listeners = new Set();

  const overlay = document.createElement('canvas');
  overlay.style.cssText = 'position:fixed;left:0;top:0;pointer-events:none;display:none;will-change:transform;z-index:5';
  document.body.append(overlay);

  // Where the video's pixels are on the page (object-fit: contain), and CSS pixels per stream pixel.
  function geometry() {
    const rect = video.getBoundingClientRect();
    const vw = video.videoWidth || 1920, vh = video.videoHeight || 1080;
    const scale = Math.min(rect.width / vw, rect.height / vh) || 1;
    return { scale, vw, vh, left: rect.left + (rect.width - vw * scale) / 2, top: rect.top + (rect.height - vh * scale) / 2 };
  }

  // The current shape at the video's scale, as a picture the browser can use.
  function scaledShape(id) {
    const shape = shapes.get(id);
    if (!shape) return null;
    const { scale } = geometry();
    const dpr = window.devicePixelRatio || 1;
    const key = `${id}@${scale.toFixed(3)}@${dpr}`;
    if (!scaled.has(key)) {
      const w = Math.max(1, Math.round(shape.w * scale)), h = Math.max(1, Math.round(shape.h * scale));
      const canvas = document.createElement('canvas');
      canvas.width = Math.max(1, Math.round(w * dpr));
      canvas.height = Math.max(1, Math.round(h * dpr));
      const ctx = canvas.getContext('2d');
      ctx.imageSmoothingEnabled = canvas.width !== shape.w;   // exact size: keep the pixels as they are
      ctx.imageSmoothingQuality = 'high';
      ctx.drawImage(shape.image, 0, 0, canvas.width, canvas.height);
      if (scaled.size > 200) scaled.clear();
      scaled.set(key, { canvas, url: canvas.toDataURL('image/png'), w, h, dpr,
        hx: Math.min(w - 1, Math.max(0, Math.round(shape.hx * scale))),
        hy: Math.min(h - 1, Math.max(0, Math.round(shape.hy * scale))) });
    }
    return scaled.get(key);
  }

  const locked = () => document.pointerLockElement === video;

  function apply() {
    if (current === null) return;               // host has said nothing: keep the browser's own cursor
    const s = current ? scaledShape(current) : null;
    if (!s) {
      video.style.cursor = 'none';
    } else if (s.w > MAX_CSS_CURSOR || s.h > MAX_CSS_CURSOR) {
      stats.tooLarge++;
      video.style.cursor = 'default';
    } else {
      // image-set tells the browser the picture's pixel density, so it stays sharp on a high-density screen.
      video.style.cursor = `image-set(url(${s.url}) ${s.dpr}x) ${s.hx} ${s.hy}, default`;
      if (!video.style.cursor) video.style.cursor = `url(${s.url}) ${s.hx} ${s.hy}, default`;
    }
    stats.cssCursor = video.style.cursor.replace(/url\([^)]*\)/, 'url(…)');
    drawOverlay();
  }

  // Locked pointer: our own element, at the predicted position.
  const host = { x: null, y: null, ax: 0, ay: 0 };   // last position from the host, and the motion it had applied
  const sent = { x: 0, y: 0 };                        // relative motion sent so far
  let lastAbsolute = null;                            // last absolute position sent, in stream pixels

  function predicted() {
    if (host.x === null) return null;
    const { vw, vh } = geometry();
    return { x: Math.min(vw - 1, Math.max(0, host.x + sent.x - host.ax)),
      y: Math.min(vh - 1, Math.max(0, host.y + sent.y - host.ay)) };
  }

  function drawOverlay() {
    const s = locked() && current ? scaledShape(current) : null;
    const p = s ? predicted() : null;
    if (!s || !p) { overlay.style.display = 'none'; stats.overlay = null; return; }
    if (overlay.dataset.shape !== `${current}@${s.w}@${s.dpr}`) {
      overlay.dataset.shape = `${current}@${s.w}@${s.dpr}`;
      overlay.width = s.canvas.width; overlay.height = s.canvas.height;
      overlay.style.width = `${s.w}px`; overlay.style.height = `${s.h}px`;
      overlay.getContext('2d').drawImage(s.canvas, 0, 0);
    }
    const g = geometry();
    const x = g.left + p.x * g.scale - s.hx, y = g.top + p.y * g.scale - s.hy;
    overlay.style.transform = `translate(${x}px, ${y}px)`;
    overlay.style.display = 'block';
    stats.overlay = { x: +p.x.toFixed(1), y: +p.y.toFixed(1) };
  }

  document.addEventListener('pointerlockchange', () => {
    stats.locked = locked();
    if (locked() && lastAbsolute && host.x === null) {
      // Until the host reports, start from where the pointer was when it was locked.
      host.x = lastAbsolute.x; host.y = lastAbsolute.y; host.ax = sent.x; host.ay = sent.y;
    }
    if (!locked()) host.x = null;
    send({ type: 'cursorwatch', on: locked() || measuring });
    drawOverlay();
  });
  window.addEventListener('resize', apply);
  video.addEventListener('resize', apply);   // the stream's size changed

  // Shape messages are handled one after another: one with a new picture waits for it to decode, and a later
  // one naming a known shape must not be applied before it (the wrong cursor would stay until the next change).
  let shapeChain = Promise.resolve();
  function onMessage(data) {
    if (data.type === 'cursorpos') return handleMessage(data);
    shapeChain = shapeChain.then(() => handleMessage(data), () => handleMessage(data));
    return shapeChain;
  }

  async function handleMessage(data) {
    const now = performance.now();
    if (data.type === 'cursorpos') {
      host.x = data.x; host.y = data.y; host.ax = data.ax; host.ay = data.ay;
      stats.positions++;
      stats.hostPosition = { x: data.x, y: data.y, motionNotYetApplied: { x: sent.x - data.ax, y: sent.y - data.ay } };
      for (const listener of listeners) listener(data, now);
      drawOverlay();
      return;
    }
    if (data.png) {
      const image = new Image();
      image.src = `data:image/png;base64,${data.png}`;
      try { await image.decode(); } catch { return; }
      if (shapes.size > SHAPES_KEPT) shapes.clear();   // the host forgets what it sent at the same point
      // The host numbers shapes per connection (and per cursor watcher), so a known id can bring a new picture:
      // drop what was scaled from the old one.
      for (const key of [...scaled.keys()]) if (key.startsWith(`${data.id}@`)) scaled.delete(key);
      shapes.set(data.id,{ w: data.w, h: data.h, hx: data.hx, hy: data.hy, image, exact: data.exact });
      stats.shapes = shapes.size;
    }
    if (data.id && !shapes.has(data.id)) return;   // a picture we never got: keep what is shown
    current = data.id;
    stats.id = data.id;
    stats.changes++;
    stats.state = data.id ? 'drawn by the browser' : 'hidden by the host';
    stats.exact = data.id ? shapes.get(data.id).exact : null;
    stats.hostLookMs = data.ms ?? null;
    stats.lastChangeAt = now;
    apply();
    for (const listener of listeners) listener(data, now);
  }

  // Everything the page sends as input passes through here, to follow where the pointer is.
  // Motion counts toward `sent` only when it went out: the host's total (`ax`) counts only what it applied.
  function watchInput(message) {
    const went = sendInput(message) !== false;
    if (message.type === 'move' && went) { sent.x += message.dx; sent.y += message.dy; drawOverlay(); }
    else if (message.type === 'pointer') lastAbsolute = { x: message.x, y: message.y };
  }

  // A new connection: the host counts applied motion from 0 again and watches the position only when asked.
  function connected() {
    sent.x = 0; sent.y = 0;
    host.x = null;
    if (locked() && lastAbsolute) { host.x = lastAbsolute.x; host.y = lastAbsolute.y; host.ax = 0; host.ay = 0; }
    if (locked() || measuring) send({ type: 'cursorwatch', on: true });
  }

  // Measurements (docs/baseline.md). Both move the host's pointer themselves.
  let measuring = false;
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const summary = (values) => {
    const v = values.filter(Number.isFinite).sort((a, b) => a - b);
    if (!v.length) return null;
    const q = (p) => v[Math.min(v.length - 1, Math.floor(v.length * p))];
    return { n: v.length, min: +v[0].toFixed(1), p50: +q(0.5).toFixed(1), p95: +q(0.95).toFixed(1), max: +v[v.length - 1].toFixed(1) };
  };

  // How far the host's pointer is behind the browser's cursor while it moves. Moves the pointer round a circle at
  // `speed` stream pixels a second, as a mouse would, and compares each position the host reports with where the
  // circle is when the report arrives. `behindMs` is how old the reported position is by then: the trip to the
  // host and back. The host's pointer itself is about half of that behind (one way).
  async function measureDistance({ seconds = 5, speed = 2000, radius = 300, cx = 960, cy = 540 } = {}) {
    const omega = speed / radius;
    const at = (t) => ({ x: cx + radius * Math.cos(omega * t), y: cy + radius * Math.sin(omega * t) });
    const rows = [];
    const start = performance.now();
    const listener = (data, now) => {
      if (data.type !== 'cursorpos') return;
      const t = (now - start) / 1000;
      const here = at(t);
      // The circle time at which the pointer was where the host says it is: the latest one before now.
      let angle = Math.atan2(data.y - cy, data.x - cx);
      let behind = ((omega * t - angle) % (2 * Math.PI) + 2 * Math.PI) % (2 * Math.PI) / omega;
      if (Math.abs(Math.hypot(data.x - cx, data.y - cy) - radius) > 3) return;   // not on the circle yet
      rows.push({ px: Math.hypot(here.x - data.x, here.y - data.y), ms: behind * 1000 });
    };
    measuring = true;
    send({ type: 'cursorwatch', on: true });
    listeners.add(listener);
    while (performance.now() - start < seconds * 1000) {
      const p = at((performance.now() - start) / 1000);
      watchInput({ type: 'pointer', x: Math.round(p.x), y: Math.round(p.y) });
      await sleep(4);
    }
    await sleep(300);
    listeners.delete(listener);
    measuring = false;
    send({ type: 'cursorwatch', on: locked() });
    const used = rows.slice(Math.floor(rows.length * 0.1));   // let the start settle
    return { speed, reports: used.length, apartPx: summary(used.map((r) => r.px)), behindMs: summary(used.map((r) => r.ms)) };
  }

  // How long a change of shape takes to reach the page: moves the pointer between two spots where the cursor
  // differs (stream pixels) and times from sending the move to the new shape being set.
  async function measureShapeChange({ a = { x: 960, y: 540 }, b = { x: 5, y: 5 }, count = 20 } = {}) {
    const rows = [];
    let waiting = null;
    const listener = (data, now) => { if (data.type === 'cursor' && waiting) { waiting(now); waiting = null; } };
    listeners.add(listener);
    for (let i = 0; i < count * 2; i++) {
      const target = i % 2 ? a : b;
      const before = current;
      const sentAt = performance.now();
      const arrived = new Promise((resolve) => { waiting = resolve; setTimeout(() => resolve(null), 1500); });
      watchInput({ type: 'pointer', x: target.x, y: target.y });
      const at = await arrived;
      waiting = null;
      rows.push(at === null || current === before ? { missed: true } : { ms: at - sentAt, hostMs: stats.hostLookMs });
      await sleep(250 + Math.random() * 100);
    }
    listeners.delete(listener);
    return { changes: rows.length, missed: rows.filter((r) => r.missed).length,
      moveToShapeMs: summary(rows.map((r) => r.ms)), hostLookMs: summary(rows.map((r) => r.hostMs)) };
  }

  window.heliostat.cursor = stats;
  window.heliostat.measureCursorDistance = measureDistance;
  window.heliostat.measureShapeChange = measureShapeChange;
  // For tests: the shape shown now, as the page drew it.
  window.heliostat.cursorShape = () => {
    const s = current ? scaledShape(current) : null;
    return s ? { id: current, w: s.w, h: s.h, hx: s.hx, hy: s.hy, url: s.url, stream: { ...shapes.get(current), image: undefined } } : null;
  };
  return { onMessage, sendInput: watchInput, connected, stats };
}
