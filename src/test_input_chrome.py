#!/usr/bin/env python3
"""input.js in a real browser: headless Chromium is sent real mouse and key input through the DevTools protocol,
and the test reads what input.js would have sent the host.

test_input_page.mjs tests the same code under node, with the browser's rules for pointer events written into the
test. This one checks those rules against Chromium itself. Needs chromium and aiohttp; skipped without them.
`Chrome` here is also what test_audio_chrome.py uses.
"""
import asyncio
import functools
import http.server
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import threading
import unittest
import urllib.request

try:
    import aiohttp
except ImportError:
    aiohttp = None

HERE = pathlib.Path(__file__).parent
CHROMIUM = (os.environ.get("CHROMIUM") or shutil.which("chromium") or shutil.which("chromium-browser")
            or shutil.which("google-chrome"))
BTN_LEFT, BTN_RIGHT, KEY_LEFTSHIFT = 0x110, 0x111, 42

PAGE = """<!doctype html><meta charset=utf-8>
<style>body{margin:0} #video{position:absolute;left:0;top:0;width:800px;height:450px}
#controls{position:absolute;left:0;top:500px}</style>
<video id=video></video><div id=controls></div>
<script type=module>
window.heliostat = {};
window.sent = [];
const { setupInput } = await import('./input.js');
setupInput({ video: document.getElementById('video'), send: (m) => window.sent.push(m),
  controls: document.getElementById('controls') });
window.ready = true;
</script>"""


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_args):
        pass


class Chrome:
    """Headless Chromium showing pages from `directory`, driven through the DevTools protocol."""

    def __init__(self, directory, flags=()):
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0),
                                                      functools.partial(Quiet, directory=str(directory)))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}/"
        self.profile = tempfile.mkdtemp(prefix="heliostat-chrome-")
        self.process = subprocess.Popen(
            [CHROMIUM, "--headless=new", "--no-sandbox", "--disable-gpu", "--mute-audio", "--remote-debugging-port=0",
             f"--user-data-dir={self.profile}", "--window-size=1000,700", *flags, "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.session = None
        self.id = 0

    async def open(self):
        port_file = pathlib.Path(self.profile, "DevToolsActivePort")
        for _ in range(300):
            if port_file.exists() and port_file.read_text().strip():
                break
            await asyncio.sleep(0.05)
        port = port_file.read_text().split()[0]
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json") as answer:
            page = next(t for t in json.load(answer) if t["type"] == "page")
        self.session = aiohttp.ClientSession()
        self.ws = await self.session.ws_connect(page["webSocketDebuggerUrl"], max_msg_size=0)

    async def call(self, method, **params):
        self.id += 1
        await self.ws.send_json({"id": self.id, "method": method, "params": params})
        while True:
            message = json.loads((await self.ws.receive()).data)
            if message.get("id") == self.id:
                if "error" in message:
                    raise RuntimeError(f"{method}: {message['error']}")
                return message["result"]

    async def js(self, expression):
        result = await self.call("Runtime.evaluate", expression=expression, awaitPromise=True, returnByValue=True)
        if "exceptionDetails" in result:
            raise RuntimeError(result["exceptionDetails"].get("exception", {}).get("description", str(result)))
        return result["result"].get("value")

    async def goto(self, name):
        await self.call("Page.navigate", url=self.base + name)
        for _ in range(300):
            if await self.js("window.ready === true"):
                return
            await asyncio.sleep(0.05)
        raise RuntimeError("page did not load")

    async def mouse(self, kind, x, y, button="none", buttons=0):
        """kind: mousePressed, mouseReleased or mouseMoved. `button` is the one that changed, or for a move the one
        held; `buttons` is the set held after the event, as PointerEvent.buttons bits."""
        await self.call("Input.dispatchMouseEvent", type=kind, x=x, y=y, button=button, buttons=buttons, clickCount=1)

    async def key(self, kind, code, key, virtual_key):
        await self.call("Input.dispatchKeyEvent", type=kind, code=code, key=key, windowsVirtualKeyCode=virtual_key)

    async def close(self):
        if self.session:
            await self.session.close()
        self.process.terminate()
        self.process.wait()
        self.server.shutdown()
        self.server.server_close()
        shutil.rmtree(self.profile, ignore_errors=True)


class ChromeTest(unittest.TestCase):
    """One Chromium for the class. Subclasses give FILES (copied from src/ to the page's directory) and may add
    more with prepare()."""
    FILES = ()
    FLAGS = ()

    @classmethod
    def prepare(cls, directory):
        pass

    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory(prefix="heliostat-page-")
        for name in cls.FILES:
            shutil.copy(HERE / name, cls.directory.name)
        cls.prepare(pathlib.Path(cls.directory.name))
        cls.loop = asyncio.new_event_loop()
        cls.chrome = Chrome(cls.directory.name, cls.FLAGS)
        try:
            cls.go(cls.chrome.open())
        except BaseException:
            cls.tearDownClass()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.go(cls.chrome.close())
        cls.loop.close()
        cls.directory.cleanup()

    @classmethod
    def go(cls, coroutine):
        return cls.loop.run_until_complete(coroutine)


@unittest.skipUnless(CHROMIUM and aiohttp, "needs chromium and aiohttp")
class InputInChromeTest(ChromeTest):
    FILES = ("input.js",)

    @classmethod
    def prepare(cls, directory):
        (directory / "input_test.html").write_text(PAGE)

    def page(self):
        self.go(self.chrome.goto("input_test.html"))
        self.go(self.chrome.mouse("mouseMoved", 100, 100))

    def sent(self, kind):
        self.go(asyncio.sleep(0.2))
        messages = self.go(self.chrome.js(f"window.sent.filter((m) => m.type === '{kind}')"))
        return [(m.get("button", m.get("code")), m["down"]) for m in messages]

    def test_first_click_at_fractional_scale(self):
        self.go(self.chrome.goto("input_test.html"))
        try:
            self.go(self.chrome.call("Emulation.setDeviceMetricsOverride", width=1000, height=700,
                                     deviceScaleFactor=1.5, mobile=False))
            for x, y in ((1, 1), (798, 1), (400, 225), (1, 448), (798, 448)):
                self.go(self.chrome.js("window.sent.length = 0"))
                self.go(self.chrome.mouse("mousePressed", x, y, "left", 1))  # deliberately no mouseMoved
                self.go(self.chrome.mouse("mouseReleased", x, y, "left", 0))
                messages = self.go(self.chrome.js("window.sent"))
                down = messages.index({"type": "button", "button": BTN_LEFT, "down": True})
                self.assertGreater(down, 0)
                self.assertEqual(messages[down - 1], {"type": "pointer", "x": round(x * 1920 / 800),
                                                     "y": round(y * 1080 / 450)})
        finally:
            self.go(self.chrome.call("Emulation.clearDeviceMetricsOverride"))

    def test_second_button_while_the_first_is_held(self):
        # Chromium fires pointerdown for left, then only moves for right down and left up, then pointerup for right.
        # input.js used to send the host left down and right up, and left stayed down.
        self.page()
        mouse = self.chrome.mouse
        self.go(mouse("mousePressed", 100, 100, "left", 1))
        self.go(mouse("mousePressed", 100, 100, "right", 3))
        self.go(mouse("mouseReleased", 100, 100, "left", 2))
        self.go(mouse("mouseReleased", 100, 100, "right", 0))
        self.assertEqual(self.sent("button"),
                         [(BTN_LEFT, True), (BTN_RIGHT, True), (BTN_LEFT, False), (BTN_RIGHT, False)])

    def test_drag_that_ends_off_the_video_still_releases(self):
        # Without pointer capture Chromium sends the pointerup to what is under the pointer, not to the video.
        self.page()
        mouse = self.chrome.mouse
        self.go(mouse("mousePressed", 100, 100, "left", 1))
        self.go(mouse("mouseMoved", 300, 300, "left", 1))
        self.go(mouse("mouseMoved", 300, 600, "left", 1))          # below the video
        self.go(mouse("mouseReleased", 300, 600, "left", 0))
        self.assertEqual(self.sent("button"), [(BTN_LEFT, True), (BTN_LEFT, False)])

    def test_key_held_while_focus_moves_to_a_page_button_is_released(self):
        self.page()
        self.go(self.chrome.mouse("mousePressed", 100, 100, "left", 1))    # focus the video
        self.go(self.chrome.mouse("mouseReleased", 100, 100, "left", 0))
        self.go(self.chrome.key("rawKeyDown", "ShiftLeft", "Shift", 16))
        self.go(self.chrome.js("document.querySelector('#controls button').focus()"))
        self.go(self.chrome.key("keyUp", "ShiftLeft", "Shift", 16))
        self.assertEqual(self.sent("key"), [(KEY_LEFTSHIFT, True), (KEY_LEFTSHIFT, False)])

    def test_typing_at_a_page_button_stays_in_the_page(self):
        self.page()
        self.go(self.chrome.js("document.querySelector('#controls button').focus()"))
        self.go(self.chrome.key("rawKeyDown", "KeyA", "a", 65))
        self.go(self.chrome.key("keyUp", "KeyA", "a", 65))
        self.assertEqual(self.sent("key"), [])


if __name__ == "__main__":
    unittest.main()
