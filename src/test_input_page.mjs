// Tests for input.js: what the page sends the host for the browser's pointer and key events.
// Run with: node --test src/test_input_page.mjs
//
// input.js is loaded as it is served. The page around it (window, document, the video element) is a stand-in that
// records listeners, and the tests fire events at them the way Chrome does. Two rules of Chrome's matter most:
// - Pointer events: only the first button to go down fires pointerdown and only the last to come up fires pointerup.
//   Any button change in between is a pointermove (and a pointerrawupdate) with `button` set and `buttons` updated.
// - Without pointer capture, a pointerup goes to whatever element is under the pointer at that moment.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

const BTN_LEFT = 0x110, BTN_RIGHT = 0x111, BTN_MIDDLE = 0x112, BTN_SIDE = 0x113, BTN_EXTRA = 0x114;
const KEY_A = 30, KEY_LEFTSHIFT = 42;

function target() {
  const listeners = {};
  return {
    listeners,
    addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
    fire(type, event = {}) {
      const e = { type, prevented: false, preventDefault() { this.prevented = true; }, ...event };
      for (const fn of listeners[type] || []) fn(e);
      return e;
    },
  };
}

globalThis.location = { search: '' };
Object.defineProperty(globalThis, 'navigator', { value: {}, configurable: true, writable: true });
const source = readFileSync(new URL('input.js', import.meta.url), 'utf8');
const { setupInput } = await import('data:text/javascript;base64,' + Buffer.from(source).toString('base64'));

// A page with input set up. `raw` says whether the browser has pointerrawupdate (Chrome does).
function page({ raw = true, search = '' } = {}) {
  const sent = [];
  const window = Object.assign(target(), { heliostat: {} });
  const document = Object.assign(target(), { pointerLockElement: null, fullscreenElement: null, hidden: false,
    activeElement: null, createElement: () => ({}), documentElement: {} });
  const video = Object.assign(target(), { videoWidth: 1920, videoHeight: 1080, captured: [],
    getBoundingClientRect: () => ({ left: 0, top: 0, width: 1920, height: 1080 }),
    focus() { document.activeElement = video; },
    setPointerCapture(id) { video.captured.push(id); } });
  if (raw) video.onpointerrawupdate = null;
  globalThis.window = window;
  globalThis.document = document;
  globalThis.location = { search };
  setupInput({ video, send: (m) => sent.push(m), controls: { append() {} } });
  const pointer = (type, buttons, more = {}) => video.fire(type, { pointerId: 1, buttons, clientX: 100, clientY: 100,
    movementX: 0, movementY: 0, ...more });
  return {
    sent, window, document, video, pointer,
    // A button change while another button is held: Chrome fires both of these, and no pointerdown or pointerup.
    chord(buttons, more) { if (raw) pointer('pointerrawupdate', buttons, more); pointer('pointermove', buttons, more); },
    buttons: () => sent.filter((m) => m.type === 'button').map((m) => [m.button, m.down]),
    keys: () => sent.filter((m) => m.type === 'key').map((m) => [m.code, m.down]),
    key: (type, code) => window.fire(type, { code }),
  };
}

for (const raw of [true, false]) {
  const name = raw ? 'with pointerrawupdate' : 'with pointermove only';

  test(`one button down and up (${name})`, () => {
    const p = page({ raw });
    p.pointer('pointerdown', 1, { button: 0 });
    p.pointer('pointerup', 0, { button: 0 });
    assert.deepEqual(p.buttons(), [[BTN_LEFT, true], [BTN_LEFT, false]]);
  });

  test(`a second button while the first is held reaches the host, and both are released (${name})`, () => {
    // Left down, right down, left up, right up. Chrome: pointerdown, move, move, pointerup(button 2).
    // Going by pointerdown and pointerup alone, the host got left down and right up: left stayed down for good.
    const p = page({ raw });
    p.pointer('pointerdown', 1, { button: 0 });
    p.chord(3, { button: 2 });
    p.chord(2, { button: 0 });
    p.pointer('pointerup', 0, { button: 2 });
    assert.deepEqual(p.buttons(), [[BTN_LEFT, true], [BTN_RIGHT, true], [BTN_LEFT, false], [BTN_RIGHT, false]]);
  });

  test(`moves with a button held do not repeat the press (${name})`, () => {
    const p = page({ raw });
    p.pointer('pointerdown', 1, { button: 0 });
    for (let i = 0; i < 5; i++) p.chord(1, { button: -1, clientX: 100 + i });
    p.pointer('pointerup', 0, { button: 0 });
    assert.deepEqual(p.buttons(), [[BTN_LEFT, true], [BTN_LEFT, false]]);
  });
}

test('each browser button maps to its Linux code', () => {
  const p = page();
  const cases = [[0, 1, BTN_LEFT], [1, 4, BTN_MIDDLE], [2, 2, BTN_RIGHT], [3, 8, BTN_SIDE], [4, 16, BTN_EXTRA]];
  for (const [button, bit, code] of cases) {
    p.sent.length = 0;
    p.pointer('pointerdown', bit, { button });
    p.pointer('pointerup', 0, { button });
    assert.deepEqual(p.buttons(), [[code, true], [code, false]], `button ${button}`);
  }
});

test('buttons the host has no code for are ignored', () => {
  const p = page();
  p.pointer('pointerdown', 32, { button: 5 });         // the eraser end of a pen
  p.pointer('pointerup', 0, { button: 5 });
  assert.deepEqual(p.buttons(), []);
});

test('the pointer is captured on press, so a release off the video still arrives', () => {
  const p = page();
  p.pointer('pointerdown', 1, { button: 0, pointerId: 7 });
  assert.deepEqual(p.video.captured, [7]);
  // With capture the release comes to the video wherever the pointer is, here far outside the picture.
  p.pointer('pointerup', 0, { button: 0, pointerId: 7, clientX: -500, clientY: 5000 });
  assert.deepEqual(p.buttons(), [[BTN_LEFT, true], [BTN_LEFT, false]]);
});

test('a pointer that cannot be captured still works', () => {
  const p = page();
  p.video.setPointerCapture = () => { throw new Error('InvalidStateError'); };
  p.pointer('pointerdown', 1, { button: 0 });
  p.pointer('pointerup', 0, { button: 0 });
  assert.deepEqual(p.buttons(), [[BTN_LEFT, true], [BTN_LEFT, false]]);
});

test('a cancelled pointer releases its buttons', () => {
  const p = page();
  p.pointer('pointerdown', 3, { button: 0 });
  p.video.fire('pointercancel', { pointerId: 1 });
  assert.deepEqual(p.buttons(), [[BTN_LEFT, true], [BTN_RIGHT, true], [BTN_LEFT, false], [BTN_RIGHT, false]]);
});

test('a press that began off the video is not sent when the pointer moves onto it', () => {
  const p = page();
  p.chord(1, { button: -1 });
  assert.deepEqual(p.buttons(), []);
});

test('a release the page never saw is put right by the next press', () => {
  const p = page();
  p.pointer('pointerdown', 1, { button: 0 });
  // The pointerup never came (the browser ate it). Next, the user presses right.
  p.pointer('pointerdown', 2, { button: 2 });
  assert.deepEqual(p.buttons(), [[BTN_LEFT, true], [BTN_LEFT, false], [BTN_RIGHT, true]]);
});

test('a first unlocked click sends its scaled position before the button, without a move', () => {
  for (const [x, y] of [[0, 0], [1279, 0], [640, 360], [0, 719], [1279, 719]]) {
    const p = page();
    p.video.getBoundingClientRect = () => ({ left: 10, top: 20, width: 1280, height: 720 });
    p.pointer('pointerdown', 1, { clientX: x + 10, clientY: y + 20 });
    assert.deepEqual(p.sent, [{ type: 'pointer', x: Math.round(x * 1.5), y: Math.round(y * 1.5) },
      { type: 'button', button: BTN_LEFT, down: true }]);
  }
  const p = page();
  p.document.pointerLockElement = p.video;
  p.pointer('pointerdown', 1);
  assert.deepEqual(p.sent, [{ type: 'button', button: BTN_LEFT, down: true }]);
});

test('a button change arrives after the position it happened at', () => {
  const p = page();
  p.pointer('pointerdown', 1, { button: 0 });
  p.sent.length = 0;
  p.pointer('pointerrawupdate', 3, { button: 2, clientX: 640, clientY: 360 });
  assert.deepEqual(p.sent, [{ type: 'pointer', x: 640, y: 360 }, { type: 'button', button: BTN_RIGHT, down: true }]);
});

test('positions outside the picture are not sent; relative motion is sent while the pointer is locked', () => {
  const p = page();
  p.pointer('pointerrawupdate', 0, { clientX: 5000, clientY: 10 });
  p.pointer('pointerrawupdate', 0, { clientX: -1, clientY: 10 });
  assert.deepEqual(p.sent, []);
  p.pointer('pointerrawupdate', 0, { clientX: 1919, clientY: 1079 });
  assert.deepEqual(p.sent, [{ type: 'pointer', x: 1919, y: 1079 }]);
  p.sent.length = 0;
  p.document.pointerLockElement = p.video;
  p.pointer('pointerrawupdate', 0, { movementX: 3, movementY: -2 });
  p.pointer('pointerrawupdate', 0, { movementX: 0, movementY: 0 });
  assert.deepEqual(p.sent, [{ type: 'move', dx: 3, dy: -2 }]);
});

test('letterboxed video: positions are in stream pixels', () => {
  const p = page();
  p.video.getBoundingClientRect = () => ({ left: 0, top: 0, width: 1000, height: 1000 });   // 16:9 in a square
  p.pointer('pointerrawupdate', 0, { clientX: 500, clientY: 500 });
  assert.deepEqual(p.sent, [{ type: 'pointer', x: 960, y: 540 }]);
  p.pointer('pointerrawupdate', 0, { clientX: 500, clientY: 100 });                          // in the top bar
  p.pointer('pointerdown', 1, { clientX: 500, clientY: 100 });                               // in the top bar
  p.pointer('pointerup', 0);
  assert.equal(p.sent.length, 1);
});

test('wheel: lines and pages become pixels', () => {
  const p = page();
  p.video.fire('wheel', { deltaX: 0, deltaY: 100, deltaMode: 0 });
  p.video.fire('wheel', { deltaX: 1, deltaY: -3, deltaMode: 1 });
  p.video.fire('wheel', { deltaX: 0, deltaY: 1, deltaMode: 2 });
  assert.deepEqual(p.sent, [{ type: 'wheel', dx: 0, dy: 100 }, { type: 'wheel', dx: 16, dy: -48 },
    { type: 'wheel', dx: 0, dy: 400 }]);
});

test('keys go to the host only while the video has focus', () => {
  const p = page();
  assert.equal(p.key('keydown', 'KeyA').prevented, false);
  p.key('keyup', 'KeyA');
  assert.deepEqual(p.keys(), []);
  p.video.focus();
  assert.equal(p.key('keydown', 'KeyA').prevented, true);
  assert.equal(p.key('keyup', 'KeyA').prevented, true);
  assert.deepEqual(p.keys(), [[KEY_A, true], [KEY_A, false]]);
  p.key('keydown', 'NoSuchKey');
  assert.equal(p.keys().length, 2);
});

test('a key held when focus moves to a page button is still released', () => {
  // Shift down on the video, a click on one of the page's own buttons (focus moves, the window does not blur),
  // Shift up. The release was dropped because the video no longer had focus, and the host held Shift.
  const p = page();
  p.video.focus();
  p.key('keydown', 'ShiftLeft');
  p.document.activeElement = {};
  assert.equal(p.key('keyup', 'ShiftLeft').prevented, true);
  assert.deepEqual(p.keys(), [[KEY_LEFTSHIFT, true], [KEY_LEFTSHIFT, false]]);
  p.key('keydown', 'KeyA');                // typing at the page button itself stays in the page
  p.key('keyup', 'KeyA');
  assert.equal(p.keys().length, 2);
});

test('keys go to the host in fullscreen and with the pointer locked, wherever focus is', () => {
  const p = page();
  p.document.fullscreenElement = {};
  p.key('keydown', 'KeyA');
  p.document.fullscreenElement = null;
  p.document.pointerLockElement = p.video;
  p.key('keyup', 'KeyA');
  assert.deepEqual(p.keys(), [[KEY_A, true], [KEY_A, false]]);
});

test('losing focus or being hidden releases everything once, and later events start clean', () => {
  const p = page();
  p.video.focus();
  p.key('keydown', 'KeyA');
  p.pointer('pointerdown', 1, { button: 0 });
  p.sent.length = 0;
  p.window.fire('blur');
  assert.deepEqual(p.sent, [{ type: 'release' }]);
  p.sent.length = 0;
  // The physical releases come after the window lost focus, or not at all. Nothing more is owed to the host.
  p.document.activeElement = {};
  p.key('keyup', 'KeyA');
  p.pointer('pointerup', 0, { button: 0 });
  p.chord(1, { button: -1 });              // a move with the button the host already let go of
  assert.deepEqual(p.sent.filter((m) => m.type !== 'pointer'), []);
  p.document.hidden = true;
  p.document.fire('visibilitychange');
  assert.deepEqual(p.sent.filter((m) => m.type !== 'pointer'), [{ type: 'release' }]);
  p.document.hidden = false;
  p.document.fire('visibilitychange');
  assert.equal(p.sent.filter((m) => m.type === 'release').length, 1);
});

test('?keys=0 and ?wheel=0 leave those off', () => {
  const p = page({ search: '?keys=0&wheel=0' });
  p.video.focus();
  p.key('keydown', 'KeyA');
  p.video.fire('wheel', { deltaX: 0, deltaY: 100, deltaMode: 0 });
  assert.deepEqual(p.sent, []);
});

// ---------------------------------------------------------------- the input delay test

test('the input delay test puts its two spots inside the stream, whatever its size', async () => {
  // The spots were fixed at 500,700 and 1400,700: right for 1920x1080, and the second one off the picture of a
  // 1280x720 stream, where every trial was missed.
  const { setupLatencyTest } = await import('data:text/javascript;base64,' + Buffer.from(source).toString('base64'));
  const realTimeout = globalThis.setTimeout;
  globalThis.setTimeout = (fn) => realTimeout(fn, 0);          // the test's waits, not needed here
  try {
    for (const [vw, vh, a, b] of [[1280, 720, [333, 467], [933, 467]], [1920, 1080, [500, 700], [1400, 700]],
      [2560, 1440, [667, 933], [1867, 933]]]) {
      const read = [];
      globalThis.OffscreenCanvas = class {
        getContext() {
          return { drawImage: (_video, ...rect) => read.push(rect.slice(0, 4)),
            getImageData: () => ({ data: new Uint8ClampedArray(24 * 24 * 4).fill(255) }) };   // the cursor is there
        }
      };
      globalThis.window = { heliostat: {} };
      globalThis.document = { createElement: () => ({}) };
      const hooks = {}, sent = [];
      const send = (m) => {
        sent.push(m);
        if (m.probe) hooks.onPresented({ presentationTime: performance.now() + 1, expectedDisplayTime: performance.now() + 9 });
      };
      setupLatencyTest({ video: { videoWidth: vw, videoHeight: vh }, send, controls: { append() {} }, hooks });
      const result = await globalThis.window.heliostat.measureInputDelay(2);
      assert.deepEqual(sent.map((m) => [m.x, m.y]), [a, b, a, b], `${vw}x${vh}`);
      assert.ok(sent.every((m) => m.x >= 12 && m.y >= 12 && m.x < vw - 12 && m.y < vh - 12));
      assert.deepEqual(read, [[b[0] - 12, b[1] - 12, 24, 24], [b[0] - 12, b[1] - 12, 24, 24]]);   // where it looks
      assert.equal(result.summary.missed, 0);
    }
  } finally {
    globalThis.setTimeout = realTimeout;
  }
});
