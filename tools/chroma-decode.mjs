// What Chrome on this PC decodes in 4:4:4 through WebCodecs, and whether the full colour reaches the screen.
//
//   node tools/chroma-decode.mjs make <picture.png> <dir>      short streams of the picture scrolling, with ffmpeg
//   node tools/chroma-decode.mjs run <dir> <profile-dir> [filter]
//
// "make" encodes 2 s at 60 fps of the picture scrolling 6 px a frame, on the CPU, as 4:2:0 and as 4:4:4 in each
// codec (H.264 High 4:4:4 Predictive, HEVC Range Extensions, VP9 profile 1, AV1 High), at 8 Mbit/s, and writes
// <name>.bin with a <name>.json index (codec string, frames). trial/chroma_bench.py can write streams too.
//
// "run" opens each stream in a test Chrome: VideoDecoder.isConfigSupported with hardware preferred and with no
// preference, then a real decode at the stream's frame rate, timing each frame from decode() to output. It notes
// the decoded frame's format, and checks the first frame's colour detail three ways: the decoded frame drawn to a
// canvas, and the same frame shown through a MediaStreamTrackGenerator and a <video> as webcodecs.html shows it,
// then drawn from the video. The check reads the picture's strip of one-pixel red and blue columns
// (tools/chroma-page.html): full colour keeps neighbouring columns apart, 4:2:0 blends them to purple.
import { execFileSync, spawn } from 'node:child_process';
import { createServer } from 'node:http';
import { readdirSync, readFileSync, writeFileSync, mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { setTimeout as sleep } from 'node:timers/promises';

const [mode, ...rest] = process.argv.slice(2);

// ---- make ------------------------------------------------------------------------------------------------------
const STREAMS = {
  // name: [ffmpeg encoder arguments, container, codec string ('sps' = read from the stream)]
  'h264-420': [['-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-profile:v', 'high', '-preset', 'superfast', '-tune', 'zerolatency'], 'h264', 'sps'],
  'h264-444': [['-c:v', 'libx264', '-pix_fmt', 'yuv444p', '-profile:v', 'high444', '-preset', 'superfast', '-tune', 'zerolatency'], 'h264', 'sps'],
  'hevc-420': [['-c:v', 'libx265', '-pix_fmt', 'yuv420p', '-preset', 'superfast', '-tune', 'zerolatency', '-x265-params', 'log-level=error'], 'hevc', 'sps'],
  'hevc-444': [['-c:v', 'libx265', '-pix_fmt', 'yuv444p', '-preset', 'superfast', '-tune', 'zerolatency', '-x265-params', 'log-level=error'], 'hevc', 'sps'],
  'vp9-420': [['-c:v', 'libvpx-vp9', '-pix_fmt', 'yuv420p', '-deadline', 'realtime', '-cpu-used', '8', '-row-mt', '1'], 'ivf', 'vp09.00.40.08'],
  'vp9-444': [['-c:v', 'libvpx-vp9', '-pix_fmt', 'yuv444p', '-deadline', 'realtime', '-cpu-used', '8', '-row-mt', '1'], 'ivf', 'vp09.01.40.08.03'],
  'av1-420': [['-c:v', 'libaom-av1', '-pix_fmt', 'yuv420p', '-usage', 'realtime', '-cpu-used', '8', '-row-mt', '1'], 'ivf', 'av01.0.08M.08'],
  'av1-444': [['-c:v', 'libaom-av1', '-pix_fmt', 'yuv444p', '-usage', 'realtime', '-cpu-used', '8', '-row-mt', '1'], 'ivf', 'av01.1.08M.08.0.000'],
};

function make(picture, dir) {
  mkdirSync(dir, { recursive: true });
  const fps = 60, frames = 120;
  const scroll = `[0:v][0:v]vstack,crop=1920:1080:0:'mod(n*6,1080)'`;
  for (const [name, [args, container, codec]] of Object.entries(STREAMS)) {
    const raw = join(dir, `${name}.${container === 'ivf' ? 'ivf' : container}`);
    execFileSync('ffmpeg', ['-hide_banner', '-loglevel', 'error', '-y', '-loop', '1', '-framerate', String(fps), '-i', picture,
      '-filter_complex', scroll, '-frames:v', String(frames), '-colorspace', 'bt709', '-color_primaries', 'bt709',
      '-color_trc', 'bt709', '-color_range', 'tv', '-b:v', '8M', '-g', '600', '-bf', '0', ...args,
      '-f', container, raw]);
    const packets = JSON.parse(execFileSync('ffprobe', ['-v', 'error', '-show_packets', '-show_entries',
      'packet=pos,size,flags', '-of', 'json', raw]).toString()).packets;
    const bytes = readFileSync(raw);
    writeFileSync(join(dir, `${name}.bin`), bytes);
    writeFileSync(join(dir, `${name}.json`), JSON.stringify({ codec, kind: container, fps,
      frames: packets.map((p) => [Number(p.pos) + (container === 'ivf' ? 12 : 0), Number(p.size), p.flags.includes('K') ? 1 : 0]) }));
    console.log(`${name}: ${packets.length} frames, ${(bytes.length * 8 / (frames / fps) / 1e6).toFixed(2)} Mbit/s`);
  }
}

// ---- run -------------------------------------------------------------------------------------------------------
const PAGE = `<!doctype html><meta charset="utf-8"><title>chroma decode</title><body>
<video id="v" autoplay muted playsinline style="width:480px"></video><script>
const hex = (b) => b.toString(16).padStart(2, '0');
function unescape(bytes, n) {
  const b = [];
  for (let i = 0, zeros = 0; i < bytes.length && b.length < n; i++) {
    if (zeros >= 2 && bytes[i] === 3) { zeros = 0; continue; }
    zeros = bytes[i] === 0 ? zeros + 1 : 0;
    b.push(bytes[i]);
  }
  return b;
}
function codecFromStream(bytes) {   // as webcodecs.html does
  for (let i = 0; i + 4 < bytes.length; i++) {
    if (bytes[i] !== 0 || bytes[i + 1] !== 0 || bytes[i + 2] !== 1) continue;
    const nal = bytes[i + 3];
    if ((nal & 0x9f) === 7) return 'avc1.' + hex(bytes[i + 4]) + hex(bytes[i + 5]) + hex(bytes[i + 6]);
    if (nal === 0x42 && bytes[i + 4] === 0x01) {
      const b = unescape(bytes.subarray(i + 5), 13);
      const space = ['', 'A', 'B', 'C'][b[1] >> 6], tier = (b[1] & 0x20) ? 'H' : 'L';
      let compat = ((b[2] << 24) | (b[3] << 16) | (b[4] << 8) | b[5]) >>> 0, reversed = 0;
      for (let k = 0; k < 32; k++) { reversed = ((reversed << 1) | (compat & 1)) >>> 0; compat >>>= 1; }
      const c = b.slice(6, 12);
      while (c.length && c[c.length - 1] === 0) c.pop();
      return ['hvc1', space + (b[1] & 0x1f), reversed.toString(16).toUpperCase(), tier + b[12], ...c.map((x) => x.toString(16).toUpperCase())].join('.');
    }
  }
  return null;
}
// Colour detail in the strip of one-pixel red and blue columns: mean difference of R and of B between neighbours.
function stripDetail(source, w, h) {
  const c = new OffscreenCanvas(w, h), g = c.getContext('2d');
  g.drawImage(source, 0, 0, w, h);
  const d = g.getImageData(1000, 590, 800, 20).data;
  let r = 0, b = 0, n = 0;
  for (let y = 0; y < 20; y++) for (let x = 0; x < 799; x++) {
    const i = (y * 800 + x) * 4;
    r += Math.abs(d[i] - d[i + 4]); b += Math.abs(d[i + 2] - d[i + 6]); n++;
  }
  return { r: +(r / n).toFixed(1), b: +(b / n).toFixed(1) };
}
const pct = (a, p) => { const s = [...a].sort((x, y) => x - y); return s[Math.min(s.length - 1, Math.round(p / 100 * (s.length - 1)))]; };
async function shown(frame) {   // through a track generator into a <video>, as webcodecs.html shows frames
  const gen = new MediaStreamTrackGenerator({ kind: 'video' }), writer = gen.writable.getWriter();
  const v = document.getElementById('v');
  v.srcObject = new MediaStream([gen]);
  v.play().catch(() => {});
  const painted = new Promise((r) => v.requestVideoFrameCallback(() => r(true)));
  for (let k = 0; k < 6; k++) {
    await writer.write(new VideoFrame(frame, { timestamp: frame.timestamp + k * 100000 }));
    await new Promise((r) => setTimeout(r, 100));
  }
  const shownOne = await Promise.race([painted, new Promise((r) => setTimeout(() => r(false), 3000))]);
  const result = shownOne ? stripDetail(v, v.videoWidth, v.videoHeight) : 'no frame shown';
  writer.close(); v.srcObject = null;
  return result;
}
window.run = async (name) => {
  const meta = await (await fetch(name + '.json')).json();
  const bytes = new Uint8Array(await (await fetch(name + '.bin')).arrayBuffer());
  const codec = meta.codec === 'sps' ? codecFromStream(bytes.subarray(0, meta.frames[0][1] + meta.frames[0][0])) : meta.codec;
  const config = { codec, optimizeForLatency: true, hardwareAcceleration: 'prefer-hardware' };
  const hw = (await VideoDecoder.isConfigSupported(config)).supported;
  const any = (await VideoDecoder.isConfigSupported({ ...config, hardwareAcceleration: 'no-preference' })).supported;
  const sw = (await VideoDecoder.isConfigSupported({ ...config, hardwareAcceleration: 'prefer-software' })).supported;
  if (!any) return { name, codec, hw, sw, supported: false };
  if (!hw) config.hardwareAcceleration = 'no-preference';
  const sent = new Map(), times = [];
  let outputs = 0, error = null, format = null, first = null;
  const decoder = new VideoDecoder({
    output: (frame) => {
      const t = sent.get(frame.timestamp);
      if (t !== undefined) times.push(performance.now() - t);
      format = frame.format + ' ' + frame.codedWidth + 'x' + frame.codedHeight;
      if (!first) first = frame; else frame.close();
      outputs++;
    },
    error: (e) => { error = String(e); },
  });
  decoder.configure(config);
  const period = 1000 / meta.fps, start = performance.now() + 50;
  for (let i = 0; i < meta.frames.length && !error; i++) {
    const [offset, length, key] = meta.frames[i];
    const wait = start + i * period - performance.now();
    if (wait > 1) await new Promise((r) => setTimeout(r, wait));
    const timestamp = Math.round(i * 1e6 / meta.fps);
    sent.set(timestamp, performance.now());
    try {
      decoder.decode(new EncodedVideoChunk({ type: key ? 'key' : 'delta', timestamp, data: bytes.subarray(offset, offset + length) }));
    } catch (e) { error = error || String(e); }
  }
  if (!error) { try { await decoder.flush(); } catch (e) { error = error || String(e); } }
  if (decoder.state !== 'closed') decoder.close();
  let canvas = null, video = null;
  if (first) {
    canvas = stripDetail(first, first.displayWidth, first.displayHeight);
    try { video = await shown(first); } catch (e) { video = String(e); }
    first.close();
  }
  const steady = times.slice(10);
  return { name, codec, hw, sw, supported: true, frames: meta.frames.length, outputs, error, format,
    dec_ms_avg: steady.length ? +(steady.reduce((a, b) => a + b, 0) / steady.length).toFixed(2) : null,
    dec_ms_p95: steady.length ? +pct(steady, 95).toFixed(2) : null, dec_ms_max: steady.length ? +Math.max(...steady).toFixed(2) : null,
    strip_canvas: canvas, strip_video: video };
};
window.reference = async () => {   // the picture itself, for the strip's figures without any encoding
  const img = new Image(); img.src = 'picture.png'; await img.decode();
  return stripDetail(img, img.width, img.height);
};
</script>`;

async function run(dir, profile, filter = '') {
  const streams = readdirSync(dir).filter((f) => f.endsWith('.json') && f !== 'results.json' && f.includes(filter))
    .map((f) => f.slice(0, -5)).sort();
  const server = createServer((req, res) => {
    const name = decodeURIComponent(new URL(req.url, 'http://x').pathname.slice(1));
    if (name === '') { res.writeHead(200, { 'content-type': 'text/html' }); res.end(PAGE); return; }
    if (!/^[\w.-]+\.(bin|json|png)$/.test(name)) { res.writeHead(404); res.end(); return; }
    let body;
    try { body = readFileSync(join(dir, name)); } catch { res.writeHead(404); res.end(); return; }
    res.writeHead(200); res.end(body);
  });
  await new Promise((r) => server.listen(0, '127.0.0.1', r));
  const port = 9337;
  const chrome = spawn('C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe', [`--user-data-dir=${profile}`,
    `--remote-debugging-port=${port}`, '--no-first-run', '--no-default-browser-check', '--mute-audio',
    '--disable-features=CalculateNativeWinOcclusion', '--disable-backgrounding-occluded-windows',
    '--disable-renderer-backgrounding', '--disable-background-timer-throttling',
    '--window-position=32,94', '--window-size=900,600', 'about:blank'], { stdio: 'ignore' });
  let target;
  for (let i = 0; i < 50 && !target; i++) {
    await sleep(200);
    try { target = (await (await fetch(`http://127.0.0.1:${port}/json/list`)).json()).find((t) => t.type === 'page'); } catch { /* starting */ }
  }
  if (!target) { chrome.kill(); server.close(); throw new Error('Chrome did not start'); }
  const ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject; });
  let nextId = 1;
  const pending = new Map();
  ws.onmessage = (e) => { const m = JSON.parse(e.data); if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); } };
  const cdp = (method, params = {}) => new Promise((resolve) => { const id = nextId++; pending.set(id, resolve); ws.send(JSON.stringify({ id, method, params })); });
  const evaluate = async (expression) => {
    const r = await cdp('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true });
    if (!r.result) throw new Error(JSON.stringify(r.error || r));
    if (r.result.exceptionDetails) throw new Error(JSON.stringify(r.result.exceptionDetails.exception && r.result.exceptionDetails.exception.description));
    return r.result.result.value;
  };
  try {
    await cdp('Page.enable');
    await cdp('Page.bringToFront');
    await cdp('Page.navigate', { url: `http://127.0.0.1:${server.address().port}/` });
    await sleep(1500);
    console.log(JSON.stringify({ chrome: await evaluate('navigator.userAgent'),
      gpu: await evaluate(`(async () => { const a = await navigator.gpu?.requestAdapter(); return a ? a.info.vendor + ' ' + a.info.architecture + ' ' + a.info.description : 'unknown'; })()`) }));
    try { console.log(JSON.stringify({ reference: await evaluate('window.reference()') })); } catch { /* no picture.png */ }
    for (const name of streams) console.log(JSON.stringify(await evaluate(`window.run(${JSON.stringify(name)})`)));
  } finally {
    try { await cdp('Browser.close'); } catch { /* closing */ }
    await sleep(1000);
    chrome.kill();
    server.close();
  }
}

if (mode === 'make') make(...rest);
else if (mode === 'run') await run(...rest);
else throw new Error('usage: chroma-decode.mjs make <picture.png> <dir> | run <dir> <profile-dir> [filter]');
