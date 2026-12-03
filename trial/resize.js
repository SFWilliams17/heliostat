// Heliostat trial: the remote screen follows this window's size, so the picture is shown pixel for pixel (resize.py).
//
// The page tells the host the size of its video area in device pixels (CSS pixels times devicePixelRatio, exact from
// a ResizeObserver) when it connects and once the window has stopped changing size for DEBOUNCE_MS, which covers
// entering and leaving fullscreen and a change of zoom. The host sets its screen to that size (rounded down to even
// numbers, within its limits) and answers {type:'screen', width, height, yours}.
//
// Layout: when the picture fits the window and is the size this window asked for (or within 2 pixels of the window),
// the video element is given exactly the picture's size in device pixels at a whole device pixel, so nothing is
// scaled. Otherwise (another viewer's window is in force, the host does not follow, or the screen is at its limit)
// the picture is scaled to fit, as before. ?resize=0 leaves the screen's size alone; the layout rule still applies.
//
// window.heliostat.resize has the state and, for each change, how long from the window's last change to the first
// frame of the new size on screen.
const DEBOUNCE_MS = 400;

export function setupResize({ video, send, params }) {
  const on = params.get('resize') !== '0';
  const stats = {
    state: on ? 'waiting for the host' : 'off (?resize=0)', area: null, asked: null, screen: null, yours: false,
    exact: false, changes: [],
  };
  let timer = null;
  let lastChange = 0;
  let pending = null;   // the change under way: { asked, changedAt, sentAt, expect: the size the host set }
  let shownSize = null, shownSizeAt = 0;   // the size of the frames on screen, and since when

  // The area's size in device pixels. devicePixelContentBoxSize is exact; the fallback rounds.
  const area = { w: Math.round(innerWidth * devicePixelRatio), h: Math.round(innerHeight * devicePixelRatio) };
  const observer = new ResizeObserver((entries) => {
    const entry = entries[entries.length - 1];
    const box = entry.devicePixelContentBoxSize && entry.devicePixelContentBoxSize[0];
    const w = box ? box.inlineSize : Math.round(entry.contentRect.width * devicePixelRatio);
    const h = box ? box.blockSize : Math.round(entry.contentRect.height * devicePixelRatio);
    if (w === area.w && h === area.h && stats.area) return;
    area.w = w; area.h = h;
    stats.area = [w, h];
    lastChange = performance.now();
    layout();
    if (!on) return;
    clearTimeout(timer);
    timer = setTimeout(report, DEBOUNCE_MS);
  });
  try { observer.observe(document.documentElement, { box: 'device-pixel-content-box' }); }
  catch { observer.observe(document.documentElement); }

  function report() {
    timer = null;
    if (!on || !area.w || !area.h) return;
    pending = { asked: [area.w, area.h], changedAt: lastChange || performance.now(), sentAt: performance.now() };
    stats.asked = pending.asked;
    send({ type: 'size', width: area.w, height: area.h });
  }

  function layout() {
    const W = video.videoWidth, H = video.videoHeight, dpr = devicePixelRatio;
    const fits = W && H && W <= area.w && H <= area.h;
    const exact = fits && (stats.yours || (area.w - W <= 2 && area.h - H <= 2));
    stats.exact = !!exact;
    if (!exact) {   // the stylesheet's rule: fill the window, scaled to fit
      video.style.cssText = '';
      return;
    }
    // Whole device pixels for the position, the picture's own size for the box: one picture pixel per screen pixel.
    const left = Math.floor((area.w - W) / 2), top = Math.floor((area.h - H) / 2);
    video.style.cssText = `position: fixed; left: ${left / dpr}px; top: ${top / dpr}px; ` +
      `width: ${W / dpr}px; height: ${H / dpr}px; object-fit: fill;`;
  }
  video.addEventListener('resize', layout);   // the stream's size changed

  // A change ends with the first frame of the size the host set on screen (the host rounds to even numbers and
  // keeps within its limits, so that may differ from what was asked).
  function finish() {
    if (!pending || !pending.expect || !shownSize) return;
    if (shownSize[0] !== pending.expect[0] || shownSize[1] !== pending.expect[1]) return;
    const unchanged = shownSizeAt < pending.sentAt;   // the screen had that size already
    const at = unchanged ? pending.answeredAt : shownSizeAt;
    stats.changes.push({ asked: pending.asked, screen: pending.expect, unchanged,
      waitedMs: Math.round(pending.sentAt - pending.changedAt), hostMs: +(at - pending.sentAt).toFixed(1),
      toShownMs: +(at - pending.changedAt).toFixed(1), exact: stats.exact });
    if (stats.changes.length > 200) stats.changes.shift();
    pending = null;
  }
  function onFrame(now, meta) {
    if (!shownSize || meta.width !== shownSize[0] || meta.height !== shownSize[1]) {
      shownSize = [meta.width, meta.height];
      shownSizeAt = meta.expectedDisplayTime || now;
      if (video.videoWidth !== meta.width || video.videoHeight !== meta.height) layout();
      finish();
    }
    video.requestVideoFrameCallback(onFrame);
  }
  video.requestVideoFrameCallback(onFrame);

  return {
    stats,
    // A new connection: say the size at once, no waiting.
    connected() { if (on) { clearTimeout(timer); report(); } },
    onMessage(m) {
      stats.screen = [m.width, m.height];
      stats.yours = !!m.yours;
      stats.state = m.yours ? 'follows this window' : "follows another viewer's window";
      if (pending && m.yours && !pending.expect) { pending.expect = [m.width, m.height]; pending.answeredAt = performance.now(); }
      layout();
      finish();
    },
  };
}
