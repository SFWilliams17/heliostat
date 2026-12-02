#!/usr/bin/env python3
"""Tests for the sender's Session with the capture, the pipeline and the socket replaced by stand-ins.

They cover what a real stream rarely shows: messages from the page that are wrong, key frame requests that repeat,
a datagram session that dies with frames unacknowledged, a pipeline that stops. Needs PyGObject and aiohttp, as the
sender does; skipped where they are missing.
"""
import argparse
import asyncio
import unittest
from unittest import mock

try:
    import sender_ws
    import start_rate
except (ImportError, ValueError):  # no gi or aiohttp here (ValueError: no GStreamer typelib)
    sender_ws = None


class FakeSocket:
    def __init__(self):
        self.texts, self.closed = [], None

    async def send_str(self, text):
        self.texts.append(text)

    async def close(self, code=1000, message=b""):
        self.closed = (code, message)


class FakeInput:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        return lambda *args: self.calls.append((name, *args))


class FakeGLib:
    """Runs idle callbacks at once and keeps timers for the test to fire."""

    def __init__(self):
        self.timers = []

    def idle_add(self, function, *args):
        function(*args)

    def timeout_add(self, ms, function, *args):
        self.timers.append((ms, function))
        return len(self.timers)

    def source_remove(self, _id):
        pass


def make_args(**changes):
    args = argparse.Namespace(codec="h264", capture="portal", bitrate=8000, min_bitrate=500, adapt=True,
                              encoder="x264", frame_gate=True, bitrate_correction=True, capture_linger=600)
    vars(args).update(changes)
    return args


@unittest.skipIf(sender_ws is None, "the sender's modules are not installed here")
class SessionTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.glib = FakeGLib()
        self.clock = 1000.0
        # The sender's own view of the clock only: the event loop keeps the real one.
        clock = mock.Mock(monotonic=lambda: self.clock, monotonic_ns=lambda: int(self.clock * 1e9))
        for patch in (mock.patch.object(sender_ws, "PortalCapture", mock.Mock),
                      mock.patch.object(sender_ws, "RATE_MEMORY", start_rate.RateMemory()),
                      mock.patch.object(sender_ws, "GLib", self.glib),
                      mock.patch.object(sender_ws, "time", clock)):
            patch.start()
            self.addCleanup(patch.stop)

    def session(self, **changes):
        session = sender_ws.Session(FakeSocket(), asyncio.get_running_loop(), make_args(**changes))
        session.input = FakeInput()
        self.key_requests = 0

        def count():
            self.key_requests += 1
        session.request_key_frame = count
        return session

    # Where a stream starts (start_rate.py)

    def encoder_description(self, **changes):
        """The encoder description a session builds on start(), with GStreamer and the shared capture replaced."""
        defaults = dict(audio=False, input="none", preset="superfast", x264="", convert="", caps="",
                        format="I420", profile="constrained-baseline")
        session = self.session(**{**defaults, **changes})
        session.captures = mock.Mock()
        session.captures.acquire.return_value.size = (1920, 1080)
        with mock.patch.object(sender_ws.Gst, "parse_bin_from_description") as launch:
            session.start()
        return session, launch.call_args.args[0]

    def settle(self, session, kbps, seconds):
        """The session sends and is acknowledged for this long with flow control's target at kbps."""
        session.flow.target_kbps = session.target_kbps = kbps
        session.flow.on_send(1, 1000, now=self.clock)
        session.flow.on_ack(1, now=self.clock + 0.01)
        for _ in range(int(seconds * 4)):
            self.clock += 0.25
            session.adapt()

    async def test_va_overrides_replace_defaults_instead_of_setting_properties_twice(self):
        _, desc = self.encoder_description(encoder="va", x264="rate-control=cqp qpi=20 qpp=20 target-usage=1")
        for words in ("rate-control=cqp", "qpi=20", "qpp=20", "target-usage=1"):
            self.assertIn(words + " ", desc)
        for name in ("rate-control", "target-usage"):
            self.assertEqual(desc.count(name + "="), 1)
        self.assertNotIn("bitrate=", desc, "a constant-QP run sets no bitrate")

    async def test_a_constant_qp_encoder_has_no_gate_trim_or_bitrate_changes(self):
        session = self.session(encoder="va", x264="rate-control=cqp qpi=20 qpp=20")
        self.assertFalse(session.constant_bitrate)
        self.assertIsNone(session.gate)
        self.assertFalse(session.trim_wanted)
        self.assertIsNotNone(session.flow, "flow control can still skip frames")
        session.encoder = mock.Mock()
        session.set_encoder_bitrate()
        session.encoder.set_property.assert_not_called()
        cbr = self.session(encoder="va")
        self.assertTrue(cbr.constant_bitrate)
        self.assertIsNotNone(cbr.gate)

    def test_encoder_properties_refuse_a_name_twice_and_a_bitrate_with_cqp(self):
        for extra in ("target-usage=4 target-usage=1", "rate-control=cqp bitrate=5000", "qpi"):
            with self.assertRaises(ValueError, msg=extra):
                sender_ws.encoder_properties("va", "hevc", 8000, "superfast", extra)
        _element, properties = sender_ws.encoder_properties("va", "hevc", 8000, "superfast", "target-usage=4")
        self.assertEqual((properties["rate-control"], properties["bitrate"], properties["target-usage"]),
                         ("cbr", 8000, 4))

    async def test_a_skipped_frame_is_encoded_but_has_no_transport_handoff(self):
        assert sender_ws is not None
        session = self.session(encoder="va", adapt=False, bitrate_correction=False)
        session.pending = sender_ws.MAX_PENDING_SENDS
        sink = mock.Mock()
        buffer = sink.emit.return_value.get_buffer.return_value
        buffer.pts = 30_000_000
        session.pipe = mock.Mock()
        session.pipe.get_clock.return_value.get_time.return_value = 55_000_000
        session.pipe.get_base_time.return_value = 20_000_000
        segment = sink.get_static_pad.return_value.get_sticky_event.return_value.parse_segment.return_value
        segment.to_running_time.return_value = buffer.pts
        buffer.has_flags.return_value = True  # delta frame
        buffer.get_size.return_value = 100
        session.encoder = mock.Mock()
        session.encoder.get_property.side_effect = {"rate-control": "cqp", "target-usage": 1,
                                                    "bitrate": 8000, "qpi": 20, "qpp": 20}.__getitem__
        session.on_sample(sink)
        self.assertEqual(session.stage_ms, {"encoded": [5]})
        self.assertEqual((session.dropped, session.frame_id), (1, 0))
        self.assertEqual((session.encoder_properties or {}).get("rate-control"), "cqp")
        buffer.map.assert_not_called()

    async def test_only_successful_transport_handoffs_contribute_samples(self):
        session = self.session()
        captured = int(self.clock * 1e9) - 7_000_000
        session.pending = 3
        for state in ("ok", "failed", "cancelled"):
            f = asyncio.get_running_loop().create_future()
            if state == "ok":
                f.set_result(None)
            elif state == "failed":
                f.set_exception(ConnectionError())
            else:
                f.cancel()
            session.on_sent(f, captured)
        self.assertEqual(session.pending, 0)
        for ok in (False, True):
            dt = mock.Mock()
            dt.send_frame.return_value = ok
            session.send_datagram_frame(dt, 1, b"frame", True, 0, captured)
        self.assertEqual(session.stage_ms["handoff"], [7, 7])

    async def test_the_first_stream_starts_at_a_quarter_of_the_maximum(self):
        session = self.session(bitrate=16000)
        self.assertEqual((session.flow.target_kbps, session.target_kbps, session.level_kbps, session.given_kbps),
                         (4000, 4000, 4000, 4000))
        self.assertEqual(self.session(bitrate=8000).flow.target_kbps, 2000, "not below 2000")
        self.assertEqual(self.session(bitrate=1500).flow.target_kbps, 1500, "and not above the maximum")
        self.assertEqual(self.session(bitrate=16000, adapt=False).target_kbps, 16000, "fixed: the figure asked for")

    async def test_the_encoder_starts_at_the_same_figure(self):
        _session, description = self.encoder_description(bitrate=16000)
        self.assertIn("bitrate=4000 ", description)
        sender_ws.RATE_MEMORY.remember(6500, self.clock)
        _session, description = self.encoder_description(bitrate=16000)
        self.assertIn("bitrate=6500 ", description)

    async def test_the_va_encoder_and_the_frame_gate_start_in_step(self):
        session = self.session(bitrate=16000, encoder="va")
        self.assertEqual((session.target_kbps, session.gate.target_kbps), (4000, 4000))
        self.assertEqual((session.level_kbps, session.gate.level_kbps, session.given_kbps), (8000, 8000, 8000),
                         "the level is room to rise, as the gate itself would set it")
        self.assertIsNone(session.gate.update(4000, self.clock), "and the first tick does not restart the encoder")
        _session, description = self.encoder_description(bitrate=16000, encoder="va")
        self.assertIn("bitrate=8000 ", description)
        sender_ws.RATE_MEMORY.remember(12000, self.clock)
        session = self.session(bitrate=16000, encoder="va")
        self.assertEqual((session.target_kbps, session.level_kbps), (12000, 16000))

    async def test_a_reconnecting_viewer_starts_where_the_last_session_ended(self):
        first = self.session(bitrate=16000)
        self.settle(first, 6500, 11)
        first.stop()
        second = self.session(bitrate=16000)
        self.assertEqual((second.flow.target_kbps, second.target_kbps, second.level_kbps), (6500, 6500, 6500))

    async def test_a_figure_is_kept_for_ten_minutes(self):
        first = self.session(bitrate=16000)
        self.settle(first, 6500, 11)
        first.stop()
        self.clock += start_rate.REMEMBER_SECONDS - 1
        self.assertEqual(self.session(bitrate=16000).target_kbps, 6500)
        self.clock += 2
        self.assertEqual(self.session(bitrate=16000).target_kbps, 4000, "too old: the first-stream rule again")

    async def test_a_session_that_has_not_settled_leaves_nothing(self):
        short = self.session(bitrate=16000)
        self.settle(short, 6500, 9)
        self.assertEqual(self.session(bitrate=16000).target_kbps, 4000, "nine seconds is not ten")
        silent = self.session(bitrate=16000)    # the page never acknowledged anything
        silent.flow.target_kbps = silent.target_kbps = 9000
        for _ in range(60):
            self.clock += 0.25
            silent.adapt()
        self.assertEqual(self.session(bitrate=16000).target_kbps, 4000)

    async def test_a_link_that_fails_at_the_end_is_not_what_the_next_session_starts_at(self):
        session = self.session(bitrate=16000)
        self.settle(session, 12000, 11)
        session.flow.target_kbps = session.target_kbps = 500    # the laptop's lid closed: flow control cut it
        for _ in range(36):                                     # and the heartbeat took 9 s to notice
            self.clock += 0.25
            session.adapt()
        session.stop()
        self.assertEqual(self.session(bitrate=16000).target_kbps, 12000)

    async def test_a_link_that_stays_worse_is_remembered_as_it_is(self):
        session = self.session(bitrate=16000)
        self.settle(session, 12000, 11)
        session.flow.target_kbps = session.target_kbps = 3000
        for _ in range(48):                                     # twelve seconds at the lower figure
            self.clock += 0.25
            session.adapt()
        self.assertEqual(self.session(bitrate=16000).target_kbps, 3000)

    async def test_the_lagged_figure_is_the_one_from_ten_seconds_ago(self):
        lagged = start_rate.Lagged()
        seen = [lagged.observe(1000 + t * 100, t) for t in range(0, 15)]
        self.assertEqual(seen[:10], [None] * 10)
        self.assertEqual(seen[10:], [1000, 1100, 1200, 1300, 1400])

    async def test_no_remembered_figure_goes_outside_the_limits(self):
        sender_ws.RATE_MEMORY.remember(100, self.clock)
        self.assertEqual(self.session(bitrate=16000, min_bitrate=500).target_kbps, 500)
        sender_ws.RATE_MEMORY.remember(99999, self.clock)
        self.assertEqual(self.session(bitrate=16000).target_kbps, 16000)

    async def test_bad_messages_are_dropped(self):
        session = self.session()
        bad = [[], "x", None, 7, {"type": "ack"}, {"type": "ack", "id": "x"}, {"type": "ack", "id": 1e99},
               {"type": "ack", "id": None}, {"type": "pointer", "x": "a", "y": 1}, {"type": "pointer", "x": 1},
               {"type": "pointer", "x": float("inf"), "y": 1}, {"type": "pointer", "x": float("nan"), "y": 1},
               {"type": "pointer", "x": [1], "y": {}}, {"type": "move"}, {"type": "move", "dx": "1", "dy": 2},
               {"type": "move", "dx": 1e300, "dy": 0}, {"type": "button", "button": 1e99, "down": True},
               {"type": "button", "button": 2 ** 40, "down": True}, {"type": "button", "down": True},
               {"type": "button", "button": True, "down": True}, {"type": "wheel", "dx": "a"},
               {"type": "wheel", "dy": None}, {"type": "key", "code": 99999999999, "down": True},
               {"type": "key", "code": -1, "down": True}, {"type": "key", "code": 30.5, "down": True},
               {"type": "key", "code": "30", "down": True}, {"type": "key", "down": True}]
        for message in bad:
            session.handle(message)       # must not raise
        self.assertEqual(session.input.calls, [])
        self.assertEqual(session.bad_messages, len(bad))
        session.handle({"type": "no such kind"})      # unknown kinds are ignored, not counted as bad
        session.handle({"type": []})
        session.handle({})
        self.assertEqual(session.bad_messages, len(bad))

    async def test_good_messages_reach_the_input(self):
        session = self.session()
        for message in ({"type": "pointer", "x": 10.6, "y": 20}, {"type": "move", "dx": -3, "dy": 1.5},
                        {"type": "button", "button": 0x110, "down": True}, {"type": "wheel", "dy": 120},
                        {"type": "key", "code": 30, "down": 1}, {"type": "key", "code": 30, "down": False},
                        {"type": "release"}):
            session.handle(message)
        self.assertEqual(session.input.calls, [("move_to", 10, 20), ("move_by", -3, 1.5), ("button", 0x110, True),
                                               ("scroll", 0, 120), ("key", 30, True), ("key", 30, False),
                                               ("release_all",)])
        self.assertEqual(session.bad_messages, 0)

    async def test_acks_reach_flow_control(self):
        session = self.session()
        session.flow.on_send(1, 1000, now=self.clock)
        session.flow.on_send(2, 1000, now=self.clock)
        session.handle({"type": "ack", "id": 1})
        self.assertEqual(list(session.flow.unacked), [2])
        session.handle({"type": "ack", "id": 2.0})
        self.assertEqual(list(session.flow.unacked), [])

    async def test_ping_is_answered(self):
        session = self.session()
        session.handle({"type": "ping", "t": 12.5})
        session.handle({"type": "ping", "t": {"a": [1] * 1000}})    # only a number is echoed
        await asyncio.sleep(0.01)
        self.assertEqual(session.ws.texts, ['{"type": "pong", "t": 12.5}', '{"type": "pong", "t": null}'])

    async def test_repeated_key_frame_requests(self):
        session = self.session()
        for _ in range(300):
            session.handle({"type": "keyframe"})
        self.assertEqual(self.key_requests, 1, "requests while a key frame is on its way are one request")
        self.assertEqual(self.glib.timers, [])

        # The key frame comes out; the page asks again 20 ms later (that key frame did not help it).
        session.key_due = False
        self.clock += 0.02
        for _ in range(5):
            session.handle({"type": "keyframe"})
        self.assertEqual(self.key_requests, 1, "too soon: not passed on yet")
        self.assertEqual(len(self.glib.timers), 1, "but kept, for the end of the interval")
        ms, fire = self.glib.timers.pop()
        self.assertAlmostEqual(ms, 80, delta=2)
        self.clock += ms / 1000
        fire()
        self.assertEqual(self.key_requests, 2)

        # After the interval a request goes straight through.
        session.key_due = False
        self.clock += sender_ws.KEY_FRAME_INTERVAL + 0.01
        session.handle({"type": "keyframe"})
        self.assertEqual(self.key_requests, 3)

    async def test_key_frame_request_that_got_lost(self):
        session = self.session()
        session.want_key_frame()
        self.clock += sender_ws.KEY_FRAME_WAIT - 0.1
        session.want_key_frame()
        self.assertEqual(self.key_requests, 1)
        self.clock += 0.2           # no key frame came out in all this time: the request is passed on again
        session.want_key_frame()
        self.assertEqual(self.key_requests, 2)

    async def test_lost_frame_asks_for_a_key_frame_once(self):
        session = self.session()
        session.flow.on_send(5, 1000, now=self.clock)
        session.on_datagram_lost(5)
        session.handle({"type": "keyframe"})    # the page reports the same loss over the WebSocket too
        session.on_datagram_lost(6)
        self.assertEqual(self.key_requests, 1)
        self.assertEqual(session.lost_frames, 2)
        self.assertEqual(list(session.flow.unacked), [])
        self.assertEqual(session.flow.losses, 2)

    async def test_dead_datagram_session_does_not_stall_the_stream(self):
        session = self.session()
        datagrams = object()
        session.attach_datagrams(datagrams)
        for frame_id in (1, 2, 3):              # sent into a session that then dies: never acknowledged
            session.frame_id = frame_id
            session.flow.on_send(frame_id, 20000, now=self.clock)
        self.clock += 15                        # QUIC's idle timeout
        self.assertEqual(session.flow.should_skip(True, now=self.clock), (True, False),
                         "skipping everything, key frames too")
        session.detach_datagrams(datagrams)
        self.assertIsNone(session.dt)
        self.assertEqual(session.flow.should_skip(True, now=self.clock), (False, False),
                         "the next key frame goes out")

    async def test_dead_datagram_session_lets_go_of_held_input(self):
        session = self.session()
        datagrams = object()
        session.attach_datagrams(datagrams)
        session.detach_datagrams(object())      # some other session ending is not ours
        self.assertEqual(session.input.calls, [])
        session.detach_datagrams(datagrams)     # a key release in flight on it is lost with it
        self.assertEqual(session.input.calls, [("release_all",)])

    async def test_frames_lost_whole_do_not_stall_the_datagram_path(self):
        session = self.session()
        session.attach_datagrams(mock.Mock())
        for frame_id in (1, 2, 3):              # sent, then an outage: the page never sees any part of them
            session.frame_id = frame_id
            session.flow.on_send(frame_id, 20000, now=self.clock)
        self.clock += 0.5
        session.adapt()
        self.assertEqual(list(session.flow.unacked), [1, 2, 3], "half a second is not long enough to give up")
        self.clock += 0.6
        session.adapt()
        self.assertEqual(list(session.flow.unacked), [], "nothing sent for a second: they are not coming back")

    async def test_unacknowledged_frames_wait_on_the_websocket(self):
        session = self.session()                # no datagram session: TCP delivers everything in the end
        session.frame_id = 1
        session.flow.on_send(1, 20000, now=self.clock)
        self.clock += 5
        session.adapt()
        self.assertEqual(list(session.flow.unacked), [1])

    async def test_stop_ends_the_datagram_session(self):
        session = self.session()
        datagrams = mock.Mock()
        session.attach_datagrams(datagrams)
        session.stop()
        datagrams.protocol.close.assert_called_once_with()
        self.assertIsNone(session.dt)
        # What still arrives for a stopped session (a datagram already on its way) is not acted on.
        session.input = FakeInput()
        self.key_requests = 0   # attaching asked for one
        session.handle({"type": "key", "code": 30, "down": True})
        session.handle({"type": "keyframe"})
        self.assertEqual(session.input.calls, [])
        self.assertEqual(self.key_requests, 0)
        # The session ending itself afterwards (datagram_transport.py does, when the connection closes) is harmless.
        session.on_datagram_done(3)
        session.detach_datagrams(datagrams)

    async def test_token_redeemed_after_the_socket_closed(self):
        session = self.session()
        session.stop()
        late = mock.Mock()
        session.attach_datagrams(late)
        late.protocol.close.assert_called_once_with()
        self.assertIsNone(session.dt)

    async def test_stopped_pipeline_closes_the_socket(self):
        session = self.session()
        given_up = []
        capture = sender_ws.Capture(make_args(), asyncio.get_running_loop(), given_up.append)
        capture.session = session
        capture.on_eos(None, None)      # GLib thread: passed to the event loop
        await asyncio.sleep(0.01)
        self.assertEqual(session.ws.closed[0], 1011, "the page reconnects")
        self.assertEqual(given_up, [capture], "and gets a new capture: this one is given up")
        self.assertTrue(capture.dead)

    async def test_stop_twice(self):
        session = self.session()
        captures = mock.Mock()
        session.captures, session.capture = captures, mock.Mock()
        session.stop()
        session.stop()      # a session taken over is stopped by the next viewer, then by its own handler
        captures.release.assert_called_once()

    async def test_no_sample_from_a_stopping_sink(self):
        session = self.session()
        sink = mock.Mock()
        sink.emit.return_value = None
        self.assertEqual(session.on_sample(sink), sender_ws.Gst.FlowReturn.OK)


if __name__ == "__main__":
    unittest.main()
