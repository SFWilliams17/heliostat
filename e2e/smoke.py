#!/usr/bin/env python3
"""End-to-end smoke test: a real sender, the real viewer page in headless Chromium, video on both transports.

How to run it
-------------
On a machine that can run the sender (a Wayland compositor whose screen cast portal answers without a person,
PipeWire, GStreamer, the sender's Python modules) and has Chromium installed (`apt install chromium`):

    python3 e2e/smoke.py                    the short run: the two cases marked * below (GPU encoder, Hyprland)
    python3 e2e/smoke.py --all              every case this machine can run
    python3 e2e/smoke.py --list             name the cases
    python3 e2e/smoke.py x264-websocket     only the cases named
    python3 e2e/smoke.py --keep             keep the sender's and Chromium's logs and say where they are
    python3 e2e/smoke.py --src DIR          test the sender and page in DIR instead of ../src
    python3 e2e/smoke.py --all --no-va      leave out the GPU encoder cases (see the warning below)

It starts its own sender from ../src on a free port of 127.0.0.1, with its own --config-dir in a temporary
directory and a password it makes up, so it needs nothing from a real setup and changes nothing in one. A sender
already running on the machine can stay up. Whatever it starts is stopped, and the directory removed, when it
ends. It prints PASS or FAIL for each check and exits 0 only if every check passed.

Chromium is driven over the DevTools protocol. The sender runs as a user would start it, with no --cert and
--key, so it makes its own self-signed certificate for HTTPS. Chromium is told only to accept that one for HTTPS,
by its public key (--ignore-certificate-errors-spki-list, the nearest thing to clicking through the warning). That
flag does nothing for WebTransport (the QUIC handshake fails with "certificate unknown", Chromium 156), so a
datagram case passing means the page got the hash of the sender's short-lived QUIC certificate from the sender and
gave it to `new WebTransport` itself; the test adds nothing to the page's call. If Chromium's sandbox cannot start
where you run this, add --chromium-flag=--no-sandbox.

Cases
-----
The short run is the path the project is built for: Hyprland, the GPU encoder, datagrams. The x264 cases are for
a machine with no GPU and for the parts that do not depend on the encoder; they run only with --all or by name.

    x264-websocket          video over the WebSocket (the page opened with ?transport=websocket)
    x264-webtransport       video over WebTransport datagrams
    x264-webtransport-fails the host offers datagrams, the page cannot open them: video stays on the WebSocket
    x264-cert-rotation      the sender's QUIC certificate lasts 12 s: a viewer connected across replacements keeps
                            its datagram session, and a viewer that connects after them gets datagrams with the
                            new certificate
  * va-webtransport         as x264-webtransport with the GPU encoder (H.264); only with a render node in /dev/dri
    x264-takeover           a second tab opens the page: it takes over, the first says so and does not reconnect,
    va-takeover             and reloading the first takes the stream back, all on the one capture
    x264-capture-dies       the capture's PipeWire node is destroyed (pw-cli), with a viewer and then while the
    va-capture-dies         capture is kept with none: each time the next frames come from a new capture
    va-hevc-fallback        the page is made to say it decodes HEVC, which headless Chromium cannot: after three
                            decoder errors it must reconnect asking for H.264 and show a picture
  * va-hevc-stream          the GPU encoder's HEVC stream read by a scripted viewer, not a browser: headless
                            Chromium has no HEVC decoder, so HEVC decoding in the page is not covered
    va-match-viewer         the sender run with --match-viewer (every other case runs it without): the screen takes
                            the size and scale of the page's window, again when the window changes, and the picture
                            is shown pixel for pixel. Needs a headless Hyprland output; its mode is put back after

Each browser case checks, in order: the page asks for the password first; after signing in, frames arrive, decode
and are presented; the transport is the one expected; the page's acknowledgements reach the host's flow control;
a key frame request from the page brings a key frame; a decoder error is recovered from (a new decoder, a new key
frame), also when the page's first key frame request after it is lost; a pointer move made in the page moves the
host's pointer (checked with hyprctl where there is one) and shows up in the video; then, per case, either the
host ends the datagram session when the page's socket closes, the page reconnects, a datagram session that opens
late for a socket already gone is closed by the page, the reconnects reuse the running capture, and the datagram
session closing by itself puts video back on the WebSocket, or the sender restarting is followed by a reconnect;
and the sender, told to stop with the viewer connected, stops promptly and tells the page why.

Not covered: sound, the keyboard, HEVC decoding in a browser, a slow or lossy network.

Warning for the GPU encoder cases: with a VA encoder the capture hands over DMA-BUFs, and Hyprland 0.55.2 has
crashed in its own screen sharing code (CScreenshareFrame::copyDmabuf) when one such capture started soon after
another ended. The sender keeps one capture across viewers so that reconnects do not start one, but each case
starts its own sender and so its own capture (two in the short run), and the capture-dies cases start new ones
on purpose. A compositor crash ends the desktop session of the machine the test runs on, so on a desktop you care
about run the x264 cases by name, or --all --no-va. When a
case fails because the capture could not start, the sender's own words for it are printed under the case.
"""
import argparse
import asyncio
import base64
import contextlib
import glob
import json
import os
import pathlib
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time

import aiohttp

SRC = pathlib.Path(__file__).resolve().parent.parent / "src"
CHROMIUM_NAMES = ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable")

CASES = {
    "x264-websocket": {"sender": ["--encoder", "x264"], "query": "?transport=websocket", "transport": "websocket",
                       "then": "restart"},
    "x264-webtransport": {"sender": ["--encoder", "x264"], "query": "", "transport": "datagram",
                          "then": "close-datagrams", "reconnects": True},
    "x264-webtransport-fails": {"sender": ["--encoder", "x264"], "query": "?e2e=no-webtransport",
                                "transport": "websocket", "short": True},
    "x264-cert-rotation": {"sender": ["--encoder", "x264", "--quic-cert-lifetime", "12"], "query": "",
                           "transport": "datagram", "short": True, "rotation": True},
    "va-webtransport": {"sender": ["--encoder", "va"], "query": "", "transport": "datagram", "va": True,
                        "then": "close-datagrams", "reconnects": True, "smoke": True},
    "x264-takeover": {"sender": ["--encoder", "x264"], "query": "", "transport": "datagram", "short": True,
                      "takeover": True},
    "va-takeover": {"sender": ["--encoder", "va"], "query": "", "transport": "datagram", "va": True, "short": True,
                    "takeover": True},
    "x264-capture-dies": {"sender": ["--encoder", "x264"], "query": "", "transport": "datagram", "short": True,
                          "capture_dies": True},
    "va-capture-dies": {"sender": ["--encoder", "va"], "query": "", "transport": "datagram", "va": True,
                        "short": True, "capture_dies": True},
    "va-hevc-fallback": {"sender": ["--encoder", "va", "--codec", "hevc"], "query": "?e2e=claim-hevc",
                         "transport": "datagram", "va": True, "short": True, "hevc_fallback": True},
    "va-hevc-stream": {"sender": ["--encoder", "va", "--codec", "hevc"], "va": True, "scripted": True, "smoke": True},
    "va-match-viewer": {"sender": ["--encoder", "va", "--match-viewer"], "query": "", "transport": "datagram",
                        "va": True, "short": True, "match": True},
}

# Loaded into the page before its own scripts. It counts what the page does (frames given to the decoder, frames
# decoded, key frame requests, acknowledgements) and lets the test break things on purpose: put junk in place of
# the next key frame, lose key frame requests, make WebTransport unavailable. The page's own code is untouched;
# the WebTransport it is given is passed on unchanged, options included, see the top of this file.
PAGE_SCRIPT = r"""
(() => {
  const t = window.__e2e = { sockets: [], transports: [], keyRequests: 0, loseKeyRequests: 0, acks: 0,
    decoded: { key: 0, delta: 0 }, outputs: 0, decoders: 0, junkNextKey: false, keepTransports: false,
    slowTransports: 0 };
  const Socket = window.WebSocket;
  // The test's own messages to the host go out here, past the counting and the losing below.
  t.send = (message) => Socket.prototype.send.call(t.sockets.at(-1), JSON.stringify(message));
  window.WebSocket = class extends Socket {
    constructor(...args) { super(...args); t.sockets.push(this); }
    send(data) {
      if (typeof data === 'string' && data.includes('"keyframe"')) {
        t.keyRequests++;
        if (t.loseKeyRequests > 0) { t.loseKeyRequests--; return; }
      } else if (typeof data === 'string' && data.includes('"ack"')) t.acks++;
      super.send(data);
    }
  };
  const Decoder = window.VideoDecoder;
  const claimHevc = new URLSearchParams(location.search).get('e2e') === 'claim-hevc';
  if (Decoder) window.VideoDecoder = class extends Decoder {
    static isConfigSupported(config) {
      if (claimHevc && config.codec.startsWith('hvc1')) return Promise.resolve({ supported: true, config });
      return Decoder.isConfigSupported(config);
    }
    constructor(init) {
      super({ output: (frame) => { t.outputs++; init.output(frame); }, error: init.error });
      t.decoders++;
    }
    decode(chunk) {
      t.decoded[chunk.type]++;
      if (chunk.type === 'key' && t.junkNextKey) {
        t.junkNextKey = false;
        chunk = new EncodedVideoChunk({ type: 'key', timestamp: chunk.timestamp,
          data: new Uint8Array(chunk.byteLength).fill(0x55) });
      }
      super.decode(chunk);
    }
  };
  const Transport = window.WebTransport;
  if (new URLSearchParams(location.search).get('e2e') === 'no-webtransport') {
    window.WebTransport = class { constructor() { throw new Error('made unavailable by the test'); } };
  } else if (Transport) {
    window.WebTransport = class extends Transport {
      constructor(url, options) {
        super(url, options);
        this.e2eHashes = ((options || {}).serverCertificateHashes || []).map((h) => Array.from(
          new Uint8Array(h.value), (b) => b.toString(16).padStart(2, '0')).join(''));
        this.e2eEnded = false;
        this.e2eCloses = 0;
        this.closed.then(() => { this.e2eEnded = true; }, () => { this.e2eEnded = true; });
        // slowTransports makes a session take that many ms longer to open, as on a slow link.
        const slow = t.slowTransports;
        this.e2eReady = slow ? super.ready.then(() => new Promise((done) => setTimeout(done, slow))) : null;
        t.transports.push(this);
      }
      get ready() { return this.e2eReady || super.ready; }
      // While keepTransports is set the page cannot close its session, so only the host can end it.
      close(...args) { this.e2eCloses++; if (!t.keepTransports) super.close(...args); }
    };
  }
})();
"""

SNAPSHOT = r"""
(() => {
  const h = window.heliostat || {}, t = window.__e2e || { decoded: {} }, v = document.getElementById('video');
  const meter = document.getElementById('meter');
  return { path: location.pathname, state: h.state || null, codec: h.codec || null, errors: h.errors || 0,
    transport: h.host ? h.host.transport : null, flow: h.host && h.host.flow ? h.host.flow : null,
    shown: h.frames ? h.frames.count : 0, width: v ? v.videoWidth : 0, height: v ? v.videoHeight : 0,
    exact: !!h.exact,
    outputs: t.outputs || 0, keys: t.decoded.key || 0, deltas: t.decoded.delta || 0,
    keyRequests: t.keyRequests || 0, acks: t.acks || 0, decoders: t.decoders || 0,
    hashes: t.transports && t.transports.length ? t.transports.at(-1).e2eHashes : null, datagram: h.datagram || null, datagramError: h.datagramError || null,
    transports: t.transports ? t.transports.length : 0,
    drops: h.net ? h.net.drops : 0, reconnects: h.net ? h.net.reconnects : 0,
    meter: meter ? meter.textContent : '' };
})()
"""


class Failed(Exception):
    """A check that the rest of its case depends on did not pass."""


class Results:
    def __init__(self):
        self.passed = self.failed = self.skipped = 0

    def check(self, name, ok, detail=""):
        if ok:
            self.passed += 1
        else:
            self.failed += 1
        print(f"  {'PASS' if ok else 'FAIL'}  {name}{('  (' + str(detail) + ')') if detail else ''}", flush=True)
        return ok

    def need(self, name, ok, detail=""):
        if not self.check(name, ok, detail):
            raise Failed(name)

    def skip(self, name, why):
        self.skipped += 1
        print(f"  SKIP  {name}  ({why})", flush=True)


def free_port():
    """A port number free on 127.0.0.1 for TCP and UDP both: the web server and WebTransport share the number."""
    for _ in range(50):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as tcp:
            tcp.bind(("127.0.0.1", 0))
            port = tcp.getsockname()[1]
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
                try:
                    udp.bind(("127.0.0.1", port))
                except OSError:
                    continue
                return port
    raise RuntimeError("no free port found")


def wayland_display():
    """The compositor socket for input injection: $WAYLAND_DISPLAY, or the first one in the runtime directory."""
    if os.environ.get("WAYLAND_DISPLAY"):
        return os.environ["WAYLAND_DISPLAY"]
    runtime = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    found = sorted(p for p in glob.glob(f"{runtime}/wayland-*") if not p.endswith(".lock"))
    return os.path.basename(found[0]) if found else ""


def have_va():
    if not glob.glob("/dev/dri/renderD*") or not shutil.which("gst-inspect-1.0"):
        return False
    return all(subprocess.run(["gst-inspect-1.0", element], capture_output=True).returncode == 0
               for element in ("vah264enc", "vah265enc", "vapostproc"))


def spki_hash(cert):
    """base64(sha256(the certificate's public key)), the form Chromium's flag takes."""
    public = subprocess.run(["openssl", "x509", "-in", str(cert), "-pubkey", "-noout"],
                            check=True, capture_output=True).stdout
    der = subprocess.run(["openssl", "pkey", "-pubin", "-outform", "der"], input=public,
                         check=True, capture_output=True).stdout
    digest = subprocess.run(["openssl", "dgst", "-sha256", "-binary"], input=der,
                            check=True, capture_output=True).stdout
    return base64.b64encode(digest).decode()


class Sender:
    """The sender under test, as a child process with its own config directory and log."""

    def __init__(self, work, port, display):
        self.work, self.port, self.display = work, port, display
        self.config = work / "config"
        self.cert = self.config / "tls" / "self-signed.crt"     # made by the sender on its first start
        self.url = f"https://127.0.0.1:{port}"
        self.process = None
        self.log_path = None
        self.runs = 0

    def set_password(self, password):
        subprocess.run([sys.executable, str(SRC / "sender_ws.py"), "--set-password", "--config-dir", str(self.config)],
                       input=password + "\n", text=True, check=True, capture_output=True, cwd=SRC)

    async def start(self, arguments):
        self.runs += 1
        self.log_path = self.work / f"sender-{self.runs}.log"
        command = [sys.executable, "-X", "faulthandler", str(SRC / "sender_ws.py"), "--port", str(self.port),
                   "--bind", "127.0.0.1", "--config-dir", str(self.config), "--bitrate", "3000",
                   # The screen keeps its mode: these cases are not about it, and the test browser's window is small.
                   "--no-match-viewer", *arguments]
        if self.display:
            command += ["--wayland-display", self.display]
        with open(self.log_path, "wb") as log:
            self.process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, cwd=SRC,
                                            stdin=subprocess.DEVNULL)
        deadline = time.monotonic() + 20
        while "listening on" not in self.log():
            if self.process.poll() is not None or time.monotonic() > deadline:
                raise Failed(f"the sender did not start:\n{self.log()[-2000:]}")
            await asyncio.sleep(0.1)

    def log(self):
        try:
            return self.log_path.read_text(errors="replace")
        except OSError:
            return ""

    def captures_started(self):
        """How many screen captures the sender has started in its current run."""
        return sum(line.startswith("capturing ") for line in self.log().splitlines())

    def capture_node(self):
        """The PipeWire node id of the sender's latest capture, from its log and pw-dump; None if not found."""
        found = re.findall(r"^capturing (?:through the portal: PipeWire stream (\d+)|.* from PipeWire node (\d+))",
                           self.log(), re.MULTILINE)
        if not found or not shutil.which("pw-dump"):
            return None
        serial, node = found[-1]
        dump = json.loads(subprocess.run(["pw-dump"], capture_output=True, text=True, check=True).stdout)
        for entry in dump:
            props = (entry.get("info") or {}).get("props") or {}
            if entry.get("type") == "PipeWire:Interface:Node" and (
                    (serial and str(props.get("object.serial")) == serial) or str(entry.get("id")) in (node, serial)):
                return entry["id"]
        return None

    def trouble(self):
        """What the sender said went wrong in its last run, if anything."""
        return [line[:300] for line in self.log().splitlines()
                if line.startswith(("session: could not start", "pipeline error"))][-3:]

    async def stop(self, limit=10.0):
        """SIGTERM, then wait. Returns (seconds it took or None if it had to be killed, exit status)."""
        if self.process is None or self.process.poll() is not None:
            return 0.0, self.process.returncode if self.process else None
        started = time.monotonic()
        self.process.send_signal(signal.SIGTERM)
        while self.process.poll() is None and time.monotonic() - started < limit:
            await asyncio.sleep(0.05)
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait()
            return None, self.process.returncode
        return time.monotonic() - started, self.process.returncode

    def kill(self):
        if self.process is not None and self.process.poll() is None:
            self.process.kill()
            self.process.wait()


class Browser:
    """Headless Chromium and one tab of it, driven over the DevTools protocol."""

    def __init__(self, work, binary, spki, extra_flags):
        self.page_script = PAGE_SCRIPT
        self.profile = work / "chromium"
        self.log_path = work / "chromium.log"
        self.command = [binary, "--headless=new", "--remote-debugging-port=0", f"--user-data-dir={self.profile}",
                        f"--ignore-certificate-errors-spki-list={spki}", "--no-first-run",
                        "--no-default-browser-check", "--disable-gpu", "--mute-audio", "--window-size=1280,720",
                        "--disable-background-networking", "--disable-component-update", "--disable-sync",
                        *extra_flags, "about:blank"]
        self.process = self.http = self.ws = self.pump_task = None
        self.port = self.target = None
        self.next_id = 0
        self.waiting = {}
        self.page_errors = []

    async def start(self):
        with open(self.log_path, "wb") as log:
            # Its own process group, so its helper processes can be stopped with it.
            self.process = subprocess.Popen(self.command, stdout=log, stderr=subprocess.STDOUT,
                                            stdin=subprocess.DEVNULL, start_new_session=True)
        port_file = self.profile / "DevToolsActivePort"
        deadline = time.monotonic() + 30
        while not port_file.exists() or not port_file.read_text().strip():
            if self.process.poll() is not None or time.monotonic() > deadline:
                raise Failed(f"Chromium did not start:\n{self.log_path.read_text(errors='replace')[-2000:]}")
            await asyncio.sleep(0.1)
        self.port = int(port_file.read_text().split()[0])
        self.http = aiohttp.ClientSession()
        async with self.http.get(f"http://127.0.0.1:{self.port}/json/list") as response:
            targets = await response.json()
        await self.attach(next(t for t in targets if t.get("type") == "page"))

    async def attach(self, target):
        self.target = target["id"]
        self.ws = await self.http.ws_connect(target["webSocketDebuggerUrl"], max_msg_size=0)
        self.pump_task = asyncio.create_task(self.pump())
        for method in ("Page.enable", "Runtime.enable", "Network.enable"):
            await self.call(method)
        await self.call("Page.addScriptToEvaluateOnNewDocument", source=self.page_script)

    async def new_tab(self):
        """A second tab of this browser (same profile, so signed in too), driven like the first."""
        tab = Tab(self)
        async with self.http.put(f"http://127.0.0.1:{self.port}/json/new?about:blank") as response:
            target = await response.json()
        await tab.attach(target)
        return tab

    async def activate(self):
        """Bring this tab to the front (a tab behind another has its timers slowed)."""
        async with self.http.get(f"http://127.0.0.1:{self.port}/json/activate/{self.target}"):
            pass

    async def pump(self):
        async for message in self.ws:
            if message.type != aiohttp.WSMsgType.TEXT:
                continue
            data = json.loads(message.data)
            if "id" in data:
                future = self.waiting.pop(data["id"], None)
                if future is not None and not future.done():
                    future.set_result(data)
            elif data.get("method") == "Runtime.exceptionThrown":
                details = data["params"]["exceptionDetails"]
                text = (details.get("exception") or {}).get("description") or details.get("text", "")
                self.page_errors.append(text.splitlines()[0] if text else "exception")

    async def call(self, method, **params):
        self.next_id += 1
        future = asyncio.get_running_loop().create_future()
        self.waiting[self.next_id] = future
        await self.ws.send_str(json.dumps({"id": self.next_id, "method": method, "params": params}))
        reply = await asyncio.wait_for(future, 30)
        if "error" in reply:
            raise RuntimeError(f"{method}: {reply['error']}")
        return reply["result"]

    async def js(self, expression):
        result = await self.call("Runtime.evaluate", expression=expression, awaitPromise=True, returnByValue=True)
        if "exceptionDetails" in result:
            raise RuntimeError(f"page script failed: {result['exceptionDetails']}")
        return result["result"].get("value")

    async def snapshot(self):
        try:
            return await self.js(SNAPSHOT)
        except RuntimeError:  # between two documents
            return {}

    async def until(self, test, seconds):
        """Poll the page until test(snapshot) is true. Returns (ok, last snapshot)."""
        deadline = time.monotonic() + seconds
        while True:
            shot = await self.snapshot()
            try:
                if shot and test(shot):
                    return True, shot
            except (KeyError, TypeError):
                pass
            if time.monotonic() > deadline:
                return False, shot
            await asyncio.sleep(0.1)

    async def stop(self):
        if self.ws is not None and not self.ws.closed:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self.call("Browser.close"), 5)
        if self.pump_task is not None:
            self.pump_task.cancel()
        if self.http is not None:
            await self.http.close()
        if self.process is not None:
            for _ in range(50):
                if self.process.poll() is not None:
                    break
                await asyncio.sleep(0.1)
            self.kill()

    def kill(self):
        if self.process is not None:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(self.process.pid, signal.SIGKILL)
            with contextlib.suppress(Exception):
                self.process.wait(timeout=5)


class Tab(Browser):
    """Another tab of a running Browser (Browser.new_tab). Closing it leaves the browser running."""

    def __init__(self, browser):  # not Browser's: the process is the browser's, not this tab's
        self.page_script, self.http, self.port = browser.page_script, browser.http, browser.port
        self.process = self.ws = self.pump_task = self.target = None
        self.next_id = 0
        self.waiting = {}
        self.page_errors = []

    async def close(self):
        if self.ws is not None:
            await self.ws.close()
        with contextlib.suppress(Exception):
            async with self.http.get(f"http://127.0.0.1:{self.port}/json/close/{self.target}"):
                pass
        if self.pump_task is not None:
            self.pump_task.cancel()


def brief(shot):
    """The part of a snapshot worth printing when a check fails."""
    keep = ("path", "state", "codec", "errors", "transport", "outputs", "keys", "deltas", "shown", "width",
            "keyRequests", "decoders", "transports", "datagram", "datagramError")
    return {k: shot.get(k) for k in keep} if shot else "no page"


def cursor_position():
    """The compositor's pointer position from hyprctl, or None where there is no Hyprland to ask."""
    if not shutil.which("hyprctl"):
        return None
    for command in (["hyprctl", "cursorpos"], ["hyprctl", "-i", "0", "cursorpos"]):
        try:
            out = subprocess.run(command, capture_output=True, text=True, timeout=5).stdout.strip()
            x, y = (int(v) for v in out.split(","))
            return x, y
        except (ValueError, OSError, subprocess.TimeoutExpired):
            continue
    return None


def hyprctl(*arguments):
    """hyprctl's output, from the Hyprland this shell belongs to or else the first one running; None without one."""
    if not shutil.which("hyprctl"):
        return None
    for instance in ([], ["-i", "0"]):
        try:
            out = subprocess.run(["hyprctl", *instance, *arguments], capture_output=True, text=True, timeout=5).stdout
        except (OSError, subprocess.TimeoutExpired):
            continue
        if "HYPRLAND_INSTANCE_SIGNATURE" not in out:
            return out
    return None


def screen_state():
    """The focused output as hyprctl describes it, or None."""
    try:
        return next(m for m in json.loads(hyprctl("-j", "monitors")) if m.get("focused"))
    except (TypeError, ValueError, StopIteration):
        return None


def restore_screen(state):
    hyprctl("keyword", "monitor", f"{state['name']},{state['width']}x{state['height']}@{state['refreshRate']:.0f},"
                                  f"{state['x']}x{state['y']},{state['scale']:g}")


async def match_viewer(results, browser, sender):
    """With --match-viewer the screen is the page's window: its size in device pixels and its scale. When the window
    changes, the page reconnects, the screen follows and the picture comes from a new capture."""
    async def fitted(what, seconds=30):
        window = await browser.js("[Math.round(innerWidth * devicePixelRatio),"
                                  " Math.round(innerHeight * devicePixelRatio), devicePixelRatio]")
        ok, shot = await browser.until(
            lambda s: s["state"] == "connected" and s["exact"] and 0 <= window[0] - s["width"] <= 24
            and 0 <= window[1] - s["height"] <= 24, seconds)
        screen = screen_state() or {}
        same = ((screen.get("width"), screen.get("height")) == (shot.get("width"), shot.get("height"))
                and abs(screen.get("scale", 0) - window[2]) < 0.011)
        results.check(what, ok and same,
                      f"window {window[0]}x{window[1]} at {window[2]:g}, picture {shot.get('width')}x"
                      f"{shot.get('height')}, screen {screen.get('width')}x{screen.get('height')}@"
                      f"{screen.get('refreshRate', 0):g} scale {screen.get('scale')}"
                      + ("" if ok else f", page: {brief(shot)}"))
        return shot

    shot = await fitted("the screen has the size of the page's window, and the picture is shown pixel for pixel")
    try:
        for width, height, scale in ((1500, 844, 1.5), (1024, 700, 1)):
            captures, before = sender.captures_started(), shot
            await browser.call("Emulation.setDeviceMetricsOverride", width=width, height=height,
                               deviceScaleFactor=scale, mobile=False)
            shot = await fitted(f"a window changed to {width}x{height} at scale {scale:g} gets a screen to match")
            ok, shot = await browser.until(lambda s: s["outputs"] >= before["outputs"] + 10, 10)
            results.check("the picture comes from one new capture, and the page did not take the change for a drop",
                          ok and sender.captures_started() == captures + 1 and shot["drops"] == before["drops"],
                          f"{sender.captures_started() - captures} captures started, {shot['drops']} drops")
            if scale == 1.5:
                await scaled_clicks(results, browser, shot)
        await pointer_round_trip(results, browser, shot)
    finally:
        await browser.call("Emulation.clearDeviceMetricsOverride")
    await fitted("back at its first size, the window gets its first screen again")


async def without_sign_in(results, sender):
    """What a visitor who has not signed in gets, checked without the browser."""
    connector = aiohttp.TCPConnector(ssl=False)
    async with aiohttp.ClientSession(connector=connector) as http:
        async with http.get(sender.url + "/", allow_redirects=False) as response:
            results.check("without sign-in the page redirects to /login",
                          response.status == 302 and response.headers.get("Location") == "/login", response.status)
        try:
            ws = await http.ws_connect(sender.url.replace("https", "wss") + "/ws", origin=sender.url)
            await ws.close()
            results.check("without sign-in the stream's socket is refused", False, "it opened")
        except aiohttp.WSServerHandshakeError as error:
            results.check("without sign-in the stream's socket is refused", error.status == 401, error.status)


async def sign_in(results, browser, sender, password, query):
    await browser.call("Network.clearBrowserCookies")
    await browser.call("Page.navigate", url=sender.url + "/" + query)
    ok, shot = await browser.until(lambda s: s["path"] == "/login", 15)
    results.need("the page asks for the password first", ok, "" if ok else brief(shot))
    await browser.js("(() => { document.querySelector('input[name=password]').value = " + json.dumps(password) +
                     "; document.querySelector('form').submit(); })()")
    ok, shot = await browser.until(lambda s: s["path"] == "/", 15)
    results.need("the password signs in", ok, "" if ok else brief(shot))
    if query:  # signing in lands on the plain page; open it again with the case's switches
        await browser.call("Page.navigate", url=sender.url + "/" + query)


async def key_frame_round_trip(results, browser):
    _, before = await browser.until(lambda s: True, 1)
    await browser.js("window.__e2e.send({ type: 'keyframe' })")
    ok, shot = await browser.until(lambda s: s["keys"] > before["keys"] and s["outputs"] > before["outputs"], 5)
    results.check("a key frame request from the page brings a key frame", ok,
                  f"key frames decoded {before['keys']} -> {shot.get('keys')}")


async def decoder_recovery(results, browser, lose_request):
    name = ("a decoder error is recovered from when the key frame request after it is lost" if lose_request
            else "a decoder error is recovered from")
    _, before = await browser.until(lambda s: True, 1)
    await browser.js(f"(() => {{ const t = window.__e2e; t.junkNextKey = true; t.loseKeyRequests = {int(lose_request)};"
                     " t.send({ type: 'keyframe' }); })()")
    ok, shot = await browser.until(lambda s: s["errors"] > before["errors"], 5)
    if not ok:
        results.check(name, False, f"the junk key frame did not make the decoder fail: {brief(shot)}")
        return
    after_error = shot["outputs"]
    started = time.monotonic()
    ok, shot = await browser.until(
        lambda s: s["decoders"] > before["decoders"] and s["outputs"] >= after_error + 10 and s["state"] == "connected",
        10)
    results.check(name, ok, f"decoding again after {time.monotonic() - started:.1f} s, "
                            f"{shot.get('keyRequests', 0) - before['keyRequests']} key frame requests"
                  if ok else brief(shot))


async def scaled_clicks(results, browser, shot):
    """No preceding motion. The stream is in device pixels; hyprctl reports global logical coordinates."""
    screen = screen_state()
    if not screen or cursor_position() is None:
        results.skip("clicks land at fractional scale", "no monitor or cursor position from hyprctl")
        return
    left, top, width, height = await browser.js(
        "(() => { const r = document.querySelector('video').getBoundingClientRect();"
        " return [r.left, r.top, r.width, r.height]; })()")
    for name, fx, fy in (("centre", .5, .5), ("top left", .02, .08), ("bottom right", .98, .98),
                         ("top right", .98, .08), ("bottom left", .02, .98)):
        # Inset the upper corners below the page's controls. The fitted video fills this exact rectangle.
        x, y = round(left + fx * width), round(top + fy * height)
        target = (screen["x"] + round((x - left) * shot["width"] / width / screen["scale"]),
                  screen["y"] + round((y - top) * shot["height"] / height / screen["scale"]))
        for kind, buttons in (("mousePressed", 1), ("mouseReleased", 0)):
            await browser.call("Input.dispatchMouseEvent", type=kind, x=x, y=y,
                               button="left", buttons=buttons, clickCount=1)
        pos = None
        for _ in range(30):
            pos = cursor_position()
            if pos and max(abs(a - b) for a, b in zip(pos, target)) <= 2:
                break
            await asyncio.sleep(.1)
        results.check(f"scaled click: {name}", pos is not None and max(abs(a - b) for a, b in zip(pos, target)) <= 2,
                      f"expected {target}, cursor at {pos}")


async def pointer_round_trip(results, browser, shot):
    # A point in the stream, and where that is in the page (the video is letterboxed: object-fit contain).
    target = (shot["width"] // 3, shot["height"] // 3)
    where = await browser.js(
        "(() => { const v = document.getElementById('video'), r = v.getBoundingClientRect();"
        " const s = Math.min(r.width / v.videoWidth, r.height / v.videoHeight);"
        f" return [r.left + (r.width - v.videoWidth * s) / 2 + {target[0]} * s,"
        f" r.top + (r.height - v.videoHeight * s) / 2 + {target[1]} * s]; }})()")
    if cursor_position() is None:
        results.skip("a pointer move in the page moves the host's pointer", "no hyprctl here to ask where it is")
    else:
        # Move away first, so that reaching the target is this move's doing.
        await browser.call("Input.dispatchMouseEvent", type="mouseMoved", x=where[0] + 40, y=where[1] + 40)
        await asyncio.sleep(0.3)
        await browser.call("Input.dispatchMouseEvent", type="mouseMoved", x=where[0], y=where[1])
        position = None
        for _ in range(30):
            position = cursor_position()
            if position and abs(position[0] - target[0]) <= 2 and abs(position[1] - target[1]) <= 2:
                break
            await asyncio.sleep(0.1)
        results.check("a pointer move in the page moves the host's pointer",
                      bool(position) and abs(position[0] - target[0]) <= 2 and abs(position[1] - target[1]) <= 2,
                      f"asked for {target}, the host's pointer is at {position}")
    # The page's own test: move the host's pointer and watch the video for the cursor at the new place. This needs
    # a dark screen at its two spots, so a miss is reported but does not fail the run.
    outcome = await browser.js("window.heliostat.measureInputDelay(3).then((r) => r.summary)")
    found = outcome["trials"] - outcome["missed"]
    if found:
        results.check("a pointer move from the page shows up in the video", True,
                      f"{found} of {outcome['trials']} seen, "
                      f"input to display {outcome['inputToDisplay']['p50']:.0f} ms")
    else:
        results.skip("a pointer move from the page shows up in the video",
                     "the cursor was not seen at the test's spot; it needs a dark screen there")


async def rotation_checks(results, browser, first):
    """The sender's QUIC certificate lasts 12 s and is replaced every 4 s. A viewer already connected must not notice,
    and a viewer that connects after the first certificate has expired must be given, and accepted with, a new one."""
    old_hashes = set(first["hashes"])
    count, framesIn = first["transports"], first["datagram"]["framesIn"]
    await asyncio.sleep(16)    # four replacements: the certificate this session was opened with has expired
    ok, shot = await browser.until(lambda s: s["datagram"]["open"] and s["datagram"]["framesIn"] > framesIn + 20
                                   and s["transport"] == "datagram", 10)
    results.check("a viewer connected across the certificate's expiry and replacements keeps its datagram session",
                  ok and shot["transports"] == count and shot["reconnects"] == first["reconnects"],
                  f"{shot['datagram']['framesIn'] - framesIn} more frames, {shot['transports']} sessions opened"
                  if ok else brief(shot))
    await browser.call("Page.reload")    # a viewer that connects now
    ok, shot = await browser.until(lambda s: s["transport"] == "datagram" and s["datagram"]
                                   and s["datagram"]["framesIn"] > 0, 20)
    results.check("a viewer that connects after the replacements gets datagrams with a new certificate",
                  ok and bool(shot["hashes"]) and not old_hashes & set(shot["hashes"]),
                  f"hashes {[h[:8] for h in shot['hashes'] or []]}, first page had {[h[:8] for h in old_hashes]}"
                  if ok else brief(shot))


async def takeover(results, browser, sender, query):
    """A second tab opens the page while the first is connected: the newest viewer wins. The first page says why it
    lost the stream and stays closed; reloading it takes the stream back."""
    captures = sender.captures_started()
    sockets = await browser.js("window.__e2e.sockets.length")
    second = await browser.new_tab()
    try:
        await second.call("Page.navigate", url=sender.url + "/" + query)
        ok, shot = await second.until(lambda s: s["path"] == "/" and s["outputs"] >= 10, 30)
        results.check("a second viewer takes over and gets the picture", ok, "" if ok else brief(shot))
        ok, shot = await browser.until(lambda s: "another viewer took over" in (s["state"] or ""), 10)
        results.check("the first viewer shows that another took over", ok, shot.get("state"))
        await asyncio.sleep(3)      # longer than the page's first waits before reconnecting
        _, shot = await browser.until(lambda s: True, 1)
        more = await browser.js("window.__e2e.sockets.length") - sockets
        results.check("the viewer taken over does not reconnect",
                      more == 0 and "another viewer took over" in (shot["state"] or ""),
                      f"{more} sockets opened since, state {shot.get('state')!r}")
        _, before = await second.until(lambda s: True, 1)
        ok, shot = await second.until(lambda s: s["outputs"] >= before["outputs"] + 10 and s["state"] == "connected",
                                      5)
        results.check("the new viewer keeps the picture", ok, "" if ok else brief(shot))
        results.check("the takeover reuses the running capture", sender.captures_started() == captures,
                      f"{sender.captures_started() - captures} captures started")
        await browser.activate()
        await browser.call("Page.reload")
        ok, shot = await browser.until(lambda s: s["state"] == "connected" and s["outputs"] >= 10, 30)
        lost, other = await second.until(lambda s: "another viewer took over" in (s["state"] or ""), 10)
        results.check("reloading the first viewer takes the stream back", ok and lost,
                      f"second: {other.get('state')!r}" if ok else f"first: {brief(shot)}")
        results.check("no script error in the second viewer's page", not second.page_errors,
                      "; ".join(second.page_errors[:3]))
    finally:
        await second.close()


async def capture_dies(results, browser, sender, query):
    """The capture's PipeWire stream is destroyed, as when the portal or the compositor restarts: once with a viewer
    connected, once while it is kept with no viewer. Each time the next frames must come from a new capture."""
    node = sender.capture_node()
    if node is None or not shutil.which("pw-cli"):
        results.skip("a capture that dies is replaced", "the capture's PipeWire node was not found, or no pw-cli")
        return
    captures = sender.captures_started()
    _, before = await browser.until(lambda s: True, 1)
    subprocess.run(["pw-cli", "destroy", str(node)], capture_output=True, timeout=10)
    ok, shot = await browser.until(
        lambda s: s["reconnects"] > before["reconnects"] and s["state"] == "connected"
        and s["outputs"] >= before["outputs"] + 10, 30)
    results.check("when the capture dies under a viewer, the page reconnects to a new capture",
                  ok and sender.captures_started() == captures + 1,
                  f"{sender.captures_started() - captures} captures started" if ok else brief(shot))

    def deaths():
        log = sender.log()
        return log.count("pipeline error") + log.count("pipeline: the stream ended")
    node, seen = sender.capture_node(), deaths()
    await browser.call("Page.navigate", url="about:blank")
    await asyncio.sleep(1)
    subprocess.run(["pw-cli", "destroy", str(node)], capture_output=True, timeout=10)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and deaths() == seen:
        await asyncio.sleep(0.1)
    results.check("the sender notices a capture dying with no viewer", deaths() > seen)
    await browser.call("Page.navigate", url=sender.url + "/" + query)
    ok, shot = await browser.until(lambda s: s["path"] == "/" and s["outputs"] >= 10, 30)
    results.check("a capture that dies while kept with no viewer is replaced for the next one",
                  ok and sender.captures_started() == captures + 2,
                  f"{sender.captures_started() - captures} captures started" if ok else brief(shot))


async def browser_case(results, name, case, browser, sender, password):
    if case.get("match") and not (screen_state() or {}).get("name", "").startswith("HEADLESS-"):
        results.skip(name, "needs a headless Hyprland output: a real monitor's mode is not the test's to change")
        return
    await sender.start(case["sender"])
    await without_sign_in(results, sender)
    browser.page_errors.clear()
    await sign_in(results, browser, sender, password, case["query"])

    ok, shot = await browser.until(lambda s: s["outputs"] >= 10 and s["width"] > 0, 30)
    results.need("video frames arrive and decode", ok,
                 f"{shot['width']}x{shot['height']} {shot['codec']}" if ok else brief(shot))
    if case.get("hevc_fallback"):
        results.check("after HEVC failed to decode, the page asked for H.264 and got it",
                      shot["errors"] >= 3 and shot["codec"].startswith("avc1") and shot["reconnects"] >= 1,
                      f"{shot['errors']} decoder errors, then {shot['codec']}")
    ok, shot = await browser.until(lambda s: s["shown"] > 0, 10)
    results.check("decoded frames are presented by the video element", ok, brief(shot) if not ok else "")

    wanted = case["transport"]
    ok, shot = await browser.until(
        lambda s: s["transport"] == wanted and (wanted != "datagram" or s["datagram"]["framesIn"] > 0), 15)
    detail = f"{shot['datagram']['framesIn']} frames from datagrams" if ok and wanted == "datagram" else ""
    results.need(f"the host sends video over the {wanted} path", ok, detail if ok else brief(shot))
    if wanted == "datagram":
        results.check("the page passed the hashes the sender gave it to WebTransport (the sender's own certificate)",
                      bool(shot["hashes"]) and all(len(h) == 64 for h in shot["hashes"]), shot["hashes"])
    if case.get("rotation"):
        await rotation_checks(results, browser, shot)
    if case["query"] == "?e2e=no-webtransport":
        results.check("the page says that datagrams are unavailable",
                      bool(shot["datagramError"]) and "datagrams unavailable" in shot["meter"], shot["datagramError"])

    ok, shot = await browser.until(lambda s: s["flow"]["ackMs"] is not None and s["flow"]["unacked"] < 30
                                   and not s["flow"]["skipping"], 10)
    results.check("the page's acknowledgements reach the host's flow control", ok,
                  f"ack {shot['flow']['ackMs']} ms, {shot['flow']['unacked']} frames unacknowledged"
                  if shot.get("flow") else brief(shot))

    await key_frame_round_trip(results, browser)
    if not case.get("short"):
        await decoder_recovery(results, browser, lose_request=False)
        await decoder_recovery(results, browser, lose_request=True)
        await pointer_round_trip(results, browser, shot)

    if case.get("takeover"):
        await takeover(results, browser, sender, case["query"])
    if case.get("capture_dies"):
        await capture_dies(results, browser, sender, case["query"])
    if case.get("match"):
        await match_viewer(results, browser, sender)

    if case.get("reconnects"):
        captures = sender.captures_started()
        # The page's WebSocket closes while the page is kept from closing its datagram session: the host must end it.
        _, before = await browser.until(lambda s: True, 1)
        await browser.js("(() => { const t = window.__e2e; t.keepTransports = true; t.old = t.transports.at(-1);"
                         " t.sockets.at(-1).close(); })()")
        ended = False
        for _ in range(50):
            ended = await browser.js("window.__e2e.old.e2eEnded")
            if ended:
                break
            await asyncio.sleep(0.1)
        results.check("when the page's socket closes, the host ends its datagram session", ended)
        await browser.js("window.__e2e.keepTransports = false")
        ok, shot = await browser.until(
            lambda s: s["state"] == "connected" and s["transports"] > before["transports"]
            and s["datagram"]["open"] and s["datagram"]["framesIn"] >= 10 and s["transport"] == "datagram", 20)
        results.need("the page reconnects and is back on datagrams", ok, "" if ok else brief(shot))

        # A datagram session that takes 1.5 s to open, and the socket that offered it dropping meanwhile: when it
        # does open it belongs to a socket that is gone, and the page must close it instead of using it.
        count = shot["transports"]
        await browser.js("(() => { const t = window.__e2e; t.slowTransports = 1500; t.sockets.at(-1).close(); })()")
        ok, shot = await browser.until(lambda s: s["transports"] == count + 1, 10)
        await browser.js("window.__e2e.sockets.at(-1).close()")
        ok, shot = await browser.until(
            lambda s: s["state"] == "connected" and s["transports"] == count + 2 and s["datagram"]["open"]
            and s["datagram"]["framesIn"] >= 10 and s["transport"] == "datagram", 20)
        closes = await browser.js(f"window.__e2e.transports[{count}].e2eCloses")
        await browser.js("window.__e2e.slowTransports = 0")
        results.check("a datagram session that opens after its socket dropped is closed, not used",
                      ok and closes >= 1, f"closed by the page {closes} times" if ok else brief(shot))
        outages = await browser.js("window.heliostat.net.outages")
        results.check("the reconnects reuse the running capture", sender.captures_started() == captures,
                      f"{sender.captures_started() - captures} captures started; picture frozen for {outages} ms "
                      "(the page waits 500 ms before reconnecting)")

    if case.get("then") == "close-datagrams":
        _, before = await browser.until(lambda s: True, 1)
        await browser.js("window.__e2e.transports.at(-1).close()")
        ok, shot = await browser.until(
            lambda s: s["transport"] == "websocket" and s["outputs"] >= before["outputs"] + 30
            and not s["flow"]["skipping"], 15)
        results.check("when the datagram session closes, video carries on over the WebSocket", ok,
                      brief(shot) if not ok else "")
    elif case.get("then") == "restart":
        _, before = await browser.until(lambda s: True, 1)
        await sender.stop()
        ok, shot = await browser.until(lambda s: (s["state"] or "").startswith("connection lost"), 10)
        results.check("the page notices that the sender has gone", ok, shot.get("state"))
        await sender.start(case["sender"])
        ok, shot = await browser.until(
            lambda s: s["state"] == "connected" and s["reconnects"] > before["reconnects"]
            and s["outputs"] >= before["outputs"] + 10, 30)
        results.check("after the sender restarts the page reconnects and decodes again", ok,
                      f"{shot.get('reconnects')} reconnects" if ok else brief(shot))

    seconds, status = await sender.stop()
    results.check("the sender stops promptly with a viewer connected",
                  seconds is not None and seconds < 5 and status == 0,
                  f"{seconds:.1f} s, exit status {status}" if seconds is not None else "had to be killed")
    ok, shot = await browser.until(lambda s: "shutting down" in (s["state"] or ""), 5)
    results.check("the page shows why the connection ended", ok, shot.get("state"))
    results.check("no script error in the page", not browser.page_errors, "; ".join(browser.page_errors[:3]))
    log = sender.log()
    results.check("no traceback or crash in the sender's log", "Traceback" not in log and "Fatal Python" not in log,
                  "see the log" if "Traceback" in log or "Fatal Python" in log else "")


def nal_types(frame, hevc):
    """The NAL unit types in an Annex B access unit, in order."""
    types, i = [], 0
    while (i := frame.find(b"\x00\x00\x01", i)) != -1 and i + 3 < len(frame):
        types.append((frame[i + 3] >> 1) & 0x3f if hevc else frame[i + 3] & 0x1f)
        i += 3
    return types


async def scripted_case(results, name, case, sender, password):
    """A viewer in Python: sign in, read frames off the WebSocket, acknowledge them, read the stream's headers."""
    await sender.start(case["sender"])
    jar = aiohttp.CookieJar(unsafe=True)
    async with aiohttp.ClientSession(cookie_jar=jar, connector=aiohttp.TCPConnector(ssl=False)) as http:
        async with http.post(sender.url + "/login", data={"password": password}, allow_redirects=False) as response:
            results.need("the password signs in", response.status == 302, response.status)
        ws = await http.ws_connect(sender.url.replace("https", "wss") + "/ws?codecs=hevc,h264", origin=sender.url,
                                   max_msg_size=0)
        frames, first_key, reports = 0, None, []
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            try:
                message = await asyncio.wait_for(ws.receive(), 5)
            except asyncio.TimeoutError:
                break
            if message.type == aiohttp.WSMsgType.BINARY and message.data[0] == 1:
                frames += 1
                if first_key is None and message.data[1] & 1:
                    first_key = message.data[16:]
                await ws.send_str(json.dumps({"type": "ack", "id": int.from_bytes(message.data[4:8], "little")}))
            elif message.type == aiohttp.WSMsgType.TEXT:
                data = json.loads(message.data)
                if data.get("type") == "host":
                    reports.append(data)
            elif message.type != aiohttp.WSMsgType.BINARY:
                break
        await ws.close()
    results.need("HEVC frames arrive over the WebSocket", frames >= 10 and first_key is not None, f"{frames} frames")
    types = nal_types(first_key[:4096], hevc=True)
    results.check("the first key frame carries HEVC parameter sets (VPS, SPS, PPS) and an IDR picture",
                  all(t in types for t in (32, 33, 34)) and any(t in (19, 20) for t in types), f"NAL types {types[:8]}")
    flow = reports[-1].get("flow") if reports else None
    results.check("the acknowledgements reach the host's flow control",
                  bool(flow) and flow["ackMs"] is not None and flow["unacked"] < 30, flow)
    seconds, status = await sender.stop()
    results.check("the sender stops promptly", seconds is not None and seconds < 5 and status == 0,
                  f"{seconds:.1f} s, exit status {status}" if seconds is not None else "had to be killed")
    log = sender.log()
    results.check("no traceback or crash in the sender's log", "Traceback" not in log and "Fatal Python" not in log)


async def run(args):
    results = Results()
    names = args.cases or [name for name, case in CASES.items() if args.all or case.get("smoke")]
    va = have_va()
    chromium = args.chromium or next((shutil.which(n) for n in CHROMIUM_NAMES if shutil.which(n)), None)
    work = pathlib.Path(tempfile.mkdtemp(prefix="heliostat-e2e-"))
    password = secrets.token_urlsafe(18)   # a test password for this run only; never printed
    sender = Sender(work, free_port(), args.wayland_display or wayland_display())
    browser = None
    print(f"sender from {SRC} on {sender.url}, Wayland display {sender.display or '(none: input off)'}", flush=True)
    try:
        sender.set_password(password)
        for name in names:
            case = CASES[name]
            print(f"{name}", flush=True)
            if case.get("va") and (args.no_va or not va):
                results.skip(name, "--no-va" if args.no_va
                             else "no render node in /dev/dri, or no VA encoder in GStreamer")
                continue
            if not case.get("scripted") and chromium is None:
                results.check("Chromium is installed", False, "none of " + ", ".join(CHROMIUM_NAMES))
                continue
            screen = screen_state() if case.get("match") else None
            try:
                if case.get("scripted"):
                    await scripted_case(results, name, case, sender, password)
                    continue
                if browser is None:
                    # Chromium has to be told the HTTPS certificate when it starts, and the sender makes that
                    # certificate on its first start: so start the sender once, only to have it make one.
                    await sender.start(["--encoder", "x264"])
                    await sender.stop()
                    browser = Browser(work, chromium, spki_hash(sender.cert), args.chromium_flag)
                    await browser.start()
                await browser_case(results, name, case, browser, sender, password)
            except Failed:
                print(f"  (the rest of {name} was left out)", flush=True)
                for line in sender.trouble():
                    print(f"  sender: {line}", flush=True)
            except Exception as error:  # a broken test step is a failure of the run, not a crash of it
                results.check(f"{name} ran to its end", False, f"{type(error).__name__}: {error}")
            finally:
                await sender.stop()
                if screen is not None:
                    restore_screen(screen)      # the mode the case found
                if browser is not None:
                    # Left on the page, it would reconnect to the next case's sender (same port, still signed
                    # in) and, as the newest viewer, take the stream from that case's own viewer.
                    with contextlib.suppress(Exception):
                        await browser.call("Page.navigate", url="about:blank")
    finally:
        if browser is not None:
            with contextlib.suppress(Exception):
                await browser.stop()
            browser.kill()
        sender.kill()
        if args.keep:
            print(f"logs kept in {work}", flush=True)
        else:
            shutil.rmtree(work, ignore_errors=True)
    print(f"{results.passed} passed, {results.failed} failed, {results.skipped} skipped", flush=True)
    return 0 if results.failed == 0 and results.passed > 0 else 1


def main():
    parser = argparse.ArgumentParser(description="Heliostat end-to-end smoke test; see the top of this file.")
    parser.add_argument("cases", nargs="*", metavar="case", help="cases to run (default: the short run)")
    parser.add_argument("--all", action="store_true", help="run every case, not only the short run")
    parser.add_argument("--list", action="store_true", help="name the cases and exit; * marks the short run")
    parser.add_argument("--keep", action="store_true", help="keep the temporary directory with the logs")
    parser.add_argument("--chromium", default="", help="Chromium binary (default: the first found on PATH)")
    parser.add_argument("--chromium-flag", action="append", default=[], metavar="FLAG",
                        help="extra flag for Chromium, for example --chromium-flag=--no-sandbox")
    parser.add_argument("--no-va", action="store_true", help="leave out the cases that use the GPU encoder")
    parser.add_argument("--src", default="", help="directory with sender_ws.py and the page (default: ../src)")
    parser.add_argument("--wayland-display", default="",
                        help="compositor socket for input (default: $WAYLAND_DISPLAY, else the first one found)")
    args = parser.parse_args()
    if args.list:
        print("\n".join(f"{'*' if case.get('smoke') else ' '} {name}" for name, case in CASES.items()))
        return 0
    if args.src:
        global SRC
        SRC = pathlib.Path(args.src).resolve()
    unknown = [name for name in args.cases if name not in CASES]
    if unknown:
        parser.error(f"no such case: {', '.join(unknown)} (--list names them)")

    async def guarded():
        # SIGTERM ends the run the same way Ctrl+C does, so the cleanup still happens.
        task = asyncio.current_task()
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, task.cancel)
        return await run(args)

    try:
        return asyncio.run(guarded())
    except (KeyboardInterrupt, asyncio.CancelledError):
        print("interrupted; everything started was stopped", flush=True)
        return 130


if __name__ == "__main__":
    sys.exit(main())
