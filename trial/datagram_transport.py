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
  each group's parity rebuilds one missing packet of that group. Key frames get one parity packet per KEY_GROUP_SIZE
  data packets, other frames one per GROUP_SIZE (`parity_group()`). The page reads the group count from each packet,
  so the sender alone decides how much parity a frame gets.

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
from aioquic.h3.events import DatagramReceived, HeadersReceived
from aioquic.quic.configuration import QuicConfiguration
from aioquic.quic.congestion.base import QuicCongestionControl, register_congestion_control
from aioquic.quic.events import ProtocolNegotiated, QuicEvent

from input_datagrams import InputReceiver


class SteadyWindow(QuicCongestionControl):
    """QUIC congestion control that does not shrink its window when packets are lost.

    QUIC's usual algorithm (New Reno) halves the sending window on every loss, treating loss as congestion. On a
    lossy but uncongested link (Wi-Fi, mobile) that throttles the stream to a trickle: Run 17 measured 28 kbit/s on the
    3% loss profile. The stream's rate is already set by flow_control.py, which backs off when acknowledgements show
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

    def on_persistent_congestion(self):
        # aioquic 1.9 requires this (abstract since then; 1.2 had no such call). New Reno drops to two packets here;
        # the window stays put for the same reason it ignores loss above.
        pass

    def on_rtt_measurement(self, *, now, rtt):
        pass


register_congestion_control("heliostat-steady", SteadyWindow)

HEADER = struct.Struct("<BBIHHHId")
PAYLOAD = 1000          # bytes of frame per datagram; with headers this stays under Chrome's datagram size limit
GROUP_SIZE = 5          # data packets per parity packet (20% overhead)
# Key frames: one parity packet per two data packets (50%). A frame the page gives up waits for a key frame, and a key
# frame is dozens of packets: at 3% loss in order about a third of them were lost with GROUP_SIZE, a fifth with this
# (docs/baseline.md, "Key frame parity and one datagram per QUIC packet"). Key frames are rare on a clean link, so it
# costs little there; on a lossy link, where every lost frame asks for one, it adds a tenth to a sixth to the wire.
KEY_GROUP_SIZE = 2
SMALL_PACKET = 150      # bytes of frame; a data packet this small fits in one QUIC packet beside a parity packet
RECENT_FRAMES = 4096    # frames remembered per session, to count which kind the page gave up
KIND_DATA, KIND_PARITY, KIND_ACK, KIND_LOST, KIND_INPUT, KIND_INPUT_ACK, KIND_DONE = 2, 3, 4, 5, 6, 7, 8
INPUT_ACK = struct.Struct("<BIII")
TOKEN_SECONDS = 30


def parity_group(key):
    """Data packets per parity packet for a frame."""
    return KEY_GROUP_SIZE if key else GROUP_SIZE


def packetize(frame_id, frame, key, timestamp_us, group_size=None):
    """Split one encoded frame into data datagrams plus interleaved XOR parity datagrams. group_size: data packets per
    parity packet; by default parity_group(key)."""
    if group_size is None:
        group_size = parity_group(key)
    data_count = max(1, -(-len(frame) // PAYLOAD))
    groups = max(1, -(-data_count // group_size))
    flags = 1 if key else 0
    chunks = [frame[i * PAYLOAD:(i + 1) * PAYLOAD] for i in range(data_count)]
    packets = []
    for i, chunk in enumerate(chunks):
        packets.append(HEADER.pack(KIND_DATA, flags, frame_id, i, data_count, groups, len(frame), timestamp_us) + chunk)
    for g in range(groups):
        # XOR as one big integer per packet: a loop over bytes in Python took 44 ms for a 400 KB key frame, on the
        # event loop that also applies input.
        parity = 0
        for i in range(g, data_count, groups):
            parity ^= int.from_bytes(chunks[i], "little")   # a short last chunk is zero-padded at its far end
        packets.append(HEADER.pack(KIND_PARITY, flags, frame_id, g, data_count, groups, len(frame), timestamp_us)
                       + parity.to_bytes(PAYLOAD, "little"))
    return packets


def reassemble(packets):
    """Rebuild a frame from whatever packets arrived (for tests; the page does this in JavaScript).
    Returns the frame bytes, or None if too much was lost."""
    data, parity, meta = {}, {}, None
    for p in packets:
        kind, flags, frame_id, index, data_count, groups, length, ts = HEADER.unpack_from(p)
        meta = (data_count, groups, length)
        (data if kind == KIND_DATA else parity)[index] = p[HEADER.size:]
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
        self.input = InputReceiver(owner.handle)
        self.input_datagrams = 0
        # Which frames the page gave up, by kind, and what the error correction costs: for the sender's report.
        self.sent_frames = {}       # frame id -> (key frame, data packets), for the last RECENT_FRAMES frames
        self.lost_key = self.lost_delta = 0
        self.lost_delta_packets = self.delta_frames = self.delta_packets = 0
        self.data_packets = self.parity_packets = 0
        self.small_last = 0         # frames whose last data packet could have shared a QUIC packet with a parity packet

    def send_frame(self, frame_id, frame, key, timestamp_us):
        """Call on the event loop thread."""
        if self.closed:
            return
        data_count = max(1, -(-len(frame) // PAYLOAD))
        self.sent_frames[frame_id] = (key, data_count)
        self.sent_frames.pop(frame_id - RECENT_FRAMES, None)
        self.small_last += len(frame) - (data_count - 1) * PAYLOAD < SMALL_PACKET
        if not key:
            self.delta_frames += 1
            self.delta_packets += data_count
        try:
            for packet in packetize(frame_id, frame, key, timestamp_us):
                self.protocol.h3.send_datagram(self.stream_id, packet)
                self.sent_packets += 1
                if packet[0] == KIND_DATA:
                    self.data_packets += 1
                else:
                    self.parity_packets += 1
                # Each datagram in a QUIC packet of its own. aioquic fills a packet with as many pending datagrams
                # as fit (1200 bytes), so a data packet of under about 140 bytes (a frame that small, such as a
                # repeat of an unchanged picture, or the last piece of a larger one) went out in one packet with the
                # frame's parity, and one lost packet lost both: the frame could not be rebuilt.
                self.protocol.transmit()
        except Exception as error:  # connection gone between the check and the send
            print(f"datagrams: send failed: {error}", flush=True)
            self.close()

    def close(self):
        """End this session and its QUIC connection, so the page sees it close and goes back to the WebSocket
        (a session marked closed here but left open kept the page sending input that was never acknowledged)."""
        if self.closed:
            return
        self.closed = True
        self.owner.detach_datagrams(self)
        try:
            self.protocol.close()
        except Exception:
            pass

    def stats(self):
        """QUIC's view of the path, for the sender's report. Reads aioquic internals; any of them may be missing."""
        quic = self.protocol._quic
        loss = getattr(quic, "_loss", None)
        cc = getattr(loss, "_cc", None)
        out = {"sentPackets": self.sent_packets, "inputDatagrams": self.input_datagrams,
               "dataPackets": self.data_packets, "parityPackets": self.parity_packets,
               "lostKey": self.lost_key, "lostDelta": self.lost_delta, "lostDeltaPackets": self.lost_delta_packets,
               "deltaFrames": self.delta_frames, "deltaPackets": self.delta_packets, "smallLast": self.small_last,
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
        try:
            self.protocol.h3.send_datagram(self.stream_id, packet)
            self.sent_packets += 1
            self.protocol.transmit()
        except Exception as error:
            print(f"datagrams: send failed: {error}", flush=True)
            self.close()

    def on_datagram(self, data):
        if len(data) < 2:
            return
        kind = data[0]
        if self.closed:
            return
        self.owner.heard()
        if kind == KIND_INPUT:
            try:
                applied = self.input.receive(json.loads(data[1:].decode()))
            except Exception as error:   # anything the page sends must not stop this session's input
                print(f"datagrams: bad input datagram: {error!r}", flush=True)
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
            sent = self.sent_frames.pop(frame_id, None)
            if sent is not None:
                if sent[0]:
                    self.lost_key += 1
                else:
                    self.lost_delta += 1
                    self.lost_delta_packets += sent[1]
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
        if isinstance(event, ProtocolNegotiated) and event.alpn_protocol in H3_ALPN:
            self.h3 = H3Connection(self._quic, enable_webtransport=True)
        if self.h3 is None:
            return
        for h3_event in self.h3.handle_event(event):
            self._h3_event(h3_event)

    def _h3_event(self, event):
        if isinstance(event, HeadersReceived):
            headers = {k.decode("utf-8", "replace"): v.decode("utf-8", "replace") for k, v in event.headers}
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
                session.on_datagram(event.data)

    def connection_lost(self, exc):
        for session in self.sessions.values():
            session.closed = True
            session.owner.detach_datagrams(session)
        super().connection_lost(exc)


class DatagramServer:
    def __init__(self, host, port, cert, key, congestion="heliostat-steady"):
        self.host, self.port = host, port
        self.config = QuicConfiguration(alpn_protocols=H3_ALPN, is_client=False, max_datagram_frame_size=65536,
                                        idle_timeout=15, congestion_control_algorithm=congestion)
        self.config.load_cert_chain(cert, key)
        self.tokens = {}            # token -> (owner, expiry)

    async def start(self):
        await serve(self.host, self.port, configuration=self.config,
                    create_protocol=lambda *a, **k: _Protocol(*a, server=self, **k))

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
        if getattr(entry[0], "stopped", False):   # its WebSocket closed before the page used the token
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

        def heard(self):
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
