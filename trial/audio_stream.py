"""Desktop sound to the viewer: capture what plays on the host, encode it as Opus, hand out small packets.

- Capture: the monitor of the desktop's sound output through PipeWire's PulseAudio interface (`pulsesrc`), so
  whatever an app plays is what the viewer hears. On a host with no sound card, PipeWire's "Dummy Output" works.
- Encode: Opus in 10 ms packets, CELT only (`restricted-lowdelay`), which adds the least delay (about 2.5 ms).
- Packets go out over the datagram session when there is one, else over the WebSocket. As datagrams, each one also
  carries the packet from two before it (REDUNDANCY_BACK), so a burst of up to two lost datagrams costs no sound,
  at the price of 20 ms more waiting when a packet is rebuilt from a copy. Opus's own in-band error correction would
  be smaller, but WebCodecs' AudioDecoder cannot use it.

Datagram layout (little-endian):
    u8  kind 9
    u32 sequence number
    f64 timestamp, microseconds
    u16 length of this packet's Opus data
    f64 timestamp of the earlier packet carried along (sequence - REDUNDANCY_BACK)
    ... this packet's Opus data, then the earlier packet's (the rest; empty for the first packets)

For the audio delay test, `Clicker` plays a short tone into the same output on request, through an ordinary
PulseAudio stream like any app's, and records when it did.
"""
import struct
import time

import gi

gi.require_version("Gst", "1.0")
from gi.repository import GLib, Gst  # noqa: E402

KIND_AUDIO = 9
AUDIO = struct.Struct("<BIdHd")
REDUNDANCY_BACK = 2
FRAME_MS = 10

PIPELINE = (
    "pulsesrc name=asrc device={device} buffer-time=10000 latency-time=5000 do-timestamp=true "
    "! audioconvert ! audioresample ! audio/x-raw,rate=48000,channels=2 "
    "! opusenc frame-size=10 audio-type=restricted-lowdelay bitrate={bitrate} "
    "! appsink name=asink emit-signals=true sync=false max-buffers=10 drop=true"
)


def pack(seq, timestamp_us, payload, earlier=None):
    """One audio datagram: this packet, plus (if given) (timestamp, payload) of packet seq - REDUNDANCY_BACK."""
    earlier_ts, earlier_payload = earlier if earlier else (0.0, b"")
    return AUDIO.pack(KIND_AUDIO, seq, timestamp_us, len(payload), earlier_ts) + payload + earlier_payload


def unpack(data):
    """The packets in one audio datagram: [(seq, timestamp, payload), ...], this one first. (For tests; the page does
    this in JavaScript.)"""
    _kind, seq, ts, length, earlier_ts = AUDIO.unpack_from(data)
    body = data[AUDIO.size:]
    out = [(seq, ts, body[:length])]
    if len(body) > length and seq > REDUNDANCY_BACK:
        out.append((seq - REDUNDANCY_BACK, earlier_ts, body[length:]))
    return out


class AudioStream:
    """Captures and encodes; calls on_packet(seq, timestamp_us, opus_bytes) on a GStreamer thread."""

    def __init__(self, on_packet, device="@DEFAULT_MONITOR@", bitrate_kbps=96):
        self.on_packet = on_packet
        self.pipe = Gst.parse_launch(PIPELINE.format(device=device, bitrate=bitrate_kbps * 1000))
        self.pipe.get_by_name("asink").connect("new-sample", self._sample)
        bus = self.pipe.get_bus()
        bus.add_signal_watch()
        self.error_handler = bus.connect("message::error", self._error)
        self.seq = 0
        self.packets = 0

    def start(self):
        self.pipe.set_state(Gst.State.PLAYING)

    def stop(self):
        """The bus watch and handler go too: left in place they kept this stream, and through on_packet the whole
        viewer session, alive after every disconnect."""
        self.pipe.set_state(Gst.State.NULL)
        bus = self.pipe.get_bus()
        if self.error_handler is not None:
            bus.disconnect(self.error_handler)
            self.error_handler = None
            bus.remove_signal_watch()
        self.on_packet = lambda *_: None

    def _sample(self, sink):
        sample = sink.emit("pull-sample")
        buffer = sample.get_buffer()
        ok, info = buffer.map(Gst.MapFlags.READ)
        if not ok:
            return Gst.FlowReturn.OK
        try:
            payload = bytes(info.data)
        finally:
            buffer.unmap(info)
        self.seq += 1
        self.packets += 1
        self.on_packet(self.seq, buffer.pts / 1000.0, payload)
        return Gst.FlowReturn.OK

    def _error(self, _bus, message):
        error, debug = message.parse_error()
        print("audio error:", error.message, debug, flush=True)


class Clicker:
    """Plays a quiet 30 ms tone (600 Hz, a fifth of full scale) into the desktop's sound output on request (for the
    audio delay test).

    Runs a silent stream all the time and unmutes it for a click, so a click does not wait for a stream to start."""

    CLICK_MS = 30

    def __init__(self):
        self.pipe = Gst.parse_launch(
            "audiotestsrc wave=sine freq=600 volume=0.2 is-live=true samplesperbuffer=240 "
            "! volume name=vol mute=true ! pulsesink buffer-time=20000 latency-time=5000")
        self.volume = self.pipe.get_by_name("vol")
        self.pipe.set_state(Gst.State.PLAYING)
        self.clicked_at = None

    def click(self):
        """Call on the GLib main loop thread."""
        self.clicked_at = time.monotonic_ns()
        self.volume.set_property("mute", False)
        GLib.timeout_add(self.CLICK_MS, self._end)
        return False

    def _end(self):
        self.volume.set_property("mute", True)
        return False

    def stop(self):
        self.pipe.set_state(Gst.State.NULL)
