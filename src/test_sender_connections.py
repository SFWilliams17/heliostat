#!/usr/bin/env python3
"""Tests for connection_limit.py against a real aiohttp server on loopback, with and without TLS.

What they hold the server to: idle connections cannot use up its descriptors, the owner (a request with a valid
session) still gets in and stays in while strangers hold the rest, a connection that never completes a request is
closed, every way a connection can end gives its place back, the log gets one line with counts, and the server stops
promptly with a viewer connected. Needs aiohttp (and openssl for the TLS cases); skipped where they are missing.
"""
import asyncio
import contextlib
import pathlib
import shutil
import socket
import ssl
import sys
import tempfile
import unittest
from unittest import mock

try:
    import aiohttp
    from aiohttp import web

    import connection_limit
    import web_auth
except ImportError:
    connection_limit = None

SIGNED_IN = "Cookie: s=ok\r\n"


def signed_in(request):
    return request.cookies.get("s") == "ok"


async def whoami(_request):
    return web.Response(text="hi")


async def slow_post(request):
    await request.read()
    return web.Response(text="read")


async def echo_socket(request):
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    request.app["viewers"].add(ws)
    try:
        async for message in ws:
            await ws.send_str(message.data)
    finally:
        request.app["viewers"].discard(ws)
    return ws


async def close_viewers(app):
    for ws in list(app["viewers"]):
        await ws.close(code=1001)


@unittest.skipIf(connection_limit is None or sys.version_info < (3, 11), "aiohttp (and Python 3.11) are needed")
class ConnectionLimitTest(unittest.IsolatedAsyncioTestCase):
    tls = False

    async def asyncSetUp(self):
        for name, value in (("FIRST_REQUEST_SECONDS", 0.5), ("SIGNED_IN_IDLE_SECONDS", 5), ("REQUEST_SECONDS", 0.5),
                            ("REPORT_SECONDS", 100)):
            patch = mock.patch.object(connection_limit, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.client_ssl = self.server_ssl = None
        if self.tls:
            directory = tempfile.mkdtemp()
            self.addCleanup(shutil.rmtree, directory, True)
            self.server_ssl, _cert, _fingerprint = web_auth.tls_context(pathlib.Path(directory))
            self.client_ssl = ssl.create_default_context()
            self.client_ssl.check_hostname = False
            self.client_ssl.verify_mode = ssl.CERT_NONE
        self.sockets = []

    async def start(self, **limits):
        app = web.Application()
        app["viewers"] = set()
        app.on_shutdown.append(close_viewers)
        app.add_routes([web.get("/whoami", whoami), web.post("/post", slow_post), web.get("/ws", echo_socket)])
        self.app, self.stop = app, asyncio.Event()
        port = asyncio.get_running_loop().create_future()
        self.server = asyncio.create_task(connection_limit.serve(
            app, "127.0.0.1", 0, self.server_ssl, signed_in, announce=port.set_result, stop=self.stop, **limits))
        self.port = await asyncio.wait_for(port, 10)
        self.limiter = app["connections"]
        self.addAsyncCleanup(self.finish)

    async def finish(self):
        for writer in self.sockets:
            writer.close()
        self.stop.set()
        await asyncio.wait_for(self.server, 10)

    async def raw(self, tls=False, source=None):
        """A connection that has said nothing (over TLS, with the handshake done when tls=True)."""
        reader, writer = await asyncio.open_connection(
            "127.0.0.1", self.port, ssl=self.client_ssl if tls else None,
            local_addr=(source, 0) if source else None)
        self.sockets.append(writer)
        return reader, writer

    async def request(self, extra="", tls=True, source=None):
        """One GET /whoami on a new connection that stays open; returns its reader and writer."""
        reader, writer = await self.raw(tls=tls, source=source)
        writer.write(f"GET /whoami HTTP/1.1\r\nHost: x\r\n{extra}\r\n".encode())
        await writer.drain()
        return reader, writer

    async def answered(self, reader, within=5):
        head = await asyncio.wait_for(reader.readuntil(b"hi"), within)
        return head.startswith(b"HTTP/1.1 200")

    @staticmethod
    async def closed(reader, within=3):
        """Whether the server closes this connection within the time."""
        try:
            return await asyncio.wait_for(reader.read(1), within) == b""
        except (ConnectionError, ssl.SSLError):
            return True
        except asyncio.TimeoutError:
            return False

    async def settle(self, count=None, within=5):
        """Wait until the server has this many connections counted (none by default)."""
        end = asyncio.get_running_loop().time() + within
        while len(self.limiter.conns) != (count or 0) and asyncio.get_running_loop().time() < end:
            await asyncio.sleep(0.02)
        return len(self.limiter.conns)

    async def test_idle_connections_do_not_pile_up(self):
        await self.start(total=10, per_address=100)
        held = [await self.raw() for _ in range(60)]
        await asyncio.sleep(0.2)
        self.assertLessEqual(len(self.limiter.conns), 10)
        shut = sum([await self.closed(reader, 0.05) for reader, _writer in held])
        self.assertGreaterEqual(shut, 50, "everything over the cap is closed at once")

    async def test_the_owner_gets_in_while_strangers_hold_the_table(self):
        await self.start(total=10, per_address=100)
        strangers = [await self.raw() for _ in range(10)]
        await self.settle(10)
        self.assertEqual(len(self.limiter.conns), 10)
        reader, _writer = await self.request(SIGNED_IN)
        self.assertTrue(await self.answered(reader))
        self.assertTrue(await self.closed(strangers[0][0], 1), "the oldest idle stranger made room")

    async def test_a_signed_in_connection_is_never_closed_for_room(self):
        await self.start(total=6, per_address=100)
        owner_reader, owner_writer = await self.request(SIGNED_IN)
        self.assertTrue(await self.answered(owner_reader))
        for _ in range(30):                     # strangers keep coming, each one closing an idle one
            await self.raw()
        await asyncio.sleep(0.3)
        self.assertLessEqual(len(self.limiter.conns), 6)
        owner_writer.write(f"GET /whoami HTTP/1.1\r\nHost: x\r\n{SIGNED_IN}\r\n".encode())
        await owner_writer.drain()
        self.assertTrue(await self.answered(owner_reader), "the owner's connection is still there and still works")

    async def test_a_websocket_stays_open_through_a_flood(self):
        await self.start(total=6, per_address=100)
        scheme = "https" if self.tls else "http"
        async with aiohttp.ClientSession(cookies={"s": "ok"}) as client:
            async with client.ws_connect(f"{scheme}://127.0.0.1:{self.port}/ws", ssl=False) as ws:
                for _ in range(40):
                    await self.raw()
                await asyncio.sleep(0.3)
                await ws.send_str("still here")
                self.assertEqual((await asyncio.wait_for(ws.receive(), 3)).data, "still here")

    async def test_the_table_is_taken_from_the_address_that_holds_most(self):
        await self.start(total=6, per_address=100)
        try:
            noisy = [await self.raw(source="127.0.0.2") for _ in range(5)]
        except OSError:
            self.skipTest("this system will not connect from 127.0.0.2")
        quiet = await self.raw()                # one connection from another address
        await self.settle(6)
        newcomer = await self.raw(source="127.0.0.3")
        await asyncio.sleep(0.1)
        self.assertTrue(await self.closed(noisy[0][0], 1), "an idle connection of the biggest holder went")
        self.assertFalse(await self.closed(quiet[0], 0.1), "the quiet address was left alone")
        self.assertFalse(await self.closed(newcomer[0], 0.1))

    async def test_one_address_cannot_hold_more_than_its_share(self):
        await self.start(total=100, per_address=5)
        held = [await self.raw() for _ in range(12)]
        await asyncio.sleep(0.2)
        self.assertLessEqual(len(self.limiter.conns), 5)
        self.assertGreaterEqual(sum([await self.closed(reader, 0.05) for reader, _writer in held]), 7)

    async def test_silent_connections_are_closed_after_the_deadline(self):
        await self.start()
        silent = await self.raw()
        half = await self.raw(tls=self.tls)
        half[1].write(b"GET /who")                 # half a request line
        await half[1].drain()
        self.assertFalse(await self.closed(silent[0], 0.1))
        self.assertTrue(await self.closed(silent[0], 2), "no request in time")
        self.assertTrue(await self.closed(half[0], 2), "half a request line is no request")
        self.assertEqual(await self.settle(), 0)

    async def test_a_trickle_does_not_extend_the_deadline(self):
        await self.start()
        reader, writer = await self.raw(tls=self.tls)

        async def trickle():
            with contextlib.suppress(ConnectionError, ssl.SSLError):
                writer.write(b"GET / HTTP/1.1\r\nHost: x\r\n")
                while True:                     # header lines, never the blank line that ends them
                    writer.write(b"X-Slow: 1\r\n")
                    await writer.drain()
                    await asyncio.sleep(0.1)
        task = asyncio.create_task(trickle())
        self.addCleanup(task.cancel)
        self.assertTrue(await self.closed(reader, 3))

    async def test_a_request_that_never_ends_is_cut(self):
        await self.start()
        reader, writer = await self.raw(tls=self.tls)
        writer.write(b"POST /post HTTP/1.1\r\nHost: x\r\nContent-Length: 100\r\n\r\nabc")
        await writer.drain()
        data = b""
        with contextlib.suppress(ConnectionError, ssl.SSLError, asyncio.TimeoutError):
            while True:
                chunk = await asyncio.wait_for(reader.read(100), 3)
                if not chunk:
                    break
                data += chunk
        self.assertEqual(await self.settle(), 0, "the connection was closed")

    async def test_every_way_a_connection_ends_gives_its_place_back(self):
        await self.start()
        # The client leaves: before saying anything, after a request, in the middle of one.
        for _ in range(3):
            _reader, writer = await self.raw()
            writer.close()
        _reader, writer = await self.request(SIGNED_IN, tls=self.tls)
        await asyncio.sleep(0.1)
        writer.close()
        _reader, writer = await self.raw(tls=self.tls)
        writer.write(b"GET /who")
        await writer.drain()
        writer.transport.abort()
        # A TLS handshake that fails (plain text to a TLS port), and garbage to a plain port.
        _reader, writer = await self.raw()
        writer.write(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n" if self.tls else b"\x16\x03\x01 not http\r\n\r\n")
        await writer.drain()
        # Closed by the server: too slow, and to make room.
        await self.raw()
        self.assertEqual(await self.settle(), 0)
        self.assertEqual(len(self.limiter.addresses), 0)
        self.assertEqual(len(self.limiter.by_transport), 0)

    async def test_the_log_gets_one_line_with_counts(self):
        await self.start(total=4, per_address=100)
        for _ in range(300):
            await self.raw()
        await asyncio.sleep(0.1)
        line = self.limiter.report()
        self.assertEqual(line.count("\n"), 0)
        self.assertRegex(line, r"closed: idle, to make room \d{3}")
        self.assertIsNone(self.limiter.report(), "said once")

    async def test_requests_that_are_not_http_are_counted_not_logged(self):
        await self.start()
        with self.assertNoLogs("aiohttp.server", level="ERROR"):
            for _ in range(20):
                reader, writer = await self.raw(tls=self.tls)
                writer.write(b"GET /" + b"a" * 70000 + b" HTTP/1.1\r\nHost: x\r\n\r\n")
                await writer.drain()
                with contextlib.suppress(ConnectionError, ssl.SSLError):
                    await asyncio.wait_for(reader.read(), 3)     # the server answers 400 and closes
                writer.close()
            await asyncio.sleep(0.2)
        self.assertEqual(self.limiter.counts["requests that are not HTTP"], 20)
        self.assertRegex(self.limiter.report(), "requests that are not HTTP 20")

    async def test_it_stops_promptly_with_a_viewer_connected(self):
        await self.start()
        async with aiohttp.ClientSession(cookies={"s": "ok"}) as client:
            scheme = "https" if self.tls else "http"
            ws = await client.ws_connect(f"{scheme}://127.0.0.1:{self.port}/ws", ssl=False)
            await self.raw()                    # and one that is waiting to be closed
            begun = asyncio.get_running_loop().time()
            self.stop.set()
            await asyncio.wait_for(self.server, 8)
            self.assertLess(asyncio.get_running_loop().time() - begun, 4)
            self.assertEqual((await asyncio.wait_for(ws.receive(), 3)).type, aiohttp.WSMsgType.CLOSE)
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", self.port), timeout=1)


@unittest.skipIf(connection_limit is None or sys.version_info < (3, 11) or shutil.which("openssl") is None,
                 "aiohttp, Python 3.11 and openssl are needed")
class ConnectionLimitTlsTest(ConnectionLimitTest):
    tls = True

    async def test_a_handshake_that_never_starts_or_never_ends_is_counted_and_closed(self):
        await self.start()
        silent = await self.raw()                           # no ClientHello at all
        partial = await self.raw()
        partial[1].write(b"\x16\x03\x01\x02\x00\x01")       # the start of a ClientHello
        await partial[1].drain()
        self.assertTrue(await self.closed(silent[0], 2))
        self.assertTrue(await self.closed(partial[0], 2))
        self.assertEqual(await self.settle(), 0)


if __name__ == "__main__":
    unittest.main()
