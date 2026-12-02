// Checks the local cursor (trial/cursor.js) in a separate Chrome driven through the DevTools protocol.
//
//   node tools/cursor-test.mjs <url> <password-file> <profile-dir> <out-dir> [steps]
//
// <url> is the server root on localhost (an SSH forward to a sender started with --cursor local --insecure-http).
// The password is read from the file and typed into the sign-in form; it is never printed. Pictures of each cursor
// shape and screenshots of the page go to <out-dir>. [steps] is a comma-separated list, default all:
// shapes, scale, distance, change, locked, video (the old mode: the input-delay test still finds the cursor).
// SPOTS are stream pixels where the test desktop shows different cursors; change them for another desktop.
import { spawn } from 'node:child_process';
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { setTimeout as sleep } from 'node:timers/promises';

const [url, passwordFile, profile, outDir, stepList = 'shapes,scale,distance,change,locked,video'] = process.argv.slice(2);
if (!url || !passwordFile || !profile || !outDir) throw new Error('usage: cursor-test.mjs <url> <password-file> <profile-dir> <out-dir> [steps]');
const steps = new Set(stepList.split(','));
const SPOTS = JSON.parse(process.env.SPOTS || '{"terminal":[960,540],"edge":[5,5],"corner":[1915,1075],"terminal2":[300,300]}');
const secret = readFileSync(passwordFile, 'utf8').trim();
mkdirSync(outDir, { recursive: true });
const port = 9337;
const chrome = spawn('C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe', [`--user-data-dir=${profile}`,
  `--remote-debugging-port=${port}`, '--no-first-run', '--no-default-browser-check', '--mute-audio',
  '--autoplay-policy=no-user-gesture-required',
  // A window that other windows cover would count as hidden and show no frames.
  '--disable-features=CalculateNativeWinOcclusion', '--disable-backgrounding-occluded-windows', '--disable-renderer-backgrounding',
  '--window-position=40,60', '--window-size=1200,900', 'about:blank'], { stdio: 'ignore' });

let target;
for (let i = 0; i < 50 && !target; i++) {
  await sleep(200);
  try { target = (await (await fetch(`http://127.0.0.1:${port}/json/list`)).json()).find((t) => t.type === 'page'); } catch { /* starting */ }
}
if (!target) { chrome.kill(); throw new Error('Chrome did not start'); }
const ws = new WebSocket(target.webSocketDebuggerUrl);
await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject; });
let nextId = 1;
const pending = new Map();
ws.onmessage = (e) => { const m = JSON.parse(e.data); if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); } };
const cdp = (method, params = {}) => new Promise((resolve) => { const id = nextId++; pending.set(id, resolve); ws.send(JSON.stringify({ id, method, params })); });
const evaluate = async (expression) => {
  const r = await cdp('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true, userGesture: true });
  if (r.result.exceptionDetails) throw new Error(r.result.exceptionDetails.text + ' ' + JSON.stringify(r.result.exceptionDetails.exception && r.result.exceptionDetails.exception.description));
  return r.result.result.value;
};
const out = (o) => console.log(JSON.stringify(o));
const json = async (expression) => JSON.parse(await evaluate(`JSON.stringify(${expression})`));
const screenshot = async (name) => {
  const r = await cdp('Page.captureScreenshot', { format: 'png' });
  writeFileSync(`${outDir}/${name}.png`, Buffer.from(r.result.data, 'base64'));
};
// Where a stream pixel is in the page, and the mouse moved there as a real mouse would.
const toPage = (x, y) => json(`(() => { const v = document.getElementById('video'); const r = v.getBoundingClientRect();
  const s = Math.min(r.width / v.videoWidth, r.height / v.videoHeight);
  return { x: r.left + (r.width - v.videoWidth * s) / 2 + ${x} * s, y: r.top + (r.height - v.videoHeight * s) / 2 + ${y} * s, scale: s }; })()`);
const mouseTo = async (x, y) => { const p = await toPage(x, y); await cdp('Input.dispatchMouseEvent', { type: 'mouseMoved', x: p.x, y: p.y }); return p; };
const signIn = async (query) => {
  await cdp('Page.navigate', { url: `${url}/login` });
  await sleep(2000);
  if ((await evaluate('location.pathname')) === '/login')
    await evaluate(`(() => { const f = document.querySelector('form'); f.password.value = ${JSON.stringify(secret)}; f.submit(); })()`);
  await sleep(1500);
  await cdp('Page.navigate', { url: `${url}/${query}` });
  for (let i = 0; i < 40; i++) {
    await sleep(500);
    if (await evaluate('!!(window.heliostat && window.heliostat.frames && window.heliostat.frames.count > 5)')) return;
  }
  throw new Error('no video: ' + await evaluate(`JSON.stringify({ state: window.heliostat && window.heliostat.state, visible: document.visibilityState,
    errors: window.heliostat.errors, codec: window.heliostat.codec, frames: window.heliostat.frames, net: window.heliostat.net.window, host: window.heliostat.host })`));
};
const saveShape = async (name) => {
  const s = await json('window.heliostat.cursorShape()');
  if (s) writeFileSync(`${outDir}/shape-${name}.png`, Buffer.from(s.url.split(',')[1], 'base64'));
  return s && { id: s.id, w: s.w, h: s.h, hx: s.hx, hy: s.hy, stream: s.stream };
};

try {
  await sleep(1000);
  await cdp('Page.enable');
  await cdp('Page.bringToFront');
  await signIn('?cursor=local');
  out({ step: 'stream', visible: await evaluate('document.visibilityState'), codec: await evaluate('window.heliostat.codec'),
    transport: await evaluate('window.heliostat.host && window.heliostat.host.transport'), fps: await evaluate('window.heliostat.frames.shownFps') });

  if (steps.has('shapes')) {
    for (const [name, [x, y]] of Object.entries(SPOTS)) {
      const p = await mouseTo(x, y);
      await sleep(300);
      await mouseTo(x + 1, y);   // a real mouse keeps moving; an app's own cursor is only seen after a move
      await sleep(500);
      const shape = await saveShape(name);
      out({ step: 'shape', at: name, stream: [x, y], scale: +p.scale.toFixed(3), cursor: await json('window.heliostat.cursor'), shape });
    }
    await mouseTo(...SPOTS.terminal);
    await sleep(400);
    await screenshot('page-local');   // the video must show no cursor at the pointer
  }

  if (steps.has('scale')) {
    const { result: { windowId } } = await cdp('Browser.getWindowForTarget');
    for (const [width, height] of [[1200, 900], [700, 520], [1900, 1000]]) {
      await cdp('Browser.setWindowBounds', { windowId, bounds: { width, height } });
      await sleep(800);
      const p = await mouseTo(...SPOTS.edge);
      await sleep(600);
      const shape = await saveShape(`edge-${width}`);
      out({ step: 'scale', window: [width, height], scale: +p.scale.toFixed(3), dpr: await evaluate('devicePixelRatio'),
        expected: shape && { w: Math.round(shape.stream.w * p.scale), hx: Math.round(shape.stream.hx * p.scale) }, shape,
        css: await evaluate('window.heliostat.cursor.cssCursor') });
    }
    await cdp('Browser.setWindowBounds', { windowId, bounds: { width: 1200, height: 900 } });
    await sleep(500);
  }

  if (steps.has('distance')) {
    out({ step: 'round trip', ...(await evaluate('window.heliostat.measureRoundTrip(50)')) });
    for (const speed of [500, 2000, 5000])
      out({ step: 'distance', ...JSON.parse(await evaluate(`window.heliostat.measureCursorDistance({ seconds: 6, speed: ${speed} }).then(JSON.stringify)`)) });
  }

  if (steps.has('change')) {
    const [ax, ay] = SPOTS.terminal, [bx, by] = SPOTS.edge;
    out({ step: 'shape change', ...JSON.parse(await evaluate(`window.heliostat.measureShapeChange({ a: { x: ${ax}, y: ${ay} }, b: { x: ${bx}, y: ${by} }, count: 20 }).then(JSON.stringify)`)) });
  }

  if (steps.has('locked')) {
    // Lock the pointer with a real click on the button, then move as a locked mouse does.
    const start = await mouseTo(600, 500);
    await sleep(300);
    const button = await json(`(() => { const b = [...document.querySelectorAll('#controls button')].find((b) => b.textContent.startsWith('Lock mouse'));
      const r = b.getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top + r.height / 2 }; })()`);
    await cdp('Input.dispatchMouseEvent', { type: 'mouseMoved', x: button.x, y: button.y });
    await cdp('Input.dispatchMouseEvent', { type: 'mousePressed', x: button.x, y: button.y, button: 'left', clickCount: 1 });
    await cdp('Input.dispatchMouseEvent', { type: 'mouseReleased', x: button.x, y: button.y, button: 'left', clickCount: 1 });
    await sleep(800);
    const isLocked = await evaluate('document.pointerLockElement === document.getElementById("video")');
    out({ step: 'locked', locked: isLocked, cursor: await json('window.heliostat.cursor') });
    if (isLocked) {
      // Chrome turns synthetic moves into movementX/Y while locked. 40 moves of (+10, +5), then far past the edge.
      let x = button.x, y = button.y;
      for (let i = 0; i < 40; i++) { x += 10; y += 5; await cdp('Input.dispatchMouseEvent', { type: 'mouseMoved', x, y, movementX: 10, movementY: 5 }); await sleep(8); }
      const predicted = await json('window.heliostat.cursor.overlay');
      await sleep(500);
      // A real mouse over this window moves the locked pointer too, so the numbers are only (1000, 700) when the
      // PC's mouse is still. What must always hold: once the host has caught up, the page draws where the host says.
      out({ step: 'locked move', predictedAtOnce: predicted, afterHostReports: await json('window.heliostat.cursor.overlay'),
        host: await json('window.heliostat.cursor.hostPosition'), positions: await evaluate('window.heliostat.cursor.positions') });
      await screenshot('page-locked');
      for (let i = 0; i < 60; i++) { x += 50; await cdp('Input.dispatchMouseEvent', { type: 'mouseMoved', x, y, movementX: 50, movementY: 0 }); await sleep(8); }
      await sleep(500);
      out({ step: 'locked at the edge', overlay: await json('window.heliostat.cursor.overlay'), host: await json('window.heliostat.cursor.hostPosition') });
      await evaluate('document.exitPointerLock()');
      await sleep(300);
    }
  }

  if (steps.has('video')) {
    await cdp('Page.navigate', { url: `${url}/` });
    await sleep(6000);
    const s = JSON.parse(await evaluate('window.heliostat.measureInputDelay(20).then((x) => JSON.stringify(x.summary))'));
    await screenshot('page-video');
    out({ step: 'old mode (cursor in the video)', cursor: await evaluate('String(window.heliostat.cursor)'), trials: s.trials, missed: s.missed,
      presented: s.inputToPresented, display: s.inputToDisplay });
  }
} finally {
  try { await cdp('Browser.close'); } catch { /* closing */ }
  await sleep(1500);
  chrome.kill();
}
