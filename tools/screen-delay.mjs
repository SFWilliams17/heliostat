// Input to screen, timed outside the client, so Heliostat in Chrome and Wolf in Moonlight are measured the same way.
//
//   node tools/screen-delay.mjs moonlight <window title> [trials]
//   node tools/screen-delay.mjs heliostat <url> <password-file> <spki-hash> [trials]
//
// The PC's real mouse is moved with Windows' SendInput (tools/win-input.ps1) into the client window, as a person's
// mouse would: Moonlight (start it in windowed mode with --absolute-mouse) or a test Chrome showing Heliostat's page
// (started here, signed in, its page area sized to the host's 1920x1080). An observer, a second test Chrome, captures
// the client window through Windows' window capture (getDisplayMedia, picked by title, no prompt) and finds the first
// captured picture in which the spot the pointer moved to has changed: the host's cursor drawn there. The host's
// screen must be still around that spot (a plain page).
//
// "Input to screen" runs from SendInput to that capture. The capture marks the client handing its new picture to
// Windows (tools/render-calibrate.mjs: 0.2 to 0.6 ms after a change); Windows' composition and the monitor come after
// it and are the same for both clients. The two clocks (win-input.ps1's system time, the observer page's
// performance.timeOrigin + captureTime) are lined up by moving the pointer over the observer's own page and taking
// the smallest gap between the move and the page's pointermove event; that gap includes Windows delivering the
// event, under a millisecond, so the figures read at most that much low.
//
// The real mouse moves for the whole run (about a second a trial): do not touch the mouse meanwhile.
import { spawn, spawnSync } from 'node:child_process';
import { readFileSync, mkdtempSync, rmSync } from 'node:fs';
import { createServer } from 'node:http';
import { tmpdir } from 'node:os';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createInterface } from 'node:readline';
import { setTimeout as sleep } from 'node:timers/promises';
import { startChrome } from './test-chrome.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const [mode, ...rest] = process.argv.slice(2);
if (!['moonlight', 'heliostat'].includes(mode)) {
  throw new Error('usage: screen-delay.mjs moonlight <window title> [trials] | heliostat <url> <password-file> <spki> [trials]');
}
const trials = Number((mode === 'moonlight' ? rest[1] : rest[3]) || 40);
const OBSERVER_PORT = Number(process.env.OBSERVER_PORT || 9371), VIEWER_PORT = Number(process.env.VIEWER_PORT || 9372);
const TITLE = 'HSVIEWER';
const out = (o) => console.log(JSON.stringify(o));
const quantiles = (values) => {
  const v = values.filter(Number.isFinite).sort((a, b) => a - b);
  if (!v.length) return null;
  const q = (p) => +v[Math.min(v.length - 1, Math.floor(v.length * p))].toFixed(2);
  return { n: v.length, min: +v[0].toFixed(2), p50: q(0.5), p95: q(0.95), max: +v[v.length - 1].toFixed(2),
    avg: +(v.reduce((a, b) => a + b, 0) / v.length).toFixed(2) };
};

// win-input.ps1: one command a line, one answer a line.
const helper = spawn('powershell', ['-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', join(HERE, 'win-input.ps1')],
  { stdio: ['pipe', 'pipe', 'inherit'] });
const answers = [];
let waiting = null;
createInterface({ input: helper.stdout }).on('line', (line) => { if (waiting) { const w = waiting; waiting = null; w(line); } else answers.push(line); });
const ask = (command) => new Promise((resolve) => {
  if (answers.length) answers.length = 0;
  waiting = resolve;
  helper.stdin.write(command + '\n');
});
await new Promise((resolve) => { waiting = resolve; });   // "ready"
const window = async (pid) => {
  const [, x, y, w, h, fl, ft] = (await ask(`window ${pid}`)).split(' ').map(Number);
  return { x, y, w, h, frameLeft: fl, frameTop: ft };
};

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

// The observer's page. It captures the client window and, while armed, compares a square around the probe spot in
// each captured picture with the same square just before the move: the first picture where enough pixels changed is
// the hit. It also logs pointermove events over itself, for lining up the clocks.
const blank = createServer((req, res) => { res.writeHead(200, { 'Content-Type': 'text/html' });
  res.end('<!doctype html><title>observer</title><body style="margin:0;height:100vh;background:#222"></body>'); });
await new Promise((resolve) => blank.listen(0, '127.0.0.1', resolve));
const OBSERVER = `(async () => {
  const moves = window.moves = [];
  addEventListener('pointermove', (e) => moves.push([performance.timeOrigin + e.timeStamp, e.screenX, e.screenY]));
  const stream = await navigator.mediaDevices.getDisplayMedia({ video: { frameRate: { ideal: 240 }, cursor: 'never' }, audio: false });
  const track = stream.getVideoTracks()[0];
  const video = document.createElement('video');
  video.muted = true; video.srcObject = stream; video.style.width = '200px'; document.body.append(video);
  await video.play();
  const BOX = 48;
  const canvas = new OffscreenCanvas(BOX, BOX);
  const ctx = canvas.getContext('2d', { willReadFrequently: true });
  const luma = (d) => { const l = new Float32Array(d.length / 4); for (let i = 0; i < l.length; i++) l[i] = 0.299 * d[4 * i] + 0.587 * d[4 * i + 1] + 0.114 * d[4 * i + 2]; return l; };
  const o = window.observer = { label: track.label, frames: 0, w: 0, h: 0, spot: null, ref: null, hit: null, last: null, times: [] };
  const cb = (now, m) => {
    o.frames++; o.w = m.width; o.h = m.height;
    const t = performance.timeOrigin + (m.captureTime ?? m.presentationTime);
    o.times.push(t); if (o.times.length > 2000) o.times.splice(0, 1000);
    if (o.spot) {
      ctx.drawImage(video, o.spot.x, o.spot.y, BOX, BOX, 0, 0, BOX, BOX);
      const l = luma(ctx.getImageData(0, 0, BOX, BOX).data);
      o.last = l;
      if (o.ref && !o.hit && t > o.armedAt) {
        let changed = 0;
        for (let i = 0; i < l.length; i++) if (Math.abs(l[i] - o.ref[i]) > 50) changed++;
        if (changed >= 12) o.hit = { t, changed };
      }
    }
    video.requestVideoFrameCallback(cb);
  };
  video.requestVideoFrameCallback(cb);
  return JSON.stringify({ label: o.label, settings: track.getSettings() });
})()`;

const temp = mkdtempSync(join(tmpdir(), 'screen-delay-'));
let viewerChrome = null, observerChrome = null;
try {
  // The client window: its process, its title for the capture, and the screen spots A (rest) and B (probe).
  let pid, captureTitle, viewer = null;
  if (mode === 'moonlight') {
    const title = rest[0];
    const found = spawnSync('powershell', ['-NoProfile', '-Command',
      `(Get-Process Moonlight | Where-Object MainWindowTitle -eq '${title.replace(/'/g, "''")}' | Select-Object -First 1).Id`], { encoding: 'utf8' });
    pid = Number(found.stdout.trim());
    if (!pid) throw new Error(`no Moonlight window titled "${title}"`);
    captureTitle = title;
  } else {
    const [url, passwordFile, spki] = rest;
    const password = readFileSync(passwordFile, 'utf8').trim();
    const started = await startChrome({ profile: join(temp, 'viewer'), port: VIEWER_PORT, args: [
      '--window-position=300,100', '--window-size=1936,1220', `--ignore-certificate-errors-spki-list=${spki}`,
      '--webtransport-developer-mode'] });
    viewerChrome = started.chrome;
    viewer = await attach(started.target.webSocketDebuggerUrl);
    await sleep(1000);
    await viewer.cdp('Page.enable');
    await viewer.cdp('Page.navigate', { url: `${url}/login` });
    await sleep(2500);
    await viewer.evaluate(`(() => { const f = document.querySelector('form'); if (!f) return; f.password.value = ${JSON.stringify(password)}; f.submit(); })()`);
    await sleep(3000);
    await viewer.cdp('Page.navigate', { url: `${url}/` });
    await sleep(4000);
    // The page area exactly 1920x1080, so the host's picture is shown pixel for pixel.
    const { windowId } = (await viewer.cdp('Browser.getWindowForTarget')).result;
    const area = JSON.parse(await viewer.evaluate('JSON.stringify([innerWidth, innerHeight, outerWidth, outerHeight])'));
    await viewer.cdp('Browser.setWindowBounds', { windowId, bounds: { left: 300, top: 100, width: 1920 + area[2] - area[0], height: 1080 + area[3] - area[1] } });
    await sleep(800);
    await viewer.evaluate(`document.title = ${JSON.stringify(TITLE)}`);
    await sleep(500);
    pid = viewerChrome.pid;
    captureTitle = `${TITLE} - Google Chrome`;
  }

  // The observer: a Chrome of its own, beside the client window's bottom right corner.
  const obs = await startChrome({ profile: join(temp, 'observer'), port: OBSERVER_PORT, url: `http://127.0.0.1:${blank.address().port}/`,
    args: ['--window-position=1960,1040', '--window-size=560,360', `--auto-select-desktop-capture-source=${captureTitle}`] });
  observerChrome = obs.chrome;
  const observer = await attach(obs.target.webSocketDebuggerUrl);
  await sleep(2000);
  out({ step: 'observer', ...JSON.parse(await observer.evaluate(OBSERVER)) });

  // Where the page area or Moonlight's picture is on the screen.
  let area;
  if (mode === 'moonlight') {
    area = await window(pid);
  } else {
    const g = JSON.parse(await viewer.evaluate(`JSON.stringify((() => { const v = document.querySelector('#screen, video'); const r = v.getBoundingClientRect();
      return { x: screenX + (outerWidth - innerWidth) / 2 + r.left, y: screenY + outerHeight - innerHeight + r.top, w: r.width, h: r.height }; })())`));
    const win = await window(pid);
    area = { ...g, frameLeft: win.frameLeft, frameTop: win.frameTop };
  }
  const cap = JSON.parse(await observer.evaluate('JSON.stringify({ w: observer.w, h: observer.h })'));
  out({ step: 'geometry', area, capture: cap });
  // A and B as input.js places them on a 1920x1080 screen; the square is below and right of B, where the arrow is.
  const A = { x: Math.round(area.x + 500 * area.w / 1920), y: Math.round(area.y + 700 * area.h / 1080) };
  const B = { x: Math.round(area.x + 1400 * area.w / 1920), y: Math.round(area.y + 700 * area.h / 1080) };
  const spot = { x: B.x - area.frameLeft - 12, y: B.y - area.frameTop - 12 };
  await observer.evaluate(`(observer.spot = ${JSON.stringify(spot)}, 1)`);

  // Clock offset: the observer page's clock read between two reads of win-input.ps1's; the pair closest together
  // bounds it best. (Pointer events' own timestamps scatter over about 12 ms on Windows: no use for this.)
  const calibrate = async () => {
    let best = null;
    for (let i = 0; i < 60; i++) {
      const t1 = Number((await ask('time')).split(' ')[1]);
      const p = await observer.evaluate('performance.timeOrigin + performance.now()');
      const t2 = Number((await ask('time')).split(' ')[1]);
      if (!best || t2 - t1 < best.span) best = { span: t2 - t1, offset: p - (t1 + t2) / 2 };
    }
    return best;
  };
  const clock = await calibrate();
  const offset = clock.offset;
  out({ step: 'clock', offsetMs: +offset.toFixed(3), uncertaintyMs: +(clock.span / 2).toFixed(3) });

  // Into the client window: bring it to the front and click on A (gives it focus; Heliostat's page sends input only
  // while its video has focus).
  if (viewer) await viewer.cdp('Page.bringToFront'); else await ask(`front ${pid}`);
  await sleep(300);
  await ask(`click ${A.x} ${A.y}`);
  await sleep(1000);

  const delays = [], frameGaps = [];
  let missed = 0;
  for (let i = 0; i < trials; i++) {
    await ask(`move ${A.x} ${A.y}`);
    await sleep(350 + Math.random() * 150);
    await observer.evaluate('(observer.ref = observer.last, observer.hit = null, observer.armedAt = 0, 1)');
    await sleep(30);
    const sent = Number((await ask(`move ${B.x} ${B.y}`)).split(' ')[1]);
    await observer.evaluate(`(observer.armedAt = ${sent + offset}, 1)`);
    let hit = null;
    for (let w = 0; w < 100 && !hit; w++) { await sleep(10); hit = JSON.parse(await observer.evaluate('JSON.stringify(observer.hit)')); }
    if (!hit) { missed++; continue; }
    delays.push(hit.t - offset - sent);
  }
  // The capture's own rate, for how finely it can time a change.
  const after = await calibrate();
  out({ step: 'clock after', offsetMs: +after.offset.toFixed(3), uncertaintyMs: +(after.span / 2).toFixed(3) });
  const times = JSON.parse(await observer.evaluate('JSON.stringify(observer.times.slice(-400))'));
  for (let i = 1; i < times.length; i++) frameGaps.push(times[i] - times[i - 1]);
  out({ step: 'result', mode, trials, missed, inputToScreen: quantiles(delays), captureGapMs: quantiles(frameGaps),
    raw: delays.map((v) => +v.toFixed(1)) });
} finally {
  helper.stdin.end();
  for (const c of [viewerChrome, observerChrome]) if (c) c.kill();
  blank.close();
  await sleep(1500);
  try { rmSync(temp, { recursive: true, force: true }); } catch { /* Chrome may still hold files */ }
}
