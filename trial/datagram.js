// Heliostat trial: receive video as WebTransport datagrams, rebuild lost packets, hand frames on in order.
//
// The host splits each frame into datagrams plus XOR parity packets (datagram_transport.py has the layout). Here:
// - Each datagram is filed under its frame. A frame is complete when all its data packets are in, or when each
//   group is missing at most one packet and that group's parity packet arrived (the missing one is rebuilt).
// - Frames are handed on in order. A frame still incomplete when a later one is complete and 60 ms have passed, or
//   200 ms after its first packet, is given up: the host is told, and the page waits for the next key frame.
// - Every frame handed on is acknowledged with a datagram, which feeds the host's flow control.
const HEADER = 24;
const PAYLOAD = 1000;
const KIND_DATA = 2, KIND_PARITY = 3, KIND_ACK = 4, KIND_LOST = 5;
// Jitter delivers frames out of order; wait this long after a later frame completes before giving one up.
const REORDER_MS = 60;
const GIVE_UP_MS = 200;

export async function openDatagrams({ url, onFrame, onLost }) {
  const transport = new WebTransport(url);
  await transport.ready;
  const writer = transport.datagrams.writable.getWriter();
  const stats = { packets: 0, framesIn: 0, recovered: 0, lost: 0, late: 0, open: true };
  const frames = new Map();      // frame id -> partial frame
  const complete = new Map();    // frame id -> { key, timestamp, bytes, at }
  let next = null;               // next frame id to hand on

  const tell = (kind, id) => {
    const b = new Uint8Array(5);
    b[0] = kind;
    new DataView(b.buffer).setUint32(1, id, true);
    writer.write(b).catch(() => {});
  };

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
      const stuck = partial ? now - partial.firstAt > GIVE_UP_MS : false;
      if ((laterSince !== Infinity && now - laterSince > REORDER_MS) || stuck) {
        frames.delete(next);
        stats.lost++;
        tell(KIND_LOST, next);
        onLost(next);
        next++;
        continue;
      }
      break;
    }
  }

  const timer = setInterval(flush, 10);

  (async () => {
    const reader = transport.datagrams.readable.getReader();
    try {
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        stats.packets++;
        const v = new DataView(value.buffer, value.byteOffset, value.byteLength);
        const kind = v.getUint8(0);
        if (kind !== KIND_DATA && kind !== KIND_PARITY) continue;
        const id = v.getUint32(2, true);
        if (next === null) next = id;
        if (id < next || complete.has(id)) { stats.late++; continue; }
        let f = frames.get(id);
        if (!f) {
          f = { key: (v.getUint8(1) & 1) === 1, dataCount: v.getUint16(8, true), groups: v.getUint16(10, true),
            length: v.getUint32(12, true), timestamp: v.getFloat64(16, true), data: [], parity: [], have: 0,
            firstAt: performance.now() };
          frames.set(id, f);
        }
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
  })();

  transport.closed.then(() => { stats.open = false; }, () => { stats.open = false; });
  return { transport, stats, close: () => { try { transport.close(); } catch { /* closed */ } } };
}
