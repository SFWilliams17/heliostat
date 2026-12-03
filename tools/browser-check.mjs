// Sign in and stream in a separate Chrome driven through the DevTools protocol, then read the page's timings.
//
//   node tools/browser-check.mjs <url> <password-file> <profile-dir> [spki-hash] [label]
//
// <url> is the server root (e.g. https://localhost:8083). The password is read from the file and typed into the
// sign-in form; it is never printed. Give `cookie:<file>` instead to set an existing session cookie (its value in
// the file) and skip the form. [spki-hash] (base64 SHA-256 of the certificate's public key) makes this Chrome
// accept that one self-signed certificate and no other; leave it empty for a real certificate.
import { spawn } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { setTimeout as sleep } from 'node:timers/promises';

const [url, passwordFile, profile, spki = '', label = ''] = process.argv.slice(2);
if (!url || !passwordFile || !profile) throw new Error('usage: browser-check.mjs <url> <password-file> <profile-dir> [spki] [label]');
const cookieMode = passwordFile.startsWith('cookie:');
const secret = readFileSync(cookieMode ? passwordFile.slice(7) : passwordFile, 'utf8').trim();
const port = 9334;
const args = [`--user-data-dir=${profile}`, `--remote-debugging-port=${port}`, '--no-first-run', '--no-default-browser-check', '--mute-audio',
  '--window-position=32,94', '--window-size=1157,1048',
  // a window that others cover would count as hidden and show no frames
  '--disable-features=CalculateNativeWinOcclusion', '--disable-backgrounding-occluded-windows', '--disable-renderer-backgrounding'];
if (spki) args.push(`--ignore-certificate-errors-spki-list=${spki}`);
const chrome = spawn('C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe', [...args, 'about:blank'], { stdio: 'ignore' });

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
  if (r.result.exceptionDetails) throw new Error(r.result.exceptionDetails.text + ' ' + JSON.stringify(r.result.exceptionDetails.exception && r.result.exceptionDetails.exception.description));
  return r.result.result.value;
};
const out = (o) => console.log(JSON.stringify({ label, ...o }));

try {
  await sleep(1500);
  await cdp('Page.enable');
  await cdp('Page.bringToFront'); // a window behind others gets meaningless display times
  if (cookieMode) {
    const r = await cdp('Network.setCookie', { name: 'heliostat_session', value: secret, domain: new URL(url).hostname,
      path: '/', secure: true, httpOnly: true, sameSite: 'Strict' });
    out({ step: 'session cookie set', ok: !!(r.result && r.result.success) });
    await cdp('Page.navigate', { url: `${url}/` });
  } else {
    await cdp('Page.navigate', { url: `${url}/login` });
    await sleep(2500);
    out({ step: 'sign-in page', at: await evaluate('location.href'), secure: await evaluate('window.isSecureContext') });
    await evaluate(`(() => { const f = document.querySelector('form'); f.password.value = ${JSON.stringify(secret)}; f.submit(); })()`);
  }
  await sleep(6000);
  out({ step: 'after sign-in', at: await evaluate('location.href'), state: await evaluate('window.heliostat && window.heliostat.state'),
    codec: await evaluate('window.heliostat && window.heliostat.codec') });
  for (const n of [1, 2]) {
    await sleep(6000);
    out({ step: `frames ${n}`, ...JSON.parse(await evaluate(`JSON.stringify({ p2d: window.heliostat.frames.presentToDisplay.avg,
      r2p: window.heliostat.frames.receiveToPresent.avg, r2d: window.heliostat.frames.receiveToDisplay.avg,
      fps: window.heliostat.frames.shownFps, hostSent: window.heliostat.host && window.heliostat.host.sent && window.heliostat.host.sent.avg })`)) });
  }
  out({ step: 'round trip', ...(await evaluate('window.heliostat.measureRoundTrip(50)')) });
  const s = JSON.parse(await evaluate('window.heliostat.measureInputDelay(25).then((x) => JSON.stringify(x.summary))'));
  out({ step: 'input delay', missed: s.missed, presented: s.inputToPresented, display: s.inputToDisplay,
    host: s.hostInjectToCapture && s.hostInjectToCapture.p50 });
} finally {
  try { await cdp('Browser.close'); } catch { /* closing */ }
  await sleep(1500);
  chrome.kill();
}
