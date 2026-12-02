#!/usr/bin/env python3
"""Tests for the capture kept between viewers (sender_ws.Capture and SharedCapture).

SharedCaptureTest replaces the capture with a stand-in and checks when one is started, reused, let go of and
replaced. RelinkTest runs the real Capture on a live test source with GStreamer: viewers' encoders are linked in and
taken out again and again while frames flow, and the stream must neither stop nor stall. Needs PyGObject and
aiohttp, as the sender does (RelinkTest also x264enc); skipped where they are missing.
"""
import argparse
import asyncio
import threading
import time
import unittest
from unittest import mock

try:
    import sender_ws
    from gi.repository import Gst
except (ImportError, ValueError):  # no gi or aiohttp here (ValueError: no GStreamer typelib)
    sender_ws = None


class FakeCapture:
    made = []
    fail = None

    def __init__(self, args, loop, on_dead):
        self.on_dead, self.session, self.dead, self.stopped, self.linked = on_dead, None, False, 0, []
        FakeCapture.made.append(self)

    def start(self):
        if FakeCapture.fail:
            raise FakeCapture.fail

    def link(self, session, encode):
        self.linked.append(session)
        self.session = session

    def unlink(self, session):
        if self.session is session:
            self.session = None

    def stop(self):
        self.stopped += 1


class FakeSession:
    def __init__(self, loop):
        self.loop = loop


class FakeScreen:
    """screen_mode.HyprlandScreen: a screen that takes any mode, or with `error` one that cannot be set."""

    def __init__(self, events, error=None):
        self.events, self.error, self.mode = events, error, None

    def change(self, mode):
        if self.error:
            raise sender_ws.screen_mode.ScreenError(self.error)
        return None if mode == self.mode else mode

    def apply(self, mode):
        self.mode = mode
        self.events.append(f"screen set to {mode.width}x{mode.height}")
        return f"HEADLESS-2 {mode.width}x{mode.height}"


@unittest.skipIf(sender_ws is None, "the sender's modules are not installed here")
class SharedCaptureTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        FakeCapture.made, FakeCapture.fail = [], None
        patch = mock.patch.object(sender_ws, "Capture", FakeCapture)
        patch.start()
        self.addCleanup(patch.stop)

    def shared(self, linger):
        return sender_ws.SharedCapture(argparse.Namespace(capture_linger=linger))

    async def test_one_capture_for_viewers_one_after_another(self):
        shared, loop = self.shared(0.2), asyncio.get_running_loop()
        for _ in range(5):
            viewer = FakeSession(loop)
            capture = shared.acquire(viewer, "encoder")
            shared.release(viewer, capture)
            await asyncio.sleep(0.05)
        self.assertEqual(len(FakeCapture.made), 1, "reconnects within the linger reuse the capture")
        self.assertEqual(FakeCapture.made[0].stopped, 0)
        self.assertEqual(len(FakeCapture.made[0].linked), 5)
        await asyncio.sleep(0.3)
        self.assertEqual(FakeCapture.made[0].stopped, 1, "no viewer for the linger: let go of")
        self.assertIsNone(shared.capture)
        viewer = FakeSession(loop)
        shared.acquire(viewer, "encoder")
        self.assertEqual(len(FakeCapture.made), 2, "the next viewer starts a new one")

    async def test_takeover_keeps_the_capture_with_no_linger(self):
        # websocket() stops the old viewer, then starts the new one, with nothing awaited in between: even with
        # --capture-linger 0 the capture is not let go of in that gap.
        shared, loop = self.shared(0), asyncio.get_running_loop()
        old, new = FakeSession(loop), FakeSession(loop)
        capture = shared.acquire(old, "encoder")
        shared.release(old, capture)
        self.assertIs(shared.acquire(new, "encoder"), capture)
        await asyncio.sleep(0.05)
        self.assertEqual((len(FakeCapture.made), capture.stopped), (1, 0))
        shared.release(new, capture)
        await asyncio.sleep(0.05)
        self.assertEqual(capture.stopped, 1, "with linger 0 the last viewer leaving lets it go at once")

    async def test_a_capture_that_dies_is_replaced(self):
        shared, loop = self.shared(600), asyncio.get_running_loop()
        viewer = FakeSession(loop)
        capture = shared.acquire(viewer, "encoder")
        capture.dead = True
        capture.on_dead(capture)            # Capture.die: the pipeline stopped
        self.assertEqual(capture.stopped, 1)
        self.assertIsNone(shared.capture)
        shared.release(viewer, capture)     # the viewer's socket closes afterwards
        again = FakeSession(loop)
        self.assertIsNot(shared.acquire(again, "encoder"), capture)
        self.assertEqual(len(FakeCapture.made), 2)

    async def test_a_capture_that_died_with_no_viewer_is_replaced(self):
        shared, loop = self.shared(600), asyncio.get_running_loop()
        viewer = FakeSession(loop)
        capture = shared.acquire(viewer, "encoder")
        shared.release(viewer, capture)
        capture.dead = True                 # died while kept, its death not handled yet
        replacement = shared.acquire(FakeSession(loop), "encoder")
        self.assertIsNot(replacement, capture)
        self.assertEqual(capture.stopped, 1)

    async def test_a_capture_marked_dead_on_release_is_let_go_of(self):
        shared, loop = self.shared(600), asyncio.get_running_loop()
        viewer = FakeSession(loop)
        capture = shared.acquire(viewer, "encoder")
        capture.dead = True                 # Capture.unlink: the encoder did not let go of the stream
        shared.release(viewer, capture)
        self.assertEqual(capture.stopped, 1)
        self.assertIsNone(shared.capture)

    async def test_capture_that_cannot_start(self):
        shared, loop = self.shared(600), asyncio.get_running_loop()
        FakeCapture.fail = RuntimeError("Start: portal answered code 2")
        with self.assertRaisesRegex(RuntimeError, "code 2"):
            shared.acquire(FakeSession(loop), "encoder")
        self.assertIsNone(shared.capture)
        FakeCapture.fail = None
        shared.acquire(FakeSession(loop), "encoder")
        self.assertIsNotNone(shared.capture)

    async def test_viewer_with_another_window_gets_a_new_capture_on_the_new_mode(self):
        # A mode change ends a running capture's stream, so the kept capture is stopped before the screen is set
        # and the new one started after.
        shared, loop = self.shared(600), asyncio.get_running_loop()
        events = []
        shared.screen = FakeScreen(events)
        patch = mock.patch.object(FakeCapture, "start", lambda capture: events.append("capture started"))
        patch.start()
        self.addCleanup(patch.stop)
        mode = sender_ws.screen_mode.Mode(1920, 1080, 60, 1.0)
        first = FakeSession(loop)
        capture = shared.acquire(first, "encoder", mode)
        self.assertEqual(events, ["screen set to 1920x1080", "capture started"])
        shared.release(first, capture)
        again = FakeSession(loop)
        self.assertIs(shared.acquire(again, "encoder", mode), capture, "the same window: the capture is reused")
        shared.release(again, capture)
        self.assertIs(shared.acquire(FakeSession(loop), "encoder"), capture, "a page that asks for no mode")
        shared.release(shared.capture.session, capture)
        del events[:]
        resized = shared.acquire(FakeSession(loop), "encoder", mode._replace(width=2560, height=1440))
        self.assertIsNot(resized, capture)
        self.assertEqual(capture.stopped, 1)
        self.assertEqual(events, ["screen set to 2560x1440", "capture started"])
        self.assertEqual(len(FakeCapture.made), 2)

    async def test_screen_that_cannot_be_set_keeps_the_capture(self):
        shared, loop = self.shared(600), asyncio.get_running_loop()
        shared.screen = FakeScreen([], error="DP-1 is a real monitor")
        mode = sender_ws.screen_mode.Mode(1280, 720, 60, 1.0)
        with mock.patch("builtins.print") as said:
            for _ in range(3):
                viewer = FakeSession(loop)
                capture = shared.acquire(viewer, "encoder", mode)
                shared.release(viewer, capture)
        self.assertEqual((len(FakeCapture.made), capture.stopped), (1, 0))
        lines = [call.args[0] for call in said.call_args_list if call.args[0].startswith("screen:")]
        self.assertEqual(lines, ["screen: left as it is: DP-1 is a real monitor"], "said once, not per viewer")

    async def test_close_lets_go_at_once(self):
        shared, loop = self.shared(600), asyncio.get_running_loop()
        viewer = FakeSession(loop)
        capture = shared.acquire(viewer, "encoder")
        shared.close()
        self.assertEqual(capture.stopped, 0, "a viewer still connected keeps it until it leaves")
        shared.release(viewer, capture)
        await asyncio.sleep(0.05)
        self.assertEqual(capture.stopped, 1)


class Viewer:
    """A session as the capture sees it: counts frames in, and encoded frames out of its own encoder."""

    def __init__(self, loop):
        self.loop = loop
        # videotestsrc's pool hands out the same buffer again as soon as the encoder lets go of it, which would look
        # like a repeat (pipewiresrc holds its last buffer until a new frame replaces it): let repeats through.
        self.keepalive_ms = 0
        self.captured = self.samples = self.keys = 0
        self.first_is_key = None

    def on_captured(self, _pad, _info):
        self.captured += 1
        return Gst.PadProbeReturn.OK

    def stage_probe(self, *_args):
        return Gst.PadProbeReturn.OK

    def on_offered(self, *_args):
        return Gst.PadProbeReturn.OK

    def encoder(self):
        encode = Gst.parse_bin_from_description(sender_ws.ENCODE_PIPELINE.format(
            encoder="x264enc tune=zerolatency speed-preset=ultrafast key-int-max=3600",
            encoded_caps=sender_ws.ENCODED_CAPS["h264"].format(profile="constrained-baseline")), True)
        encode.get_by_name("sink").connect("new-sample", self.on_sample)
        return encode

    def on_sample(self, sink):
        sample = sink.emit("pull-sample")
        if sample is not None:
            key = not sample.get_buffer().has_flags(Gst.BufferFlags.DELTA_UNIT)
            if self.first_is_key is None:
                self.first_is_key = key
            self.samples += 1
            self.keys += key
        return Gst.FlowReturn.OK


class FakeInfo:
    def __init__(self, buffer):
        self.buffer, self.type = buffer, Gst.PadProbeType.BUFFER

    def get_buffer(self):
        return self.buffer


@unittest.skipIf(sender_ws is None, "the sender's modules are not installed here")
class RepeatTest(unittest.TestCase):
    """pipewiresrc repeats the screen every KEEPALIVE_TICK_MS; the viewer gets a repeat only as often as its own
    keepalive asks, a new frame always, and on connecting the screen as it is at once."""

    def setUp(self):
        self.clock = 100.0
        patch = mock.patch.object(sender_ws, "time", mock.Mock(monotonic=lambda: self.clock))
        patch.start()
        self.addCleanup(patch.stop)
        with mock.patch.object(sender_ws, "PortalCapture", mock.Mock):
            self.capture = sender_ws.Capture(argparse.Namespace(capture="portal"), None, None)
        self.viewer = Viewer(None)
        self.viewer.keepalive_ms = sender_ws.KEEPALIVE_MS

    def offer(self, buffer, after=0.0):
        self.clock += after
        return self.capture.on_captured(None, FakeInfo(buffer)) == Gst.PadProbeReturn.OK

    def test_repeats(self):
        screen = object()
        self.assertFalse(self.offer(screen), "no viewer: dropped")
        self.capture.session, self.capture.repeated_at = self.viewer, 0.0     # as Capture.link leaves them
        self.assertTrue(self.offer(screen, 0.125), "a viewer that connects gets the screen at once, repeat or not")
        for _ in range(7):      # steps a float adds up exactly
            self.assertFalse(self.offer(screen, 0.125), "repeats sooner than the viewer's keepalive")
        self.assertTrue(self.offer(screen, 0.125), "a repeat once the keepalive (1 s) is up")
        changed = object()
        self.assertTrue(self.offer(changed, 0.0625), "a new frame always")
        self.assertFalse(self.offer(changed, 0.125))
        self.viewer.keepalive_ms = sender_ws.KEEPALIVE_GATED_MS     # the frame gate asks for repeats sooner
        self.assertTrue(self.offer(changed, 0.125))
        self.assertEqual(self.viewer.captured, 4)
        self.assertEqual(sender_ws.KEEPALIVE_MS, 1000)


def have_x264():
    if sender_ws is None:
        return False
    Gst.init(None)
    return Gst.ElementFactory.find("x264enc") is not None and Gst.ElementFactory.find("videotestsrc") is not None


@unittest.skipUnless(have_x264(), "GStreamer with x264enc is not installed here")
class RelinkTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.loop = asyncio.get_running_loop()
        self.dead = []
        with mock.patch.object(sender_ws, "PortalCapture", mock.Mock):
            self.capture = sender_ws.Capture(argparse.Namespace(capture="portal"), self.loop, self.dead.append)
        self.errors = []
        # A live source at 200 frames a second stands in for pipewiresrc.
        self.capture.play("videotestsrc is-live=true pattern=ball name=src "
                          "! video/x-raw,width=320,height=240,framerate=200/1 "
                          "! videoconvert name=conv ! capsfilter name=raw caps=video/x-raw,format=I420")
        self.capture.pipe.get_bus().connect("message::error", lambda _bus, m: self.errors.append(m.parse_error()))
        self.glib = threading.Thread(target=self.run_glib, daemon=True)
        self.glib_loop = sender_ws.GLib.MainLoop()
        self.glib.start()
        self.addCleanup(self.glib_loop.quit)
        self.addCleanup(self.capture.stop)

    def run_glib(self):
        self.glib_loop.run()

    async def frames(self, viewer, count, seconds=5):
        deadline = time.monotonic() + seconds
        while viewer.samples < count and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        return viewer.samples

    async def test_viewers_come_and_go_while_frames_flow(self):
        for round_ in range(40):
            viewer = Viewer(self.loop)
            self.capture.link(viewer, viewer.encoder())
            self.assertGreaterEqual(await self.frames(viewer, 3), 3, f"round {round_}: no frames to the viewer")
            self.assertTrue(viewer.first_is_key, f"round {round_}: the first frame is not a key frame")
            self.capture.unlink(viewer)
            self.assertFalse(self.capture.dead)
            seen = viewer.samples
            await asyncio.sleep(0.02 if round_ % 2 else 0)    # back at once, or after a moment
            self.assertLessEqual(viewer.samples - seen, 0, "frames after the viewer left")
        await asyncio.sleep(0.1)
        self.assertEqual(self.errors, [], "the stream stopped")
        self.assertEqual(self.dead, [])
        self.assertEqual(self.capture.pipe.get_state(0)[1], Gst.State.PLAYING)

    async def test_linking_an_encoder_does_not_renegotiate_the_source(self):
        # A reconfigure event reaching pipewiresrc renegotiates the PipeWire stream, and with it the compositor's
        # buffers: what this capture is kept to avoid.
        reached = []

        def upstream(_pad, info):
            if info.get_event().type == Gst.EventType.RECONFIGURE:
                reached.append(info.get_event())
            return Gst.PadProbeReturn.OK
        self.capture.pipe.get_by_name("src").get_static_pad("src").add_probe(Gst.PadProbeType.EVENT_UPSTREAM,
                                                                            upstream)
        for _ in range(3):
            viewer = Viewer(self.loop)
            self.capture.link(viewer, viewer.encoder())
            self.assertGreaterEqual(await self.frames(viewer, 3), 3)
            self.capture.unlink(viewer)
        self.assertEqual(reached, [])

    async def test_no_viewer_no_frames_past_the_source(self):
        viewer = Viewer(self.loop)
        self.capture.link(viewer, viewer.encoder())
        await self.frames(viewer, 3)
        self.capture.unlink(viewer)
        captured = viewer.captured
        await asyncio.sleep(0.2)
        self.assertEqual(viewer.captured, captured, "frames are dropped at the source with nobody watching")
        self.assertEqual(self.errors, [])

    async def test_capture_dies_with_a_viewer(self):
        viewer = Viewer(self.loop)
        viewer.end = mock.Mock()
        self.capture.link(viewer, viewer.encoder())
        await self.frames(viewer, 3)
        self.capture.pipe.get_by_name("src").send_event(Gst.Event.new_eos())
        deadline = time.monotonic() + 5
        while not self.dead and time.monotonic() < deadline:
            await asyncio.sleep(0.02)
        self.assertEqual(self.dead, [self.capture])
        viewer.end.assert_called_once_with("the host's capture ended")


if __name__ == "__main__":
    unittest.main()
