// Reads one congestion run (tools/congestion-run.sh) and prints what happened, by phase and second by second.
//
//   node tools/congestion-report.mjs <scratch>/runs/<label> [--rows] [--json]
//
// Times are seconds from the moment the cap went on. Columns of --rows:
//   wire     kbit/s leaving the container's network interface (video, error correction, sound, everything else)
//   q ms     how long a packet waits in the shaper's queue (its bytes / the cap); drop: packets the shaper dropped
//   target   flow control's target for the video; level: the bitrate the encoder is set for
//   sent     video the sender passed on; enc: what the encoder made (sent or skipped)
//   cap/gate frames captured, and the frame rate the gate lets through (blank: all)
//   skip     frames skipped for the backlog; key: key frames sent; lost: frames the page gave up
//   shown    frames put on the viewer's screen; gap: the longest wait between two of them, ms
import { readFileSync, existsSync } from 'node:fs';

const [base, ...flags] = process.argv.slice(2);
const lines = (ext) => (existsSync(`${base}.${ext}`) ? readFileSync(`${base}.${ext}`, 'utf8').split('\n').filter(Boolean) : []);
const json = (ext) => lines(ext).map((l) => { try { return JSON.parse(l); } catch { return null; } }).filter(Boolean);
const meta = lines('meta');
const clock = Object.fromEntries(meta[1].split(' ').slice(1).map((p) => p.split('=')).map(([k, v]) => [k, Number(v)]));
const pcBehind = clock.host - (clock.pc_before + clock.pc_after) / 2;   // add to this PC's times to get host times
const shape = lines('shape.log').map((l) => l.split(' ')).map(([t, what, rate]) => ({ t: Number(t), what, rate }))
  .filter((x) => Number.isFinite(x.t));
const limit = shape.find((s) => s.what === 'limit');
const t0 = limit ? limit.t : shape[0].t;
const lifted = limit ? shape.find((s) => s.t > t0 && s.what === 'open').t : t0;
const end = shape[shape.length - 1].t;
const capKbps = limit ? (limit.rate.endsWith('mbit') ? parseFloat(limit.rate) * 1000 : parseFloat(limit.rate)) : null;

const host = json('host.jsonl'), link = json('link.jsonl'), pageAll = json('page.jsonl');
const page = pageAll.filter((p) => p.state).map((p) => ({ ...p, t: p.t + pcBehind }));
const inputs = pageAll.filter((p) => p.input).map((p) => ({ ...p, from: p.from + pcBehind, to: p.to + pcBehind }));
const log = lines('log').map((l) => ({ t: Number(l.split(' ')[0]), text: l.slice(l.indexOf(': ') + 2) }));

const rows = [];
for (let s = Math.floor(shape[0].t - t0); s < end - t0; s++) {
  const inSecond = (list) => list.filter((x) => x.t - t0 >= s && x.t - t0 < s + 1);
  const h = inSecond(host)[0], l = inSecond(link)[0], p = inSecond(page)[0];
  const before = (list, x) => list[list.indexOf(x) - 1];
  const lp = l && before(link, l), hp = h && before(host, h), pp = p && before(page, p);
  rows.push({ s,
    wire: l ? l.wireKbps : null,
    queueMs: l && l.queueBytes !== undefined && capKbps && s >= 0 && s < lifted - t0 ? Math.round(l.queueBytes * 8 / capKbps) : (l && l.queueBytes ? 0 : null),
    dropped: l && lp && l.dropped !== undefined && lp.dropped !== undefined ? Math.max(0, l.dropped - lp.dropped) : 0,
    target: h && h.flow ? h.flow.targetKbps : null, level: h ? h.encoderLevelKbps : null, sent: h ? h.sentKbps : null,
    encoded: h ? h.encodedKbps : null, captured: h ? h.capturedFps : null, gateFps: h ? h.gateFps : null,
    skipped: h ? h.droppedForQueue : null, keys: h ? h.keyFrames : null,
    ackQueueMs: h && h.flow ? h.flow.queueMs : null, backlogMs: h && h.flow ? h.flow.backlogMs : null, floorMs: h && h.flow ? h.flow.ackFloorMs : null,
    hostLost: h && hp ? h.lostFrames - hp.lostFrames : 0,
    shown: p ? p.shown : null, gap: p ? p.shownGapMax : null, gaps250: p ? p.gaps250 : 0, frozenMs: p ? p.frozenMs || 0 : 0,
    lost: p && pp && p.dg && pp.dg ? p.dg.lost - pp.dg.lost : 0, state: p ? p.state : null, reconnects: p ? p.reconnects : null,
    audioUnderruns: p && pp && p.audio && pp.audio ? p.audio.underruns - pp.audio.underruns : 0,
  });
}

const avg = (v) => { v = v.filter(Number.isFinite); return v.length ? Math.round(v.reduce((a, b) => a + b, 0) / v.length) : null; };
const sum = (v) => v.filter(Number.isFinite).reduce((a, b) => a + b, 0);
const max = (v) => { v = v.filter(Number.isFinite); return v.length ? Math.max(...v) : null; };
const phases = limit
  ? [['before', -Infinity, 0], ['capped, first 10 s', 0, 10], ['capped, after 10 s', 10, lifted - t0], ['lifted, first 10 s', lifted - t0, lifted - t0 + 10], ['lifted, after 10 s', lifted - t0 + 10, Infinity]]
  : [['whole run', -Infinity, Infinity]];
const summary = phases.map(([name, from, to]) => {
  const r = rows.filter((x) => x.s >= from && x.s < to && x.sent !== null);   // seconds with a host report (flow control may be off)
  const changes = log.filter((x) => x.t - t0 >= from && x.t - t0 < to);
  const tests = inputs.filter((x) => x.from - t0 >= from && x.to - t0 < to + 2).map((x) => x.input);
  return { name, seconds: r.length, wire: avg(r.map((x) => x.wire)), sent: avg(r.map((x) => x.sent)), encoded: avg(r.map((x) => x.encoded)),
    target: avg(r.map((x) => x.target)), targetMin: Math.min(...r.map((x) => x.target)), targetMax: max(r.map((x) => x.target)),
    queueMsAvg: avg(r.map((x) => x.queueMs)), queueMsMax: max(r.map((x) => x.queueMs)), dropped: sum(r.map((x) => x.dropped)),
    shownFps: avg(r.map((x) => x.shown)), gapMax: max(r.map((x) => x.gap)), freezes250: sum(r.map((x) => x.gaps250)), frozenMs: sum(r.map((x) => x.frozenMs)),
    framesLost: sum(r.map((x) => x.lost)), skipped: sum(r.map((x) => x.skipped)), keyFrames: sum(r.map((x) => x.keys)),
    levelChanges: changes.filter((x) => x.text.includes('encoder level')).length,
    trimChanges: changes.filter((x) => x.text.includes('encoder given')).length,
    reconnects: r.length ? max(r.map((x) => x.reconnects)) - Math.min(...r.map((x) => x.reconnects ?? 0)) : 0,
    audioUnderruns: sum(r.map((x) => x.audioUnderruns)),
    input: tests.map((t) => t.inputToDisplay ? `${Math.round(t.inputToDisplay.p50)} (${Math.round(t.inputToDisplay.p95)})${t.missed ? ` missed ${t.missed}` : ''}` : `missed ${t.missed}`).join(', ') };
});

// Steady after the cap: the first second from which, for the next 10 s, the shaper's queue stays under 100 ms and
// no wait between shown frames passes 250 ms. That can be a calm spell between two bad ones, so also: the last
// second under the cap with a wait over 250 ms, a frame given up or a frame skipped. Back after it lifts: the target at its top again, and the first
// second from which 10 s of video average 90 percent of what went out before the cap.
let steady = null, lastTrouble = null, targetBack = null, rateBack = null;
if (limit) {
  const cappedRows = rows.filter((x) => x.s >= 0 && x.s < lifted - t0);
  for (const r of cappedRows) {
    const next = rows.filter((x) => x.s >= r.s && x.s < r.s + 10 && x.s < lifted - t0);
    if (next.length >= 10 && next.every((x) => (x.queueMs ?? 0) < 100 && (x.gap ?? 0) <= 250)) { steady = r.s; break; }
  }
  for (const r of cappedRows) if ((r.gap ?? 0) > 250 || r.lost > 0 || r.skipped > 0) lastTrouble = r.s;
  const beforeSent = avg(rows.filter((x) => x.s < 0 && x.s >= -20).map((x) => x.sent));
  const top = max(rows.map((x) => x.target));
  const after = rows.filter((x) => x.s >= lifted - t0);
  const back = after.find((x) => x.target === top);
  targetBack = back ? back.s - (lifted - t0) : null;
  for (const r of after) {
    const next = rows.filter((x) => x.s >= r.s && x.s < r.s + 10);
    if (next.length >= 10 && avg(next.map((x) => x.sent)) >= 0.9 * beforeSent) { rateBack = r.s - (lifted - t0); break; }
  }
}

if (flags.includes('--json')) {
  console.log(JSON.stringify({ meta: meta[0], capKbps, cappedFor: lifted - t0, steady, lastTrouble, targetBack, rateBack, summary }));
} else {
  console.log(meta[0]);
  console.log(`cap ${capKbps} kbit/s for ${(lifted - t0).toFixed(0)} s; this PC's clock is ${pcBehind.toFixed(2)} s behind the host's`);
  for (const p of summary) console.log(JSON.stringify(p));
  console.log(`steady ${steady} s after the cap, last trouble at ${lastTrouble} s; target at its top ${targetBack} s after it lifts; sending as before ${rateBack} s after it lifts`);
  for (const x of log.filter((l) => l.text.startsWith('bitrate:'))) console.log(`${(x.t - t0).toFixed(1).padStart(7)}  ${x.text}`);
}
if (flags.includes('--rows')) {
  const cols = [['s', 4], ['wire', 6], ['queueMs', 6], ['dropped', 5], ['target', 6], ['level', 6], ['sent', 6], ['encoded', 6], ['captured', 4],
    ['gateFps', 6], ['skipped', 4], ['keys', 3], ['hostLost', 4], ['ackQueueMs', 6], ['backlogMs', 6], ['floorMs', 6], ['shown', 5], ['gap', 5], ['lost', 4], ['audioUnderruns', 3]];
  console.log('   s   wire  q ms  drop target  level   sent    enc  cap   gate skip key lost  ackq  backl  floor shown   gap lost au');
  for (const r of rows) console.log(cols.map(([k, w]) => String(r[k] ?? '').padStart(w)).join(' '));
}
