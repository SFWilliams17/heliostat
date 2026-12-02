#!/usr/bin/env python3
"""audio.js and audio-worklet.js in a real browser: headless Chromium decodes real Opus packets (made by
audio_stream.py from a test tone) with WebCodecs and plays them through the real worklet, with its sound muted.

test_audio_page.mjs tests the same code under node with stand-ins for the decoder and the audio clock. This one
checks it against Chromium itself. Needs chromium, aiohttp, PyGObject and GStreamer's Opus plugin; skipped without.
"""
import asyncio
import base64
import json
import time
import unittest

try:
    import audio_stream
    from test_audio_stream import HAVE_OPUS, TONE
    from test_input_chrome import CHROMIUM, ChromeTest, aiohttp
    READY = bool(CHROMIUM and aiohttp and HAVE_OPUS)
except ImportError:
    ChromeTest, READY = unittest.TestCase, False

PAGE = """<!doctype html><meta charset=utf-8><body>
<script type=module>
window.heliostat = {};
const { createAudio } = await import('./audio.js');
const packets = (await (await fetch('packets.json')).json()).map((p) => Uint8Array.from(atob(p), (c) => c.charCodeAt(0)));
window.thrown = [];
window.start = () => { window.audio = createAudio({ send() {} }); };
// Feed `count` packets numbered from `seq`, one every `everyMs` (0: all at once).
window.feed = (seq, count, everyMs = 10, timestamp = (s) => s * 10000) => new Promise((resolve) => {
  let i = 0;
  const one = () => {
    const s = seq + i;
    try { window.audio.onPacket(s, timestamp(s), packets[s % packets.length], false); }
    catch (e) { window.thrown.push(String(e)); }
    i++;
  };
  if (!everyMs) { while (i < count) one(); resolve(); return; }
  const started = performance.now();
  const timer = setInterval(() => {
    while (i < count && performance.now() - started >= i * everyMs) one();
    if (i >= count) { clearInterval(timer); resolve(); }
  }, 2);
});
window.ready = true;
</script>"""


def tone_packets(count=200):
    """Opus packets of a test tone, made by AudioStream itself."""
    Gst = audio_stream.Gst
    Gst.init(None)
    real = audio_stream.PIPELINE
    audio_stream.PIPELINE = TONE
    try:
        got = []
        stream = audio_stream.AudioStream(lambda _seq, _ts, payload: got.append(payload))
        stream.start()
        deadline = time.monotonic() + 10
        while len(got) < count and time.monotonic() < deadline:
            time.sleep(0.02)
        stream.stop()
    finally:
        audio_stream.PIPELINE = real
    return got[:count]


class AudioPage(ChromeTest):
    FILES = ("audio.js", "audio-worklet.js")

    @classmethod
    def prepare(cls, directory):
        packets = tone_packets()
        assert len(packets) == 200, "the test tone pipeline made no packets"
        (directory / "packets.json").write_text(json.dumps([base64.b64encode(p).decode() for p in packets]))
        (directory / "audio_test.html").write_text(PAGE)

    def setUp(self):
        self.go(self.chrome.goto("audio_test.html"))
        self.go(self.chrome.js("window.start()"))
        self.go(asyncio.sleep(0.5))                 # the worklet module and the decoder

    def stats(self):
        return self.go(self.chrome.js("JSON.parse(JSON.stringify(window.audio.stats))"))

    def feed(self, seq, count, every_ms=10, timestamp="(s) => s * 10000"):
        self.go(self.chrome.js(f"window.feed({seq}, {count}, {every_ms}, {timestamp})"))

    def assert_delay_bounded(self, stats):
        # The worklet's own bound: the target, the 20 ms it lets build before trimming, and a packet or two landing.
        self.assertLessEqual(stats["targetMs"], 150, stats)
        self.assertLessEqual(stats["bufferedMs"], stats["targetMs"] + 20 + 25, stats)


@unittest.skipUnless(READY, "needs chromium, aiohttp, PyGObject and GStreamer's Opus plugin")
class AudioInChromeTest(AudioPage):
    FLAGS = ("--autoplay-policy=no-user-gesture-required",)

    def test_real_packets_are_decoded_and_played(self):
        self.assertEqual(self.stats()["state"], "running")
        self.feed(1, 300)
        stats = self.stats()
        self.assertEqual((stats["decoded"], stats["errors"], stats["skipped"]), (300, 0, 0), stats)
        self.assertTrue(stats["playing"], stats)
        self.assert_delay_bounded(stats)

    def test_stream_that_starts_again_at_one_is_played(self):
        # What a reconnect does: the host makes a new stream numbered from 1, the page is the same one.
        self.feed(1, 80)
        before = self.stats()
        self.go(self.chrome.js("window.audio.resetSession()"))
        self.feed(1, 200)
        stats = self.stats()
        self.assertEqual(stats["decoded"] - before["decoded"], 200, stats)
        self.assertEqual((stats["restarts"], stats["late"]), (1, 0), stats)
        self.assertTrue(stats["playing"], stats)

    def test_packet_chromium_refuses_costs_only_that_packet(self):
        self.feed(1, 20)
        self.feed(21, 1, 0, "() => NaN")            # EncodedAudioChunk throws a TypeError for this timestamp
        self.feed(22, 50)
        stats = self.stats()
        self.assertEqual(self.go(self.chrome.js("window.thrown")), [])
        self.assertEqual((stats["decoded"], stats["errors"]), (70, 1), stats)
        self.assertIn("EncodedAudioChunk", stats["lastError"])

    def test_burst_after_a_stall_does_not_leave_delay_behind(self):
        self.feed(1, 100)
        self.go(asyncio.sleep(3))                   # nothing arrives
        self.feed(101, 300, 0)                      # then all 3 s at once, as a WebSocket catching up delivers it
        self.feed(401, 150)
        stats = self.stats()
        self.assertEqual(stats["decoded"], 550, stats)
        self.assertGreater(stats["trimmedMs"] + stats["overflowMs"], 2500, stats)
        self.assert_delay_bounded(stats)


@unittest.skipUnless(READY, "needs chromium, aiohttp, PyGObject and GStreamer's Opus plugin")
class AudioBeforeTheFirstClickTest(AudioPage):
    """Chromium's default: no sound until the viewer clicks or presses a key on the page."""

    def test_sound_that_arrived_while_suspended_is_not_played_late(self):
        self.assertEqual(self.stats()["state"], "suspended")
        self.feed(1, 3000, 0)                       # 30 s of sound while the page waits for a click
        self.go(self.chrome.mouse("mousePressed", 50, 50, "left", 1))
        self.go(self.chrome.mouse("mouseReleased", 50, 50, "left", 0))
        self.feed(3001, 200)
        stats = self.stats()
        self.assertEqual(stats["state"], "running", stats)
        self.assertTrue(stats["playing"], stats)
        # The old sound was dropped, not queued: by the buffer while suspended, or trimmed as soon as it ran.
        self.assertGreater(stats["overflowMs"] + stats["trimmedMs"], 25000, stats)
        self.assert_delay_bounded(stats)


if __name__ == "__main__":
    unittest.main()
