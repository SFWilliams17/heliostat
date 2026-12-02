// Heliostat trial: text clipboard between this PC and the remote desktop, both ways. The host's side is
// clipboard.py, which lists the messages (JSON over the signed-in WebSocket, type 'clipboard').
//
// Chrome lets a page read the clipboard only while the page has focus and only after the user allows it, and
// gives no reliable event when the clipboard changes. So this PC's clipboard is read:
//   - when the page gets focus (the usual case: copy in another program, switch to this tab, paste), and
//   - when the paste keys are pressed (Ctrl+V, Shift+Insert), in case it changed without a focus change.
// The paste key itself is held back until the host confirms it has the new text (at most HOLD_MS), so a paste
// right after switching windows never pastes the previous clipboard, however slow the link.
//
// A copy on the remote desktop is written to this PC's clipboard as it arrives. Chrome allows that only while the
// page has focus; otherwise it is kept and written when focus returns, unless this PC copied something meanwhile.
//
// No echo: text written here from the host equals what the next read finds, so it is not sent back; the host
// does the same with a marker on its side.

const HOLD_MS = 500;          // the longest a paste key waits for the clipboard to reach the host
const KEY_V = 47, KEY_INSERT = 110, KEY_CTRL = [29, 97], KEY_SHIFT = [42, 54];   // Linux key codes, as input.js sends
const normal = (text) => text.replace(/\r\n/g, '\n');
const utf8Length = (text) => new TextEncoder().encode(text).length;
const megabytes = (bytes) => `${(bytes / 1048576).toFixed(1)} MB`;

// `env` is the browser, replaceable in tests: readText, writeText, hasFocus, permission (async, 'granted' /
// 'prompt' / 'denied'), now.
export function createClipboard({ send, controls = null, env = browserEnv() }) {
  const stats = { state: 'off (the host has not offered it)', permission: 'unknown', hostAvailable: false, hostError: null, max: 0,
    toHost: 0, fromHost: 0, heldKeys: 0, lastToHost: null, lastFromHost: null, clock: null, log: [] };
  let hostOn = false;
  let pcText = null;      // what this PC's clipboard held when last read or written; null: not known
  let pending = null;     // a host copy that could not be written here yet: { text, meta }
  let asked = false;      // Chrome's permission question has been put once without a click
  let note = '';          // the last thing that went wrong, for the meter
  let nextId = 1;
  const unacked = new Map();   // id -> timings of a copy the host has not confirmed
  let reads = 0;               // reads of this PC's clipboard in progress
  let onIdle = null;           // set by gate(): release held keys
  const busy = () => reads > 0 || unacked.size > 0;
  const idle = () => { if (!busy() && onIdle) onIdle(); };
  const record = (entry) => { stats.log.push(entry); if (stats.log.length > 200) stats.log.shift(); };

  // One clipboard operation at a time: a read that finishes after a write would look like a new copy on this PC.
  let chain = Promise.resolve();
  const inTurn = (work) => { const next = chain.then(work, work); chain = next.catch(() => {}); return next; };

  function describe() {
    if (!hostOn) stats.state = 'off (the host has not offered it)';
    else if (!stats.hostAvailable) stats.state = 'unavailable on the host' + (stats.hostError ? `: ${stats.hostError}` : '');
    else if (stats.permission === 'denied') stats.state = 'copying from the remote desktop works. Pasting from this PC is blocked: ' +
      'click the icon left of the address, allow Clipboard, and reload';
    else if (stats.permission !== 'granted') stats.state = 'copying from the remote desktop works. To paste from this PC, ' +
      'click "Allow clipboard" and answer Chrome\'s question';
    else stats.state = `on  to host ${stats.toHost}  from host ${stats.fromHost}` + (note ? `  (${note})` : '');
    if (button) button.hidden = !(hostOn && stats.hostAvailable && stats.permission === 'prompt');
  }

  async function checkPermission() {
    const before = stats.permission;
    try { stats.permission = await env.permission(); } catch { stats.permission = 'unknown'; }
    describe();
    return before !== stats.permission;
  }

  // A first read makes Chrome put its permission question. It can stay unanswered for as long as the user likes,
  // so it runs beside the queue of clipboard work, and its text is not used: once allowed, sync() reads again.
  function ask() {
    asked = true;
    env.readText().then(() => { stats.permission = 'granted'; describe(); sync(); }, () => checkPermission());
  }

  // Read this PC's clipboard and send it to the host if it changed. `click`: from the Allow button, so Chrome's
  // question may be put again.
  function sync(click = false) {
    if (!hostOn || !stats.hostAvailable || !env.hasFocus()) return Promise.resolve();
    if (stats.permission !== 'granted') {
      if (stats.permission !== 'denied' && (!asked || click)) ask();
      // Without the permission this PC's clipboard cannot be compared; a waiting host copy is simply written.
      return inTurn(() => (pending ? write(pending) : null));
    }
    reads++;
    return inTurn(async () => {
      const started = env.now();
      let text;
      try { text = normal(await env.readText()); }
      catch { await checkPermission(); return; }
      const readMs = env.now() - started;
      if (text === pcText) { if (pending) await write(pending); return; }
      const fromHost = pending && text === pending.text;   // this PC already holds what the host copied
      pcText = text;
      pending = null;
      if (fromHost || text === '') return;                  // '' is an empty clipboard, or a picture or file
      const bytes = utf8Length(text);
      if (bytes > stats.max) {
        note = `the copy on this PC is too big to send: ${megabytes(bytes)}, the limit is ${megabytes(stats.max)}`;
        record({ dir: 'toHost', bytes, error: 'toobig' });
        describe();
        return;
      }
      const id = nextId++;
      unacked.set(id, { started, readMs, bytes, sent: env.now() });
      send({ type: 'clipboard', id, text });
    }).catch(() => {}).finally(() => { reads--; idle(); });
  }

  async function write(copy) {
    if (!env.hasFocus()) { pending = copy; return; }
    const started = env.now();
    try { await env.writeText(copy.text); }
    catch (error) { pending = copy; note = `could not write this PC's clipboard: ${error.message || error}`; describe(); return; }
    const done = env.now();
    pending = null;
    pcText = copy.text;
    stats.fromHost++;
    const m = copy.meta;
    // Times on the host's clock are turned into this page's with the offset from syncClock().
    const offset = stats.clock ? stats.clock.offsetMs : null;
    stats.lastFromHost = { bytes: m.bytes, hostReadMs: m.readMs, writeMs: +(done - started).toFixed(2),
      waitedForFocusMs: +(started - m.arrived).toFixed(2),
      hostToPageMs: offset === null ? null : +(m.arrived + offset - m.at).toFixed(2),
      totalMs: offset === null ? null : +(done + offset - m.at).toFixed(2), hostAt: m.at };
    record({ dir: 'fromHost', ...stats.lastFromHost });
    note = '';
    describe();
  }

  function onMessage(data) {
    const arrived = env.now();
    if (data.hello) {
      // A new connection, or the host's clipboard came or went. Anything unconfirmed may be lost, and a restarted
      // host has forgotten what it held, so send this PC's clipboard again; the host ignores it if it is the same.
      hostOn = true;
      stats.max = data.max;
      stats.hostAvailable = !!data.available;
      stats.hostError = data.error || null;
      unacked.clear();
      pcText = null;
      describe();
      idle();
      checkPermission().then(() => sync());
      if (!stats.clock) syncClock(5);
    } else if (typeof data.text === 'string') {
      const copy = { text: normal(data.text), meta: { at: data.at, readMs: data.readMs, arrived, bytes: utf8Length(data.text) } };
      inTurn(() => write(copy));
    } else if (data.toobig !== undefined) {
      note = `a copy on the remote desktop was too big to send: over ${megabytes(stats.max)}`;
      record({ dir: 'fromHost', error: 'toobig' });
      describe();
    } else if (data.ack !== undefined) {
      const sent = unacked.get(data.ack);
      unacked.delete(data.ack);
      if (sent) {
        const offset = stats.clock ? stats.clock.offsetMs : null;
        const entry = { bytes: sent.bytes, readMs: +sent.readMs.toFixed(2),
          // From the read starting to the host's compositor holding the text, on the host's clock...
          totalMs: offset === null ? null : +(data.at - offset - sent.started).toFixed(2),
          // ...and until this page heard so, which includes the answer's trip back.
          toAckMs: +(arrived - sent.started).toFixed(2) };
        if (data.error) entry.error = data.error;
        else { stats.toHost++; note = ''; }
        if (data.error === 'toobig') note = 'the copy on this PC is too big to send';
        stats.lastToHost = entry;
        record({ dir: 'toHost', ...entry });
        describe();
      }
      idle();
    } else if (data.clock !== undefined) {
      clockAnswers.push({ rtt: arrived - data.clock, offset: data.host - (data.clock + arrived) / 2 });
    }
  }

  // The host's clock minus this page's, from the quickest of a few question-and-answer round trips. Good to half
  // that round trip. Only the delay figures need it.
  const clockAnswers = [];
  async function syncClock(count = 20) {
    clockAnswers.length = 0;
    for (let i = 0; i < count; i++) {
      send({ type: 'clipboard', clock: env.now() });
      await new Promise((r) => setTimeout(r, 40));
    }
    await new Promise((r) => setTimeout(r, 200));
    if (!clockAnswers.length) return null;
    const best = clockAnswers.reduce((a, b) => (b.rtt < a.rtt ? b : a));
    stats.clock = { offsetMs: best.offset, rttMs: +best.rtt.toFixed(2), answers: clockAnswers.length };
    return stats.clock;
  }

  // Wraps the function that sends input to the host. A paste key pressed while the clipboard is on its way is
  // held, with everything after it, until the host confirms or HOLD_MS passes; then all of it goes out in order.
  function gate(sendInput) {
    const held = [];
    const down = new Set();
    let timer = null;
    const release = () => {
      clearTimeout(timer);
      timer = null;
      for (const message of held.splice(0)) sendInput(message);
    };
    onIdle = release;
    return (message) => {
      const repeat = message.type === 'key' && message.down && down.has(message.code);
      if (message.type === 'key') { if (message.down) down.add(message.code); else down.delete(message.code); }
      else if (message.type === 'release') down.clear();
      if (held.length) { held.push(message); return; }
      const paste = message.type === 'key' && message.down && !repeat && stats.permission === 'granted' &&
        ((message.code === KEY_V && KEY_CTRL.some((k) => down.has(k))) ||
         (message.code === KEY_INSERT && KEY_SHIFT.some((k) => down.has(k))));
      if (paste) sync();
      if (paste && busy()) {
        stats.heldKeys++;
        held.push(message);
        timer = setTimeout(release, HOLD_MS);
        return;
      }
      sendInput(message);
    };
  }

  let button = null;
  if (controls) {
    button = document.createElement('button');
    button.textContent = 'Allow clipboard';
    button.hidden = true;
    button.onclick = () => sync(true);
    controls.append(button);
  }
  env.onFocus(() => sync());
  env.onPermissionChange(() => checkPermission().then((changed) => { if (changed) sync(); }));
  describe();
  return { stats, onMessage, gate, sync, syncClock };
}

function browserEnv() {
  let status = null;
  const query = async () => {
    if (!status) status = await navigator.permissions.query({ name: 'clipboard-read' });
    return status;
  };
  return {
    readText: () => navigator.clipboard.readText(),
    writeText: (text) => navigator.clipboard.writeText(text),
    hasFocus: () => document.hasFocus(),
    now: () => performance.now(),
    permission: async () => (await query()).state,
    onFocus: (run) => {
      window.addEventListener('focus', run);
      // Newer Chromes say when the clipboard changes under a focused page; where they do not, this never fires.
      if (navigator.clipboard && navigator.clipboard.addEventListener) navigator.clipboard.addEventListener('clipboardchange', run);
    },
    onPermissionChange: (run) => { query().then((s) => { s.onchange = run; }).catch(() => {}); },
  };
}
