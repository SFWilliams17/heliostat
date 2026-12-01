// Heliostat: play the host's sound (audio_stream.py makes it).
//
// Opus packets of 10 ms arrive over the WebSocket or as datagrams. They are put back in order, decoded with
// WebCodecs and handed to an AudioWorklet (audio-worklet.js), which plays them from a short buffer. A missing packet
// is waited for up to WAIT_MS, since its copy rides in the datagram two packets later; after that it is skipped.
// Chrome only plays sound after the viewer clicks or presses a key on the page, so playback resumes on the first one.
//
// Audio delay test (measureAudioDelay): the page asks the host to play a click into the desktop's sound output and
// times how long until the click comes out, from the audio clock. "To output" is when Chrome hands the click to the
// sound device; "heard" adds the device's own latency as Chrome reports it.
const WAIT_MS = 25;
// A packet numbered this far behind the one expected is not a late one: the host's stream began again. Every
// reconnect makes a new stream on the host that counts from 1 (and a very long one wraps at 2^32), while this page
// and its count live on. Without this, sound stayed off after a reconnect until the new stream's numbers passed the
// old one's, as long again as the old stream had run.
const RESTART_BEHIND = 100;

export function createAudio({ send }) {
  const stats = { state: 'starting', packets: 0, recovered: 0, skipped: 0, late: 0, decoded: 0, errors: 0,
    restarts: 0, bufferedMs: 0, targetMs: 0, underruns: 0, trimmedMs: 0, overflowMs: 0, outputLatencyMs: null };
  let ctx = null, node = null, decoder = null;
  let next = null;
  let missingSince = 0;
  const pending = new Map();      // sequence number -> { timestamp, data }
  let onClick = null;

  function makeDecoder() {
    decoder = new AudioDecoder({
      output: (data) => {
        const n = data.numberOfFrames;
        const planes = [];
        for (let c = 0; c < Math.min(2, data.numberOfChannels); c++) {
          const plane = new Float32Array(n);
          data.copyTo(plane, { planeIndex: c, format: 'f32-planar' });
          planes.push(plane);
        }
        data.close();
        if (planes.length === 1) planes.push(planes[0].slice());
        stats.decoded++;
        if (node) node.port.postMessage({ type: 'samples', left: planes[0], right: planes[1] },
          [planes[0].buffer, planes[1].buffer]);
      },
      error: (e) => { stats.errors++; stats.lastError = String(e); makeDecoder(); },
    });
    decoder.configure({ codec: 'opus', sampleRate: 48000, numberOfChannels: 2 });
  }

  async function start() {
    ctx = new AudioContext({ latencyHint: 'interactive', sampleRate: 48000 });
    stats.state = ctx.state;
    ctx.onstatechange = () => { stats.state = ctx.state; };
    await ctx.audioWorklet.addModule('/audio-worklet.js');
    node = new AudioWorkletNode(ctx, 'heliostat-player', { numberOfInputs: 0, outputChannelCount: [2] });
    node.connect(ctx.destination);
    node.port.onmessage = (e) => {
      const m = e.data;
      if (m.type === 'stats') Object.assign(stats, m.stats);
      else if (m.type === 'click' && onClick) onClick(m.contextTime);
    };
    makeDecoder();
  }
  const ready = start().catch((e) => { stats.state = 'failed'; stats.lastError = String(e); });
  const resume = () => { if (ctx && ctx.state === 'suspended') ctx.resume(); };
  window.addEventListener('pointerdown', resume, true);
  window.addEventListener('keydown', resume, true);

  function decode(p) {
    if (!decoder || decoder.state !== 'configured') return;
    // A packet the decoder will not take (a timestamp that is not a number, say) throws here. It must cost that
    // packet only: an exception would go up into the loop that reads every datagram, video included, and end it.
    try {
      decoder.decode(new EncodedAudioChunk({ type: 'key', timestamp: Math.round(p.timestamp), data: p.data }));
    } catch (e) {
      stats.errors++;
      stats.lastError = String(e);
    }
  }

  function drain() {
    const now = performance.now();
    while (next !== null) {
      const p = pending.get(next);
      if (p) { pending.delete(next); decode(p); next++; missingSince = 0; continue; }
      if (pending.size === 0) break;
      // This one is missing and later ones are here: wait a little for its copy, then go on without it.
      if (!missingSince) missingSince = now;
      if (now - missingSince < WAIT_MS) break;
      stats.skipped++;
      next++;
    }
  }
  setInterval(drain, 5);

  // One packet: seq, timestamp in microseconds, Opus bytes. `copy` is true for the earlier packet a datagram carries.
  function onPacket(seq, timestamp, data, copy = false) {
    if (!copy) stats.packets++;
    if (next === null) next = seq;
    if (seq < next - RESTART_BEHIND) {
      stats.restarts++;
      pending.clear();              // what is left of the old stream
      missingSince = 0;
      next = seq;
    }
    if (seq < next) { if (!copy) stats.late++; return; }
    if (pending.has(seq)) return;
    if (copy) stats.recovered++;
    pending.set(seq, { timestamp, data: data.slice() });
    drain();
  }

  // Audio clock time to the page clock, at the moment that sample leaves the sound device.
  function heardAt(contextTime) {
    const t = ctx.getOutputTimestamp();
    return t.performanceTime + (contextTime - t.contextTime) * 1000;
  }

  async function measureAudioDelay(count = 10) {
    await ready;
    resume();
    const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
    const results = [];
    for (let i = 0; i <= count; i++) {          // the first click starts the host's click stream; not counted
      const found = new Promise((resolve) => { onClick = resolve; setTimeout(() => resolve(null), 1500); });
      node.port.postMessage({ type: 'arm' });
      const sentAt = performance.now();
      send({ type: 'audioprobe' });
      const contextTime = await found;
      onClick = null;
      if (i > 0) {
        if (contextTime === null) results.push({ missed: true });
        else {
          const heard = heardAt(contextTime) - sentAt;
          const device = (ctx.outputLatency || 0) * 1000;
          results.push({ heardMs: +heard.toFixed(1), toOutputMs: +(heard - device).toFixed(1) });
        }
      }
      await sleep(250 + Math.random() * 100);
    }
    const pick = (key) => {
      const v = results.map((r) => r[key]).filter(Number.isFinite).sort((a, b) => a - b);
      if (!v.length) return null;
      const q = (p) => v[Math.min(v.length - 1, Math.floor(v.length * p))];
      return { n: v.length, min: v[0], p50: q(0.5), p95: q(0.95), max: v[v.length - 1] };
    };
    return { results, summary: { heard: pick('heardMs'), toOutput: pick('toOutputMs'),
      missed: results.filter((r) => r.missed).length, outputLatencyMs: ctx.outputLatency * 1000,
      baseLatencyMs: ctx.baseLatency * 1000 } };
  }

  setInterval(() => { if (ctx) stats.outputLatencyMs = +((ctx.outputLatency || 0) * 1000).toFixed(1); }, 1000);
  return { stats, onPacket, resume, measureAudioDelay };
}
