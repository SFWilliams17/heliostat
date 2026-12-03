// The viewer's side of a congestion run: stream in a separate test Chrome and print one line a second.
//
//   node tools/congestion-test.mjs <url> cookie:<file> <profile-dir> <seconds> [input test times, e.g. 12,50,110] [page query]
//
// Uses a session cookie (value in the file), so no password is typed. CHROME_ARGS adds Chrome flags (a certificate to
// trust, for example). Each line is JSON with this PC's clock (t,
// seconds): frames really put on screen in that second and the longest wait between two of them (counted with the
// video element's own frame callback, so frames that arrive but cannot be decoded do not count), the longest wait
// between two arriving frames, and the page's running totals (frames given up, packets rebuilt, reconnects).
// At each input test time (seconds from the start) it runs the page's input-to-display test, 20 moves, and prints
// its summary as a line of its own. tools/congestion-run.sh runs this beside the host's logs.
import { spawn } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { setTimeout as sleep } from 'node:timers/promises';

const [url, cookieArg, profile, seconds = '150', inputAt = '', query = ''] = process.argv.slice(2);
if (!url || !cookieArg?.startsWith('cookie:') || !profile) throw new Error('usage: congestion-test.mjs <url> cookie:<file> <profile-dir> <seconds> [input times] [query]');
const cookie = readFileSync(cookieArg.slice(7), 'utf8').trim();
const port = Number(process.env.CDP_PORT || 9337);   // another test Chrome on the same port would be driven instead
const chrome = spawn('C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe', [`--user-data-dir=${profile}`,
  `--remote-debugging-port=${port}`, '--no-first-run', '--no-default-browser-check', '--autoplay-policy=no-user-gesture-required', '--mute-audio',
  // A window that another covers must go on showing frames, or the run measures nothing (CLAUDE.md).
  '--disable-features=CalculateNativeWinOcclusion', '--disable-backgrounding-occluded-windows', '--disable-renderer-backgrounding',
  '--disable-background-timer-throttling', '--window-position=32,94',
  '--window-size=1157,1048', ...(process.env.CHROME_ARGS || '').split(' ').filter(Boolean), 'about:blank'], { stdio: 'ignore' });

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
const evaluate = async (expression, awaitPromise = false) =>
  (await cdp('Runtime.evaluate', { expression, returnByValue: true, awaitPromise })).result.result.value;

// Counts frames as the video element shows them, and the waits between them, apart from the page's own counters.
const WATCH = `(() => { const v = document.querySelector('video'); const w = window.__watch = { shown: 0, gapMax: 0, last: 0, gaps250: 0 };
  const tick = (now) => { if (w.last) { const g = now - w.last; if (g > w.gapMax) w.gapMax = g; if (g > 250) w.gaps250++; }
    w.last = now; w.shown++; v.requestVideoFrameCallback(tick); };
  v.requestVideoFrameCallback(tick); return 1; })()`;
const SAMPLE = `JSON.stringify((() => { const h = window.heliostat, n = h.net, w = window.__watch, now = performance.now();
  const arrive = n.gaps.filter((g) => g[0] > now - 1000).map((g) => g[1]);
  // A freeze still going on counts as it grows, not only once the next frame ends it.
  const out = { state: h.state, visible: document.visibilityState, shown: w.shown, shownGapMax: Math.round(Math.max(w.gapMax, w.last ? now - w.last : 0)),
    gaps250: w.gaps250, arriveGapMax: Math.round(Math.max(0, ...arrive, n.lastArrival ? now - n.lastArrival : 0)),
    drops: n.drops, reconnects: n.reconnects, transport: h.host && h.host.transport,
    r2p: h.frames && h.frames.receiveToPresent && h.frames.receiveToPresent.avg,
    decodeQueueDrops: h.frames && h.frames.decodeQueueDrops, dg: h.datagram && { ...h.datagram }, dgError: h.datagramError,
    audio: h.audio && { underruns: h.audio.underruns, bufferedMs: h.audio.bufferedMs } };
  w.shown = 0; w.gapMax = 0; w.gaps250 = 0; return out; })())`;

const started = Date.now();
const elapsed = () => (Date.now() - started) / 1000;
const inputTimes = inputAt.split(',').filter(Boolean).map(Number);
let inputRunning = false;
try {
  await cdp('Page.enable');
  await cdp('Page.bringToFront');
  await cdp('Network.setCookie', { name: 'heliostat_session', value: cookie, domain: new URL(url).hostname, path: '/',
    secure: true, httpOnly: true, sameSite: 'Strict' });
  await cdp('Page.navigate', { url: `${url}/${query ? `?${query}` : ''}` });
  await sleep(4000);
  await evaluate(WATCH);
  console.log(JSON.stringify({ t: Date.now() / 1000, start: true }));
  for (let i = 1; elapsed() < Number(seconds); i++) {
    await sleep(Math.max(0, started + 4000 + i * 1000 - Date.now()));
    const s = JSON.parse(await evaluate(SAMPLE));
    console.log(JSON.stringify({ t: Date.now() / 1000, ...s }));
    if (inputTimes.length && elapsed() >= inputTimes[0] && !inputRunning) {
      inputTimes.shift();
      inputRunning = true;
      const from = Date.now() / 1000;
      evaluate('window.heliostat.measureInputDelay(20).then((x) => JSON.stringify(x.summary))', true).then((summary) => {
        inputRunning = false;
        console.log(JSON.stringify({ input: JSON.parse(summary), from, to: Date.now() / 1000 }));
      });
    }
  }
  for (let i = 0; i < 150 && inputRunning; i++) await sleep(100);
} finally {
  try { await cdp('Browser.close'); } catch { /* closing */ }
  await sleep(1500);
  chrome.kill();
}
