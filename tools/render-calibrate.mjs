// The display step alone, with no stream: a blank local page shows a 1920x1080 picture that turns from black to white
// at a known moment, through each of the page's ways of showing a frame, and a second window that captures the first
// (as in tools/render-test.mjs) times when the change is captured from the screen.
//
//   node tools/render-calibrate.mjs <profile-dir> [trials]
//
// Paths, alternated trial by trial:
//   video    a VideoFrame written to a MediaStreamTrackGenerator shown by a <video> (the page's default)
//   canvas   a VideoFrame drawn on a 2D canvas with desynchronized: true (?render=canvas)
//   canvas0  the same without desynchronized
// Each trial waits a random 150 to 250 ms on black, then writes or draws the white frame and notes the time (t). The
// figure is the first capture showing white minus t.
//
// Result on this PC (Chrome 158, Windows 11, 144 Hz, 3 Dec 2026): 0.2 to 0.6 ms for every path, the plain canvas
// included, with no spread over the 6.9 ms refresh. So a capture's time is when Chrome handed the window's new
// picture to Windows (an idle page is drawn at once), not when Windows composed it or the screen showed it.
import { createServer } from 'node:http';
import { setTimeout as sleep } from 'node:timers/promises';
import { startChrome } from './test-chrome.mjs';

const [profile, trialsArg = '40'] = process.argv.slice(2);
if (!profile) throw new Error('usage: render-calibrate.mjs <profile-dir> [trials]');
const trials = Number(trialsArg);
const PORT = Number(process.env.CDP_PORT || 9363);
const TITLE = 'HSCALIB';
const blank = createServer((req, res) => { res.writeHead(200, { 'Content-Type': 'text/html' }); res.end('<!doctype html><title>page</title><body style="margin:0;background:#000;overflow:hidden">'); });
await new Promise((resolve) => blank.listen(0, '127.0.0.1', resolve));
const base = `http://127.0.0.1:${blank.address().port}/`;

const { chrome, target } = await startChrome({ profile, port: PORT, args: ['--window-position=0,0', '--window-size=1936,1220',
  `--auto-select-desktop-capture-source=${TITLE} - Google Chrome`] });
function attach(wsUrl) {
  const ws = new WebSocket(wsUrl);
  let nextId = 1;
  const pending = new Map();
  ws.onmessage = (e) => { const m = JSON.parse(e.data); if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); } };
  const cdp = (method, params = {}) => new Promise((resolve) => { const id = nextId++; pending.set(id, resolve); ws.send(JSON.stringify({ id, method, params })); });
  const evaluate = async (expression) => {
    const r = await cdp('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true, userGesture: true });
    if (r.result.exceptionDetails) throw new Error(r.result.exceptionDetails.text + ' ' + JSON.stringify(r.result.exceptionDetails.exception && r.result.exceptionDetails.exception.description));
    return r.result.result.value;
  };
  return new Promise((resolve, reject) => { ws.onopen = () => resolve({ ws, cdp, evaluate }); ws.onerror = reject; });
}
const quantiles = (values) => {
  const v = values.filter(Number.isFinite).sort((a, b) => a - b);
  if (!v.length) return null;
  const q = (p) => +v[Math.min(v.length - 1, Math.floor(v.length * p))].toFixed(2);
  return { n: v.length, min: +v[0].toFixed(2), p50: q(0.5), p95: q(0.95), max: +v[v.length - 1].toFixed(2), avg: +(v.reduce((a, b) => a + b, 0) / v.length).toFixed(2) };
};

const PAGE = `(async () => {
  document.title = ${JSON.stringify(TITLE)};
  const W = 1920, H = 1080;
  const make = (colour) => { const c = new OffscreenCanvas(W, H); const x = c.getContext('2d'); x.fillStyle = colour; x.fillRect(0, 0, W, H); return c; };
  const black = make('#000'), white = make('#fff');
  let ts = 0;
  const frame = (src) => new VideoFrame(src, { timestamp: (ts += 16667) });
  const style = 'position:fixed;left:0;top:0;width:' + (W / devicePixelRatio) + 'px;height:' + (H / devicePixelRatio) + 'px;display:none';
  const video = document.createElement('video'); video.muted = true; video.autoplay = true; video.style.cssText = style;
  const gen = new MediaStreamTrackGenerator({ kind: 'video' }); const writer = gen.writable.getWriter();
  video.srcObject = new MediaStream([gen]);
  const canvases = {};
  for (const [name, desync] of [['canvas', true], ['canvas0', false]]) {
    const c = document.createElement('canvas'); c.width = W; c.height = H; c.style.cssText = style;
    canvases[name] = { el: c, ctx: c.getContext('2d', { desynchronized: desync, alpha: false }) };
  }
  document.body.append(video, canvases.canvas.el, canvases.canvas0.el);
  window.calib = {
    async show(path) {
      for (const el of [video, canvases.canvas.el, canvases.canvas0.el]) el.style.display = 'none';
      if (path === 'video') { video.style.display = 'block'; await writer.write(frame(black)); }
      else { canvases[path].el.style.display = 'block'; const f = frame(black); canvases[path].ctx.drawImage(f, 0, 0); f.close(); }
    },
    async flip(path) {
      await new Promise((r) => setTimeout(r, 150 + Math.random() * 100));
      const f = frame(white);
      let t;
      if (path === 'video') { t = performance.now(); writer.write(f); }
      else { canvases[path].ctx.drawImage(f, 0, 0); t = performance.now(); f.close(); }
      return performance.timeOrigin + t;
    },
    desync: canvases.canvas.ctx.getContextAttributes().desynchronized,
  };
  return JSON.stringify({ desync: window.calib.desync, dpr: devicePixelRatio });
})()`;

const OBSERVER = `(async () => {
  const stream = await navigator.mediaDevices.getDisplayMedia({ video: { frameRate: { ideal: 240 } }, audio: false });
  const video = document.createElement('video'); video.muted = true; video.srcObject = stream; document.body.append(video); await video.play();
  const ctx = new OffscreenCanvas(40, 40).getContext('2d', { willReadFrequently: true });
  const o = window.observer = { spot: null, log: [], w: 0, h: 0 };
  const cb = (now, m) => {
    o.w = m.width; o.h = m.height;
    if (o.spot) {
      ctx.drawImage(video, o.spot.x - 20, o.spot.y - 20, 40, 40, 0, 0, 40, 40);
      const d = ctx.getImageData(0, 0, 40, 40).data;
      let peak = 0; for (let i = 0; i < d.length; i += 4) peak = Math.max(peak, d[i]);
      o.log.push([performance.timeOrigin + (m.captureTime ?? m.presentationTime), peak]);
    }
    video.requestVideoFrameCallback(cb);
  };
  video.requestVideoFrameCallback(cb);
  return JSON.stringify(stream.getVideoTracks()[0].getSettings());
})()`;

const page = await attach(target.webSocketDebuggerUrl);
try {
  await page.cdp('Page.navigate', { url: base });
  await sleep(1500);
  const { windowId } = (await page.cdp('Browser.getWindowForTarget')).result;
  const area = JSON.parse(await page.evaluate('JSON.stringify([innerWidth, innerHeight, outerWidth, outerHeight])'));
  await page.cdp('Browser.setWindowBounds', { windowId, bounds: { left: 0, top: 0, width: 1920 + area[2] - area[0], height: 1080 + area[3] - area[1] } });
  await sleep(500);
  console.log(JSON.stringify({ step: 'page', ...JSON.parse(await page.evaluate(PAGE)) }));
  const { targetId } = (await page.cdp('Target.createTarget', { url: base, newWindow: true, left: 1960, top: 40, width: 560, height: 420 })).result;
  await sleep(1500);
  const list = await (await fetch(`http://127.0.0.1:${PORT}/json/list`)).json();
  const observer = await attach(list.find((t) => t.id === targetId).webSocketDebuggerUrl);
  console.log(JSON.stringify({ step: 'observer', ...JSON.parse(await observer.evaluate(OBSERVER)) }));
  await page.cdp('Page.bringToFront');
  await sleep(1000);
  const geo = JSON.parse(await page.evaluate('JSON.stringify([innerWidth, innerHeight, devicePixelRatio])'));
  const cap = JSON.parse(await observer.evaluate('JSON.stringify([window.observer.w, window.observer.h])'));
  const xoff = (cap[0] - geo[0] * geo[2]) / 2, yoff = cap[1] - geo[1] * geo[2] - xoff;
  await observer.evaluate(`(window.observer.spot = { x: ${Math.round(xoff + 960)}, y: ${Math.round(yoff + 540)} }, 1)`);
  const paths = ['video', 'canvas', 'canvas0'];
  const results = Object.fromEntries(paths.map((p) => [p, []]));
  for (let i = 0; i < trials; i++) {
    for (const path of paths) {
      await page.evaluate(`window.calib.show('${path}')`);
      const t = await page.evaluate(`window.calib.flip('${path}')`);
      await sleep(150);
      const log = JSON.parse(await observer.evaluate('JSON.stringify(window.observer.log.splice(0))'));
      const hit = log.find(([c, peak]) => c > t - 50 && peak > 128);
      results[path].push(hit ? hit[0] - t : NaN);
    }
  }
  for (const path of paths) console.log(JSON.stringify({ step: 'path', path, flipToCaptured: quantiles(results[path]), raw: results[path].map((v) => +v.toFixed(2)) }));
} finally {
  try { await page.cdp('Browser.close'); } catch { /* closing */ }
  await sleep(1500);
  chrome.kill();
  blank.close();
}
