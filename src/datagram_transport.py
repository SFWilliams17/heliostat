"""Video over unreliable datagrams: WebTransport (HTTP/3 over QUIC) with forward error correction.

Why: over TCP (the WebSocket), one lost packet holds up every frame behind it until it is sent again. Datagrams are
never resent: a lost one is either rebuilt from the error-correction packets that travel with its frame, or the frame
is given up and the viewer moves on to the next key frame. Nothing waits behind a loss.

Pieces:
- `DatagramServer`: a QUIC server on the same port number as the web server, but UDP, accepting WebTransport
  sessions at `/wt?token=...`. The token is handed to an already signed-in page over its WebSocket, so the cookie
  sign-in still guards the stream (WebTransport does not send cookies).
- `packetize()`: splits one encoded frame into datagrams and adds Reed-Solomon parity packets. The data packets are
  dealt into interleaved blocks of at most BLOCK_DATA (data packet i is in block i % blocks), and each block gets
  `parity_rows()` parity packets. Any k of a block's k data and m parity packets rebuild it, so a block survives
  any m losses, and a burst of consecutive losses is spread over the blocks.

The code: systematic Reed-Solomon over GF(256) (polynomial 0x11d) with a Cauchy matrix. Parity row r of a block is
the sum over its data packets j of COEF[r][j] * data[j], byte by byte, with the last data packet padded with zeros.
COEF is the Cauchy matrix 1 / (r ^ (MAX_PARITY_ROWS + j)), scaled so that its first row and first column are all
ones: every square piece of it is still invertible, which is what lets any k packets rebuild a block, and row 0 is
the plain XOR of the block. datagram.js builds the same matrix.

Datagram layout (little-endian), every packet:
    u8  kind         2 = frame data, 3 = parity
    u8  flags        bit 0 = key frame
    u32 frame id
    u16 index        data: 0..data_count-1; parity: row * blocks + block, 0..blocks * parity rows - 1
    u16 data count   data packets in this frame
    u16 blocks       Reed-Solomon blocks in this frame; data packet i is in block i % blocks, as its i // blocks-th
    u32 frame length bytes in the whole frame
    f64 timestamp    microseconds, as on the WebSocket
    u8  parity rows  parity packets per block
    ... payload      data: size = ceil(frame length / data count) bytes (at most PAYLOAD; split() picks the count),
                     the last packet the rest, frame length - (data count - 1) * size, which is 1 to size bytes
                     (0 only for an empty frame).
                     parity: as long as the longest data packet of its block, so size, except in a block whose
                     only data packet is the last (block = data count - 1), where it is that packet's length.
                     Shorter data packets count as padded with zeros, which is why the parity can stop there.
Datagrams from the page: u8 kind 4 = acknowledgement (u32 frame id), 5 = frame given up (u32 frame id),
8 = done with every frame up to this one (u32 frame id; repeated every 100 ms, in case an acknowledgement was lost),
6 = input (UTF-8 JSON after the kind byte; input_datagrams.py has the format).
Datagrams to the page, besides video: u8 kind 7 = input applied (u32 events, u32 absolute, u32 relative);
kind 9 = audio (audio_stream.py has the layout).
"""
import asyncio
import collections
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
        self.max_burst = 0          # most packets handed to QUIC between two transmit() calls, since the last report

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

HEADER = struct.Struct("<BBIHHHIdB")
PAYLOAD = 1000          # bytes of frame per datagram; with headers this stays under Chrome's datagram size limit
# Data packets per Reed-Solomon block, at most. Encoding costs about one pass over the frame per parity row, and the
# rows a block needs grow with its size, so larger blocks would cost more time on the event loop for little gain.
BLOCK_DATA = 24
# What the page accepts, and the size of the coefficient matrix (MAX_PARITY_ROWS + MAX_BLOCK_DATA <= 256).
MAX_BLOCK_DATA = 64
MAX_PARITY_ROWS = 32
# The largest datagram handed to QUIC. aioquic puts at most 1200 bytes in a UDP packet and never splits a datagram
# or gives one up: one that cannot fit stays at the head of its queue, and nothing behind it is ever sent. 1150 fits
# whatever the connection id length (1200 less 23 of packet header, 16 of encryption tag, 3 of frame header and up
# to 8 for the session's stream number).
MAX_DATAGRAM = 1150
KIND_DATA, KIND_PARITY, KIND_ACK, KIND_LOST, KIND_INPUT, KIND_INPUT_ACK, KIND_DONE = 2, 3, 4, 5, 6, 7, 8
INPUT_ACK = struct.Struct("<BIII")
TOKEN_SECONDS = 30
# Video packets aioquic may hold at once (see DatagramSession.priority): sound and input acknowledgements wait behind
# at most this many, about 6 ms at 50 Mbit/s, and it is twice the pacer's burst so a burst never finds it empty.
VIDEO_PENDING = 32


def _galois():
    """Powers and logarithms of 2 in GF(256) with the polynomial 0x11d. EXP is doubled so EXP[LOG[a] + LOG[b]]
    needs no modulo."""
    exp, log = [0] * 510, [0] * 256
    x = 1
    for i in range(255):
        exp[i] = exp[i + 255] = x
        log[x] = i
        x <<= 1
        if x & 0x100:
            x ^= 0x11D
    return exp, log


EXP, LOG = _galois()


def gf_mul(a, b):
    return EXP[LOG[a] + LOG[b]] if a and b else 0


def gf_inv(a):
    return EXP[255 - LOG[a]]


def _coefficients():
    cauchy = [[gf_inv(r ^ (MAX_PARITY_ROWS + j)) for j in range(MAX_BLOCK_DATA)] for r in range(MAX_PARITY_ROWS)]
    columns = [gf_inv(c) for c in cauchy[0]]
    scaled = [[gf_mul(c, columns[j]) for j, c in enumerate(row)] for row in cauchy]   # row 0 all ones
    return [[gf_mul(c, gf_inv(row[0])) for c in row] for row in scaled]                # column 0 all ones


COEF = _coefficients()
# MUL[c] is the table for bytes.translate that multiplies every byte by c: the multiply runs in C, not byte by byte.
MUL = [bytes(256)] + [bytes([0] + [EXP[LOG[c] + LOG[x]] for x in range(1, 256)]) for c in range(1, 256)]


def parity_rows(block_data, key):
    """Parity packets per block for blocks of up to block_data data packets.

    A fifth of the block plus one, so a block of 24 has 6 (25%) and one of 17 has 5 (29%); a key frame gets one
    more, since losing it costs another key frame and they are rare enough that the bytes do not matter. At 3% random
    loss under 0.05% of frames of 17 to 500 kB cannot be rebuilt (key frames of 130 to 230 kB: under 0.003%),
    against 3.7% to 71% with one XOR parity per five packets. Without the plus one it would be up to 0.4%."""
    return -(-block_data // 5) + (2 if key else 1)


def split(length):
    """How a frame of this many bytes is cut: (data packets, bytes in each but the last, bytes in the last).

    As few packets of at most PAYLOAD as will hold it, all the same size but the last, which is the same or
    shorter. Parity packets are never longer than the longest data packet of their block, so cutting evenly, rather
    than into full packets and a short remainder, keeps them short for frames of a few packets. And a frame of 2 to
    1000 bytes goes as two halves: its two parity packets are then halves too (twice the frame on the wire as
    parity, not four times), and any two of its four packets still rebuild it."""
    data_count = max(-(-length // PAYLOAD), min(length, 2), 1)
    size = -(-length // data_count)
    return data_count, size, length - (data_count - 1) * size


def parity_size(data_count, size, last, block):
    """Bytes in a parity packet of this block: as long as the block's longest data packet. That is `size`, except
    for a block whose only data packet is the frame's last (block == data_count - 1), which is that packet's length.
    Bytes past the longest are zeros in every data packet of the block, so they would be zeros in the parity too."""
    return last if block == data_count - 1 else size


def packetize(frame_id, frame, key, timestamp_us, block_data=BLOCK_DATA, rows=None):
    """Split one encoded frame into data datagrams plus Reed-Solomon parity datagrams (rows: parity per block,
    parity_rows() by default)."""
    return [p for part in frame_packets(frame_id, frame, key, timestamp_us, block_data, rows) for p in part]


def frame_packets(frame_id, frame, key, timestamp_us, block_data=BLOCK_DATA, rows=None):
    """As packetize(), in two lists: the data packets, then the parity packets. Working out the parity takes about
    1.7 ms for a 230 kB key frame, and the data can be on its way meanwhile."""
    data_count, size, last = split(len(frame))
    blocks = -(-data_count // block_data)
    k = -(-data_count // blocks)                # data packets in the largest block
    if rows is None:
        rows = parity_rows(k, key)
    if not (k <= MAX_BLOCK_DATA and 1 <= rows <= MAX_PARITY_ROWS and blocks * rows <= 0xFFFF):
        raise ValueError(f"{data_count} data packets in {blocks} blocks with {rows} parity rows do not fit the layout")
    flags = 1 if key else 0

    def header(kind, index):
        return HEADER.pack(kind, flags, frame_id, index, data_count, blocks, len(frame), timestamp_us, rows)
    yield [header(KIND_DATA, i) + frame[i * size:(i + 1) * size] for i in range(data_count)]
    # This runs on the event loop thread, so the arithmetic is on whole slices, never byte by byte. Packets j * blocks
    # to j * blocks + blocks - 1, the j-th of every block, are one contiguous slice of the frame, and they all take
    # the same coefficient in a given row. So each row costs one bytes.translate (the multiply) and one
    # int.from_bytes per slice, and the sum is an integer XOR. The frame is padded with zeros to whole slices: a
    # block with one packet fewer than the largest, and the short last packet, count as zeros, as the page takes them.
    width = blocks * size
    padded = frame.ljust(k * width, b"\0")
    sums = [0] * rows
    for j in range(k):
        piece = padded[j * width:(j + 1) * width]
        plain = int.from_bytes(piece, "big")
        for r in range(rows):
            c = COEF[r][j]
            sums[r] ^= plain if c == 1 else int.from_bytes(piece.translate(MUL[c]), "big")
    packets = []
    for r, total in enumerate(sums):
        parity = total.to_bytes(width, "big")
        for b in range(blocks):
            packets.append(header(KIND_PARITY, r * blocks + b)
                           + parity[b * size:b * size + parity_size(data_count, size, last, b)])
    yield packets


def _invert(matrix):
    """Inverse of a square matrix over GF(256), by Gauss-Jordan elimination."""
    n = len(matrix)
    rows = [list(row) + [int(i == j) for j in range(n)] for i, row in enumerate(matrix)]
    for col in range(n):
        pivot = next(r for r in range(col, n) if rows[r][col])  # always there: COEF's square pieces are invertible
        rows[col], rows[pivot] = rows[pivot], rows[col]
        scale = gf_inv(rows[col][col])
        rows[col] = [gf_mul(v, scale) for v in rows[col]]
        for r in range(n):
            factor = rows[r][col]
            if r != col and factor:
                rows[r] = [v ^ gf_mul(factor, w) for v, w in zip(rows[r], rows[col])]
    return [row[n:] for row in rows]


def reassemble(packets):
    """Rebuild a frame from whatever packets arrived (for tests; the page does this in JavaScript).
    Returns the frame bytes, or None if too much was lost."""
    data, parity, meta = {}, {}, None
    for p in packets:
        kind, flags, frame_id, index, data_count, blocks, length, ts, rows = HEADER.unpack_from(p)
        if meta is None:
            meta = (data_count, blocks, length, rows)
        (data if kind == KIND_DATA else parity)[index] = p[HEADER.size:]
    if meta is None:
        return None
    data_count, blocks, length, rows = meta
    size = -(-length // data_count)                     # as split() cut it
    last = length - (data_count - 1) * size
    for b in range(blocks):
        members = range(b, data_count, blocks)          # members[j] is the block's j-th data packet
        missing = [j for j, i in enumerate(members) if i not in data]
        if not missing:
            continue
        have = [r for r in range(rows) if r * blocks + b in parity][:len(missing)]
        if len(have) < len(missing):
            return None
        width = parity_size(data_count, size, last, b)
        # Each parity row less the packets that arrived leaves a sum of the missing ones; solve for them.
        sums = []
        for r in have:
            total = int.from_bytes(parity[r * blocks + b], "big")
            for j, i in enumerate(members):
                if i in data:
                    chunk = data[i].ljust(width, b"\0")
                    total ^= int.from_bytes(chunk.translate(MUL[COEF[r][j]]), "big")
            sums.append(total.to_bytes(width, "big"))
        inverse = _invert([[COEF[r][j] for j in missing] for r in have])
        for y, j in enumerate(missing):
            total = 0
            for x, s in enumerate(sums):
                total ^= int.from_bytes(s.translate(MUL[inverse[y][x]]), "big")
            rebuilt = total.to_bytes(width, "big")
            i = members[j]
            data[i] = rebuilt[:last] if i == data_count - 1 else rebuilt[:size]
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
        # aioquic keeps one queue of datagrams. A key frame larger than the window would sit in it for a round
        # trip or more, with sound and input acknowledgements behind it. So datagrams wait here instead: sound and
        # acknowledgements first, and video only while aioquic holds fewer than VIDEO_PENDING packets. The
        # protocol tops these up on every transmit (_Protocol.transmit), including its pacing timer's.
        self.priority = collections.deque()
        self.video = collections.deque()

    def end(self):
        """The session is over (the page closed it, or its connection ended): video goes back to the WebSocket."""
        if not self.closed:
            self.closed = True
            self.priority.clear()
            self.video.clear()
            if self.last_frame is not None:
                # Nothing sent here will be acknowledged now. Flow control sends nothing while old frames wait
                # for their acknowledgements, so left waiting they would stop the stream on the WebSocket too.
                self.owner.on_datagram_done(self.last_frame)
            self.owner.detach_datagrams(self)

    def send_frame(self, frame_id, frame, key, timestamp_us):
        """Call on the event loop thread. True once all data and parity are queued to go out (not sent or ACKed)."""
        if self.closed:
            self.owner.on_datagram_done(frame_id)  # handed over just before the session ended: not sent, see end()
            return False
        self.last_frame = frame_id
        for part in frame_packets(frame_id, frame, key, timestamp_us):   # data, then parity
            self.video.extend(part)
        return self.flush()

    def flush(self):
        """Queue what is waiting into aioquic and send. False if the connection has gone."""
        try:
            self.protocol.transmit()   # tops up through fill()
        except Exception as error:  # connection gone between the check and the send
            print(f"datagrams: send failed: {error}", flush=True)
            self.end()
            return False
        return not self.closed

    def fill(self):
        """Move waiting datagrams into aioquic's queue: all of sound and acknowledgements, then video up to
        VIDEO_PENDING packets held there. Called by _Protocol.transmit; any error ends the session there."""
        if self.closed:
            return
        quic = self.protocol._quic
        while self.priority:
            self.protocol.h3.send_datagram(self.stream_id, self.priority.popleft())
            self.sent_packets += 1
        pending = getattr(quic, "_datagrams_pending", None)
        room = len(self.video) if pending is None else VIDEO_PENDING - len(pending)
        moved = 0
        while self.video and moved < room:
            self.protocol.h3.send_datagram(self.stream_id, self.video.popleft())
            self.sent_packets += 1
            moved += 1
        # What aioquic's pacer is given at once (its own burst is min(window / 4, 16 packets)), so the spacing of
        # a key frame can be measured before any pacing is added.
        cc = getattr(getattr(quic, "_loss", None), "_cc", None)
        if moved and hasattr(cc, "max_burst"):
            cc.max_burst = max(cc.max_burst, moved)

    def stats(self):
        """QUIC's view of the path, for the sender's report. Reads aioquic internals; any of them may be missing."""
        quic = self.protocol._quic
        loss = getattr(quic, "_loss", None)
        cc = getattr(loss, "_cc", None)
        out = {"sentPackets": self.sent_packets, "inputDatagrams": self.input_datagrams,
               "pending": len(getattr(quic, "_datagrams_pending", ())) + len(self.video) + len(self.priority),
               "rttMs": round(getattr(loss, "_rtt_smoothed", 0) * 1000, 1),
               "rttLatestMs": round(getattr(loss, "_rtt_latest", 0) * 1000, 1),
               "inFlight": getattr(cc, "bytes_in_flight", None),
               "window": getattr(cc, "congestion_window", None)}
        if hasattr(cc, "lost_packets"):
            out["quicLost"] = cc.lost_packets
            out["maxInFlight"] = cc.max_in_flight
            cc.max_in_flight = cc.bytes_in_flight
            out["maxBurst"] = getattr(cc, "max_burst", None)
            cc.max_burst = 0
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
        self.priority.append(packet)
        self.flush()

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
                self.priority.append(INPUT_ACK.pack(KIND_INPUT_ACK, *applied))
                self.flush()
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

    def transmit(self):
        """aioquic calls this after every event and on its timers (pacing, loss detection), so the sessions' own
        queues are topped up whenever QUIC can send more."""
        for session in list(getattr(self, "sessions", {}).values()):   # aioquic may transmit before __init__ ends
            try:
                session.fill()
            except Exception as error:  # connection gone between the check and the send
                print(f"datagrams: send failed: {error}", flush=True)
                session.end()
        super().transmit()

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
