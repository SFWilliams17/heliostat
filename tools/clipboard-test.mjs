// End-to-end clipboard test in a separate test Chrome: text copied on this PC must be what an app on the host
// pastes, and the other way round; then how long each direction takes.
//
//   node tools/clipboard-test.mjs <url> <password-file> <profile-dir> [rounds | off-page | off-host]
//
// off-page opens the page with ?clipboard=0, off-host expects a sender started with --no-clipboard: both check
// that this PC's clipboard does not reach the host.
//
// <url> is a test sender's root (e.g. https://heliostat-gpu.example.ts.net:8086); the password is typed into the
// sign-in form and never printed. The host is reached over SSH to act as an app there (trial/clipboard_probe.py,
// which needs wl-clipboard); HOST_SSH and HOST_TRIAL override where.
//
// This uses the PC's real clipboard, the only one Chrome has. Its text is saved first and put back at the end, and
// a test text is put in before the page opens, so nothing of the user's reaches the host. A picture or files on
// the clipboard cannot be put back. Chrome's clipboard permission is granted through the DevTools protocol, and
// focus is emulated, so the test window need not be in front.
import { spawn, spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { setTimeout as sleep } from 'node:timers/promises';

const [url, passwordFile, profile, roundsArg = '20'] = process.argv.slice(2);
if (!url || !passwordFile || !profile) throw new Error('usage: clipboard-test.mjs <url> <password-file> <profile-dir> [rounds]');
const rounds = +roundsArg;
const off = roundsArg.startsWith('off-') ? roundsArg : null;
const password = readFileSync(passwordFile, 'utf8').trim();
const hostSsh = (process.env.HOST_SSH || 'ssh -F C:/Hyper-V/heliostat-dev/ssh_config heliostat-gpu').split(' ');
const hostTrial = process.env.HOST_TRIAL || '/home/dev/trial-clipboard';
const hostEnv = `sudo -u dev env XDG_RUNTIME_DIR=/run/user/1000 WAYLAND_DISPLAY=${process.env.HOST_WAYLAND || 'wayland-1'}`;
const port = 9338;

const sha = (text) => createHash('sha256').update(Buffer.from(text.replace(/\r\n/g, '\n'), 'utf8')).digest('hex');
const out = (o) => console.log(JSON.stringify(o));
let failures = 0;
const check = (name, ok, detail = {}) => { if (!ok) failures++; out({ check: name, ok, ...detail }); };

// The host, as an app would see it.
function host(command, input = '') {
  const r = spawnSync(hostSsh[0], [...hostSsh.slice(1), `${hostEnv} python3 ${hostTrial}/clipboard_probe.py ${command}`],
    { input: Buffer.from(input, 'utf8'), encoding: 'utf8', timeout: 30000 });
  if (r.status !== 0) throw new Error(`host ${command} failed: ${r.stderr}`);
  return JSON.parse(r.stdout);
}

// This PC's clipboard, outside Chrome.
const powershell = (script, input) => spawnSync('powershell', ['-NoProfile', '-Command',
  `[Console]::OutputEncoding = [Console]::InputEncoding = [Text.Encoding]::UTF8; ${script}`],
  { input: input === undefined ? undefined : Buffer.from(input, 'utf8'), encoding: 'utf8', timeout: 20000 });
const saved = powershell('Get-Clipboard -Raw').stdout.replace(/\r?\n$/, '');
const setPcClipboard = (text) => powershell('Set-Clipboard -Value ([Console]::In.ReadToEnd())', text);

const small = 'Grüße from the PC ✓ 日本語 עברית 👩‍🚀\ttab\nsecond line';
const fromHostSmall = 'copied on the host: naïve café ☕ 東京 Ελληνικά 🚀\nline two';
// About `bytes` of UTF-8 with two-, three- and four-byte characters in it.
const large = (bytes, tag) => {
  const line = `${tag} 0123456789 abcdefghijklmnopqrstuvwxyz äöü 日本語 🚀\n`;
  return line.repeat(Math.floor(bytes / Buffer.byteLength(line)));
};

const first = `heliostat clipboard test ${Date.now()} ✓`;

const chrome = spawn('C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe', [`--user-data-dir=${profile}`,
  `--remote-debugging-port=${port}`, '--no-first-run', '--no-default-browser-check', '--autoplay-policy=no-user-gesture-required',
  '--mute-audio', '--window-position=32,94', '--window-size=1157,1048', 'about:blank'], { stdio: 'ignore' });
let target;
for (let i = 0; i < 50 && !target; i++) {
  await sleep(200);
  try { target = (await (await fetch(`http://127.0.0.1:${port}/json/list`)).json()).find((t) => t.type === 'page'); } catch { /* starting */ }
}
if (!target) { chrome.kill(); throw new Error('Chrome did not start'); }
const ws = new WebSocket(target.webSocketDebuggerUrl);
await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject; });
let nextId = 1;
const waiting = new Map();
ws.onmessage = (e) => { const m = JSON.parse(e.data); if (m.id && waiting.has(m.id)) { waiting.get(m.id)(m); waiting.delete(m.id); } };
const cdp = (method, params = {}) => new Promise((resolve) => { const id = nextId++; waiting.set(id, resolve); ws.send(JSON.stringify({ id, method, params })); });
const evaluate = async (expression) => {
  const r = await cdp('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true });
  if (r.result.exceptionDetails) throw new Error(JSON.stringify(r.result.exceptionDetails.exception || r.result.exceptionDetails.text));
  return r.result.result.value;
};
const stats = async () => JSON.parse(await evaluate('JSON.stringify({ ...window.heliostat.clipboard, log: undefined, n: window.heliostat.clipboard.log.length })'));
const until = async (condition, ms = 5000) => {
  for (const end = Date.now() + ms; Date.now() < end; await sleep(15)) if (await evaluate(condition)) return true;
  return false;
};
const pcClipboard = () => evaluate('navigator.clipboard.readText()');

// Copy `text` on this PC and let the page notice, as it does when it gets focus. Returns the page's timings.
async function pcCopies(text, expectSend = true) {
  const before = (await stats()).n;
  await evaluate(`navigator.clipboard.writeText(${JSON.stringify(text)}).then(() => { window.dispatchEvent(new Event('focus')); })`);
  if (!expectSend) { await sleep(800); return null; }
  if (!await until(`window.heliostat.clipboard.log.length > ${before}`)) return null;
  return JSON.parse(await evaluate('JSON.stringify(window.heliostat.clipboard.log.at(-1))'));
}
// Copy `text` on the host as an app does. Returns the page's timings with the whole trip added.
async function hostCopies(text, expectArrival = true) {
  const before = (await stats()).n;
  const copied = host('copy', text);
  if (!await until(`window.heliostat.clipboard.log.length > ${before}`, expectArrival ? 5000 : 1500)) return null;
  const entry = JSON.parse(await evaluate('JSON.stringify(window.heliostat.clipboard.log.at(-1))'));
  // From the app starting its copy to the text being on this PC's clipboard, all on the host's clock.
  if (entry.hostAt) entry.copyToClipboardMs = +(entry.hostAt + entry.totalMs - copied.startMs).toFixed(2);
  if (entry.hostAt) entry.appToAnnouncedMs = +(entry.hostAt - copied.startMs).toFixed(2);
  return entry;
}
const summary = (rows, key) => {
  const v = rows.map((r) => r && r[key]).filter(Number.isFinite).sort((a, b) => a - b);
  if (!v.length) return null;
  return { n: v.length, min: v[0], p50: v[Math.floor(v.length / 2)], p95: v[Math.min(v.length - 1, Math.floor(v.length * 0.95))], max: v[v.length - 1] };
};

try {
  await cdp('Page.enable');
  await cdp('Browser.grantPermissions', { origin: new URL(url).origin, permissions: ['clipboardReadWrite', 'clipboardSanitizedWrite'] });
  await cdp('Emulation.setFocusEmulationEnabled', { enabled: true });
  await cdp('Page.navigate', { url: `${url}/login` });
  await sleep(2500);
  setPcClipboard(first);   // as late as possible: whatever the user copies after this, the page would send
  await evaluate(`(() => { const f = document.querySelector('form'); f.password.value = ${JSON.stringify(password)}; f.submit(); })()`);
  await sleep(5000);
  out({ step: 'signed in', at: await evaluate('location.href'), state: await evaluate('window.heliostat && window.heliostat.state') });
  if (off) {
    let text = first, sentBefore = null;
    if (off === 'off-page') {
      // The page as it opened after sign-in has the clipboard on and sends the first text; then open it with
      // the clipboard off and copy something new.
      await until('window.heliostat.clipboard.toHost > 0', 8000);
      sentBefore = host('paste').sha256 === sha(first);
      await cdp('Page.navigate', { url: `${url}/?clipboard=0` });
      await sleep(4000);
      text = `copied with the clipboard off ${Date.now()}`;
      setPcClipboard(text);
    }
    await evaluate("window.dispatchEvent(new Event('focus'))");
    await sleep(1500);
    const meter = await evaluate("document.getElementById('meter').textContent.split(String.fromCharCode(10)).find((l) => l.startsWith('clipboard'))");
    check(`${off}: this PC's clipboard does not reach the host`, host('paste').sha256 !== sha(text) && sentBefore !== false,
      { meter, pageHasClipboard: await evaluate("typeof window.heliostat.clipboard !== 'undefined'"), sentWhileOn: sentBefore });
    throw off;
  }
  await until('window.heliostat.clipboard.toHost > 0', 8000);
  const start = await stats();
  start.changeEvent = await evaluate("'onclipboardchange' in navigator.clipboard");
  out({ step: 'clipboard', state: start.state, permission: start.permission, maxBytes: start.max,
    chrome: await evaluate('navigator.userAgent.split("Chrome/")[1].split(" ")[0]'),
    changeEvent: start.changeEvent, focused: await evaluate('document.hasFocus()'),
    visibility: await evaluate('document.visibilityState') });

  // 1. What the PC held when the page opened (put there from outside Chrome) is on the host.
  let pasted = host('paste');
  check('PC clipboard at page load reaches the host', pasted.sha256 === sha(first), { toHost: start.toHost, pasted, want: Buffer.byteLength(first) });

  // 2. PC to host and host to PC, with text that is not ASCII.
  await pcCopies(small);
  pasted = host('paste');
  check('PC to host, not ASCII', pasted.sha256 === sha(small), { bytes: pasted.bytes });
  let before = await stats();
  await sleep(800);
  check('no echo after PC to host', (await stats()).fromHost === before.fromHost && sha(await pcClipboard()) === sha(small));

  await hostCopies(fromHostSmall);
  check('host to PC, not ASCII', sha(await pcClipboard()) === sha(fromHostSmall), { bytes: Buffer.byteLength(fromHostSmall) });
  before = await stats();
  await evaluate("window.dispatchEvent(new Event('focus'))");
  await sleep(800);
  pasted = host('paste');
  check('no echo after host to PC', (await stats()).toHost === before.toHost && pasted.sha256 === sha(fromHostSmall) &&
    !pasted.types.some((t) => t.includes('heliostat')), { hostTypes: pasted.types });

  // 3. A large paste each way, just under the limit.
  const big = large(start.max - 2000, 'PC');
  const bigTiming = await pcCopies(big);
  pasted = host('paste');
  check('PC to host, large', pasted.sha256 === sha(big), { bytes: pasted.bytes, timing: bigTiming });
  const bigBack = large(start.max - 2000, 'host');
  const bigBackTiming = await hostCopies(bigBack);
  check('host to PC, large', sha(await pcClipboard()) === sha(bigBack), { bytes: Buffer.byteLength(bigBack), timing: bigBackTiming });

  // 4. Over the limit, each way: refused, said so, and the other side keeps what it had.
  const tooBig = large(start.max + 5000, 'PC');
  await pcCopies(tooBig, false);
  pasted = host('paste');
  check('PC to host over the limit is not sent', pasted.sha256 === sha(bigBack) && /too big/.test((await stats()).state),
    { bytes: Buffer.byteLength(tooBig), state: (await stats()).state });
  await pcCopies(small);
  await hostCopies(large(start.max + 5000, 'host'), false);
  check('host to PC over the limit is not sent', sha(await pcClipboard()) === sha(small) && /too big/.test((await stats()).state),
    { state: (await stats()).state });

  // 5. A copy made in another program while the page keeps focus: Chrome's clipboardchange event, where it exists.
  if (start.changeEvent) {
    const outside = `copied outside Chrome ${Date.now()} ✓`;
    before = await stats();
    setPcClipboard(outside);
    await until(`window.heliostat.clipboard.toHost > ${before.toHost}`, 3000);
    check('a copy in another program while the page has focus is noticed', host('paste').sha256 === sha(outside));
  }

  // 6. How long a copy takes, each way.
  out({ step: 'clock', ...JSON.parse(await evaluate('JSON.stringify(window.heliostat.clipboard.clock)')) });
  out({ step: 'round trip', ...(await evaluate('window.heliostat.measureRoundTrip(50)')) });
  for (const [label, size] of [['short text (about 60 bytes)', 0], ['100 kB', 100000], ['1 MB', start.max - 2000]]) {
    const toHost = [], fromHost = [];
    const count = size > 200000 ? Math.min(rounds, 10) : rounds;
    for (let i = 0; i < count; i++) {
      toHost.push(await pcCopies(size ? large(size, `PC ${i}`) : `PC copy ${i} ${Date.now()} ✓ 日本語`));
      await sleep(100 + Math.random() * 100);
      fromHost.push(await hostCopies(size ? large(size, `host ${i}`) : `host copy ${i} ${Date.now()} ✓ 日本語`));
      await sleep(100 + Math.random() * 100);
    }
    out({ step: 'PC to host', what: label, missed: toHost.filter((r) => !r || r.error).length,
      readPcClipboard: summary(toHost, 'readMs'), focusToHostHasIt: summary(toHost, 'totalMs'), focusToConfirmed: summary(toHost, 'toAckMs') });
    out({ step: 'host to PC', what: label, missed: fromHost.filter((r) => !r || r.error).length,
      appToAnnounced: summary(fromHost, 'appToAnnouncedMs'), hostReadsApp: summary(fromHost, 'hostReadMs'),
      announcedToPage: summary(fromHost, 'hostToPageMs'), writePcClipboard: summary(fromHost, 'writeMs'),
      announcedToOnPcClipboard: summary(fromHost, 'totalMs'), appCopyToOnPcClipboard: summary(fromHost, 'copyToClipboardMs') });
  }
  const end = await stats();
  out({ step: 'totals', toHost: end.toHost, fromHost: end.fromHost, heldKeys: end.heldKeys, state: end.state });
  out({ step: 'done', failures });
} catch (error) {
  if (error !== off) throw error;
} finally {
  try { await cdp('Browser.close'); } catch { /* closing */ }
  await sleep(1500);
  chrome.kill();
  if (saved) setPcClipboard(saved); else powershell('Set-Clipboard -Value $null');
  out({ step: 'PC clipboard put back', hadText: !!saved });
}
process.exit(failures ? 1 : 0);
