#!/usr/bin/env python3
"""Unit tests for capture_keeper.py, with a test picture in place of the screen cast (needs GStreamer, no desktop).

Run: python3 test_capture_keeper.py
"""
import types
import unittest

import gi

gi.require_version("Gst", "1.0")
from gi.repository import Gst  # noqa: E402

from capture_keeper import CaptureKeeper  # noqa: E402

Gst.init(None)
HAVE_X264 = Gst.ElementFactory.find("x264enc") is not None
ENCODER = "x264enc tune=zerolatency speed-preset=ultrafast key-int-max=3600" if HAVE_X264 else "identity"
BRANCH = ENCODER + " name=enc ! appsink name=sink sync=false async=false max-buffers=100 drop=true"


class TestKeeper(CaptureKeeper):
    """The keeper with a moving test picture for a source, and a count of how often a 'cast' was asked for."""

    def __init__(self):
        super().__init__(types.SimpleNamespace(capture="test"), "videoconvert", "video/x-raw,format=I420", 1000)

    def _source(self):
        return "videotestsrc name=src is-live=true pattern=ball ! video/x-raw,width=320,height=240,framerate=60/1"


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


if __name__ == "__main__":
    unittest.main()
