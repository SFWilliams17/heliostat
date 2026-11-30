// Watch the stream's link figures in a separate test Chrome for a while, printing one line every 2 seconds.
//
//   node tools/net-watch.mjs <url> cookie:<file> <profile-dir> <seconds> [label]
//
// Uses a session cookie (value in the file), so no password is typed. Prints, per sample: connection state, frame
// rate, link kbit/s, the longest gap between frames, drops and reconnects, and the host's flow-control figures.
import { spawn } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { setTimeout as sleep } from 'node:timers/promises';

const [url, cookieArg, profile, seconds = '30', label = ''] = process.argv.slice(2);
if (!url || !cookieArg?.startsWith('cookie:') || !profile) throw new Error('usage: net-watch.mjs <url> cookie:<file> <profile-dir> <seconds> [label]');
const cookie = readFileSync(cookieArg.slice(7), 'utf8').trim();
const port = 9335;
const chrome = spawn('C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe', [`--user-data-dir=${profile}`,
  `--remote-debugging-port=${port}`, '--no-first-run', '--no-default-browser-check', '--mute-audio', '--window-position=32,94',
  '--window-size=1157,1048', 'about:blank'], { stdio: 'ignore' });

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
const evaluate = async (expression) => (await cdp('Runtime.evaluate', { expression, returnByValue: true })).result.result.value;

const started = Date.now();
try {
  await cdp('Page.enable');
  await cdp('Page.bringToFront');
  await cdp('Network.setCookie', { name: 'heliostat_session', value: cookie, domain: new URL(url).hostname, path: '/',
    secure: true, httpOnly: true, sameSite: 'Strict' });
  await cdp('Page.navigate', { url: `${url}/` });
  await sleep(4000);
  while (Date.now() - started < Number(seconds) * 1000) {
    const v = JSON.parse(await evaluate(`JSON.stringify((() => { const h = window.heliostat || {}; const n = h.net || {};
      const f = (h.host && h.host.flow) || {}; return { state: h.state, fps: h.frames && h.frames.shownFps,
      r2p: h.frames && h.frames.receiveToPresent && h.frames.receiveToPresent.avg, kbps: n.window && n.window.kbps,
      gap: n.window && n.window.longestGapMs, over250: n.window && n.window.gapsOver250ms, drops: n.drops,
      reconnects: n.reconnects, outages: n.outages, ackMs: f.ackMs, floor: f.ackFloorMs, queue: f.queueMs, backlog: f.backlogMs,
      target: f.targetKbps, skipped: h.host && h.host.droppedForQueue }; })())`));
    console.log(JSON.stringify({ label, t: Math.round((Date.now() - started) / 1000), ...v }));
    await sleep(2000);
  }
} finally {
  try { await cdp('Browser.close'); } catch { /* closing */ }
  await sleep(1500);
  chrome.kill();
}
