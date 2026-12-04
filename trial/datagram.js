// Heliostat trial: receive video as WebTransport datagrams, rebuild lost packets, hand frames on in order.
//
// The host splits each frame into datagrams plus XOR parity packets (datagram_transport.py has the layout). Here:
// - Each datagram is filed under its frame. A frame is complete when all its data packets are in, or when each
//   group is missing at most one packet and that group's parity packet arrived (the missing one is rebuilt).
// - Frames are handed on in order. A frame still incomplete when a later one is complete and 60 ms have passed with
//   no packet of its own (150 ms if none of it has come at all), or when no packet of it has come for 200 ms, is
//   given up: the host is told, and the page waits for the next key frame. With 25 ms of jitter a key frame of
//   dozens of packets nearly always finished more than 60 ms after the small frame sent just after it, so on that
//   rule alone every key frame was given up and the picture did not come back for half a minute. A frame whose packets are still coming is not given up (up to GIVE_UP_MOST_MS): on a slow link a key frame
//   takes its size / the link's rate to arrive, and giving it up after a fixed 200 ms meant that a key frame larger
//   than 200 ms of the link never got through, and each one given up asked for another.
// - Every frame handed on is acknowledged with a datagram, which feeds the host's flow control.
// Input goes the other way as datagrams too (sendInput): see input_datagrams.py for the format. Each one carries the
// pointer's latest state and every key, button and wheel event not yet acknowledged, and is sent again every
// RESEND_MS until the host has applied everything, so a lost datagram is covered by the next.
const HEADER = 24;
const PAYLOAD = 1000;
const KIND_DATA = 2, KIND_PARITY = 3, KIND_ACK = 4, KIND_LOST = 5, KIND_INPUT = 6, KIND_INPUT_ACK = 7, KIND_DONE = 8;
const KIND_AUDIO = 9;   // layout in audio_stream.py: this packet plus a copy of the one two before it
// Acknowledgements are datagrams too and can be lost; this often, tell the host every frame up to the last one
// handed on or given up is done, so its flow control never waits on an acknowledgement that will not come.
const DONE_MS = 100;
const RESEND_MS = 20;
// Input sent and not acknowledged for this long: the session no longer works for input (the host stopped
// answering). Close it, so input goes over the WebSocket again instead of queueing here for good.
const INPUT_STUCK_MS = 3000;
const INPUT_BYTES = 1000;   // keep each input datagram under Chrome's datagram size limit
// Jitter delivers frames out of order; wait this long after a later frame completes before giving one up.
const REORDER_MS = 60;
const REORDER_WHOLE_MS = 150;  // the same for a frame none of whose packets has come
const GIVE_UP_MS = 200;        // no packet of the frame for this long
const GIVE_UP_MOST_MS = 3000;  // however slowly its packets come
const INCOMING_QUEUE = 4096;   // datagrams Chrome may hold for the page (a key frame at 16 Mbit/s is about 120)

export async function openDatagrams({ url, onFrame, onLost, onAudio }) {
  const transport = new WebTransport(url);
  await transport.ready;
  // Chrome keeps only this many datagrams the page has not read yet and drops the rest without a word; a page busy
  // decoding for a few milliseconds can fall that far behind. Recorded, then raised.
  const incomingDefault = transport.datagrams.incomingHighWaterMark;
  try { transport.datagrams.incomingHighWaterMark = INCOMING_QUEUE; } catch { /* older Chrome */ }
  const writer = transport.datagrams.writable.getWriter();
  // Frames given up, by why: lostShort (a group lacks two or more packets, or one and its parity, so error
  // correction could not rebuild it; lostMissing counts their missing packets), lostWhole (no packet of it came),
  // and lateAfterGiveUp: packets that came for a frame already given up (given up too soon, or very late packets).
  const stats = { packets: 0, framesIn: 0, recovered: 0, lost: 0, late: 0, open: true, inputSent: 0, inputResent: 0,
    incomingDefault, incomingQueue: transport.datagrams.incomingHighWaterMark,
    lostShort: 0, lostMissing: 0, lostWhole: 0, lateAfterGiveUp: 0 };
  const givenUp = new Set();     // the last few frame ids given up, to count packets that come for them later
  const frames = new Map();      // frame id -> partial frame
  const complete = new Map();    // frame id -> { key, timestamp, bytes, at }
  let next = null;               // next frame id to hand on

  const tell = (kind, id) => {
    const b = new Uint8Array(5);
    b[0] = kind;
    new DataView(b.buffer).setUint32(1, id, true);
    writer.write(b).catch(() => {});
  };

  // Input state: the pointer's latest position and relative totals, and events waiting for the host to apply them.
  const input = { events: [], seq: 0, a: 0, x: 0, y: 0, w: undefined, h: undefined, pr: false, r: 0, rx: 0, ry: 0,
    ackD: 0, ackA: 0, ackR: 0, lastSent: 0, waitingSince: 0 };
  const encoder = new TextEncoder();
  const pointerState = () => ({ a: input.a, x: input.x, y: input.y, w: input.w, h: input.h, pr: input.pr || undefined, r: input.r,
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
    if (m.type === 'pointer') { input.a++; input.x = m.x; input.y = m.y; input.w = m.w; input.h = m.h; input.pr = !!m.probe; }
    else if (m.type === 'move') { input.r++; input.rx += m.dx; input.ry += m.dy; }
    else {
      if (!input.events.length) input.waitingSince = performance.now();
      input.seq++;
      input.events.push({ s: input.seq, m, p: pointerState() });
    }
    flushInput();
  }

  const unacked = () => input.events.length > 0 || input.a > input.ackA || input.r > input.ackR;
  const resendTimer = setInterval(() => {
    if (input.events.length && performance.now() - input.waitingSince > INPUT_STUCK_MS) {
      stats.inputStuck = (stats.inputStuck || 0) + 1;
      stats.open = false;
      try { transport.close(); } catch { /* closed */ }
      return;
    }
    if (unacked() && performance.now() - input.lastSent >= RESEND_MS) { stats.inputResent++; flushInput(); }
  }, RESEND_MS / 2);

  function rebuild(f) {
    // All data present, or rebuild one missing packet per group from its parity.
    for (let g = 0; g < f.groups; g++) {
      let missing = -1, count = 0;
      for (let i = g; i < f.dataCount; i += f.groups) if (!f.data[i]) { missing = i; count++; }
      if (count === 0) continue;
      if (count > 1 || !f.parity[g]) return null;
      const out = new Uint8Array(f.parity[g]);
      for (let i = g; i < f.dataCount; i += f.groups) {
        if (i === missing) continue;
        const d = f.data[i];
        for (let j = 0; j < d.length; j++) out[j] ^= d[j];
      }
      const size = missing < f.dataCount - 1 ? PAYLOAD : f.length - (f.dataCount - 1) * PAYLOAD;
      f.data[missing] = out.subarray(0, size);
      stats.recovered++;
    }
    const bytes = new Uint8Array(f.length);
    for (let i = 0; i < f.dataCount; i++) bytes.set(f.data[i], i * PAYLOAD);
    return bytes;
  }

  function ready(f) {
    if (f.have === f.dataCount) return true;
    for (let g = 0; g < f.groups; g++) {
      let count = 0;
      for (let i = g; i < f.dataCount; i += f.groups) if (!f.data[i]) count++;
      if (count > 1 || (count === 1 && !f.parity[g])) return false;
    }
    return true;
  }

  function flush() {
    const now = performance.now();
    while (next !== null) {
      const done = complete.get(next);
      if (done) {
        complete.delete(next);
        tell(KIND_ACK, next);
        onFrame(next, done.key, done.timestamp, done.bytes);
        next++;
        continue;
      }
      // Is there a later frame already complete, and has the wait for this one run out?
      let laterSince = Infinity;
      for (const [id, c] of complete) if (id > next) laterSince = Math.min(laterSince, c.at);
      const partial = frames.get(next);
      const stuck = partial ? now - partial.lastAt > GIVE_UP_MS || now - partial.firstAt > GIVE_UP_MOST_MS : false;
      const passed = partial ? Math.min(now - laterSince, now - partial.lastAt) > REORDER_MS
        : now - laterSince > REORDER_WHOLE_MS;
      if (passed || stuck) {
        frames.delete(next);
        stats.lost++;
        if (!partial) stats.lostWhole++;
        else if (!ready(partial)) {
          stats.lostShort++;
          let parity = 0;
          for (let g = 0; g < partial.groups; g++) if (partial.parity[g]) parity++;
          stats.lostMissing += partial.dataCount - partial.have + partial.groups - parity;
        }
        givenUp.add(next);
        if (givenUp.size > 256) givenUp.delete(givenUp.values().next().value);
        tell(KIND_LOST, next);
        onLost(next);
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
        const v = new DataView(value.buffer, value.byteOffset, value.byteLength);
        const kind = v.getUint8(0);
        if (kind === KIND_INPUT_ACK && value.byteLength >= 13) {
          input.ackD = Math.max(input.ackD, v.getUint32(1, true));
          input.ackA = Math.max(input.ackA, v.getUint32(5, true));
          input.ackR = Math.max(input.ackR, v.getUint32(9, true));
          const before = input.events.length;
          input.events = input.events.filter((e) => e.s > input.ackD);
          if (input.events.length < before) input.waitingSince = performance.now();   // progress
          continue;
        }
        if (kind === KIND_AUDIO && value.byteLength >= 23) {
          const seq = v.getUint32(1, true), length = v.getUint16(13, true);
          const body = value.subarray(23);
          if (onAudio) {
            onAudio(seq, v.getFloat64(5, true), body.subarray(0, length), false);
            if (body.length > length && seq > 2) onAudio(seq - 2, v.getFloat64(15, true), body.subarray(length), true);
          }
          continue;
        }
        if (kind !== KIND_DATA && kind !== KIND_PARITY) continue;
        const id = v.getUint32(2, true);
        if (next === null) next = id;
        if (id < next || complete.has(id)) { stats.late++; if (givenUp.has(id)) stats.lateAfterGiveUp++; continue; }
        let f = frames.get(id);
        if (!f) {
          f = { key: (v.getUint8(1) & 1) === 1, dataCount: v.getUint16(8, true), groups: v.getUint16(10, true),
            length: v.getUint32(12, true), timestamp: v.getFloat64(16, true), data: [], parity: [], have: 0,
            firstAt: performance.now() };
          frames.set(id, f);
        }
        f.lastAt = performance.now();
        const index = v.getUint16(6, true);
        const payload = value.subarray(HEADER);
        if (kind === KIND_DATA) { if (!f.data[index]) { f.data[index] = payload; f.have++; } }
        else f.parity[index] = payload;
        if (ready(f)) {
          const bytes = rebuild(f);
          frames.delete(id);
          if (bytes) {
            stats.framesIn++;
            complete.set(id, { key: f.key, timestamp: f.timestamp, bytes, at: performance.now() });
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
