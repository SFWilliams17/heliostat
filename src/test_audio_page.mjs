// Tests for the page's side of sound: audio.js (packet order, copies, restarts, decoder errors) and
// audio-worklet.js (the playback buffer). Run with: node --test src/test_audio_page.mjs
//
// Both files are loaded as they are served. The browser objects they use (AudioDecoder, AudioContext, the worklet's
// globals) are replaced by small stand-ins here, and time is a counter the tests move.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import vm from 'node:vm';

const here = new URL('.', import.meta.url);
const source = (name) => readFileSync(new URL(name, here), 'utf8');

// ---------------------------------------------------------------- audio.js

let now = 0;
let timers = [];
const world = { decoders: [], posted: [], contextState: 'running', failDecodeOf: null };

Object.defineProperty(globalThis, 'performance', { value: { now: () => now }, configurable: true, writable: true });
globalThis.setInterval = (fn, ms) => { timers.push({ fn, ms, at: now + ms }); return timers.length; };
globalThis.window = { addEventListener() {} };
globalThis.EncodedAudioChunk = class {
  constructor(init) {
    // Chrome's own check: the timestamp is a long long, and NaN or infinity is a TypeError.
    if (!Number.isFinite(init.timestamp)) throw new TypeError('timestamp is not a finite number');
    Object.assign(this, init);
  }
};
globalThis.AudioDecoder = class {
  constructor(init) { this.init = init; this.state = 'unconfigured'; this.chunks = []; world.decoders.push(this); }
  configure(config) { this.config = config; this.state = 'configured'; }
  decode(chunk) {
    if (world.failDecodeOf !== null && chunk.data[0] === world.failDecodeOf) {
      this.state = 'closed';
      this.init.error(new Error('decode failed'));
      return;
    }
    this.chunks.push(chunk);
    const frames = 480;
    this.init.output({ numberOfFrames: frames, numberOfChannels: 2, close() {},
      copyTo(plane) { plane.fill(chunk.data[0] / 256); } });
  }
};
globalThis.AudioContext = class {
  constructor() { this.state = world.contextState; this.destination = {}; this.audioWorklet = { addModule: async () => {} }; }
  resume() { this.state = 'running'; }
};
globalThis.AudioWorkletNode = class {
  constructor() { this.port = { postMessage: (m) => world.posted.push(m) }; }
  connect() {}
};

const { createAudio } = await import('data:text/javascript;base64,' + Buffer.from(source('audio.js')).toString('base64'));

// A fresh player with its decoder ready. `feed(seq)` is one packet as the WebSocket delivers it; `datagram(seq)` is
// one as datagram.js delivers it: the packet, then the copy of the one two before it.
async function player() {
  now = 1000; timers = []; world.decoders = []; world.posted = []; world.failDecodeOf = null;
  const audio = createAudio({ send() {} });
  await new Promise((resolve) => setImmediate(resolve));     // start(): the worklet module and the decoder
  const payload = (seq) => new Uint8Array([seq & 255, 1, 2, 3]);    // the first byte says which packet it is
  const decoded = () => world.decoders.flatMap((d) => d.chunks.map((c) => c.data[0]));
  return {
    audio, decoded, stats: audio.stats,
    feed: (seq, timestamp = seq * 10000) => audio.onPacket(seq, timestamp, payload(seq)),
    datagram(seq) {
      audio.onPacket(seq, seq * 10000, payload(seq), false);
      if (seq > 2) audio.onPacket(seq - 2, (seq - 2) * 10000, payload(seq - 2), true);
    },
    advance(ms) {                                            // move the clock, running audio.js's timers on the way
      const end = now + ms;
      for (;;) {
        const due = timers.filter((t) => t.at <= end).sort((a, b) => a.at - b.at)[0];
        if (!due) break;
        now = due.at; due.at += due.ms; due.fn();
      }
      now = end;
    },
  };
}
const range = (from, to) => Array.from({ length: to - from + 1 }, (_, i) => from + i);

test('packets in order are decoded in order', async () => {
  const p = await player();
  for (const seq of range(1, 20)) { p.feed(seq); p.advance(10); }
  assert.deepEqual(p.decoded(), range(1, 20));
  assert.equal(p.stats.skipped, 0);
  assert.equal(world.posted.filter((m) => m.type === 'samples').length, 20);
});

test('the first packet seen sets the start, wherever the host is in its count', async () => {
  const p = await player();
  for (const seq of range(200, 210)) { p.datagram(seq); p.advance(10); }
  assert.deepEqual(p.decoded(), range(200, 210));
  assert.equal(p.stats.recovered, 0);
});

test('one lost datagram is rebuilt from the copy two later, with no gap', async () => {
  const p = await player();
  for (const seq of range(1, 20)) { if (seq !== 7) p.datagram(seq); p.advance(10); }
  assert.deepEqual(p.decoded(), range(1, 20));
  assert.equal(p.stats.recovered, 1);
  assert.equal(p.stats.skipped, 0);
});

test('two lost in a row are both rebuilt', async () => {
  const p = await player();
  for (const seq of range(1, 20)) { if (seq !== 7 && seq !== 8) p.datagram(seq); p.advance(10); }
  assert.deepEqual(p.decoded(), range(1, 20));
  assert.equal(p.stats.recovered, 2);
  assert.equal(p.stats.skipped, 0);
});

test('three lost in a row cost one packet, and the rest play in order after a short wait', async () => {
  const p = await player();
  for (const seq of range(1, 20)) { if (seq < 7 || seq > 9) p.datagram(seq); p.advance(10); }
  assert.deepEqual(p.decoded(), range(1, 20).filter((seq) => seq !== 7));
  assert.equal(p.stats.skipped, 1);
  assert.equal(p.stats.recovered, 2);
});

test('a missing packet is waited for, then given up after WAIT_MS', async () => {
  const p = await player();
  p.feed(1); p.feed(3);
  p.advance(20);
  assert.deepEqual(p.decoded(), [1]);
  p.advance(10);
  assert.deepEqual(p.decoded(), [1, 3]);
  assert.equal(p.stats.skipped, 1);
});

test('duplicates are decoded once', async () => {
  const p = await player();
  for (const seq of range(1, 10)) { p.datagram(seq); p.datagram(seq); p.feed(seq); p.advance(10); }
  assert.deepEqual(p.decoded(), range(1, 10));
});

test('packets that arrive out of order are put back in order', async () => {
  const p = await player();
  for (const seq of [1, 3, 2, 5, 4, 6, 8, 7, 9]) { p.feed(seq); p.advance(5); }
  assert.deepEqual(p.decoded(), range(1, 9));
  assert.equal(p.stats.skipped, 0);
});

test('a late packet whose copy was already played is not played again', async () => {
  const p = await player();
  for (const seq of [1, 2, 3, 4]) { p.datagram(seq); p.advance(10); }
  p.datagram(6); p.advance(10);            // 5 is late
  p.datagram(7); p.advance(10);            // carries the copy of 5
  assert.deepEqual(p.decoded(), range(1, 7));
  p.datagram(5); p.advance(10);            // the original turns up
  p.datagram(8); p.advance(10);
  assert.deepEqual(p.decoded(), range(1, 8));
  assert.equal(p.stats.late, 1);
});

test('a stream that starts again from 1 after a reconnect is played', async () => {
  // Every reconnect makes a new stream on the host, numbered from 1; this page and its count are the same ones.
  const p = await player();
  for (const seq of range(1, 3000)) p.feed(seq);
  assert.equal(p.decoded().length, 3000);
  for (const seq of range(1, 50)) { p.datagram(seq); p.advance(10); }
  assert.equal(p.decoded().length, 3050, 'the new stream is silent');
  assert.deepEqual(p.decoded().slice(3000), range(1, 50));
  assert.equal(p.stats.restarts, 1);
});

test('a restart drops what was waiting from the old stream', async () => {
  const p = await player();
  for (const seq of range(1, 500)) p.feed(seq);
  p.feed(502); p.feed(503);                // waiting for 501
  for (const seq of range(1, 5)) { p.feed(seq); p.advance(10); }
  p.advance(100);
  assert.deepEqual(p.decoded().slice(500), range(1, 5));
});

test('the host count wrapping at 2^32 goes on playing', async () => {
  const p = await player();
  const top = 2 ** 32 - 1;
  for (const seq of [top - 2, top - 1, top, 0, 1, 2, 3]) { p.feed(seq); p.advance(10); }
  assert.equal(p.decoded().length, 7);
  assert.equal(p.stats.restarts, 1);
});

test('a packet a little behind is late, not a restart', async () => {
  const p = await player();
  for (const seq of range(200, 300)) p.feed(seq);
  p.feed(250); p.feed(201);
  assert.equal(p.stats.restarts, 0);
  assert.equal(p.stats.late, 2);
  p.feed(301);
  assert.equal(p.decoded().length, 102);
});

test('a packet the decoder refuses does not throw into the caller, and the next one plays', async () => {
  // datagram.js calls onPacket from the loop that reads every datagram; an exception there ends video too.
  const p = await player();
  p.feed(1);
  assert.doesNotThrow(() => p.feed(2, NaN));
  assert.doesNotThrow(() => p.feed(3, Infinity));
  p.feed(4);
  assert.doesNotThrow(() => p.advance(50));
  assert.deepEqual(p.decoded(), [1, 4]);
  assert.equal(p.stats.errors, 2);
});

test('a decoder error makes a new decoder and sound carries on', async () => {
  const p = await player();
  world.failDecodeOf = 3;
  for (const seq of range(1, 6)) { p.feed(seq); p.advance(10); }
  assert.equal(world.decoders.length, 2);
  assert.deepEqual(p.decoded(), [1, 2, 4, 5, 6]);
  assert.equal(p.stats.errors, 1);
});

test('packets before the decoder is ready are dropped quietly', async () => {
  now = 1000; timers = []; world.decoders = []; world.posted = []; world.failDecodeOf = null;
  const audio = createAudio({ send() {} });
  assert.doesNotThrow(() => { audio.onPacket(1, 0, new Uint8Array([1])); audio.onPacket(2, 0, new Uint8Array([2])); });
  await new Promise((resolve) => setImmediate(resolve));
  audio.onPacket(3, 0, new Uint8Array([3]));
  assert.deepEqual(world.decoders.flatMap((d) => d.chunks.map((c) => c.data[0])), [3]);
});

test('the packet bytes are copied, so the datagram buffer can be reused', async () => {
  const p = await player();
  const bytes = new Uint8Array([9, 9, 9]);
  p.audio.onPacket(1, 0, bytes);           // decoded at once
  p.audio.onPacket(3, 0, bytes);           // held, waiting for 2
  bytes.fill(7);
  p.audio.onPacket(2, 0, new Uint8Array([2]));
  assert.deepEqual(p.decoded(), [9, 2, 9]);
});

// ---------------------------------------------------------------- audio-worklet.js

const RATE = 48000, QUANTUM = 128, PACKET = 480;

// The worklet's Player in a world of its own: `currentTime` follows the samples played, as in an AudioContext.
function worklet() {
  const context = vm.createContext({ sampleRate: RATE, currentTime: 0, Float32Array, Math,
    AudioWorkletProcessor: class { constructor() { this.port = { postMessage: (m) => context.messages.push(m) }; } },
    registerProcessor: (name, cls) => { context.Player = cls; }, messages: [] });
  vm.runInContext(source('audio-worklet.js'), context);
  const player = new context.Player();
  let frames = 0, sent = 0;
  const w = {
    player, context, played: [],
    get bufferedMs() { return ((player.write - player.read) / RATE) * 1000; },
    // Samples carry their own index, so the output shows exactly which ones were played, skipped or repeated.
    push(samples = PACKET) {
      const left = new Float32Array(samples), right = new Float32Array(samples);
      for (let i = 0; i < samples; i++) { left[i] = sent + i + 1; right[i] = -(sent + i + 1); }
      sent += samples;
      player.port.onmessage({ data: { type: 'samples', left, right } });
    },
    // Run for `ms` with packets arriving every `everyMs` (null: none), keeping the last `keep` output samples.
    run(ms, everyMs = 10, keep = 0) {
      const end = frames + Math.round((ms / 1000) * RATE);
      let nextPacket = frames;
      const out = [new Float32Array(QUANTUM), new Float32Array(QUANTUM)];
      let peak = 0;
      while (frames < end) {
        if (everyMs !== null) while (nextPacket <= frames) { w.push(); nextPacket += (everyMs / 1000) * RATE; }
        context.currentTime = frames / RATE;
        player.process([], [out]);
        frames += QUANTUM;
        peak = Math.max(peak, w.bufferedMs);
        if (keep) { w.played.push(...out[0]); if (w.played.length > keep) w.played.splice(0, w.played.length - keep); }
      }
      return { peakMs: peak };
    },
    get sent() { return sent; },
  };
  return w;
}
// The worklet's own settings, read from its source so the tests follow them.
const consts = (() => {
  const text = source('audio-worklet.js');
  const read = (name) => +text.match(new RegExp(`\\b${name} = (\\d+)`))[1];
  return { START: read('START_MS'), MIN: read('MIN_MS'), MAX: read('MAX_MS'), UP: read('STEP_UP_MS'),
    DOWN: read('STEP_DOWN_MS'), CALM: read('CALM_SECONDS'), TRIM: read('TRIM_OVER_MS') };
})();
// The most that can be waiting right after a packet lands: the target, the slack before a trim, and the packet.
const ceiling = (targetMs) => targetMs + consts.TRIM + 10 + 1;

test('worklet: a steady stream plays every sample once, about the target behind', () => {
  const w = worklet();
  w.run(1000);
  const { peakMs } = w.run(5000, 10, RATE);
  assert.equal(w.player.underruns, 0);
  assert.equal(w.player.targetMs, consts.START);
  assert.ok(peakMs <= ceiling(consts.START), `peak ${peakMs} ms`);
  for (let i = 1; i < w.played.length; i++) assert.equal(w.played[i], w.played[i - 1] + 1, `gap at ${i}`);
  const behindMs = ((w.sent - w.played[w.played.length - 1]) / RATE) * 1000;
  assert.ok(behindMs > 0 && behindMs <= ceiling(consts.START), `${behindMs} ms behind`);
});

test('worklet: silence until the target is buffered, and right and left stay paired', () => {
  const w = worklet();
  const out = [new Float32Array(QUANTUM).fill(9), new Float32Array(QUANTUM).fill(9)];
  w.push(PACKET);                                          // 10 ms, under the 20 ms target
  w.player.process([], [out]);
  assert.ok(out[0].every((v) => v === 0) && out[1].every((v) => v === 0));
  w.push(PACKET);
  w.player.process([], [out]);
  assert.equal(out[0][0], 1);
  assert.equal(out[1][0], -1);
  assert.equal(out[0][QUANTUM - 1], QUANTUM);
});

test('worklet: a burst after a stall is cut back to the target, keeping the newest sound', () => {
  const w = worklet();
  w.run(1000);
  for (let i = 0; i < 500; i++) w.push();                  // 5 s at once: more than the 2 s the buffer holds
  assert.ok(w.bufferedMs <= 2000);
  assert.ok(w.player.overflowMs >= 2900, `overflow ${w.player.overflowMs}`);
  w.run(50, 10, QUANTUM);
  assert.ok(w.bufferedMs <= ceiling(w.player.targetMs), `${w.bufferedMs} ms waiting after the burst`);
  const behindMs = ((w.sent - w.played[w.played.length - 1]) / RATE) * 1000;
  assert.ok(behindMs <= ceiling(w.player.targetMs), `${behindMs} ms behind after the burst`);
});

test('worklet: a stall is one underrun, raises the target one step, and delay stays bounded after', () => {
  const w = worklet();
  w.run(1000);
  w.run(3000, null);                                       // nothing arrives for 3 s
  assert.equal(w.player.underruns, 1);
  assert.equal(w.player.targetMs, consts.START + consts.UP);
  const { peakMs } = w.run(2000);
  assert.equal(w.player.underruns, 1);
  assert.ok(peakMs <= ceiling(w.player.targetMs), `peak ${peakMs} ms`);
});

test('worklet: the target never passes MAX_MS, and comes all the way back when the stream is calm', () => {
  const w = worklet();
  for (let i = 0; i < 40; i++) { w.run(300); w.run(300, null); }
  assert.equal(w.player.targetMs, consts.MAX);
  assert.ok(w.run(1000).peakMs <= ceiling(consts.MAX));
  const calm = ((consts.MAX - consts.MIN) / consts.DOWN + 2) * consts.CALM * 1000;
  w.run(calm);
  assert.equal(w.player.targetMs, consts.MIN);
  const { peakMs } = w.run(2000);
  assert.ok(peakMs <= ceiling(consts.MIN), `still ${peakMs} ms waiting after the target came back`);
});

test('worklet: a host clock running fast is trimmed, a slow one underruns; neither lets delay grow', () => {
  for (const [everyMs, name] of [[9.95, 'fast'], [10.05, 'slow']]) {    // half a percent off, far worse than real
    const w = worklet();
    w.run(1000, everyMs);
    const { peakMs } = w.run(10 * 60 * 1000, everyMs);
    assert.ok(peakMs <= ceiling(consts.MAX), `${name}: peak ${peakMs} ms`);
    assert.ok(w.bufferedMs <= ceiling(w.player.targetMs), `${name}: ${w.bufferedMs} ms waiting at the end`);
    if (name === 'fast') { assert.ok(w.player.trimmedMs > 2000); assert.equal(w.player.underruns, 0); }
    else assert.ok(w.player.underruns > 0 && w.player.targetMs <= consts.MAX);
  }
});

test('worklet: the click detector reports the audio time of the first loud sample', () => {
  const w = worklet();
  w.run(500);
  w.player.port.onmessage({ data: { type: 'arm' } });
  w.context.messages.length = 0;
  w.run(100);
  const click = w.context.messages.find((m) => m.type === 'click');
  assert.ok(click && click.contextTime >= 0.5 && click.contextTime < 0.51, JSON.stringify(click));
  assert.equal(w.context.messages.filter((m) => m.type === 'click').length, 1);
});

test('worklet: stats are reported with the delay in ms', () => {
  const w = worklet();
  w.run(2000);
  const stats = w.context.messages.filter((m) => m.type === 'stats').pop().stats;
  assert.ok(stats.playing);
  assert.equal(stats.targetMs, consts.START);
  assert.ok(stats.bufferedMs >= 0 && stats.bufferedMs <= ceiling(consts.START));
});
