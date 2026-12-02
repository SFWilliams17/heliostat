#!/usr/bin/env python3
"""Tests for the sender's WebSocket handler and its command line, with the Session replaced by a stand-in.

What the handler must survive: text that is not JSON, a message far too long, a session that cannot start, and
the server shutting down while a viewer is connected. Needs PyGObject and aiohttp; skipped where they are missing.
"""
import argparse
import asyncio
import pathlib
import subprocess
import sys
import unittest
from unittest import mock

try:
    import aiohttp
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    import sender_ws
except (ImportError, ValueError):  # no gi or aiohttp here (ValueError: no GStreamer typelib)
    sender_ws = None

SENDER = pathlib.Path(__file__).with_name("sender_ws.py")


class FakeSession:
    made = []
    fail = None

    def __init__(self, ws, loop, args, datagrams=None, viewer_codecs=(), captures=None, screen=None):
        self.ws, self.loop, self.handled, self.stopped, self.ended = ws, loop, [], False, None
        self.screen = screen
        FakeSession.made.append(self)

    def start(self):
        if FakeSession.fail:
            raise FakeSession.fail

    def stop(self):
        self.stopped = True

    def handle(self, message):
        self.handled.append(message)

    def end(self, reason, code=1011):
        self.ended = (code, reason)
        asyncio.ensure_future(self.ws.close(code=code, message=reason.encode()))


@unittest.skipIf(sender_ws is None, "the sender's modules are not installed here")
class SocketTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        FakeSession.made, FakeSession.fail = [], None
        patch = mock.patch.object(sender_ws, "Session", FakeSession)
        patch.start()
        self.addCleanup(patch.stop)
        self.app = web.Application()
        self.app["args"] = argparse.Namespace()
        self.app["sessions"] = set()
        self.app["captures"] = sender_ws.SharedCapture(argparse.Namespace(capture_linger=600))
        self.app.on_shutdown.append(sender_ws.close_viewers)
        self.app.add_routes([web.get("/ws", sender_ws.websocket)])
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def test_the_viewers_window_reaches_its_session(self):
        asked = "/ws?codecs=h264&screen=1707x933&hz=60&scale=1"
        await self.client.ws_connect(asked)
        self.assertIsNone(FakeSession.made[0].screen, "without --match-viewer the screen is not the viewer's to set")
        self.app["args"].match_viewer, self.app["args"].match_limit = True, (3840, 2160, 120)
        await self.client.ws_connect(asked)
        self.assertEqual(FakeSession.made[1].screen, sender_ws.screen_mode.Mode(1706, 932, 60, 1.0))
        await self.client.ws_connect("/ws?codecs=h264")
        self.assertIsNone(FakeSession.made[2].screen, "a page that names no window")
        await self.client.ws_connect("/ws?screen=1707x933,0x0,1&hz=60")
        self.assertIsNone(FakeSession.made[3].screen)

    async def test_text_that_is_not_json_is_skipped(self):
        ws = await self.client.ws_connect("/ws")
        await ws.send_str("not json")
        await ws.send_str('{"type": "keyframe"}')
        await ws.send_bytes(b"\x00\x01")
        await ws.send_str('{"type": "ping", "t": 1}')
        await asyncio.sleep(0.05)
        session = FakeSession.made[0]
        self.assertEqual(session.handled, [{"type": "keyframe"}, {"type": "ping", "t": 1}])
        self.assertFalse(ws.closed)
        self.assertFalse(session.stopped)
        await ws.close()
        await asyncio.sleep(0.05)
        self.assertTrue(session.stopped)
        self.assertEqual(self.app["sessions"], set())

    async def test_a_message_too_long_closes_only_that_socket(self):
        ws = await self.client.ws_connect("/ws")
        await ws.send_str("x" * (sender_ws.MAX_MESSAGE_BYTES + 1))
        message = await ws.receive(timeout=5)
        self.assertEqual(message.type, aiohttp.WSMsgType.CLOSE)
        self.assertEqual(message.data, 1009)
        await asyncio.sleep(0.05)
        self.assertTrue(FakeSession.made[0].stopped)
        other = await self.client.ws_connect("/ws")     # the server is still there
        await other.send_str('{"type": "keyframe"}')
        await asyncio.sleep(0.05)
        self.assertEqual(FakeSession.made[1].handled, [{"type": "keyframe"}])
        await other.close()

    async def test_a_session_that_cannot_start_says_why(self):
        FakeSession.fail = RuntimeError("Start: portal answered code 1 (1 = refused, 2 = failed) …")
        ws = await self.client.ws_connect("/ws")
        message = await ws.receive(timeout=5)
        self.assertEqual(message.type, aiohttp.WSMsgType.CLOSE)
        self.assertEqual(message.data, 1011)
        self.assertIn("portal answered code 1", message.extra)
        self.assertLessEqual(len(message.extra.encode()), 123, "a close reason may be 123 bytes at most")
        await asyncio.sleep(0.05)
        self.assertTrue(FakeSession.made[0].stopped)
        self.assertEqual(self.app["sessions"], set())

    async def test_newest_viewer_takes_over(self):
        captures = self.app["captures"]
        first = await self.client.ws_connect("/ws")
        await asyncio.sleep(0.05)
        self.assertIs(captures.viewer, FakeSession.made[0])
        second = await self.client.ws_connect("/ws")
        message = await first.receive(timeout=5)
        self.assertEqual((message.type, message.data), (aiohttp.WSMsgType.CLOSE, sender_ws.TAKEN_OVER))
        self.assertEqual(message.extra, "another viewer took over")
        await asyncio.sleep(0.05)
        old, new = FakeSession.made
        self.assertTrue(old.stopped)
        self.assertFalse(new.stopped)
        self.assertIs(captures.viewer, new, "the old socket's handler ending does not take the desktop back")
        self.assertFalse(second.closed)
        await second.send_str('{"type": "keyframe"}')
        await asyncio.sleep(0.05)
        self.assertEqual(new.handled, [{"type": "keyframe"}])

        third = await self.client.ws_connect("/ws")    # and again
        message = await second.receive(timeout=5)
        self.assertEqual(message.data, sender_ws.TAKEN_OVER)
        await asyncio.sleep(0.05)
        self.assertIs(captures.viewer, FakeSession.made[2])
        await third.close()
        await asyncio.sleep(0.05)
        self.assertIsNone(captures.viewer)
        self.assertEqual(self.app["sessions"], set())

    async def test_a_viewer_that_leaves_is_not_taken_over(self):
        first = await self.client.ws_connect("/ws")
        await asyncio.sleep(0.05)
        await first.close()
        await asyncio.sleep(0.05)
        second = await self.client.ws_connect("/ws")
        await asyncio.sleep(0.05)
        self.assertIsNone(FakeSession.made[0].ended, "a viewer already gone is not told anything")
        self.assertFalse(second.closed)
        await second.close()

    async def test_shutdown_closes_the_viewers(self):
        ws = await self.client.ws_connect("/ws")
        await asyncio.sleep(0.05)
        self.assertEqual(len(self.app["sessions"]), 1)
        await self.app.shutdown()
        message = await ws.receive(timeout=5)
        self.assertEqual((message.type, message.data), (aiohttp.WSMsgType.CLOSE, 1001))
        await asyncio.sleep(0.05)
        self.assertTrue(FakeSession.made[0].stopped)


@unittest.skipIf(sender_ws is None, "the sender's modules are not installed here")
class CommandLineTest(unittest.TestCase):
    def refused(self, *arguments):
        """The sender's error text for a command line it must refuse before starting anything."""
        run = subprocess.run([sys.executable, str(SENDER), "--config-dir", "/nonexistent/heliostat-test", *arguments],
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 2, run.stderr[-500:])
        return run.stderr

    def test_bad_arguments_are_refused(self):
        self.assertIn("--cert and --key go together", self.refused("--cert", "a.crt"))
        self.assertIn("--cert and --key go together", self.refused("--key", "a.key"))
        self.assertIn("--bitrate must be more than 0", self.refused("--bitrate", "0"))
        self.assertIn("--min-bitrate must be more than 0", self.refused("--min-bitrate", "-5"))
        self.assertIn("--audio-bitrate must be more than 0", self.refused("--audio-bitrate", "0"))
        self.assertIn("--port must be from 1 to 65535", self.refused("--port", "70000"))
        self.assertIn("--codec hevc needs --encoder va", self.refused("--codec", "hevc"))
        self.assertIn("--capture-linger must be 0 or more", self.refused("--capture-linger", "-1"))
        self.assertIn("--capture-linger must be 0 or more", self.refused("--capture-linger", "nan"))


if __name__ == "__main__":
    unittest.main()
