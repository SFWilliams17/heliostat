// Heliostat: send mouse and keyboard from the page to the host, and measure input-to-display delay.
//
// Messages are JSON over the same WebSocket as the video:
//   {type:'pointer', x, y}          absolute position in stream pixels (pointer not locked)
//   {type:'move', dx, dy}           relative motion (pointer locked)
//   {type:'button', button, down}   Linux button code (BTN_LEFT = 0x110 ...)
//   {type:'wheel', dx, dy}          pixels, positive dy scrolls down
//   {type:'key', code, down}        Linux evdev key code
//   {type:'release'}                let go of everything (page lost focus)

// KeyboardEvent.code to Linux evdev key code. Covers a full-size US keyboard.
const EVDEV = {
  Escape: 1, Digit1: 2, Digit2: 3, Digit3: 4, Digit4: 5, Digit5: 6, Digit6: 7, Digit7: 8, Digit8: 9, Digit9: 10,
  Digit0: 11, Minus: 12, Equal: 13, Backspace: 14, Tab: 15, KeyQ: 16, KeyW: 17, KeyE: 18, KeyR: 19, KeyT: 20,
  KeyY: 21, KeyU: 22, KeyI: 23, KeyO: 24, KeyP: 25, BracketLeft: 26, BracketRight: 27, Enter: 28, ControlLeft: 29,
  KeyA: 30, KeyS: 31, KeyD: 32, KeyF: 33, KeyG: 34, KeyH: 35, KeyJ: 36, KeyK: 37, KeyL: 38, Semicolon: 39,
  Quote: 40, Backquote: 41, ShiftLeft: 42, Backslash: 43, KeyZ: 44, KeyX: 45, KeyC: 46, KeyV: 47, KeyB: 48,
  KeyN: 49, KeyM: 50, Comma: 51, Period: 52, Slash: 53, ShiftRight: 54, NumpadMultiply: 55, AltLeft: 56,
  Space: 57, CapsLock: 58, F1: 59, F2: 60, F3: 61, F4: 62, F5: 63, F6: 64, F7: 65, F8: 66, F9: 67, F10: 68,
  NumLock: 69, ScrollLock: 70, Numpad7: 71, Numpad8: 72, Numpad9: 73, NumpadSubtract: 74, Numpad4: 75,
  Numpad5: 76, Numpad6: 77, NumpadAdd: 78, Numpad1: 79, Numpad2: 80, Numpad3: 81, Numpad0: 82, NumpadDecimal: 83,
  IntlBackslash: 86, F11: 87, F12: 88, NumpadEnter: 96, ControlRight: 97, NumpadDivide: 98, PrintScreen: 99,
  AltRight: 100, Home: 102, ArrowUp: 103, PageUp: 104, ArrowLeft: 105, ArrowRight: 106, End: 107, ArrowDown: 108,
  PageDown: 109, Insert: 110, Delete: 111, Pause: 119, MetaLeft: 125, MetaRight: 126, ContextMenu: 127,
};
// Linux button codes in the order of PointerEvent.buttons' bits: 1 left, 2 right, 4 middle, 8 back, 16 forward.
const BUTTONS = [0x110, 0x111, 0x112, 0x113, 0x114];

export function setupInput({ video, send, controls }) {
  // Test switches: ?raw=0 uses pointermove instead of pointerrawupdate, ?wheel=0 leaves the wheel off,
  // ?keys=0 leaves the keyboard off.
  const flags = new URLSearchParams(location.search);
  const locked = () => document.pointerLockElement === video;

  // Browser pixels over the video to stream pixels, allowing for object-fit: contain letterboxing.
  function toStream(clientX, clientY) {
    const rect = video.getBoundingClientRect();
    const vw = video.videoWidth || 1920, vh = video.videoHeight || 1080;
    const scale = Math.min(rect.width / vw, rect.height / vh);
    const left = rect.left + (rect.width - vw * scale) / 2;
    const top = rect.top + (rect.height - vh * scale) / 2;
    return { x: Math.round((clientX - left) / scale), y: Math.round((clientY - top) / scale), vw, vh };
  }

  // The buttons the host has been told are down, as PointerEvent.buttons bits. Every pointer event carries the whole
  // set, and the host is sent what changed. Going by pointerdown and pointerup alone missed a button pressed or let
  // go while another was held (the browser reports those as moves), which left the first button down on the host.
  let held = 0;
  const syncButtons = (buttons) => {
    for (let bit = 0; bit < BUTTONS.length; bit++) {
      const flag = 1 << bit;
      if ((buttons ^ held) & flag) send({ type: 'button', button: BUTTONS[bit], down: (buttons & flag) !== 0 });
    }
    held = buttons & ((1 << BUTTONS.length) - 1);
  };

  // pointerrawupdate fires as soon as the OS reports motion, before the next animation frame.
  const moveEvent = flags.get('raw') !== '0' && 'onpointerrawupdate' in video ? 'pointerrawupdate' : 'pointermove';
  function sendPosition(e) {
    const p = toStream(e.clientX, e.clientY);
    if (!(p.x >= 0 && p.y >= 0 && p.x < p.vw && p.y < p.vh)) return false;
    send({ type: 'pointer', x: p.x, y: p.y });
    return true;
  }
  video.addEventListener(moveEvent, (e) => {
    if (locked()) {
      if (e.movementX || e.movementY) send({ type: 'move', dx: e.movementX, dy: e.movementY });
    } else sendPosition(e);
    if (held) syncButtons(e.buttons);   // after the position, so the button change lands where the pointer is
  });
  if (moveEvent !== 'pointermove') video.addEventListener('pointermove', (e) => { if (held) syncButtons(e.buttons); });
  video.addEventListener('pointerdown', (e) => {
    video.focus();
    // A click need not be preceded by motion. Ignore a press in the letterbox rather than click the old position.
    if (!locked() && !sendPosition(e)) return;
    // Keep this pointer's events coming here while a button is down, so a drag that ends off the video (over the
    // page's own buttons, or outside the window) still delivers its release.
    try { video.setPointerCapture(e.pointerId); } catch { /* not a pointer that can be captured */ }
    syncButtons(e.buttons);
    e.preventDefault();
  });
  video.addEventListener('pointerup', (e) => {
    syncButtons(e.buttons);
    e.preventDefault();
  });
  video.addEventListener('pointercancel', () => syncButtons(0));
  video.addEventListener('contextmenu', (e) => e.preventDefault());
  if (flags.get('wheel') !== '0') video.addEventListener('wheel', (e) => {
    const unit = e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? 400 : 1;
    send({ type: 'wheel', dx: e.deltaX * unit, dy: e.deltaY * unit });
    e.preventDefault();
  }, { passive: false });

  // Keys go to the host while the video has focus. Without Keyboard Lock the browser keeps some shortcuts
  // (Ctrl+W, Alt+Tab); in fullscreen with the lock, those reach the host too.
  video.tabIndex = 0;
  const keysDown = new Set();   // keys the host has been told are down
  const onKey = (down) => (e) => {
    const code = EVDEV[e.code];
    if (code === undefined) return;
    const ours = document.activeElement === video || locked() || document.fullscreenElement;
    // A key that went down here is let go here even if focus has since moved to one of the page's own buttons: the
    // host would otherwise hold it (and repeat it) until the window lost focus.
    if (!ours && (down || !keysDown.has(code))) return;
    if (down) keysDown.add(code); else keysDown.delete(code);
    send({ type: 'key', code, down });
    e.preventDefault();
  };
  if (flags.get('keys') !== '0') {
    window.addEventListener('keydown', onKey(true));
    window.addEventListener('keyup', onKey(false));
  }
  const releaseAll = () => {
    held = 0;
    keysDown.clear();
    send({ type: 'release' });
  };
  window.addEventListener('blur', releaseAll);
  document.addEventListener('visibilitychange', () => { if (document.hidden) releaseAll(); });

  // Controls: fullscreen with Keyboard Lock, and Pointer Lock with raw (unaccelerated) motion.
  const fullscreen = document.createElement('button');
  fullscreen.textContent = 'Fullscreen + keyboard lock';
  // keyboard.lock() can fail while fullscreen succeeds, and leaving fullscreen releases it, so the report is
  // whether the lock call succeeded and fullscreen still holds.
  let keyboardLock = false;
  fullscreen.onclick = async () => {
    await document.documentElement.requestFullscreen();
    keyboardLock = false;
    if (navigator.keyboard && navigator.keyboard.lock) {
      try { await navigator.keyboard.lock(); keyboardLock = true; } catch { /* refused: fullscreen only */ }
    }
    video.focus();
  };
  const mouse = document.createElement('button');
  mouse.textContent = 'Lock mouse (raw)';
  mouse.onclick = async () => {
    try { await video.requestPointerLock({ unadjustedMovement: true }); }
    catch { await video.requestPointerLock(); } // platforms without raw motion
  };
  controls.append(fullscreen, mouse);
  window.heliostat.input = { get pointerLocked() { return locked(); },
    get keyboardLocked() { return keyboardLock && !!document.fullscreenElement; } };
}

// Input-to-display test. Moves the host pointer between two empty spots on the screen and watches the video element
// for the cursor to appear at the second spot. On every frame the element is about to show, a 24x24 patch is read
// back from it, so the test sees exactly what reaches the screen and holds no decoded frames (holding them would
// delay the stream it is measuring). Times are all taken in this page; no clock sync needed.
//   input -> presented: from sending the move to the browser handing that frame to the compositor
//   input -> display:   to the time the browser expects that frame on screen
export function setupLatencyTest({ video, send, controls, hooks }) {
  // The two spots, set when a test starts from the stream's size then (500,700 and 1400,700 at 1920x1080). Fixed at
  // those numbers, the second spot was off the picture of a 1280x720 stream and every trial was missed.
  let A = { x: 500, y: 700 }, B = { x: 1400, y: 700 };
  const BOX = 24;
  const canvas = new OffscreenCanvas(BOX, BOX);
  const ctx = canvas.getContext('2d', { willReadFrequently: true });
  let trial = null;
  const results = [];

  hooks.onPresented = (meta) => {
    if (!trial || trial.found || meta.presentationTime < trial.sentAt) return;
    ctx.drawImage(video, B.x - BOX / 2, B.y - BOX / 2, BOX, BOX, 0, 0, BOX, BOX);
    const data = ctx.getImageData(0, 0, BOX, BOX).data;
    let peak = 0;
    for (let i = 0; i < data.length; i += 4) peak = Math.max(peak, 0.299 * data[i] + 0.587 * data[i + 1] + 0.114 * data[i + 2]);
    if (peak > 150) {
      trial.found = true;
      trial.presentedMs = meta.presentationTime - trial.sentAt;
      trial.displayMs = meta.expectedDisplayTime - trial.sentAt;
    }
  };

  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  async function run(count = 30) {
    results.length = 0;
    const vw = video.videoWidth || 1920, vh = video.videoHeight || 1080;
    A = { x: Math.round(vw * 500 / 1920), y: Math.round(vh * 700 / 1080) };
    B = { x: Math.round(vw * 1400 / 1920), y: Math.round(vh * 700 / 1080) };
    window.heliostat.hostProbes = [];
    window.heliostat.latency = { running: true, results };
    for (let i = 0; i < count; i++) {
      send({ type: 'pointer', x: A.x, y: A.y });
      await sleep(300 + Math.random() * 100); // random phase against the 60 Hz frame clock
      trial = { sentAt: performance.now(), found: false };
      send({ type: 'pointer', x: B.x, y: B.y, probe: true });
      const started = performance.now();
      while (!trial.found && performance.now() - started < 1000) await sleep(5);
      const t = trial;
      trial = null;
      results.push(t.found ? { presentedMs: +t.presentedMs.toFixed(2), displayMs: +t.displayMs.toFixed(2) } : { missed: true });
    }
    await sleep(1500); // the host reports its side once a second
    window.heliostat.latency = { running: false, results, summary: summarize(results) };
    return window.heliostat.latency;
  }

  function summarize(rows) {
    const pick = (key, from = rows) => {
      const v = from.map((r) => r[key]).filter((x) => Number.isFinite(x)).sort((a, b) => a - b);
      if (!v.length) return null;
      const q = (p) => v[Math.min(v.length - 1, Math.floor(v.length * p))];
      return { n: v.length, min: v[0], p50: q(0.5), p95: q(0.95), max: v[v.length - 1],
        avg: +(v.reduce((a, b) => a + b, 0) / v.length).toFixed(2) };
    };
    const host = window.heliostat.hostProbes || [];
    return { trials: rows.length, missed: rows.filter((r) => r.missed).length,
      inputToPresented: pick('presentedMs'), inputToDisplay: pick('displayMs'),
      hostInjectToCapture: pick.call(null, 'injectToCaptureMs', host), hostHandle: pick.call(null, 'handleMs', host) };
  }

  const button = document.createElement('button');
  button.textContent = 'Measure input delay';
  button.onclick = () => run();
  controls.append(button);
  window.heliostat.measureInputDelay = run;
}
