// Tests for clipboard.js, the page's side of the clipboard, with a stand-in for the browser.
//
//   node trial/test_clipboard_page.mjs
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { setTimeout as sleep } from 'node:timers/promises';

// Loaded from its text, so it runs as a module whatever Node makes of a .js file.
const source = readFileSync(new URL('./clipboard.js', import.meta.url), 'utf8');
const { createClipboard } = await import('data:text/javascript,' + encodeURIComponent(source));

// A PC (its clipboard, whether the page has focus, Chrome's permission) and a host that confirms what it is sent.
function setup({ permission = 'granted', max = 100, hostAnswers = true } = {}) {
  const pc = { text: '', focus: true, permission, reads: 0, writes: [], onFocus: null, asking: null };
  const sent = [];        // clipboard messages to the host
  const input = [];       // input messages that got through the gate
  const env = {
    readText: () => {
      pc.reads++;
      if (!pc.focus) return Promise.reject(new Error('not focused'));
      if (pc.permission === 'denied') return Promise.reject(new Error('denied'));
      if (pc.permission === 'prompt') return new Promise((allow, block) => { pc.asking = { allow, block }; });
      return Promise.resolve(pc.text);
    },
    writeText: (text) => {
      if (!pc.focus) return Promise.reject(new Error('not focused'));
      pc.text = text; pc.writes.push(text); return Promise.resolve();
    },
    hasFocus: () => pc.focus,
    now: () => performance.now(),
    permission: async () => pc.permission,
    onFocus: (run) => { pc.onFocus = run; },
    onPermissionChange: () => {},
  };
  let clip = null;
  const host = { answers: hostAnswers };
  const send = (message) => {
    if (message.clock !== undefined) return;
    sent.push(message);
    if (host.answers) setTimeout(() => clip.onMessage({ type: 'clipboard', ack: message.id, at: 0 }), 5);
  };
  clip = createClipboard({ send, env });
  const key = clip.gate((message) => input.push(message));
  const hello = async () => { clip.onMessage({ type: 'clipboard', hello: true, max, available: true }); await sleep(20); };
  const focus = async (on = true) => { pc.focus = on; if (on) pc.onFocus(); await sleep(20); };
  const fromHost = async (text) => { clip.onMessage({ type: 'clipboard', text, at: 0, readMs: 1 }); await sleep(20); };
  return { pc, sent, input, clip, key, hello, focus, fromHost, host };
}
const texts = (sent) => sent.map((m) => m.text);

test('nothing is read before the host offers the clipboard', async () => {
  const t = setup();
  t.pc.text = 'secret';
  await t.focus();
  assert.equal(t.pc.reads, 0);
  assert.deepEqual(t.sent, []);
});

test('a copy on this PC is sent once, when the page gets focus', async () => {
  const t = setup();
  t.pc.text = 'first';
  await t.hello();
  await t.focus();
  await t.focus();
  assert.deepEqual(texts(t.sent), ['first']);
  t.pc.text = 'second ✓ 日本';
  await t.focus();
  assert.deepEqual(texts(t.sent), ['first', 'second ✓ 日本']);
  assert.equal(t.clip.stats.toHost, 2);
});

test('a copy on the host is written here and not sent back', async () => {
  const t = setup();
  await t.hello();
  await t.fromHost('from the host');
  assert.deepEqual(t.pc.writes, ['from the host']);
  await t.focus();
  await t.focus();
  assert.deepEqual(t.sent, []);
  assert.equal(t.clip.stats.fromHost, 1);
});

test('Windows line ends do not make a host copy look new', async () => {
  const t = setup();
  await t.hello();
  await t.fromHost('a\nb');
  t.pc.text = 'a\r\nb';     // as a Windows program would hand it back
  await t.focus();
  assert.deepEqual(t.sent, []);
});

test('a host copy that arrives without focus is written when focus returns', async () => {
  const t = setup();
  t.pc.text = 'old';
  await t.hello();
  await t.focus(false);
  await t.fromHost('copied on the host');
  assert.deepEqual(t.pc.writes, []);
  await t.focus();
  assert.deepEqual(t.pc.writes, ['copied on the host']);
  assert.deepEqual(texts(t.sent), ['old']);
});

test('if this PC copied something meanwhile, that wins over a waiting host copy', async () => {
  const t = setup();
  t.pc.text = 'old';
  await t.hello();
  await t.focus(false);
  await t.fromHost('copied on the host');
  t.pc.text = 'copied on the PC since';
  await t.focus();
  assert.deepEqual(t.pc.writes, []);
  assert.deepEqual(texts(t.sent), ['old', 'copied on the PC since']);
});

test('a copy over the limit is not sent', async () => {
  const t = setup({ max: 10 });
  t.pc.text = '日本語日';       // 12 bytes
  await t.hello();
  assert.deepEqual(t.sent, []);
  assert.match(t.clip.stats.state, /too big/);
  t.pc.text = '日本語x';        // 10 bytes
  await t.focus();
  assert.deepEqual(texts(t.sent), ['日本語x']);
});

test('an empty clipboard, or one holding a picture, sends nothing', async () => {
  const t = setup();
  await t.hello();
  await t.focus();
  assert.deepEqual(t.sent, []);
});

test('after a reconnect this PC\'s clipboard is sent again', async () => {
  const t = setup();
  t.pc.text = 'kept';
  await t.hello();
  await t.hello();
  assert.deepEqual(texts(t.sent), ['kept', 'kept']);
});

test('without permission: asked once, says so, host copies still arrive', async () => {
  const t = setup({ permission: 'prompt' });
  t.pc.text = 'private';
  await t.hello();
  await t.focus();
  assert.equal(t.pc.reads, 1);            // Chrome's question, put once
  assert.match(t.clip.stats.state, /Allow clipboard/);
  await t.fromHost('from the host');      // not stuck behind the unanswered question
  assert.deepEqual(t.pc.writes, ['from the host']);
  assert.deepEqual(t.sent, []);
  t.pc.permission = 'granted';
  t.pc.text = 'now allowed';
  t.pc.asking.allow('ignored');
  await sleep(20);
  assert.deepEqual(texts(t.sent), ['now allowed']);
  assert.match(t.clip.stats.state, /^on/);
});

test('blocked: never read, says how to allow it', async () => {
  const t = setup({ permission: 'denied' });
  await t.hello();
  await t.focus();
  assert.equal(t.pc.reads, 0);
  assert.match(t.clip.stats.state, /blocked/);
});

test('a paste key waits until the host has the clipboard', async () => {
  const t = setup();
  await t.hello();
  t.pc.text = 'paste me';
  t.pc.onFocus();                                    // read starts; nothing confirmed yet
  t.key({ type: 'key', code: 29, down: true });      // Ctrl
  t.key({ type: 'key', code: 47, down: true });      // V
  t.key({ type: 'key', code: 47, down: false });
  t.key({ type: 'pointer', x: 1, y: 1 });
  assert.deepEqual(t.input.map((m) => m.code), [29]);
  await sleep(40);                                   // read, send, the host's confirmation
  assert.deepEqual(texts(t.sent), ['paste me']);
  assert.deepEqual(t.input.map((m) => [m.type, m.code, m.down]),
    [['key', 29, true], ['key', 47, true], ['key', 47, false], ['pointer', undefined, undefined]]);
  assert.equal(t.clip.stats.heldKeys, 1);
});

test('pressing paste reads the clipboard even without a focus change', async () => {
  const t = setup();
  await t.hello();
  t.pc.text = 'changed while the page had focus';
  t.key({ type: 'key', code: 42, down: true });      // Shift
  t.key({ type: 'key', code: 110, down: true });     // Insert
  assert.equal(t.input.length, 1);
  await sleep(40);
  assert.deepEqual(texts(t.sent), ['changed while the page had focus']);
  assert.equal(t.input.length, 2);
});

test('a plain v is not held, and a paste key is let go if the host never answers', async () => {
  const t = setup({ hostAnswers: false });
  await t.hello();
  t.key({ type: 'key', code: 47, down: true });
  assert.equal(t.input.length, 1);
  t.key({ type: 'key', code: 47, down: false });
  t.pc.text = 'never confirmed';
  t.key({ type: 'key', code: 29, down: true });
  t.key({ type: 'key', code: 47, down: true });
  assert.equal(t.input.length, 3);
  await sleep(650);
  assert.equal(t.input.length, 4);
});
