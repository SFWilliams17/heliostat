#!/usr/bin/env python3
"""Tests for the WebTransport session in datagram_transport.py, against a real aioquic client on the loopback.

Covers the sign-in token, what arrives at the page's end, datagrams from the page (good and bad), the end of a
session (connection closed, timed out, or only its stream closed), and loss on the way (a UDP relay that drops).
Run: python3 test_datagram_session.py
"""
import asyncio
import contextlib
import datetime
import io
import json
import pathlib
import random
import socket
import ssl
import struct
import tempfile
import time
import unittest
from unittest import mock

try:
    import datagram_transport as dt
    from aioquic.asyncio import QuicConnectionProtocol, connect
    from aioquic.h3.connection import H3_ALPN, H3Connection
    from aioquic.h3.events import DataReceived, DatagramReceived, HeadersReceived
    from aioquic.quic.configuration import QuicConfiguration
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
except ImportError as error:  # no aioquic here: nothing to test against
    raise unittest.SkipTest(f"needs aioquic: {error}")


def make_certificate(folder):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=2)).sign(key, hashes.SHA256()))
    cert_file, key_file = pathlib.Path(folder, "cert.pem"), pathlib.Path(folder, "key.pem")
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    return str(cert_file), str(key_file)


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Owner:
    """Stands in for the sender's Session: records what the datagram session tells it."""

    def __init__(self):
        self.session = None
        self.events = []

    def attach_datagrams(self, session):
        self.session = session
        self.events.append(("attach",))

    def detach_datagrams(self, session):
        self.events.append(("detach",))

    def on_datagram_ack(self, frame_id):
        self.events.append(("ack", frame_id))

    def on_datagram_done(self, frame_id):
        self.events.append(("done", frame_id))

    def on_datagram_lost(self, frame_id):
        self.events.append(("lost", frame_id))

    def handle(self, message):
        message.get("type")  # the real one reads it this way, so a message that is not an object raises
        self.events.append(("input", message))

    def count(self, kind):
        return sum(1 for e in self.events if e[0] == kind)


class Client(QuicConnectionProtocol):
    """The page's end: opens a WebTransport session and collects what the host sends."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.h3 = H3Connection(self._quic, enable_webtransport=True)
        self.status = {}        # stream id -> HTTP status
        self.datagrams = []
        self.ended = set()      # streams the host has finished

    def quic_event_received(self, event):
        for e in self.h3.handle_event(event):
            if isinstance(e, HeadersReceived):
                self.status[e.stream_id] = dict(e.headers).get(b":status")
                if e.stream_ended:
                    self.ended.add(e.stream_id)
            elif isinstance(e, DatagramReceived):
                self.datagrams.append(e.data)
            elif isinstance(e, DataReceived) and e.stream_ended:
                self.ended.add(e.stream_id)

    def open(self, path, method=b"CONNECT"):
        stream_id = self._quic.get_next_available_stream_id()
        self.h3.send_headers(stream_id, [(b":method", method), (b":scheme", b"https"), (b":authority", b"localhost"),
                                         (b":path", path), (b":protocol", b"webtransport")])
        self.transmit()
        return stream_id

    def send(self, stream_id, data):
        self.h3.send_datagram(stream_id, data)
        self.transmit()

    def frames(self):
        """Video datagrams received so far, by frame id."""
        out = {}
        for d in self.datagrams:
            if d[0] in (dt.KIND_DATA, dt.KIND_PARITY) and len(d) >= dt.HEADER.size:
                out.setdefault(dt.HEADER.unpack_from(d)[2], []).append(d)
        return out


class Relay(asyncio.DatagramProtocol):
    """A UDP relay between the client and the host that can lose, hold back or stop packets going to the client."""

    def __init__(self, target):
        self.target = target
        self.client = None
        self.transport = None
        self.rng = random.Random(5)
        self.loss = 0.0
        self.reorder = 0.0      # share of packets held back until two later ones have gone
        self.blocked = False    # nothing passes, either way
        self.held = []
        self.dropped = 0

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        if self.blocked:
            return
        if addr != self.target:
            self.client = addr
            self.transport.sendto(data, self.target)
            return
        if self.rng.random() < self.loss:
            self.dropped += 1
            return
        if self.rng.random() < self.reorder:
            self.held.append([2, data])
            return
        self.transport.sendto(data, self.client)
        for item in self.held:
            item[0] -= 1
        for item in [i for i in self.held if i[0] <= 0]:
            self.held.remove(item)
            self.transport.sendto(item[1], self.client)


async def until(condition, seconds=3.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        await asyncio.sleep(0.005)
    return condition()


class SessionCase(unittest.IsolatedAsyncioTestCase):
    """A datagram server on a free port, and clients for it."""
    idle_timeout = 15

    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        cls.cert, cls.key = make_certificate(cls.folder.name)

    @classmethod
    def tearDownClass(cls):
        cls.folder.cleanup()

    async def asyncSetUp(self):
        self.port = free_port()
        self.server = dt.DatagramServer("127.0.0.1", self.port, self.cert, self.key)
        self.server.config.idle_timeout = self.idle_timeout
        await self.server.start()
        self.addAsyncCleanup(self.close_server)
        # Anything raised out of a callback (aioquic hands our handler every packet) lands here.
        self.loop_errors = []
        asyncio.get_running_loop().set_exception_handler(lambda loop, context: self.loop_errors.append(context))
        self.stack = contextlib.AsyncExitStack()
        self.addAsyncCleanup(self.stack.aclose)

    async def close_server(self):
        self.server.close()
        await asyncio.sleep(0)

    async def client(self, port=None):
        config = QuicConfiguration(alpn_protocols=H3_ALPN, is_client=True, max_datagram_frame_size=65536,
                                   verify_mode=ssl.CERT_NONE)
        return await self.stack.enter_async_context(
            connect("127.0.0.1", port or self.port, configuration=config, create_protocol=Client))

    async def session(self, port=None):
        """A signed-in session: (owner, client, stream id)."""
        owner = Owner()
        client = await self.client(port)
        stream_id = client.open(b"/wt?token=" + self.server.issue_token(owner).encode())
        self.assertTrue(await until(lambda: owner.session is not None and stream_id in client.status),
                        "the session did not open")
        self.assertEqual(client.status[stream_id], b"200")
        return owner, client, stream_id

    async def relay(self):
        loop = asyncio.get_running_loop()
        transport, relay = await loop.create_datagram_endpoint(lambda: Relay(("127.0.0.1", self.port)),
                                                               local_addr=("127.0.0.1", 0))
        self.addCleanup(transport.close)
        return relay, transport.get_extra_info("sockname")[1]


class SessionTest(SessionCase):
    # Opening

    async def test_wrong_token_or_request_is_refused(self):
        owner = Owner()
        self.server.issue_token(owner)
        client = await self.client()
        streams = [client.open(b"/wt?token=wrong"), client.open(b"/wt"), client.open(b"/other?token=x"),
                   client.open(b"/wt?token=" + self.server.issue_token(owner).encode(), method=b"GET")]
        self.assertTrue(await until(lambda: len(client.status) == len(streams)))
        self.assertEqual(set(client.status.values()), {b"403"})
        self.assertIsNone(owner.session)
        self.assertEqual(self.loop_errors, [])

    async def test_path_that_is_not_utf8_is_refused(self):
        client = await self.client()
        stream_id = client.open(b"/wt?token=\xff\xfe")
        self.assertTrue(await until(lambda: stream_id in client.status, 1.0), "no answer to the request")
        self.assertEqual(client.status[stream_id], b"403")
        self.assertEqual(self.loop_errors, [])

    async def test_token_opens_one_session_only(self):
        owner = Owner()
        token = b"/wt?token=" + self.server.issue_token(owner).encode()
        first = await self.client()
        a = first.open(token)
        self.assertTrue(await until(lambda: a in first.status))
        second = await self.client()
        b = second.open(token)
        self.assertTrue(await until(lambda: b in second.status))
        self.assertEqual((first.status[a], second.status[b]), (b"200", b"403"))
        self.assertEqual(owner.count("attach"), 1)

    # Host to page

    async def test_frames_of_every_shape_arrive_whole(self):
        owner, client, _ = await self.session()
        rng = random.Random(2)
        sizes = [0, 1, dt.PAYLOAD - 1, dt.PAYLOAD, dt.PAYLOAD + 1, 5 * dt.PAYLOAD, 5 * dt.PAYLOAD + 1, 12345, 60000]
        frames = {n + 1: rng.randbytes(size) for n, size in enumerate(sizes)}
        expected = 0
        for frame_id, frame in frames.items():
            expected += len(dt.packetize(frame_id, frame, frame_id == 1, 0.0))   # a key frame has more parity
            owner.session.send_frame(frame_id, frame, frame_id == 1, frame_id * 1000.0)
            # One frame at a time: a burst of much over 100 packets overflows this client's socket buffer.
            self.assertTrue(await until(lambda: len(client.datagrams) >= expected), "datagrams missing on a clean link")
        got = client.frames()
        for frame_id, frame in frames.items():
            self.assertEqual(dt.reassemble(got[frame_id]), frame, f"frame of {len(frame)} bytes")
            header = dt.HEADER.unpack_from(got[frame_id][0])
            self.assertEqual((header[1], header[6], header[7]), (1 if frame_id == 1 else 0, len(frame),
                                                                 frame_id * 1000.0))
        self.assertEqual(owner.session.sent_packets, expected)

    async def test_datagram_too_big_for_a_packet_does_not_block_the_rest(self):
        owner, client, _ = await self.session()
        with contextlib.redirect_stdout(io.StringIO()):
            owner.session.send_packet(bytes([9]) + bytes(1300))  # as an audio packet at a very high bitrate would be
        frame = random.Random(3).randbytes(3000)
        owner.session.send_frame(1, frame, True, 0.0)
        self.assertTrue(await until(lambda: len(client.frames().get(1, ())) == 6, 1.0),   # 3 data, 3 parity
                        "video stopped behind a datagram that cannot be sent")
        self.assertEqual(dt.reassemble(client.frames()[1]), frame)
        self.assertEqual(owner.session.oversize, 1)

    async def test_largest_datagram_allowed_is_delivered(self):
        owner, client, _ = await self.session()
        owner.session.send_packet(bytes([9]) + bytes(dt.MAX_DATAGRAM - 1))
        self.assertTrue(await until(lambda: any(len(d) == dt.MAX_DATAGRAM for d in client.datagrams), 1.0))

    # Page to host

    async def test_acknowledgements_reach_the_owner(self):
        owner, client, stream_id = await self.session()
        for kind, frame_id in ((dt.KIND_ACK, 7), (dt.KIND_LOST, 8), (dt.KIND_DONE, 0xFFFFFFFF)):
            client.send(stream_id, struct.pack("<BI", kind, frame_id))
        self.assertTrue(await until(lambda: len(owner.events) == 4))
        self.assertEqual(owner.events[1:], [("ack", 7), ("lost", 8), ("done", 0xFFFFFFFF)])

    async def test_input_is_applied_and_answered(self):
        owner, client, stream_id = await self.session()
        payload = {"p": {"a": 1, "x": 10, "y": 20, "r": 0, "rx": 0, "ry": 0},
                   "d": [{"s": 1, "m": {"type": "key", "code": 30, "down": True}}]}
        client.send(stream_id, bytes([dt.KIND_INPUT]) + json.dumps(payload).encode())
        self.assertTrue(await until(lambda: client.datagrams))
        self.assertEqual(dt.INPUT_ACK.unpack(client.datagrams[0]), (dt.KIND_INPUT_ACK, 1, 1, 0))
        self.assertEqual([e[1]["type"] for e in owner.events if e[0] == "input"], ["key", "pointer"])

    async def test_bad_datagrams_cost_nothing_but_themselves(self):
        owner, client, stream_id = await self.session()
        bad = [b"", b"\x06", b"\x06[1]", b"\x065", b'\x06"text"', b"\x06null", b"\x06" + b"[" * 1000,
               b"\x06\xff\xff", b'\x06{"d":5}', b'\x06{"p":[1]}', b'\x06{"d":[{"s":1,"m":[1]}]}',
               b'\x06{"d":[{"s":"x"}]}', b'\x06{"p":{"a":"x"}}', b'\x06{"p":{"r":1,"rx":"a","ry":[]}}',
               b"\x04", b"\x04\x01\x02", b"\x05\x00", b"\x08\x00\x00\x00", b"\x63abcdef", b"\x02" + bytes(40),
               b"\x07" + bytes(12), bytes(1100)]
        with contextlib.redirect_stdout(io.StringIO()):
            for data in bad:
                client.send(stream_id, data)
                client.send(stream_id, struct.pack("<BI", dt.KIND_ACK, len(owner.events)))
                await asyncio.sleep(0.01)
            self.assertTrue(await until(lambda: owner.count("ack") == len(bad), 2.0),
                            f"{owner.count('ack')} of {len(bad)} acknowledgements sent after a bad datagram arrived")
        self.assertEqual(self.loop_errors, [], "a bad datagram raised into aioquic")
        self.assertFalse(owner.session.closed)
        self.assertEqual(owner.count("detach"), 0)

    # Closing

    async def test_connection_closed_by_the_page_ends_the_session(self):
        owner, client, _ = await self.session()
        client.close()
        self.assertTrue(await until(lambda: owner.count("detach") == 1, 2.0),
                        "the owner was not told, so video would keep going to a dead session")
        self.assertTrue(owner.session.closed)
        # A frame for a connection that is gone must be dropped, not queued.
        owner.session.send_frame(1, b"x" * 5000, True, 0.0)
        self.assertEqual(len(owner.session.protocol._quic._datagrams_pending), 0)
        self.assertEqual(owner.count("detach"), 1)

    async def test_frames_sent_are_done_with_when_the_session_ends(self):
        # They will never be acknowledged. Flow control must hear that they are done with, before video goes back to
        # the WebSocket, or it waits on them and sends nothing.
        owner, client, _ = await self.session()
        for frame_id in (5, 6, 7):
            owner.session.send_frame(frame_id, b"x" * 500, False, 0.0)
        client.close()
        self.assertTrue(await until(lambda: owner.count("detach") == 1, 2.0))
        self.assertEqual(owner.events[-2:], [("done", 7), ("detach",)])
        # A frame that was on its way from the encoder's thread as the session ended.
        owner.session.send_frame(8, b"x" * 500, False, 0.0)
        self.assertEqual(owner.events[-1], ("done", 8))

    async def test_stream_closed_by_the_page_ends_the_session(self):
        owner, client, stream_id = await self.session()
        client._quic.send_stream_data(stream_id, b"", end_stream=True)
        client.transmit()
        self.assertTrue(await until(lambda: owner.count("detach") == 1, 2.0))
        self.assertTrue(await until(lambda: stream_id in client.ended, 2.0), "the host did not close its side")

    async def test_stream_reset_by_the_page_ends_the_session(self):
        owner, client, stream_id = await self.session()
        client._quic.reset_stream(stream_id, 0)
        client.transmit()
        self.assertTrue(await until(lambda: owner.count("detach") == 1, 2.0))

    async def test_one_session_ending_leaves_another_on_the_same_connection(self):
        owner, client, stream_id = await self.session()
        other = Owner()
        second = client.open(b"/wt?token=" + self.server.issue_token(other).encode())
        self.assertTrue(await until(lambda: other.session is not None))
        client._quic.send_stream_data(stream_id, b"", end_stream=True)
        client.transmit()
        self.assertTrue(await until(lambda: owner.count("detach") == 1, 2.0))
        other.session.send_frame(1, b"y" * 100, True, 0.0)
        self.assertTrue(await until(lambda: 1 in client.frames(), 1.0))
        self.assertEqual(other.count("detach"), 0)
        client.send(second, struct.pack("<BI", dt.KIND_ACK, 1))
        self.assertTrue(await until(lambda: other.count("ack") == 1, 1.0))

    async def test_server_close_ends_sessions(self):
        owner, _client, _ = await self.session()
        self.server.close()
        self.assertTrue(await until(lambda: owner.count("detach") == 1, 2.0))

    # A bad path

    async def test_three_percent_loss_is_mostly_rebuilt(self):
        relay, port = await self.relay()
        owner, client, _ = await self.session(port)
        relay.loss = 0.03
        rng = random.Random(4)
        frames = {n: rng.randbytes(rng.randint(200, 30000)) for n in range(1, 201)}
        for frame_id, frame in frames.items():
            owner.session.send_frame(frame_id, frame, False, 0.0)
            await asyncio.sleep(0.002)
        await asyncio.sleep(0.3)
        got = client.frames()
        whole = rebuilt = 0
        for frame_id, frame in frames.items():
            packets = got.get(frame_id, [])
            if not packets:
                continue
            result = dt.reassemble(packets)
            if result is not None:
                self.assertEqual(result, frame)
                whole += 1
                rebuilt += sum(1 for p in packets if p[0] == dt.KIND_DATA) < dt.HEADER.unpack_from(packets[0])[4]
        self.assertGreater(relay.dropped, 50)
        self.assertGreater(rebuilt, 20)
        self.assertGreater(whole / len(frames), 0.98)   # the XOR code this replaced lost 3 to 3.5% of these
        self.assertEqual(owner.count("detach"), 0)

    async def test_reordered_packets_still_make_whole_frames(self):
        relay, port = await self.relay()
        owner, client, _ = await self.session(port)
        relay.reorder = 0.2
        rng = random.Random(6)
        frames = {n: rng.randbytes(rng.randint(200, 20000)) for n in range(1, 51)}
        for frame_id, frame in frames.items():
            owner.session.send_frame(frame_id, frame, False, 0.0)
            await asyncio.sleep(0.002)
        relay.reorder = 0.0
        for _ in range(3):   # each packet that passes brings the held ones a step closer to going
            owner.session.send_packet(b"\x09end")
            await asyncio.sleep(0.01)
        expected = sum(len(dt.packetize(i, f, False, 0.0)) for i, f in frames.items())
        self.assertTrue(await until(lambda: sum(len(p) for p in client.frames().values()) == expected, 3.0))
        for frame_id, frame in frames.items():
            self.assertEqual(dt.reassemble(client.frames()[frame_id]), frame)


class IdleTimeoutTest(SessionCase):
    idle_timeout = 1

    async def test_path_going_dead_ends_the_session(self):
        relay, port = await self.relay()
        owner, _client, _ = await self.session(port)
        relay.blocked = True
        self.assertTrue(await until(lambda: owner.count("detach") == 1, 4.0),
                        "the session outlived its connection's idle timeout")


class TokenTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.server = dt.DatagramServer("127.0.0.1", 0, *make_certificate(self.folder.name))
        self.clock = mock.Mock(monotonic=mock.Mock(return_value=1000.0))
        patcher = mock.patch.object(dt, "time", self.clock)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_token_is_good_once(self):
        owner = object()
        token = self.server.issue_token(owner)
        self.assertIs(self.server.redeem(token), owner)
        self.assertIsNone(self.server.redeem(token))

    def test_token_expires(self):
        token = self.server.issue_token(object())
        self.clock.monotonic.return_value += dt.TOKEN_SECONDS + 1
        self.assertIsNone(self.server.redeem(token))

    def test_expired_tokens_are_not_kept(self):
        for _ in range(50):
            self.server.issue_token(object())
            self.clock.monotonic.return_value += dt.TOKEN_SECONDS + 1
        self.assertEqual(len(self.server.tokens), 1)


class SteadyWindowTest(unittest.TestCase):
    def test_loss_does_not_shrink_the_window(self):
        window = dt.SteadyWindow(max_datagram_size=1200)
        packets = [mock.Mock(sent_bytes=1200) for _ in range(10)]
        for packet in packets:
            window.on_packet_sent(packet=packet)
        self.assertEqual((window.bytes_in_flight, window.max_in_flight), (12000, 12000))
        window.on_packets_lost(now=1.0, packets=packets[:4])
        window.on_packets_expired(packets=packets[4:6])
        for packet in packets[6:]:
            window.on_packet_acked(now=1.0, packet=packet)
        self.assertEqual((window.bytes_in_flight, window.lost_packets), (0, 4))
        self.assertEqual(window.congestion_window, dt.SteadyWindow.WINDOW_BYTES)


if __name__ == "__main__":
    unittest.main(verbosity=2)
