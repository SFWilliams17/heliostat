#!/usr/bin/env python3
"""Tests for the sender's own QUIC certificate: what it is made of, how it is replaced, and how the page is told.

Chrome takes a self-signed certificate for WebTransport only by hash, and only if it is X.509v3, ECDSA P-256 and
valid for under two weeks (see web_auth.short_lived_certificate). Needs aioquic and aiohttp; the WebSocket part also
needs PyGObject (it imports sender_ws). Run: python3 test_datagram_cert.py
"""
import argparse
import asyncio
import hashlib
import json
import pathlib
import socket
import tempfile
import time
import unittest
from unittest import mock

try:
    import datagram_transport as dt
    import web_auth
    from aioquic.asyncio import connect
    from aioquic.h3.connection import H3_ALPN
    from aioquic.quic.configuration import QuicConfiguration
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
except ImportError as error:
    raise unittest.SkipTest(f"needs aioquic and aiohttp: {error}")

try:
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    import sender_ws
except (ImportError, ValueError):
    sender_ws = None

from test_datagram_session import make_certificate, free_port


def der_hash(cert):
    return hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()


class CertificateTest(unittest.TestCase):
    def test_what_chrome_requires(self):
        cert, key, digest = web_auth.short_lived_certificate()
        self.assertEqual(cert.version, x509.Version.v3)
        self.assertIsInstance(cert.public_key(), ec.EllipticCurvePublicKey)
        self.assertEqual(cert.public_key().curve.name, "secp256r1")
        self.assertIsInstance(cert.signature_hash_algorithm, hashes.SHA256)
        span = cert.not_valid_after_utc - cert.not_valid_before_utc
        self.assertLess(span.total_seconds(), 14 * 86400)
        self.assertGreater(span.total_seconds(), 9 * 86400)
        self.assertEqual(digest, der_hash(cert))
        self.assertEqual(key.public_key().public_numbers(), cert.public_key().public_numbers())
        names = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        self.assertIn("127.0.0.1", [str(a) for a in names.get_values_for_type(x509.IPAddress)])

    def test_the_key_is_not_written_anywhere(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch("subprocess.run") as run:
            run.return_value.stdout = ""
            cwd = pathlib.Path.cwd()
            import os
            os.chdir(folder)
            try:
                web_auth.short_lived_certificate()
            finally:
                os.chdir(cwd)
            self.assertEqual(list(pathlib.Path(folder).iterdir()), [])

    def test_each_certificate_is_new(self):
        self.assertNotEqual(web_auth.short_lived_certificate()[2], web_auth.short_lived_certificate()[2])


class RotationTest(unittest.TestCase):
    def setUp(self):
        self.server = dt.DatagramServer("127.0.0.1", 0, None, None, cert_lifetime=900)   # replaced every 300 s

    def test_the_page_is_given_this_certificate_and_the_next(self):
        hashes_ = self.server.certificate_hashes()
        self.assertEqual(len(hashes_), 2)
        self.assertEqual(der_hash(self.server.config.certificate), hashes_[0])
        self.assertNotEqual(*hashes_)

    def test_nothing_changes_before_its_time(self):
        before = self.server.certificate_hashes()
        with mock.patch("time.time", return_value=time.time() + 299):
            self.server.rotate_if_due()
        self.assertEqual(self.server.certificate_hashes(), before)

    def test_the_next_certificate_is_served_and_a_new_next_is_made(self):
        first, second = self.server.certificate_hashes()
        with mock.patch("time.time", return_value=time.time() + 301):
            self.server.rotate_if_due()
        now_serving, third = self.server.certificate_hashes()
        self.assertEqual(now_serving, second)
        self.assertNotIn(third, (first, second))
        self.assertEqual(der_hash(self.server.config.certificate), second)
        # and the one after that is a further interval on
        with mock.patch("time.time", return_value=time.time() + 602):
            self.server.rotate_if_due()
        self.assertEqual(self.server.certificate_hashes()[0], third)

    def test_a_certificate_is_still_valid_for_two_intervals_after_it_is_served(self):
        with mock.patch("time.time", return_value=time.time() + 301):
            self.server.rotate_if_due()
        served = self.server.certs[0]
        self.assertGreater(served[3] - (time.time() + 301), 2 * 300 - 5)

    def test_a_host_that_slept_for_days_does_not_serve_an_expired_certificate(self):
        first = self.server.certificate_hashes()
        with mock.patch("time.time", return_value=time.time() + 5 * 86400):
            self.server.rotate_if_due()
        now = self.server.certificate_hashes()
        self.assertFalse(set(first) & set(now))
        self.assertGreater(self.server.certs[0][3], time.time() + 5 * 86400)

    def test_a_certificate_from_files_has_no_hashes(self):
        with tempfile.TemporaryDirectory() as folder:
            server = dt.DatagramServer("127.0.0.1", 0, *make_certificate(folder))
        self.assertEqual(server.certificate_hashes(), [])


async def peer_hash(port):
    """Connect as a client that checks nothing, and return (connection context, hash of the certificate presented)."""
    configuration = QuicConfiguration(is_client=True, alpn_protocols=H3_ALPN, verify_mode=0)
    context = connect("127.0.0.1", port, configuration=configuration)
    protocol = await context.__aenter__()
    return context, protocol, der_hash(protocol._quic.tls._peer_certificate)


class HandshakeTest(unittest.IsolatedAsyncioTestCase):
    """Real QUIC handshakes against the server, on the loopback, with the clock moved instead of waited for."""

    async def asyncSetUp(self):
        self.port = free_port()
        self.server = dt.DatagramServer("127.0.0.1", self.port, None, None, cert_lifetime=900)
        await self.server.start()
        self.addCleanup(self.server.close)

    async def test_the_certificate_presented_is_the_one_the_page_was_told(self):
        context, protocol, seen = await peer_hash(self.port)
        try:
            self.assertEqual(seen, self.server.certificate_hashes()[0])
        finally:
            await context.__aexit__(None, None, None)

    async def test_a_connection_survives_a_replacement_and_a_new_one_gets_the_new_certificate(self):
        old_context, old_protocol, old_seen = await peer_hash(self.port)
        told = self.server.certificate_hashes()
        try:
            with mock.patch("time.time", return_value=time.time() + 301):
                self.server.rotate_if_due()
            await old_protocol.ping()           # the connection made before the replacement still works
            new_context, _, new_seen = await peer_hash(self.port)
            await new_context.__aexit__(None, None, None)
            self.assertEqual(old_seen, told[0])
            self.assertEqual(new_seen, told[1], "the second hash the page was given is the one served after a replacement")
        finally:
            await old_context.__aexit__(None, None, None)

    async def test_close_stops_the_rotation_task(self):
        task = self.server.rotation
        self.assertIsNotNone(task)
        self.server.close()
        await asyncio.sleep(0)
        self.assertTrue(task.cancelled() or task.done())


@unittest.skipIf(sender_ws is None, "the sender's modules are not installed here")
class OfferTest(unittest.IsolatedAsyncioTestCase):
    """What the WebSocket sends the page: the hashes only when QUIC's certificate is self-signed."""

    async def asyncSetUp(self):
        class Session:
            def __init__(self, *args, **kwargs):
                pass

            def start(self):
                pass

            def stop(self):
                pass

            def handle(self, message):
                pass
        patch = mock.patch.object(sender_ws, "Session", Session)
        patch.start()
        self.addCleanup(patch.stop)

    async def offer(self, server):
        app = web.Application()
        app["args"] = argparse.Namespace()
        app["sessions"] = set()
        app["captures"] = sender_ws.SharedCapture(argparse.Namespace(capture_linger=600))
        app["datagrams"] = server
        app.add_routes([web.get("/ws", sender_ws.websocket)])
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        ws = await client.ws_connect("/ws")
        message = json.loads((await ws.receive(timeout=5)).data)
        await ws.close()
        return message

    async def test_a_self_signed_server_sends_its_hashes_with_the_token(self):
        server = dt.DatagramServer("127.0.0.1", 0, None, None, cert_lifetime=900)
        message = await self.offer(server)
        self.assertEqual(message["type"], "datagrams")
        self.assertEqual(message["certHashes"], server.certificate_hashes())
        self.assertIn(message["token"], server.tokens)

    async def test_a_certificate_from_files_sends_none(self):
        with tempfile.TemporaryDirectory() as folder:
            server = dt.DatagramServer("127.0.0.1", 0, *make_certificate(folder))
        message = await self.offer(server)
        self.assertNotIn("certHashes", message)


if __name__ == "__main__":
    unittest.main()
