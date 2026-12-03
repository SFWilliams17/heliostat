// Checks that the host screen follows the window (trial/resize.js, trial/resize.py) in a separate Chrome driven
// through the DevTools protocol, and how long each change takes.
//
//   node tools/resize-test.mjs <url> <password-file> <profile-dir> <out-dir> [changes] [steps]
//
// <url> is the server root on localhost (an SSH forward to a sender started with --insecure-http). The password is
// read from the file and typed into the sign-in form; it is never printed. HOST_RUN is a JSON list, the command that
// runs a shell command on the host as the desktop's user, for example
//   ["ssh","-F","C:/Hyper-V/heliostat-dev/ssh_config","heliostat-test-2","asdev"]
// The host desktop must show a window titled "keys" running `stty -icanon; cat > /tmp/keys.txt` (typed keys are
// checked against it) and one titled "text" with still text (the sharpness comparison uses its area).
// [steps]: changes,sharp,delay,viewers (default changes,sharp). delay runs the input-delay test at two window sizes (it
// needs the cursor in the video and a dark screen where it looks, so close the text and keys windows first). viewers
// opens a second window as a second viewer. NOINPUT=1 sends no pointer moves or keys during the changes (for a clean CPU
// figure). Each result is one JSON line.
import { spawn, execFileSync } from 'node:child_process';
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { setTimeout as sleep } from 'node:timers/promises';
import { inflateSync } from 'node:zlib';

const [url, passwordFile, profile, outDir, changeCount = '24', stepList = 'changes,sharp'] = process.argv.slice(2);
if (!url || !passwordFile || !profile || !outDir) throw new Error('usage: resize-test.mjs <url> <password-file> <profile-dir> <out-dir> [changes] [steps]');
const steps = new Set(stepList.split(','));
const HOST_RUN = JSON.parse(process.env.HOST_RUN || '[]');
const secret = readFileSync(passwordFile, 'utf8').trim();
mkdirSync(outDir, { recursive: true });
const out = (o) => console.log(JSON.stringify(o));

// On the host: a shell command's output (as a Buffer).
const host = (command) => {
  if (!HOST_RUN.length) throw new Error('HOST_RUN is not set');
  const [program, ...args] = HOST_RUN;
  // Quoted once for the remote shell, so redirections happen on the desktop user's side.
  return execFileSync(program, [...args, `'${command.replaceAll("'", "'\''")}'`], { maxBuffer: 64 << 20 });
};
const hostText = (command) => host(command).toString().trim();

// PNG: enough of a decoder for grim's and Chrome's pictures (8 bits, RGB or RGBA, not interlaced). Returns luma.
function decodePng(buf) {
  let pos = 8, width = 0, height = 0, type = 0;
  const idat = [];
  while (pos < buf.length) {
    const len = buf.readUInt32BE(pos), name = buf.toString('ascii', pos + 4, pos + 8), data = buf.subarray(pos + 8, pos + 8 + len);
    if (name === 'IHDR') { width = data.readUInt32BE(0); height = data.readUInt32BE(4); type = data[9]; if (data[8] !== 8 || data[12]) throw new Error('unsupported png'); }
    if (name === 'IDAT') idat.push(data);
    pos += 12 + len;
  }
  const bpp = type === 6 ? 4 : type === 2 ? 3 : (() => { throw new Error(`png colour type ${type}`); })();
  const raw = inflateSync(Buffer.concat(idat)), stride = width * bpp, px = Buffer.alloc(stride * height);
  for (let y = 0; y < height; y++) {
    const f = raw[y * (stride + 1)], line = raw.subarray(y * (stride + 1) + 1, (y + 1) * (stride + 1)), row = y * stride;
    for (let i = 0; i < stride; i++) {
      const a = i >= bpp ? px[row + i - bpp] : 0, b = y ? px[row - stride + i] : 0, c = i >= bpp && y ? px[row - stride + i - bpp] : 0;
      let v = line[i];
      if (f === 1) v += a; else if (f === 2) v += b; else if (f === 3) v += (a + b) >> 1;
      else if (f === 4) { const p = a + b - c, pa = Math.abs(p - a), pb = Math.abs(p - b), pc = Math.abs(p - c); v += pa <= pb && pa <= pc ? a : pb <= pc ? b : c; }
      px[row + i] = v & 255;
    }
  }
  const luma = new Float32Array(width * height);
  for (let i = 0; i < width * height; i++) luma[i] = 0.299 * px[i * bpp] + 0.587 * px[i * bpp + 1] + 0.114 * px[i * bpp + 2];
  return { width, height, luma };
}
// Bilinear resampling of a luma picture to another size.
function resample(img, width, height) {
  const outL = new Float32Array(width * height), sx = img.width / width, sy = img.height / height;
  for (let y = 0; y < height; y++) {
    const fy = Math.min(img.height - 1, Math.max(0, (y + 0.5) * sy - 0.5)), y0 = Math.floor(fy), y1 = Math.min(img.height - 1, y0 + 1), wy = fy - y0;
    for (let x = 0; x < width; x++) {
      const fx = Math.min(img.width - 1, Math.max(0, (x + 0.5) * sx - 0.5)), x0 = Math.floor(fx), x1 = Math.min(img.width - 1, x0 + 1), wx = fx - x0;
      const L = img.luma, w = img.width;
      outL[y * width + x] = (L[y0 * w + x0] * (1 - wx) + L[y0 * w + x1] * wx) * (1 - wy) + (L[y1 * w + x0] * (1 - wx) + L[y1 * w + x1] * wx) * wy;
    }
  }
  return { width, height, luma: outL };
}
// PSNR and how much edge contrast is left (1 = as sharp as the original), over a rectangle of two same-sized pictures.
function compare(shown, original, [x0, y0, w, h]) {
  let se = 0, n = 0, gShown = 0, gOrig = 0;
  for (let y = y0; y < y0 + h - 1; y++) for (let x = x0; x < x0 + w - 1; x++) {
    const i = y * original.width + x, d = shown.luma[i] - original.luma[i];
    se += d * d; n++;
    gShown += Math.abs(shown.luma[i + 1] - shown.luma[i]) + Math.abs(shown.luma[i + original.width] - shown.luma[i]);
    gOrig += Math.abs(original.luma[i + 1] - original.luma[i]) + Math.abs(original.luma[i + original.width] - original.luma[i]);
  }
  return { psnr: +(10 * Math.log10(255 * 255 / (se / n))).toFixed(2), edges: +(gShown / gOrig).toFixed(3) };
}

const port = 9338;
const chrome = spawn('C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe', [`--user-data-dir=${profile}`,
  `--remote-debugging-port=${port}`, '--no-first-run', '--no-default-browser-check', '--mute-audio',
  '--autoplay-policy=no-user-gesture-required',
  '--disable-features=CalculateNativeWinOcclusion', '--disable-backgrounding-occluded-windows', '--disable-renderer-backgrounding',
  '--disable-background-timer-throttling', '--window-position=40,40', '--window-size=1200,900', 'about:blank'], { stdio: 'ignore' });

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
  const r = await cdp('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true, userGesture: true });
  if (r.result.exceptionDetails) throw new Error(r.result.exceptionDetails.text + ' ' + JSON.stringify(r.result.exceptionDetails.exception && r.result.exceptionDetails.exception.description));
  return r.result.result.value;
};
const json = async (expression) => JSON.parse(await evaluate(`JSON.stringify(${expression})`));
const signIn = async (query) => {
  await cdp('Page.navigate', { url: `${url}/login` });
  await sleep(2000);
  if ((await evaluate('location.pathname')) === '/login')
    await evaluate(`(() => { const f = document.querySelector('form'); f.password.value = ${JSON.stringify(secret)}; f.submit(); })()`);
  await sleep(1500);
  await cdp('Page.navigate', { url: `${url}/${query}` });
  for (let i = 0; i < 40; i++) {
    await sleep(500);
    if (await evaluate('!!(window.heliostat && window.heliostat.frames && window.heliostat.frames.count > 5)')) return;
  }
  throw new Error('no video: ' + await evaluate('JSON.stringify({ state: window.heliostat && window.heliostat.state, visible: document.visibilityState, host: window.heliostat.host })'));
};
// A point of the picture, given as a fraction of its size, in page coordinates.
const pagePoint = (fx, fy) => json(`(() => { const v = document.getElementById('video'); const r = v.getBoundingClientRect();
  const s = Math.min(r.width / v.videoWidth, r.height / v.videoHeight);
  return { x: r.left + (r.width - v.videoWidth * s) / 2 + ${fx} * v.videoWidth * s, y: r.top + (r.height - v.videoHeight * s) / 2 + ${fy} * v.videoHeight * s }; })()`);
const mouseTo = async (fx, fy) => { const p = await pagePoint(fx, fy); await cdp('Input.dispatchMouseEvent', { type: 'mouseMoved', x: p.x, y: p.y }); };
const typeKey = async (ch) => {
  const upper = ch.toUpperCase(), digit = /\d/.test(ch);
  const base = { key: ch, code: digit ? `Digit${ch}` : `Key${upper}`, windowsVirtualKeyCode: upper.charCodeAt(0) };
  await cdp('Input.dispatchKeyEvent', { type: 'keyDown', text: ch, ...base });
  await cdp('Input.dispatchKeyEvent', { type: 'keyUp', ...base });
};
const clients = () => JSON.parse(hostText('hyprctl -i 0 clients -j'));
const screenSize = () => { const m = JSON.parse(hostText('hyprctl -i 0 monitors -j'))[0]; return [m.width, m.height]; };
const cursorPos = () => hostText('hyprctl -i 0 cursorpos').split(',').map((v) => parseInt(v, 10));
// CPU seconds used so far by the sender and the desktop's processes (Hyprland, the portal, PipeWire, WirePlumber).
const CPU_SCRIPT = Buffer.from(`import os
names = {"Hyprland": "hyprland", "pipewire": "pipewire", "wireplumber": "wireplumber"}
tick = os.sysconf("SC_CLK_TCK")
total = {}
for pid in filter(str.isdigit, os.listdir("/proc")):
    try:
        stat = open(f"/proc/{pid}/stat").read()
        cmd = open(f"/proc/{pid}/cmdline", "rb").read()
    except OSError:
        continue
    comm = stat[stat.index("(") + 1:stat.rindex(")")]
    fields = stat[stat.rindex(")") + 2:].split()
    name = ("sender" if b"sender_ws.py" in cmd else "portal" if b"xdg-desktop-portal-hyprland" in cmd
            else names.get(comm))
    if name:
        total[name] = total.get(name, 0) + (int(fields[11]) + int(fields[12])) / tick
print(__import__("json").dumps(total))`).toString('base64');
const cpu = () => JSON.parse(hostText(`echo ${CPU_SCRIPT} | base64 -d | python3`));
const cpuSince = (a, b) => Object.fromEntries(Object.keys(b).map((k) => [k, +((b[k] - (a[k] || 0))).toFixed(3)]));
const summary = (values) => {
  const v = [...values].sort((a, b) => a - b);
  return v.length ? { n: v.length, min: v[0], median: v[Math.floor(v.length / 2)], p90: v[Math.floor(v.length * 0.9)], max: v[v.length - 1] } : null;
};

try {
  await sleep(1000);
  await cdp('Page.enable');
  await cdp('Page.bringToFront');
  await signIn(process.env.QUERY || '');
  const { result: { windowId } } = await cdp('Browser.getWindowForTarget');
  out({ step: 'stream', dpr: await evaluate('devicePixelRatio'), codec: await evaluate('window.heliostat.codec'),
    resize: await json('window.heliostat.resize'), screen: screenSize() });

  if (steps.has('changes')) {
    // Where the keys window is, as a fraction of the screen: the pointer goes there so typed keys reach it.
    const [sw, sh] = screenSize();
    const keys = clients().find((c) => c.title === 'keys');
    const kx = (keys.at[0] + keys.size[0] / 2) / sw, ky = (keys.at[1] + keys.size[1] / 2) / sh;
    const keysBefore = Number(hostText('stat -c %s /tmp/keys.txt'));   // cat keeps its offset: count what it adds
    await evaluate("document.getElementById('video').focus()");
    await mouseTo(kx, ky);
    await sleep(300);
    const SIZES = [[1200, 900], [1000, 700], [1500, 950], [900, 640], [1300, 760], [1100, 1000], [1600, 1000], [800, 600]];
    const typed = [];
    const results = [];
    // CPU over a quiet stretch first, as long as the changes will take, to subtract.
    const quietSeconds = Number(changeCount) * 2.2;
    const quiet0 = cpu();
    await sleep(quietSeconds * 1000);
    const quiet1 = cpu();
    const busy0 = cpu(), busyStart = Date.now();
    for (let i = 0; i < Number(changeCount); i++) {
      const [width, height] = SIZES[(i + 1) % SIZES.length];
      const before = await evaluate('window.heliostat.resize.changes.length');
      const errorsBefore = await evaluate('window.heliostat.errors');
      const startedAt = await evaluate('performance.now()');
      await cdp('Browser.setWindowBounds', { windowId, bounds: { width, height } });
      // Input while the window and then the host screen change: a pointer move and three keys, spread over it.
      for (const [wait, fx, fy] of process.env.NOINPUT ? [] : [[50, kx, ky], [250, kx + 0.01, ky], [500, kx, ky + 0.01]]) {
        await sleep(wait);
        await mouseTo(fx, fy);
        const ch = String.fromCharCode(97 + (typed.length % 26));
        await typeKey(ch);
        typed.push(ch);
      }
      let change = null;
      for (let t = 0; t < 60 && !change; t++) {
        await sleep(100);
        change = await json(`window.heliostat.resize.changes.length > ${before} ? window.heliostat.resize.changes[window.heliostat.resize.changes.length - 1] : null`);
      }
      await sleep(800);
      const during = cursorPos();
      // Once settled, a pointer move must land exactly where it points in the new picture.
      if (!process.env.NOINPUT) await mouseTo(kx + 0.02, ky);
      await sleep(300);
      const page = await json(`(() => { const h = window.heliostat; return { gaps: h.net.gaps.filter((g) => g[0] >= ${startedAt}).map((g) => g[1]),
        errors: h.errors, area: h.resize.area, screen: h.resize.screen, exact: h.resize.exact, video: [document.getElementById('video').videoWidth, document.getElementById('video').videoHeight],
        lost: h.datagram ? h.datagram.lost : null, decodeQueueDrops: h.frames.decodeQueueDrops }; })()`);
      const [w, h] = screenSize();
      const [cx, cy] = cursorPos();
      const [dx, dy] = during;
      const r = { step: 'change', i, window: [width, height], area: page.area, screen: [w, h], video: page.video, exact: page.exact,
        toShownMs: change && change.toShownMs, hostMs: change && change.hostMs, waitedMs: change && change.waitedMs,
        longestGapMs: page.gaps.length ? +Math.max(...page.gaps).toFixed(1) : null, decoderErrors: page.errors - errorsBefore,
        // How far the pointer was from where it should be: after the moves made during the change (the test's own page
        // point can be a frame stale while the layout changes), and after a move once settled.
        pointerDuring: [dx - Math.round(kx * w), dy - Math.round((ky + 0.01) * h)],
        pointer: [cx - Math.round((kx + 0.02) * w), cy - Math.round(ky * h)] };
      results.push(r);
      out(r);
    }
    const busy1 = cpu(), busySeconds = (Date.now() - busyStart) / 1000;
    const quiet = cpuSince(quiet0, quiet1), busy = cpuSince(busy0, busy1);
    out({ step: 'cpu', quietSeconds, busySeconds: +busySeconds.toFixed(1), quiet, busy,
      perChangeMs: Object.fromEntries(Object.keys(busy).map((k) => [k, +(((busy[k] - (quiet[k] || 0) * busySeconds / quietSeconds) / results.length) * 1000).toFixed(1)])) });
    await sleep(500);
    const got = hostText(`tail -c +${keysBefore + 1} /tmp/keys.txt`);
    const ok = results.filter((r) => r.toShownMs !== null);
    out({ step: 'changes summary', changes: results.length, followed: ok.length,
      sizesMatch: results.filter((r) => r.screen[0] === r.video[0] && r.screen[1] === r.video[1]).length,
      exact: results.filter((r) => r.exact).length,
      toShownMs: summary(ok.map((r) => r.toShownMs)), hostMs: summary(ok.map((r) => r.hostMs)),
      longestGapMs: summary(results.map((r) => r.longestGapMs).filter((v) => v !== null)),
      decoderErrors: results.reduce((a, r) => a + r.decoderErrors, 0),
      pointerOffBy: summary(results.map((r) => Math.max(Math.abs(r.pointer[0]), Math.abs(r.pointer[1])))),
      pointerDuringOffBy: summary(results.map((r) => Math.max(Math.abs(r.pointerDuring[0]), Math.abs(r.pointerDuring[1])))),
      keys: { typed: typed.length, arrived: got.length, same: got === typed.join('') } });
  }

  if (steps.has('delay')) {
    for (const [width, height] of [[1000, 700], [1500, 950]]) {
      await cdp('Browser.setWindowBounds', { windowId, bounds: { width, height } });
      await sleep(2500);
      const r = JSON.parse(await evaluate('window.heliostat.measureInputDelay(20).then(JSON.stringify)'));
      out({ step: 'delay', window: [width, height], screen: screenSize(), video: await json("[document.getElementById('video').videoWidth, document.getElementById('video').videoHeight]"),
        missed: r.results.filter((x) => x.missed).length, summary: r.summary });
    }
  }

  if (steps.has('viewers')) {
    // A second viewer in its own window: the most recent request wins, the other sees the picture scaled.
    await cdp('Browser.setWindowBounds', { windowId, bounds: { width: 1200, height: 900 } });
    await sleep(2000);
    const state = (e) => e(`JSON.stringify({ resize: window.heliostat.resize, video: [document.getElementById('video').videoWidth, document.getElementById('video').videoHeight] })`).then(JSON.parse);
    const first = () => state(evaluate);
    out({ step: 'viewers', when: 'one viewer', screen: screenSize(), first: await first() });
    const { result: { targetId } } = await cdp('Target.createTarget', { url: 'about:blank', newWindow: true });
    await sleep(1000);
    const t2 = (await (await fetch(`http://127.0.0.1:${port}/json/list`)).json()).find((t) => t.id === targetId);
    const ws2 = new WebSocket(t2.webSocketDebuggerUrl);
    await new Promise((resolve) => { ws2.onopen = resolve; });
    let id2 = 1;
    const pending2 = new Map();
    ws2.onmessage = (e) => { const m = JSON.parse(e.data); if (m.id && pending2.has(m.id)) { pending2.get(m.id)(m); pending2.delete(m.id); } };
    const cdp2 = (method, params = {}) => new Promise((resolve) => { const id = id2++; pending2.set(id, resolve); ws2.send(JSON.stringify({ id, method, params })); });
    const evaluate2 = async (expression) => (await cdp2('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true })).result.result.value;
    const { result: { windowId: window2 } } = await cdp2('Browser.getWindowForTarget');
    await cdp2('Browser.setWindowBounds', { windowId: window2, bounds: { left: 300, top: 120, width: 1000, height: 700 } });
    await cdp2('Page.navigate', { url: `${url}/${process.env.QUERY || ''}` });   // shares the first window's sign-in
    await sleep(5000);
    const second = () => state(evaluate2);
    out({ step: 'viewers', when: 'second viewer connected', screen: screenSize(), first: await first(), second: await second() });
    await cdp('Browser.setWindowBounds', { windowId, bounds: { width: 1300, height: 850 } });
    await sleep(2500);
    out({ step: 'viewers', when: 'first viewer resized', screen: screenSize(), first: await first(), second: await second() });
    await cdp('Target.closeTarget', { targetId });
    ws2.close();
    await sleep(2000);
    out({ step: 'viewers', when: 'second viewer left', screen: screenSize(), first: await first() });
  }

  if (steps.has('sharp')) {
    // The page's picture against grim's at the same moment, over the still text window.
    const shot = async (name) => {
      await evaluate("document.getElementById('meter').style.display = 'none'; document.getElementById('controls').style.display = 'none'");
      await sleep(300);
      const page = Buffer.from((await cdp('Page.captureScreenshot', { format: 'png' })).result.data, 'base64');
      const grim = host('grim -t png -l 0 -');
      writeFileSync(`${outDir}/${name}-page.png`, page);
      writeFileSync(`${outDir}/${name}-grim.png`, grim);
      await evaluate("document.getElementById('meter').style.display = ''; document.getElementById('controls').style.display = ''");
      const text = clients().find((c) => c.title === 'text');
      return { page: decodePng(page), grim: decodePng(grim), text,
        // The picture inside the video element (object-fit: contain leaves bars), in device pixels.
        video: await json(`(() => { const v = document.getElementById('video'), r = v.getBoundingClientRect(), d = devicePixelRatio;
          const s = Math.min(r.width / v.videoWidth, r.height / v.videoHeight), w = v.videoWidth * s, h = v.videoHeight * s;
          return { left: (r.left + (r.width - w) / 2) * d, top: (r.top + (r.height - h) / 2) * d, width: w * d, height: h * d }; })()`) };
    };
    for (const [label, query, width, height] of [['follows', '', 1300, 900], ['scaled', '?resize=0', 1100, 800]]) {
      if (query !== (process.env.QUERY || '')) await signIn(query);
      await cdp('Browser.setWindowBounds', { windowId, bounds: { width, height } });
      await sleep(2500);
      const s = await shot(label);
      // The displayed picture cut out of the page screenshot and brought to the screen's size (no change when 1:1).
      const v = s.video, crop = { width: Math.round(v.width), height: Math.round(v.height), luma: new Float32Array(Math.round(v.width) * Math.round(v.height)) };
      for (let y = 0; y < crop.height; y++) for (let x = 0; x < crop.width; x++)
        crop.luma[y * crop.width + x] = s.page.luma[(Math.round(v.top) + y) * s.page.width + Math.round(v.left) + x];
      const shown = crop.width === s.grim.width && crop.height === s.grim.height ? crop : resample(crop, s.grim.width, s.grim.height);
      const rect = [s.text.at[0] + 4, s.text.at[1] + 4, s.text.size[0] - 8, s.text.size[1] - 8];
      out({ step: 'sharp', label, window: [width, height], screen: [s.grim.width, s.grim.height], shownAt: [crop.width, crop.height],
        scale: +(crop.width / s.grim.width).toFixed(3), ...compare(shown, s.grim, rect) });
    }
  }
} finally {
  ws.close();
  chrome.kill();
}
