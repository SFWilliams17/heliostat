// Heliostat: receive video as WebTransport datagrams, rebuild lost packets, hand frames on in order.
//
// The host splits each frame into datagrams plus Reed-Solomon parity packets, in interleaved blocks
// (datagram_transport.py has the layout and the code). Here:
// - Each datagram is filed under its frame. A frame is complete when every block has as many packets in, data and
//   parity together, as it has data packets: any of them rebuild the block, and the missing data is worked out
//   only then.
// - Frames are handed on in order. A stalled frame is given up after 200 ms without progress, or 60 ms if a
//   later frame is complete. A partial frame has at most 500 ms in all, even if it is still arriving. The host
//   is told of a loss and the page waits for the next key frame.
// - Every frame handed on is acknowledged with a datagram, which feeds the host's flow control.
// Input goes the other way as datagrams too (sendInput): see input_datagrams.py for the format. Each one carries the
// pointer's latest state and every key, button and wheel event not yet acknowledged, and is sent again every
// RESEND_MS until the host has applied everything, so a lost datagram is covered by the next.
const HEADER = 25;
const PAYLOAD = 1000;
const MAX_BLOCK_DATA = 64, MAX_PARITY_ROWS = 32;   // as datagram_transport.py
const KIND_DATA = 2, KIND_PARITY = 3, KIND_ACK = 4, KIND_LOST = 5, KIND_INPUT = 6, KIND_INPUT_ACK = 7, KIND_DONE = 8;
const KIND_AUDIO = 9;   // layout in audio_stream.py: this packet plus a copy of the one two before it
// Acknowledgements are datagrams too and can be lost; this often, tell the host every frame up to the last one
// handed on or given up is done, so its flow control never waits on an acknowledgement that will not come.
const DONE_MS = 100;
const RESEND_MS = 20;
const INPUT_BYTES = 1000;   // keep each input datagram under Chrome's datagram size limit
// Jitter delivers frames out of order; wait this long after a later frame completes before giving one up.
const REORDER_MS = 60;
const GIVE_UP_MS = 200;        // no useful packet for this long
const MAX_ASSEMBLY_MS = 500;   // even a frame making slow progress must not hold up the viewer indefinitely

// GF(256) with the polynomial 0x11d: MUL[a << 8 | b] is a times b. COEF[r * MAX_BLOCK_DATA + j] is the coefficient
// of a block's j-th data packet in its parity row r, built exactly as datagram_transport.py builds it.
const MUL = new Uint8Array(65536);
const COEF = new Uint8Array(MAX_PARITY_ROWS * MAX_BLOCK_DATA);
{
  const exp = new Uint8Array(510), log = new Uint8Array(256);
  for (let i = 0, x = 1; i < 255; i++) {
    exp[i] = exp[i + 255] = x;
    log[x] = i;
    x <<= 1;
    if (x & 0x100) x ^= 0x11d;
  }
  const mul = (a, b) => (a && b ? exp[log[a] + log[b]] : 0);
  const inv = (a) => exp[255 - log[a]];
  for (let a = 1; a < 256; a++) for (let b = 1; b < 256; b++) MUL[a << 8 | b] = mul(a, b);
  const cauchy = (r, j) => inv(r ^ (MAX_PARITY_ROWS + j));
  for (let r = 0; r < MAX_PARITY_ROWS; r++) {
    // Scaled so row 0 is all ones (each column by 1 / its row-0 entry), then column 0 (each row by its new first).
    const first = mul(cauchy(r, 0), inv(cauchy(0, 0)));
    for (let j = 0; j < MAX_BLOCK_DATA; j++) {
      COEF[r * MAX_BLOCK_DATA + j] = mul(mul(cauchy(r, j), inv(cauchy(0, j))), inv(first));
    }
  }
}

// out ^= c * d, byte by byte (d may be shorter than out: the rest counts as zeros).
function mulAdd(out, d, c) {
  if (c === 1) { for (let i = 0; i < d.length; i++) out[i] ^= d[i]; return; }
  if (c === 0) return;
  const row = c << 8;
  for (let i = 0; i < d.length; i++) out[i] ^= MUL[row | d[i]];
}

// The inverse of an n x n matrix over GF(256) (rows of a flat array), by Gauss-Jordan elimination.
function invert(m, n) {
  // Rows of the matrix and of the identity side by side, 2n wide.
  const w = 2 * n, a = new Uint8Array(n * w);
  for (let i = 0; i < n; i++) { a.set(m.subarray(i * n, i * n + n), i * w); a[i * w + n + i] = 1; }
  for (let col = 0; col < n; col++) {
    let pivot = col;
    while (pivot < n && !a[pivot * w + col]) pivot++;
    if (pivot === n) return null;   // cannot happen: every square piece of COEF is invertible
    if (pivot !== col) {
      const row = a.slice(pivot * w, pivot * w + w);
      a.copyWithin(pivot * w, col * w, col * w + w);
      a.set(row, col * w);
    }
    let scale = 1;
    while (MUL[a[col * w + col] << 8 | scale] !== 1) scale++;   // 1 / pivot
    for (let k = 0; k < w; k++) a[col * w + k] = MUL[scale << 8 | a[col * w + k]];
    for (let r = 0; r < n; r++) {
      const f = a[r * w + col];
      if (r === col || !f) continue;
      for (let k = 0; k < w; k++) a[r * w + k] ^= MUL[f << 8 | a[col * w + k]];
    }
  }
  const out = new Uint8Array(n * n);
  for (let i = 0; i < n; i++) out.set(a.subarray(i * w + n, i * w + w), i * n);
  return out;
}

// certHashes: hex SHA-256 of the host's certificates, given by the host over the signed-in WebSocket when its QUIC
// certificate is self-signed (Chrome does not accept those for WebTransport otherwise). Leave it out for a
// certificate Chrome trusts.
export async function openDatagrams({ url, certHashes, onFrame, onLost, onAudio }) {
  const options = certHashes && certHashes.length ? {
    serverCertificateHashes: certHashes.map((hex) => ({
      algorithm: 'sha-256', value: Uint8Array.from(hex.match(/../g), (byte) => parseInt(byte, 16)) })),
  } : undefined;
  const transport = new WebTransport(url, options);
  await transport.ready;
  const writer = transport.datagrams.writable.getWriter();
  const stats = { packets: 0, framesIn: 0, recovered: 0, lost: 0, late: 0, bad: 0, open: true, inputSent: 0,
    inputResent: 0 };
  const frames = new Map();      // frame id -> partial frame
  const complete = new Map();    // frame id -> { key, timestamp, bytes, at }
  let next = null;               // next frame id to hand on
  let first = null;              // the first frame id handed on or given up in this session
  const overtaken = new Set();   // frames from before it, reported lost when they turned up

  const tell = (kind, id) => {
    const b = new Uint8Array(5);
    b[0] = kind;
    new DataView(b.buffer).setUint32(1, id, true);
    writer.write(b).catch(() => {});
  };

  // The page's callbacks run inside the receive loop. If one throws (the decoder refusing a frame, say), report it
  // and carry on: an error that ended the loop would leave the session open with nothing reading it, and the host
  // would go on sending video that is never shown.
  const call = (callback, ...args) => {
    try { callback(...args); } catch (e) { console.error('datagram:', e); }
  };

  // Input state: the pointer's latest position and relative totals, and events waiting for the host to apply them.
  const input = { events: [], seq: 0, a: 0, x: 0, y: 0, pr: false, r: 0, rx: 0, ry: 0,
    ackD: 0, ackA: 0, ackR: 0, lastSent: 0 };
  const encoder = new TextEncoder();
  const pointerState = () => ({ a: input.a, x: input.x, y: input.y, pr: input.pr || undefined, r: input.r,
    rx: input.rx, ry: input.ry });

  function flushInput() {
    const payload = { p: pointerState(), d: [] };
    let size = JSON.stringify(payload).length;
    for (const e of input.events) {          // oldest first; the host applies them in order
      const length = JSON.stringify(e).length + 1;
      if (size + length > INPUT_BYTES && payload.d.length) break;
      payload.d.push(e);
      size += length;
    }
    const body = encoder.encode(JSON.stringify(payload));
    const b = new Uint8Array(body.length + 1);
    b[0] = KIND_INPUT;
    b.set(body, 1);
    writer.write(b).catch(() => {});
    input.lastSent = performance.now();
    stats.inputSent++;
  }

  function sendInput(m) {
    if (m.type === 'pointer') { input.a++; input.x = m.x; input.y = m.y; input.pr = !!m.probe; }
    else if (m.type === 'move') { input.r++; input.rx += m.dx; input.ry += m.dy; }
    else { input.seq++; input.events.push({ s: input.seq, m, p: pointerState() }); }
    flushInput();
  }

  const unacked = () => input.events.length > 0 || input.a > input.ackA || input.r > input.ackR;
  const resendTimer = setInterval(() => {
    if (unacked() && performance.now() - input.lastSent >= RESEND_MS) { stats.inputResent++; flushInput(); }
  }, RESEND_MS / 2);

  function rebuild(f) {
    // Block b holds data packets b, b + blocks, b + 2 * blocks... (its j-th is b + j * blocks) and parity packets
    // b + r * blocks. Each parity row less the data that arrived leaves a sum of the missing data packets; as many
    // rows as packets are missing make a system that COEF's invertible pieces solve.
    const { dataCount: n, blocks } = f;
    for (let b = 0; b < blocks; b++) {
      const missing = [];
      for (let i = b, j = 0; i < n; i += blocks, j++) if (!f.data[i]) missing.push(j);
      const e = missing.length;
      if (e === 0) continue;
      const rows = [];
      for (let r = 0; r < f.rows && rows.length < e; r++) if (f.parity[r * blocks + b]) rows.push(r);
      if (rows.length < e) return null;   // cannot happen: the frame is only rebuilt once every block has enough
      const sums = rows.map((r) => {
        const s = Uint8Array.from(f.parity[r * blocks + b]);
        for (let i = b, j = 0; i < n; i += blocks, j++) {
          if (f.data[i]) mulAdd(s, f.data[i], COEF[r * MAX_BLOCK_DATA + j]);
        }
        return s;
      });
      const m = new Uint8Array(e * e);
      for (let x = 0; x < e; x++) {
        for (let y = 0; y < e; y++) m[x * e + y] = COEF[rows[x] * MAX_BLOCK_DATA + missing[y]];
      }
      const inverse = invert(m, e);
      if (!inverse) return null;
      for (let y = 0; y < e; y++) {
        const out = new Uint8Array(sums[0].length);   // the block's parity length: its longest data packet
        for (let x = 0; x < e; x++) mulAdd(out, sums[x], inverse[y * e + x]);
        const i = b + missing[y] * blocks;
        f.data[i] = out.subarray(0, i < n - 1 ? f.size : f.last);
        stats.recovered++;
      }
    }
    const bytes = new Uint8Array(f.length);
    for (let i = 0; i < n; i++) bytes.set(f.data[i], i * f.size);
    return bytes;
  }

  // Data packets in block b: those at b, b + blocks, ... below dataCount.
  const blockSize = (f, b) => Math.floor((f.dataCount - 1 - b) / f.blocks) + 1;

  function flush() {
    const now = performance.now();
    while (next !== null) {
      const done = complete.get(next);
      if (done) {
        if (first === null) first = next;
        complete.delete(next);
        tell(KIND_ACK, next);
        call(onFrame, next, done.key, done.timestamp, done.bytes);
        next++;
        continue;
      }
      // Is there a later frame already complete, and has the wait for this one run out?
      let laterSince = Infinity;
      for (const [id, c] of complete) if (id > next) laterSince = Math.min(laterSince, c.at);
      // A wholly missing frame takes its idle deadline from the first sign of a later one. For a partial
      // frame only new packets needed by a short block count as progress, never duplicates or surplus parity.
      const partial = frames.get(next);
      let progressAt = partial?.progressAt ?? Infinity;
      if (!partial) for (const f of frames.values()) progressAt = Math.min(progressAt, f.firstAt);
      const stalled = now - progressAt > GIVE_UP_MS;
      const overtakenAndIdle = now - Math.max(laterSince, partial?.progressAt ?? -Infinity) > REORDER_MS;
      if (overtakenAndIdle || stalled || (partial && now - partial.firstAt > MAX_ASSEMBLY_MS)) {
        if (first === null) first = next;
        frames.delete(next);
        stats.lost++;
        tell(KIND_LOST, next);
        call(onLost, next);
        next++;
        continue;
      }
      break;
    }
  }

  let lastDone = 0;
  const timer = setInterval(() => {
    flush();
    const now = performance.now();
    if (next !== null && next > 0 && now - lastDone >= DONE_MS) { lastDone = now; tell(KIND_DONE, next - 1); }
  }, 10);

  (async () => {
    const reader = transport.datagrams.readable.getReader();
    try {
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        stats.packets++;
        // Anything that does not fit the layout is counted in stats.bad and left out. The lengths in a packet are
        // used to place bytes and to size the frame, so they are checked before they are used: an exception here
        // would end this loop for good.
        if (value.byteLength < 1) { stats.bad++; continue; }
        const v = new DataView(value.buffer, value.byteOffset, value.byteLength);
        const kind = v.getUint8(0);
        if (kind === KIND_INPUT_ACK && value.byteLength >= 13) {
          input.ackD = Math.max(input.ackD, v.getUint32(1, true));
          input.ackA = Math.max(input.ackA, v.getUint32(5, true));
          input.ackR = Math.max(input.ackR, v.getUint32(9, true));
          input.events = input.events.filter((e) => e.s > input.ackD);
          continue;
        }
        if (kind === KIND_AUDIO && value.byteLength >= 23) {
          const seq = v.getUint32(1, true), length = v.getUint16(13, true);
          const body = value.subarray(23);
          if (length > body.length) { stats.bad++; continue; }
          if (onAudio) {
            call(onAudio, seq, v.getFloat64(5, true), body.subarray(0, length), false);
            if (body.length > length && seq > 2) {
              call(onAudio, seq - 2, v.getFloat64(15, true), body.subarray(length), true);
            }
          }
          continue;
        }
        if (kind !== KIND_DATA && kind !== KIND_PARITY) continue;
        if (value.byteLength < HEADER) { stats.bad++; continue; }
        const id = v.getUint32(2, true), index = v.getUint16(6, true);
        const dataCount = v.getUint16(8, true), blocks = v.getUint16(10, true), length = v.getUint32(12, true);
        const rows = v.getUint8(24);
        const payload = value.subarray(HEADER);
        // Data packets are pieceSize bytes but the last, which holds what is left over. A parity packet is as long
        // as the longest data packet of its block: pieceSize, or the last packet's length in a block that holds
        // only the last packet (block dataCount - 1). datagram_transport.py has the layout.
        const pieceSize = Math.ceil(length / Math.max(1, dataCount));
        const lastSize = length - (dataCount - 1) * pieceSize;
        const size = (kind === KIND_DATA ? index : index % Math.max(1, blocks)) === dataCount - 1 ? lastSize : pieceSize;
        if (dataCount < 1 || blocks < 1 || blocks > dataCount || Math.ceil(dataCount / blocks) > MAX_BLOCK_DATA
            || rows < 1 || rows > MAX_PARITY_ROWS || pieceSize > PAYLOAD || lastSize < (dataCount > 1 ? 1 : 0)
            || index >= (kind === KIND_DATA ? dataCount : blocks * rows) || payload.length !== size) {
          stats.bad++;
          continue;
        }
        // Until a frame has been handed on, the first frame to hand on is the earliest seen: jitter can bring a later
        // frame's packets before the session's first frame's, and that one is often the key frame the host sends
        // as the session opens.
        if (next === null || (first === null && id < next)) next = id;
        if (id < next || complete.has(id)) {
          // A frame from before the first one handed on, seen only now: it was overtaken by more than the wait.
          // Frames after it were shown without it, so tell the host and the page, as for any frame given up: the
          // page then waits for a key frame instead of decoding on from a picture it never had.
          if (first !== null && id < first && !overtaken.has(id)) {
            overtaken.add(id);
            stats.lost++;
            tell(KIND_LOST, id);
            call(onLost, id);
          }
          stats.late++;
          continue;
        }
        const receivedAt = performance.now();
        let f = frames.get(id);
        if (!f) {
          // got[b]: packets in for block b, data and parity; short: blocks with fewer in than their data packets.
          f = { key: (v.getUint8(1) & 1) === 1, dataCount, blocks, rows, length, timestamp: v.getFloat64(16, true),
            size: pieceSize, last: lastSize, data: [], parity: [], got: new Uint16Array(blocks), short: blocks,
            firstAt: receivedAt, progressAt: receivedAt };
          frames.set(id, f);
        } else if (f.dataCount !== dataCount || f.blocks !== blocks || f.length !== length || f.rows !== rows) {
          stats.bad++;
          continue;
        } else if (receivedAt - f.firstAt > MAX_ASSEMBLY_MS || receivedAt - f.progressAt > GIVE_UP_MS) {
          // A timer need not have run while datagrams were queued. Don't revive an expired partial on arrival.
          flush();
          continue;
        }
        const list = kind === KIND_DATA ? f.data : f.parity;
        if (list[index]) continue;   // a duplicate
        list[index] = payload;
        const b = index % blocks;
        const needed = blockSize(f, b);
        if (++f.got[b] <= needed) {
          f.progressAt = receivedAt;
          if (f.got[b] === needed) f.short--;
        }
        if (f.short === 0) {
          const bytes = rebuild(f);
          frames.delete(id);
          if (bytes) {
            stats.framesIn++;
            const at = performance.now();
            stats.lastAssemblyMs = +(at - f.firstAt).toFixed(2);
            complete.set(id, { key: f.key, timestamp: f.timestamp, bytes, at });
          }
          flush();
        }
      }
    } catch { /* session closed */ }
    stats.open = false;
    clearInterval(timer);
    clearInterval(resendTimer);
  })();

  transport.closed.then(() => { stats.open = false; }, () => { stats.open = false; });
  return { transport, stats, sendInput, close: () => { try { transport.close(); } catch { /* closed */ } } };
}
