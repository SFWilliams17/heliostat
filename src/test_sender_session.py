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
