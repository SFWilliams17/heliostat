// Compares the page's ways of showing frames (?render=video, canvas, worker; trial/render.js) in one test Chrome,
// alternating, and times the screen itself with a second window that captures the first.
//
//   node tools/render-test.mjs <url> <password-file> <profile-dir> <spki-hash> [modes] [rounds] [inputs]
//
// <url> is the sender's root, reached over the LAN with its self-signed certificate (<spki-hash>, base64 SHA-256 of
// its public key; Chrome also gets --webtransport-developer-mode so datagrams work). The password is read from the
// file and typed into the sign-in form; it is never printed. [modes] is a comma list of page queries without the
// "?", run in turn each round (default "render=video,render=canvas,render=worker"); [rounds] defaults to 3 and
// [inputs] (moves per input-delay run) to 25. Start the sender with --resize off: the viewer window is sized so the
// host's 1920x1080 picture is shown pixel for pixel.
//
// What each run reports (one JSON line):
//   frames      the page's own figures over two 5 s windows of the host's ordinary frames (window.heliostat.frames).
//               For a canvas, presentation is when the frame was drawn and display an estimate (render.js).
//   input       "Measure input delay": send to the frame's arrival, to presented, to Chrome's display estimate
//   screen      the same moves timed outside the page: the observer window captures the viewer window through
//               Windows' window capture (getDisplayMedia, picked by title, no prompt) and finds the first captured
//               picture with the cursor at the probe spot. Its captureTime is on the observer page's clock; both pages
//               share performance.timeOrigin's epoch. `inputToScreen` is send to captured, `arrivedToScreen` the
//               frame's arrival to captured. tools/render-calibrate.mjs shows what "captured" is: on an idle page a
//               change through any path is captured 0.2 to 0.6 ms after the script made it, with no spread over the
//               refresh, so it marks Chrome handing the window's new picture to Windows, not the picture reaching
//               the glass. Windows' composition and the monitor's scan-out come after it and are the same for every
//               mode; Chrome's own scheduling (decode, waiting for its frame, drawing) is before it, which is what
//               differs between modes.
import { readFileSync } from 'node:fs';
import { createServer } from 'node:http';
import { setTimeout as sleep } from 'node:timers/promises';
import { startChrome } from './test-chrome.mjs';

const [url, passwordFile, profile, spki, modesArg = 'render=video,render=canvas,render=worker', roundsArg = '3',
  inputsArg = '25'] = process.argv.slice(2);
if (!url || !passwordFile || !profile || !spki) throw new Error('usage: render-test.mjs <url> <password-file> <profile-dir> <spki> [modes] [rounds] [inputs]');
const modes = modesArg.split(',');
const rounds = Number(roundsArg), inputs = Number(inputsArg);
const PORT = Number(process.env.CDP_PORT || 9363);
const TITLE = 'HSVIEWER';
const password = readFileSync(passwordFile, 'utf8').trim();
// The observer's page: blank, from 127.0.0.1 (a secure context, and another site than the viewer, so Chrome gives it
// a renderer process of its own).
const blank = createServer((req, res) => { res.writeHead(200, { 'Content-Type': 'text/html' }); res.end('<!doctype html><title>observer</title>'); });
await new Promise((resolve) => blank.listen(0, '127.0.0.1', resolve));

const { chrome, target } = await startChrome({ profile, port: PORT, args: [
  '--window-position=0,0', '--window-size=1936,1220', `--ignore-certificate-errors-spki-list=${spki}`,
  '--webtransport-developer-mode', `--auto-select-desktop-capture-source=${TITLE} - Google Chrome`] });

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
const out = (o) => console.log(JSON.stringify(o));
const quantiles = (values) => {
  const v = values.filter(Number.isFinite).sort((a, b) => a - b);
  if (!v.length) return null;
  const q = (p) => +v[Math.min(v.length - 1, Math.floor(v.length * p))].toFixed(2);
  return { n: v.length, p50: q(0.5), p95: q(0.95), min: +v[0].toFixed(2), max: +v[v.length - 1].toFixed(2),
    avg: +(v.reduce((a, b) => a + b, 0) / v.length).toFixed(2) };
};

// The observer: captures the viewer window and, for each captured picture, records when it was captured and the
// brightest pixel in the probe spot.
const OBSERVER = `(async () => {
  const stream = await navigator.mediaDevices.getDisplayMedia({ video: { frameRate: { ideal: 240 } }, audio: false });
  const track = stream.getVideoTracks()[0];
  const video = document.createElement('video');
  video.muted = true; video.srcObject = stream; document.body.append(video);
  await video.play();
  const canvas = new OffscreenCanvas(48, 48);
  const ctx = canvas.getContext('2d', { willReadFrequently: true });
  const o = window.observer = { label: track.label, surface: track.getSettings().displaySurface, spot: null, log: [], frames: 0, w: 0, h: 0 };
  const cb = (now, m) => {
    o.frames++; o.w = m.width; o.h = m.height;
    if (o.spot) {
      const { x, y, box } = o.spot;
      ctx.drawImage(video, x - box / 2, y - box / 2, box, box, 0, 0, box, box);
      const d = ctx.getImageData(0, 0, box, box).data;
      let peak = 0;
      for (let i = 0; i < d.length; i += 4) peak = Math.max(peak, 0.299 * d[i] + 0.587 * d[i + 1] + 0.114 * d[i + 2]);
      o.log.push([performance.timeOrigin + (m.captureTime ?? m.presentationTime), peak]);
    }
    video.requestVideoFrameCallback(cb);
  };
  video.requestVideoFrameCallback(cb);
  return JSON.stringify({ label: o.label, surface: o.surface, settings: track.getSettings() });
})()`;

const viewer = await attach(target.webSocketDebuggerUrl);
let observer = null;
try {
  await sleep(1000);
  await viewer.cdp('Page.enable');
  await viewer.cdp('Page.bringToFront');
  await viewer.cdp('Page.navigate', { url: `${url}/login` });
  await sleep(2500);
  await viewer.evaluate(`(() => { const f = document.querySelector('form'); if (!f) return; f.password.value = ${JSON.stringify(password)}; f.submit(); })()`);
  await sleep(3000);

  // Size the window so the page's area is the host's 1920x1080 exactly (resize.js then shows it pixel for pixel).
  const { windowId } = (await viewer.cdp('Browser.getWindowForTarget')).result;
  const area = JSON.parse(await viewer.evaluate('JSON.stringify([innerWidth, innerHeight, outerWidth, outerHeight, devicePixelRatio])'));
  await viewer.cdp('Browser.setWindowBounds', { windowId, bounds: { left: 0, top: 0, width: 1920 + area[2] - area[0], height: 1080 + area[3] - area[1] } });
  await sleep(500);
  await viewer.evaluate(`document.title = ${JSON.stringify(TITLE)}`);
  await sleep(500);

  const { targetId } = (await viewer.cdp('Target.createTarget', { url: `http://127.0.0.1:${blank.address().port}/`, newWindow: true, left: 1960, top: 40, width: 560, height: 420 })).result;
  await sleep(1500);
  const list = await (await fetch(`http://127.0.0.1:${PORT}/json/list`)).json();
  observer = await attach(list.find((t) => t.id === targetId).webSocketDebuggerUrl);
  out({ step: 'observer', ...JSON.parse(await observer.evaluate(OBSERVER)) });
  await viewer.cdp('Page.bringToFront');

  const display = JSON.parse(await viewer.evaluate(`new Promise((resolve) => { const t = []; const f = (x) => { t.push(x); if (t.length < 61) requestAnimationFrame(f);
    else { const d = t.slice(1).map((v, i) => v - t[i]).sort((a, b) => a - b); resolve(JSON.stringify({ refreshMs: +d[30].toFixed(2), dpr: devicePixelRatio, screen: [screen.width, screen.height] })); } }; requestAnimationFrame(f); })`));
  out({ step: 'display', ...display });

  for (let round = 1; round <= rounds; round++) {
    for (const mode of modes) {
      await viewer.cdp('Page.navigate', { url: `${url}/?${mode}` });
      await sleep(8000);
      const frames = [];
      for (let n = 0; n < 2; n++) {
        await sleep(5200);
        frames.push(JSON.parse(await viewer.evaluate(`JSON.stringify((() => { const h = window.heliostat, f = h.frames;
          const v = document.querySelector('video');
          return { render: f.render, shownFps: f.shownFps, decodedFps: f.decodedFps, decode: f.decode && f.decode.avg,
            r2p: f.receiveToPresent && f.receiveToPresent.avg, r2pP95: f.receiveToPresent && f.receiveToPresent.p95,
            r2d: f.receiveToDisplay && f.receiveToDisplay.avg, r2dP95: f.receiveToDisplay && f.receiveToDisplay.p95,
            mainMsPerFrame: f.mainMsPerFrame, mainMsMax: f.mainMsMax, sinkDrops: f.sinkDrops, decodeQueueDrops: f.decodeQueueDrops,
            videoDropped: v && v.getVideoPlaybackQuality ? v.getVideoPlaybackQuality().droppedVideoFrames : null,
            desynchronized: h.screen ? h.screen.desynchronized : null, exact: h.resize && h.resize.exact,
            size: [h.resize && h.resize.screen], transport: h.host && h.host.transport, codec: h.codec,
            hostSent: h.host && h.host.sent && h.host.sent.avg, capturedFps: h.host && h.host.capturedFps, errors: h.errors };
        })())`)));
      }
      // The probe spot B on the screen: input.js puts it at (1400, 700) of 1920x1080. The observer's picture is the
      // whole window; the page's area sits at its bottom, centred across.
      const geo = JSON.parse(await viewer.evaluate(`JSON.stringify((() => { const el = document.querySelector('#screen, video');
        const r = el.getBoundingClientRect(); const w = el.videoWidth || 1920, h = el.videoHeight || 1080;
        const s = Math.min(r.width / w, r.height / h);
        return { x: r.left + (r.width - w * s) / 2 + 1400 * w / 1920 * s, y: r.top + (r.height - h * s) / 2 + 700 * h / 1080 * s,
          innerW: innerWidth, innerH: innerHeight, dpr: devicePixelRatio, origin: performance.timeOrigin }; })())`));
      const cap = JSON.parse(await observer.evaluate('JSON.stringify({ w: window.observer.w, h: window.observer.h })'));
      const xoff = (cap.w - geo.innerW * geo.dpr) / 2, yoff = cap.h - geo.innerH * geo.dpr - xoff;
      await observer.evaluate(`(window.observer.log = [], window.observer.spot = { x: ${Math.round(geo.x * geo.dpr + xoff)}, y: ${Math.round(geo.y * geo.dpr + yoff)}, box: 40 }, 1)`);
      const latency = JSON.parse(await viewer.evaluate(`window.heliostat.measureInputDelay(${inputs}).then((x) => JSON.stringify(x))`));
      const seen = JSON.parse(await observer.evaluate('(window.observer.spot = null, JSON.stringify(window.observer.log))'));
      const screenMs = [], arrivedToScreen = [];
      for (const r of latency.results) {
        const sent = geo.origin + r.sentAt;
        const hit = seen.find(([t, peak]) => t > sent && t < sent + 1000 && peak > 150);
        if (!hit || r.missed) continue;
        screenMs.push(hit[0] - sent);
        if (Number.isFinite(r.arrivedMs)) arrivedToScreen.push(hit[0] - sent - r.arrivedMs);
      }
      const s = latency.summary;
      out({ step: 'run', round, mode, frames, input: { missed: s.missed, arrived: s.inputToArrived, presented: s.inputToPresented,
        display: s.inputToDisplay, host: s.hostInjectToCapture && s.hostInjectToCapture.p50 },
        screen: { seen: screenMs.length, captures: seen.length, inputToScreen: quantiles(screenMs), arrivedToScreen: quantiles(arrivedToScreen),
          arrivedToPresented: quantiles(latency.results.map((r) => r.presentedMs - r.arrivedMs)),
          raw: arrivedToScreen.map((v) => +v.toFixed(2)) } });
    }
  }
} finally {
  try { await viewer.cdp('Browser.close'); } catch { /* closing */ }
  await sleep(1500);
  chrome.kill();
  blank.close();
}
