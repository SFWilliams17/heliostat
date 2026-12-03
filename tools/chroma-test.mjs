// End to end check of --chroma 444 in a separate test Chrome: sign in, open the page with each query in turn
// (for example "chroma=444" and "" for the usual stream), and for each:
//
// - the codec the page decodes and what it told the host it can decode;
// - after STILL seconds (default 4) of still screen, the frame on show, drawn from the <video> into a canvas and saved as
//   <out>/shown-<label>.png (compare it with a screenshot of the host: chroma_bench.py --compare), and the colour
//   detail in the one-pixel red and blue strip of tools/chroma-page.html, if that page is on the remote desktop;
// - then 8 s with the pointer circling over the video (the page sends it to the host, so the screen changes), and
//   the page's own figures: frames shown per second, decode time, receive to display.
//
//   node tools/chroma-test.mjs <url> <password-file> <profile-dir> <out-dir> [query ...]
//
// <url> is the server root (http://localhost:8090 through an SSH forward, as WebCodecs needs a secure page). The
// password is read from the file and typed into the sign-in form; it is never printed.
import { spawn } from 'node:child_process';
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { setTimeout as sleep } from 'node:timers/promises';

const [url, passwordFile, profile, outDir, ...queries] = process.argv.slice(2);
if (!url || !passwordFile || !profile || !outDir) {
  throw new Error('usage: chroma-test.mjs <url> <password-file> <profile-dir> <out-dir> [query ...]');
}
if (!queries.length) queries.push('chroma=444', '');
const STILL_SECONDS = Number(process.env.STILL || 4);   // still screen before the frame on show is grabbed
mkdirSync(outDir, { recursive: true });
const secret = readFileSync(passwordFile, 'utf8').trim();
const port = 9338;
const chrome = spawn('C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe', [`--user-data-dir=${profile}`,
  `--remote-debugging-port=${port}`, '--no-first-run', '--no-default-browser-check', '--mute-audio',
  '--autoplay-policy=no-user-gesture-required', '--disable-features=CalculateNativeWinOcclusion',
  '--disable-backgrounding-occluded-windows', '--disable-renderer-backgrounding', '--disable-background-timer-throttling',
  '--window-position=32,94', '--window-size=1157,1048', 'about:blank'], { stdio: 'ignore' });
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
  const r = await cdp('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true });
  if (!r.result) throw new Error(JSON.stringify(r.error || r));
  if (r.result.exceptionDetails) throw new Error(r.result.exceptionDetails.text + ' ' + JSON.stringify(r.result.exceptionDetails.exception && r.result.exceptionDetails.exception.description));
  return r.result.result.value;
};

// The frame on show, at the video's own size, and the strip's colour detail (as tools/chroma-decode.mjs measures it).
const GRAB = `(() => {
  const v = document.getElementById('video');
  const c = document.createElement('canvas'); c.width = v.videoWidth; c.height = v.videoHeight;
  const g = c.getContext('2d'); g.drawImage(v, 0, 0);
  const d = g.getImageData(1000, 590, 800, 20).data;
  let r = 0, b = 0, n = 0;
  for (let y = 0; y < 20; y++) for (let x = 0; x < 799; x++) {
    const i = (y * 800 + x) * 4; r += Math.abs(d[i] - d[i + 4]); b += Math.abs(d[i + 2] - d[i + 6]); n++;
  }
  return { size: c.width + 'x' + c.height, strip: { r: +(r / n).toFixed(1), b: +(b / n).toFixed(1) }, png: c.toDataURL('image/png') };
})()`;

async function circle(seconds) {
  const box = await evaluate(`(() => { const r = document.getElementById('video').getBoundingClientRect(); return [r.x, r.y, r.width, r.height]; })()`);
  const [x0, y0, w, h] = box;
  const cx = x0 + w * 0.5, cy = y0 + h * 0.5, radius = Math.min(w, h) * 0.2;
  const end = Date.now() + seconds * 1000;
  for (let t = 0; Date.now() < end; t++) {
    const a = t / 20;
    await cdp('Input.dispatchMouseEvent', { type: 'mouseMoved', x: cx + radius * Math.cos(a), y: cy + radius * Math.sin(a) });
    await sleep(8);
  }
}

try {
  await cdp('Page.enable');
  await cdp('Page.bringToFront');
  await cdp('Page.navigate', { url: `${url}/login` });
  await sleep(2500);
  // A profile that is still signed in is sent on from the sign-in page.
  await evaluate(`(() => { const f = document.querySelector('form'); if (f) { f.password.value = ${JSON.stringify(secret)}; f.submit(); } })()`);
  await sleep(2500);
  for (const query of queries) {
    const label = query.replace(/[^\w=-]/g, '') || 'default';
    await cdp('Page.navigate', { url: `${url}/${query ? '?' + query : ''}` });
    await sleep(8000 + STILL_SECONDS * 1000);
    const shown = await evaluate(GRAB);
    writeFileSync(join(outDir, `shown-${label}.png`), Buffer.from(shown.png.split(',')[1], 'base64'));
    const state = await evaluate(`JSON.stringify({ state: window.heliostat.state, codec: window.heliostat.codec,
      viewerCodecs: window.heliostat.viewerCodecs })`);
    await circle(8);
    const f = JSON.parse(await evaluate('JSON.stringify(window.heliostat.frames)'));
    const host = JSON.parse(await evaluate('JSON.stringify(window.heliostat.host || {})'));
    console.log(JSON.stringify({ label, ...JSON.parse(state), size: shown.size, strip: shown.strip, fps: f.shownFps,
      decode: f.decode, receiveToDisplay: f.receiveToDisplay, drops: [f.decodeQueueDrops, f.sinkDrops],
      host: { capturedFps: host.capturedFps, sentKbps: host.sentKbps, droppedForQueue: host.droppedForQueue,
        converted: host.converted, encoded: host.encoded } }));
  }
} finally {
  try { await cdp('Browser.close'); } catch { /* closing */ }
  await sleep(1500);
  chrome.kill();
}
