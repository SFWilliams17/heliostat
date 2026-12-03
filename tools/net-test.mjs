// One network-condition run in a separate test Chrome: stream for a while, then summarise how it held up.
//
//   node tools/net-test.mjs <url> cookie:<file> <profile-dir> [label] [seconds] [page query, e.g. input=websocket]
//
// Uses a session cookie (value in the file), so no password is typed. After a 6 s warm-up it samples the page every
// second for <seconds> (default 20), then runs the input-to-screen test (20 moves). Prints one JSON summary line:
// frame rate, bitrate, gaps between frames, freezes, drops, the host's flow figures and input delay.
import { spawn } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { setTimeout as sleep } from 'node:timers/promises';

const [url, cookieArg, profile, label = '', seconds = '20', query = ''] = process.argv.slice(2);
if (!url || !cookieArg?.startsWith('cookie:') || !profile) throw new Error('usage: net-test.mjs <url> cookie:<file> <profile-dir> [label] [seconds]');
const cookie = readFileSync(cookieArg.slice(7), 'utf8').trim();
const port = 9336;
const chrome = spawn('C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe', [`--user-data-dir=${profile}`,
  `--remote-debugging-port=${port}`, '--no-first-run', '--no-default-browser-check', '--autoplay-policy=no-user-gesture-required', '--mute-audio',
  // A window that another covers must go on showing frames, or the run measures nothing (CLAUDE.md).
  '--disable-features=CalculateNativeWinOcclusion', '--disable-backgrounding-occluded-windows', '--disable-renderer-backgrounding',
  '--disable-background-timer-throttling', '--window-position=32,94',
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
const evaluate = async (expression, awaitPromise = false) =>
  (await cdp('Runtime.evaluate', { expression, returnByValue: true, awaitPromise })).result.result.value;

const pct = (values, p) => { const v = values.filter(Number.isFinite).sort((a, b) => a - b); return v.length ? v[Math.min(v.length - 1, Math.floor(v.length * p))] : null; };
const avg = (values) => { const v = values.filter(Number.isFinite); return v.length ? +(v.reduce((a, b) => a + b, 0) / v.length).toFixed(1) : null; };

try {
  await cdp('Page.enable');
  await cdp('Page.bringToFront');
  await cdp('Network.setCookie', { name: 'heliostat_session', value: cookie, domain: new URL(url).hostname, path: '/',
    secure: true, httpOnly: true, sameSite: 'Strict' });
  await cdp('Page.navigate', { url: `${url}/${query ? `?${query}` : ''}` });
  await sleep(6000);
  await evaluate('window.heliostat.net.gaps = []; window.heliostat.net.outages = []; window.__d0 = window.heliostat.net.drops; 1');
  const samples = [];
  const gaps = [];
  for (let i = 0; i < Number(seconds); i++) {
    await sleep(1000);
    const s = JSON.parse(await evaluate(`JSON.stringify((() => { const h = window.heliostat; const n = h.net;
      const recent = n.gaps.filter((g) => g[0] > performance.now() - 1000).map((g) => g[1]);
      return { state: h.state, fps: h.frames && h.frames.shownFps, kbps: n.window && n.window.kbps, recent,
        flow: h.host && h.host.flow, skipped: h.host && h.host.droppedForQueue,
        r2p: h.frames && h.frames.receiveToPresent && h.frames.receiveToPresent.avg,
        transport: h.host && h.host.transport, dg: h.datagram, dgErr: h.datagramError,
        quic: h.host && h.host.datagrams, audio: h.audio && { ...h.audio } }; })())`));
    samples.push(s);
    gaps.push(...s.recent);
  }
  const end = JSON.parse(await evaluate('JSON.stringify({ drops: window.heliostat.net.drops - window.__d0, outages: window.heliostat.net.outages })'));
  const delay = JSON.parse(await evaluate('window.heliostat.measureInputDelay(20).then((x) => JSON.stringify(x.summary))', true));
  const audioDelay = JSON.parse(await evaluate('window.heliostat.measureAudioDelay ? window.heliostat.measureAudioDelay(10).then((x) => JSON.stringify(x.summary)) : "null"', true));
  const dgAfter = JSON.parse(await evaluate("JSON.stringify(window.heliostat.datagram || null)"));
  const flows = samples.map((s) => s.flow).filter(Boolean);
  const last = samples[samples.length - 1] || {};
  const quic = samples.map((s) => s.quic).filter((q) => q && !q.error);
  console.log(JSON.stringify({
    label,
    transport: last.transport, datagramError: last.dgErr,
    rebuilt: last.dg && last.dg.recovered, framesLost: last.dg && last.dg.lost, packets: last.dg && last.dg.packets,
    late: last.dg && last.dg.late,
    timeline: samples.map((s) => [s.state, s.recent.length, s.dg ? s.dg.packets : null, s.dg ? s.dg.framesIn : null, s.dg ? s.dg.lost : null, s.dg ? s.dg.open : null, s.quic && s.quic.inFlight, s.quic && s.quic.pending, s.quic && s.quic.rttMs, s.quic && s.quic.quicLost, s.quic && s.quic.sentPackets]),
    quicRttAvg: avg(quic.map((q) => q.rttMs)), quicRttMax: quic.length ? Math.max(...quic.map((q) => q.rttLatestMs)) : null,
    quicLost: quic.length ? quic[quic.length - 1].quicLost - quic[0].quicLost : null,
    quicSent: quic.length ? quic[quic.length - 1].sentPackets - quic[0].sentPackets : null,
    pendingMax: quic.length ? Math.max(...quic.map((q) => q.pending)) : null,
    inFlightMax: quic.length ? Math.max(...quic.map((q) => q.maxInFlight || 0)) : null,
    fps: avg(samples.map((s) => s.fps)),
    kbps: avg(samples.map((s) => s.kbps)),
    gapP95: pct(gaps, 0.95), gapMax: gaps.length ? +Math.max(...gaps).toFixed(0) : null,
    freezesOver250ms: gaps.filter((g) => g > 250).length, freezesOver1s: gaps.filter((g) => g > 1000).length,
    drops: end.drops, frozenMs: end.outages,
    queueMsAvg: avg(flows.map((f) => f.queueMs)), backlogMsMax: flows.length ? Math.max(...flows.map((f) => f.backlogMs)) : null,
    targetKbpsEnd: flows.length ? flows[flows.length - 1].targetKbps : null,
    skipped: samples.reduce((a, s) => a + (s.skipped || 0), 0),
    audio: (() => {
      const a = samples.map((s) => s.audio).filter(Boolean);
      if (!a.length) return null;
      const first = a[0], end = a[a.length - 1];
      return { state: end.state, underruns: end.underruns - first.underruns, skipped: end.skipped - first.skipped,
        rebuilt: end.recovered - first.recovered, late: end.late - first.late, bufferAvgMs: avg(a.map((x) => x.bufferedMs)),
        targetEndMs: end.targetMs, trimmedMs: end.trimmedMs - first.trimmedMs, deviceMs: end.outputLatencyMs,
        packets: end.packets - first.packets, errors: end.errors, lastError: end.lastError };
    })(),
    audioHeardP50: audioDelay && audioDelay.heard && audioDelay.heard.p50,
    audioHeardP95: audioDelay && audioDelay.heard && audioDelay.heard.p95,
    audioToOutputP50: audioDelay && audioDelay.toOutput && audioDelay.toOutput.p50,
    audioMissed: audioDelay && audioDelay.missed,
    inputToScreenP50: delay.inputToDisplay && delay.inputToDisplay.p50, inputToScreenP95: delay.inputToDisplay && delay.inputToDisplay.p95,
    inputSent: dgAfter && dgAfter.inputSent, inputResent: dgAfter && dgAfter.inputResent,
    inputToPresentedP50: delay.inputToPresented && delay.inputToPresented.p50,
    inputToPresentedP95: delay.inputToPresented && delay.inputToPresented.p95, missedMoves: delay.missed,
    hostWait: delay.hostInjectToCapture && delay.hostInjectToCapture.p50,
  }));
} finally {
  try { await cdp('Browser.close'); } catch { /* closing */ }
  await sleep(1500);
  chrome.kill();
}
