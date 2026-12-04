// Heliostat trial: show decoded frames on a canvas instead of a <video> fed by a track generator.
//
//   ?render=video   (default) VideoDecoder on the page, frames into a MediaStreamTrackGenerator and a <video>
//   ?render=canvas  VideoDecoder on the page, each frame drawn on a 2D canvas the moment it is decoded
//   ?render=worker  VideoDecoder in a worker, each frame drawn there on the canvas (an OffscreenCanvas), so the
//                   page's main thread only passes the encoded frames on
//
// The canvas is created with `desynchronized: true` (?desync=0 turns it off), which lets Chrome put a drawn frame on
// its way to the screen without waiting for the page's next rendering step.
//
// Measured on 3 Dec 2026 (docs/baseline.md, "Showing frames: video, canvas or worker"): from a frame's last packet
// to Chrome handing the picture to Windows, median 1.6 ms for the <video>, 1.9 ms for the desynchronized canvas,
// 2.9 ms for the worker and 5.7 ms for a canvas without desynchronized. None beats the <video>, so it stays the
// default; the canvas modes are kept to compare on other systems.
//
// The rest of the page treats the canvas as it treats the <video>: the canvas gets `videoWidth`, `videoHeight`, a
// 'resize' event when the picture's size changes, and `requestVideoFrameCallback`, called after each drawn frame with
// the same fields the video's callback has. Two of them are not Chrome's own here:
//   presentationTime     when the frame was drawn (for the video: when Chrome handed it to its compositor)
//   expectedDisplayTime  an estimate: the display refresh after the next one, on the refresh grid that
//                        requestAnimationFrame's timestamps give (for the video: Chrome's own estimate)
// Neither is a measurement of the screen; tools/render-test.mjs times what Chrome hands to Windows.
// The input-delay test's spot check (input.js) runs on copies of the decoded frames in probe-worker.js, started by
// the page or, for ?render=worker, by the render worker.

export function createScreen({ mode, desync = true, onEvent, wrap = (f) => f }) {
  const canvas = document.createElement('canvas');
  canvas.id = 'screen';
  const stats = { mode, desynchronized: null, drawn: 0, drawMs: [], probeReads: 0 };
  let width = 0, height = 0;
  let presented = 0;
  const callbacks = new Map();
  let nextId = 1;
  Object.defineProperty(canvas, 'videoWidth', { get: () => width });
  Object.defineProperty(canvas, 'videoHeight', { get: () => height });
  canvas.requestVideoFrameCallback = (cb) => { const id = nextId++; callbacks.set(id, cb); return id; };
  canvas.cancelVideoFrameCallback = (id) => { callbacks.delete(id); };

  // The display's refresh grid, from requestAnimationFrame: the last frame time and the median interval.
  const grid = { last: 0, interval: 1000 / 60, samples: [] };
  let ticks = 0;
  const tick = (t) => {
    if (grid.last) {
      const d = t - grid.last;
      if (d > 2 && d < 40) { grid.samples.push(d); if (grid.samples.length > 240) grid.samples.shift(); }
      if (grid.samples.length >= 10 && ++ticks % 30 === 0) {
        const s = [...grid.samples].sort((a, b) => a - b);
        grid.interval = s[s.length >> 1];
      }
    }
    grid.last = t;
    requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);
  stats.grid = grid;
  // The refresh after the next one past `t`, as Chrome's own estimate for the video counts.
  const expectedDisplay = (t) => {
    if (!grid.last) return t + 2 * grid.interval;
    const next = grid.last + Math.ceil((t - grid.last) / grid.interval) * grid.interval;
    return next + grid.interval;
  };

  // A frame is on the canvas: tell whoever asked, with times on this page's clock.
  function shown({ timestamp, w, h, drawnAt }) {
    if (w !== width || h !== height) { width = w; height = h; canvas.dispatchEvent(new Event('resize')); }
    presented++;
    const meta = { presentationTime: drawnAt, expectedDisplayTime: expectedDisplay(drawnAt), width: w, height: h,
      mediaTime: timestamp / 1e6, presentedFrames: presented };
    const list = [...callbacks.values()];
    callbacks.clear();
    const now = performance.now();
    for (const cb of list) cb(now, meta);
  }

  if (mode === 'worker') {
    const offscreen = canvas.transferControlToOffscreen();
    const worker = new Worker(new URL('./render-worker.js', import.meta.url), { type: 'module' });
    worker.postMessage({ type: 'init', canvas: offscreen, desync }, [offscreen]);
    const origin = performance.timeOrigin;
    worker.onmessage = wrap((e) => {
      const m = e.data;
      if (m.type === 'shown') {
        stats.drawn++;
        stats.drawMs.push(m.drawnAt - m.decodedAt);
        if (stats.drawMs.length > 600) stats.drawMs.shift();
        onEvent({ type: 'decoded', timestamp: m.timestamp, at: m.decodedAt - origin });
        shown({ timestamp: m.timestamp, w: m.w, h: m.h, drawnAt: m.drawnAt - origin });
      } else if (m.type === 'ready') {
        stats.desynchronized = m.desynchronized;
      } else {
        if (m.type === 'probe') stats.probeReads++;
        onEvent(m);   // 'probe' (a spot checked), 'error' (the worker made a new decoder) or 'queueDrop'
      }
    });
    return {
      element: canvas, stats,
      configure(codec) { worker.postMessage({ type: 'configure', codec }); },
      decode(key, timestamp, bytes) {
        // The WebSocket's frames are views into a larger message; the datagrams' are whole buffers. Pass a whole
        // buffer over without copying where possible.
        const data = bytes.byteOffset === 0 && bytes.byteLength === bytes.buffer.byteLength ? bytes : bytes.slice();
        worker.postMessage({ type: 'chunk', key, timestamp, data }, [data.buffer]);
      },
      setProbe(probe) { worker.postMessage({ type: 'probe', probe }); },
    };
  }

  const ctx = canvas.getContext('2d', { desynchronized: desync, alpha: false });
  stats.desynchronized = !!(ctx.getContextAttributes && ctx.getContextAttributes().desynchronized);
  return {
    element: canvas, stats,
    // Takes ownership of the frame.
    draw(frame) {
      const start = performance.now();
      const w = frame.displayWidth, h = frame.displayHeight;
      if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; }
      ctx.drawImage(frame, 0, 0);
      const timestamp = frame.timestamp;
      frame.close();
      const drawnAt = performance.now();
      stats.drawn++;
      stats.drawMs.push(drawnAt - start);
      if (stats.drawMs.length > 600) stats.drawMs.shift();
      shown({ timestamp, w, h, drawnAt });
    },
  };
}

// The brightest pixel's luma in a box of a decoded frame (VideoFrame.copyTo, which holds up its thread for 3 to 9 ms
// on this PC although it returns a promise). Takes ownership of the frame. Used in probe-worker.js only.
export async function framePeak(frame, { x, y, box }) {
  try {
    const left = Math.max(0, Math.min(frame.displayWidth - box, (x - box / 2) & ~1));
    const top = Math.max(0, Math.min(frame.displayHeight - box, (y - box / 2) & ~1));
    const data = new Uint8Array(box * box * 4);
    await frame.copyTo(data, { rect: { x: left, y: top, width: box, height: box }, format: 'RGBA' });
    let peak = 0;
    for (let i = 0; i < data.length; i += 4) peak = Math.max(peak, 0.299 * data[i] + 0.587 * data[i + 1] + 0.114 * data[i + 2]);
    return peak;
  } finally {
    frame.close();
  }
}
