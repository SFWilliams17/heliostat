// Windowed against fullscreen display timing, in a separate Chrome driven through the DevTools protocol.
//
// Starts Chrome with a throwaway profile, opens the test page, and reads the page's own timings: windowed, then
// fullscreen (entered with a click sent through the protocol, which Chrome accepts as a real user gesture), then
// windowed again. Fullscreen covers the whole screen for about 30 seconds. Chrome is closed at the end.
//
//   node tools/fullscreen-test.mjs http://localhost:8083/ <profile-dir>
import { spawn } from 'node:child_process';
import { setTimeout as sleep } from 'node:timers/promises';

const url = process.argv[2] || 'http://localhost:8083/';
const profile = process.argv[3];
const port = 9333;
const chromePath = 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe';
if (!profile) throw new Error('give a throwaway profile directory as the second argument');

const chrome = spawn(chromePath, [`--user-data-dir=${profile}`, `--remote-debugging-port=${port}`, '--no-first-run',
  '--no-default-browser-check', '--mute-audio', '--window-position=32,94', '--window-size=1157,1048', url], { stdio: 'ignore' });

let target;
for (let i = 0; i < 50 && !target; i++) {
  await sleep(200);
  try {
    const list = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
    target = list.find((t) => t.type === 'page' && t.url.startsWith(url.replace(/\/$/, '')));
  } catch { /* not up yet */ }
}
if (!target) { chrome.kill(); throw new Error('Chrome did not open the page'); }

const ws = new WebSocket(target.webSocketDebuggerUrl);
await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject; });
let nextId = 1;
const pending = new Map();
ws.onmessage = (event) => {
  const msg = JSON.parse(event.data);
  if (msg.id && pending.has(msg.id)) { pending.get(msg.id)(msg); pending.delete(msg.id); }
};
const cdp = (method, params = {}) => new Promise((resolve) => {
  const id = nextId++;
  pending.set(id, resolve);
  ws.send(JSON.stringify({ id, method, params }));
});
const evaluate = async (expression) => {
  const r = await cdp('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true });
  if (r.result.exceptionDetails) throw new Error(JSON.stringify(r.result.exceptionDetails));
  return r.result.result.value;
};

const sample = async (label) => {
  await sleep(8000); // the page's figures cover the last 5 seconds
  const v = JSON.parse(await evaluate(`JSON.stringify({ fs: !!document.fullscreenElement, size: [innerWidth, innerHeight],
    p2d: window.heliostat.frames.presentToDisplay, r2d: window.heliostat.frames.receiveToDisplay,
    fps: window.heliostat.frames.shownFps })`));
  console.log(JSON.stringify({ label, ...v }));
};
const inputDelay = async (label) => {
  const r = JSON.parse(await evaluate(`window.heliostat.measureInputDelay(25).then((x) => JSON.stringify(x.summary))`));
  console.log(JSON.stringify({ label, fs: JSON.parse(await evaluate('!!document.fullscreenElement')),
    presented: r.inputToPresented, display: r.inputToDisplay,
    host: r.hostInjectToCapture && r.hostInjectToCapture.p50 }));
};

try {
  await sleep(4000);
  await cdp('Page.bringToFront');
  await sample('windowed 1');
  await sample('windowed 2');
  await inputDelay('windowed input');

  // Click the page's fullscreen button with a real (trusted) mouse event.
  const box = JSON.parse(await evaluate(`(() => { const b = [...document.querySelectorAll('#controls button')]
    .find((x) => x.textContent.startsWith('Fullscreen')); const r = b.getBoundingClientRect();
    return JSON.stringify({ x: r.x + r.width / 2, y: r.y + r.height / 2 }); })()`));
  for (const type of ['mousePressed', 'mouseReleased']) {
    await cdp('Input.dispatchMouseEvent', { type, x: box.x, y: box.y, button: 'left', clickCount: 1 });
  }
  await sleep(1500);
  await sample('fullscreen 1');
  await sample('fullscreen 2');
  await inputDelay('fullscreen input');

  await evaluate('(navigator.keyboard && navigator.keyboard.unlock && navigator.keyboard.unlock(), document.exitFullscreen())');
  await sleep(1000);
  await sample('windowed 3');
} finally {
  try { await cdp('Browser.close'); } catch { /* already closing */ }
  await sleep(1500);
  chrome.kill();
}
