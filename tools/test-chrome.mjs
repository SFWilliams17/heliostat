// Starts a separate test Chrome on this PC for the tools in this folder, set up so it never asks the person at the
// PC anything: clipboard access is allowed for every site, sound is muted and plays without a click, and a window
// that other windows cover keeps showing frames.
//
//   import { startChrome } from './test-chrome.mjs';
//   const { chrome, target } = await startChrome({ profile, port, args: ['--window-size=1200,900'] });
//   const ws = new WebSocket(target.webSocketDebuggerUrl);   // the first page, as before
//
// The profile directory is the tool's own (never the owner's Chrome profile). Clipboard access is allowed twice over:
// in the profile's preferences before Chrome starts, and through the DevTools protocol for every origin once it runs,
// so the page's clipboard (trial/clipboard.js) never shows a permission prompt.
import { spawn } from 'node:child_process';
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { setTimeout as sleep } from 'node:timers/promises';

export const CHROME = process.env.CHROME || 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe';

export const BASE_ARGS = [
  '--no-first-run', '--no-default-browser-check',
  // Tests make no sound on the PC (the owner asked), and sound starts without a click.
  '--mute-audio', '--autoplay-policy=no-user-gesture-required',
  // A window that other windows cover would count as hidden and show no frames.
  '--disable-features=CalculateNativeWinOcclusion', '--disable-backgrounding-occluded-windows',
  '--disable-renderer-backgrounding', '--disable-background-timer-throttling',
];

const ALLOWED = ['clipboardReadWrite', 'clipboardSanitizedWrite'];

// Allow the clipboard for every site in the profile's own preferences, so even a page opened before the DevTools
// grant (or by hand in that window) is never asked.
export function allowClipboardInProfile(profile) {
  const dir = join(profile, 'Default');
  mkdirSync(dir, { recursive: true });
  const file = join(dir, 'Preferences');
  let prefs = {};
  try { prefs = JSON.parse(readFileSync(file, 'utf8')); } catch { /* a new profile */ }
  prefs.profile ??= {};
  prefs.profile.default_content_setting_values ??= {};
  prefs.profile.default_content_setting_values.clipboard = 1;   // 1 = allow
  writeFileSync(file, JSON.stringify(prefs));
}

async function grantEverywhere(port) {
  const { webSocketDebuggerUrl } = await (await fetch(`http://127.0.0.1:${port}/json/version`)).json();
  const ws = new WebSocket(webSocketDebuggerUrl);
  await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject; });
  const reply = await new Promise((resolve) => {
    ws.onmessage = (e) => { const m = JSON.parse(e.data); if (m.id === 1) resolve(m); };
    ws.send(JSON.stringify({ id: 1, method: 'Browser.grantPermissions', params: { permissions: ALLOWED } }));
  });
  if (reply.error) throw new Error(`Browser.grantPermissions: ${reply.error.message}`);
  return ws;   // kept open for Chrome's life: a grant can end with the connection that made it
}

/** Start Chrome on `profile` with DevTools on `port`; returns { chrome, target, browser } once a page exists. */
export async function startChrome({ profile, port, args = [], url = 'about:blank' }) {
  allowClipboardInProfile(profile);
  const chrome = spawn(CHROME, [`--user-data-dir=${profile}`, `--remote-debugging-port=${port}`, ...BASE_ARGS, ...args, url],
    { stdio: 'ignore' });
  let target;
  for (let i = 0; i < 50 && !target; i++) {
    await sleep(200);
    try { target = (await (await fetch(`http://127.0.0.1:${port}/json/list`)).json()).find((t) => t.type === 'page'); } catch { /* starting */ }
  }
  if (!target) { chrome.kill(); throw new Error('Chrome did not start'); }
  let browser;
  try { browser = await grantEverywhere(port); } catch (error) { chrome.kill(); throw error; }
  chrome.on('exit', () => { try { browser.close(); } catch { /* gone */ } });
  return { chrome, target, browser };
}
