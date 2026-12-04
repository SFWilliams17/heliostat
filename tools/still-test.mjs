// Still-screen test: what a still screen costs and how sharp it ends up on the page (trial/refine.py).
//
//   node tools/still-test.mjs <url> cookie:<file> <profile-dir> <out-dir> <step> [<step> ...]
//
// Streams in a separate test Chrome (tools/test-chrome.mjs) whose page is held at 1920x1080 with a scale of 1, so
// a screenshot of the page has the host's pixels one for one, and runs the steps in order:
//   open:<query>          load the page with this query (open: for none), wait 5 s
//   host:<command>        run a command on the host as dev over SSH (SSH_HOST, default heliostat-test-4), wait for it
//   bg:<command>          the same without waiting
//   hostlog:<command>     the same, and log what it prints
//   wait:<seconds>
//   shot:<name>           the page as shown (<out>/<name>.page.png) and the host's screen (grim, <out>/<name>.host.png)
//   series:<name>:<ms,..> page screenshots that many ms after the step starts, then one from the host at the end
//   input:<count>[:<ms>]  the page's input-to-display test; <ms> is the wait before each probe (a long one makes each
//                         probe the first input after an idle stretch), and each probe's row is logged too
//   mark:<label>          a line in the log
// Every second it logs the host's figures (video sent, refinement) and the page's (frames and bytes that arrived)
// to <out>/log.jsonl. trial/still_compare.py compares the screenshots.
import { execFile } from 'node:child_process';
import { mkdirSync, readFileSync, writeFileSync, appendFileSync } from 'node:fs';
import { join } from 'node:path';
import { promisify } from 'node:util';
import { setTimeout as sleep } from 'node:timers/promises';
import { startChrome } from './test-chrome.mjs';

const run = promisify(execFile);
const [url, cookieArg, profile, out, ...steps] = process.argv.slice(2);
if (!url || !cookieArg?.startsWith('cookie:') || !profile || !out || !steps.length) {
  throw new Error('usage: still-test.mjs <url> cookie:<file> <profile-dir> <out-dir> <step> ...');
}
const cookie = readFileSync(cookieArg.slice(7), 'utf8').trim();
const SSH = ['-F', process.env.SSH_CONFIG || 'C:/Hyper-V/heliostat-dev/ssh_config', process.env.SSH_HOST || 'heliostat-test-4'];
const SHOTS = '/home/dev/still-shots';
mkdirSync(out, { recursive: true });
const logFile = join(out, 'log.jsonl');
const log = (o) => { const line = JSON.stringify({ t: +(Date.now() / 1000).toFixed(3), ...o }); appendFileSync(logFile, line + '\n'); console.log(line); };

const host = async (command) => {
  const quoted = command.replace(/'/g, `'\\''`);
  const { stdout } = await run('ssh', [...SSH, `sudo -u dev bash -c 'export XDG_RUNTIME_DIR=/run/user/1000 WAYLAND_DISPLAY=wayland-1; ${quoted}'`],
    { maxBuffer: 64 << 20, encoding: 'buffer' });
  return stdout;
};

const port = Number(process.env.CDP_PORT || 9357);
const { chrome, target } = await startChrome({ profile, port, args: ['--window-position=40,40', '--window-size=1000,700',
  ...(process.env.CHROME_ARGS || '').split(' ').filter(Boolean)] });
const ws = new WebSocket(target.webSocketDebuggerUrl);
await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject; });
let nextId = 1;
const pending = new Map();
ws.onmessage = (e) => { const m = JSON.parse(e.data); if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); } };
const cdp = (method, params = {}) => new Promise((resolve) => { const id = nextId++; pending.set(id, resolve); ws.send(JSON.stringify({ id, method, params })); });
const evaluate = async (expression, awaitPromise = false) =>
  (await cdp('Runtime.evaluate', { expression, returnByValue: true, awaitPromise })).result.result?.value;

// One line a second: the host's report (its last), and what arrived on the page since the last line.
const SAMPLE = `JSON.stringify((() => { const h = window.heliostat, n = h.net, host = h.host || {};
  const since = window.__lastSample || 0, now = performance.now(); window.__lastSample = now;
  const arrived = n.bytes.filter((b) => b[0] > since);
  return { page: { frames: arrived.length, kbps: Math.round(arrived.reduce((a, b) => a + b[1], 0) * 8 / ((now - since) || 1)),
      sizes: arrived.map((b) => [Math.round(b[0]), b[1]]), state: h.state, transport: host.transport, lost: h.datagram && h.datagram.lost },
    host: { sentKbps: host.sentKbps, encodedKbps: host.encodedKbps, capturedFps: host.capturedFps, keyFrames: host.keyFrames,
      refine: host.refine, target: host.flow && host.flow.targetKbps, level: host.encoderLevelKbps, boost: host.boost } }; })())`;
let sampling = true;
const sampler = (async () => {
  while (sampling) {
    await sleep(1000);
    try { const s = await evaluate(SAMPLE); if (s) log({ sample: JSON.parse(s) }); } catch { /* page loading */ }
  }
})();

async function pageShot(name) {
  const r = await cdp('Page.captureScreenshot', { format: 'png', clip: { x: 0, y: 0, width: 1920, height: 1080, scale: 1 } });
  writeFileSync(join(out, `${name}.page.png`), Buffer.from(r.result.data, 'base64'));
}

async function hostShot(name) {
  const png = await host(`mkdir -p ${SHOTS} && grim ${SHOTS}/${name}.png && cat ${SHOTS}/${name}.png`);
  writeFileSync(join(out, `${name}.host.png`), png);
}

try {
  await cdp('Page.enable');
  await cdp('Page.bringToFront');
  await cdp('Emulation.setDeviceMetricsOverride', { width: 1920, height: 1080, deviceScaleFactor: 1, mobile: false });
  await cdp('Network.setCookie', { name: 'heliostat_session', value: cookie, domain: new URL(url).hostname, path: '/',
    secure: true, httpOnly: true, sameSite: 'Strict' });
  for (const step of steps) {
    const [kind, ...rest] = step.split(':');
    const arg = rest.join(':');
    const started = Date.now();
    if (kind === 'open') {
      await cdp('Page.navigate', { url: `${url}/${arg ? `?${arg}` : ''}` });
      await sleep(5000);
      // The meter and the buttons sit over the picture; the video is pinned to the host's size, one pixel for one.
      await evaluate(`(() => { const s = document.createElement('style'); s.textContent = '#meter, #controls { display: none !important } html { overflow: hidden } ' +
        'video { position: fixed; left: 0; top: 0; width: 1920px !important; height: 1080px !important; object-fit: fill }'; document.head.append(s); return 1; })()`);
    } else if (kind === 'host') {
      await host(arg);
    } else if (kind === 'hostlog') {
      log({ hostlog: arg, out: (await host(arg)).toString().trim() });
    } else if (kind === 'bg') {
      host(arg).catch((e) => log({ bgError: String(e) }));
    } else if (kind === 'wait') {
      await sleep(Number(arg) * 1000);
    } else if (kind === 'shot') {
      await pageShot(arg);
      await hostShot(arg);
    } else if (kind === 'series') {
      const [name, times] = arg.split(':');
      for (const ms of times.split(',').map(Number)) {
        await sleep(Math.max(0, started + ms - Date.now()));
        const at = Date.now() - started;
        await pageShot(`${name}-${ms}`);
        log({ series: name, ms, at });
      }
      await hostShot(name);
    } else if (kind === 'input') {
      const [count, settle] = arg.split(':').map(Number);
      const r = JSON.parse(await evaluate(`window.heliostat.measureInputDelay(${count || 20}, ${settle || 0}).then((x) => JSON.stringify(x))`, true));
      log({ input: r.summary, rows: r.results });
    } else if (kind === 'mark') {
      // nothing to do: the step itself is logged below
    } else {
      throw new Error(`unknown step ${step}`);
    }
    log({ step, ms: Date.now() - started });
  }
} finally {
  sampling = false;
  await sampler;
  try { await cdp('Browser.close'); } catch { /* closing */ }
  await sleep(1500);
  chrome.kill();
}
