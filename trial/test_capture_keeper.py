#!/usr/bin/env python3
"""Unit tests for capture_keeper.py, with a test picture in place of the screen cast (needs GStreamer, no desktop).

Run: python3 test_capture_keeper.py
"""
import types
import unittest

import gi

gi.require_version("Gst", "1.0")
from gi.repository import Gst  # noqa: E402

from capture_keeper import CaptureKeeper, caps_size  # noqa: E402

Gst.init(None)
HAVE_X264 = Gst.ElementFactory.find("x264enc") is not None
ENCODER = "x264enc tune=zerolatency speed-preset=ultrafast key-int-max=3600" if HAVE_X264 else "identity"
BRANCH = ENCODER + " name=enc ! appsink name=sink sync=false async=false max-buffers=100 drop=true"


class TestKeeper(CaptureKeeper):
    """The keeper with a moving test picture for a source, and a count of how often a 'cast' was asked for."""

    def __init__(self):
        super().__init__(types.SimpleNamespace(capture="test"), "videoconvert", "video/x-raw,format=I420", 1000)

    def _source(self):
        return ("videotestsrc name=src is-live=true pattern=ball "
                "! capsfilter name=size caps=video/x-raw,width=320,height=240,framerate=60/1")


class Viewer:
    def __init__(self, keeper):
        self.keeper = keeper
        self.pipe, self.branch, self.generation = keeper.attach(BRANCH)
        self.sink = self.branch.get_by_name("sink")
        keeper.start(self.branch)

    def frames(self, count, timeout_s=5):
        """Pull this many encoded frames; returns them (fewer if they do not come in time)."""
        got = []
        while len(got) < count:
            sample = self.sink.emit("try-pull-sample", timeout_s * Gst.SECOND)
            if sample is None:
                break
            got.append(sample.get_buffer())
        return got

    def leave(self):
        self.keeper.detach(self.branch)


class CaptureKeeperTest(unittest.TestCase):
    def setUp(self):
        self.keeper = TestKeeper()

    def tearDown(self):
        self.keeper.close()

    def errors(self):
        bus = self.keeper.pipe.get_bus()
        found = []
        while (message := bus.pop_filtered(Gst.MessageType.ERROR)) is not None:
            found.append(message.parse_error()[0].message)
        return found

    def test_no_cast_before_the_first_viewer(self):
        self.assertEqual(self.keeper.casts_opened, 0)
        self.assertIsNone(self.keeper.pipe)

    def test_one_cast_serves_viewer_after_viewer(self):
        asked = []  # "reconfigure" events that reach the source: pipewiresrc would drop the cast and reconnect

        def note(_pad, info):
            if info.get_event().type == Gst.EventType.RECONFIGURE:
                asked.append(1)
            return Gst.PadProbeReturn.OK

        for round_ in range(12):
            viewer = Viewer(self.keeper)
            if round_ == 0:
                self.keeper.src.get_static_pad("src").add_probe(Gst.PadProbeType.EVENT_UPSTREAM, note)
            self.assertEqual(len(viewer.frames(5)), 5)
            viewer.leave()
            self.assertTrue(self.keeper.gate.get_property("drop"), "frames are thrown away with no viewer")
            self.assertEqual(self.keeper.pipe.get_state(Gst.SECOND)[1], Gst.State.PLAYING, "the cast keeps running")
        self.assertEqual(self.keeper.casts_opened, 1)
        self.assertEqual(self.errors(), [])
        self.assertFalse(self.keeper.broken)
        self.assertEqual(asked, [], "viewers coming and going must not make the source renegotiate")

    @unittest.skipUnless(HAVE_X264, "needs x264enc")
    def test_every_viewer_starts_with_a_key_frame(self):
        for _ in range(3):
            viewer = Viewer(self.keeper)
            first = viewer.frames(3)[0]
            self.assertFalse(first.has_flags(Gst.BufferFlags.DELTA_UNIT))
            viewer.leave()

    def test_two_viewers_share_the_cast(self):
        one, two = Viewer(self.keeper), Viewer(self.keeper)
        self.assertEqual(len(one.frames(5)), 5)
        self.assertEqual(len(two.frames(5)), 5)
        one.leave()
        self.assertFalse(self.keeper.gate.get_property("drop"), "a viewer is still there")
        two.frames(100, timeout_s=0)  # empty what queued up meanwhile
        self.assertEqual(len(two.frames(5)), 5, "the other viewer keeps its picture")
        two.leave()
        self.assertEqual(self.keeper.casts_opened, 1)
        self.assertEqual(self.errors(), [])

    def test_a_dead_cast_is_replaced_for_the_next_viewer(self):
        old = Viewer(self.keeper)
        old.frames(2)
        self.keeper.give_up(old.generation)
        self.assertTrue(self.keeper.stale(old.generation))
        new = Viewer(self.keeper)
        self.assertEqual(self.keeper.casts_opened, 2)
        self.assertEqual(len(new.frames(5)), 5)
        self.assertTrue(self.keeper.stale(old.generation))
        self.assertFalse(self.keeper.stale(new.generation))
        old.leave()  # its encoder belonged to the old cast: must not disturb the new one
        self.assertEqual(len(new.frames(5)), 5)
        self.keeper.give_up(old.generation)  # a late complaint about the old cast
        self.assertFalse(self.keeper.stale(new.generation))
        new.leave()

    def test_a_pipeline_that_cannot_be_built_ends_its_cast_and_opens_no_more(self):
        stopped = []

        class Missing(TestKeeper):
            def __init__(self):
                CaptureKeeper.__init__(self, types.SimpleNamespace(capture="test"), "no-such-element-here",
                                       "video/x-raw", 1000)

            def _source(self):
                self.capture = types.SimpleNamespace(stop=lambda: stopped.append(1))
                return TestKeeper._source(self)

        keeper = Missing()
        with self.assertRaises(RuntimeError):
            keeper.attach(BRANCH)
        self.assertEqual(stopped, [1], "the cast that no pipeline read from is ended")
        self.assertIsNone(keeper.capture)
        with self.assertRaises(RuntimeError):
            keeper.attach(BRANCH)
        self.assertEqual(stopped, [1], "and no second cast is opened")

    def test_a_cast_that_breaks_before_any_picture_is_not_reopened_at_once(self):
        class NoPicture(TestKeeper):
            def _source(self):   # a cast that never delivers, as one whose converter cannot negotiate
                return TestKeeper._source(self) + " ! valve drop=true"

        keeper = NoPicture()
        try:
            viewer = Viewer(keeper)
            self.assertEqual(viewer.frames(1, timeout_s=1), [])
            keeper.give_up(viewer.generation)
            with self.assertRaises(RuntimeError):   # waits 2 s before the next cast
                keeper.attach(BRANCH)
            self.assertEqual(keeper.casts_opened, 1)
            self.assertEqual(keeper.quick_breaks, 1)
        finally:
            keeper.close()

    def test_keepalive_follows_the_most_demanding_viewer(self):
        one, two = Viewer(self.keeper), Viewer(self.keeper)
        src = self.keeper.src
        self.keeper.set_keepalive(one.branch, 16)
        self.keeper.set_keepalive(two.branch, 1000)
        self.assertEqual(src.get_property("keepalive-time") if src.find_property("keepalive-time") else 16, 16)
        three = Viewer(self.keeper)   # a viewer joining no longer resets everyone to the default
        self.assertEqual(self.keeper.keepalives[one.branch], 16)
        one.leave()
        self.assertNotIn(one.branch, self.keeper.keepalives)
        two.leave()
        three.leave()

    def test_viewers_follow_a_new_size_of_the_same_cast(self):
        """What the portal does when the desktop's screen changes size (resize.py): new caps on the same stream."""
        sizes = []
        self.keeper.size_listeners.append(lambda w, h: sizes.append((w, h)))
        one, two = Viewer(self.keeper), Viewer(self.keeper)
        self.assertEqual(len(one.frames(3)), 3)
        self.keeper.pipe.get_by_name("size").set_property(
            "caps", Gst.Caps.from_string("video/x-raw,width=640,height=360,framerate=60/1"))
        for viewer in (one, two):
            frames = viewer.frames(60)
            self.assertEqual(len(frames), 60, "the picture goes on through the change")
        self.assertEqual(sizes, [(320, 240), (640, 360)])
        self.assertEqual(self.keeper.size, (640, 360))
        caps = two.sink.get_static_pad("sink").get_current_caps()
        self.assertEqual(caps_size(caps), (640, 360), "the encoder works at the new size")
        if HAVE_X264:
            sample = two.sink.emit("try-pull-sample", 2 * Gst.SECOND)
            self.assertIsNotNone(sample)
        self.assertEqual(self.keeper.casts_opened, 1, "no new cast")
        self.assertEqual(self.errors(), [])
        self.assertFalse(self.keeper.broken)
        one.leave()
        two.leave()

    def test_caps_size(self):
        self.assertEqual(caps_size(Gst.Caps.from_string("video/x-raw,format=NV12,width=1366,height=768")), (1366, 768))
        self.assertEqual(caps_size(Gst.Caps.from_string(
            "video/x-raw,max-width=10,width=2560,max-height=10,height=1440")), (2560, 1440))
        self.assertIsNone(caps_size(Gst.Caps.from_string("video/x-raw")))
        self.assertIsNone(caps_size(None))


if __name__ == "__main__":
    unittest.main()
