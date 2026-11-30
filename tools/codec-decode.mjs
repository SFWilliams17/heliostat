// Time WebCodecs decoding of the streams trial/codec_bench.py wrote, in a separate test Chrome on this PC.
//
//   node tools/codec-decode.mjs <bench-dir> <profile-dir> [filter]
//
// <bench-dir> holds the <clip>-<codec>-<kbps>.bin/.json pairs copied from the host. A local web server serves them
// on 127.0.0.1 (a secure page, as WebCodecs needs). For each stream the page checks whether Chrome will decode it
// in hardware, then feeds its frames at the stream's frame rate, as they would arrive, and times each frame from
// decode() to the decoder handing it back. [filter] keeps only files whose name contains it.
import { spawn } from 'node:child_process';
import { createServer } from 'node:http';
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { setTimeout as sleep } from 'node:timers/promises';

const [dir, profile, filter = ''] = process.argv.slice(2);
if (!dir || !profile) throw new Error('usage: codec-decode.mjs <bench-dir> <profile-dir> [filter]');
const streams = readdirSync(dir).filter((f) => f.endsWith('.json') && f !== 'results.json' && f.includes(filter))
  .map((f) => f.slice(0, -5)).sort();

const PAGE = `<!doctype html><meta charset="utf-8"><title>codec decode</title><body>decode test<script>
const hex = (b) => b.toString(16).padStart(2, '0');
function codecString(meta, bytes) {
  const level = (meta.caps.match(/level=\\(string\\)([0-9.]+)/) || [])[1] || '5.1';
  const [maj, min = 0] = level.split('.').map(Number);
  if (meta.codec.startsWith('h264')) {
    for (let i = 0; i + 6 < bytes.length; i++) {
      if (bytes[i] === 0 && bytes[i + 1] === 0 && bytes[i + 2] === 1 && (bytes[i + 3] & 0x1f) === 7)
        return 'avc1.' + hex(bytes[i + 4]) + hex(bytes[i + 5]) + hex(bytes[i + 6]);
    }
  }
  if (meta.codec === 'hevc') return 'hvc1.1.6.L' + (maj * 10 + min) * 3 + '.B0';
  if (meta.codec === 'av1') return 'av01.0.' + String((maj - 2) * 4 + min).padStart(2, '0') + 'M.08';
  return null;
}
const pct = (a, p) => { const s = [...a].sort((x, y) => x - y); return s[Math.min(s.length - 1, Math.round(p / 100 * (s.length - 1)))]; };
window.run = async (name) => {
  const meta = await (await fetch(name + '.json')).json();
  const bytes = new Uint8Array(await (await fetch(name + '.bin')).arrayBuffer());
  const codec = codecString(meta, bytes.subarray(0, meta.frames[0][1]));
  const config = { codec, optimizeForLatency: true, hardwareAcceleration: 'prefer-hardware' };
  const hw = (await VideoDecoder.isConfigSupported(config)).supported;
  const any = (await VideoDecoder.isConfigSupported({ ...config, hardwareAcceleration: 'no-preference' })).supported;
  if (!hw) config.hardwareAcceleration = 'no-preference';
  if (!any) return { name, codec, hw, supported: false };
  const sent = new Map(), times = [];
  let outputs = 0, error = null, size = null;
  const decoder = new VideoDecoder({
    output: (frame) => {
      const t = sent.get(frame.timestamp);
      if (t !== undefined) times.push(performance.now() - t);
      size = frame.codedWidth + 'x' + frame.codedHeight + ' shown ' + frame.displayWidth + 'x' + frame.displayHeight;
      outputs++; frame.close();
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
  const steady = times.slice(10);
  return { name, codec, hw, supported: true, frames: meta.frames.length, outputs, error, size,
    dec_ms_avg: steady.length ? +(steady.reduce((a, b) => a + b, 0) / steady.length).toFixed(2) : null,
    dec_ms_p95: steady.length ? +pct(steady, 95).toFixed(2) : null, dec_ms_max: steady.length ? +Math.max(...steady).toFixed(2) : null };
};
</script>`;

const server = createServer((req, res) => {
  const name = decodeURIComponent(new URL(req.url, 'http://x').pathname.slice(1));
  if (name === '') { res.writeHead(200, { 'content-type': 'text/html' }); res.end(PAGE); return; }
  if (!/^[\w.-]+\.(bin|json)$/.test(name)) { res.writeHead(404); res.end(); return; }
  try { res.writeHead(200); res.end(readFileSync(join(dir, name))); } catch { res.writeHead(404); res.end(); }
});
await new Promise((r) => server.listen(0, '127.0.0.1', r));
const httpPort = server.address().port;

const port = 9335;
const chrome = spawn('C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe', [`--user-data-dir=${profile}`,
  `--remote-debugging-port=${port}`, '--no-first-run', '--no-default-browser-check', '--mute-audio',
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
  if (r.result.exceptionDetails) throw new Error(JSON.stringify(r.result.exceptionDetails.exception && r.result.exceptionDetails.exception.description));
  return r.result.result.value;
};

try {
  await cdp('Page.enable');
  await cdp('Page.bringToFront'); // a background page gets throttled timers
  await cdp('Page.navigate', { url: `http://127.0.0.1:${httpPort}/` });
  await sleep(1500);
  console.log(JSON.stringify({ gpu: await evaluate(`(async () => { const a = await navigator.gpu?.requestAdapter(); return a ? a.info.vendor + ' ' + a.info.architecture + ' ' + a.info.description : 'unknown'; })()`) }));
  for (const name of streams) console.log(JSON.stringify(await evaluate(`window.run(${JSON.stringify(name)})`)));
} finally {
  try { await cdp('Browser.close'); } catch { /* closing */ }
  await sleep(1000);
  chrome.kill();
  server.close();
}
