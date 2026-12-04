// Heliostat trial: the ?render=worker decoder (render.js). Decodes the encoded frames the page passes on and draws
// each one on the page's canvas (an OffscreenCanvas) as soon as it is decoded, all on this worker's thread.
// Times go back to the page as performance.timeOrigin + performance.now(), which both clocks share.
let canvas = null, ctx = null, decoder = null, codec = null;
let waitKey = true;   // after an error or a dropped frame, decode nothing until the next key frame
let probe = null;
// The input-delay test's spot check runs in a worker of its own: VideoFrame.copyTo holds up the thread that calls
// it for 3 to 9 ms, which here would hold up the next frame.
let probeWorker = null;
const now = () => performance.timeOrigin + performance.now();

function makeDecoder() {
  decoder = new VideoDecoder({
    output(frame) {
      const decodedAt = now();
      const w = frame.displayWidth, h = frame.displayHeight;
      if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; }
      ctx.drawImage(frame, 0, 0);
      const timestamp = frame.timestamp;
      if (probe) { const copy = frame.clone(); probeWorker.postMessage({ frame: copy, probe }, [copy]); }
      frame.close();
      const drawnAt = now();
      postMessage({ type: 'shown', timestamp, w, h, decodedAt, drawnAt });
    },
    error(e) {
      postMessage({ type: 'error', message: e.message });
      waitKey = true;
      makeDecoder();
      configure();
    },
  });
}

function configure() {
  if (codec && decoder.state !== 'closed') decoder.configure({ codec, optimizeForLatency: true, hardwareAcceleration: 'no-preference' });
}

onmessage = (e) => {
  const m = e.data;
  if (m.type === 'init') {
    canvas = m.canvas;
    ctx = canvas.getContext('2d', { desynchronized: m.desync, alpha: false });
    makeDecoder();
    postMessage({ type: 'ready', desynchronized: !!(ctx.getContextAttributes && ctx.getContextAttributes().desynchronized) });
  } else if (m.type === 'configure') {
    if (m.codec !== codec) { codec = m.codec; configure(); }
  } else if (m.type === 'chunk') {
    if (waitKey && !m.key) return;
    if (decoder.state !== 'configured') { waitKey = true; return; }
    // A decoder that falls behind is delay: start again from the next key frame instead (as on the page).
    if (decoder.decodeQueueSize > 3 && !m.key) { waitKey = true; postMessage({ type: 'queueDrop' }); return; }
    waitKey = false;
    decoder.decode(new EncodedVideoChunk({ type: m.key ? 'key' : 'delta', timestamp: m.timestamp, data: m.data }));
  } else if (m.type === 'probe') {
    probe = m.probe;
    if (probe && !probeWorker) {
      probeWorker = new Worker(new URL('./probe-worker.js', import.meta.url), { type: 'module' });
      probeWorker.onmessage = (e) => postMessage({ type: 'probe', timestamp: e.data.timestamp, peak: e.data.peak });
    }
  }
};
