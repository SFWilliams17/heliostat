// Tests for datagram.js under node. Run: node --test src/test_datagram_js.mjs
//
// datagram.js is loaded exactly as the page loads it. Only the browser objects it uses are stand-ins: a WebTransport
// whose datagrams the tests feed and collect, and a clock and setInterval the tests move by hand.
// test_datagram_crosscheck.py runs this file too, with packets made by datagram_transport.py (HELIOSTAT_VECTORS),
// and reads back what the page sent (HELIOSTAT_RESULTS).
import assert from 'node:assert/strict';
import { readFileSync, writeFileSync } from 'node:fs';
import test from 'node:test';

const HEADER = 25, PAYLOAD = 1000, BLOCK_DATA = 24;
const KIND_DATA = 2, KIND_PARITY = 3, KIND_ACK = 4, KIND_LOST = 5, KIND_INPUT = 6, KIND_INPUT_ACK = 7, KIND_DONE = 8;
const KIND_AUDIO = 9;

// The clock and the interval timers.
let now = 1000;
let lastTimer = 0;
const timers = new Map();
Object.defineProperty(globalThis, 'performance', { value: { now: () => now }, configurable: true, writable: true });
globalThis.setInterval = (fn, ms) => { timers.set(++lastTimer, { fn, ms, at: now + ms }); return lastTimer; };
globalThis.clearInterval = (id) => { timers.delete(id); };
const settle = () => new Promise((resolve) => setImmediate(resolve));
async function advance(ms) {
  const end = now + ms;
  for (;;) {
    let due = null;
    for (const t of timers.values()) if (t.at <= end && (!due || t.at < due.at)) due = t;
    if (!due) break;
    now = due.at;
    due.at += due.ms;
    due.fn();
  }
  now = end;
  await settle();
}

class FakeTransport {
  constructor(url) {
    this.url = url;
    this.sent = [];
    this.queue = [];
    this.waiting = null;
    this.ended = false;
    this.ready = Promise.resolve();
    this.closed = new Promise((resolve) => { this.resolveClosed = resolve; });
    this.datagrams = {
      readable: { getReader: () => ({ read: () => this.read() }) },
      writable: { getWriter: () => ({ write: (b) => { this.sent.push(Buffer.from(b)); return Promise.resolve(); } }) },
    };
    FakeTransport.last = this;
  }

  read() {
    if (this.queue.length) return Promise.resolve({ value: this.queue.shift(), done: false });
    if (this.ended) return Promise.resolve({ value: undefined, done: true });
    return new Promise((resolve) => { this.waiting = resolve; });
  }

  push(bytes) {
    // As in the page: each datagram is its own Uint8Array, here at an offset in a larger buffer to catch code that
    // forgets byteOffset.
    const backing = new Uint8Array(bytes.length + 3);
    backing.set(bytes, 3);
    const value = backing.subarray(3);
    if (!this.waiting) { this.queue.push(value); return; }
    const w = this.waiting;
    this.waiting = null;
    w({ value, done: false });
  }

  close() {
    this.ended = true;
    if (this.waiting) { const w = this.waiting; this.waiting = null; w({ value: undefined, done: true }); }
    this.resolveClosed();
  }
}
globalThis.WebTransport = FakeTransport;

const source = readFileSync(new URL('./datagram.js', import.meta.url));
const { openDatagrams } = await import('data:text/javascript;base64,' + source.toString('base64'));

// GF(256), polynomial 0x11d, the slow and obvious way: a separate implementation from datagram.js's tables.
function gfMul(a, b) {
  let out = 0;
  for (; b; b >>= 1) {
    if (b & 1) out ^= a;
    a <<= 1;
    if (a & 0x100) a ^= 0x11d;
  }
  return out;
}
const gfInv = (a) => { for (let x = 1; x < 256; x++) if (gfMul(a, x) === 1) return x; throw new Error('no inverse'); };
// The Cauchy matrix 1 / (r ^ (32 + j)), scaled so row 0 and column 0 are all ones, as datagram_transport.py's COEF.
const coef = (r, j) => {
  const cauchy = (x, y) => gfInv(x ^ (32 + y));
  const row0 = gfMul(cauchy(r, 0), gfInv(cauchy(0, 0)));
  return gfMul(gfMul(cauchy(r, j), gfInv(cauchy(0, j))), gfInv(row0));
};
const COEF = Array.from({ length: 8 }, (_, r) => Array.from({ length: BLOCK_DATA }, (__, j) => coef(r, j)));
const tables = new Map();
const timesTable = (c) => {
  if (!tables.has(c)) tables.set(c, Uint8Array.from({ length: 256 }, (_, x) => gfMul(c, x)));
  return tables.get(c);
};

// The host's packetizer, as datagram_transport.py's packetize() (the cross-check compares the two byte for byte):
// the frame cut evenly into as few packets of at most PAYLOAD as hold it (two for 2 to 1000 bytes), data packet i in
// block i % blocks, parity row r of block b at index r * blocks + b and as long as the block's longest data packet.
function packetize(id, frame, key, timestamp, rows = null, blockData = BLOCK_DATA) {
  const dataCount = Math.max(Math.ceil(frame.length / PAYLOAD), Math.min(frame.length, 2), 1);
  const size = Math.ceil(frame.length / dataCount);
  const blocks = Math.ceil(dataCount / blockData);
  const k = Math.ceil(dataCount / blocks);
  if (rows === null) rows = Math.ceil(k / 5) + (key ? 2 : 1);
  const header = (kind, index) => {
    const b = Buffer.alloc(HEADER);
    b.writeUInt8(kind, 0); b.writeUInt8(key ? 1 : 0, 1); b.writeUInt32LE(id, 2); b.writeUInt16LE(index, 6);
    b.writeUInt16LE(dataCount, 8); b.writeUInt16LE(blocks, 10); b.writeUInt32LE(frame.length, 12);
    b.writeDoubleLE(timestamp, 16); b.writeUInt8(rows, 24);
    return b;
  };
  const packets = [];
  for (let i = 0; i < dataCount; i++) {
    packets.push(Buffer.concat([header(KIND_DATA, i), frame.subarray(i * size, (i + 1) * size)]));
  }
  const chunk = (i) => frame.subarray(i * size, (i + 1) * size);
  for (let r = 0; r < rows; r++) {
    for (let b = 0; b < blocks; b++) {
      let longest = 0;
      for (let i = b; i < dataCount; i += blocks) longest = Math.max(longest, chunk(i).length);
      const parity = Buffer.alloc(longest);
      for (let i = b, j = 0; i < dataCount; i += blocks, j++) {
        const piece = chunk(i), times = timesTable(COEF[r][j]);
        for (let x = 0; x < piece.length; x++) parity[x] ^= times[piece[x]];
      }
      packets.push(Buffer.concat([header(KIND_PARITY, r * blocks + b), parity]));
    }
  }
  return packets;
}

// A frame's packets without the data packets at these indexes.
const without = (packets, ...indexes) => packets
  .filter((p) => !(p[0] === KIND_DATA && indexes.includes(p.readUInt16LE(6))));
const shape = (packets) => ({ dataCount: packets[0].readUInt16LE(8), blocks: packets[0].readUInt16LE(10),
  rows: packets[0][24] });

let seed = 7;
function randomBytes(size) {
  const b = Buffer.alloc(size);
  for (let i = 0; i < size; i++) { seed = (seed * 1103515245 + 12345) & 0x7fffffff; b[i] = seed >> 16; }
  return b;
}

async function open(callbacks = {}) {
  // A test that failed part way leaves its session open: close it, so its timers do not run into this one.
  if (FakeTransport.last && !FakeTransport.last.ended) { FakeTransport.last.close(); await settle(); }
  const got = { frames: [], lost: [], audio: [] };
  const session = await openDatagrams({
    url: 'https://host/wt?token=t',
    onFrame: callbacks.onFrame
      || ((id, key, timestamp, bytes) => got.frames.push({ id, key, timestamp, bytes: Buffer.from(bytes) })),
    onLost: callbacks.onLost || ((id) => got.lost.push(id)),
    onAudio: (seq, timestamp, bytes, copy) => got.audio.push({ seq, timestamp, bytes: Buffer.from(bytes), copy }),
  });
  const transport = FakeTransport.last;
  const feed = async (...packets) => { for (const p of packets.flat()) transport.push(p); await settle(); };
  // What the page told the host, as [kind, frame id], input datagrams left out.
  const told = (kind) => transport.sent.filter((b) => b[0] !== KIND_INPUT && (kind === undefined || b[0] === kind))
    .map((b) => (kind === undefined ? [b[0], b.readUInt32LE(1)] : b.readUInt32LE(1)));
  const end = async () => {
    transport.close();
    await settle();
    assert.equal(session.stats.open, false);
    assert.equal(timers.size, 0, 'timers still running after the session closed');
  };
  return { session, stats: session.stats, transport, got, feed, told, end };
}

const SIZES = [0, 1, PAYLOAD - 1, PAYLOAD, PAYLOAD + 1, 5 * PAYLOAD, 5 * PAYLOAD + 1, 12345, 60000];

test('frames of every shape are handed on in order and acknowledged', async () => {
  const s = await open();
  const frames = SIZES.map((size) => randomBytes(size));
  for (const [n, frame] of frames.entries()) await s.feed(packetize(n + 1, frame, n === 0, 1000.5 * (n + 1)));
  assert.deepEqual(s.got.frames.map((f) => f.id), frames.map((_, n) => n + 1));
  for (const [n, frame] of frames.entries()) {
    assert.ok(s.got.frames[n].bytes.equals(frame), `frame of ${frame.length} bytes`);
    assert.equal(s.got.frames[n].key, n === 0);
    assert.equal(s.got.frames[n].timestamp, 1000.5 * (n + 1));
  }
  assert.deepEqual(s.told(KIND_ACK), frames.map((_, n) => n + 1));
  assert.equal(s.stats.framesIn, frames.length);
  assert.equal(s.stats.bad + s.stats.lost, 0);
  await s.end();
});

test('any one lost packet of a frame is rebuilt, the last short one included', async () => {
  for (const size of [1, PAYLOAD, PAYLOAD + 1, 3 * PAYLOAD + 17, 5 * PAYLOAD, 10 * PAYLOAD, 12345]) {
    const frame = randomBytes(size);
    const count = packetize(1, frame, false, 0).length;
    for (let drop = 0; drop < count; drop++) {
      const s = await open();
      const packets = packetize(1, frame, false, 0);
      const dropped = packets.splice(drop, 1)[0];
      await s.feed(packets);
      assert.equal(s.got.frames.length, 1, `${size} bytes, packet ${drop} lost`);
      assert.ok(s.got.frames[0].bytes.equals(frame), `${size} bytes, packet ${drop} lost`);
      assert.equal(s.stats.recovered, dropped[0] === KIND_DATA ? 1 : 0);
      await s.end();
    }
  }
});

test('any losses up to the parity count of a frame of one block are rebuilt', async () => {
  // Every combination, data and parity, for frames of up to 13 packets.
  const combinations = (n, r, from = 0) => (r === 0 ? [[]] : Array.from({ length: n - from }, (_, x) => from + x)
    .flatMap((first) => combinations(n, r - 1, first + 1).map((rest) => [first, ...rest])));
  for (const size of [1, PAYLOAD + 1, 3 * PAYLOAD + 17, 5 * PAYLOAD, 10 * PAYLOAD]) {
    const frame = randomBytes(size);
    const packets = packetize(1, frame, false, 0);
    const { dataCount, blocks, rows } = shape(packets);
    assert.equal(blocks, 1);
    for (const lost of combinations(packets.length, rows)) {
      const s = await open();
      await s.feed(packets.filter((_, i) => !lost.includes(i)));
      assert.equal(s.got.frames.length, 1, `${size} bytes, packets ${lost} lost`);
      assert.ok(s.got.frames[0].bytes.equals(frame), `${size} bytes, packets ${lost} lost`);
      assert.equal(s.stats.recovered, lost.filter((i) => i < dataCount).length);
      await s.end();
    }
  }
});

test('a burst of losses is spread over the blocks and rebuilt', async () => {
  // 60 data packets in 3 blocks of 20, 5 parity rows: a burst of up to 3 * (5 - 1) = 12 in a row anywhere leaves
  // each block at most 5 short, whether it falls in the data, the parity, or across the two.
  const frame = randomBytes(60000);
  const packets = packetize(1, frame, false, 0);
  assert.deepEqual(shape(packets), { dataCount: 60, blocks: 3, rows: 5 });
  for (const start of [0, 10, 50, 55, 70]) {
    const s = await open();
    await s.feed(packets.filter((_, i) => i < start || i >= start + 12));
    assert.equal(s.got.frames.length, 1, `burst from packet ${start}`);
    assert.ok(s.got.frames[0].bytes.equals(frame), `burst from packet ${start}`);
    assert.equal(s.stats.recovered, Math.max(0, Math.min(60, start + 12) - start));
    await s.end();
  }
});

test('more losses than parity in a block: the frame is given up once a later one is whole for 60 ms', async () => {
  const s = await open();
  const frames = [1, 2, 3, 4].map(() => randomBytes(7000));   // 7 data packets and 3 parity in one block
  await s.feed(packetize(1, frames[0], true, 0));
  await s.feed(without(packetize(2, frames[1], false, 0), 0, 2, 4, 6), packetize(3, frames[2], false, 0));
  await advance(50);
  await s.feed(packetize(4, frames[3], false, 0));
  assert.deepEqual(s.got.frames.map((f) => f.id), [1], 'later frames wait for the missing one');
  assert.deepEqual(s.got.lost, []);
  await advance(20);
  assert.deepEqual(s.got.lost, [2]);
  assert.deepEqual(s.got.frames.map((f) => f.id), [1, 3, 4]);
  assert.deepEqual(s.told().filter(([kind]) => kind !== KIND_DONE),
    [[KIND_ACK, 1], [KIND_LOST, 2], [KIND_ACK, 3], [KIND_ACK, 4]]);
  assert.equal(s.stats.lost, 1);
  // What is left of frame 2 arrives after all: too late, and not handed on.
  const late = s.stats.late;
  await s.feed(packetize(2, frames[1], false, 0));
  assert.equal(s.stats.late - late, 10);
  assert.deepEqual(s.got.frames.map((f) => f.id), [1, 3, 4]);
  await s.end();
});

test('a 719 kB key frame arriving packet by packet at 25 Mbit/s is handed on intact', async () => {
  const s = await open(), frame = randomBytes(719000);
  for (const packet of packetize(1, frame, true, 0)) {
    await advance(packet.length * 8 / 25000);
    await s.feed(packet);
  }
  assert.deepEqual(s.got.lost, []);
  assert.deepEqual(s.told(KIND_ACK), [1]);
  assert.ok(s.got.frames[0].bytes.equals(frame));
  assert.ok(s.stats.lastAssemblyMs > 200);
  await s.end();
});

test('duplicates do not buy more time; even steady progress has an age limit', async () => {
  const s = await open(), packets = packetize(1, randomBytes(30000), true, 0);
  await s.feed(packets[0]);
  await advance(150);
  await s.feed(packets[0]);
  await advance(70);
  assert.deepEqual(s.got.lost, [1]);
  const slow = packetize(2, randomBytes(30000), true, 0);
  for (const p of slow.slice(0, 7)) { await s.feed(p); await advance(90); }
  assert.deepEqual(s.got.lost, [1, 2]);
  await s.end();
});

test('a late final packet does not revive a partial before the next timer tick', async () => {
  const s = await open(), packets = packetize(1, randomBytes(500), true, 0);
  await s.feed(packets[0]);
  now += 220;   // the page was busy and its timer has not run
  await s.feed(packets[1]);
  assert.deepEqual(s.got.lost, [1]);
  assert.deepEqual(s.got.frames, []);
  await s.end();
});

test('a stalled frame is given up after 200 ms without progress', async () => {
  const s = await open();
  await s.feed(packetize(1, randomBytes(500), true, 0));
  await s.feed(packetize(2, randomBytes(7000), false, 0).slice(0, 3));
  await advance(190);
  assert.deepEqual(s.got.lost, []);
  await advance(20);
  assert.deepEqual(s.got.lost, [2]);
  const after = randomBytes(900);
  await s.feed(packetize(3, after, true, 0));
  assert.ok(s.got.frames[1].bytes.equals(after));
  await s.end();
});

test('a frame lost whole is given up even when no later frame completes', async () => {
  const s = await open();
  await s.feed(packetize(1, randomBytes(500), true, 0));
  // Frame 2: nothing arrives. Frames 3 to 6: each short of four data packets, with three parity packets.
  for (let id = 3; id <= 6; id++) {
    await s.feed(without(packetize(id, randomBytes(7000), false, 0), 0, 2, 4, 6));
    await advance(8);
  }
  await advance(150);
  assert.deepEqual(s.got.lost, []);
  await advance(100);
  assert.deepEqual(s.got.lost, [2, 3, 4, 5, 6], 'nothing given up, so no key frame asked for');
  assert.deepEqual(s.told(KIND_LOST), [2, 3, 4, 5, 6]);
  await s.end();
});

test('duplicated and reordered packets: every frame once, in order', async () => {
  const s = await open();
  const frames = [1, 2, 3, 4, 5, 6].map(() => randomBytes(4321));
  await s.feed(packetize(1, frames[0], true, 0));
  const packets = [];
  for (let n = 1; n < frames.length; n++) for (const p of packetize(n + 1, frames[n], false, n)) packets.push(p, p);
  for (let i = packets.length - 1; i > 0; i--) {   // shuffle
    seed = (seed * 1103515245 + 12345) & 0x7fffffff;
    const j = seed % (i + 1);
    [packets[i], packets[j]] = [packets[j], packets[i]];
  }
  await s.feed(packets);
  assert.deepEqual(s.got.frames.map((f) => f.id), [1, 2, 3, 4, 5, 6]);
  for (const [n, frame] of frames.entries()) assert.ok(s.got.frames[n].bytes.equals(frame));
  assert.deepEqual(s.told(KIND_ACK), [1, 2, 3, 4, 5, 6]);
  assert.equal(s.stats.bad, 0);
  await s.end();
});

test('datagrams that do not fit the layout are left out and the session carries on', async () => {
  const s = await open();
  const good = randomBytes(2500);
  const [d0, d1, d2, parity] = packetize(1, good, true, 0);   // and two more parity packets: 3 rows, 1 block
  assert.deepEqual(shape([d0]), { dataCount: 3, blocks: 1, rows: 3 });
  const patched = (packet, offset, bytes, value) => {
    const b = Buffer.from(packet);
    if (bytes === 1) b.writeUInt8(value, offset);
    else if (bytes === 2) b.writeUInt16LE(value, offset);
    else b.writeUInt32LE(value, offset);
    return b;
  };
  const bad = [
    Buffer.alloc(0),                                        // empty
    Buffer.from([KIND_DATA]),                               // only a kind
    d0.subarray(0, HEADER - 1),                             // header cut short
    patched(parity, 8, 2, 0),                               // no data packets
    patched(patched(parity, 8, 2, 0), 12, 4, 0xffffffff),   // no data packets, 4 GB long
    patched(d0, 6, 2, 3),                                   // index past the last packet
    patched(parity, 6, 2, 3),                               // parity for a row that does not exist
    patched(d0, 10, 2, 0),                                  // no blocks
    patched(d0, 10, 2, 4),                                  // more blocks than data packets
    patched(d0, 24, 1, 0),                                  // no parity rows
    patched(d0, 24, 1, 33),                                 // more parity rows than there are coefficients for
    patched(patched(d0, 8, 2, 65), 12, 4, 65000),           // a block of 65 data packets, past the coefficients
    patched(d1, 24, 1, 4),                                  // parity rows that disagree with the frame's first packet
    patched(d0, 12, 4, 3500),                               // length that needs more packets than it says
    patched(d0, 12, 4, 1500),                               // length that needs fewer
    Buffer.concat([d2, Buffer.alloc(100)]),                 // last packet longer than what is left of the frame
    d1.subarray(0, HEADER + 10),                            // a full packet cut short
    Buffer.concat([parity, Buffer.alloc(1)]),               // parity longer than the block's longest data packet
    parity.subarray(0, parity.length - 1),                  // parity shorter than the data it must cover
    patched(d0, 12, 4, 3001),                               // packets that would be over PAYLOAD (3 of 1001)
    // audio that says 50 bytes and brings 5
    Buffer.concat([Buffer.from([KIND_AUDIO]), Buffer.alloc(12), Buffer.from([50, 0]), Buffer.alloc(8 + 5)]),
  ];
  await s.feed(d0);
  for (const packet of bad) await s.feed(packet);
  // Same frame, but a header that disagrees with the frame's first packet (a different, self-consistent shape).
  await s.feed(packetize(1, randomBytes(5000), true, 0)[4]);
  assert.equal(s.stats.open, true, 'the receive loop ended on a bad datagram');
  assert.equal(s.stats.bad, bad.length + 1);
  assert.deepEqual(s.got.frames, []);
  await s.feed(d1, d2);
  assert.equal(s.got.frames.length, 1);
  assert.ok(s.got.frames[0].bytes.equals(good));
  // Kinds the page does not know, and an input acknowledgement cut short, are skipped without counting.
  await s.feed(Buffer.from([99, 1, 2, 3]), Buffer.from([KIND_INPUT_ACK, 1, 2]));
  assert.equal(s.stats.bad, bad.length + 1);
  assert.equal(s.stats.packets, bad.length + 6);
  await s.end();
});

test('a callback that throws does not stop the frames after it', async () => {
  const errors = [];
  const original = console.error;
  console.error = (...args) => errors.push(args);
  try {
    const seen = [];
    const s = await open({
      onFrame: (id) => { seen.push(id); if (id === 2) throw new Error('decoder refused'); },
      onLost: (id) => { seen.push(-id); throw new Error('lost handler'); },
    });
    await s.feed(packetize(1, randomBytes(300), true, 0), packetize(2, randomBytes(300), false, 0),
      packetize(3, randomBytes(300), false, 0));
    assert.deepEqual(seen, [1, 2, 3]);
    assert.equal(s.stats.open, true, 'the receive loop ended on an exception from the page');
    await s.feed(packetize(5, randomBytes(300), false, 0));
    await advance(70);
    await s.feed(packetize(6, randomBytes(300), false, 0));
    assert.deepEqual(seen, [1, 2, 3, -4, 5, 6]);
    assert.deepEqual(s.told().filter(([kind]) => kind !== KIND_DONE),
      [[KIND_ACK, 1], [KIND_ACK, 2], [KIND_ACK, 3], [KIND_LOST, 4], [KIND_ACK, 5], [KIND_ACK, 6]]);
    assert.equal(errors.length, 2);
    await s.end();
  } finally {
    console.error = original;
  }
});

test('"done up to" is repeated every 100 ms, from the first frame on', async () => {
  const s = await open();
  await advance(300);
  assert.deepEqual(s.told(), []);
  await s.feed(packetize(41, randomBytes(100), true, 0));
  await advance(100);
  await s.feed(packetize(42, randomBytes(100), false, 0));
  await advance(250);
  const done = s.told(KIND_DONE);
  assert.ok(done.length >= 3 && done.length <= 4, `${done.length} sent in 350 ms`);
  assert.equal(done[0], 41);
  assert.equal(done[done.length - 1], 42);
  await s.end();
});

test('a frame from before the first one handed on is not waited for, and is reported lost once', async () => {
  const s = await open();
  await s.feed(packetize(10, randomBytes(100), false, 0));
  const late = s.stats.late;
  await s.feed(packetize(9, randomBytes(100), false, 0));
  assert.deepEqual(s.got.frames.map((f) => f.id), [10]);
  assert.equal(s.stats.late - late, 4);   // two data packets, two parity
  assert.deepEqual(s.got.lost, [9]);
  assert.deepEqual(s.told(KIND_LOST), [9]);
  await s.end();
});

test('the session\'s first key frame overtaken by the next frame: reported lost, so a key frame is asked for', async () => {
  // Before: the delta frame set the first id to hand on, the key frame's packets were then dropped as late, and
  // nothing was reported, so the page had no reason to ask for another key frame.
  const s = await open();
  const key = randomBytes(30000), delta = randomBytes(700);
  await s.feed(packetize(2, delta, false, 0));
  await s.feed(packetize(1, key, true, 0));
  assert.deepEqual(s.got.frames.map((f) => f.id), [2]);
  assert.deepEqual(s.got.lost, [1]);
  assert.deepEqual(s.told().filter(([kind]) => kind !== KIND_DONE), [[KIND_ACK, 2], [KIND_LOST, 1]]);
  await s.feed(packetize(3, randomBytes(700), false, 0));
  assert.deepEqual(s.got.lost, [1], 'reported once');
  await s.end();
});

test('an earlier frame that starts arriving before anything is handed on comes first', async () => {
  const s = await open();
  const key = randomBytes(30000), delta = randomBytes(700);
  const keyPackets = packetize(1, key, true, 0), deltaPackets = packetize(2, delta, false, 0);
  await s.feed(deltaPackets.slice(0, 1));     // frame 2 starts, not complete
  await s.feed(keyPackets);                   // then all of frame 1
  await s.feed(deltaPackets.slice(1));
  assert.deepEqual(s.got.frames.map((f) => [f.id, f.key]), [[1, true], [2, false]]);
  assert.ok(s.got.frames[0].bytes.equals(key));
  assert.deepEqual(s.got.lost, []);
  await s.end();
});

test('a block whose only data packet is the last has parity as short as that packet', async () => {
  const frame = randomBytes(2300);
  const packets = packetize(1, frame, false, 0, 2, 1);    // three blocks of one packet, two parity rows
  assert.deepEqual(shape(packets), { dataCount: 3, blocks: 3, rows: 2 });
  assert.deepEqual(packets.slice(3).map((p) => p.length - HEADER), [767, 767, 766, 767, 767, 766]);
  const s = await open();
  await s.feed(Buffer.concat([packets[5], Buffer.alloc(1)]));   // that parity at the full size: not allowed
  assert.equal(s.stats.bad, 1);
  await s.feed(packets.slice(3));                                 // every data packet lost
  assert.ok(s.got.frames[0].bytes.equals(frame));
  assert.equal(s.stats.recovered, 3);
  await s.end();
});

test('frames are cut evenly, and parity is as long as the longest data packet of its block', async () => {
  // (frame bytes, data packets, each data packet but the last, the last, parity)
  for (const [bytes, count, size, last, parity] of [[0, 1, 0, 0, 0], [1, 1, 1, 1, 1], [2, 2, 1, 1, 1],
    [300, 2, 150, 150, 150], [999, 2, 500, 499, 500], [1000, 2, 500, 500, 500], [1001, 2, 501, 500, 501],
    [2500, 3, 834, 832, 834], [5000, 5, 1000, 1000, 1000], [24001, 25, 961, 937, 961]]) {
    const packets = packetize(1, randomBytes(bytes), false, 0);
    const data = packets.filter((p) => p[0] === KIND_DATA).map((p) => p.length - HEADER);
    const lengths = new Set(packets.filter((p) => p[0] === KIND_PARITY).map((p) => p.length - HEADER));
    assert.deepEqual(data, [...Array(count - 1).fill(size), last], `${bytes} bytes`);
    assert.deepEqual([...lengths], [parity], `${bytes} bytes`);
    const s = await open();
    const frame = randomBytes(bytes);
    // The data packets lost, as many as there is parity for in the one block: rebuilt from parity alone.
    const all = packetize(1, frame, false, 0);
    await s.feed(all.filter((p, i) => p[0] === KIND_PARITY || i >= shape(all).rows));
    assert.ok(s.got.frames[0].bytes.equals(frame), `${bytes} bytes`);
    await s.end();
  }
});

test('audio datagram: the packet, and the copy of the one two before it', async () => {
  const s = await open();
  const audio = (seq, timestamp, payload, earlierTimestamp, earlier) => {
    const b = Buffer.alloc(23);
    b.writeUInt8(KIND_AUDIO, 0); b.writeUInt32LE(seq, 1); b.writeDoubleLE(timestamp, 5);
    b.writeUInt16LE(payload.length, 13); b.writeDoubleLE(earlierTimestamp, 15);
    return Buffer.concat([b, payload, earlier]);
  };
  await s.feed(audio(1, 10000, Buffer.from('one'), 0, Buffer.alloc(0)),
    audio(3, 30000, Buffer.from('three'), 10000, Buffer.from('one')));
  assert.deepEqual(s.got.audio, [
    { seq: 1, timestamp: 10000, bytes: Buffer.from('one'), copy: false },
    { seq: 3, timestamp: 30000, bytes: Buffer.from('three'), copy: false },
    { seq: 1, timestamp: 10000, bytes: Buffer.from('one'), copy: true },
  ]);
  await s.end();
});

test('input is sent again every 20 ms until the host says it has applied it', async () => {
  const s = await open();
  const inputs = () => s.transport.sent.filter((b) => b[0] === KIND_INPUT)
    .map((b) => JSON.parse(b.subarray(1).toString()));
  s.session.sendInput({ type: 'key', code: 30, down: true });
  s.session.sendInput({ type: 'pointer', x: 5, y: 6 });
  assert.equal(inputs().length, 2);
  assert.deepEqual(inputs()[1].d.map((e) => e.s), [1]);
  assert.deepEqual(inputs()[1].p, { a: 1, x: 5, y: 6, r: 0, rx: 0, ry: 0 });
  await advance(100);
  assert.ok(inputs().length >= 6, 'not sent again');
  const ack = Buffer.alloc(13);
  ack.writeUInt8(KIND_INPUT_ACK, 0); ack.writeUInt32LE(1, 1); ack.writeUInt32LE(1, 5); ack.writeUInt32LE(0, 9);
  await s.feed(ack);
  const sent = inputs().length;
  await advance(200);
  assert.equal(inputs().length, sent, 'still sending after the acknowledgement');
  await s.end();
});

test('closing the session stops its timers', async () => {
  const s = await open();
  assert.equal(timers.size, 2);
  s.session.sendInput({ type: 'key', code: 30, down: true });
  s.session.close();
  await settle();
  assert.equal(s.stats.open, false);
  assert.equal(timers.size, 0);
});

// Packets made by the host's own code (datagram_transport.py), and the page's datagrams handed back to it.
const vectorsFile = process.env.HELIOSTAT_VECTORS;
test('packets from datagram_transport.py', { skip: !vectorsFile && 'run by test_datagram_crosscheck.py' }, async () => {
  const vectors = JSON.parse(readFileSync(vectorsFile, 'utf8'));
  const s = await open();
  for (const v of vectors.frames) {
    const frame = Buffer.from(v.frame, 'hex');
    const packets = v.packets.map((p) => Buffer.from(p, 'hex'));
    const mine = packetize(v.id, frame, v.key, v.timestamp);
    assert.equal(mine.length, packets.length, `frame ${v.id}: packet count`);
    for (const [i, p] of packets.entries()) {
      assert.ok(p.equals(mine[i]), `frame ${v.id}: packet ${i} differs from the host's`);
    }
    await s.feed(packets.filter((_, i) => !v.drop.includes(i)));
    await advance(8);
  }
  await advance(300);
  const whole = vectors.frames.filter((v) => v.whole);
  assert.deepEqual(s.got.frames.map((f) => f.id), whole.map((v) => v.id));
  for (const [n, v] of whole.entries()) {
    assert.ok(s.got.frames[n].bytes.equals(Buffer.from(v.frame, 'hex')), `frame ${v.id}: bytes`);
    assert.equal(s.got.frames[n].key, v.key);
    assert.equal(s.got.frames[n].timestamp, v.timestamp);
  }
  assert.deepEqual(s.got.lost, vectors.frames.filter((v) => !v.whole).map((v) => v.id));
  assert.equal(s.stats.bad, 0);

  for (const a of vectors.audio) await s.feed(Buffer.from(a.packet, 'hex'));
  assert.deepEqual(s.got.audio.map((a) => [a.seq, a.timestamp, a.bytes.toString('hex')]),
    vectors.audio.flatMap((a) => a.packets));

  s.session.sendInput({ type: 'key', code: 30, down: true });
  s.session.sendInput({ type: 'pointer', x: 640, y: 360 });
  s.session.sendInput({ type: 'move', dx: 3, dy: -2 });
  s.session.sendInput({ type: 'button', button: 272, down: true });
  await advance(60);
  const before = s.stats.inputSent;
  await s.feed(Buffer.from(vectors.inputAck, 'hex'));
  await advance(200);
  assert.equal(s.stats.inputSent, before, 'the host\'s acknowledgement did not stop the resends');
  const sent = s.transport.sent.map((b) => b.toString('hex'));
  writeFileSync(process.env.HELIOSTAT_RESULTS, JSON.stringify({ sent }));
  await s.end();
});
