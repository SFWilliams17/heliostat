// Render tools/chroma-page.html in a test Chrome on this PC and save it as a 1920x1080 PNG: the desktop picture
// trial/chroma_bench.py compares 4:2:0 and 4:4:4 on. Windows draws the text with ClearType (coloured subpixel
// edges), the hardest case for 4:2:0.
//
//   node tools/chroma-picture.mjs <out.png> <profile-dir> [photo.jpg]
//
// The photo is any local picture; it is served to the page and is not copied into the repo.
import { createServer } from 'node:http';
import { readFileSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { setTimeout as sleep } from 'node:timers/promises';
import { startChrome } from './test-chrome.mjs';

const [out, profile, photo = ''] = process.argv.slice(2);
if (!out || !profile) throw new Error('usage: chroma-picture.mjs <out.png> <profile-dir> [photo.jpg]');
const here = dirname(fileURLToPath(import.meta.url));

const server = createServer((req, res) => {
  const path = new URL(req.url, 'http://x').pathname;
  if (path === '/') { res.writeHead(200, { 'content-type': 'text/html' }); res.end(readFileSync(join(here, 'chroma-page.html'))); return; }
  if (path === '/photo' && photo) { res.writeHead(200, { 'content-type': 'image/jpeg' }); res.end(readFileSync(photo)); return; }
  res.writeHead(404); res.end();
});
await new Promise((r) => server.listen(0, '127.0.0.1', r));
const url = `http://127.0.0.1:${server.address().port}/${photo ? '?photo=/photo' : ''}`;

const port = Number(process.env.CDP_PORT || 9350);
let chrome, target;
try {
  ({ chrome, target } = await startChrome({ profile, port,
    args: ['--force-device-scale-factor=1', '--window-position=0,0', '--window-size=1000,700'] }));
} catch (error) { server.close(); throw error; }
const ws = new WebSocket(target.webSocketDebuggerUrl);
await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject; });
let nextId = 1;
const pending = new Map();
ws.onmessage = (e) => { const m = JSON.parse(e.data); if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); } };
const cdp = (method, params = {}) => new Promise((resolve) => { const id = nextId++; pending.set(id, resolve); ws.send(JSON.stringify({ id, method, params })); });

try {
  await cdp('Page.enable');
  await cdp('Emulation.setDeviceMetricsOverride', { width: 1920, height: 1080, deviceScaleFactor: 1, mobile: false });
  await cdp('Page.navigate', { url });
  await sleep(2500);
  const shot = await cdp('Page.captureScreenshot', { format: 'png', clip: { x: 0, y: 0, width: 1920, height: 1080, scale: 1 } });
  writeFileSync(out, Buffer.from(shot.result.data, 'base64'));
  console.log(`wrote ${out}`);
} finally {
  try { await cdp('Browser.close'); } catch { /* closing */ }
  await sleep(1000);
  chrome.kill();
  server.close();
}
