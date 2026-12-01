"""Video over unreliable datagrams: WebTransport (HTTP/3 over QUIC) with forward error correction.

Why: over TCP (the WebSocket), one lost packet holds up every frame behind it until it is sent again. Datagrams are
never resent: a lost one is either rebuilt from the error-correction packets that travel with its frame, or the frame
is given up and the viewer moves on to the next key frame. Nothing waits behind a loss.

Pieces:
- `DatagramServer`: a QUIC server on the same port number as the web server, but UDP, accepting WebTransport
  sessions at `/wt?token=...`. The token is handed to an already signed-in page over its WebSocket, so the cookie
  sign-in still guards the stream (WebTransport does not send cookies).
- `packetize()`: splits one encoded frame into datagrams and adds XOR parity packets. Packets are spread over
  interleaved groups (packet i is in group i % groups), so a burst of consecutive losses lands in different groups;
  each group's parity rebuilds one missing packet of that group.

Datagram layout (little-endian), every packet:
    u8  kind         2 = frame data, 3 = parity
    u8  flags        bit 0 = key frame
    u32 frame id
    u16 index        data: 0..data_count-1; parity: group number
    u16 data count   data packets in this frame
    u16 groups       parity packets in this frame (one per group)
    u32 frame length bytes in the whole frame
    f64 timestamp    microseconds, as on the WebSocket
    ... payload      up to PAYLOAD bytes (data), or the XOR of its group's payloads padded to PAYLOAD (parity)
Datagrams from the page: u8 kind 4 = acknowledgement (u32 frame id), 5 = frame given up (u32 frame id),
8 = done with every frame up to this one (u32 frame id; repeated every 100 ms, in case an acknowledgement was lost),
6 = input (UTF-8 JSON after the kind byte; input_datagrams.py has the format).
Datagrams to the page, besides video: u8 kind 7 = input applied (u32 events, u32 absolute, u32 relative);
kind 9 = audio (audio_stream.py has the layout).
"""
import asyncio
import json
import secrets
import struct
import time

from aioquic.asyncio import QuicConnectionProtocol, serve
from aioquic.h3.connection import H3_ALPN, H3Connection
from aioquic.h3.events import DataReceived, DatagramReceived, HeadersReceived
from aioquic.quic.configuration import QuicConfiguration
from aioquic.quic.congestion.base import QuicCongestionControl, register_congestion_control
from aioquic.quic.events import ConnectionTerminated, ProtocolNegotiated, QuicEvent, StreamReset

from input_datagrams import InputReceiver


class SteadyWindow(QuicCongestionControl):
    """QUIC congestion control that does not shrink its window when packets are lost.

    QUIC's usual algorithm (New Reno) halves the sending window on every loss, treating loss as congestion. On a
    lossy but uncongested link (Wi-Fi, mobile) that throttles the stream to a trickle: 28 kbit/s was measured with 3%
    random loss. The stream's rate is already set by flow_control.py, which backs off when acknowledgements show
    a queue building (the sign of real congestion), so here QUIC only needs a fixed cap on data in flight.
    """

    WINDOW_BYTES = 512 * 1024  # about half a second at 8 Mbit/s

    def __init__(self, *, max_datagram_size):
        super().__init__(max_datagram_size=max_datagram_size)
        self.congestion_window = self.WINDOW_BYTES
        self.lost_packets = 0
        self.max_in_flight = 0

    def on_packet_acked(self, *, now, packet):
        self.bytes_in_flight -= packet.sent_bytes

    def on_packet_sent(self, *, packet):
        self.bytes_in_flight += packet.sent_bytes
        self.max_in_flight = max(self.max_in_flight, self.bytes_in_flight)

    def on_packets_expired(self, *, packets):
        for packet in packets:
            self.bytes_in_flight -= packet.sent_bytes

    def on_packets_lost(self, *, now, packets):
        for packet in packets:
            self.bytes_in_flight -= packet.sent_bytes
        self.lost_packets += len(packets)

    def on_rtt_measurement(self, *, now, rtt):
        pass


register_congestion_control("heliostat-steady", SteadyWindow)

HEADER = struct.Struct("<BBIHHHId")
PAYLOAD = 1000          # bytes of frame per datagram; with headers this stays under Chrome's datagram size limit
GROUP_SIZE = 5          # data packets per parity packet (20% overhead)
# The largest datagram handed to QUIC. aioquic puts at most 1200 bytes in a UDP packet and never splits a datagram
# or gives one up: one that cannot fit stays at the head of its queue, and nothing behind it is ever sent. 1150 fits
# whatever the connection id length (1200 less 23 of packet header, 16 of encryption tag, 3 of frame header and up
# to 8 for the session's stream number).
MAX_DATAGRAM = 1150
KIND_DATA, KIND_PARITY, KIND_ACK, KIND_LOST, KIND_INPUT, KIND_INPUT_ACK, KIND_DONE = 2, 3, 4, 5, 6, 7, 8
INPUT_ACK = struct.Struct("<BIII")
TOKEN_SECONDS = 30


def packetize(frame_id, frame, key, timestamp_us, group_size=GROUP_SIZE):
    """Split one encoded frame into data datagrams plus interleaved XOR parity datagrams."""
    data_count = max(1, -(-len(frame) // PAYLOAD))
    groups = max(1, -(-data_count // group_size))
    flags = 1 if key else 0
    chunks = [frame[i * PAYLOAD:(i + 1) * PAYLOAD] for i in range(data_count)]
    packets = []
    for i, chunk in enumerate(chunks):
        packets.append(HEADER.pack(KIND_DATA, flags, frame_id, i, data_count, groups, len(frame), timestamp_us) + chunk)
    for g in range(groups):
        # XOR as whole numbers: this runs on the event loop thread, and a byte-by-byte loop took 0.9 ms for a 17 kB
        # frame and 28 ms for a 500 kB key frame (0.03 ms and 1 ms this way).
        parity = 0
        for chunk in chunks[g::groups]:
            parity ^= int.from_bytes(chunk.ljust(PAYLOAD, b"\0"), "big")  # only a frame's last chunk is short
        packets.append(HEADER.pack(KIND_PARITY, flags, frame_id, g, data_count, groups, len(frame), timestamp_us)
                       + parity.to_bytes(PAYLOAD, "big"))
    return packets


def reassemble(packets):
    """Rebuild a frame from whatever packets arrived (for tests; the page does this in JavaScript).
    Returns the frame bytes, or None if too much was lost."""
    data, parity, meta = {}, {}, None
    for p in packets:
        kind, flags, frame_id, index, data_count, groups, length, ts = HEADER.unpack_from(p)
        meta = (data_count, groups, length)
        (data if kind == KIND_DATA else parity)[index] = p[HEADER.size:]
    if meta is None:
        return None
    data_count, groups, length = meta
    for g in range(groups):
        members = list(range(g, data_count, groups))
        missing = [i for i in members if i not in data]
        if not missing:
            continue
        if len(missing) > 1 or g not in parity:
            return None
        rebuilt = bytearray(parity[g])
        for i in members:
            if i in data:
                for j, b in enumerate(data[i]):
                    rebuilt[j] ^= b
        size = PAYLOAD if missing[0] < data_count - 1 else length - (data_count - 1) * PAYLOAD
        data[missing[0]] = bytes(rebuilt[:size])
    return b"".join(data[i] for i in range(data_count))


class DatagramSession:
    """One WebTransport session, tied to the viewer's WebSocket session that issued its token."""

    def __init__(self, protocol, stream_id, owner):
        self.protocol = protocol
        self.stream_id = stream_id
        self.owner = owner          # the sender's Session: gets on_datagram_ack / on_datagram_lost, and input (handle)
        self.closed = False
        self.sent_packets = 0
        self.oversize = 0
        self.last_frame = None      # id of the last frame sent here
        self.input = InputReceiver(owner.handle)
        self.input_datagrams = 0

    def end(self):
        """The session is over (the page closed it, or its connection ended): video goes back to the WebSocket."""
        if not self.closed:
            self.closed = True
            if self.last_frame is not None:
                # Nothing sent here will be acknowledged now. Flow control sends nothing while old frames wait
                # for their acknowledgements, so left waiting they would stop the stream on the WebSocket too.
                self.owner.on_datagram_done(self.last_frame)
            self.owner.detach_datagrams(self)

    def send_frame(self, frame_id, frame, key, timestamp_us):
        """Call on the event loop thread."""
        if self.closed:
            self.owner.on_datagram_done(frame_id)  # handed over just before the session ended: not sent, see end()
            return
        try:
            self.last_frame = frame_id
            for packet in packetize(frame_id, frame, key, timestamp_us):
                self.protocol.h3.send_datagram(self.stream_id, packet)
                self.sent_packets += 1
            self.protocol.transmit()
        except Exception as error:  # connection gone between the check and the send
            print(f"datagrams: send failed: {error}", flush=True)
            self.end()

    def stats(self):
        """QUIC's view of the path, for the sender's report. Reads aioquic internals; any of them may be missing."""
        quic = self.protocol._quic
        loss = getattr(quic, "_loss", None)
        cc = getattr(loss, "_cc", None)
        out = {"sentPackets": self.sent_packets, "inputDatagrams": self.input_datagrams,
               "pending": len(getattr(quic, "_datagrams_pending", ())),
               "rttMs": round(getattr(loss, "_rtt_smoothed", 0) * 1000, 1),
               "rttLatestMs": round(getattr(loss, "_rtt_latest", 0) * 1000, 1),
               "inFlight": getattr(cc, "bytes_in_flight", None),
               "window": getattr(cc, "congestion_window", None)}
        if hasattr(cc, "lost_packets"):
            out["quicLost"] = cc.lost_packets
            out["maxInFlight"] = cc.max_in_flight
            cc.max_in_flight = cc.bytes_in_flight
        return out

    def send_packet(self, packet):
        """One ready-made datagram (audio, audio_stream.py). Call on the event loop thread."""
        if self.closed:
            return
        if len(packet) > MAX_DATAGRAM:  # it would block every datagram queued after it, for good
            self.oversize += 1
            if self.oversize == 1:
                print(f"datagrams: dropping a {len(packet)} byte datagram, the most that fits is {MAX_DATAGRAM}",
                      flush=True)
            return
        try:
            self.protocol.h3.send_datagram(self.stream_id, packet)
            self.sent_packets += 1
            self.protocol.transmit()
        except Exception as error:
            print(f"datagrams: send failed: {error}", flush=True)
            self.end()

    def on_datagram(self, data):
        if len(data) < 2:
            return
        kind = data[0]
        if kind == KIND_INPUT:
            try:
                applied = self.input.receive(json.loads(data[1:].decode()))
            except (ValueError, KeyError, TypeError) as error:
                print(f"datagrams: bad input datagram: {error}", flush=True)
                return
            self.input_datagrams += 1
            if not self.closed:
                self.protocol.h3.send_datagram(self.stream_id, INPUT_ACK.pack(KIND_INPUT_ACK, *applied))
                self.protocol.transmit()
            return
        if len(data) < 5:
            return
        (frame_id,) = struct.unpack_from("<I", data, 1)
        if kind == KIND_ACK:
            self.owner.on_datagram_ack(frame_id)
        elif kind == KIND_LOST:
            self.owner.on_datagram_lost(frame_id)
        elif kind == KIND_DONE:
            self.owner.on_datagram_done(frame_id)


class _Protocol(QuicConnectionProtocol):
    def __init__(self, *args, server=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.server = server
        self.h3 = None
        self.sessions = {}

    def quic_event_received(self, event: QuicEvent):
        if isinstance(event, ConnectionTerminated):
            # Closed by the page, timed out, or failed. aioquic's server never calls connection_lost on a
            # connection's protocol (all connections share one UDP socket), so this event is the only notice.
            self._end_sessions()
            return
        if isinstance(event, StreamReset):
            self._end_session(event.stream_id)
        if isinstance(event, ProtocolNegotiated) and event.alpn_protocol in H3_ALPN:
            self.h3 = H3Connection(self._quic, enable_webtransport=True)
        if self.h3 is None:
            return
        for h3_event in self.h3.handle_event(event):
            self._h3_event(h3_event)

    def _end_session(self, stream_id):
        """The page closed the session but not the connection: a WebTransport session ends with its stream."""
        session = self.sessions.pop(stream_id, None)
        if session:
            session.end()
            self._quic.send_stream_data(stream_id, b"", end_stream=True)

    def _end_sessions(self):
        for session in self.sessions.values():
            session.end()
        self.sessions.clear()

    def _h3_event(self, event):
        if isinstance(event, HeadersReceived):
            # Anyone who can reach the port gets this far, signed in or not: bytes that are not UTF-8 must not raise.
            headers = {k.decode(errors="replace"): v.decode(errors="replace") for k, v in event.headers}
            path = headers.get(":path", "")
            ok = (headers.get(":method") == "CONNECT" and headers.get(":protocol") == "webtransport"
                  and path.startswith("/wt?token="))
            owner = self.server.redeem(path.split("token=", 1)[1]) if ok else None
            if owner is None:
                self.h3.send_headers(event.stream_id, [(b":status", b"403")], end_stream=True)
            else:
                self.h3.send_headers(event.stream_id, [(b":status", b"200"),
                                                       (b"sec-webtransport-http3-draft", b"draft02")])
                session = DatagramSession(self, event.stream_id, owner)
                self.sessions[event.stream_id] = session
                owner.attach_datagrams(session)
            self.transmit()
        elif isinstance(event, DatagramReceived):
            session = self.sessions.get(event.stream_id)
            if session:
                try:
                    session.on_datagram(event.data)
                except Exception as error:  # whatever one datagram holds, the ones after it are still handled
                    print(f"datagrams: bad datagram: {error!r}", flush=True)
        elif isinstance(event, DataReceived) and event.stream_ended:
            self._end_session(event.stream_id)

    def connection_lost(self, exc):
        self._end_sessions()
        super().connection_lost(exc)


class DatagramServer:
    """With `cert` and `key` (files), QUIC uses that certificate. With neither, it makes its own short-lived one
    (web_auth.short_lived_certificate) and replaces it while running, because Chrome trusts a self-signed certificate
    for WebTransport only by hash. Those certificates and keys live in memory only; `certificate_hashes()` is what the
    page needs. Each lasts `cert_lifetime` seconds and is made a third of that before it is first used, so the page
    can be given the hash of the next one too: a page told the current hash just before a replacement still finds
    its certificate on the server when it connects. Existing connections are not touched by a replacement."""

    def __init__(self, host, port, cert, key, congestion="heliostat-steady", cert_lifetime=None):
        self.host, self.port = host, port
        self.config = QuicConfiguration(alpn_protocols=H3_ALPN, is_client=False, max_datagram_frame_size=65536,
                                        idle_timeout=15, congestion_control_algorithm=congestion)
        self.certs = []             # self-signed mode: [serving now, next], each (certificate, key, hash, expires)
        self.rotation = None
        if cert is None:
            import web_auth
            self.cert_lifetime = cert_lifetime or web_auth.QUIC_CERT_SECONDS
            self.interval = self.cert_lifetime / 3
            self.certs = [self._make_certificate(), self._make_certificate()]
            self._serve_first()
        else:
            self.config.load_cert_chain(cert, key)
        self.tokens = {}            # token -> (owner, expiry)
        self.server = None

    def _make_certificate(self):
        import web_auth
        cert, key, digest = web_auth.short_lived_certificate(self.cert_lifetime)
        return cert, key, digest, time.time() + self.cert_lifetime

    def _serve_first(self):
        # aioquic reads these when a connection starts, so only new connections get the new certificate.
        self.config.certificate, self.config.private_key = self.certs[0][:2]
        self.config.certificate_chain = []
        self.rotate_at = time.time() + self.interval

    def rotate_if_due(self):
        """Serve the next certificate once its turn has come, and make the one after. Wall-clock time, so a host that
        slept through several intervals does not keep serving a certificate that has expired."""
        now = time.time()
        if now < self.rotate_at:
            return
        if self.certs[1][3] - now < self.interval:  # the next one is nearly out of date too
            self.certs = [self._make_certificate(), self._make_certificate()]
        else:
            self.certs = [self.certs[1], self._make_certificate()]
        self._serve_first()

    def certificate_hashes(self):
        """Hex SHA-256 of the certificate served now and of the next one; [] when QUIC uses a certificate from files
        (a CA-issued one, which Chrome trusts without a hash)."""
        return [c[2] for c in self.certs]

    async def _rotate(self):
        while True:
            await asyncio.sleep(min(30, self.interval / 4))
            self.rotate_if_due()

    async def start(self):
        self.server = await serve(self.host, self.port, configuration=self.config,
                                  create_protocol=lambda *a, **k: _Protocol(*a, server=self, **k))
        if self.certs:
            self.rotation = asyncio.create_task(self._rotate())

    def close(self):
        """Close every connection and the UDP socket."""
        if self.rotation is not None:
            self.rotation.cancel()
            self.rotation = None
        if self.server is not None:
            self.server.close()
            self.server = None

    def issue_token(self, owner):
        now = time.monotonic()
        self.tokens = {t: v for t, v in self.tokens.items() if v[1] > now}
        token = secrets.token_urlsafe(24)
        self.tokens[token] = (owner, now + TOKEN_SECONDS)
        return token

    def redeem(self, token):
        entry = self.tokens.pop(token, None)
        if entry is None or entry[1] < time.monotonic():
            return None
        return entry[0]


if __name__ == "__main__":
    # Handshake test: accept any session and echo its datagrams back.
    import argparse

    class Echo:
        def attach_datagrams(self, session):
            print("session open", flush=True)
            self.session = session

        def detach_datagrams(self, session):
            print("session closed", flush=True)

        def on_datagram_ack(self, frame_id):
            pass

        def handle(self, message):
            pass

        def on_datagram_done(self, frame_id):
            pass

        def on_datagram_lost(self, frame_id):
            pass

    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8443)
    parser.add_argument("--cert", required=True)
    parser.add_argument("--key", required=True)
    a = parser.parse_args()
    server = DatagramServer("127.0.0.1", a.port, a.cert, a.key)
    echo = Echo()
    server.redeem = lambda token: echo
    original = DatagramSession.on_datagram

    def echo_back(self, data):
        self.protocol.h3.send_datagram(self.stream_id, data)
        self.protocol.transmit()
    DatagramSession.on_datagram = echo_back

    async def main():
        await server.start()
        print(f"WebTransport echo on udp 127.0.0.1:{a.port}", flush=True)
        await asyncio.Event().wait()
    asyncio.run(main())
